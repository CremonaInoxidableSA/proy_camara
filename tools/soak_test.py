"""Prueba de estabilidad prolongada de la captura.

Registra cada `--interval` segundos: FPS medido, frames, fallos, reconexiones, antigüedad
del último frame, memoria RSS e hilos. Resultado: CSV en data/logs/ + resumen final.

  python -m tools.soak_test --hours 8
  python -m tools.soak_test --video data/recordings/x.mp4 --hours 1
"""
from __future__ import annotations

import argparse
import csv
import logging
import time
from pathlib import Path

import psutil

from api.app import ROOT
from inspection.capture import CaptureWorker, build_source
from inspection.core.config import load_config


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--config", default=str(ROOT / "config" / "system.yaml"))
    p.add_argument("--video")
    p.add_argument("--hours", type=float, default=1.0)
    p.add_argument("--interval", type=float, default=10.0)
    a = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    cfg = load_config(a.config)
    if a.video:
        cfg.camera.type, cfg.camera.video_path, cfg.camera.video_loop = "video_file", a.video, True
    worker = CaptureWorker(build_source(cfg.camera), cfg.reconnect)
    proc = psutil.Process()
    out = ROOT / "data" / "logs" / f"soak_{time.strftime('%Y%m%d_%H%M%S')}.csv"
    out.parent.mkdir(parents=True, exist_ok=True)
    fields = ["t_s", "state", "fps", "frames_total", "read_failures_total", "reconnects_total",
              "last_frame_age_ms", "rss_mb", "threads"]
    end = time.monotonic() + a.hours * 3600
    t0 = time.monotonic()
    rows = []
    worker.start()
    try:
        with out.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=fields)
            w.writeheader()
            while time.monotonic() < end:
                time.sleep(a.interval)
                st = worker.status()
                row = {"t_s": round(time.monotonic() - t0, 1), "state": st.state, "fps": st.fps,
                       "frames_total": st.frames_total, "read_failures_total": st.read_failures_total,
                       "reconnects_total": st.reconnects_total, "last_frame_age_ms": st.last_frame_age_ms,
                       "rss_mb": round(proc.memory_info().rss / 2**20, 1), "threads": proc.num_threads()}
                w.writerow(row); fh.flush(); rows.append(row)
                print(row)
    except KeyboardInterrupt:
        pass
    finally:
        worker.stop()
    if len(rows) >= 2:
        fps = [r["fps"] for r in rows if r["state"] == "running"]
        print("\n=== Resumen ===")
        print(f"Duración: {rows[-1]['t_s']/3600:.2f} h | frames: {rows[-1]['frames_total']}")
        if fps:
            print(f"FPS min/medio/max: {min(fps):.1f} / {sum(fps)/len(fps):.1f} / {max(fps):.1f}")
        print(f"Reconexiones: {rows[-1]['reconnects_total']} | fallos de lectura: {rows[-1]['read_failures_total']}")
        print(f"RSS inicial/final: {rows[0]['rss_mb']} / {rows[-1]['rss_mb']} MB")
        print(f"CSV: {out}")


if __name__ == "__main__":
    main()
