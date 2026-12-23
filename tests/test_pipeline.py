"""Prueba de punta a punta por la API: SKU -> muestras -> entrenamiento -> inspección -> registros.

Usa la red real (wide_resnet50_2) en GPU si hay, si no en CPU. Las imágenes son un producto
SINTÉTICO de prueba (rectángulo texturado sobre fondo blanco): valida el flujo, no la precisión.
"""
import time

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from inspection.core.config import SystemConfig

pytestmark = pytest.mark.slow


def product(seed: int, defect: bool = False, at: tuple[int, int] | None = None) -> np.ndarray:
    rng = np.random.default_rng(seed)
    img = np.full((480, 640, 3), 245, np.uint8)
    tex = np.random.default_rng(7).integers(0, 30, (150, 440), dtype=np.uint8)  # mismo diseño en todas
    patch = np.dstack([60 + tex, 110 + tex, 170 + tex]).astype(np.uint8)
    cv2.putText(patch, "MORTADELA", (90, 90), cv2.FONT_HERSHEY_SIMPLEX, 1.6, (30, 30, 120), 4)
    if defect:
        cv2.line(patch, (150, 20), (260, 130), (10, 10, 10), 7)
        cv2.circle(patch, (330, 60), 16, (235, 235, 235), -1)
    cx, cy = at if at else (320 + rng.integers(-25, 25), 240 + rng.integers(-20, 20))
    ang = float(rng.uniform(-6, 6))
    m = cv2.getRotationMatrix2D((220, 75), ang, 1.0)
    m[:, 2] += (cx - 220, cy - 75)
    mask = cv2.warpAffine(np.full((150, 440), 255, np.uint8), m, (640, 480))
    warped = cv2.warpAffine(patch, m, (640, 480))
    img[mask > 0] = warped[mask > 0]
    noise = np.random.default_rng(seed + 99).normal(0, 2, img.shape)
    return np.clip(img + noise, 0, 255).astype(np.uint8)


def png(img) -> bytes:
    return cv2.imencode(".png", img)[1].tobytes()


@pytest.fixture
def client(video_file, tmp_path):
    path, _, _ = video_file
    cfg = SystemConfig.model_validate({
        "data_dir": str(tmp_path / "data"),
        "camera": {"type": "video_file", "video_path": str(path), "video_loop": True},
        "recording": {"output_dir": str(tmp_path / "rec")},
        "anomaly": {"cv_folds": 3, "min_train_samples": 3},
    })
    with TestClient(create_app(cfg)) as c:
        yield c


def wait_job(c, job_id, timeout=600):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        j = c.get(f"/api/jobs/{job_id}").json()
        if j["status"] in ("done", "failed"):
            return j
        time.sleep(0.5)
    raise TimeoutError("entrenamiento demasiado lento")


def test_full_flow(client):
    c = client
    sku = c.post("/api/skus", json={"code": "T1", "name": "Producto de prueba"}).json()
    sid = sku["id"]
    assert c.post("/api/skus", json={"code": "T1", "name": "x"}).status_code == 409

    files = [("files", (f"s{i}.png", png(product(i)), "image/png")) for i in range(8)]
    r = c.post(f"/api/skus/{sid}/samples/upload", files=files, data={"label": "good", "split": "auto"})
    assert r.status_code == 200, r.text
    assert len(r.json()["created"]) == 8 and not r.json()["errors"]
    samples = c.get(f"/api/skus/{sid}/samples").json()
    assert {s["split"] for s in samples} == {"train", "test"}  # división automática por fuente

    # imagen sin producto: error claro, no muestra vacía
    blank = np.full((480, 640, 3), 245, np.uint8)
    r = c.post(f"/api/skus/{sid}/samples/upload", files=[("files", ("vacia.png", png(blank), "image/png"))])
    assert r.json()["errors"] and not r.json()["created"]

    job = c.post(f"/api/skus/{sid}/train", json={"activate": True}).json()
    j = wait_job(c, job["id"])
    assert j["status"] == "done", j["error"]
    sku = c.get(f"/api/skus/{sid}").json()
    am = sku["active_model"]
    assert am and am["status"] == "ready" and am["threshold"] > 0
    assert am["evaluation"]["false_reject_test"]["n"] >= 1

    good, bad = product(100), product(101, defect=True)
    r = c.post("/api/inspect/images", files=[("files", ("sano.png", png(good), "image/png")),
                                             ("files", ("roto.png", png(bad), "image/png"))],
               data={"sku_mode": "fixed", "sku_id": str(sid)})
    assert r.status_code == 200, r.text
    imgs = r.json()["images"]
    s_good, s_bad = imgs[0]["products"][0]["score"], imgs[1]["products"][0]["score"]
    assert s_bad > s_good  # verificación de sensibilidad con defecto sintético, no una métrica real
    assert imgs[1]["products"][0]["decision"] == "defect"

    # revisión del operador -> estadísticas medidas
    items = c.get("/api/inspections").json()["items"]
    assert len(items) == 2
    for it in items:
        c.patch(f"/api/inspections/{it['id']}", json={"review": "defect" if it["score"] == s_bad else "good"})
    st = c.get("/api/stats").json()
    assert st["reviewed"] == 2 and st["confusion"]["tp"] == 1
    assert c.get("/api/inspections/export.csv").status_code == 200

    # registro -> dataset (reentrenar con correcciones del operador)
    r = c.post(f"/api/inspections/{items[0]['id']}/to-dataset", json={"label": "good", "split": "train"})
    assert r.status_code == 200 and r.json()["created"]


def belt_video(path, n_products=3, gap_frames=150, step=12, fps=30.0):
    """Productos (sintéticos) cruzando la banda de izquierda a derecha, uno por vez."""
    vw = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (640, 480))
    empty = np.full((480, 640, 3), 245, np.uint8)
    for _ in range(gap_frames):          # banda vacía al inicio: da tiempo a cargar la red
        vw.write(empty)
    for k in range(n_products):
        for cx in range(-240, 640 + 240, step):
            vw.write(product(500 + k, at=(cx, 240)))
        for _ in range(10):
            vw.write(empty)
    for _ in range(30):
        vw.write(empty)
    vw.release()


@pytest.mark.parametrize("count_on,live_n", [("line", 3), ("live", 3), ("live", 10)])
def test_live_counts_each_product_once(tmp_path, video_file, count_on, live_n):
    """live_n = 10 no se alcanza en el video (el producto entra completo ~16 cuadros, separados de a 2):
    se decide al salir de la franja completa, con los cuadros juntados, antes de dejar el cuadro."""
    data = str(tmp_path / "data")
    path, _, _ = video_file
    base = {"data_dir": data, "anomaly": {"cv_folds": 3, "min_train_samples": 3},
            "recording": {"output_dir": str(tmp_path / "rec")}}
    with TestClient(create_app(SystemConfig.model_validate(
            {**base, "camera": {"type": "video_file", "video_path": str(path)}}))) as c:
        sid = c.post("/api/skus", json={"code": "T1", "name": "x"}).json()["id"]
        files = [("files", (f"s{i}.png", png(product(i)), "image/png")) for i in range(8)]
        c.post(f"/api/skus/{sid}/samples/upload", files=files)
        assert wait_job(c, c.post(f"/api/skus/{sid}/train", json={}).json()["id"])["status"] == "done"

    vid = tmp_path / "belt.mp4"
    belt_video(vid)
    cfg = SystemConfig.model_validate({**base, "camera": {"type": "video_file", "video_path": str(vid),
                                                          "video_loop": False, "video_realtime": True},
                                       "live": {"count_on": count_on, "live_min_frames": live_n,
                                                "inspect_frames_per_track": max(5, live_n)}})
    with TestClient(create_app(cfg)) as c:
        t0 = time.monotonic()
        while not c.get("/api/camera/status").json()["ml"]["models_loaded"] and time.monotonic() - t0 < 30:
            time.sleep(0.2)
        assert c.post("/api/live/start", json={"sku_mode": "fixed", "sku_id": sid}).status_code == 200
        t0 = time.monotonic()
        while c.get("/api/camera/status").json()["camera"]["state"] == "running" and time.monotonic() - t0 < 60:
            time.sleep(0.3)
        time.sleep(1.0)
        st = c.post("/api/live/stop").json()
    assert st["total"] == 3, st                       # cada producto contado exactamente una vez
    assert st["lost_uncounted"] == 0
    assert st["counts"].get("not_inspected", 0) == 0  # todos se inspeccionaron antes de contarse
    if count_on == "live" and live_n == 3:            # decidido apenas juntó N cuadros, sin esperar la línea
        assert [r["n_frames"] for r in st["recent"]] == [3, 3, 3], st["recent"]
    if live_n == 10:                                  # no llegó a N: decidió al salir de la franja, con lo juntado
        assert all(3 <= r["n_frames"] < 10 for r in st["recent"]), st["recent"]
