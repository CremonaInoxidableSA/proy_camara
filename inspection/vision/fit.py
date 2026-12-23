"""Ajuste de un rectángulo de tamaño CONOCIDO (el del SKU) sobre la mancha segmentada.

Por qué: el rectángulo mínimo (minAreaRect) de la mancha cambia con la sombra, una mano que
sostiene el producto u otro objeto pegado. Eso (a) estira el recorte de forma distinta en cada
cuadro, generando falsas anomalías, y (b) hace que la mancha toque el borde aunque el producto
esté completo, dejando el producto sin inspeccionar.

Cómo: con el largo y ancho de referencia del SKU (mediana de sus muestras de entrenamiento) se
busca la posición y el ángulo que maximizan los píxeles de la mancha dentro del rectángulo. Para
cada ángulo candidato se rota la máscara y un filtro de caja (suma en ventana L×W) da la mejor
posición en una sola pasada.

Medidas devueltas:
- coverage: fracción del rectángulo cubierta por la mancha. Baja => fragmento, producto parcial
  o tapado: ese cuadro no sirve para inspeccionar.
- fill: fracción de la mancha que cae dentro del rectángulo. Bajo => hay algo pegado (mano,
  sombra fuerte, solapa abierta, producto reventado). Se informa; no se descarta el cuadro, porque
  una protrusión puede ser un defecto real.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import cv2
import numpy as np


@dataclass
class RectFit:
    center: tuple[float, float]
    size: tuple[float, float]   # (largo, ancho) de referencia
    angle: float                # grados del lado largo, en (-90, 90]
    coverage: float
    fill: float

    def corners(self) -> np.ndarray:
        return cv2.boxPoints((self.center, self.size, self.angle))

    def inside(self, w: int, h: int, margin: float) -> bool:
        c = self.corners()
        return bool(c[:, 0].min() >= margin and c[:, 1].min() >= margin
                    and c[:, 0].max() <= w - 1 - margin and c[:, 1].max() <= h - 1 - margin)


def _norm_angle(a: float) -> float:
    while a > 90.0:
        a -= 180.0
    while a <= -90.0:
        a += 180.0
    return a


def _prepare(blob: np.ndarray, L: float, scale: float):
    H, W = blob.shape[:2]
    ys, xs = np.nonzero(blob)
    pad = int(L * 0.6) + 4
    x0, x1 = max(0, xs.min() - pad), min(W, xs.max() + pad + 1)
    y0, y1 = max(0, ys.min() - pad), min(H, ys.max() + pad + 1)
    roi = blob[y0:y1, x0:x1]
    small = cv2.resize(roi, (max(1, int(round(roi.shape[1] * scale))), max(1, int(round(roi.shape[0] * scale)))),
                       interpolation=cv2.INTER_AREA).astype(np.float32) / 255.0
    sh, sw = small.shape
    D = int(math.hypot(sh, sw)) + 4      # lienzo cuadrado: la rotación no recorta la mancha
    canvas = np.zeros((D, D), np.float32)
    oy, ox = (D - sh) // 2, (D - sw) // 2
    canvas[oy:oy + sh, ox:ox + sw] = small
    sx, sy = roi.shape[1] / sw, roi.shape[0] / sh   # escala real por eje (redondeo de resize)
    return canvas, float(small.sum()), (x0, y0, ox, oy, sx, sy)


def _search(canvas, angles, kw, kh):
    D = canvas.shape[0]
    cc = (D / 2.0, D / 2.0)
    best = None
    for a in angles:
        # rotar la imagen por +a lleva el lado largo (a grados) a la horizontal
        M = cv2.getRotationMatrix2D(cc, float(a), 1.0)
        rot = cv2.warpAffine(canvas, M, (D, D), flags=cv2.INTER_LINEAR, borderValue=0)
        s = cv2.boxFilter(rot, -1, (kw, kh), normalize=False, borderType=cv2.BORDER_CONSTANT)
        _, mx, _, loc = cv2.minMaxLoc(s)
        if best is None or mx > best[0]:
            best = (mx, float(a), loc, M, s)
    return best


def _subpixel(s: np.ndarray, loc) -> tuple[float, float]:
    x, y = loc
    dx = dy = 0.0
    if 0 < x < s.shape[1] - 1:
        l, c, r = s[y, x - 1], s[y, x], s[y, x + 1]
        den = l - 2 * c + r
        dx = 0.5 * (l - r) / den if den < 0 else 0.0
    if 0 < y < s.shape[0] - 1:
        u, c, d = s[y - 1, x], s[y, x], s[y + 1, x]
        den = u - 2 * c + d
        dy = 0.5 * (u - d) / den if den < 0 else 0.0
    return x + float(np.clip(dx, -0.5, 0.5)), y + float(np.clip(dy, -0.5, 0.5))


def _coverage_of(blob: np.ndarray, center, size, angle) -> tuple[float, float]:
    rect = np.zeros_like(blob)
    cv2.fillPoly(rect, [cv2.boxPoints((center, size, angle)).astype(np.int32)], 255)
    inter = float(np.count_nonzero(cv2.bitwise_and(rect, blob)))
    return inter / max(1.0, float(np.count_nonzero(rect))), inter / max(1.0, float(np.count_nonzero(blob)))


def fit_known_rect(blob: np.ndarray, init_center: tuple[float, float], init_angle: float,
                   ref_size: tuple[float, float], angle_range: float = 8.0,
                   raw_size: tuple[float, float] | None = None, fast_tol: float = 0.04) -> RectFit:
    """`blob`: máscara uint8 (0/255) de UNA mancha, a resolución completa del cuadro.

    Busca centro y ángulo del rectángulo de tamaño `ref_size` (px a resolución completa).
    Camino rápido: si el rectángulo mínimo de la mancha ya mide como la referencia (±fast_tol),
    no hay nada pegado: se usa su centro y ángulo directamente."""
    L, S = float(ref_size[0]), float(ref_size[1])
    if not np.any(blob):
        return RectFit(init_center, (L, S), init_angle, 0.0, 0.0)
    if raw_size is not None and abs(raw_size[0] / L - 1) <= fast_tol and abs(raw_size[1] / S - 1) <= fast_tol:
        cov, fill = _coverage_of(blob, init_center, (L, S), init_angle)
        return RectFit((float(init_center[0]), float(init_center[1])), (L, S), _norm_angle(init_angle), cov, fill)
    # 1) búsqueda gruesa a 1/4 de resolución, pasos de 1.5°
    canvas, _, _ = _prepare(blob, L, 0.25)
    coarse = _search(canvas, np.arange(init_angle - angle_range, init_angle + angle_range + 1e-6, 1.5),
                     max(1, int(round(L * 0.25))), max(1, int(round(S * 0.25))))
    # 2) refinamiento a 1/2 resolución alrededor del mejor ángulo
    canvas, blob_area, (x0, y0, ox, oy, sx, sy) = _prepare(blob, L, 0.5)
    kw, kh = max(1, int(round(L * 0.5))), max(1, int(round(S * 0.5)))
    mx, a, loc, M, s = _search(canvas, coarse[1] + np.arange(-1.0, 1.01, 0.25), kw, kh)
    px, py = _subpixel(s, loc)
    if kw % 2 == 0:
        px -= 0.5   # el filtro de caja ancla ventanas pares medio píxel a la derecha
    if kh % 2 == 0:
        py -= 0.5
    Minv = cv2.invertAffineTransform(M)
    cx_c = Minv[0, 0] * px + Minv[0, 1] * py + Minv[0, 2]
    cy_c = Minv[1, 0] * px + Minv[1, 1] * py + Minv[1, 2]
    cx = (cx_c - ox + 0.5) * sx - 0.5 + x0
    cy = (cy_c - oy + 0.5) * sy - 0.5 + y0
    return RectFit((float(cx), float(cy)), (L, S), _norm_angle(a),
                   coverage=float(mx / (kw * kh)), fill=float(mx / max(blob_area, 1e-6)))


def blob_mask(shape: tuple[int, int], contour: np.ndarray) -> np.ndarray:
    m = np.zeros(shape[:2], np.uint8)
    cv2.drawContours(m, [contour], -1, 255, -1)
    return m
