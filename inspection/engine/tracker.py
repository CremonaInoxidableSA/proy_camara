"""Tracking de productos por IoU + distancia de centros con predicción de velocidad constante.

Variante simple del esquema de ByteTrack sin detector con puntajes: los productos sobre banda
blanca separados se segmentan con alta confianza, así que la asociación IoU con respaldo por
distancia es suficiente y no requiere dependencias. Un track perdido se mantiene `max_age`
frames (oclusión o fallo de segmentación) antes de cerrarse; así no se cuenta dos veces.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from inspection.core.config import TrackingConfig
from inspection.vision.segment import Detection


def iou(a, b) -> float:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    x1, y1, x2, y2 = max(ax, bx), max(ay, by), min(ax + aw, bx + bw), min(ay + ah, by + bh)
    inter = max(0, x2 - x1) * max(0, y2 - y1)
    union = aw * ah + bw * bh - inter
    return inter / union if union > 0 else 0.0


@dataclass
class Track:
    id: int
    det: Detection
    first_frame: int
    last_frame: int
    hits: int = 1
    lost: int = 0
    velocity: tuple[float, float] = (0.0, 0.0)
    centers: list[tuple[float, float]] = field(default_factory=list)
    matched_now: bool = True
    # estado de inspección (lo maneja el motor en vivo)
    data: dict = field(default_factory=dict)

    @property
    def center(self) -> tuple[float, float]:
        return self.det.center

    def predicted(self, frame_index: int | None = None) -> tuple[float, float]:
        """Centro esperado en `frame_index` (velocidad en px/frame x frames transcurridos, aunque
        el motor haya salteado frames)."""
        k = (frame_index - self.last_frame) if frame_index is not None else self.lost + 1
        return self.center[0] + self.velocity[0] * k, self.center[1] + self.velocity[1] * k


class ProductTracker:
    def __init__(self, cfg: TrackingConfig, frame_diag: float = 800.0) -> None:
        self.cfg = cfg
        self.frame_diag = frame_diag
        self.tracks: list[Track] = []
        self._next_id = 1

    def reset(self) -> None:
        self.tracks.clear()
        self._next_id = 1

    def update(self, dets: list[Detection], frame_index: int) -> tuple[list[Track], list[Track]]:
        """Asocia detecciones. Devuelve (tracks vivos, tracks cerrados en este paso)."""
        max_d = self.cfg.max_center_dist_frac * self.frame_diag
        pairs = []
        for ti, t in enumerate(self.tracks):
            px, py = t.predicted(frame_index)
            for di, d in enumerate(dets):
                ov = iou(t.det.bbox, d.bbox)
                dist = float(np.hypot(d.center[0] - px, d.center[1] - py))
                if ov >= self.cfg.iou_match or dist <= max_d:
                    pairs.append((ov, -dist, ti, di))
        pairs.sort(reverse=True)  # primero mayor IoU, luego menor distancia
        used_t, used_d = set(), set()
        for t in self.tracks:
            t.matched_now = False
        for _, _, ti, di in pairs:
            if ti in used_t or di in used_d:
                continue
            used_t.add(ti)
            used_d.add(di)
            t, d = self.tracks[ti], dets[di]
            gap = frame_index - t.last_frame
            if gap > 0:
                vx = (d.center[0] - t.center[0]) / gap
                vy = (d.center[1] - t.center[1]) / gap
                t.velocity = (0.6 * t.velocity[0] + 0.4 * vx, 0.6 * t.velocity[1] + 0.4 * vy)
            t.det, t.last_frame, t.lost, t.matched_now = d, frame_index, 0, True
            t.hits += 1
            t.centers.append(d.center)
        closed = []
        alive = []
        for ti, t in enumerate(self.tracks):
            if ti not in used_t:
                t.lost = frame_index - t.last_frame  # en frames reales, no en llamadas
            if t.lost > self.cfg.max_age_frames:
                closed.append(t)
            else:
                alive.append(t)
        for di, d in enumerate(dets):
            if di not in used_d:
                t = Track(self._next_id, d, frame_index, frame_index, centers=[d.center])
                self._next_id += 1
                alive.append(t)
        self.tracks = alive
        return alive, closed

    def confirmed(self, t: Track) -> bool:
        return t.hits >= self.cfg.min_hits
