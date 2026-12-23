"""Ubicación de archivos en disco. En la base solo se guardan rutas relativas a `data_dir`."""
from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np


class DataPaths:
    def __init__(self, data_dir: str | Path) -> None:
        self.root = Path(data_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    @property
    def db(self) -> Path:
        return self.root / "db" / "inspection.sqlite"

    @property
    def settings(self) -> Path:
        return self.root / "settings.json"

    @property
    def belt_reference(self) -> Path:
        return self.root / "calibration" / "belt_reference.png"

    def sku_dir(self, sku_id: int) -> Path:
        return self.root / "skus" / str(sku_id)

    def sample_dir(self, sku_id: int) -> Path:
        return self.sku_dir(sku_id) / "samples"

    def model_file(self, sku_id: int, version: int) -> Path:
        return self.sku_dir(sku_id) / "models" / f"v{version:03d}.pt"

    def inspection_dir(self, session_id: int) -> Path:
        return self.root / "inspections" / str(session_id)

    def rel(self, p: Path) -> str:
        return p.resolve().relative_to(self.root).as_posix()

    def abs(self, rel: str) -> Path:
        p = (self.root / rel).resolve()
        if self.root not in p.parents and p != self.root:
            raise ValueError("Ruta fuera del directorio de datos")
        return p


def write_image(path: Path, img: np.ndarray, quality: int = 92) -> None:
    """cv2.imwrite falla con rutas no ASCII en Windows: se codifica en memoria y se escribe."""
    path.parent.mkdir(parents=True, exist_ok=True)
    ext = path.suffix.lower()
    params = [int(cv2.IMWRITE_JPEG_QUALITY), quality] if ext in (".jpg", ".jpeg") else []
    ok, buf = cv2.imencode(ext, img, params)
    if not ok:
        raise RuntimeError(f"No se pudo codificar {path}")
    path.write_bytes(buf.tobytes())


def read_image(path: Path) -> np.ndarray:
    data = np.frombuffer(Path(path).read_bytes(), np.uint8)
    img = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if img is None:
        raise ValueError(f"No es una imagen válida: {path}")
    return img


def decode_image(data: bytes) -> np.ndarray | None:
    arr = np.frombuffer(data, np.uint8)
    return cv2.imdecode(arr, cv2.IMREAD_COLOR) if arr.size else None


def encode_jpeg(img: np.ndarray, quality: int = 85) -> bytes:
    ok, buf = cv2.imencode(".jpg", img, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise RuntimeError("Falló la codificación JPEG")
    return buf.tobytes()
