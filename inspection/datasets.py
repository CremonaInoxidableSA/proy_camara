"""Alta de muestras de referencia por SKU: desde cámara, archivos subidos, videos o registros.

Cada imagen se segmenta igual que en inspección (misma normalización): lo que se entrena es
exactamente lo que se evaluará. División entrenamiento/prueba por FUENTE (grupo): todas las
muestras de una misma captura o video quedan del mismo lado, para que las imágenes de prueba
no sean casi copias de las de entrenamiento.
"""
from __future__ import annotations

import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from sqlalchemy import select

from inspection.core.config import SystemConfig
from inspection.storage import Database, DataPaths, Sample, read_image, write_image
from inspection.vision.normalize import normalize_whole
from inspection.vision.pipeline import PIPELINE_VERSION, REASON_BORDER, REASON_TEXT, Candidate, ProductExtractor
from inspection.vision.segment import BeltSegmenter


class NoProductFound(ValueError):
    pass


@dataclass
class IngestResult:
    created: list[Sample]
    skipped_border: int
    detections: int


def base_group(group_key: str) -> str:
    return group_key.split("#")[0]


def assign_split(db: Database, sku_id: int, group_key: str, label: str, mode: str, test_fraction: float) -> str:
    if label == "defect":
        return "test"  # los defectos reales nunca entran al banco de entrenamiento
    if mode in ("train", "test"):
        return mode
    with db.session() as s:
        rows = s.execute(select(Sample.group_key, Sample.split).where(
            Sample.sku_id == sku_id, Sample.label == "good")).all()
    same = [sp for g, sp in rows if g == group_key]
    if same:
        return same[0]
    groups: dict[str, str] = {}
    for g, sp in rows:
        groups.setdefault(g, sp)
    n_train = sum(1 for v in groups.values() if v == "train")
    n_test = sum(1 for v in groups.values() if v == "test")
    if n_train >= 2 and n_test < test_fraction * (n_train + n_test + 1):
        return "test"
    return "train"


class DatasetService:
    def __init__(self, cfg: SystemConfig, db: Database, paths: DataPaths, segmenter: BeltSegmenter,
                 extractor: ProductExtractor | None = None, ref_size_for=None) -> None:
        self.cfg = cfg
        self.db = db
        self.paths = paths
        self.segmenter = segmenter
        self.extractor = extractor or ProductExtractor(cfg.segmentation, cfg.normalization, segmenter)
        # tamaño de referencia del SKU (de su modelo activo) para ajustar el rectángulo; None = aún no hay
        self.ref_size_for = ref_size_for or (lambda sku_id: None)

    def candidates(self, img: np.ndarray, sku_id: int, ref_size=None) -> list[Candidate]:
        return self.extractor.extract(img, fixed_ref=ref_size if ref_size is not None else self.ref_size_for(sku_id))

    @staticmethod
    def no_product_message(cands: list[Candidate]) -> str:
        if not cands:
            return "No se detectó ningún producto en la imagen"
        reasons = {c.reason for c in cands}
        if reasons == {REASON_BORDER}:
            return "El producto toca el borde de la imagen: muévalo para que quede completo en cuadro"
        return "Ningún producto utilizable: " + "; ".join(sorted(REASON_TEXT.get(r, r) for r in reasons))

    def ingest_image(self, sku_id: int, img: np.ndarray, *, source: str, group_key: str, source_name: str = "",
                     label: str = "good", split: str = "auto", whole_image: bool = False,
                     save_source: bool = True, near: tuple[float, float] | None = None) -> IngestResult:
        if label not in ("good", "defect"):
            raise ValueError("label debe ser good o defect")
        if whole_image:
            crop = normalize_whole(img, self.cfg.normalization)
            from inspection.vision.pipeline import sharpness
            usable = [Candidate(None, None, crop, None, {"sharpness": round(sharpness(crop), 1)})]
            skipped, n_det = 0, 1
        else:
            cands = self.candidates(img, sku_id)
            if near is not None and cands:   # sólo el producto más cercano a ese punto
                cands = [min(cands, key=lambda c: (c.det.center[0] - near[0]) ** 2 + (c.det.center[1] - near[1]) ** 2)]
            usable = [c for c in cands if c.ok]
            skipped, n_det = len(cands) - len(usable), len(cands)
            if not usable:
                raise NoProductFound(self.no_product_message(cands))
        sp = assign_split(self.db, sku_id, group_key, label, split, self.cfg.anomaly.test_fraction)
        sdir = self.paths.sample_dir(sku_id)
        tag = f"{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        src_rel = ""
        if save_source:
            src = sdir / "sources" / f"{tag}.png"
            write_image(src, img)
            src_rel = self.paths.rel(src)
        created = []
        for i, c in enumerate(usable):
            cp = sdir / f"{tag}_{i}.png"
            write_image(cp, c.crop)
            created.append(Sample(
                sku_id=sku_id, label=label, split=sp, source=source, group_key=group_key, source_name=source_name,
                crop_path=self.paths.rel(cp), source_path=src_rel, segmented=c.det is not None,
                rect=c.det.rect_dict() if c.det else None,
                # largo/ancho CRUDOS de la mancha: de su mediana sale el tamaño de referencia del SKU
                length_px=c.raw.length_px if c.raw else None, width_px=c.raw.width_px if c.raw else None,
                mean_bgr=[round(float(v), 1) for v in c.crop.reshape(-1, 3).mean(0)],
                pipeline=PIPELINE_VERSION, quality={**c.quality, "fitted": c.ref_size is not None},
            ))
        with self.db.session() as s:
            s.add_all(created)
        return IngestResult(created, skipped, n_det)

    def ingest_video(self, sku_id: int, path: Path, *, every_n: int = 10, max_frames: int = 60,
                     label: str = "good", test_tail_frac: float = 0.0, min_change: float = 0.0) -> dict:
        """Extrae frames de un video. `test_tail_frac` > 0 manda el tramo final a prueba (mismo video:
        se marca como fuente compartida y las métricas lo advierten)."""
        cap = cv2.VideoCapture(str(path))
        if not cap.isOpened():
            raise ValueError(f"No se pudo abrir el video {path.name}")
        total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or 0
        group = f"video:{path.name}:{uuid.uuid4().hex[:6]}"
        stats = {"frames_read": 0, "frames_used": 0, "samples": 0, "no_product": 0, "border": 0, "similar": 0,
                 "train": 0, "test": 0}
        idx = -1
        last_crop = None
        tail_start = int(total * (1 - test_tail_frac)) if test_tail_frac > 0 and total else None
        try:
            while stats["frames_used"] < max_frames:
                ok, frame = cap.read()
                if not ok:
                    break
                idx += 1
                stats["frames_read"] += 1
                if idx % every_n:
                    continue
                in_tail = tail_start is not None and idx >= tail_start
                try:
                    if min_change > 0 and last_crop is not None:
                        ok = [c for c in self.candidates(frame, sku_id) if c.ok]
                        if ok and float(np.abs(ok[0].crop.astype(np.int16) - last_crop).mean()) < min_change:
                            stats["similar"] += 1
                            continue
                    r = self.ingest_image(sku_id, frame, source="video", source_name=path.name,
                                          group_key=group + ("#tail" if in_tail else ""), label=label,
                                          split="test" if in_tail else ("train" if label == "good" else "auto"))
                except NoProductFound as exc:
                    stats["border" if "borde" in str(exc) else "no_product"] += 1
                    continue
                stats["frames_used"] += 1
                stats["samples"] += len(r.created)
                for smp in r.created:
                    stats[smp.split] = stats.get(smp.split, 0) + 1
                last_crop = read_image(self.paths.abs(r.created[0].crop_path)).astype(np.int16)
        finally:
            cap.release()
        return stats

    def recrop(self, sample: Sample, ref_size) -> tuple[np.ndarray | None, str | None, dict]:
        """Regenera el recorte de una muestra desde su imagen original con el procesamiento actual.

        Devuelve (recorte, motivo_si_falla, calidad). Sin imagen original: (None, "sin_original", {})."""
        if not sample.source_path:
            return None, "sin_original", {}
        try:
            img = read_image(self.paths.abs(sample.source_path))
        except Exception:  # noqa: BLE001
            return None, "original_ilegible", {}
        if not sample.segmented:
            from inspection.vision.pipeline import sharpness
            crop = normalize_whole(img, self.cfg.normalization)
            return crop, None, {"sharpness": round(sharpness(crop), 1), "fitted": False}
        cands = self.extractor.extract(img, fixed_ref=ref_size)
        if not cands:
            return None, "sin_producto", {}
        rc = sample.rect or {}
        cx, cy = rc.get("cx", img.shape[1] / 2), rc.get("cy", img.shape[0] / 2)
        c = min(cands, key=lambda k: (k.raw.center[0] - cx) ** 2 + (k.raw.center[1] - cy) ** 2)
        if not c.ok:
            return None, c.reason, c.quality
        return c.crop, None, {**c.quality, "fitted": ref_size is not None}

    def delete_sample(self, sample: Sample) -> None:
        for rel in (sample.crop_path,):
            if rel:
                try:
                    self.paths.abs(rel).unlink(missing_ok=True)
                except ValueError:
                    pass
