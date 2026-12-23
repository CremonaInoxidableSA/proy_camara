"""API de datos: SKUs, muestras, entrenamiento, pruebas con imágenes, registros y estadísticas."""
from __future__ import annotations

import csv
import io
import shutil
import tempfile
import time
import uuid
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from pydantic import BaseModel
from sqlalchemy import delete, func, select
from starlette.concurrency import run_in_threadpool

from inspection.datasets import NoProductFound, base_group
from inspection.engine.analyzer import DECISION_COLORS, REJECT_DECISIONS, draw_detection, heatmap_overlay
from inspection.engine.models import effective_threshold
from inspection.storage import (Inspection, InspectionSession, ModelVersion, Sample, Sku, decode_image, encode_jpeg,
                                read_image, write_image)
from inspection.storage.db import now
from inspection.training.trainer import evaluate

IMG_EXT = {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}


class SkuIn(BaseModel):
    code: str
    name: str
    description: str = ""


class SkuPatch(BaseModel):
    name: str | None = None
    description: str | None = None
    threshold_margin: float | None = None
    threshold_override: float | None = None
    edge_ignore_frac: float | None = None
    clear_override: bool = False
    clear_margin: bool = False


class CaptureIn(BaseModel):
    label: str = "good"
    split: str = "auto"
    train_after: bool = False


class SamplePatch(BaseModel):
    label: str | None = None
    split: str | None = None
    note: str | None = None


class BulkIn(BaseModel):
    ids: list[int]
    action: str          # delete | label | split
    value: str | None = None


class TrainIn(BaseModel):
    activate: bool = True


class ReviewIn(BaseModel):
    review: str | None   # good | defect | None


class ToDatasetIn(BaseModel):
    label: str = "good"
    split: str = "auto"


class SessionPatch(BaseModel):
    manual_count: int | None = None
    note: str | None = None


def build_router(S, latest_frame) -> APIRouter:
    r = APIRouter(prefix="/api")

    # ---------- utilidades ----------
    def sku_or_404(s, sku_id: int) -> Sku:
        sku = s.get(Sku, sku_id)
        if sku is None:
            raise HTTPException(404, "SKU inexistente")
        return sku

    def sample_dict(x: Sample) -> dict:
        return {"id": x.id, "sku_id": x.sku_id, "label": x.label, "split": x.split, "source": x.source,
                "group": base_group(x.group_key), "source_name": x.source_name, "segmented": x.segmented,
                "length_px": x.length_px, "width_px": x.width_px, "mean_bgr": x.mean_bgr, "note": x.note,
                "created_at": x.created_at.isoformat(), "crop_url": f"/api/samples/{x.id}/crop.png?v={x.pipeline or 1}",
                "has_source": bool(x.source_path), "pipeline": x.pipeline or 1, "quality": x.quality or {}}

    def model_dict(mv: ModelVersion, sku: Sku, active_id: int | None, full: bool = False) -> dict:
        cfg = S().cfg
        d = {"id": mv.id, "sku_id": mv.sku_id, "version": mv.version, "status": mv.status,
             "created_at": mv.created_at.isoformat(), "finished_at": mv.finished_at.isoformat() if mv.finished_at else None,
             "n_train": mv.n_train, "threshold_base": mv.threshold_base, "active": mv.id == active_id,
             "error": mv.error.splitlines()[0] if mv.error else ""}
        if mv.status == "ready" and mv.threshold_base is not None:
            thr = effective_threshold(sku, mv.threshold_base, cfg)
            m = mv.metrics or {}
            d["threshold"] = thr
            d["evaluation"] = evaluate(m, thr)
            d["summary"] = {k: m.get(k) for k in ("n_train", "n_test_good", "n_defect", "bank_size", "device",
                                                   "train_seconds", "infer_ms_per_image", "loo_min_similarity",
                                                   "test_shares_source_with_train", "threshold_quantile",
                                                   "pipeline", "ref_size", "sharpness_ref", "size_ref", "excluded")}
            if full:
                d["metrics"] = m
        return d

    def sku_dict(s, sku: Sku) -> dict:
        cnt = Counter()
        for label, split, n in s.execute(select(Sample.label, Sample.split, func.count()).where(
                Sample.sku_id == sku.id).group_by(Sample.label, Sample.split)):
            cnt[f"{label}_{split}"] = n
        active = s.get(ModelVersion, sku.active_model_id) if sku.active_model_id else None
        n_models = s.scalar(select(func.count()).select_from(ModelVersion).where(ModelVersion.sku_id == sku.id))
        job = S().trainer.active_for(sku.id)
        n_new = None
        if active and active.finished_at:
            n_new = s.scalar(select(func.count()).select_from(Sample).where(
                Sample.sku_id == sku.id, Sample.created_at > active.created_at))
        cfg = S().cfg
        return {"id": sku.id, "code": sku.code, "name": sku.name, "description": sku.description,
                "created_at": sku.created_at.isoformat(), "counts": dict(cnt),
                "n_good_train": cnt["good_train"], "n_good_test": cnt["good_test"],
                "n_defect": cnt["defect_test"] + cnt["defect_train"],
                "threshold_margin": sku.threshold_margin, "threshold_override": sku.threshold_override,
                "edge_ignore_frac": sku.edge_ignore_frac,
                "default_margin": cfg.anomaly.default_margin, "default_edge_ignore": cfg.anomaly.edge_ignore_frac,
                "min_train": cfg.anomaly.min_train_samples,
                "active_model": model_dict(active, sku, sku.active_model_id) if active else None,
                "n_models": n_models, "samples_since_model": n_new,
                "job": job.to_dict() if job else None}

    # ---------- SKUs ----------
    @r.get("/skus")
    def skus_list():
        with S().db.session() as s:
            return [sku_dict(s, x) for x in s.scalars(select(Sku).order_by(Sku.code))]

    @r.post("/skus")
    def sku_create(body: SkuIn):
        code = body.code.strip()
        if not code or not body.name.strip():
            raise HTTPException(422, "Código y nombre son obligatorios")
        with S().db.session() as s:
            if s.scalar(select(Sku).where(Sku.code == code)):
                raise HTTPException(409, f"Ya existe el SKU {code}")
            sku = Sku(code=code, name=body.name.strip(), description=body.description)
            s.add(sku)
            s.flush()
            return sku_dict(s, sku)

    @r.get("/skus/{sku_id}")
    def sku_get(sku_id: int):
        with S().db.session() as s:
            return sku_dict(s, sku_or_404(s, sku_id))

    @r.patch("/skus/{sku_id}")
    def sku_patch(sku_id: int, body: SkuPatch):
        with S().db.session() as s:
            sku = sku_or_404(s, sku_id)
            for k in ("name", "description", "threshold_margin", "threshold_override", "edge_ignore_frac"):
                v = getattr(body, k)
                if v is not None:
                    setattr(sku, k, v)
            if body.clear_override:
                sku.threshold_override = None
            if body.clear_margin:
                sku.threshold_margin = None
        S().registry.reload(sku_id)
        return sku_get(sku_id)

    @r.delete("/skus/{sku_id}")
    def sku_delete(sku_id: int):
        st = S()
        if st.live and st.live.running and st.live.sku_id == sku_id:
            raise HTTPException(409, "El SKU está en uso en la inspección en vivo")
        with st.db.session() as s:
            sku = sku_or_404(s, sku_id)
            s.execute(delete(Sample).where(Sample.sku_id == sku_id))
            s.execute(delete(ModelVersion).where(ModelVersion.sku_id == sku_id))
            s.delete(sku)
        shutil.rmtree(st.paths.sku_dir(sku_id), ignore_errors=True)
        st.registry.reload(sku_id)
        return {"deleted": sku_id}

    # ---------- muestras ----------
    @r.get("/skus/{sku_id}/samples")
    def samples_list(sku_id: int, label: str | None = None, split: str | None = None):
        with S().db.session() as s:
            sku_or_404(s, sku_id)
            q = select(Sample).where(Sample.sku_id == sku_id).order_by(Sample.id.desc())
            if label:
                q = q.where(Sample.label == label)
            if split:
                q = q.where(Sample.split == split)
            items = [sample_dict(x) for x in s.scalars(q)]
            sku = s.get(Sku, sku_id)
            mv = s.get(ModelVersion, sku.active_model_id) if sku.active_model_id else None
        # puntajes del modelo activo para cada muestra (los guardados al entrenar)
        if mv and mv.metrics:
            sc = {}
            for key in ("oof", "test_good", "defect"):
                for it in mv.metrics.get(key, []):
                    sc[it["sample_id"]] = (it["score"], key)
            thr = effective_threshold(sku, mv.threshold_base, S().cfg)
            for it in items:
                if it["id"] in sc:
                    it["score"], it["score_kind"] = sc[it["id"]]
                    it["over_threshold"] = it["score"] > thr
        return items

    def maybe_train(sku_id: int, train_after: bool):
        if not train_after:
            return None
        return S().trainer.submit(sku_id).to_dict()

    @r.post("/skus/{sku_id}/samples/capture")
    def samples_capture(sku_id: int, body: CaptureIn):
        st = S()
        with st.db.session() as s:
            sku_or_404(s, sku_id)
        f = latest_frame()
        try:
            res = st.datasets.ingest_image(sku_id, f.image.copy(), source="camera", label=body.label, split=body.split,
                                           group_key=f"cam:{time.time_ns()}", source_name="webcam")
        except NoProductFound as exc:
            raise HTTPException(422, str(exc))
        return {"created": [sample_dict(x) for x in res.created], "skipped_border": res.skipped_border,
                "job": maybe_train(sku_id, body.train_after)}

    @r.post("/skus/{sku_id}/samples/upload")
    async def samples_upload(sku_id: int, files: list[UploadFile] = File(...), label: str = Form("good"),
                             split: str = Form("auto"), whole_image: bool = Form(False),
                             train_after: bool = Form(False)):
        st = S()
        with st.db.session() as s:
            sku_or_404(s, sku_id)
        created, errors = [], []
        for up in files:
            data = await up.read()
            img = decode_image(data)
            if img is None:
                errors.append({"file": up.filename, "error": "no es una imagen válida"})
                continue
            try:
                res = await run_in_threadpool(
                    st.datasets.ingest_image, sku_id, img, source="upload", label=label, split=split,
                    whole_image=whole_image, group_key=f"upload:{uuid.uuid4().hex[:10]}",
                    source_name=up.filename or "")
                created += [sample_dict(x) for x in res.created]
            except NoProductFound as exc:
                errors.append({"file": up.filename, "error": str(exc)})
        return {"created": created, "errors": errors, "job": maybe_train(sku_id, train_after and bool(created))}

    @r.post("/skus/{sku_id}/samples/video")
    async def samples_video(sku_id: int, file: UploadFile | None = File(None), recording: str | None = Form(None),
                            every_n: int = Form(10), max_frames: int = Form(60), label: str = Form("good"),
                            test_tail_frac: float = Form(0.0), min_change: float = Form(0.0),
                            train_after: bool = Form(False)):
        st = S()
        with st.db.session() as s:
            sku_or_404(s, sku_id)
        tmp = None
        if file is not None and file.filename:
            tmpdir = Path(tempfile.mkdtemp(prefix="vid_"))
            tmp = tmpdir / Path(file.filename).name
            tmp.write_bytes(await file.read())
            path = tmp
        elif recording:
            path = (st.root / st.cfg.recording.output_dir / Path(recording).name)
            if not path.is_file():
                raise HTTPException(404, "Grabación inexistente")
        else:
            raise HTTPException(422, "Suba un video o elija una grabación")
        try:
            stats = await run_in_threadpool(st.datasets.ingest_video, sku_id, path, every_n=max(1, every_n),
                                            max_frames=max(1, min(max_frames, 1000)), label=label,
                                            test_tail_frac=min(max(test_tail_frac, 0.0), 0.8),
                                            min_change=max(0.0, min_change))
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        finally:
            if tmp:
                shutil.rmtree(tmp.parent, ignore_errors=True)
        return {"stats": stats, "job": maybe_train(sku_id, train_after and stats["samples"] > 0)}

    @r.get("/samples/{sample_id}/crop.png")
    def sample_crop(sample_id: int):
        with S().db.session() as s:
            x = s.get(Sample, sample_id)
            if x is None:
                raise HTTPException(404)
            return FileResponse(S().paths.abs(x.crop_path))

    @r.get("/samples/{sample_id}/source.jpg")
    def sample_source(sample_id: int):
        with S().db.session() as s:
            x = s.get(Sample, sample_id)
            if x is None or not x.source_path:
                raise HTTPException(404)
            img = read_image(S().paths.abs(x.source_path))
            if x.rect:
                import cv2
                rc = x.rect
                box = cv2.boxPoints(((rc["cx"], rc["cy"]), (rc["length"], rc["width"]), rc["angle"])).astype(np.int32)
                cv2.polylines(img, [box], True, (60, 200, 60), 2)
            return Response(encode_jpeg(img), media_type="image/jpeg")

    @r.get("/samples/{sample_id}/heat.jpg")
    def sample_heat(sample_id: int):
        """Mapa de anomalía de la muestra con el modelo activo de su SKU (si la muestra es de
        entrenamiento, el banco la contiene: su mapa será bajo por construcción)."""
        st = S()
        with st.db.session() as s:
            x = s.get(Sample, sample_id)
            if x is None:
                raise HTTPException(404)
            sku_id, crop_path = x.sku_id, x.crop_path
        model = st.registry.get(sku_id)
        crop = read_image(st.paths.abs(crop_path))
        if model is None:
            return Response(encode_jpeg(crop), media_type="image/jpeg")
        p, _ = st.extractor().extract([crop])
        res = model.patchcore.score(p, model.edge_ignore_frac)[0]
        return Response(encode_jpeg(heatmap_overlay(crop, res.amap, model.threshold)), media_type="image/jpeg",
                        headers={"X-Score": f"{res.score:.5f}", "X-Threshold": f"{model.threshold:.5f}"})

    @r.patch("/samples/{sample_id}")
    def sample_patch(sample_id: int, body: SamplePatch):
        with S().db.session() as s:
            x = s.get(Sample, sample_id)
            if x is None:
                raise HTTPException(404)
            if body.label in ("good", "defect"):
                x.label = body.label
                if x.label == "defect":
                    x.split = "test"
            if body.split in ("train", "test"):
                if x.label == "defect" and body.split == "train":
                    raise HTTPException(422, "Las muestras defectuosas no se usan para entrenar")
                x.split = body.split
            if body.note is not None:
                x.note = body.note
            return sample_dict(x)

    @r.delete("/samples/{sample_id}")
    def sample_delete(sample_id: int):
        with S().db.session() as s:
            x = s.get(Sample, sample_id)
            if x is None:
                raise HTTPException(404)
            S().datasets.delete_sample(x)
            s.delete(x)
        return {"deleted": sample_id}

    @r.post("/skus/{sku_id}/samples/bulk")
    def samples_bulk(sku_id: int, body: BulkIn):
        n = 0
        with S().db.session() as s:
            for x in s.scalars(select(Sample).where(Sample.sku_id == sku_id, Sample.id.in_(body.ids))):
                if body.action == "delete":
                    S().datasets.delete_sample(x)
                    s.delete(x)
                elif body.action == "label" and body.value in ("good", "defect"):
                    x.label = body.value
                    if x.label == "defect":
                        x.split = "test"
                elif body.action == "split" and body.value in ("train", "test"):
                    if x.label == "defect" and body.value == "train":
                        continue
                    x.split = body.value
                else:
                    raise HTTPException(422, "Acción inválida")
                n += 1
        return {"affected": n}

    # ---------- entrenamiento y modelos ----------
    @r.post("/skus/{sku_id}/train")
    def train(sku_id: int, body: TrainIn):
        st = S()
        with st.db.session() as s:
            sku = sku_or_404(s, sku_id)
            n = s.scalar(select(func.count()).select_from(Sample).where(
                Sample.sku_id == sku_id, Sample.label == "good", Sample.split == "train"))
        if n < st.cfg.anomaly.min_train_samples:
            raise HTTPException(422, f"{sku.code}: se necesitan al menos {st.cfg.anomaly.min_train_samples} "
                                     f"imágenes sanas de entrenamiento (hay {n})")
        return st.trainer.submit(sku_id, body.activate).to_dict()

    @r.get("/jobs")
    def jobs():
        return [j.to_dict() for j in S().trainer.list()]

    @r.get("/jobs/{job_id}")
    def job(job_id: int):
        j = S().trainer.get(job_id)
        if j is None:
            raise HTTPException(404)
        return j.to_dict()

    @r.get("/skus/{sku_id}/models")
    def models(sku_id: int):
        with S().db.session() as s:
            sku = sku_or_404(s, sku_id)
            return [model_dict(m, sku, sku.active_model_id) for m in s.scalars(
                select(ModelVersion).where(ModelVersion.sku_id == sku_id).order_by(ModelVersion.version.desc()))]

    @r.get("/models/{model_id}")
    def model_get(model_id: int):
        with S().db.session() as s:
            mv = s.get(ModelVersion, model_id)
            if mv is None:
                raise HTTPException(404)
            sku = s.get(Sku, mv.sku_id)
            return model_dict(mv, sku, sku.active_model_id, full=True)

    @r.post("/models/{model_id}/activate")
    def model_activate(model_id: int):
        with S().db.session() as s:
            mv = s.get(ModelVersion, model_id)
            if mv is None or mv.status != "ready":
                raise HTTPException(422, "Solo se puede activar una versión lista")
            s.get(Sku, mv.sku_id).active_model_id = mv.id
            sku_id = mv.sku_id
        S().registry.reload(sku_id)
        return {"activated": model_id}

    # ---------- validación de identificación de SKU ----------
    @r.get("/validation/sku-identification")
    def validate_sku_id():
        """Exactitud de identificación medida con las muestras sanas de PRUEBA de cada SKU
        (no usadas para entrenar) contra todos los modelos activos."""
        st = S()
        models_ = st.registry.all()
        if not models_:
            raise HTTPException(422, "No hay modelos activos")
        ids = {m.sku_id: m.sku_code for m in models_}
        with st.db.session() as s:
            samples = [(x.id, x.sku_id, x.crop_path) for x in s.scalars(select(Sample).where(
                Sample.label == "good", Sample.split == "test", Sample.sku_id.in_(list(ids))))]
        if not samples:
            return {"n": 0, "message": "No hay muestras de prueba de SKUs con modelo activo"}
        an = st.analyzer()
        confusion: dict = defaultdict(Counter)
        details = []
        for b in range(0, len(samples), 8):
            chunk = samples[b:b + 8]
            crops = [read_image(st.paths.abs(p)) for _, _, p in chunk]
            _, globs = an.extractor.extract(crops)
            for (sid, true_id, _), g in zip(chunk, globs):
                best, sim, margin, cands = an._identify(g, models_)
                unknown = best is None or sim < best.loo_min_similarity - st.cfg.sku_id.unknown_slack
                pred = "desconocido" if unknown else best.sku_code
                confusion[ids[true_id]][pred] += 1
                details.append({"sample_id": sid, "true": ids[true_id], "pred": pred, "similarity": round(sim, 4),
                                "margin": round(margin, 4)})
        n = len(details)
        correct = sum(1 for d in details if d["true"] == d["pred"])
        unknown = sum(1 for d in details if d["pred"] == "desconocido")
        return {"n": n, "accuracy": correct / n, "unknown_rate": unknown / n,
                "confusion": {k: dict(v) for k, v in confusion.items()}, "details": details,
                "skus": list(ids.values())}

    # ---------- inspección de imágenes ----------
    def run_image_inspection(images: list[tuple[str, np.ndarray]], sku_mode: str, sku_id: int | None,
                             whole_image: bool, source: str) -> dict:
        st = S()
        an = st.analyzer()
        with st.db.session() as s:
            sess = InspectionSession(kind="images", sku_mode=sku_mode, sku_id=sku_id, source=source, ended_at=now())
            s.add(sess)
            s.flush()
            sid = sess.id
        out_dir = st.paths.inspection_dir(sid)
        results, n = [], 0
        mmpp = st.cfg.segmentation.mm_per_px
        for name, img in images:
            t0 = time.perf_counter()
            items = an.analyze_image(img, st.product_extractor, sku_mode, sku_id, whole_image)
            vis = img.copy()
            prods = []
            frame_rel = ""
            if items and not whole_image:   # imagen original: permite pasar el producto al dataset
                fp = out_dir / f"img{len(results):04d}_frame.jpg"
                write_image(fp, img)
                frame_rel = st.paths.rel(fp)
            for det, crop, res in items:
                n += 1
                crop_rel = heat_rel = ""
                if crop is not None:
                    cp, hp = out_dir / f"p{n:05d}_crop.png", out_dir / f"p{n:05d}_heat.jpg"
                    write_image(cp, crop)
                    write_image(hp, heatmap_overlay(crop, res.amap, res.threshold))
                    crop_rel, heat_rel = st.paths.rel(cp), st.paths.rel(hp)
                rec = Inspection(uid=f"{sid}:{n}", session_id=sid, track_id=n, sku_id=res.sku_id,
                                 sku_similarity=res.sku_similarity, sku_margin=res.sku_margin,
                                 model_version_id=res.model_version_id, score=res.score, threshold=res.threshold,
                                 decision=res.decision, n_frames=1 if crop is not None else 0,
                                 frame_scores=[round(res.score, 5)] if res.score is not None else [],
                                 crop_path=crop_rel, heatmap_path=heat_rel,
                                 length_px=det.length_px if det else None, width_px=det.width_px if det else None,
                                 latency_ms=round((time.perf_counter() - t0) * 1000, 1), reason=res.reason,
                                 quality={**(res.quality or {}), **({"frame": frame_rel, "rect": det.rect_dict()}
                                                                     if frame_rel and det is not None else {})})
                saved, _ = st.db.insert_inspection(rec)
                if det is not None:
                    lab = f"{res.decision}" + (f" {res.score:.3f}" if res.score is not None else "") + (
                        f" ({res.reason})" if res.reason else "")
                    draw_detection(vis, det, lab, DECISION_COLORS.get(res.decision, (200, 200, 200)))
                prods.append({**res.to_dict(), "inspection_id": saved.id,
                              "crop_url": f"/api/files/{crop_rel}" if crop_rel else None,
                              "heat_url": f"/api/files/{heat_rel}" if heat_rel else None,
                              "length_px": det.length_px if det else None, "width_px": det.width_px if det else None,
                              "length_mm": det.length_px * mmpp if det and mmpp else None,
                              "width_mm": det.width_px * mmpp if det and mmpp else None})
            ap = out_dir / f"img{len(results):04d}_annot.jpg"
            write_image(ap, vis)
            results.append({"file": name, "annotated_url": f"/api/files/{st.paths.rel(ap)}", "products": prods,
                            "ms": round((time.perf_counter() - t0) * 1000, 1)})
        return {"session_id": sid, "images": results}

    @r.post("/inspect/images")
    async def inspect_images(files: list[UploadFile] = File(...), sku_mode: str = Form("auto"),
                             sku_id: int | None = Form(None), whole_image: bool = Form(False)):
        imgs, errors = [], []
        for up in files:
            img = decode_image(await up.read())
            if img is None:
                errors.append(up.filename)
            else:
                imgs.append((up.filename or "imagen", img))
        if not imgs:
            raise HTTPException(422, "Ninguna imagen válida")
        if sku_mode == "fixed" and S().registry.get(sku_id or -1) is None:
            raise HTTPException(422, "El SKU elegido no tiene modelo activo")
        res = await run_in_threadpool(run_image_inspection, imgs, sku_mode, sku_id, whole_image,
                                      f"{len(imgs)} imágenes subidas")
        res["errors"] = errors
        return res

    @r.post("/inspect/camera")
    def inspect_camera(body: dict):
        f = latest_frame()
        mode, sku_id = body.get("sku_mode", "auto"), body.get("sku_id")
        if mode == "fixed" and S().registry.get(sku_id or -1) is None:
            raise HTTPException(422, "El SKU elegido no tiene modelo activo")
        return run_image_inspection([("cámara", f.image.copy())], mode, sku_id, False, "foto de cámara")

    @r.get("/files/{rel:path}")
    def files(rel: str):
        try:
            p = S().paths.abs(rel)
        except ValueError:
            raise HTTPException(403)
        if not p.is_file():
            raise HTTPException(404)
        return FileResponse(p)

    # ---------- registros ----------
    def insp_dict(x: Inspection, sku_codes: dict, kinds: dict) -> dict:
        return {"id": x.id, "session_id": x.session_id, "session_kind": kinds.get(x.session_id),
                "track_id": x.track_id, "created_at": x.created_at.isoformat(), "sku_id": x.sku_id,
                "sku_code": sku_codes.get(x.sku_id), "sku_similarity": x.sku_similarity, "sku_margin": x.sku_margin,
                "model_version_id": x.model_version_id, "score": x.score, "threshold": x.threshold,
                "ratio": (x.score / x.threshold) if x.score is not None and x.threshold else None,
                "decision": x.decision, "n_frames": x.n_frames, "frame_scores": x.frame_scores,
                "length_px": x.length_px, "width_px": x.width_px, "latency_ms": x.latency_ms,
                "review": x.review, "reason": x.reason,
                "quality": {k: v for k, v in (x.quality or {}).items() if k not in ("rect",)},
                "crop_url": f"/api/files/{x.crop_path}" if x.crop_path else None,
                "heat_url": f"/api/files/{x.heatmap_path}" if x.heatmap_path else None}

    def query_inspections(s, sku_id=None, decision=None, session_id=None, review=None, kind=None):
        q = select(Inspection).order_by(Inspection.id.desc())
        if sku_id:
            q = q.where(Inspection.sku_id == sku_id)
        if decision:
            q = q.where(Inspection.decision == decision)
        if session_id:
            q = q.where(Inspection.session_id == session_id)
        if review == "none":
            q = q.where(Inspection.review.is_(None))
        elif review:
            q = q.where(Inspection.review == review)
        if kind:
            q = q.where(Inspection.session_id.in_(select(InspectionSession.id).where(InspectionSession.kind == kind)))
        return q

    def lookups(s):
        return ({x.id: x.code for x in s.scalars(select(Sku))},
                {x.id: x.kind for x in s.scalars(select(InspectionSession))})

    @r.get("/inspections")
    def inspections(sku_id: int | None = None, decision: str | None = None, session_id: int | None = None,
                    review: str | None = None, kind: str | None = None, limit: int = 100, offset: int = 0):
        with S().db.session() as s:
            q = query_inspections(s, sku_id, decision, session_id, review, kind)
            total = s.scalar(select(func.count()).select_from(q.subquery()))
            codes, kinds = lookups(s)
            rows = [insp_dict(x, codes, kinds) for x in s.scalars(q.limit(min(limit, 500)).offset(offset))]
        return {"total": total, "items": rows}

    @r.get("/inspections/export.csv")
    def inspections_csv(sku_id: int | None = None, decision: str | None = None, session_id: int | None = None,
                        review: str | None = None, kind: str | None = None):
        cols = ["id", "created_at", "session_id", "session_kind", "track_id", "sku_code", "decision", "score",
                "threshold", "ratio", "sku_similarity", "sku_margin", "n_frames", "frame_scores", "length_px",
                "width_px", "latency_ms", "model_version_id", "review"]
        buf = io.StringIO()
        w = csv.writer(buf, delimiter=";")
        w.writerow(cols)
        with S().db.session() as s:
            codes, kinds = lookups(s)
            for x in s.scalars(query_inspections(s, sku_id, decision, session_id, review, kind)):
                d = insp_dict(x, codes, kinds)
                w.writerow([" ".join(map(str, d[c])) if c == "frame_scores" else ("" if d[c] is None else d[c])
                            for c in cols])
        name = f"inspecciones_{time.strftime('%Y%m%d_%H%M%S')}.csv"
        return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @r.patch("/inspections/{insp_id}")
    def inspection_review(insp_id: int, body: ReviewIn):
        if body.review not in ("good", "defect", None):
            raise HTTPException(422, "review debe ser good, defect o null")
        with S().db.session() as s:
            x = s.get(Inspection, insp_id)
            if x is None:
                raise HTTPException(404)
            x.review, x.reviewed_at = body.review, now() if body.review else None
            codes, kinds = lookups(s)
            return insp_dict(x, codes, kinds)

    @r.post("/inspections/{insp_id}/to-dataset")
    def inspection_to_dataset(insp_id: int, body: ToDatasetIn):
        """Pasa el producto de un registro a las muestras de su SKU. Si se guardó el cuadro original,
        se usa ese (el recorte se podrá regenerar al reentrenar); si no, el recorte tal cual."""
        st = S()
        with st.db.session() as s:
            x = s.get(Inspection, insp_id)
            if x is None or not x.crop_path:
                raise HTTPException(422, "El registro no tiene recorte")
            if x.sku_id is None:
                raise HTTPException(422, "El registro no tiene SKU asignado")
            sku_id, q, crop_path = x.sku_id, x.quality or {}, x.crop_path
        frame_rel, rect = q.get("frame"), q.get("rect")
        try:
            if frame_rel and rect:
                res = st.datasets.ingest_image(sku_id, read_image(st.paths.abs(frame_rel)), source="inspection",
                                               label=body.label, split=body.split, group_key=f"insp:{insp_id}",
                                               source_name=f"registro {insp_id}", near=(rect["cx"], rect["cy"]))
            else:
                res = st.datasets.ingest_image(sku_id, read_image(st.paths.abs(crop_path)), source="inspection",
                                               whole_image=True, label=body.label, split=body.split,
                                               group_key=f"insp:{insp_id}", source_name=f"registro {insp_id}",
                                               save_source=False)
        except NoProductFound as exc:
            raise HTTPException(422, str(exc))
        return {"created": [sample_dict(x) for x in res.created]}

    # ---------- sesiones ----------
    @r.get("/sessions")
    def sessions(limit: int = 50):
        with S().db.session() as s:
            codes, _ = lookups(s)
            out = []
            for x in s.scalars(select(InspectionSession).order_by(InspectionSession.id.desc()).limit(limit)):
                cnt = dict(s.execute(select(Inspection.decision, func.count()).where(
                    Inspection.session_id == x.id).group_by(Inspection.decision)).all())
                total = sum(cnt.values())
                out.append({"id": x.id, "kind": x.kind, "sku_mode": x.sku_mode, "sku_code": codes.get(x.sku_id),
                            "source": x.source, "started_at": x.started_at.isoformat(),
                            "ended_at": x.ended_at.isoformat() if x.ended_at else None, "counts": cnt, "total": total,
                            "manual_count": x.manual_count, "note": x.note, "stats": x.stats,
                            "count_error": (total - x.manual_count) if x.manual_count is not None else None})
            return out

    @r.patch("/sessions/{session_id}")
    def session_patch(session_id: int, body: SessionPatch):
        with S().db.session() as s:
            x = s.get(InspectionSession, session_id)
            if x is None:
                raise HTTPException(404)
            if body.manual_count is not None:
                x.manual_count = body.manual_count
            if body.note is not None:
                x.note = body.note
        return {"ok": True}

    @r.delete("/sessions/{session_id}")
    def session_delete(session_id: int):
        st = S()
        if st.live and st.live.running and st.live.session_id == session_id:
            raise HTTPException(409, "La sesión está en curso")
        with st.db.session() as s:
            x = s.get(InspectionSession, session_id)
            if x is None:
                raise HTTPException(404)
            s.execute(delete(Inspection).where(Inspection.session_id == session_id))
            s.delete(x)
        shutil.rmtree(st.paths.inspection_dir(session_id), ignore_errors=True)
        return {"deleted": session_id}

    # ---------- estadísticas ----------
    @r.get("/stats")
    def stats(sku_id: int | None = None, kind: str | None = None):
        """Conteos y desempeño MEDIDO a partir de las revisiones del operador."""
        with S().db.session() as s:
            codes, _ = lookups(s)
            q = query_inspections(s, sku_id=sku_id, kind=kind)
            rows = list(s.scalars(q))
            sess = list(s.scalars(select(InspectionSession).where(InspectionSession.manual_count.is_not(None))))
            sess_totals = {x.id: s.scalar(select(func.count()).select_from(Inspection).where(
                Inspection.session_id == x.id)) for x in sess}
        by_dec = Counter(x.decision for x in rows)
        by_sku = defaultdict(Counter)
        for x in rows:
            by_sku[codes.get(x.sku_id, "sin SKU")][x.decision] += 1
        # matriz de confusión con la verdad del operador (solo registros revisados)
        tp = fp = tn = fn = 0
        for x in rows:
            if x.review is None:
                continue
            rejected = x.decision in REJECT_DECISIONS
            if x.review == "defect":
                tp, fn = tp + rejected, fn + (not rejected)
            else:
                fp, tn = fp + rejected, tn + (not rejected)
        n_rev = tp + fp + tn + fn

        def ratio(a, b):
            return a / b if b else None

        scores = [x.score / x.threshold for x in rows if x.score is not None and x.threshold]
        hist = None
        if scores:
            edges = np.linspace(0, max(2.0, float(np.percentile(scores, 99))), 25)
            h, _ = np.histogram(np.clip(scores, 0, edges[-1]), edges)
            hist = {"edges": [round(float(e), 3) for e in edges], "counts": h.tolist()}
        lat = [x.latency_ms for x in rows if x.latency_ms is not None]
        counting = [{"session_id": x.id, "manual": x.manual_count, "system": sess_totals[x.id],
                     "error": sess_totals[x.id] - x.manual_count} for x in sess]
        man = sum(c["manual"] for c in counting)
        return {
            "total": len(rows), "by_decision": dict(by_dec), "by_sku": {k: dict(v) for k, v in by_sku.items()},
            "reviewed": n_rev, "confusion": {"tp": tp, "fp": fp, "tn": tn, "fn": fn},
            "precision": ratio(tp, tp + fp), "recall": ratio(tp, tp + fn),
            "false_positive_rate": ratio(fp, fp + tn), "false_negative_rate": ratio(fn, fn + tp),
            "score_ratio_hist": hist,
            "latency_ms": {"p50": float(np.percentile(lat, 50)), "p95": float(np.percentile(lat, 95))} if lat else None,
            "counting": counting,
            "counting_accuracy": (1 - sum(abs(c["error"]) for c in counting) / man) if man else None,
        }

    return r
