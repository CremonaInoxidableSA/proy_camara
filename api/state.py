"""Estado compartido del servidor: cámara, base de datos, modelos, entrenamiento y motor en vivo."""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

import cv2
import psutil

from inspection.anomaly.features import FeatureExtractor, pick_device, shared_extractor
from inspection.capture import CaptureWorker, Frame, VideoRecorder, build_source
from inspection.core.config import SystemConfig, apply_overrides
from inspection.core.metrics import LatencyStats
from inspection.datasets import DatasetService
from inspection.engine.analyzer import Analyzer
from inspection.engine.live import LiveEngine
from inspection.engine.models import ModelRegistry
from inspection.storage import Database, DataPaths, read_image
from inspection.training.trainer import TrainingManager
from inspection.vision.pipeline import ProductExtractor
from inspection.vision.segment import BeltSegmenter

log = logging.getLogger(__name__)


def set_cpu_threads(n: int) -> int:
    """Hilos de cálculo de torch en CPU. 0 = núcleos físicos - 1 (uno libre para captura y seguimiento)."""
    import torch
    if n <= 0:
        n = max(1, (psutil.cpu_count(logical=False) or os.cpu_count() or 2) - 1)
    torch.set_num_threads(n)
    log.info("Red en CPU con %d hilos", n)
    return n


def set_process_priority(proc, level: str) -> str:
    """Sube la prioridad del proceso (Windows) para que la captura y la inferencia no esperen a otros
    programas. Devuelve la prioridad aplicada, o el motivo si el sistema no lo permitió."""
    if level == "normal":
        return "normal"
    classes = {"above_normal": "ABOVE_NORMAL_PRIORITY_CLASS", "high": "HIGH_PRIORITY_CLASS"}
    try:
        value = getattr(psutil, classes[level], None)
        proc.nice(value if value is not None else (-5 if level == "above_normal" else -10))
        return level
    except Exception as exc:  # noqa: BLE001 — sin permisos se sigue con prioridad normal
        log.warning("No se pudo subir la prioridad del proceso a %s: %s", level, exc)
        return f"normal ({exc})"


class JpegCache:
    """Codifica cada frame una sola vez aunque haya varios visores conectados."""

    def __init__(self, quality: int, latency: LatencyStats | None = None) -> None:
        self._params = [int(cv2.IMWRITE_JPEG_QUALITY), quality]
        self._lock = threading.Lock()
        self._index = -1
        self._jpeg: bytes = b""
        self._latency = latency

    def get(self, frame: Frame) -> bytes:
        with self._lock:
            if frame.index != self._index:
                ok, buf = cv2.imencode(".jpg", frame.image, self._params)
                if not ok:
                    raise RuntimeError("Falló la codificación JPEG")
                self._jpeg = buf.tobytes()
                self._index = frame.index
                if self._latency is not None:
                    # Latencia medida en el host: captura -> JPEG listo para enviar.
                    self._latency.add(time.monotonic() - frame.t_capture)
            return self._jpeg


class AppState:
    def __init__(self, cfg: SystemConfig, root: Path) -> None:
        self.cfg = cfg
        self.root = root
        data_dir = Path(cfg.data_dir)
        self.paths = DataPaths(data_dir if data_dir.is_absolute() else root / data_dir)
        apply_overrides(cfg, self.paths.settings)
        self.db = Database(self.paths.db)
        self.worker = CaptureWorker(build_source(cfg.camera), cfg.reconnect)
        self.latency = LatencyStats()
        self.jpeg = JpegCache(cfg.stream.jpeg_quality, self.latency)
        self.jpeg_live = JpegCache(cfg.stream.jpeg_quality)
        self.recorder: VideoRecorder | None = None
        self.started_at = time.time()
        self.process = psutil.Process()
        self.priority = set_process_priority(self.process, cfg.performance.process_priority)
        from inspection.core.gpu import GpuMonitor
        self.gpu = GpuMonitor()
        ref = read_image(self.paths.belt_reference) if self.paths.belt_reference.is_file() else None
        self.segmenter = BeltSegmenter(cfg.segmentation, ref)
        self.product_extractor = ProductExtractor(cfg.segmentation, cfg.normalization, self.segmenter)
        self.device = pick_device(cfg.anomaly.device)
        self.cpu_threads = set_cpu_threads(cfg.performance.cpu_threads) if self.device.type == "cpu" else None
        self.registry = ModelRegistry(cfg, self.db, self.paths, self.device)

        def ref_size_for(sku_id: int):
            m = self.registry.get(sku_id)
            return m.ref_size if m else None
        self.datasets = DatasetService(cfg, self.db, self.paths, self.segmenter, self.product_extractor, ref_size_for)
        self._extractor: FeatureExtractor | None = None
        self._extractor_lock = threading.Lock()
        self.extractor_error: str | None = None
        self.trainer = TrainingManager(cfg, self.db, self.paths, self.registry, self.extractor, self.datasets)
        self._analyzer: Analyzer | None = None
        self.live: LiveEngine | None = None

    def extractor(self) -> FeatureExtractor:
        with self._extractor_lock:
            if self._extractor is None:
                a = self.cfg.anomaly
                self._extractor = shared_extractor(a.backbone, a.feature_dim, a.device, a.weights,
                                                   self.cfg.performance.cudnn_benchmark)
            return self._extractor

    def analyzer(self) -> Analyzer:
        if self._analyzer is None:
            self._analyzer = Analyzer(self.cfg, self.extractor(), self.registry)
        return self._analyzer

    def live_engine(self) -> LiveEngine:
        if self.live is None:
            self.live = LiveEngine(self.cfg, self.worker, self.segmenter, self.analyzer(), self.db, self.paths,
                                   self.product_extractor)
        return self.live

    def warmup(self) -> None:
        """Carga la red y los modelos en segundo plano para que la primera inspección no espere."""
        def run():
            try:
                self.registry.reload_all()
                ext = self.extractor()
                n = self.cfg.normalization
                import numpy as np
                ext.extract([np.full((n.crop_height, n.crop_width, 3), 128, np.uint8)])  # primera pasada CUDA
            except Exception as exc:  # noqa: BLE001
                log.exception("Fallo al cargar el extractor de características")
                self.extractor_error = str(exc)
        threading.Thread(target=run, name="warmup", daemon=True).start()

    def shutdown(self) -> None:
        self.gpu.stop()
        if self.live and self.live.running:
            self.live.stop()
        if self.recorder and self.recorder.active:
            self.worker.remove_listener(self.recorder.on_frame)
            self.recorder.stop()
        self.trainer.stop()
        self.worker.stop()
        self.db.dispose()
