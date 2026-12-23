"""Procesamiento de imagen: ajuste del rectángulo del SKU, motivos y corrección fotométrica.

Imágenes SINTÉTICAS (producto texturado sobre banda blanca): validan la geometría y la lógica,
no la precisión con productos reales.
"""
import cv2
import numpy as np
import pytest

from inspection.core.config import NormalizationConfig, SegmentationConfig
from inspection.vision.fit import blob_mask, fit_known_rect
from inspection.vision.pipeline import REASON_BORDER, REASON_SHAPE, ProductExtractor
from inspection.vision.segment import BeltSegmenter, canonical_rect

L, W = 440, 150
BELT = 235


def scene(cx=320, cy=240, ang=0.0, hand=False, gain=1.0, length=L, seed=0):
    img = np.full((480, 640, 3), BELT, np.uint8)
    tex = np.random.default_rng(7).integers(0, 40, (W, length), dtype=np.uint8)
    patch = np.dstack([60 + tex, 100 + tex, 160 + tex]).astype(np.uint8)
    cv2.putText(patch, "LOTE 42", (40, 90), cv2.FONT_HERSHEY_SIMPLEX, 1.5, (20, 20, 90), 4)
    m = cv2.getRotationMatrix2D((length / 2, W / 2), ang, 1.0)
    m[:, 2] += (cx - length / 2, cy - W / 2)
    mask = cv2.warpAffine(np.full((W, length), 255, np.uint8), m, (640, 480))
    img[mask > 0] = cv2.warpAffine(patch, m, (640, 480))[mask > 0]
    if hand:   # "mano" color piel que entra desde el borde superior y toca el producto
        cv2.rectangle(img, (cx + 90, 0), (cx + 170, cy - 40), (120, 150, 200), -1)
        cv2.ellipse(img, (cx + 130, cy - 70), (70, 50), 0, 0, 360, (120, 150, 200), -1)
    noise = np.random.default_rng(seed).normal(0, 1.5, img.shape)
    return np.clip(img.astype(np.float32) * gain + noise, 0, 255).astype(np.uint8)


@pytest.fixture
def extractor():
    seg = BeltSegmenter(SegmentationConfig(), np.full((480, 640, 3), BELT, np.uint8))
    return ProductExtractor(seg.cfg, NormalizationConfig(), seg)


def test_fit_accuracy_with_and_without_hand():
    rng = np.random.default_rng(0)
    for i in range(20):
        cx, cy, ang = 320 + rng.uniform(-50, 50), 240 + rng.uniform(-25, 25), rng.uniform(-8, 8)
        m = np.zeros((480, 640), np.uint8)
        cv2.fillPoly(m, [np.round(cv2.boxPoints(((cx, cy), (L, W), ang))).astype(np.int32)], 255)
        if i % 2:
            cv2.circle(m, (int(cx) + 120, int(cy) - 90), 60, 255, -1)
            cv2.rectangle(m, (int(cx) + 90, 0), (int(cx) + 150, int(cy) - 60), 255, -1)
        c = max(cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)[0], key=cv2.contourArea)
        ctr, size, a = canonical_rect(cv2.minAreaRect(c))
        f = fit_known_rect(blob_mask(m.shape, c), ctr, a, (L, W), raw_size=size)
        assert np.hypot(f.center[0] - cx, f.center[1] - cy) < 1.5
        assert abs(f.angle - ang) < 0.6
        assert f.coverage > 0.97


def test_hand_held_product_is_inspected_and_crop_matches(extractor):
    clean = [c for c in extractor.extract(scene(), fixed_ref=(L, W)) if c.ok]
    held = extractor.extract(scene(hand=True), fixed_ref=(L, W))
    assert len(clean) == 1 and len(held) == 1
    h = held[0]
    assert h.raw.touches_border                       # la mancha (producto + mano) toca el borde
    assert h.ok, h.reason                             # pero el producto está completo: se inspecciona
    assert h.quality["fill"] < 0.95                   # se informa que hay algo pegado
    # la mano queda casi toda fuera del recorte; sólo cambia la franja donde la mano toca el producto
    diff = np.abs(h.crop.astype(np.int16) - clean[0].crop.astype(np.int16)).mean(2)
    assert np.median(diff) < 4


def test_without_reference_hand_blocks_inspection(extractor):
    """Sin tamaño de referencia (SKU sin modelo) se comporta como antes: mancha en el borde -> no inspeccionable."""
    c = extractor.extract(scene(hand=True))[0]
    assert not c.ok and c.reason == REASON_BORDER


def test_fragment_and_partial_have_reasons(extractor):
    frag = extractor.extract(scene(length=230), fixed_ref=(L, W))[0]
    assert not frag.ok and frag.reason == REASON_SHAPE
    partial = extractor.extract(scene(cx=60), fixed_ref=(L, W))[0]
    assert not partial.ok and partial.reason == REASON_BORDER


def test_photometric_correction_compensates_exposure(extractor):
    a = extractor.extract(scene(), fixed_ref=(L, W))[0]
    b = extractor.extract(scene(gain=0.82), fixed_ref=(L, W))[0]   # webcam bajó la exposición
    assert a.ok and b.ok
    g = np.array(b.quality["gain"])
    assert np.all(np.abs(g - 1 / 0.82) < 0.04)
    err_corr = np.abs(a.crop.astype(np.float32) - b.crop.astype(np.float32)).mean()
    raw_b = (a.crop.astype(np.float32) * 0.82)
    err_raw = np.abs(a.crop.astype(np.float32) - raw_b).mean()
    assert err_corr < 0.25 * err_raw


def test_aggregate_ignores_obstructed_frames():
    from inspection.engine.analyzer import CropResult
    from inspection.engine.live import aggregate_track
    ok = CropResult("ok", sku_id=1, score=0.5, threshold=1.0)
    obs = CropResult("not_inspected", sku_id=1, score=3.0, threshold=1.0, reason="obstruido")
    fd = aggregate_track([(obs, None), (ok, None), (obs, None)], "median")
    assert fd.decision == "ok" and fd.score == 0.5    # se decide con el cuadro limpio
    fd = aggregate_track([(obs, None), (obs, None)], "median")
    assert fd.decision == "not_inspected" and fd.reason == "obstruido"


def test_hand_marks_intrusion_zone_where_it_touches(extractor):
    c = extractor.extract(scene(hand=True), fixed_ref=(L, W))[0]
    assert c.ok and c.intrusion is not None
    h, w = c.intrusion.shape
    # la mano toca el borde superior del producto hacia la derecha del centro (cx + 90..170)
    ys, xs = np.nonzero(c.intrusion)
    assert ys.mean() < h / 2 and xs.mean() > w / 2
    assert c.intrusion.mean() < 0.25                  # sólo una franja, no todo el producto
    clean = extractor.extract(scene(), fixed_ref=(L, W))[0]
    assert clean.intrusion is None


def test_defect_under_hand_becomes_not_inspected_but_elsewhere_stays_defect():
    from types import SimpleNamespace

    from inspection.engine.analyzer import Analyzer, CropResult
    an = Analyzer.__new__(Analyzer)
    an.cfg = SimpleNamespace(normalization=NormalizationConfig())
    an.registry = SimpleNamespace(get=lambda _id: None)
    zone = np.zeros((64, 192), bool)
    zone[:20, 120:170] = True
    amap = np.zeros((64, 192), np.float32)
    amap[5:15, 130:160] = 3.0                         # anomalía justo donde está la mano
    r = an.apply_checks(CropResult("defect", score=3.0, threshold=1.0, amap=amap), zone)
    assert r.decision == "not_inspected" and r.reason == "obstruido"
    amap2 = np.zeros((64, 192), np.float32)
    amap2[40:55, 20:50] = 3.0                         # anomalía lejos de la mano: defecto real
    r2 = an.apply_checks(CropResult("defect", score=3.0, threshold=1.0, amap=amap2), zone)
    assert r2.decision == "defect"
    r3 = an.apply_checks(CropResult("ok", score=0.5, threshold=1.0, amap=amap2 * 0), zone)
    assert r3.decision == "ok"                        # nunca convierte nada en "ok"


def _size_analyzer(tol=0.08, check=True, xtol=0.03, xcheck=True, size_ref=None):
    from types import SimpleNamespace

    from inspection.engine.analyzer import Analyzer
    m = SimpleNamespace(sku_id=1, sku_code="A", ref_size=(L, W), threshold=1.0, model_version_id=7, fill_ref=None,
                        size_ref=size_ref or {"area_px": float(L * W), "length_px": float(L), "min_ratio": 0.98, "n": 5,
                                              "min_area_ratio": 0.98, "min_length_ratio": 0.99, "max_length_ratio": 1.01})
    an = Analyzer.__new__(Analyzer)
    an.cfg = SimpleNamespace(normalization=NormalizationConfig(),
                             segmentation=SegmentationConfig(size_check=check, size_tolerance=tol,
                                                             size_excess_check=xcheck, size_excess_tolerance=xtol))
    an.registry = SimpleNamespace(get=lambda i: m if i == 1 else None, all=lambda: [m])
    return an


def test_size_check_detects_missing_piece(extractor):
    from inspection.engine.analyzer import CropResult
    from inspection.vision.pipeline import REASON_SIZE
    an = _size_analyzer()
    # sano: mismo tamaño que el SKU -> el control no cambia nada
    c = extractor.extract(scene(), fixed_ref=(L, W))[0]
    r = an.apply_checks(CropResult("ok", sku_id=1, score=0.5, threshold=1.0, quality=c.quality), c.intrusion)
    assert r.decision == "ok" and r.quality["size_ratio"] > 0.97
    # corte limpio del 15 %: se recorta y se inspecciona, pero es más chico que el SKU -> defecto "tamaño"
    c = extractor.extract(scene(length=int(L * 0.85)), fixed_ref=(L, W))[0]
    assert c.ok
    r = an.apply_checks(CropResult("ok", sku_id=1, score=0.5, threshold=1.0, quality=c.quality), c.intrusion)
    assert r.decision == "defect" and r.reason == REASON_SIZE and r.quality["size_ratio"] < 0.9
    # con tolerancia alta (20 %) el mismo producto pasa
    r = _size_analyzer(tol=0.2).apply_checks(CropResult("ok", sku_id=1, score=0.5, threshold=1.0,
                                                        quality=dict(c.quality)), c.intrusion)
    assert r.decision == "ok"
    # sin el control activado, tampoco
    r = _size_analyzer(check=False).apply_checks(CropResult("ok", sku_id=1, score=0.5, threshold=1.0,
                                                            quality=dict(c.quality)), c.intrusion)
    assert r.decision == "ok"


def test_big_missing_piece_is_size_defect_not_just_shape(extractor):
    from inspection.vision.pipeline import REASON_SIZE
    an = _size_analyzer()
    c = extractor.extract(scene(length=int(L * 0.6)), fixed_ref=(L, W))[0]
    assert not c.ok and c.reason == REASON_SHAPE
    r = an.size_result(c, "fixed", 1)
    assert r is not None and r.decision == "defect" and r.reason == REASON_SIZE and r.sku_id == 1
    assert an.size_result(c, "auto", None) is not None          # mismo rectángulo de referencia -> mismo SKU
    assert _size_analyzer(check=False).size_result(c, "fixed", 1) is None
    # producto que toca el borde: no se mide tamaño (puede estar saliendo del cuadro)
    assert an.size_ratio({"raw_area_px": 10.0, "raw_length_px": 10.0, "touches_border": True},
                         an.registry.get(1)) is None


def test_aggregate_size_frames_majority_is_defect():
    from inspection.engine.analyzer import CropResult
    from inspection.engine.live import aggregate_track
    from inspection.vision.pipeline import REASON_SIZE
    small = CropResult("defect", sku_id=1, threshold=1.0, reason=REASON_SIZE, quality={"size_ratio": 0.7})
    ok = CropResult("ok", sku_id=1, score=0.5, threshold=1.0)
    fd = aggregate_track([(small, None), (small, None), (ok, None)], "median")
    assert fd.decision == "defect" and fd.reason == REASON_SIZE
    fd = aggregate_track([(small, None), (ok, None), (ok, None)], "median")
    assert fd.decision == "ok"                                     # un solo cuadro no alcanza


def test_size_reference_from_healthy_samples():
    from inspection.training.trainer import TrainingManager
    qs = [{"raw_area_px": a, "raw_length_px": ln} for a, ln in ((1000, 100), (1010, 101), (990, 99), (950, 100))]
    qs.append({"raw_area_px": 5, "raw_length_px": 5, "touches_border": True})   # se ignora
    sr = TrainingManager._size_reference(qs)
    assert sr["n"] == 4 and sr["area_px"] == 995.0 and sr["length_px"] == 100.0
    assert abs(sr["min_ratio"] - 950 / 995) < 1e-3
    assert abs(sr["min_area_ratio"] - 950 / 995) < 1e-3          # cada medida por separado
    assert sr["min_length_ratio"] == 0.99 and sr["max_length_ratio"] == 1.01
    assert TrainingManager._size_reference(qs[:2]) is None


def test_size_limits_follow_healthy_variation():
    """Caso medido en planta: sanas con el mismo largo pero el área un 13 % menor (zona clara del envase
    confundida con la banda). Con límites por medida no se rechazan; un corte que acorta el largo sí."""
    from inspection.vision.pipeline import REASON_SIZE
    ref = {"area_px": 61117.0, "length_px": 559.8, "n": 16, "min_ratio": 0.8712,
           "min_area_ratio": 0.8712, "min_length_ratio": 0.988, "max_length_ratio": 1.01}
    an = _size_analyzer(tol=0.05, size_ref=ref)
    m = an.registry.get(1)
    for area, length in ((51822.5, 558.6), (51856.0, 562.6), (55106.5, 560.9), (68644.5, 559.9)):  # sanas reales
        assert an.size_verdict({"raw_area_px": area, "raw_length_px": length}, m) is None
    assert an.size_verdict({"raw_area_px": 50000.0, "raw_length_px": 0.9 * 559.8}, m) == REASON_SIZE   # corte de 10 %
    assert an.size_verdict({"raw_area_px": 40000.0, "raw_length_px": 559.8}, m) == REASON_SIZE          # falta área


def test_excess_length_is_detected_but_small_excess_tolerated(extractor):
    from inspection.engine.analyzer import CropResult
    from inspection.vision.pipeline import REASON_OVERSIZE
    an = _size_analyzer()
    m = an.registry.get(1)
    assert an.size_verdict({"raw_area_px": L * W, "raw_length_px": L + 4}, m) is None     # +4 px: tolerado
    c = extractor.extract(scene(length=int(L * 1.08)), fixed_ref=(L, W))[0]
    assert c.ok
    r = an.apply_checks(CropResult("ok", sku_id=1, score=0.5, threshold=1.0, quality=c.quality), c.intrusion)
    assert r.decision == "defect" and r.reason == REASON_OVERSIZE
    r = _size_analyzer(xcheck=False).apply_checks(CropResult("ok", sku_id=1, score=0.5, threshold=1.0,
                                                             quality=dict(c.quality)), c.intrusion)
    assert r.decision == "ok"
    r = _size_analyzer(xtol=0.1).apply_checks(CropResult("ok", sku_id=1, score=0.5, threshold=1.0,
                                                         quality=dict(c.quality)), c.intrusion)
    assert r.decision == "ok"


def test_old_size_reference_still_works():
    """Modelos entrenados con la primera versión del control (sólo min_ratio): mismo criterio para área
    y largo, y sin excedente medido el largo máximo sano es la referencia."""
    from inspection.vision.pipeline import REASON_OVERSIZE, REASON_SIZE
    an = _size_analyzer(tol=0.05, xtol=0.03, size_ref={"area_px": 1000.0, "length_px": 100.0, "min_ratio": 0.87, "n": 5})
    m = an.registry.get(1)
    assert an.size_verdict({"raw_area_px": 850.0, "raw_length_px": 100.0}, m) is None
    assert an.size_verdict({"raw_area_px": 800.0, "raw_length_px": 100.0}, m) == REASON_SIZE
    assert an.size_verdict({"raw_area_px": 1000.0, "raw_length_px": 104.0}, m) == REASON_OVERSIZE
