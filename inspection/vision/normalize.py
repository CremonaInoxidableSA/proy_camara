"""Normalización geométrica: el rectángulo rotado del producto se lleva a un recorte de tamaño fijo
con el lado largo horizontal. Es una transformación rígida + escala (sin espejar), así no se
deforman ni se ocultan defectos reales. El giro de 180° (producto entrando al revés) se cubre
entrenando también con la versión rotada 180° de cada muestra.
"""
from __future__ import annotations

import math

import cv2
import numpy as np

from inspection.core.config import NormalizationConfig
from inspection.vision.segment import Detection


def warp_rect(img: np.ndarray, center, size, angle_deg: float, out_w: int, out_h: int, pad_frac: float) -> np.ndarray:
    L, S = size
    L, S = L * (1 + 2 * pad_frac), S * (1 + 2 * pad_frac)
    a = math.radians(angle_deg)
    u = np.array([math.cos(a), math.sin(a)])      # eje del lado largo
    v = np.array([-math.sin(a), math.cos(a)])     # eje del lado corto (mano derecha: sin espejado)
    c = np.array(center)
    src = np.float32([c - u * L / 2 - v * S / 2, c + u * L / 2 - v * S / 2, c + u * L / 2 + v * S / 2])
    dst = np.float32([[0, 0], [out_w, 0], [out_w, out_h]])
    M = cv2.getAffineTransform(src, dst)
    return cv2.warpAffine(img, M, (out_w, out_h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def normalize_detection(img: np.ndarray, det: Detection, cfg: NormalizationConfig) -> np.ndarray:
    return warp_rect(img, det.center, det.size, det.angle, cfg.crop_width, cfg.crop_height, cfg.pad_frac)


def normalize_whole(img: np.ndarray, cfg: NormalizationConfig) -> np.ndarray:
    """Imagen ya recortada al producto (subida manual): solo orientación y tamaño."""
    if img.shape[0] > img.shape[1]:
        img = cv2.rotate(img, cv2.ROTATE_90_CLOCKWISE)
    return cv2.resize(img, (cfg.crop_width, cfg.crop_height), interpolation=cv2.INTER_AREA)
