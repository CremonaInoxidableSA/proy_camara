"""Abstracción de captura de video.

El motor de inspección solo depende de `FrameSource` y `Frame`. Una cámara industrial
(USB3 Vision / GenICam / SDK del fabricante) se integra implementando `FrameSource`,
sin tocar detección, tracking ni inspección.
"""
from __future__ import annotations

import abc
import enum
from dataclasses import dataclass, field
from typing import Any

import numpy as np


class CameraState(str, enum.Enum):
    STOPPED = "stopped"
    CONNECTING = "connecting"
    RUNNING = "running"
    RECONNECTING = "reconnecting"
    ENDED = "ended"          # fin de un video sin loop
    ERROR = "error"


@dataclass(frozen=True)
class Frame:
    """Un fotograma capturado.

    image: BGR uint8 (H, W, 3).
    index: contador monotónico asignado por el worker de captura (no se reinicia al reconectar).
    t_capture: time.monotonic() en el instante en que el host recibió el frame.
    t_wall: time.time() del mismo instante (para registros y auditoría).
    source_ts: timestamp propio del dispositivo/archivo si existe (ms), si no None.
    """

    image: np.ndarray
    index: int
    t_capture: float
    t_wall: float
    source_id: str
    source_ts: float | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class SourceInfo:
    """Parámetros efectivamente aplicados por el dispositivo (leídos de vuelta, no los pedidos)."""

    source_id: str
    width: int
    height: int
    nominal_fps: float
    backend: str
    controls: dict[str, Any] = field(default_factory=dict)


class FrameSource(abc.ABC):
    """Fuente de fotogramas. Las implementaciones NO son thread-safe: las usa un único worker."""

    @property
    @abc.abstractmethod
    def source_id(self) -> str: ...

    @abc.abstractmethod
    def open(self) -> SourceInfo:
        """Abre el dispositivo y aplica la configuración. Lanza `CaptureError` si falla."""

    @abc.abstractmethod
    def read(self) -> tuple[np.ndarray, float | None] | None:
        """Bloquea hasta el próximo frame. Devuelve (imagen BGR, source_ts) o None si falló la lectura."""

    @abc.abstractmethod
    def close(self) -> None: ...

    @property
    def is_finite(self) -> bool:
        """True si la fuente puede terminar (archivo sin loop)."""
        return False

    def at_end(self) -> bool:
        """True si una fuente finita llegó al final (no es un error)."""
        return False


class CaptureError(RuntimeError):
    pass
