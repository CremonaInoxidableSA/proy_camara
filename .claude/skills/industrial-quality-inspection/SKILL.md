---
name: industrial-quality-inspection
description: Specialized industrial computer vision engineering for the mortadella conveyor inspection project. Use when developing, modifying, debugging or evaluating product detection, SKU identification, visual anomaly detection, image alignment, defect classification, object tracking, industrial counting, USB camera capture and real-time quality inspection.
---

# Industrial Quality Inspection

## Project context

This project develops an industrial visual inspection engine for packaged mortadella products moving on a conveyor belt.

Products:
- Are separated from each other.
- Can have slightly different orientations and positions.
- Can appear simultaneously in the camera field of view.
- Have different packaging designs, colors and SKUs.

The initial camera is a conventional USB webcam. The architecture must support future industrial USB 3.0 cameras.

## 0. Confirmed site facts and decisions (validated with the user, 2026-12-22)

- Throughput: about one product enters the field of view per second. Each product stays in view for several frames, so inspect several frames per track and decide once.
- Belt: white. Lighting: controlled. Camera to belt: 50 cm.
- Measured USB webcam: "USB2.0 PC CAMERA", VID:PID 18EC:3399. It delivers at most 640x480 at about 30 FPS (DSHOW and MSMF), with no manual exposure and no focus control (set() returns False). Always select it by name or VID:PID, never by bare index: index order differs between MSMF and DSHOW, and the laptop's integrated camera occupies another index.
- Resolution is limited: at about 0.8 mm/px, defects smaller than about 3–4 mm may be unreliable. Measure this; do not assume it. Recommend a higher-resolution camera with manual exposure if small cuts must be caught.
- Real defect types to prioritise: package ruptures/tears, product bursts ("explosiones" of the sausage casing, product protruding), cuts. Secondary: holes, seal failures, deformation, missing labels, colour deviations.
- No real defective samples exist. Anomaly models train on healthy images only (PatchCore is the primary candidate; EfficientAD is an alternative to measure).
- Thresholds come from held-out healthy images, for example a high percentile of their scores plus a configurable margin per SKU. Report the false-reject rate measured on held-out healthy images.
- Synthetic defects (pasted cuts, holes, bursts, occluded labels) may be used only to sanity-check sensitivity. Always label such results "synthetic" and never present them as real precision or recall.
- Persistence: SQLite (WAL mode, via SQLAlchemy) plus images on disk. No MySQL server.
- Access: no login and no admin PIN (the user removed the PIN on 2026-12-22). The dashboard is for the local network only; never expose it to the Internet.
- Hardware: GTX 1050 (3 GB, Pascal sm_61). Before installing torch, verify that the chosen CUDA build still supports sm_61. Keep CPU fallback working.
- Environment: `.venv` with Python 3.13. Pin every dependency version in `requirements.txt`.
- Status (2026-12-22): all phases have a working implementation driven from the web UI: capture, calibration, per-SKU samples (webcam photo, upload, video), PatchCore training per SKU with versioning, image tests, live tracking/counting (capture, tracking and inference in separate threads), records with operator review, measured metrics. Live counting is validated only on a synthetic belt video; real belt videos are not available yet (only still images).

## 1. Product reference management

- Maintain independent reference datasets for every SKU.
- Never compare products against an unrelated SKU.
- Support training with healthy product images.
- Support defective product examples when available.
- Maintain model versions and configuration per SKU.
- Prevent accidental overwriting of other SKU models.

## 2. Object detection and tracking

- Use YOLO for product detection.
- Evaluate ByteTrack or alternative tracking algorithms.
- Assign a unique tracking identity to each product.
- Handle multiple simultaneous detections.
- Prevent duplicate product counting.
- Handle lost tracks and temporary detection failures.

## 3. Image normalization

Implemented in `inspection/vision/pipeline.py` (PIPELINE_VERSION 2): known-size rectangle fit per SKU (reference = median blob size of healthy train samples), coverage gate against the convex hull, photometric gain against the empty-belt reference, explicit not-inspected reasons (borde, forma, desenfoque, sin_cuadros, obstruido), and a contact zone for objects touching the product (hands). The trainer re-crops every sample from its source image; samples without a source are excluded and reported. Measured on the user's photos: the fit does not improve the score separation on clean, static photos (it slightly narrows it: min defect / max healthy test 1.17/0.70 vs 1.28/0.62 without the fit, 3 defects). Its value is that held or shadowed products are no longer blocked or deformed. Do not claim more.

Before anomaly analysis:
- Segment the product from the background.
- Normalize rotation and position.
- Correct scale and perspective where necessary.
- Preserve real defects.
- Avoid classifying normal positioning differences as anomalies.

## 4. Anomaly detection

Evaluate Anomalib models, especially PatchCore and EfficientAD.

Prioritize healthy reference images for initial training.

Detect and localize:
- Packaging tears.
- Holes and perforations.
- Damaged seals.
- Deformations.
- Missing or incorrect labels.
- Abnormal color variations.
- Packaging defects.

Use anomaly maps and configurable thresholds.

Maintain independent thresholds and inspection regions for every SKU.

## 5. Real-time processing

Prioritize:
- Low latency.
- Stable frame processing.
- Independent capture and inference pipelines.
- Controlled frame queues.
- No accumulation of stale frames.
- Measured FPS and processing latency.
- Long-duration operational stability.

Do not optimize speed by silently compromising inspection accuracy.

## 6. Industrial counting

A product must be counted only once.

Never count individual frames as products.

Implement:
- Tracking-based product identity.
- Inspection state management.
- Virtual counting line.
- Idempotent inspection records.
- Persistent counters.
- Recovery from tracking interruptions.

## 7. Camera abstraction

Use OpenCV VideoCapture for the initial USB webcam.

Keep camera capture independent of the inspection engine.

Allow future camera adapters for industrial USB3 Vision cameras and vendor-specific SDKs.

Do not introduce RTSP dependencies unless explicitly required by a future camera integration.

## 8. Validation

Every inspection model must be validated using independent images.

Measure:
- Precision.
- Recall.
- False positive rate.
- False negative rate.
- SKU identification accuracy.
- Counting accuracy.
- FPS.
- End-to-end latency.

Never claim industrial accuracy without measured results.

## 9. Development rules

- Follow modular architecture.
- Write maintainable and tested Python code.
- Keep configuration outside source code.
- Avoid hardcoded SKU-specific logic.
- Add automated tests for critical processing modules.
- Document model training and deployment.
- Never replace real inference with simulated detections.
- Never advance a development stage without validating the previous one.

## 10. Priority

The primary objective is reliable detection of defective products while avoiding false rejection of healthy products.

Accuracy, traceability and reliable industrial counting take priority over cosmetic features.