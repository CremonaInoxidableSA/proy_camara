"""Enumera cámaras USB disponibles y prueba resoluciones típicas (mide FPS real, no el nominal)."""
from __future__ import annotations

import argparse
import time

import cv2

BACKENDS = {"dshow": cv2.CAP_DSHOW, "msmf": cv2.CAP_MSMF}
MODES = [(640, 480), (1280, 720), (1920, 1080)]


def probe(index: int, backend: str, seconds: float) -> None:
    cap = cv2.VideoCapture(index, BACKENDS[backend])
    if not cap.isOpened():
        return
    print(f"\n== Cámara {index} ({backend}, {cap.getBackendName()}) ==")
    for w, h in MODES:
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, w)
        cap.set(cv2.CAP_PROP_FRAME_HEIGHT, h)
        cap.set(cv2.CAP_PROP_FPS, 30)
        ok, img = cap.read()
        if not ok:
            print(f"  {w}x{h}: sin frames")
            continue
        n, t0 = 0, time.monotonic()
        while time.monotonic() - t0 < seconds:
            if cap.read()[0]:
                n += 1
        fps = n / (time.monotonic() - t0)
        rh, rw = img.shape[:2]
        print(f"  pedido {w}x{h} -> entrega {rw}x{rh}, FPS medido {fps:.1f}, nominal {cap.get(cv2.CAP_PROP_FPS):.1f}")
    cap.release()


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--max-index", type=int, default=4)
    p.add_argument("--backend", choices=list(BACKENDS), default="msmf")
    p.add_argument("--seconds", type=float, default=3.0)
    a = p.parse_args()
    for i in range(a.max_index + 1):
        probe(i, a.backend, a.seconds)


if __name__ == "__main__":
    main()
