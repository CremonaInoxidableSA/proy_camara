"""Worker de captura: hilo dedicado, buffer del último frame, reconexión y métricas.

Diseño de latencia: la captura nunca espera al consumidor. El consumidor siempre obtiene
el frame MÁS RECIENTE; los frames que no alcanzó a procesar se descartan y se cuentan
(`frames_skipped_by_consumer` lo calcula el consumidor comparando `Frame.index`).
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import asdict, dataclass
from typing import Callable

from inspection.capture.base import CameraState, CaptureError, Frame, FrameSource, SourceInfo
from inspection.core.config import ReconnectConfig
from inspection.core.metrics import FpsMeter

log = logging.getLogger(__name__)

FrameListener = Callable[[Frame], None]


class LatestFrameBuffer:
    """Buffer de un único frame. `wait_newer` bloquea hasta que llegue un frame más nuevo."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._frame: Frame | None = None

    def put(self, frame: Frame) -> None:
        with self._cond:
            self._frame = frame
            self._cond.notify_all()

    def latest(self) -> Frame | None:
        with self._cond:
            return self._frame

    def wait_newer(self, last_index: int, timeout: float) -> Frame | None:
        """Devuelve un frame con index > last_index, o None si vence el timeout."""
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._frame is None or self._frame.index <= last_index:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                self._cond.wait(remaining)
            return self._frame


@dataclass
class CaptureStatus:
    state: str
    source_id: str
    fps: float
    frames_total: int
    read_failures_total: int
    reconnects_total: int
    last_frame_age_ms: float | None
    last_error: str | None
    info: dict | None


class CaptureWorker:
    def __init__(
        self,
        source: FrameSource,
        reconnect: ReconnectConfig | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._source = source
        self._rc = reconnect or ReconnectConfig()
        self._clock = clock
        self.buffer = LatestFrameBuffer()
        self._fps = FpsMeter(window_s=2.0)
        self._listeners: list[FrameListener] = []
        self._listeners_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._state = CameraState.STOPPED
        self._info: SourceInfo | None = None
        self._index = 0
        self._read_failures_total = 0
        self._reconnects_total = 0
        self._last_error: str | None = None

    # ---- listeners (p.ej. grabador). Deben ser NO bloqueantes. ----
    def add_listener(self, fn: FrameListener) -> None:
        with self._listeners_lock:
            self._listeners.append(fn)

    def remove_listener(self, fn: FrameListener) -> None:
        with self._listeners_lock:
            if fn in self._listeners:
                self._listeners.remove(fn)

    # ---- ciclo de vida ----
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="capture-worker", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 5.0) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout)
            if self._thread.is_alive():
                log.error("El hilo de captura no terminó en %.1fs", timeout)
        self._set_state(CameraState.STOPPED)

    def _set_state(self, s: CameraState) -> None:
        with self._lock:
            if self._state != s:
                log.info("Cámara %s: %s -> %s", self._source.source_id, self._state.value, s.value)
            self._state = s

    def _open_with_backoff(self, reconnecting: bool) -> bool:
        delay = self._rc.initial_delay_s
        while not self._stop.is_set():
            self._set_state(CameraState.RECONNECTING if reconnecting else CameraState.CONNECTING)
            try:
                info = self._source.open()
                with self._lock:
                    self._info = info
                    self._last_error = None
                self._set_state(CameraState.RUNNING)
                return True
            except CaptureError as exc:
                with self._lock:
                    self._last_error = str(exc)
                log.warning("%s — reintento en %.1fs", exc, delay)
            except Exception as exc:  # error inesperado del driver: no matar el hilo
                with self._lock:
                    self._last_error = f"{type(exc).__name__}: {exc}"
                log.exception("Error inesperado abriendo la fuente")
            self._stop.wait(delay)
            delay = min(delay * 2, self._rc.max_delay_s)
        return False

    def _run(self) -> None:
        if not self._open_with_backoff(reconnecting=False):
            return
        consecutive_failures = 0
        try:
            while not self._stop.is_set():
                try:
                    result = self._source.read()
                except Exception as exc:
                    log.exception("Excepción leyendo frame")
                    with self._lock:
                        self._last_error = f"{type(exc).__name__}: {exc}"
                    result = None

                if result is None:
                    if self._source.is_finite and self._source.at_end():
                        self._set_state(CameraState.ENDED)
                        return
                    consecutive_failures += 1
                    with self._lock:
                        self._read_failures_total += 1
                    if consecutive_failures >= self._rc.read_failures_before_reconnect:
                        log.warning("%d lecturas fallidas seguidas: reconectando", consecutive_failures)
                        self._source.close()
                        with self._lock:
                            self._reconnects_total += 1
                        if not self._open_with_backoff(reconnecting=True):
                            return
                        consecutive_failures = 0
                    else:
                        self._stop.wait(0.01)
                    continue

                consecutive_failures = 0
                image, source_ts = result
                t_cap = self._clock()
                self._index += 1
                frame = Frame(
                    image=image,
                    index=self._index,
                    t_capture=t_cap,
                    t_wall=time.time(),
                    source_id=self._source.source_id,
                    source_ts=source_ts,
                )
                self._fps.tick(t_cap)
                self.buffer.put(frame)
                with self._listeners_lock:
                    listeners = list(self._listeners)
                for fn in listeners:
                    try:
                        fn(frame)
                    except Exception:
                        log.exception("Listener de captura falló")
        finally:
            self._source.close()

    def status(self) -> CaptureStatus:
        latest = self.buffer.latest()
        with self._lock:
            return CaptureStatus(
                state=self._state.value,
                source_id=self._source.source_id,
                fps=round(self._fps.fps(self._clock()), 2),
                frames_total=self._index,
                read_failures_total=self._read_failures_total,
                reconnects_total=self._reconnects_total,
                last_frame_age_ms=None if latest is None else round((self._clock() - latest.t_capture) * 1000, 1),
                last_error=self._last_error,
                info=None if self._info is None else asdict(self._info),
            )
