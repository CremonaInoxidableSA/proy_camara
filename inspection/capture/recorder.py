"""Grabador de video para armar datasets y pruebas reproducibles.

Escribe en un hilo propio con cola acotada: nunca frena la captura. Si el disco no
da abasto, los frames descartados se cuentan y se informan (no se ocultan).
"""
from __future__ import annotations

import json
import logging
import queue
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import cv2

from inspection.capture.base import Frame

log = logging.getLogger(__name__)


@dataclass
class RecordingResult:
    path: str
    frames_written: int
    frames_dropped: int
    duration_s: float
    measured_fps: float


class VideoRecorder:
    def __init__(self, output_dir: str | Path, fps: float, codec: str = "mp4v", queue_size: int = 120) -> None:
        self._dir = Path(output_dir)
        self._fps = fps if fps > 0 else 30.0
        self._codec = codec
        self._q: queue.Queue[Frame | None] = queue.Queue(maxsize=queue_size)
        self._thread: threading.Thread | None = None
        self._writer: cv2.VideoWriter | None = None
        self._path: Path | None = None
        self._written = 0
        self._dropped = 0
        self._first_t: float | None = None
        self._last_t: float | None = None
        self._lock = threading.Lock()

    @property
    def active(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, name: str | None = None) -> Path:
        if self.active:
            raise RuntimeError("Ya hay una grabación en curso")
        self._dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d_%H%M%S")
        safe = "".join(c for c in (name or "") if c.isalnum() or c in "-_")
        self._path = self._dir / f"{stamp}{'_' + safe if safe else ''}.mp4"
        self._written = self._dropped = 0
        self._first_t = self._last_t = None
        self._writer = None
        self._thread = threading.Thread(target=self._run, name="video-recorder", daemon=True)
        self._thread.start()
        log.info("Grabando en %s", self._path)
        return self._path

    def on_frame(self, frame: Frame) -> None:
        """Listener NO bloqueante para CaptureWorker."""
        try:
            self._q.put_nowait(frame)
        except queue.Full:
            with self._lock:
                self._dropped += 1

    def stop(self) -> RecordingResult:
        if self._thread is None:
            raise RuntimeError("No hay grabación en curso")
        self._q.put(None)
        self._thread.join()
        self._thread = None
        dur = (self._last_t - self._first_t) if self._first_t is not None and self._last_t is not None else 0.0
        res = RecordingResult(
            path=str(self._path),
            frames_written=self._written,
            frames_dropped=self._dropped,
            duration_s=round(dur, 3),
            measured_fps=round((self._written - 1) / dur, 2) if dur > 0 else 0.0,
        )
        # Metadatos junto al video: trazabilidad del dataset.
        Path(str(self._path) + ".json").write_text(json.dumps(res.__dict__, indent=2), encoding="utf-8")
        log.info("Grabación finalizada: %s", res)
        return res

    def _run(self) -> None:
        try:
            while True:
                frame = self._q.get()
                if frame is None:
                    break
                if self._writer is None:
                    h, w = frame.image.shape[:2]
                    self._writer = cv2.VideoWriter(
                        str(self._path), cv2.VideoWriter_fourcc(*self._codec), self._fps, (w, h)
                    )
                    if not self._writer.isOpened():
                        log.error("No se pudo crear el archivo de video %s", self._path)
                        return
                self._writer.write(frame.image)
                self._written += 1
                if self._first_t is None:
                    self._first_t = frame.t_capture
                self._last_t = frame.t_capture
        finally:
            if self._writer is not None:
                self._writer.release()
