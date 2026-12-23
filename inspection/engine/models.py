"""Artefacto de modelo por SKU y registro de modelos activos.

Cada versión se guarda en `data/skus/<sku>/models/vNNN.pt` y nunca se sobreescribe. El registro
carga solo las versiones ACTIVAS de cada SKU; activar otra versión no toca a los demás SKUs.
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from pathlib import Path

import torch
from sqlalchemy import select

from inspection.anomaly.patchcore import PatchCoreModel
from inspection.core.config import SystemConfig
from inspection.storage import Database, DataPaths, ModelVersion, Sku

log = logging.getLogger(__name__)
FORMAT_VERSION = 1


@dataclass
class SkuModel:
    sku_id: int
    sku_code: str
    model_version_id: int
    version: int
    patchcore: PatchCoreModel
    threshold_base: float
    threshold: float               # umbral efectivo (override o base·(1+margen))
    edge_ignore_frac: float
    descriptors: torch.Tensor      # [n, G] normalizados, en CPU
    loo_min_similarity: float
    ref_size: tuple[float, float] | None = None   # largo x ancho del SKU (px); None = modelo anterior al ajuste
    sharpness_ref: float | None = None            # nitidez mediana de sus recortes de entrenamiento
    pipeline: int = 1
    fill_ref: float | None = None                 # menor "relleno" de la mancha en sanas de entrenamiento
    size_ref: dict | None = None                  # área/largo de referencia y variación en sanas (control de tamaño)


def save_artifact(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError(f"La versión de modelo ya existe y no se sobreescribe: {path}")
    tmp = path.with_suffix(".tmp")
    torch.save({"format": FORMAT_VERSION, **payload}, tmp)
    tmp.replace(path)


def effective_threshold(sku: Sku, threshold_base: float, cfg: SystemConfig) -> float:
    if sku.threshold_override is not None:
        return float(sku.threshold_override)
    margin = sku.threshold_margin if sku.threshold_margin is not None else cfg.anomaly.default_margin
    return float(threshold_base * (1.0 + margin))


class ModelRegistry:
    def __init__(self, cfg: SystemConfig, db: Database, paths: DataPaths, device: torch.device) -> None:
        self.cfg = cfg
        self.db = db
        self.paths = paths
        self.device = device
        self._models: dict[int, SkuModel] = {}
        self._lock = threading.Lock()
        self.generation = 0  # cambia cada vez que se recarga algo (para invalidar cachés)

    def reload_all(self) -> None:
        with self.db.session() as s:
            ids = [sku.id for sku in s.scalars(select(Sku))]
        with self._lock:
            for m in self._models.values():
                m.patchcore.release()
            self._models.clear()
        for i in ids:
            self.reload(i)

    def reload(self, sku_id: int) -> SkuModel | None:
        with self.db.session() as s:
            sku = s.get(Sku, sku_id)
            mv = s.get(ModelVersion, sku.active_model_id) if sku and sku.active_model_id else None
            model = None
            if sku and mv and mv.status == "ready":
                try:
                    model = self._load(sku, mv)
                except Exception:  # noqa: BLE001
                    log.exception("No se pudo cargar el modelo %s del SKU %s", mv.id, sku.code)
        with self._lock:
            old = self._models.pop(sku_id, None)
            if old:
                old.patchcore.release()
            if model:
                self._models[sku_id] = model
            self.generation += 1
        return model

    def _load(self, sku: Sku, mv: ModelVersion) -> SkuModel:
        data = torch.load(self.paths.abs(mv.path), map_location="cpu", weights_only=True)
        if data.get("format") != FORMAT_VERSION:
            raise ValueError("Formato de modelo no soportado")
        pc = PatchCoreModel(data["bank"], tuple(data["crop_hw"]), float(data["blur_sigma"]), self.device)
        edge = sku.edge_ignore_frac if sku.edge_ignore_frac is not None else self.cfg.anomaly.edge_ignore_frac
        return SkuModel(
            sku_id=sku.id, sku_code=sku.code, model_version_id=mv.id, version=mv.version, patchcore=pc,
            threshold_base=float(data["threshold_base"]),
            threshold=effective_threshold(sku, float(data["threshold_base"]), self.cfg),
            edge_ignore_frac=edge, descriptors=data["descriptors"].float(),
            loo_min_similarity=float(data["loo_min_similarity"]),
            ref_size=tuple(data["ref_size"]) if data.get("ref_size") else None,
            sharpness_ref=data.get("sharpness_ref"), pipeline=int(data.get("pipeline", 1)),
            fill_ref=data.get("fill_ref"), size_ref=data.get("size_ref"),
        )

    def get(self, sku_id: int) -> SkuModel | None:
        with self._lock:
            return self._models.get(sku_id)

    def all(self) -> list[SkuModel]:
        with self._lock:
            return list(self._models.values())
