import threading
import time

import cv2
import numpy as np
import pytest

from inspection.capture import (CameraState, CaptureError, CaptureWorker, Frame, FrameSource,
                                LatestFrameBuffer, SourceInfo, VideoFileSource, VideoRecorder)
from inspection.core.config import CameraConfig, ReconnectConfig


def _frame(i):
    return Frame(np.zeros((2, 2, 3), np.uint8), i, time.monotonic(), time.time(), "t")


def test_buffer_wait_newer_timeout_and_wake():
    b = LatestFrameBuffer()
    assert b.wait_newer(0, 0.05) is None
    threading.Timer(0.05, lambda: b.put(_frame(1))).start()
    f = b.wait_newer(0, 1.0)
    assert f is not None and f.index == 1
    assert b.wait_newer(1, 0.05) is None  # no hay frame más nuevo


def test_video_file_no_loop_reads_all_then_ends(video_file):
    path, n, _ = video_file
    src = VideoFileSource(path, loop=False, realtime=False)
    info = src.open()
    assert (info.width, info.height) == (320, 240)
    count = 0
    while src.read() is not None:
        count += 1
    assert count == n and src.at_end()
    src.close()


def test_video_file_loop_restarts(video_file):
    path, n, _ = video_file
    src = VideoFileSource(path, loop=True, realtime=False)
    src.open()
    for _ in range(n * 2 + 5):
        assert src.read() is not None
    src.close()


def test_video_file_realtime_pacing(video_file):
    path, _, fps = video_file
    src = VideoFileSource(path, loop=False, realtime=True)
    src.open()
    t0 = time.monotonic()
    for _ in range(15):
        src.read()
    elapsed = time.monotonic() - t0
    assert elapsed == pytest.approx(15 / fps, abs=0.15)
    src.close()


def test_missing_file_raises(tmp_path):
    with pytest.raises(CaptureError):
        VideoFileSource(tmp_path / "nope.mp4").open()


def test_worker_reads_whole_file_and_ends(video_file):
    path, n, _ = video_file
    w = CaptureWorker(VideoFileSource(path, loop=False, realtime=False))
    w.start()
    deadline = time.monotonic() + 5
    while w.status().state != CameraState.ENDED.value and time.monotonic() < deadline:
        time.sleep(0.02)
    st = w.status()
    w.stop()
    assert st.state == "ended" or st.state == "stopped"
    assert st.frames_total == n
    assert w.buffer.latest().index == n


class FlakySource(FrameSource):
    """Doble de prueba: falla al abrir `open_failures` veces y luego deja de entregar frames
    tras `frames_before_drop` (simula desconexión del cable USB)."""

    def __init__(self, open_failures=2, frames_before_drop=5):
        self.open_failures = open_failures
        self.frames_before_drop = frames_before_drop
        self.opens = 0
        self.reads = 0

    @property
    def source_id(self):
        return "flaky"

    def open(self):
        self.opens += 1
        if self.opens <= self.open_failures:
            raise CaptureError("dispositivo no disponible")
        self.reads = 0
        return SourceInfo("flaky", 2, 2, 30.0, "test")

    def read(self):
        self.reads += 1
        if self.reads > self.frames_before_drop:
            return None
        time.sleep(0.001)
        return np.zeros((2, 2, 3), np.uint8), None

    def close(self):
        pass


def test_worker_backoff_and_reconnect():
    src = FlakySource(open_failures=2, frames_before_drop=5)
    rc = ReconnectConfig(initial_delay_s=0.01, max_delay_s=0.02, read_failures_before_reconnect=3)
    w = CaptureWorker(src, rc)
    w.start()
    deadline = time.monotonic() + 3
    while w.status().reconnects_total < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    st = w.status()
    w.stop()
    assert st.reconnects_total >= 2
    assert src.opens >= 2 + 1 + 2  # 2 fallidas + inicial + reconexiones
    # el índice es monotónico a través de reconexiones (no se reinicia)
    assert st.frames_total >= 10


def test_recorder_writes_playable_video(video_file, tmp_path):
    path, n, fps = video_file
    w = CaptureWorker(VideoFileSource(path, loop=False, realtime=False))
    rec = VideoRecorder(tmp_path / "rec", fps=fps, queue_size=1000)
    out = rec.start("SKU_TEST")
    w.add_listener(rec.on_frame)
    w.start()
    deadline = time.monotonic() + 5
    while w.status().frames_total < n and time.monotonic() < deadline:
        time.sleep(0.02)
    time.sleep(0.1)
    w.stop()
    res = rec.stop()
    assert res.frames_written + res.frames_dropped == n
    assert res.frames_dropped == 0
    cap = cv2.VideoCapture(str(out))
    assert int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) == n
    cap.release()
    assert (tmp_path / "rec" / (out.name + ".json")).is_file()


def test_config_requires_video_path():
    with pytest.raises(ValueError):
        CameraConfig(type="video_file")


def test_resolve_device_not_found_never_falls_back(monkeypatch):
    """Si la cámara configurada no está, se falla: nunca se abre otra cámara en su lugar."""
    import cv2_enumerate_cameras
    from inspection.capture.opencv_source import resolve_device_index

    class Cam:
        def __init__(self, index, name, vid, pid):
            self.index, self.name, self.vid, self.pid = index, name, vid, pid

    cams = [Cam(0, "Integrated Camera", 0x5986, 0x9106), Cam(1, "USB2.0 PC CAMERA", 0x18EC, 0x3399)]
    monkeypatch.setattr(cv2_enumerate_cameras, "enumerate_cameras", lambda backend: cams)
    cfg = CameraConfig(device_name="usb2.0 pc", backend="dshow")
    assert resolve_device_index(cfg) == (1, "USB2.0 PC CAMERA")
    cfg = CameraConfig(device_vid_pid="18EC:3399", backend="dshow")
    assert resolve_device_index(cfg)[0] == 1
    with pytest.raises(CaptureError):
        resolve_device_index(CameraConfig(device_name="Basler", backend="dshow"))
    with pytest.raises(CaptureError):
        resolve_device_index(CameraConfig(device_name="USB2.0", device_vid_pid="1234:5678", backend="dshow"))
