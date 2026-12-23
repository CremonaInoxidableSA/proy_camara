"""Estado de la GPU NVIDIA (reloj, estado de energía, límite de potencia) leído con nvidia-smi.

Motivo (medido 2026-12-23): en esta notebook la GPU quedó limitada por software a 10 W, en P8 a
139 MHz bajo carga (máximo 1911 MHz), y el análisis pasó de ~130 ms a >1 s por cuadro. Eso no se ve
desde el programa salvo por la lentitud: este monitor lo muestra en la interfaz. Sólo lectura.
"""
from __future__ import annotations

import logging
import shutil
import subprocess
import threading
import time

log = logging.getLogger(__name__)

_FIELDS = ("name", "pstate", "clocks.sm", "clocks.max.sm", "temperature.gpu", "utilization.gpu",
           "enforced.power.limit", "clocks_throttle_reasons.sw_power_cap", "clocks_throttle_reasons.hw_slowdown",
           "clocks_throttle_reasons.sw_thermal_slowdown")


def _num(v: str):
    try:
        return float(v.split()[0])
    except (ValueError, IndexError):
        return None


def query_gpu(timeout: float = 3.0) -> dict | None:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, f"--query-gpu={','.join(_FIELDS)}", "--format=csv,noheader"],
                             capture_output=True, text=True, timeout=timeout,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
    except Exception as exc:  # noqa: BLE001
        log.debug("nvidia-smi falló: %s", exc)
        return None
    if not out:
        return None
    v = [x.strip() for x in out.splitlines()[0].split(",")]
    if len(v) < len(_FIELDS):
        return None
    return {"name": v[0], "pstate": v[1], "clock_mhz": _num(v[2]), "max_clock_mhz": _num(v[3]),
            "temp_c": _num(v[4]), "util_pct": _num(v[5]), "power_limit_w": _num(v[6]),
            "power_cap": v[7] == "Active", "hw_slowdown": v[8] == "Active", "thermal_slowdown": v[9] == "Active",
            "t": time.time()}


class GpuMonitor:
    """Consulta nvidia-smi cada `period_s` en un hilo aparte (nunca en el camino de la inspección)."""

    def __init__(self, period_s: float = 5.0) -> None:
        self.period_s = period_s
        self.last: dict | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if shutil.which("nvidia-smi") is None:
            return
        self._thread = threading.Thread(target=self._run, name="gpu-monitor", daemon=True)
        self._thread.start()

    def _run(self) -> None:
        while not self._stop.is_set():
            self.last = query_gpu()
            self._stop.wait(self.period_s)

    def stop(self) -> None:
        self._stop.set()
