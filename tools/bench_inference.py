"""Mide el tiempo de análisis por producto con el modelo activo y recortes reales de inspecciones.

Compara tamaños de lote (cuadros por pasada de la red) con cuDNN benchmark apagado y encendido.
Uso:  python -m tools.bench_inference [--frames 5] [--reps 20]
Ocupa la GPU unos segundos: si hay una inspección en vivo corriendo, la frena mientras dura.
"""
from __future__ import annotations

import argparse
import statistics
import time
from pathlib import Path

import numpy as np
import torch

from api.app import ROOT
from inspection.anomaly.features import FeatureExtractor
from inspection.core.config import SystemConfig, apply_overrides, load_config
from inspection.engine.analyzer import Analyzer
from inspection.engine.models import ModelRegistry
from inspection.storage import Database, DataPaths, read_image


def crops_from_records(paths: DataPaths, n: int) -> list[np.ndarray]:
    files = sorted(Path(paths.abs("inspections")).glob("*/*_crop.png"))[-n:]
    return [read_image(f) for f in files]


def bench(an: Analyzer, crops: list[np.ndarray], batch: int, reps: int, sku_id: int | None) -> list[float]:
    """ms por PRODUCTO (todos sus cuadros) analizando de a `batch` recortes por pasada."""
    out = []
    for _ in range(reps):
        t0 = time.perf_counter()
        for i in range(0, len(crops), batch):
            an.analyze_crops(crops[i:i + batch], "fixed" if sku_id else "auto", sku_id)
        out.append((time.perf_counter() - t0) * 1000)
    return out


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--frames", type=int, default=5, help="cuadros por producto")
    p.add_argument("--reps", type=int, default=8)
    args = p.parse_args()
    cfg: SystemConfig = load_config(ROOT / "config" / "system.yaml")
    paths = DataPaths(ROOT / cfg.data_dir)
    apply_overrides(cfg, paths.settings)
    db = Database(paths.db)
    crops = crops_from_records(paths, args.frames)
    if len(crops) < args.frames:
        raise SystemExit("No hay suficientes recortes de inspecciones guardados")
    a = cfg.anomaly
    print(f"GPU: {torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'no (CPU)'} · "
          f"{args.frames} cuadros por producto · {args.reps} repeticiones\n")
    rows = []
    for cudnn in (False, True):
        torch.backends.cudnn.benchmark = cudnn
        ext = FeatureExtractor(a.backbone, a.feature_dim, a.device, a.weights, cudnn_benchmark=cudnn)
        reg = ModelRegistry(cfg, db, paths, ext.device)
        reg.reload_all()
        models = reg.all()
        if not models:
            raise SystemExit("No hay modelos activos")
        an = Analyzer(cfg, ext, reg)
        sid = models[0].sku_id
        for b in sorted({1, 2, args.frames}):
            bench(an, crops, b, 3, sid)                     # precalentar este tamaño de lote
            ms = bench(an, crops, b, args.reps, sid)
            rows.append((cudnn, b, statistics.median(ms), sorted(ms)[int(0.95 * (len(ms) - 1))]))
            print(f"  cuDNN {'sí' if cudnn else 'no'} lote {b}: {rows[-1][2]:.1f} ms/producto", flush=True)
        del an, reg, ext
        torch.cuda.empty_cache() if torch.cuda.is_available() else None
    print(f"{'cuDNN bench':>11} {'lote':>5} {'ms/producto p50':>16} {'p95':>8} {'ms/cuadro':>10}")
    for cudnn, b, p50, p95 in rows:
        print(f"{'sí' if cudnn else 'no':>11} {b:>5} {p50:>16.1f} {p95:>8.1f} {p50 / args.frames:>10.1f}")


if __name__ == "__main__":
    main()
