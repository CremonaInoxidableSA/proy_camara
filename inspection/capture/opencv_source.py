"""Fuentes basadas en OpenCV: webcam UVC y archivo de video."""
from __future__ import annotations

import logging
import time
from pathlib import Path

import cv2
import numpy as np

from inspection.capture.base import CaptureError, FrameSource, SourceInfo
from inspection.core.config import CameraConfig

log = logging.getLogger(__name__)

_BACKENDS = {"dshow": cv2.CAP_DSHOW, "msmf": cv2.CAP_MSMF, "any": cv2.CAP_ANY}


def _fourcc_to_str(value: float) -> str:
    v = int(value)
    if v <= 0:
        return ""
    s = "".join(chr((v >> (8 * i)) & 0xFF) for i in range(4))
    # MSMF devuelve un código de subtipo Media Foundation, no un FOURCC imprimible.
    return s if s.isprintable() else f"0x{v:08X}"


def resolve_device_index(cfg: CameraConfig) -> tuple[int, str | None]:
    """Devuelve (índice, nombre) para el backend configurado.

    Con device_name/device_vid_pid busca el dispositivo por nombre/VID:PID; si no lo encuentra
    lanza CaptureError (nunca abre otra cámara en su lugar).
    """
    if not cfg.device_name and not cfg.device_vid_pid:
        return cfg.device_index, None
    from cv2_enumerate_cameras import enumerate_cameras

    want_name = (cfg.device_name or "").lower()
    want_vp = None
    if cfg.device_vid_pid:
        vid, pid = cfg.device_vid_pid.split(":")
        want_vp = (int(vid, 16), int(pid, 16))
    found = []
    for cam in enumerate_cameras(_BACKENDS[cfg.backend]):
        name_ok = not want_name or want_name in (cam.name or "").lower()
        vp_ok = want_vp is None or (cam.vid, cam.pid) == want_vp
        if name_ok and vp_ok:
            found.append(cam)
    if not found:
        raise CaptureError(f"No se encontró la cámara name={cfg.device_name!r} vid:pid={cfg.device_vid_pid!r}")
    if len(found) > 1:
        log.warning("Varias cámaras coinciden (%s); se usa la primera", [c.name for c in found])
    idx = found[0].index
    backend_id = _BACKENDS[cfg.backend]
    if backend_id and idx >= backend_id:  # algunas versiones devuelven backend_id + índice
        idx -= backend_id
    return idx, found[0].name


class WebcamSource(FrameSource):
    """Cámara UVC vía cv2.VideoCapture.

    Cada control se aplica y luego se LEE DE VUELTA: muchos drivers genéricos aceptan
    `set()` sin aplicar el valor. `SourceInfo.controls` refleja lo que el driver reporta.
    """

    def __init__(self, cfg: CameraConfig) -> None:
        self._cfg = cfg
        self._cap: cv2.VideoCapture | None = None
        self._device_label = cfg.device_name or str(cfg.device_index)

    @property
    def source_id(self) -> str:
        return f"webcam:{self._cfg.backend}:{self._device_label}"

    def open(self) -> SourceInfo:
        cfg = self._cfg
        index, name = resolve_device_index(cfg)
        # Siempre con backend explícito: el orden de índices depende del backend.
        cap = cv2.VideoCapture(index, _BACKENDS[cfg.backend])
        if not cap.isOpened():
            cap.release()
            raise CaptureError(f"No se pudo abrir la cámara {self.source_id}")

        # El orden importa: FOURCC antes que resolución (si no, algunos drivers caen a YUY2 a 5 FPS).
        if cfg.fourcc:
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*cfg.fourcc))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, cfg.width)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, cfg.height)
        cap.set(cv2.CAP_PROP_FPS, cfg.fps)
        cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)  # minimizar cola interna del driver (si lo soporta)

        controls: dict[str, object] = {}
        self._apply_exposure(cap, controls)
        self._apply_focus(cap, controls)
        if cfg.gain is not None:
            controls["gain_set_ok"] = bool(cap.set(cv2.CAP_PROP_GAIN, cfg.gain))
            controls["gain"] = cap.get(cv2.CAP_PROP_GAIN)

        # Leer un frame para confirmar que el stream funciona con esta configuración.
        ok, img = cap.read()
        if not ok or img is None:
            cap.release()
            raise CaptureError(f"La cámara {self.source_id} abrió pero no entrega frames")

        controls["first_frame_mean_brightness"] = round(float(img.mean()), 1)
        if img.mean() < 15 or img.mean() > 245:
            log.warning("Brillo del primer frame fuera de rango (%.1f): revisar exposición/iluminación", img.mean())
        h, w = img.shape[:2]
        controls["fourcc"] = _fourcc_to_str(cap.get(cv2.CAP_PROP_FOURCC))
        controls["device_name"] = name
        controls["opencv_index"] = index
        info = SourceInfo(
            source_id=self.source_id,
            width=w,
            height=h,
            nominal_fps=float(cap.get(cv2.CAP_PROP_FPS) or 0.0),
            backend=cap.getBackendName(),
            controls=controls,
        )
        if (w, h) != (cfg.width, cfg.height):
            log.warning("Resolución pedida %dx%d, la cámara entrega %dx%d", cfg.width, cfg.height, w, h)
        self._cap = cap
        log.info("Cámara abierta: %s", info)
        return info

    def _apply_exposure(self, cap: cv2.VideoCapture, controls: dict) -> None:
        cfg = self._cfg
        if cfg.auto_exposure is not None:
            # La semántica varía por backend (DSHOW/V4L: 0.25=manual, 0.75=auto).
            auto_val = 0.75 if cfg.auto_exposure else 0.25
            controls["auto_exposure_set_ok"] = bool(cap.set(cv2.CAP_PROP_AUTO_EXPOSURE, auto_val))
            if not cfg.auto_exposure and cfg.exposure is not None:
                controls["exposure_set_ok"] = bool(cap.set(cv2.CAP_PROP_EXPOSURE, cfg.exposure))
                if cap.get(cv2.CAP_PROP_EXPOSURE) != cfg.exposure:
                    log.warning("El driver no aplicó la exposición pedida (%s); leído %s",
                                cfg.exposure, cap.get(cv2.CAP_PROP_EXPOSURE))
        controls["auto_exposure"] = cap.get(cv2.CAP_PROP_AUTO_EXPOSURE)
        controls["exposure"] = cap.get(cv2.CAP_PROP_EXPOSURE)

    def _apply_focus(self, cap: cv2.VideoCapture, controls: dict) -> None:
        cfg = self._cfg
        if cfg.autofocus is not None:
            controls["autofocus_set_ok"] = bool(cap.set(cv2.CAP_PROP_AUTOFOCUS, 1 if cfg.autofocus else 0))
            if not cfg.autofocus and cfg.focus is not None:
                controls["focus_set_ok"] = bool(cap.set(cv2.CAP_PROP_FOCUS, cfg.focus))
        controls["autofocus"] = cap.get(cv2.CAP_PROP_AUTOFOCUS)
        controls["focus"] = cap.get(cv2.CAP_PROP_FOCUS)

    def read(self) -> tuple[np.ndarray, float | None] | None:
        if self._cap is None:
            return None
        ok, img = self._cap.read()
        if not ok or img is None:
            return None
        return img, None

    def close(self) -> None:
        if self._cap is not None:
            self._cap.release()
            self._cap = None


class VideoFileSource(FrameSource):
    """Reproductor de video grabado, para probar el pipeline sin la cámara física.

    Con realtime=True respeta el FPS del archivo (simula la cadencia real de la cámara);
    con realtime=False entrega frames tan rápido como el consumidor los pida (benchmarks).
    """

    def __init__(self, path: str | Path, loop: bool = True, realtime: bool = True) -> None:
        self._path = Path(path)
        self._loop = loop
        self._realtime = realtime
        self._cap: cv2.VideoCapture | None = None
        self._period = 0.0
        self._next_t = 0.0
        self._ended = False

    @property
    def source_id(self) -> str:
        return f"file:{self._path.name}"

    @property
    def is_finite(self) -> bool:
        return not self._loop

    def at_end(self) -> bool:
        return self._ended

    def open(self) -> SourceInfo:
        if not self._path.is_file():
            raise CaptureError(f"No existe el archivo de video: {self._path}")
        cap = cv2.VideoCapture(str(self._path))
        if not cap.isOpened():
            raise CaptureError(f"OpenCV no pudo abrir el video: {self._path}")
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        self._period = 1.0 / fps if fps > 0 else 0.0
        self._next_t = time.monotonic()
        self._ended = False
        self._cap = cap
        return SourceInfo(
            source_id=self.source_id,
            width=int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
            height=int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)),
            nominal_fps=fps,
            backend=cap.getBackendName(),
            controls={"frame_count": int(cap.get(cv2.CAP_PROP_FRAME_COUNT))},
        )

    def read(self) -> tuple[np.ndarray, float | None] | None:
        if self._cap is None or self._ended:
            return None
        ok, img = self._cap.read()
        if not ok:
            if not self._loop:
                self._ended = True
                return None
            self._cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
            ok, img = self._cap.read()
            if not ok:
                return None
        pos_ms = float(self._cap.get(cv2.CAP_PROP_POS_MSEC))
        if self._realtime and self._period > 0:
            self._next_t += self._period
            delay = self._next_t - time.monotonic()
            if delay > 0:
                time.sleep(delay)
            elif delay < -1.0:  # consumidor muy atrasado: re-sincronizar en vez de acumular
                self._next_t = time.monotonic()
        return img, pos_ms

    def close(self) -> None:
        if self._cap is not None:
            self._cap.release()
            self._cap = None


def build_source(cfg: CameraConfig) -> FrameSource:
    if cfg.type == "webcam":
        return WebcamSource(cfg)
    if cfg.type == "video_file":
        assert cfg.video_path is not None
        return VideoFileSource(cfg.video_path, loop=cfg.video_loop, realtime=cfg.video_realtime)
    raise ValueError(f"Tipo de cámara no soportado: {cfg.type}")
