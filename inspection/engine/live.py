"""Motor de inspección en vivo: segmentación -> tracking -> inspección multi-frame -> conteo.

- Tres hilos independientes: captura, seguimiento (segmentación + tracking + conteo en TODOS
  los frames, ~10 ms) e inferencia (red neuronal, ~130 ms). La inferencia nunca frena el
  seguimiento: si frenara, el producto "saltaría" entre frames, el tracker lo partiría en dos
  tracks y se perdería el conteo (medido: 2 de 3 productos contados antes de separarlos).
- El seguimiento toma siempre el frame MÁS RECIENTE (no acumula frames viejos); los que no
  alcanzó a procesar se cuentan como omitidos. La cola de inferencia es acotada: si está llena,
  ese frame no se analiza (se analiza uno posterior del mismo producto).
- Disparo por software: mientras el producto está a la vista, cada cuadro pasa por el mismo
  procesamiento que el entrenamiento (vision/pipeline.py: ajuste del rectángulo del SKU, corrección
  fotométrica, nitidez). Los cuadros utilizables se puntúan por calidad (nitidez relativa al SKU,
  cobertura, centrado) y se conservan los `inspect_frames_per_track` mejores, separados al menos
  `min_frame_gap` cuadros. Los no utilizables suman a un contador de MOTIVOS (borde, forma,
  desenfoque).
- La decisión se toma UNA vez: al cruzar la línea virtual se esperan `decision_wait_frames`
  cuadros más (o hasta que el producto deja de estar completo) para juntar candidatos; recién ahí
  se analizan los mejores en el hilo de inferencia y se agrega el resultado. Con count_on = "exit",
  al salir del cuadro. Con count_on = "live" no hay línea: en cuanto el producto juntó
  `live_min_frames` cuadros completos y utilizables se analizan y se decide (el producto sigue
  seguido hasta salir para no contarlo otra vez). Si no los junta, se decide al salir del cuadro.
  Si tuvo cuadros buenos y deja de estar completo (`live_leave_frames` cuadros seguidos en el borde),
  se decide con lo juntado sin esperar a que salga del cuadro.
  Si no hubo ningún cuadro utilizable el registro es `not_inspected` con el motivo más frecuente.
- Control de tamaño: un cuadro con el producto entero a la vista pero más chico que el SKU (le falta
  un pedazo, analyzer.size_result) cuenta como cuadro con defecto "tamaño"; si la mayoría de los
  cuadros juzgados lo ven así, el producto es defectuoso.
- El registro se inserta con uid "<sesión>:<track>": aunque se reintente, se cuenta una sola vez.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from collections import Counter
from dataclasses import dataclass

import cv2
import numpy as np

from inspection.capture import CaptureWorker, Frame, LatestFrameBuffer
from inspection.core.config import SystemConfig
from inspection.core.metrics import FpsMeter, LatencyStats
from inspection.engine.analyzer import DECISION_COLORS, Analyzer, CropResult, draw_detection, heatmap_overlay
from inspection.engine.tracker import ProductTracker, Track
from inspection.storage import Database, DataPaths, Inspection, InspectionSession, write_image
from inspection.storage.db import now
from inspection.vision.normalize import warp_rect
from inspection.vision.pipeline import (REASON_BLUR, REASON_BORDER, REASON_NO_FRAMES, REASON_OVERSIZE, REASON_SIZE, SIZE_REASONS,
                                        Candidate, ProductExtractor)
from inspection.vision.segment import BeltSegmenter

log = logging.getLogger(__name__)

AGG = {"median": np.median, "max": np.max, "mean": np.mean}
WAIT_LABELS = {"borde": "incompleto", "forma": "forma", "desenfoque": "movido"}
DECISION_LABELS = {"ok": "OK", "defect": "DEFECTO", "unknown_sku": "SKU?", "wrong_sku": "OTRO SKU",
                   "no_model": "SIN MODELO", "not_inspected": "NO INSP."}


@dataclass
class FinalDecision:
    decision: str
    score: float | None
    threshold: float | None
    sku_id: int | None
    sku_similarity: float | None
    sku_margin: float | None
    model_version_id: int | None
    frame_scores: list
    evidence: tuple[CropResult, np.ndarray] | None
    reason: str | None = None


def aggregate_track(results: list[tuple[CropResult, np.ndarray]], how: str) -> FinalDecision:
    """Decisión única por producto a partir de varias inspecciones (función pura, testeada)."""
    if not results:
        return FinalDecision("not_inspected", None, None, None, None, None, None, [], None)
    valid = [(r, c) for r, c in results if r.decision != "not_inspected"]
    if not valid:   # todos los cuadros analizados quedaron sin juzgar (p. ej. obstruidos)
        why = Counter(r.reason for r, _ in results if r.reason).most_common(1)
        return FinalDecision("not_inspected", None, None, None, None, None, None,
                             [round(r.score, 5) for r, _ in results if r.score is not None], results[0],
                             why[0][0] if why else None)
    results = valid
    decisions = Counter(r.decision for r, _ in results)
    skus = Counter(r.sku_id for r, _ in results if r.sku_id is not None)
    sku_id = skus.most_common(1)[0][0] if skus else None
    scored = [(r, c) for r, c in results if r.score is not None and r.sku_id == sku_id]
    frame_scores = [round(r.score, 5) for r, _ in results if r.score is not None]
    evidence = max(scored, key=lambda rc: rc[0].score) if scored else results[0]
    sims = [r.sku_similarity for r, _ in results if r.sku_similarity is not None and r.sku_id == sku_id]
    margins = [r.sku_margin for r, _ in results if r.sku_margin is not None and r.sku_id == sku_id]
    sim = float(np.median(sims)) if sims else None
    margin = float(np.median(margins)) if margins else None
    small = [(r, c) for r, c in results if r.reason in SIZE_REASONS]
    if small and len(small) * 2 > len(results):   # la mayoría de los cuadros ve un tamaño fuera del SKU
        why = Counter(r.reason for r, _ in small).most_common(1)[0][0]
        small = [(r, c) for r, c in small if r.reason == why]
        sc_small = [r.score for r, _ in small if r.score is not None]
        ext = (lambda rc: (rc[0].quality or {}).get("size_ratio", 1.0)) if why == REASON_SIZE else (
            lambda rc: -(rc[0].quality or {}).get("length_ratio", 1.0))
        ev = min(small, key=ext)
        return FinalDecision("defect", float(AGG[how](sc_small)) if sc_small else None, small[0][0].threshold,
                             small[0][0].sku_id, sim, margin, small[0][0].model_version_id, frame_scores, ev, why)
    non_scored = decisions["unknown_sku"] + decisions["no_model"] + decisions["wrong_sku"]
    if non_scored * 2 > len(results):  # mayoría no reconoce el producto
        dec = max(("wrong_sku", "unknown_sku", "no_model"), key=lambda d: decisions[d])
        return FinalDecision(dec, max(frame_scores) if frame_scores else None, evidence[0].threshold, sku_id,
                             sim, margin, evidence[0].model_version_id, frame_scores, evidence)
    scores = [r.score for r, _ in scored]
    thr = scored[0][0].threshold
    agg = float(AGG[how](scores))
    protr = [(r, c) for r, c in scored if r.reason == "protrusion"]
    if protr and len(protr) * 2 > len(scored):   # la mayoría de los cuadros ve algo que sobresale
        return FinalDecision("defect", agg, thr, sku_id, sim, margin, scored[0][0].model_version_id,
                             frame_scores, min(protr, key=lambda rc: rc[0].quality.get("fill", 1.0)), "protrusion")
    return FinalDecision("defect" if agg > thr else "ok", agg, thr, sku_id, sim, margin,
                         scored[0][0].model_version_id, frame_scores, evidence)


class LiveEngine:
    def __init__(self, cfg: SystemConfig, worker: CaptureWorker, segmenter: BeltSegmenter, analyzer: Analyzer,
                 db: Database, paths: DataPaths, extractor: ProductExtractor | None = None) -> None:
        self.cfg = cfg
        self.worker = worker
        self.segmenter = segmenter
        self.extractor = extractor or ProductExtractor(cfg.segmentation, cfg.normalization, segmenter)
        self.analyzer = analyzer
        self.db = db
        self.paths = paths
        self.annotated = LatestFrameBuffer()
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._lock = threading.Lock()          # protege t.data["results"/"pending"] entre hilos
        self._jobs: queue.Queue = queue.Queue(maxsize=max(8, 8 * cfg.live.inspect_frames_per_track))
        self._infer_thread: threading.Thread | None = None
        self._awaiting: list[tuple[Track, Frame]] = []   # cruzaron la línea, esperan análisis en curso
        self.session_id: int | None = None
        self.sku_mode = "auto"
        self.sku_id: int | None = None
        self._reset_stats()

    def _reset_stats(self) -> None:
        self.fps = FpsMeter(2.0)
        self.frame_latency = LatencyStats()     # captura -> frame procesado
        self.decision_latency = LatencyStats()  # captura del frame que dispara la decisión -> registro guardado
        self.infer_latency = LatencyStats()
        self.counts: Counter = Counter()
        self.frames_processed = 0
        self.frames_skipped = 0
        self.inferences = 0
        self.inference_dropped = 0   # frames candidatos no analizados porque la cola estaba llena
        self.lost_uncounted = 0
        self.reason_counts: Counter = Counter()   # motivos de los productos registrados sin inspeccionar
        self.last_error: str | None = None
        self.recent: list[dict] = []

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, sku_mode: str, sku_id: int | None) -> int:
        if self.running:
            raise RuntimeError("La inspección en vivo ya está en marcha")
        with self.db.session() as s:
            sess = InspectionSession(kind="live", sku_mode=sku_mode, sku_id=sku_id, source=self.worker.status().source_id)
            s.add(sess)
            s.flush()
            self.session_id = sess.id
        self.sku_mode, self.sku_id = sku_mode, sku_id
        self._reset_stats()
        self._stop.clear()
        self._awaiting = []
        self._last_frame = None
        self._warmup()
        self._infer_thread = threading.Thread(target=self._infer_loop, name="live-inference", daemon=True)
        self._infer_thread.start()
        self._thread = threading.Thread(target=self._run, name="live-engine", daemon=True)
        self._thread.start()
        return self.session_id

    def stop(self) -> dict:
        if not self.running:
            raise RuntimeError("La inspección en vivo no está en marcha")
        self._stop.set()
        self._thread.join(15)
        if self._infer_thread:
            self._infer_thread.join(10)
        st = self.status()
        with self.db.session() as s:
            sess = s.get(InspectionSession, self.session_id)
            sess.ended_at = now()
            sess.stats = {k: st[k] for k in ("counts", "frames_processed", "frames_skipped", "inferences", "inference_dropped",
                                         "not_inspected_reasons",
                                             "lost_uncounted", "frame_latency", "decision_latency", "infer_latency")}
        return st

    def status(self) -> dict:
        from dataclasses import asdict
        return {
            "running": self.running, "session_id": self.session_id, "sku_mode": self.sku_mode, "sku_id": self.sku_id,
            "fps": round(self.fps.fps(), 2), "frames_processed": self.frames_processed,
            "frames_skipped": self.frames_skipped, "inferences": self.inferences,
            "inference_dropped": self.inference_dropped, "inference_queue": self._jobs.qsize(),
            "not_inspected_reasons": dict(self.reason_counts),
            "lost_uncounted": self.lost_uncounted, "counts": dict(self.counts), "total": sum(self.counts.values()),
            "frame_latency": asdict(self.frame_latency.snapshot()),
            "decision_latency": asdict(self.decision_latency.snapshot()),
            "infer_latency": asdict(self.infer_latency.snapshot()),
            "last_error": self.last_error, "recent": list(self.recent[-12:]),
            "count_line_frac": self.cfg.live.count_line_frac, "count_axis": self.cfg.live.count_axis,
            "count_on": self.cfg.live.count_on,
        }

    # ---- bucle ----
    def _run(self) -> None:
        h, w = 480, 640
        tracker = ProductTracker(self.cfg.tracking)
        last = 0
        while not self._stop.is_set():
            f = self.worker.buffer.wait_newer(last, 1.0)
            if f is None:
                continue
            if last:
                self.frames_skipped += max(0, f.index - last - 1)
            last = f.index
            try:
                h, w = f.image.shape[:2]
                tracker.frame_diag = float(np.hypot(w, h))
                self._process(f, tracker)
            except Exception as exc:  # noqa: BLE001 — un frame malo no debe detener la línea
                log.exception("Error procesando frame %d", f.index)
                self.last_error = f"{type(exc).__name__}: {exc}"
        # al detener: los que cruzaron se deciden con lo juntado; el resto se informa
        by_exit = self.cfg.live.count_on in ("exit", "live")
        for t in tracker.tracks:
            if t.data.get("decided") or self._last_frame is None:
                continue
            if t.data.get("crossed_at") is not None or (by_exit and tracker.confirmed(t)):
                self._submit(t, self._last_frame)
        deadline = time.monotonic() + 5
        while self._awaiting and time.monotonic() < deadline:
            self._flush_awaiting()
            time.sleep(0.02)
        for t, f in self._awaiting:
            self._finalize(t, f)
        self._awaiting = []
        for t in tracker.tracks:
            if not t.data.get("counted") and t.data.get("crossed_at") is None and tracker.confirmed(t):
                self.lost_uncounted += 1

    def _warmup(self) -> None:
        """Primera pasada por la red (CUDA/cuDNN tarda ~1 s la primera vez): antes de mirar la banda."""
        if not self.analyzer.registry.all():
            return
        n = self.cfg.normalization
        dummy = np.full((n.crop_height, n.crop_width, 3), 128, np.uint8)
        # con cudnn.benchmark cada tamaño de lote nuevo se mide la primera vez (~0,5-1 s): se hace acá,
        # antes de mirar la banda, y no con el primer producto
        # una sola vez por proceso (y otra si se recargan los modelos): no en cada inicio del vivo
        gen = self.analyzer.registry.generation
        if getattr(self.analyzer, "_warm_generation", None) == gen:
            return
        sizes = range(1, self._infer_batch() + 1) if self.cfg.performance.warmup_batches else [1]
        try:
            t0 = time.perf_counter()
            for b in sizes:
                self.analyzer.analyze_crops([dummy] * b, self.sku_mode, self.sku_id)
            self.analyzer._warm_generation = gen
            log.info("Precalentamiento de la red: %.0f ms", (time.perf_counter() - t0) * 1000)
        except Exception:  # noqa: BLE001
            log.exception("Fallo el precalentamiento de la red")

    def _infer_batch(self) -> int:
        """Cuadros por pasada de la red (por defecto live.max_inferences_per_frame, como antes)."""
        return max(1, self.cfg.performance.infer_batch or self.cfg.live.max_inferences_per_frame)

    def _infer_loop(self) -> None:
        """Hilo de inferencia: toma trabajos (track, recorte) y agrega el resultado al track."""
        maxb = self._infer_batch()
        while not (self._stop.is_set() and self._jobs.empty()):
            try:
                batch = [self._jobs.get(timeout=0.2)]
            except queue.Empty:
                continue
            while len(batch) < maxb:
                try:
                    batch.append(self._jobs.get_nowait())
                except queue.Empty:
                    break
            crops = [c for _, c, _ in batch]
            try:
                t0 = time.perf_counter()
                res = self.analyzer.analyze_crops(crops, self.sku_mode, self.sku_id)
                self.infer_latency.add((time.perf_counter() - t0) / len(crops))
                self.inferences += len(crops)
            except Exception as exc:  # noqa: BLE001
                log.exception("Error de inferencia")
                self.last_error = f"{type(exc).__name__}: {exc}"
                res = [None] * len(batch)
            with self._lock:
                for (t, c, meta), r in zip(batch, res):
                    if r is not None:
                        intr = meta.get("_intrusion")
                        r.quality = meta
                        self.analyzer.apply_checks(r, intr)
                        t.data.setdefault("results", []).append((r, c))
                    t.data["pending"] -= 1

    def _submit(self, t: Track, f: Frame) -> None:
        """Disparo: manda a analizar los mejores cuadros juntados y espera el resultado para registrar."""
        if t.data.get("decided"):
            return
        t.data["decided"] = True
        pool = t.data.get("pool", [])
        for item in pool:
            with self._lock:
                t.data["pending"] = t.data.get("pending", 0) + 1
            try:
                self._jobs.put((t, item["crop"], item["meta"]), timeout=1.0)
            except queue.Full:
                with self._lock:
                    t.data["pending"] -= 1
                self.inference_dropped += 1
        self._awaiting.append((t, f))
        self._flush_awaiting()

    def _quality_score(self, c: Candidate) -> tuple[float, bool]:
        """(puntaje de calidad del cuadro, ¿nítido suficiente?)."""
        q = c.quality
        ref = None
        for m in self.analyzer.registry.all():
            if m.ref_size and c.ref_size and tuple(m.ref_size) == tuple(c.ref_size) and m.sharpness_ref:
                ref = m.sharpness_ref
        if self.sku_mode == "fixed" and self.sku_id is not None:
            m = self.analyzer.registry.get(self.sku_id)
            ref = m.sharpness_ref if m and m.sharpness_ref else ref
        rel = (q.get("sharpness", 0.0) / ref) if ref else 1.0
        sharp_ok = ref is None or rel >= self.cfg.live.min_sharpness_ratio
        score = min(rel, 1.5) / 1.5 * float(q.get("coverage", 1.0)) * (1.0 - 0.5 * float(q.get("center_offset", 0.0)))
        score *= max(0.1, 1.0 - 3.0 * float(q.get("intrusion", 0.0)))   # preferir cuadros sin mano encima
        return score, sharp_ok

    def _add_to_pool(self, t: Track, c: Candidate, f: Frame) -> None:
        lc = self.cfg.live
        score, sharp_ok = self._quality_score(c)
        if not sharp_ok:
            t.data.setdefault("reasons", Counter())[REASON_BLUR] += 1
            return
        meta = {**c.quality, "frame_index": f.index, "quality_score": round(score, 3), "rect": c.det.rect_dict(),
                "_frame": f.image, "_intrusion": c.intrusion}
        item = {"score": score, "idx": f.index, "crop": c.crop, "meta": meta}
        pool = t.data.setdefault("pool", [])
        near = [p for p in pool if abs(p["idx"] - f.index) < lc.min_frame_gap]
        if near:
            if all(score > p["score"] for p in near):
                for p in near:
                    pool.remove(p)
            else:
                return
        pool.append(item)
        pool.sort(key=lambda p: -p["score"])
        del pool[lc.inspect_frames_per_track:]
        t.data["dims"] = (c.raw.length_px, c.raw.width_px)

    def _live_frames_needed(self) -> int:
        lc = self.cfg.live
        return max(1, min(lc.live_min_frames, lc.inspect_frames_per_track))

    @staticmethod
    def _has_frames(t: Track) -> int:
        return len(t.data.get("pool", [])) + len(t.data.get("size_frames", []))

    def _live_ready(self, t: Track) -> bool:
        return self._has_frames(t) >= self._live_frames_needed()

    def _add_size_frame(self, t: Track, c: Candidate, r, f: Frame) -> None:
        """Cuadro con el producto entero pero más chico que el SKU: se guarda como resultado "tamaño"
        (no necesita la red), con un recorte de la mancha como evidencia."""
        lc, nc = self.cfg.live, self.cfg.normalization
        frames = t.data.setdefault("size_frames", [])
        if frames and f.index - frames[-1] < lc.min_frame_gap:
            return
        if len(frames) >= lc.inspect_frames_per_track:
            return
        frames.append(f.index)
        crop = warp_rect(f.image, c.raw.center, c.raw.size, c.raw.angle, nc.crop_width, nc.crop_height, nc.pad_frac)
        r.quality = {**r.quality, "frame_index": f.index, "rect": c.raw.rect_dict(), "_frame": f.image}
        with self._lock:
            t.data.setdefault("results", []).append((r, crop))
        t.data["dims"] = (c.raw.length_px, c.raw.width_px)

    def _flush_awaiting(self) -> None:
        keep = []
        for t, f in self._awaiting:
            with self._lock:
                busy = t.data.get("pending", 0) > 0
            if busy:
                keep.append((t, f))
            else:
                self._finalize(t, f)
        self._awaiting = keep

    def _process(self, f: Frame, tracker: ProductTracker) -> None:
        lc = self.cfg.live
        img = f.image
        h, w = img.shape[:2]
        self._last_frame = f
        fixed, sizes = self.analyzer.ref_sizes(self.sku_mode, self.sku_id)
        cands = self.extractor.extract(img, ref_sizes=sizes, fixed_ref=fixed)
        by_det = {id(c.det): c for c in cands}
        alive, closed = tracker.update([c.det for c in cands], f.index)

        # disparo por software: juntar los mejores cuadros de cada producto a la vista. Se juntan desde el
        # primer cuadro (también antes de confirmar el track): con el producto ocupando ~90 % del ancho sólo
        # hay unos 60-75 px de recorrido con el producto completo, y no se puede desperdiciar ninguno.
        # Sólo se DECIDE con el track confirmado (un objeto espurio nunca se cuenta).
        for t in alive:
            if not t.matched_now or t.data.get("decided"):
                continue
            c = by_det.get(id(t.det))
            if c is None:
                continue
            if c.ok:
                self._add_to_pool(t, c, f)
                t.data["out_streak"], t.data["waiting"] = 0, None
            elif (sr := self.analyzer.size_result(c, self.sku_mode, self.sku_id)) is not None:
                self._add_size_frame(t, c, sr, f)
                t.data["out_streak"], t.data["waiting"] = 0, None
            else:
                t.data.setdefault("reasons", Counter())[c.reason] += 1
                t.data["waiting"] = c.reason
                if c.reason == REASON_BORDER:
                    t.data["out_streak"] = t.data.get("out_streak", 0) + 1
            if lc.count_on != "live" or not tracker.confirmed(t):
                continue
            if self._live_ready(t):
                self._submit(t, f)   # decisión en vivo: ya hay cuadros completos suficientes
            elif self._has_frames(t) and t.data.get("out_streak", 0) >= lc.live_leave_frames:
                # tuvo cuadros buenos y salió de la franja donde está completo: decidir con lo juntado
                self._submit(t, f)

        # conteo por línea virtual (o por salida) y disparo de la decisión
        axis = 0 if lc.count_axis == "x" else 1
        line = lc.count_line_frac * (w if axis == 0 else h)
        for t in alive:
            if t.data.get("decided"):
                continue
            if t.matched_now and t.data.get("crossed_at") is None:
                side = np.sign(t.center[axis] - line)
                prev = t.data.get("side")
                if side != 0:
                    if prev is not None and side != prev and tracker.confirmed(t) and lc.count_on == "line":
                        t.data["crossed_at"] = f.index
                    t.data["side"] = side
            ca = t.data.get("crossed_at")
            if ca is not None:
                c = by_det.get(id(t.det)) if t.matched_now else None
                leaving = c is not None and not c.ok and c.reason == "borde"
                if f.index - ca >= lc.decision_wait_frames or leaving:
                    self._submit(t, f)
        for t in closed:
            if t.data.get("decided"):
                continue
            if t.data.get("crossed_at") is not None or (lc.count_on in ("exit", "live") and tracker.confirmed(t)):
                self._submit(t, f)
            elif tracker.confirmed(t):
                self.lost_uncounted += 1  # se perdió sin cruzar la línea: se informa, no se cuenta

        self._flush_awaiting()
        self._draw(img, alive, line if lc.count_on != "live" else None, axis, f)
        self.fps.tick()
        self.frames_processed += 1
        self.frame_latency.add(time.monotonic() - f.t_capture)

    def _finalize(self, t: Track, f: Frame) -> None:
        t.data["counted"] = True
        with self._lock:
            results = list(t.data.get("results", []))
        fd = aggregate_track(results, self.cfg.live.aggregate)
        reason = fd.reason
        if fd.decision == "not_inspected":
            if reason is None:
                rs = t.data.get("reasons") or Counter()
                reason = rs.most_common(1)[0][0] if rs else REASON_NO_FRAMES
            self.reason_counts[reason] += 1
        t.data.pop("pool", None)   # liberar cuadros retenidos
        t.data["final"] = fd.decision
        t.data["final_score"] = fd.score
        t.data["final_reason"] = reason
        sid = self.session_id
        crop_rel = heat_rel = ""
        if fd.evidence is not None and fd.evidence[1] is not None:
            r, crop = fd.evidence
            d = self.paths.inspection_dir(sid)
            cp, hp = d / f"t{t.id:06d}_crop.png", d / f"t{t.id:06d}_heat.jpg"
            write_image(cp, crop)
            write_image(hp, heatmap_overlay(crop, r.amap, r.threshold))
            crop_rel, heat_rel = self.paths.rel(cp), self.paths.rel(hp)
        quality = None
        if fd.evidence is not None and fd.evidence[0].quality:
            quality = {k: v for k, v in fd.evidence[0].quality.items() if not k.startswith("_")}
            frame = fd.evidence[0].quality.get("_frame")
            if frame is not None:   # cuadro completo de la evidencia: permite pasarlo al dataset
                fp = self.paths.inspection_dir(sid) / f"t{t.id:06d}_frame.jpg"
                write_image(fp, frame)
                quality["frame"] = self.paths.rel(fp)
        if fd.decision == "not_inspected":
            quality = {"reasons": dict(t.data.get("reasons") or {})}
        dims = t.data.get("dims", (t.det.length_px, t.det.width_px))
        rec = Inspection(
            uid=f"{sid}:{t.id}", session_id=sid, track_id=t.id, sku_id=fd.sku_id, sku_similarity=fd.sku_similarity,
            sku_margin=fd.sku_margin, model_version_id=fd.model_version_id, score=fd.score, threshold=fd.threshold,
            decision=fd.decision, n_frames=len(results), frame_scores=fd.frame_scores,
            crop_path=crop_rel, heatmap_path=heat_rel, length_px=dims[0], width_px=dims[1],
            latency_ms=round((time.monotonic() - f.t_capture) * 1000, 1), reason=reason, quality=quality,
        )
        saved, created = self.db.insert_inspection(rec)
        if created:
            self.counts[fd.decision] += 1
            self.decision_latency.add(time.monotonic() - f.t_capture)
            self.recent.append({"id": saved.id, "track_id": t.id, "decision": fd.decision, "score": fd.score,
                                "reason": reason,
                                "threshold": fd.threshold, "sku_id": fd.sku_id, "n_frames": rec.n_frames,
                                "t": time.strftime("%H:%M:%S")})
            self.recent = self.recent[-50:]
        t.data.pop("results", None)   # liberar recortes y cuadros retenidos

    def _draw(self, img: np.ndarray, tracks: list[Track], line: float | None, axis: int, f: Frame) -> None:
        vis = img.copy()
        h, w = vis.shape[:2]
        if line is not None:
            p1, p2 = ((int(line), 0), (int(line), h)) if axis == 0 else ((0, int(line)), (w, int(line)))
            cv2.line(vis, p1, p2, (255, 200, 0), 2)
        need = self._live_frames_needed() if self.cfg.live.count_on == "live" else self.cfg.live.inspect_frames_per_track
        for t in tracks:
            if not t.matched_now:
                continue
            final = t.data.get("final")
            if final:
                color = DECISION_COLORS.get(final, (200, 200, 200))
                sc = t.data.get("final_score")
                label = f"#{t.id} {DECISION_LABELS.get(final, final)}" + (f" {sc:.3f}" if sc is not None else "")
                if t.data.get("final_reason") == "protrusion":
                    label += " (protrusion)"
                elif t.data.get("final_reason") == REASON_SIZE:
                    label += " (tamano)"   # las fuentes de OpenCV no tienen ñ
                elif t.data.get("final_reason") == REASON_OVERSIZE:
                    label += " (excedente)"
            else:
                color = (0, 220, 255) if not t.det.touches_border else (150, 150, 150)
                n_pool = self._has_frames(t)
                state = "analizando" if t.data.get("decided") else f"{n_pool}/{need}"
                if not t.data.get("decided") and t.data.get("waiting"):
                    state += f" {WAIT_LABELS.get(t.data['waiting'], t.data['waiting'])}"   # por qué no avanza
                label = f"#{t.id} {state}"
            draw_detection(vis, t.det, label, color)
            if final:   # resultado grande sobre el producto (visible a distancia)
                txt = DECISION_LABELS.get(final, final)
                (tw, th), _ = cv2.getTextSize(txt, cv2.FONT_HERSHEY_DUPLEX, 1.4, 3)
                cx, cy = int(t.det.center[0] - tw / 2), int(t.det.center[1] + th / 2)
                cv2.putText(vis, txt, (cx, cy), cv2.FONT_HERSHEY_DUPLEX, 1.4, (0, 0, 0), 6, cv2.LINE_AA)
                cv2.putText(vis, txt, (cx, cy), cv2.FONT_HERSHEY_DUPLEX, 1.4, color, 3, cv2.LINE_AA)
        if self.recent:   # último resultado en la esquina
            r = self.recent[-1]
            txt = f"Ultimo: #{r['track_id']} {DECISION_LABELS.get(r['decision'], r['decision'])}" + (
                f" ({r['reason']})" if r.get("reason") else "")
            txt = txt.replace("ñ", "n")
            color = DECISION_COLORS.get(r["decision"], (200, 200, 200))
            (tw, th), _ = cv2.getTextSize(txt, cv2.FONT_HERSHEY_SIMPLEX, 0.7, 2)
            cv2.rectangle(vis, (6, 6), (16 + tw, 16 + th + 6), color, -1)
            cv2.putText(vis, txt, (11, 11 + th), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2, cv2.LINE_AA)
        self.annotated.put(Frame(vis, f.index, f.t_capture, f.t_wall, f.source_id))
