"""Análisis de recortes normalizados: identificación de SKU + puntaje de anomalía.

Identificación: el descriptor global del recorte se compara (coseno) con los descriptores de
entrenamiento de cada SKU activo; el puntaje de un SKU es el promedio de sus `top_k` más similares.
Si la similitud queda por debajo de la mínima observada en validación (dejar-uno-fuera) del SKU,
menos `unknown_slack`, el producto se declara desconocido: nunca se compara con un SKU ajeno.

Modo fijo: el operador declara qué SKU corre en la línea. Si el producto no se parece a ese SKU
la decisión es `wrong_sku` (rechazo), no `ok`.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field

import cv2
import numpy as np
import torch

from inspection.anomaly.features import FeatureExtractor
from inspection.core.config import SystemConfig
from inspection.engine.models import ModelRegistry, SkuModel
from inspection.vision.pipeline import REASON_OVERSIZE, REASON_SHAPE, REASON_SIZE, Candidate, ProductExtractor
from inspection.vision.segment import BeltSegmenter, Detection

DECISIONS = ("ok", "defect", "unknown_sku", "wrong_sku", "no_model", "not_inspected")
REJECT_DECISIONS = ("defect", "unknown_sku", "wrong_sku", "no_model", "not_inspected")


@dataclass
class CropResult:
    decision: str
    sku_id: int | None = None
    sku_code: str | None = None
    sku_similarity: float | None = None
    sku_margin: float | None = None          # similitud(mejor) - similitud(segundo)
    candidates: list[dict] = field(default_factory=list)
    model_version_id: int | None = None
    score: float | None = None
    threshold: float | None = None
    amap: np.ndarray | None = None
    infer_ms: float = 0.0
    reason: str | None = None       # motivo cuando no se inspeccionó
    quality: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if k != "amap"}


def sku_similarity(glob: torch.Tensor, model: SkuModel, top_k: int) -> float:
    sims = model.descriptors @ glob.cpu().float()
    k = min(top_k, sims.numel())
    return float(sims.topk(k).values.mean())


class Analyzer:
    def __init__(self, cfg: SystemConfig, extractor: FeatureExtractor, registry: ModelRegistry) -> None:
        self.cfg = cfg
        self.extractor = extractor
        self.registry = registry

    def _identify(self, glob: torch.Tensor, models: list[SkuModel]) -> tuple[SkuModel | None, float, float, list]:
        scored = sorted(((sku_similarity(glob, m, self.cfg.sku_id.top_k), m) for m in models),
                        key=lambda t: -t[0])
        cands = [{"sku_id": m.sku_id, "sku_code": m.sku_code, "similarity": round(s, 4),
                  "min_expected": round(m.loo_min_similarity - self.cfg.sku_id.unknown_slack, 4)} for s, m in scored]
        if not scored:
            return None, 0.0, 0.0, cands
        best_s, best = scored[0]
        margin = best_s - scored[1][0] if len(scored) > 1 else 1.0
        return best, best_s, margin, cands

    def analyze_crops(self, crops: list[np.ndarray], sku_mode: str = "auto",
                      fixed_sku_id: int | None = None) -> list[CropResult]:
        if not crops:
            return []
        t0 = time.perf_counter()
        models = self.registry.all()
        if not models:
            return [CropResult("no_model") for _ in crops]
        patches, globs = self.extractor.extract(crops)
        results: list[CropResult] = []
        slack = self.cfg.sku_id.unknown_slack
        for i in range(len(crops)):
            best, sim, margin, cands = self._identify(globs[i], models)
            if sku_mode == "fixed":
                target = self.registry.get(fixed_sku_id) if fixed_sku_id is not None else None
                if target is None:
                    results.append(CropResult("no_model", sku_id=fixed_sku_id, candidates=cands))
                    continue
                tsim = sku_similarity(globs[i], target, self.cfg.sku_id.top_k)
                r = CropResult("ok", target.sku_id, target.sku_code, tsim, tsim - max(
                    [c["similarity"] for c in cands if c["sku_id"] != target.sku_id] or [0.0]), cands)
                model, recognized = target, tsim >= target.loo_min_similarity - slack
            else:
                if best is None or sim < best.loo_min_similarity - slack:
                    results.append(CropResult("unknown_sku", best.sku_id if best else None,
                                              best.sku_code if best else None, sim, margin, cands))
                    continue
                r = CropResult("ok", best.sku_id, best.sku_code, sim, margin, cands)
                model, recognized = best, True
            res = model.patchcore.score(patches[i:i + 1], model.edge_ignore_frac)[0]
            r.score, r.amap, r.threshold = res.score, res.amap, model.threshold
            r.model_version_id = model.model_version_id
            if not recognized:
                r.decision = "wrong_sku"
            else:
                r.decision = "defect" if res.score > model.threshold else "ok"
            results.append(r)
        if self.extractor.device.type == "cuda":
            torch.cuda.synchronize()
        dt = (time.perf_counter() - t0) * 1000 / len(crops)
        for r in results:
            r.infer_ms = round(dt, 1)
        return results

    def apply_checks(self, r: CropResult, intrusion: np.ndarray | None = None) -> CropResult:
        """Controles posteriores al puntaje.

        1. Tamaño: le falta un pedazo o es más largo que el SKU (size_verdict) -> defecto, aunque el puntaje dé bien.
        2. Obstrucción: si el producto da "defecto" pero la anomalía está casi toda donde un objeto
           externo (mano, otro objeto) toca o tapa el producto, no se puede juzgar -> not_inspected.
        3. Protrusión (ver apply_geometry)."""
        if r.decision in ("ok", "defect"):
            why = self.size_verdict(r.quality, self.registry.get(r.sku_id) if r.sku_id is not None else None)
            if why:
                r.decision, r.reason = "defect", why
                return r
        if (r.decision == "defect" and intrusion is not None and r.amap is not None and r.threshold
                and intrusion.shape == r.amap.shape[:2]):
            over = r.amap > r.threshold
            n = int(over.sum())
            if n and (over & intrusion).sum() >= 0.5 * n:
                r.decision, r.reason = "not_inspected", "obstruido"
                return r
        return self.apply_geometry(r)

    def apply_geometry(self, r: CropResult) -> CropResult:
        """Protrusión: algo del producto sobresale del rectángulo del SKU más que en cualquier sana de
        entrenamiento. Sólo si la mancha no toca el borde (una mano entrando desde afuera no cuenta)."""
        q = r.quality or {}
        m = self.registry.get(r.sku_id) if r.sku_id is not None else None
        fill = q.get("fill")
        if (r.decision == "ok" and m is not None and m.fill_ref is not None and fill is not None
                and not q.get("touches_border") and fill < m.fill_ref - self.cfg.normalization.protrusion_margin):
            r.decision, r.reason = "defect", "protrusion"
        return r

    @staticmethod
    def size_limits(m: SkuModel | None) -> dict | None:
        """Referencia de tamaño del SKU con la variación de sus sanas por medida. Modelos entrenados con la
        primera versión del control sólo tienen `min_ratio` (peor de área y largo juntos): se usa para las dos
        medidas, y sin dato de excedente el largo máximo sano se toma como la referencia."""
        sr = getattr(m, "size_ref", None) if m is not None else None
        if not sr:
            return None
        base = float(sr.get("min_ratio", 1.0))
        return {"area_px": sr.get("area_px"), "length_px": sr.get("length_px"),
                "min_area_ratio": float(sr.get("min_area_ratio", base)),
                "min_length_ratio": float(sr.get("min_length_ratio", base)),
                "max_length_ratio": float(sr.get("max_length_ratio", 1.0))}

    @classmethod
    def size_ratios(cls, q: dict | None, m: SkuModel | None) -> dict | None:
        """{area, length}: medida de la mancha / referencia del SKU. None si no se puede medir: modelo sin
        referencia de tamaño (entrenado antes de este control) o producto que toca el borde."""
        lim = cls.size_limits(m)
        q = q or {}
        if not lim or q.get("touches_border"):
            return None
        out = {}
        if q.get("raw_area_px") and lim["area_px"]:
            out["area"] = q["raw_area_px"] / lim["area_px"]
        if q.get("raw_length_px") and lim["length_px"]:
            out["length"] = q["raw_length_px"] / lim["length_px"]
        return out or None

    @classmethod
    def size_ratio(cls, q: dict | None, m: SkuModel | None) -> float | None:
        r = cls.size_ratios(q, m)
        return float(min(r.values())) if r else None

    def size_verdict(self, q: dict | None, m: SkuModel | None, allow_excess: bool = True) -> str | None:
        """REASON_SIZE si le falta un pedazo, REASON_OVERSIZE si es más largo que el SKU, None si está bien
        o no se puede medir. Anota los cocientes en q. Cada límite = lo más extremo visto en las sanas del
        SKU ± la tolerancia: la variación normal del SKU nunca rechaza.

        Faltante: área o largo. Excedente: sólo largo (una mano o una sombra agrandan área y ancho)."""
        r = self.size_ratios(q, m)
        if r is None:
            return None
        lim = self.size_limits(m)
        sc = self.cfg.segmentation
        q["size_ratio"] = round(min(r.values()), 3)
        if "area" in r:
            q["area_ratio"] = round(r["area"], 3)
        if "length" in r:
            q["length_ratio"] = round(r["length"], 3)
        if getattr(sc, "size_check", True):
            tol = sc.size_tolerance
            if r.get("area", 9.0) < lim["min_area_ratio"] - tol or r.get("length", 9.0) < lim["min_length_ratio"] - tol:
                return REASON_SIZE
        if allow_excess and getattr(sc, "size_excess_check", False) and "length" in r:
            if r["length"] > lim["max_length_ratio"] + sc.size_excess_tolerance:
                return REASON_OVERSIZE
        return None

    def size_deficit(self, q: dict | None, m: SkuModel | None) -> bool:
        return self.size_verdict(q, m, allow_excess=False) == REASON_SIZE

    def model_for_candidate(self, c: Candidate, sku_mode: str = "auto", fixed_sku_id: int | None = None):
        """SKU con el que se midió una mancha que no se pudo recortar: el declarado (modo fijo) o aquel
        cuyo rectángulo de referencia se usó en el ajuste (modo automático, el de tamaño más parecido)."""
        if sku_mode == "fixed" and fixed_sku_id is not None:
            return self.registry.get(fixed_sku_id)
        if c.ref_size is None:
            return None
        for m in self.registry.all():
            if m.ref_size and tuple(m.ref_size) == tuple(c.ref_size):
                return m
        return None

    def size_result(self, c: Candidate, sku_mode: str = "auto", fixed_sku_id: int | None = None) -> CropResult | None:
        """Mancha completa a la vista que no cubre el rectángulo del SKU ("forma"): si además es más chica
        que el SKU más allá de la tolerancia, es un producto al que le falta un pedazo -> defecto "tamaño".
        None si no corresponde (sigue siendo "no inspeccionado" con su motivo)."""
        if c.ok or c.reason != REASON_SHAPE:
            return None
        m = self.model_for_candidate(c, sku_mode, fixed_sku_id)
        q = dict(c.quality)
        if m is None or not self.size_deficit(q, m):
            return None
        return CropResult("defect", m.sku_id, m.sku_code, threshold=m.threshold, model_version_id=m.model_version_id,
                          reason=REASON_SIZE, quality=q)

    def ref_sizes(self, sku_mode: str = "auto", fixed_sku_id: int | None = None):
        """(tamaño fijo, lista de tamaños) para el ajuste de rectángulo según el modo."""
        if sku_mode == "fixed" and fixed_sku_id is not None:
            m = self.registry.get(fixed_sku_id)
            return (m.ref_size if m else None), None
        return None, [m.ref_size for m in self.registry.all() if m.ref_size]

    def analyze_image(self, img: np.ndarray, extractor: ProductExtractor, sku_mode: str = "auto",
                      fixed_sku_id: int | None = None, whole_image: bool = False):
        """Devuelve [(Detection | None, recorte | None, CropResult)].

        Las manchas que no se pueden inspeccionar (borde, forma) se devuelven con su motivo."""
        from inspection.vision.normalize import normalize_whole
        from inspection.vision.pipeline import sharpness
        if whole_image:
            crop = normalize_whole(img, self.cfg.normalization)
            r = self.analyze_crops([crop], sku_mode, fixed_sku_id)[0]
            r.quality = {"sharpness": round(sharpness(crop), 1)}
            return [(None, crop, r)]
        fixed, sizes = self.ref_sizes(sku_mode, fixed_sku_id)
        cands = extractor.extract(img, ref_sizes=sizes, fixed_ref=fixed)
        ok = [c for c in cands if c.ok]
        res = self.analyze_crops([c.crop for c in ok], sku_mode, fixed_sku_id)
        out = []
        for c, r in zip(ok, res):
            r.quality = c.quality
            out.append((c.det, c.crop, self.apply_checks(r, c.intrusion)))
        for c in cands:
            if c.ok:
                continue
            sr = self.size_result(c, sku_mode, fixed_sku_id)
            out.append((c.det, None, sr or CropResult("not_inspected", reason=c.reason, quality=c.quality)))
        return out


def heatmap_overlay(crop: np.ndarray, amap: np.ndarray | None, threshold: float | None) -> np.ndarray:
    """Mapa de calor normalizado al umbral: rojo intenso = 2x el umbral. Comparable entre productos."""
    if amap is None or not threshold:
        return crop.copy()
    v = np.clip(amap / (2 * threshold), 0, 1)
    color = cv2.applyColorMap((v * 255).astype(np.uint8), cv2.COLORMAP_JET)
    out = cv2.addWeighted(crop, 0.55, color, 0.45, 0)
    over = (amap > threshold).astype(np.uint8) * 255
    cnts, _ = cv2.findContours(over, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(out, cnts, -1, (255, 255, 255), 2)
    return out


DECISION_COLORS = {"ok": (80, 200, 60), "defect": (40, 40, 230), "unknown_sku": (0, 170, 255),
                   "wrong_sku": (0, 140, 255), "no_model": (160, 160, 160), "not_inspected": (160, 160, 160)}


def draw_detection(img: np.ndarray, det: Detection, label: str, color) -> None:
    box = cv2.boxPoints((det.center, det.size, det.angle)).astype(np.int32)
    cv2.polylines(img, [box], True, color, 2, cv2.LINE_AA)
    x, y = int(det.bbox[0]), max(14, int(det.bbox[1]) - 6)
    (tw, th), _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_SIMPLEX, 0.5, 1)
    cv2.rectangle(img, (x - 2, y - th - 4), (x + tw + 2, y + 3), color, -1)
    cv2.putText(img, label, (x, y), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
