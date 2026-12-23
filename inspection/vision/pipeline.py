"""Procesamiento de imagen ÚNICO para muestras, entrenamiento e inspección.

Lo que entrena el modelo y lo que se inspecciona pasan exactamente por este mismo camino:

  cuadro -> segmentación (banda blanca) -> por cada mancha:
     1. ajuste del rectángulo de tamaño conocido del SKU (fit.py), si el SKU ya tiene referencia
     2. validación: rectángulo completo dentro del cuadro y suficientemente cubierto
     3. recorte normalizado (rotación + escala fijas)
     4. corrección fotométrica contra la banda vacía de referencia (compensa la exposición y el
        balance de blancos automáticos de la webcam, que no se pueden fijar)
     5. medidas de calidad: nitidez, cobertura, relleno, ganancia fotométrica, centrado

Cada mancha que no se puede inspeccionar lleva un MOTIVO explícito (constantes REASON_*).
Versión del procesamiento: PIPELINE_VERSION (cambiarla obliga a reentrenar; el entrenamiento
regenera los recortes desde las imágenes originales).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import cv2
import numpy as np

from inspection.core.config import NormalizationConfig, SegmentationConfig
from inspection.vision.fit import RectFit, _coverage_of, blob_mask, fit_known_rect
from inspection.vision.normalize import warp_rect
from inspection.vision.segment import BeltSegmenter, Detection

PIPELINE_VERSION = 2

REASON_BORDER = "borde"          # el producto no está completo dentro del cuadro
REASON_SHAPE = "forma"           # la mancha no cubre el rectángulo del SKU (fragmento, parcial, tapado)
REASON_BLUR = "desenfoque"       # cuadro movido (solo en vivo: se prefieren otros cuadros)
REASON_NO_FRAMES = "sin_cuadros"  # el producto pasó sin ningún cuadro utilizable
REASON_OCCLUDED = "obstruido"    # la anomalía está donde algo externo (mano) toca/tapa el producto
REASON_PROTRUSION = "protrusion"  # (defecto) algo del producto sobresale del rectángulo del SKU
REASON_SIZE = "tamaño"           # (defecto) el producto es más chico que el SKU: le falta un pedazo
REASON_OVERSIZE = "excedente"    # (defecto) el producto es más largo que el SKU
SIZE_REASONS = (REASON_SIZE, REASON_OVERSIZE)
REASON_TEXT = {REASON_BORDER: "No estuvo completo dentro del cuadro", REASON_SHAPE: "La forma no coincide con el SKU (fragmento, parcial o tapado)",
               REASON_BLUR: "Imagen movida o desenfocada", REASON_NO_FRAMES: "Sin cuadros utilizables"}


@dataclass
class Candidate:
    det: Detection                   # detección con el rectángulo final (ajustado si hubo referencia)
    raw: Detection                   # detección original de la segmentación
    crop: np.ndarray | None          # None si no se puede inspeccionar
    reason: str | None               # motivo si crop es None
    quality: dict = field(default_factory=dict)
    ref_size: tuple[float, float] | None = None
    intrusion: np.ndarray | None = None   # (crop) zona donde un objeto externo toca o tapa el producto

    @property
    def ok(self) -> bool:
        return self.crop is not None


def sharpness(crop: np.ndarray) -> float:
    """Varianza del laplaciano en gris (mayor = más nítido). Comparable sólo dentro de un SKU."""
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    g = cv2.resize(g, (g.shape[1] // 2, g.shape[0] // 2), interpolation=cv2.INTER_AREA)
    return float(cv2.Laplacian(g, cv2.CV_32F).var())


def belt_gain(img: np.ndarray, ref: np.ndarray | None, det: Detection, fg_mask: np.ndarray,
              ring_px: int = 24, clip: float = 0.35) -> np.ndarray | None:
    """Ganancia por canal (B, G, R) = banda de referencia / banda actual, medida en un anillo
    alrededor del producto que no contiene ningún objeto. None si no hay referencia o datos."""
    if ref is None or ref.shape != img.shape:
        return None
    h, w = img.shape[:2]
    (cx, cy), (L, S), a = det.center, det.size, det.angle
    inner = np.zeros((h, w), np.uint8)
    outer = np.zeros((h, w), np.uint8)
    cv2.fillPoly(inner, [cv2.boxPoints(((cx, cy), (L + 12, S + 12), a)).astype(np.int32)], 255)
    cv2.fillPoly(outer, [cv2.boxPoints(((cx, cy), (L + 12 + 2 * ring_px, S + 12 + 2 * ring_px), a)).astype(np.int32)], 255)
    ring = (outer > 0) & (inner == 0) & (fg_mask == 0)
    if ring.sum() < 300:
        return None
    cur = np.median(img[ring].astype(np.float32), axis=0)
    base = np.median(ref[ring].astype(np.float32), axis=0)
    if np.any(cur < 20):
        return None
    return np.clip(base / cur, 1 - clip, 1 + clip).astype(np.float32)


def apply_gain(crop: np.ndarray, gain: np.ndarray | None) -> np.ndarray:
    if gain is None:
        return crop
    return np.clip(crop.astype(np.float32) * gain[None, None, :], 0, 255).astype(np.uint8)


def _with_rect(raw: Detection, fit: RectFit, inside: bool) -> Detection:
    box = cv2.boxPoints((fit.center, fit.size, fit.angle))
    x0, y0 = np.floor(box.min(0)).astype(int)
    x1, y1 = np.ceil(box.max(0)).astype(int)
    return Detection(fit.center, fit.size, fit.angle, (int(x0), int(y0), int(x1 - x0), int(y1 - y0)),
                     raw.area, not inside, raw.contour)


class ProductExtractor:
    def __init__(self, seg_cfg: SegmentationConfig, norm_cfg: NormalizationConfig, segmenter: BeltSegmenter) -> None:
        self.seg_cfg = seg_cfg
        self.norm_cfg = norm_cfg
        self.segmenter = segmenter

    def extract(self, img: np.ndarray, ref_sizes: list[tuple[float, float]] | None = None,
                fixed_ref: tuple[float, float] | None = None, with_crops: bool = True) -> list[Candidate]:
        """Candidatos para todas las manchas del cuadro.

        fixed_ref: tamaño del SKU declarado (modo fijo). ref_sizes: tamaños de todos los SKU activos
        (modo automático: se usa el más parecido a lo medido). Sin referencias, rectángulo mínimo."""
        nc = self.norm_cfg
        sc = self.segmenter.cfg
        h, w = img.shape[:2]
        fg = self.segmenter.mask(img)
        raws = self.segmenter.segment_mask(fg, (h, w))
        ref_img = self.segmenter.reference_image if nc.photometric else None
        out = []
        for raw in raws:
            ref = fixed_ref or self._nearest(raw, ref_sizes)
            q: dict = {"raw_length_px": round(raw.length_px, 1), "raw_width_px": round(raw.width_px, 1),
                       "raw_area_px": round(float(raw.area), 1), "touches_border": bool(raw.touches_border)}
            if ref is not None and nc.fit_known_size:
                fit = fit_known_rect(blob_mask((h, w), raw.contour), raw.center, raw.angle, ref,
                                     angle_range=nc.fit_angle_range, raw_size=raw.size)
                inside = fit.inside(w, h, sc.border_margin_px)
                det = _with_rect(raw, fit, inside)
                # Cobertura contra la envolvente convexa: una zona clara del envase en el borde (etiqueta
                # blanca sobre banda blanca) deja una muesca en la mancha pero el producto está completo;
                # un fragmento sigue cubriendo sólo su parte. (Medido: etiqueta en un extremo -> 0,73 con
                # la mancha, ~0,99 con la envolvente.)
                hull = np.zeros((h, w), np.uint8)
                cv2.fillPoly(hull, [cv2.convexHull(raw.contour)], 255)
                cov, _ = _coverage_of(hull, fit.center, fit.size, fit.angle)
                fit.coverage = cov
                q.update(coverage=round(cov, 3), fill=round(fit.fill, 3))
                # Producto incompleto o fragmento: la posición del rectángulo es ambigua (muchas posiciones
                # cubren la mancha) -> para seguimiento y dibujo se usa la mancha cruda.
                reason = None
                if not raw.touches_border:
                    # mancha entera a la vista: si no cubre el rectángulo del SKU es un fragmento/parcial/tapado
                    if fit.coverage < nc.min_coverage:
                        reason = REASON_SHAPE
                    elif not inside:
                        reason = REASON_BORDER
                elif not inside or fit.coverage < nc.border_coverage:
                    # la mancha sale del cuadro (producto saliendo, o una mano): sólo se acepta si el
                    # rectángulo queda dentro y casi completamente cubierto (no puede faltar una punta)
                    reason = REASON_BORDER
                if reason:
                    out.append(Candidate(raw, raw, None, reason, q, ref))
                    continue
            else:
                det = raw
                if raw.touches_border:
                    out.append(Candidate(det, raw, None, REASON_BORDER, q, ref))
                    continue
            crop = None
            intrusion = None
            if with_crops:
                crop = warp_rect(img, det.center, det.size, det.angle, nc.crop_width, nc.crop_height, nc.pad_frac)
                if det is not raw and q.get("fill", 1.0) < 0.985:
                    intrusion = self._intrusion(raw, det, (h, w))
                    if intrusion is not None:
                        q["intrusion"] = round(float(intrusion.mean()), 3)
                gain = belt_gain(img, ref_img, det, fg) if ref_img is not None else None
                crop = apply_gain(crop, gain)
                q["gain"] = [round(float(g), 3) for g in gain] if gain is not None else None
                q["sharpness"] = round(sharpness(crop), 1)
            q["center_offset"] = round(float(np.hypot(det.center[0] - w / 2, det.center[1] - h / 2)
                                             / np.hypot(w / 2, h / 2)), 3)
            out.append(Candidate(det, raw, crop if with_crops else np.empty(0), None, q, ref, intrusion))
        return out

    def _intrusion(self, raw: Detection, det: Detection, shape, reach_frac: float = 0.25) -> np.ndarray | None:
        """Parte de la mancha FUERA del rectángulo del SKU (mano, sombra, otro objeto) y la franja del
        producto que puede estar tapando, en coordenadas del recorte. None si no hay nada relevante."""
        nc = self.norm_cfg
        h, w = shape
        blob = blob_mask(shape, raw.contour)
        rect = np.zeros((h, w), np.uint8)
        (cx, cy), (L, S), a = det.center, det.size, det.angle
        cv2.fillPoly(rect, [np.round(cv2.boxPoints(((cx, cy), (L + 6, S + 6), a))).astype(np.int32)], 255)
        outside = cv2.morphologyEx(cv2.bitwise_and(blob, cv2.bitwise_not(rect)), cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
        if outside.sum() / 255 < 0.01 * L * S:
            return None
        reach = max(9, int(reach_frac * S)) | 1   # lo que una mano puede tapar desde su punto de contacto
        zone = cv2.dilate(outside, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * reach + 1, 2 * reach + 1)))
        z = warp_rect(zone, det.center, det.size, det.angle, nc.crop_width, nc.crop_height, nc.pad_frac)
        z = z > 127
        return z if z.any() else None

    @staticmethod
    def _nearest(raw: Detection, ref_sizes):
        if not ref_sizes:
            return None
        # el largo es más estable que el ancho (la sombra y la mano suelen agregar ancho)
        return min(ref_sizes, key=lambda r: abs(raw.length_px / r[0] - 1) + 0.3 * abs(raw.width_px / r[1] - 1))
