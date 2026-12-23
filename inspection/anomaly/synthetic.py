"""Defectos SINTÉTICOS para verificar sensibilidad del modelo (no son defectos reales).

Los resultados obtenidos con estas imágenes se informan siempre como "sintéticos" y nunca
como precisión o recall reales.
"""
from __future__ import annotations

import cv2
import numpy as np

SYNTHETIC_TYPES = ("corte", "agujero", "explosion", "etiqueta_tapada")


def apply_synthetic(crop: np.ndarray, kind: str, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = crop.copy()
    h, w = img.shape[:2]
    cx, cy = int(rng.uniform(0.2, 0.8) * w), int(rng.uniform(0.25, 0.75) * h)
    if kind == "corte":
        ang = rng.uniform(0, np.pi)
        L = rng.uniform(0.15, 0.3) * w
        dx, dy = np.cos(ang) * L / 2, np.sin(ang) * L / 2
        cv2.line(img, (int(cx - dx), int(cy - dy)), (int(cx + dx), int(cy + dy)), (35, 35, 40), 3, cv2.LINE_AA)
    elif kind == "agujero":
        r = int(max(4, rng.uniform(0.04, 0.07) * h))
        cv2.ellipse(img, (cx, cy), (r, int(r * rng.uniform(0.6, 1.0))), rng.uniform(0, 180), 0, 360, (25, 25, 30), -1)
    elif kind == "explosion":
        # masa irregular color fiambre (rosado) que sobresale del envase
        pts = []
        R = rng.uniform(0.1, 0.18) * h
        for a in np.linspace(0, 2 * np.pi, 14, endpoint=False):
            rr = R * rng.uniform(0.6, 1.3)
            pts.append((cx + rr * np.cos(a) * 1.6, cy + rr * np.sin(a)))
        cv2.fillPoly(img, [np.int32(pts)], (150, 135, 215), cv2.LINE_AA)
    elif kind == "etiqueta_tapada":
        bw, bh = int(rng.uniform(0.15, 0.25) * w), int(rng.uniform(0.3, 0.5) * h)
        x0, y0 = max(0, cx - bw // 2), max(0, cy - bh // 2)
        color = [int(v) for v in rng.integers(0, 255, 3)]
        cv2.rectangle(img, (x0, y0), (x0 + bw, y0 + bh), color, -1)
    else:
        raise ValueError(kind)
    return img
