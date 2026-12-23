"""Entrenamiento por SKU (solo con imágenes sanas) y medición honesta del modelo.

Procedimiento:
1. Muestras `good`+`train` -> entrenamiento (más su versión girada 180° si rot180_augment).
2. Validación cruzada en K partes sobre las de entrenamiento: cada imagen se puntúa con un banco
   que NO la contiene (puntaje "fuera de muestra"). El umbral base es el cuantil
   `threshold_quantile` de esos puntajes; el umbral efectivo agrega el margen del SKU.
3. Con cada imagen excluida se generan también defectos SINTÉTICOS (solo verificación de sensibilidad).
4. Banco final con todas las imágenes de entrenamiento.
5. Muestras `good`+`test` (nunca vistas) -> tasa de falso rechazo medida.
   Muestras `defect` reales (si existen) -> recall real.
Un trabajo a la vez (la GPU tiene 3 GB). Cada entrenamiento crea una versión nueva.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
import traceback
from dataclasses import dataclass, field

import numpy as np
import torch
from sqlalchemy import func, select

from inspection.anomaly.features import FeatureExtractor
from inspection.anomaly.patchcore import PatchCoreModel, build_bank
from inspection.anomaly.synthetic import SYNTHETIC_TYPES, apply_synthetic
from inspection.core.config import SystemConfig
from inspection.datasets import base_group
from inspection.engine.models import ModelRegistry, effective_threshold, save_artifact
from inspection.storage import Database, DataPaths, ModelVersion, Sample, Sku, read_image
from inspection.storage.db import now
from inspection.vision.pipeline import PIPELINE_VERSION

log = logging.getLogger(__name__)


@dataclass
class Job:
    id: int
    sku_id: int
    activate: bool
    status: str = "queued"          # queued | running | done | failed
    stage: str = "en cola"
    progress: float = 0.0
    model_version_id: int | None = None
    error: str = ""
    created: float = field(default_factory=time.time)
    timings: dict = field(default_factory=dict)
    finished: float | None = None

    def to_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if not k.startswith("_")}


def evaluate(metrics: dict, threshold: float) -> dict:
    """Tasas para un umbral dado, a partir de los puntajes guardados (sin reentrenar)."""
    def rate(items, above=True):
        if not items:
            return None
        hits = sum(1 for it in items if (it["score"] > threshold) == above)
        return {"rate": hits / len(items), "hits": hits, "n": len(items)}

    synth = {}
    for t in SYNTHETIC_TYPES:
        synth[t] = rate([x for x in metrics.get("synthetic", []) if x["type"] == t])
    return {
        "threshold": threshold,
        "false_reject_test": rate(metrics.get("test_good", [])),             # medido, imágenes no vistas
        "false_reject_cv": rate(metrics.get("oof", [])),                     # sesgado: el umbral sale de aquí
        "recall_real_defects": rate(metrics.get("defect", [])),
        "synthetic_detection": synth,                                        # SINTÉTICO
    }


def make_folds(groups: list[str], k: int) -> list[list[int]]:
    """Particiones para validación cruzada que no separan imágenes casi idénticas.

    Si hay al menos k fuentes distintas (capturas, videos), cada fuente queda entera en una parte.
    Si no (p.ej. un único video), se usan bloques contiguos en el tiempo, no intercalados: así los
    frames vecinos (casi iguales) no quedan uno en el banco y otro evaluado.
    """
    n = len(groups)
    k = max(2, min(k, n))
    uniq = list(dict.fromkeys(groups))
    if len(uniq) >= k:
        gfold = {g: i % k for i, g in enumerate(uniq)}
        folds = [[i for i in range(n) if gfold[groups[i]] == f] for f in range(k)]
    else:
        folds = [list(map(int, c)) for c in np.array_split(np.arange(n), k)]
    return [f for f in folds if f]


class TrainingManager:
    def __init__(self, cfg: SystemConfig, db: Database, paths: DataPaths, registry: ModelRegistry,
                 extractor_factory, datasets=None) -> None:
        self.datasets = datasets   # DatasetService: regenera recortes con el procesamiento actual
        self.cfg = cfg
        self.db = db
        self.paths = paths
        self.registry = registry
        self._extractor_factory = extractor_factory
        self._jobs: dict[int, Job] = {}
        self._q: queue.Queue[Job | None] = queue.Queue()
        self._lock = threading.Lock()
        self._next = 1
        self._thread = threading.Thread(target=self._loop, name="trainer", daemon=True)
        self._thread.start()

    # ---- API ----
    def submit(self, sku_id: int, activate: bool = True) -> Job:
        with self._lock:
            for j in self._jobs.values():
                if j.sku_id == sku_id and j.status in ("queued", "running"):
                    return j  # ya hay uno en curso para este SKU
            job = Job(self._next, sku_id, activate)
            self._next += 1
            self._jobs[job.id] = job
        self._q.put(job)
        return job

    def get(self, job_id: int) -> Job | None:
        return self._jobs.get(job_id)

    def list(self) -> list[Job]:
        return sorted(self._jobs.values(), key=lambda j: -j.id)[:50]

    def active_for(self, sku_id: int) -> Job | None:
        for j in self._jobs.values():
            if j.sku_id == sku_id and j.status in ("queued", "running"):
                return j
        return None

    def stop(self) -> None:
        self._q.put(None)

    # ---- trabajo ----
    def _loop(self) -> None:
        while True:
            job = self._q.get()
            if job is None:
                return
            job.status = "running"
            try:
                self._train(job)
                job.status, job.stage, job.progress = "done", "listo", 1.0
            except Exception as exc:  # noqa: BLE001
                log.exception("Entrenamiento fallido (SKU %s)", job.sku_id)
                job.status, job.error = "failed", str(exc)
                if job.model_version_id:
                    with self.db.session() as s:
                        mv = s.get(ModelVersion, job.model_version_id)
                        mv.status, mv.error, mv.finished_at = "failed", f"{exc}\n{traceback.format_exc()[-2000:]}", now()
            finally:
                job.finished = time.time()

    def _reference_size(self, train: list[Sample]) -> tuple[float, float] | None:
        """Largo y ancho del SKU: mediana de las manchas de sus muestras sanas de entrenamiento.

        La mediana es robusta a algunas fotos con sombra o mano. Sin al menos 3 medidas, no se ajusta."""
        if not self.cfg.normalization.fit_known_size:
            return None
        dims = [(x.length_px, x.width_px) for x in train if x.segmented and x.source_path and x.length_px]
        if len(dims) < 3:
            return None
        L = float(np.median([d[0] for d in dims]))
        W = float(np.median([d[1] for d in dims]))
        return (round(L, 1), round(W, 1))

    @staticmethod
    def _size_reference(qs: list[dict]) -> dict | None:
        """Tamaño del SKU para el control de faltantes/excedentes: mediana del área y del largo de la mancha
        en las sanas de entrenamiento y, POR MEDIDA, el rango de cocientes (medida / mediana) visto en ellas:
        cuánto varía un producto SANO. Sin al menos 3 medidas: None (control desactivado)."""
        pts = [(q["raw_area_px"], q["raw_length_px"]) for q in qs
               if q.get("raw_area_px") and q.get("raw_length_px") and not q.get("touches_border")]
        if len(pts) < 3:
            return None
        area = float(np.median([p[0] for p in pts]))
        length = float(np.median([p[1] for p in pts]))
        ra = [a / area for a, _ in pts]
        rl = [ln / length for _, ln in pts]
        ratios = [min(x, y) for x, y in zip(ra, rl)]
        r4 = lambda v: round(float(v), 4)  # noqa: E731
        return {"area_px": round(area, 1), "length_px": round(length, 1), "n": len(pts),
                "min_ratio": r4(min(ratios)), "ratios": [r4(r) for r in ratios],
                "min_area_ratio": r4(min(ra)), "min_length_ratio": r4(min(rl)), "max_length_ratio": r4(max(rl))}

    def _recrop_all(self, job: Job, samples: list[Sample], ref_size):
        """Recortes con el procesamiento actual. Devuelve ({id: recorte}, [excluidas con motivo])."""
        crops, excluded = {}, []
        self._quality = {}
        legacy = self.cfg.anomaly.use_legacy_crops
        for i, x in enumerate(samples):
            self._stage(job, "reprocesando muestras", 0.03 + 0.02 * i / max(1, len(samples)))
            crop, reason, q = (self.datasets.recrop(x, ref_size) if self.datasets else (None, "sin_original", {}))
            if crop is None and reason == "sin_original" and legacy:
                crop, q = read_image(self.paths.abs(x.crop_path)), {"legacy": True}
            if crop is None:
                excluded.append({"sample_id": x.id, "label": x.label, "split": x.split, "reason": reason})
                continue
            crops[x.id] = crop
            self._quality[x.id] = q
            if x.source_path:
                from inspection.storage import write_image
                write_image(self.paths.abs(x.crop_path), crop)   # la galería muestra lo que ve el modelo
        with self.db.session() as s:
            for sid, q in self._quality.items():
                smp = s.get(Sample, sid)
                if smp is not None and smp.source_path:
                    smp.pipeline, smp.quality = PIPELINE_VERSION, q
        return crops, excluded

    def _stage(self, job: Job, stage: str, progress: float) -> None:
        t = time.perf_counter()
        if job.stage != stage:
            if getattr(job, "_t_stage", None) is not None:
                job.timings[job.stage] = round(job.timings.get(job.stage, 0) + t - job._t_stage, 2)
            job._t_stage = t
        job.stage, job.progress = stage, round(progress, 3)

    def _train(self, job: Job) -> None:
        cfg, acfg = self.cfg, self.cfg.anomaly
        t_start = time.time()
        self._stage(job, "cargando imágenes", 0.02)
        with self.db.session() as s:
            sku = s.get(Sku, job.sku_id)
            if sku is None:
                raise ValueError("SKU inexistente")
            samples = list(s.scalars(select(Sample).where(Sample.sku_id == sku.id).order_by(Sample.id)))
            version = (s.scalar(select(func.max(ModelVersion.version)).where(ModelVersion.sku_id == sku.id)) or 0) + 1
            train = [x for x in samples if x.label == "good" and x.split == "train"]
            test_good = [x for x in samples if x.label == "good" and x.split == "test"]
            defects = [x for x in samples if x.label == "defect"]
            if len(train) < acfg.min_train_samples:
                raise ValueError(f"Se necesitan al menos {acfg.min_train_samples} imágenes sanas de entrenamiento "
                                 f"(hay {len(train)})")
            mv = ModelVersion(sku_id=sku.id, version=version, status="training", n_train=len(train),
                              params={"anomaly": acfg.model_dump(), "normalization": cfg.normalization.model_dump()})
            s.add(mv)
            s.flush()
            job.model_version_id = mv.id
            sku_snapshot = Sku(threshold_margin=sku.threshold_margin, threshold_override=sku.threshold_override)

        # ---- tamaño de referencia del SKU y regeneración de recortes ----
        self._stage(job, "reprocesando muestras", 0.03)
        ref_size = self._reference_size(train)
        crops, excluded = self._recrop_all(job, train + test_good + defects, ref_size)
        n_excl_train = sum(1 for x in train if x.id not in crops)
        train = [x for x in train if x.id in crops]
        test_good = [x for x in test_good if x.id in crops]
        defects = [x for x in defects if x.id in crops]
        if len(train) < acfg.min_train_samples:
            raise ValueError(f"Tras reprocesar quedan {len(train)} imágenes sanas de entrenamiento utilizables "
                             f"(mínimo {acfg.min_train_samples}; {n_excl_train} excluidas). Cargue más fotos.")
        with self.db.session() as s:
            s.get(ModelVersion, job.model_version_id).n_train = len(train)
        load = lambda xs: [crops[x.id] for x in xs]  # noqa: E731
        train_imgs, test_imgs, defect_imgs = load(train), load(test_good), load(defects)
        crop_hw = train_imgs[0].shape[:2]
        fills = [q for q in (self._quality.get(x.id, {}).get("fill") for x in train) if q is not None]
        fill_ref = float(min(fills)) if len(fills) >= 3 else None   # menor relleno visto en sanas
        size_ref = self._size_reference([self._quality.get(x.id, {}) for x in train])
        sharp_ref = float(np.median([q for q in (self._quality.get(x.id, {}).get("sharpness") for x in train) if q]
                                    or [0.0])) or None

        ext: FeatureExtractor = self._extractor_factory()
        dev = ext.device
        aug = acfg.rot180_augment

        def feats(imgs, base, span):
            return ext.extract_batched(imgs, acfg.batch_size,
                                       lambda i, n: self._stage(job, "extrayendo características", base + span * i / n))

        self._stage(job, "extrayendo características", 0.05)
        P_tr, G_tr = feats(train_imgs, 0.05, 0.15)
        if aug:
            P_rot, G_rot = feats([np.ascontiguousarray(im[::-1, ::-1]) for im in train_imgs], 0.2, 0.1)
        else:
            P_rot, G_rot = P_tr[:0], G_tr[:0]
        n = len(train_imgs)

        # ---- banco final (con dueño de cada parche) ----
        self._stage(job, "construyendo banco de memoria", 0.3)
        owners = torch.arange(n)
        bank, bank_owner = build_bank(torch.cat([P_tr, P_rot]) if aug else P_tr,
                                      torch.cat([owners, owners]) if aug else owners, acfg.max_bank_patches, dev)

        # ---- validación cruzada (puntajes fuera de muestra + defectos sintéticos) ----
        folds = make_folds([x.group_key for x in train], acfg.cv_folds)
        k = len(folds)
        oof = np.zeros(n)
        synth: list[dict] = []
        for fi, hold in enumerate(folds):
            self._stage(job, f"validación cruzada {fi + 1}/{k}", 0.4 + 0.4 * fi / k)
            keep_rows = ~torch.isin(bank_owner, torch.tensor(hold))
            pc = PatchCoreModel(bank[keep_rows], crop_hw, acfg.blur_sigma, dev)
            for r, i in zip(pc.score(P_tr[hold].to(dev).float(), acfg.edge_ignore_frac), hold):
                oof[i] = r.score
            syn_imgs, syn_meta = [], []
            for i in hold:
                for ti, t in enumerate(SYNTHETIC_TYPES):
                    syn_imgs.append(apply_synthetic(train_imgs[i], t, seed=1000 * i + ti))
                    syn_meta.append((train[i].id, t))
            for b in range(0, len(syn_imgs), acfg.batch_size):
                p, _ = ext.extract(syn_imgs[b:b + acfg.batch_size])
                for r, (sid, t) in zip(pc.score(p, acfg.edge_ignore_frac), syn_meta[b:b + acfg.batch_size]):
                    synth.append({"sample_id": sid, "type": t, "score": round(r.score, 5)})
            pc.release()
            del pc

        final = PatchCoreModel(bank, crop_hw, acfg.blur_sigma, dev)
        thr_base = float(np.quantile(oof, acfg.threshold_quantile))

        self._stage(job, "evaluando con imágenes no vistas", 0.85)
        t_inf = time.perf_counter()

        def score_imgs(imgs):
            out = []
            for b in range(0, len(imgs), acfg.batch_size):
                p, _ = ext.extract(imgs[b:b + acfg.batch_size])
                out += [r.score for r in final.score(p, acfg.edge_ignore_frac)]
            return out

        test_scores = score_imgs(test_imgs)
        defect_scores = score_imgs(defect_imgs)
        n_inf = len(test_imgs) + len(defect_imgs)
        infer_ms = (time.perf_counter() - t_inf) * 1000 / n_inf if n_inf else None
        final.release()

        # ---- identificación de SKU: similitud dejar-uno-fuera dentro del propio SKU ----
        G_all = torch.cat([G_tr, G_rot]).float() if aug else G_tr.float()
        sims = G_tr.float() @ G_all.T
        for i in range(n):
            sims[i, i] = -1
            if aug:
                sims[i, n + i] = -1
        loo = sims.max(dim=1).values.numpy() if n > 1 else np.array([1.0])

        train_groups = {base_group(x.group_key) for x in train}
        metrics = {
            "n_train": n, "n_test_good": len(test_good), "n_defect": len(defects),
            "threshold_quantile": acfg.threshold_quantile, "threshold_base": thr_base,
            "oof": [{"sample_id": x.id, "score": round(float(v), 5)} for x, v in zip(train, oof)],
            "test_good": [{"sample_id": x.id, "score": round(v, 5)} for x, v in zip(test_good, test_scores)],
            "defect": [{"sample_id": x.id, "score": round(v, 5)} for x, v in zip(defects, defect_scores)],
            "synthetic": synth,
            "test_shares_source_with_train": any(base_group(x.group_key) in train_groups for x in test_good),
            "loo_similarities": [round(float(v), 4) for v in loo],
            "loo_min_similarity": float(loo.min()),
            "bank_size": int(bank.shape[0]), "crop_hw": list(crop_hw), "device": dev.type,
            "train_seconds": round(time.time() - t_start, 1), "stage_seconds": dict(job.timings),
            "infer_ms_per_image": round(infer_ms, 1) if infer_ms else None,
            "pipeline": PIPELINE_VERSION, "ref_size": list(ref_size) if ref_size else None,
            "sharpness_ref": sharp_ref, "fill_ref": fill_ref, "size_ref": size_ref, "excluded": excluded,
        }
        thr = effective_threshold(sku_snapshot, thr_base, cfg)
        metrics["at_training"] = evaluate(metrics, thr)

        path = self.paths.model_file(job.sku_id, version)
        save_artifact(path, {
            "sku_id": job.sku_id, "version": version, "backbone": acfg.backbone, "feature_dim": acfg.feature_dim,
            "crop_hw": list(crop_hw), "blur_sigma": acfg.blur_sigma, "bank": bank,
            "threshold_base": thr_base, "descriptors": G_all.half(), "loo_min_similarity": float(loo.min()),
            "pipeline": PIPELINE_VERSION, "ref_size": list(ref_size) if ref_size else None, "sharpness_ref": sharp_ref,
            "fill_ref": fill_ref, "size_ref": size_ref,
        })
        with self.db.session() as s:
            mv = s.get(ModelVersion, job.model_version_id)
            mv.status, mv.path, mv.metrics, mv.threshold_base, mv.finished_at = (
                "ready", self.paths.rel(path), metrics, thr_base, now())
            if job.activate:
                s.get(Sku, job.sku_id).active_model_id = mv.id
        if job.activate:
            self.registry.reload(job.sku_id)
        log.info("SKU %s v%d entrenado en %.1fs (umbral base %.4f)", job.sku_id, version,
                 time.time() - t_start, thr_base)
