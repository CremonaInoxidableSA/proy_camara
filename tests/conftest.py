import cv2
import numpy as np
import pytest


@pytest.fixture
def video_file(tmp_path):
    """Video de prueba (fixture de test, no un dato de producción): rectángulo que se desplaza."""
    path = tmp_path / "clip.mp4"
    w, h, n, fps = 320, 240, 30, 30.0
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    for i in range(n):
        img = np.full((h, w, 3), 255, np.uint8)
        cv2.rectangle(img, (i * 8, 80), (i * 8 + 60, 160), (40, 60, 200), -1)
        vw.write(img)
    vw.release()
    return path, n, fps
