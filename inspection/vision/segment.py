"""Segmentación de productos sobre banda blanca con iluminación controlada.

No requiere etiquetas: cada píxel se compara con el color esperado de la banda (en Lab).
El fondo esperado es (a) la imagen de referencia de la banda vacía, si se capturó desde
Calibración, o (b) una superficie cuadrática ajustada a los bordes de la imagen, que compensa
el viñeteado de la webcam. Productos tocando el borde del cuadro se marcan `touches_border`:
se rastrean pero no se inspeccionan (están incompletos).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from inspection.core.config import SegmentationConfig


@dataclass
class Detection:
    center: tuple[float, float]
    size: tuple[float, float]       # (largo, ancho) en px, largo >= ancho
    angle: float                    # grados del lado largo, en (-90, 90]
    bbox: tuple[int, int, int, int]  # x, y, w, h
    area: float
    touches_border: bool
    contour: np.ndarray = field(repr=False)

    @property
    def length_px(self) -> float:
        return self.size[0]

    @property
    def width_px(self) -> float:
        return self.size[1]

    def rect_dict(self) -> dict:
        return {"cx": round(self.center[0], 1), "cy": round(self.center[1], 1),
                "length": round(self.size[0], 1), "width": round(self.size[1], 1),
                "angle": round(self.angle, 2), "bbox": list(self.bbox)}


def canonical_rect(rect) -> tuple[tuple[float, float], tuple[float, float], float]:
    """minAreaRect -> (centro, (largo, ancho), ángulo del lado largo en (-90, 90])."""
    (cx, cy), (w, h), a = rect
    if w < h:
        w, h = h, w
        a += 90.0
    while a > 90.0:
        a -= 180.0
    while a <= -90.0:
        a += 180.0
    return (float(cx), float(cy)), (float(w), float(h)), float(a)


_GRID_CACHE: dict[tuple[int, int], np.ndarray] = {}


def _grid(h: int, w: int) -> np.ndarray:
    g = _GRID_CACHE.get((h, w))
    if g is None:
        gy, gx = np.mgrid[0:h, 0:w]
        gxn, gyn = gx / w - 0.5, gy / h - 0.5
        g = np.stack([np.ones_like(gxn), gxn, gyn, gxn * gxn, gyn * gyn, gxn * gyn], -1).astype(np.float32)
        _GRID_CACHE[(h, w)] = g
    return g


def _fit_border_background(lab: np.ndarray, strip: int = 6) -> np.ndarray:
    """Ajusta por canal una superficie cuadrática a la franja del borde (robusta a productos en el borde)."""
    h, w = lab.shape[:2]
    mask = np.zeros((h, w), bool)
    mask[:strip], mask[-strip:], mask[:, :strip], mask[:, -strip:] = True, True, True, True
    ys, xs = np.nonzero(mask)
    xn, yn = xs / w - 0.5, ys / h - 0.5
    A = np.stack([np.ones_like(xn), xn, yn, xn * xn, yn * yn, xn * yn], 1)
    G = _grid(h, w)
    out = np.empty_like(lab, dtype=np.float32)
    for c in range(3):
        v = lab[ys, xs, c].astype(np.float64)
        keep = np.ones(len(v), bool)
        for _ in range(3):  # descartar píxeles del borde que son producto, no banda
            coef, *_ = np.linalg.lstsq(A[keep], v[keep], rcond=None)
            res = v - A @ coef
            sd = max(res[keep].std(), 1.0)
            keep = np.abs(res) < 2.5 * sd
            if keep.sum() < 50:
                break
        out[..., c] = G @ coef.astype(np.float32)
    return out


class BeltSegmenter:
    def __init__(self, cfg: SegmentationConfig, reference: np.ndarray | None = None) -> None:
        self.cfg = cfg
        self._ref_bgr = reference
        self._ref_cache: tuple[tuple[int, int], np.ndarray] | None = None

    @property
    def has_reference(self) -> bool:
        return self._ref_bgr is not None

    def set_reference(self, reference: np.ndarray | None) -> None:
        self._ref_bgr = reference
        self._ref_cache = None

    def _background(self, lab_small: np.ndarray) -> np.ndarray:
        h, w = lab_small.shape[:2]
        if self._ref_bgr is not None:
            if self._ref_cache is None or self._ref_cache[0] != (w, h):
                ref = cv2.resize(self._ref_bgr, (w, h), interpolation=cv2.INTER_AREA)
                ref = cv2.GaussianBlur(ref, (0, 0), 3)
                self._ref_cache = ((w, h), cv2.cvtColor(ref, cv2.COLOR_BGR2LAB).astype(np.float32))
            return self._ref_cache[1]
        return _fit_border_background(lab_small)

    def distance_map(self, img: np.ndarray) -> np.ndarray:
        """Distancia de color al fondo, en la resolución reducida (float32)."""
        d = self.cfg.downscale
        small = cv2.resize(img, (img.shape[1] // d, img.shape[0] // d), interpolation=cv2.INTER_AREA)
        small = cv2.GaussianBlur(small, (0, 0), 1.0)
        lab = cv2.cvtColor(small, cv2.COLOR_BGR2LAB).astype(np.float32)
        diff = lab - self._background(lab)
        diff[..., 0] *= self.cfg.l_weight
        return np.sqrt((diff * diff).sum(-1))

    def mask(self, img: np.ndarray) -> np.ndarray:
        """Máscara binaria (uint8 0/255) a resolución completa."""
        dist = self.distance_map(img)
        m = (dist > self.cfg.threshold).astype(np.uint8) * 255
        k = max(1, self.cfg.morph_kernel // self.cfg.downscale) | 1
        ker = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN, ker)
        m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, ker, iterations=2)
        cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        filled = np.zeros_like(m)
        cv2.drawContours(filled, cnts, -1, 255, -1)  # rellenar huecos (etiquetas claras dentro del envase)
        return cv2.resize(filled, (img.shape[1], img.shape[0]), interpolation=cv2.INTER_NEAREST)

    @property
    def reference_image(self) -> np.ndarray | None:
        return self._ref_bgr

    def segment(self, img: np.ndarray) -> list[Detection]:
        return self.segment_mask(self.mask(img), img.shape[:2])

    def segment_mask(self, m: np.ndarray, shape: tuple[int, int]) -> list[Detection]:
        h, w = shape[:2]
        cnts, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        total = float(h * w)
        dets: list[Detection] = []
        bm = self.cfg.border_margin_px
        for c in cnts:
            area = float(cv2.contourArea(c))
            if area < self.cfg.min_area_frac * total or area > self.cfg.max_area_frac * total:
                continue
            x, y, bw, bh = cv2.boundingRect(c)
            center, size, angle = canonical_rect(cv2.minAreaRect(c))
            touches = x <= bm or y <= bm or x + bw >= w - bm or y + bh >= h - bm
            dets.append(Detection(center, size, angle, (x, y, bw, bh), area, touches, c))
        dets.sort(key=lambda d: (d.center[0], d.center[1]))
        return dets
