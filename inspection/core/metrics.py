"""Métricas medidas (no estimadas): FPS en ventana deslizante y estadísticas de latencia."""
from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass


class FpsMeter:
    """FPS real calculado sobre los timestamps de los últimos `window_s` segundos."""

    def __init__(self, window_s: float = 2.0, clock=time.monotonic) -> None:
        self._window = window_s
        self._clock = clock
        self._ts: deque[float] = deque()
        self._lock = threading.Lock()

    def tick(self, t: float | None = None) -> None:
        t = self._clock() if t is None else t
        with self._lock:
            self._ts.append(t)
            self._trim(t)

    def _trim(self, now: float) -> None:
        while self._ts and now - self._ts[0] > self._window:
            self._ts.popleft()

    def fps(self, now: float | None = None) -> float:
        now = self._clock() if now is None else now
        with self._lock:
            self._trim(now)
            if len(self._ts) < 2:
                return 0.0
            span = self._ts[-1] - self._ts[0]
            return (len(self._ts) - 1) / span if span > 0 else 0.0


@dataclass(frozen=True)
class LatencySnapshot:
    count: int
    mean_ms: float
    p50_ms: float
    p95_ms: float
    max_ms: float


class LatencyStats:
    """Guarda las últimas N muestras de latencia (en segundos) y calcula percentiles."""

    def __init__(self, maxlen: int = 500) -> None:
        self._samples: deque[float] = deque(maxlen=maxlen)
        self._lock = threading.Lock()

    def add(self, seconds: float) -> None:
        with self._lock:
            self._samples.append(seconds)

    def snapshot(self) -> LatencySnapshot:
        with self._lock:
            data = sorted(self._samples)
        if not data:
            return LatencySnapshot(0, 0.0, 0.0, 0.0, 0.0)

        def pct(p: float) -> float:
            idx = min(len(data) - 1, max(0, round(p * (len(data) - 1))))
            return data[idx] * 1000.0

        return LatencySnapshot(
            count=len(data),
            mean_ms=sum(data) / len(data) * 1000.0,
            p50_ms=pct(0.50),
            p95_ms=pct(0.95),
            max_ms=data[-1] * 1000.0,
        )
