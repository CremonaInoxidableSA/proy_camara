import time

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from inspection.core.config import SystemConfig


@pytest.fixture
def client(video_file, tmp_path, monkeypatch):
    path, _, _ = video_file
    cfg = SystemConfig.model_validate({
        "camera": {"type": "video_file", "video_path": str(path), "video_loop": True},
        "recording": {"output_dir": str(tmp_path / "rec")},
        "data_dir": str(tmp_path / "data"),
    })
    with TestClient(create_app(cfg)) as c:
        deadline = time.monotonic() + 5
        while c.get("/api/camera/status").json()["camera"]["state"] != "running" and time.monotonic() < deadline:
            time.sleep(0.05)
        yield c


def test_status_and_snapshot(client):
    time.sleep(0.5)
    st = client.get("/api/camera/status").json()
    assert st["camera"]["state"] == "running"
    assert st["camera"]["frames_total"] > 0
    assert st["camera"]["info"]["width"] == 320
    r = client.get("/api/camera/snapshot.jpg")
    assert r.status_code == 200 and r.content[:2] == b"\xff\xd8"


def test_websocket_metrics(client):
    with client.websocket_connect("/ws/metrics") as ws:
        msg = ws.receive_json()
    assert {"camera", "stream_latency", "process", "recording"} <= msg.keys()


def test_recording_without_pin(client):
    """Sin PIN (decisión del usuario 2026-12-22): grabar no requiere credenciales."""
    r = client.post("/api/recording/start", json={"name": "SKU1"})
    assert r.status_code == 200, r.text
    assert client.post("/api/recording/start", json={}).status_code == 409  # ya grabando
    time.sleep(0.5)
    r = client.post("/api/recording/stop")
    assert r.status_code == 200 and r.json()["frames_written"] > 0
    assert any(x["name"].endswith(".mp4") for x in client.get("/api/recordings").json())


def test_index_served(client):
    assert "Inspección" in client.get("/").text
