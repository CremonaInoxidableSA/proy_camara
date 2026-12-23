"""Servidor de inspección: cámara, calibración, inspección en vivo y API de datos.

Uso en red local, sin autenticación (decisión del usuario, 2026-12-22): no exponer a Internet.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path

import cv2
import numpy as np
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from api.state import AppState
from inspection.capture import VideoRecorder
from inspection.core.config import LiveConfig, SegmentationConfig, SystemConfig, TrackingConfig, load_config, save_overrides
from inspection.engine.analyzer import Analyzer, draw_detection
from inspection.storage import encode_jpeg, write_image

log = logging.getLogger(__name__)
ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "web"


class RecordRequest(BaseModel):
    name: str | None = None


class LiveStart(BaseModel):
    sku_mode: str = "auto"   # auto | fixed
    sku_id: int | None = None


class ScaleRequest(BaseModel):
    real_length_mm: float


def create_app(cfg: SystemConfig | None = None, config_path: str | Path | None = None) -> FastAPI:
    if cfg is None:
        cfg = load_config(config_path or os.environ.get("INSPECTION_CONFIG", ROOT / "config" / "system.yaml"))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        state = AppState(cfg, ROOT)
        app.state.s = state
        state.worker.start()
        state.gpu.start()
        state.warmup()
        try:
            yield
        finally:
            state.shutdown()

    app = FastAPI(title="Inspección de calidad", lifespan=lifespan)

    def S() -> AppState:
        return app.state.s

    def latest_frame():
        f = S().worker.buffer.latest()
        if f is None:
            raise HTTPException(503, "La cámara todavía no entregó imágenes")
        return f

    def metrics_payload() -> dict:
        s = S()
        rec = s.recorder
        live = s.live.status() if s.live else {"running": False}
        return {
            "camera": asdict(s.worker.status()),
            "stream_latency": asdict(s.latency.snapshot()),
            "recording": {"active": bool(rec and rec.active)},
            "live": live,
            "jobs": [j.to_dict() for j in s.trainer.list()[:10]],
            "ml": {"device": s.device.type, "extractor_ready": s._extractor is not None,
                   "extractor_error": s.extractor_error, "models_loaded": len(s.registry.all()),
                   "gpu": s.gpu.last, "priority": s.priority, "cpu_threads": s.cpu_threads},
            "process": {
                "rss_mb": round(s.process.memory_info().rss / 2**20, 1),
                "cpu_percent": s.process.cpu_percent(None),
                "threads": s.process.num_threads(),
                "uptime_s": round(time.time() - s.started_at, 1),
            },
        }

    # ---------------- cámara ----------------
    @app.get("/api/health")
    def health() -> dict:
        return {"ok": True}

    @app.get("/api/camera/status")
    def camera_status() -> dict:
        return metrics_payload()

    @app.get("/api/camera/snapshot.jpg")
    def snapshot():
        return Response(S().jpeg.get(latest_frame()), media_type="image/jpeg")

    @app.get("/stream.mjpg")
    async def stream(view: str = "raw"):
        s = S()
        min_period = 1.0 / cfg.stream.max_fps

        def next_frame(last):
            if view == "live" and s.live and s.live.running:
                f = s.live.annotated.wait_newer(last, 1.0)
                return f, (s.jpeg_live.get(f) if f else None)
            f = s.worker.buffer.wait_newer(last, 1.0)
            if f is None:
                return None, None
            if view == "mask":
                return f, encode_jpeg(segmentation_preview(f.image), 75)
            return f, s.jpeg.get(f)

        async def gen():
            last = 0
            while True:
                t0 = time.monotonic()
                f, jpg = await run_in_threadpool(next_frame, last)
                if f is None:
                    if view == "live":
                        last = 0
                    continue
                last = f.index
                yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                       + str(len(jpg)).encode() + b"\r\n\r\n" + jpg + b"\r\n")
                wait = min_period - (time.monotonic() - t0)
                if wait > 0:
                    await asyncio.sleep(wait)

        return StreamingResponse(gen(), media_type="multipart/x-mixed-replace; boundary=frame")

    @app.websocket("/ws/metrics")
    async def ws_metrics(ws: WebSocket):
        await ws.accept()
        try:
            while True:
                await ws.send_json(metrics_payload())
                await asyncio.sleep(0.5)
        except (WebSocketDisconnect, RuntimeError):
            return

    # ---------------- grabación ----------------
    @app.post("/api/recording/start")
    def recording_start(req: RecordRequest):
        s = S()
        if s.recorder and s.recorder.active:
            raise HTTPException(409, "Ya hay una grabación en curso")
        st = s.worker.status()
        if st.state != "running":
            raise HTTPException(409, f"La cámara no está en ejecución (estado: {st.state})")
        fps = st.fps or (st.info or {}).get("nominal_fps") or 30.0
        s.recorder = VideoRecorder(s.root / cfg.recording.output_dir, fps=fps, codec=cfg.recording.codec)
        path = s.recorder.start(req.name)
        s.worker.add_listener(s.recorder.on_frame)
        return {"path": str(path), "fps": fps}

    @app.post("/api/recording/stop")
    def recording_stop():
        s = S()
        if not (s.recorder and s.recorder.active):
            raise HTTPException(409, "No hay grabación en curso")
        s.worker.remove_listener(s.recorder.on_frame)
        return asdict(s.recorder.stop())

    @app.get("/api/recordings")
    def recordings():
        d = S().root / cfg.recording.output_dir
        files = sorted(d.glob("*.mp4"), key=lambda p: -p.stat().st_mtime) if d.is_dir() else []
        return [{"name": p.name, "size_mb": round(p.stat().st_size / 2**20, 2),
                 "modified": time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime))} for p in files]

    # ---------------- calibración ----------------
    def segmentation_preview(img: np.ndarray) -> np.ndarray:
        s = S()
        mask = s.segmenter.mask(img)
        vis = img.copy()
        tint = np.zeros_like(vis)
        tint[:] = (255, 120, 0)
        vis = np.where(mask[..., None] > 0, cv2.addWeighted(vis, 0.6, tint, 0.4, 0), vis)
        mmpp = cfg.segmentation.mm_per_px
        for c in candidates(img):
            d = c.raw
            size = f"{d.length_px * mmpp:.0f}x{d.width_px * mmpp:.0f}mm" if mmpp else f"{d.length_px:.0f}x{d.width_px:.0f}px"
            if c.det is not c.raw:   # contorno crudo en gris, rectángulo ajustado del SKU en color
                box = cv2.boxPoints((d.center, d.size, d.angle)).astype(np.int32)
                cv2.polylines(vis, [box], True, (170, 170, 170), 1, cv2.LINE_AA)
            cov = c.quality.get("coverage")
            label = (c.reason.upper() + " " if c.reason else "") + size + (f" cob {cov:.2f}" if cov is not None else "")
            draw_detection(vis, c.det, label, (60, 200, 60) if c.ok else (0, 140, 255) if c.reason == "forma" else (150, 150, 150))
        return vis

    def candidates(img: np.ndarray):
        s = S()
        sizes = [m.ref_size for m in s.registry.all() if m.ref_size]
        return s.product_extractor.extract(img, ref_sizes=sizes, with_crops=False)

    def calibration_payload() -> dict:
        s = S()
        return {"segmentation": cfg.segmentation.model_dump(), "live": cfg.live.model_dump(),
                "tracking": cfg.tracking.model_dump(), "has_belt_reference": s.segmenter.has_reference,
                "normalization": cfg.normalization.model_dump(),
                # referencia de tamaño de cada SKU activo (control de faltantes): variación medida en sanas
                "size_refs": [{"sku_id": m.sku_id, "sku_code": m.sku_code, "version": m.version,
                               "n": (m.size_ref or {}).get("n"),
                               "per_measure": bool(m.size_ref and "min_area_ratio" in m.size_ref),
                               **(Analyzer.size_limits(m) or {})} for m in s.registry.all()]}

    def persist() -> None:
        save_overrides(cfg, S().paths.settings)

    @app.get("/api/calibration")
    def calibration_get():
        return calibration_payload()

    @app.put("/api/calibration/segmentation")
    def calibration_seg(body: dict):
        cur = cfg.segmentation.model_dump()
        cur.update(body)
        try:
            cfg.segmentation = SegmentationConfig.model_validate(cur)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(422, str(exc))
        S().segmenter.cfg = cfg.segmentation
        persist()
        return calibration_payload()

    @app.put("/api/calibration/live")
    def calibration_live(body: dict):
        s = S()
        if s.live and s.live.running:
            raise HTTPException(409, "Detenga la inspección en vivo antes de cambiar estos parámetros")
        try:
            live = {**cfg.live.model_dump(), **body.get("live", {})}
            trk = {**cfg.tracking.model_dump(), **body.get("tracking", {})}
            cfg.live, cfg.tracking = LiveConfig.model_validate(live), TrackingConfig.model_validate(trk)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(422, str(exc))
        persist()
        return calibration_payload()

    @app.post("/api/calibration/belt-reference")
    def belt_reference():
        s = S()
        f = latest_frame()
        dets = [d for d in s.segmenter.segment(f.image)]
        write_image(s.paths.belt_reference, f.image)
        s.segmenter.set_reference(f.image.copy())
        return {**calibration_payload(), "warning": (
            f"Se detectaron {len(dets)} objetos con la configuración anterior: confirme que la banda estaba vacía"
            if dets else None)}

    @app.delete("/api/calibration/belt-reference")
    def belt_reference_delete():
        s = S()
        s.paths.belt_reference.unlink(missing_ok=True)
        s.segmenter.set_reference(None)
        return calibration_payload()

    @app.get("/api/calibration/detections")
    def calibration_detections():
        s = S()
        f = latest_frame()
        mmpp = cfg.segmentation.mm_per_px
        out = []
        for c in candidates(f.image):
            d = c.raw
            out.append({**d.rect_dict(), "touches_border": not c.ok, "area_px": d.area, "ok": c.ok, "reason": c.reason,
                        "fitted": c.ref_size is not None, "coverage": c.quality.get("coverage"),
                        "fill": c.quality.get("fill"),
                        "length_mm": d.length_px * mmpp if mmpp else None, "width_mm": d.width_px * mmpp if mmpp else None})
        return out

    @app.post("/api/calibration/scale")
    def calibration_scale(req: ScaleRequest):
        """Escala mm/px a partir de un producto de largo conocido, completo en cuadro."""
        s = S()
        dets = [d for d in s.segmenter.segment(latest_frame().image) if not d.touches_border]
        if len(dets) != 1:
            raise HTTPException(422, f"Debe haber exactamente un producto completo en cuadro (hay {len(dets)})")
        return calibration_seg({"mm_per_px": req.real_length_mm / dets[0].length_px})

    # ---------------- inspección en vivo ----------------
    @app.post("/api/live/start")
    def live_start(req: LiveStart):
        s = S()
        if req.sku_mode not in ("auto", "fixed"):
            raise HTTPException(422, "sku_mode debe ser auto o fixed")
        if req.sku_mode == "fixed" and (req.sku_id is None or s.registry.get(req.sku_id) is None):
            raise HTTPException(422, "El SKU elegido no tiene un modelo activo: entrénelo primero")
        if not s.registry.all():
            raise HTTPException(422, "No hay ningún SKU con modelo entrenado")
        try:
            sid = s.live_engine().start(req.sku_mode, req.sku_id)
        except RuntimeError as exc:
            raise HTTPException(409, str(exc))
        return {"session_id": sid}

    @app.post("/api/live/stop")
    def live_stop():
        s = S()
        if not (s.live and s.live.running):
            raise HTTPException(409, "La inspección en vivo no está en marcha")
        return s.live.stop()

    @app.get("/api/live/status")
    def live_status():
        s = S()
        return s.live.status() if s.live else {"running": False}

    from api.routes_data import build_router
    app.include_router(build_router(S, latest_frame))

    @app.get("/")
    def index():
        return FileResponse(WEB_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    @app.middleware("http")
    async def no_stale_static(request, call_next):
        """La interfaz se actualiza con el programa: el navegador debe revalidar (ETag) cada vez,
        si no sigue usando un app.js viejo tras reiniciar el servidor."""
        resp = await call_next(request)
        if request.url.path.startswith("/static/"):
            resp.headers["Cache-Control"] = "no-cache"
        return resp

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    return app
