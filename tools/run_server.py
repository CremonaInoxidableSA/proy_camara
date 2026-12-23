"""Arranca el servidor de inspección (interfaz web en http://<ip>:8000).

Uso:
  python -m tools.run_server                         # usa config/system.yaml
  python -m tools.run_server --video data/recordings/x.mp4   # reproduce un video grabado
"""
from __future__ import annotations

import argparse
import logging

import uvicorn

from api.app import ROOT, create_app
from inspection.core.config import load_config


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--config", default=str(ROOT / "config" / "system.yaml"))
    p.add_argument("--video", help="Reproducir este archivo en vez de la cámara")
    p.add_argument("--no-loop", action="store_true")
    p.add_argument("--device", type=int, help="Índice de cámara USB")
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = load_config(args.config)
    if args.video:
        cfg.camera.type = "video_file"
        cfg.camera.video_path = args.video
        cfg.camera.video_loop = not args.no_loop
    if args.device is not None:
        cfg.camera.device_index = args.device
    uvicorn.run(create_app(cfg), host=cfg.api.host, port=cfg.api.port, log_level="info")


if __name__ == "__main__":
    main()
