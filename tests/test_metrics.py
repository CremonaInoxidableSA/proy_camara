from inspection.core.metrics import FpsMeter, LatencyStats


def test_fps_meter_exact():
    m = FpsMeter(window_s=10)
    for i in range(31):
        m.tick(i / 30.0)
    assert abs(m.fps(now=1.0) - 30.0) < 1e-6


def test_fps_meter_window_expires():
    m = FpsMeter(window_s=1.0)
    for i in range(10):
        m.tick(i * 0.1)
    assert m.fps(now=5.0) == 0.0


def test_latency_percentiles():
    s = LatencyStats()
    for ms in range(1, 101):
        s.add(ms / 1000)
    snap = s.snapshot()
    assert snap.count == 100
    assert round(snap.p50_ms) in (50, 51)
    assert round(snap.p95_ms) in (95, 96)
    assert round(snap.max_ms) == 100
