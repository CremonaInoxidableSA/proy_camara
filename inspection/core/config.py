"""Configuración del sistema, validada con pydantic y cargada desde YAML.

Los parámetros que el operador ajusta desde la interfaz (segmentación, línea de conteo, etc.)
se guardan en `data/settings.json` y se superponen a `config/system.yaml` al arrancar.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Literal, Optional

import yaml
from pydantic import BaseModel, Field, model_validator


class CameraConfig(BaseModel):
    type: Literal["webcam", "video_file"] = "webcam"
    # Selección del dispositivo. Si device_name está definido tiene prioridad sobre device_index:
    # el orden de índices cambia entre backends (MSMF/DSHOW) y al reconectar USB.
    device_name: Optional[str] = None      # coincidencia exacta o parcial (sin mayúsculas)
    device_vid_pid: Optional[str] = None   # p.ej. "18EC:3399", desambigua cámaras con el mismo nombre
    device_index: int = Field(0, ge=0)
    backend: Literal["dshow", "msmf", "any"] = "msmf"
    width: int = Field(1280, gt=0)
    height: int = Field(720, gt=0)
    fps: float = Field(30, gt=0)
    fourcc: Optional[str] = "MJPG"
    # None = no tocar el control (dejar lo que el driver tenga). Muchos drivers genéricos
    # aceptan set() pero aplican mal la exposición manual: verificar con tools.list_cameras.
    auto_exposure: Optional[bool] = None
    exposure: Optional[float] = None
    autofocus: Optional[bool] = None
    focus: Optional[float] = None
    gain: Optional[float] = None
    video_path: Optional[str] = None
    video_loop: bool = True
    video_realtime: bool = True

    @model_validator(mode="after")
    def _check(self) -> "CameraConfig":
        if self.type == "video_file" and not self.video_path:
            raise ValueError("camera.video_path es obligatorio cuando camera.type == 'video_file'")
        if self.fourcc is not None and len(self.fourcc) != 4:
            raise ValueError("camera.fourcc debe tener exactamente 4 caracteres")
        return self


class ReconnectConfig(BaseModel):
    initial_delay_s: float = Field(0.5, gt=0)
    max_delay_s: float = Field(5.0, gt=0)
    read_failures_before_reconnect: int = Field(10, ge=1)


class StreamConfig(BaseModel):
    jpeg_quality: int = Field(80, ge=10, le=100)
    max_fps: float = Field(15, gt=0)


class ApiConfig(BaseModel):
    host: str = "0.0.0.0"
    port: int = 8000


class RecordingConfig(BaseModel):
    output_dir: str = "data/recordings"
    codec: str = "mp4v"


class SegmentationConfig(BaseModel):
    """Segmentación del producto sobre la banda blanca por distancia de color (Lab).

    Distancia = sqrt((l_weight·ΔL)² + Δa² + Δb²) contra el fondo. El fondo es la imagen de
    referencia de la banda vacía si fue capturada; si no, una superficie cuadrática ajustada al
    borde de la imagen (compensa viñeteado). l_weight < 1 reduce el efecto de las sombras.
    """
    threshold: float = Field(11.0, gt=0)
    l_weight: float = Field(0.15, ge=0, le=2)
    min_area_frac: float = Field(0.01, gt=0, lt=1)
    max_area_frac: float = Field(0.95, gt=0, le=1)
    morph_kernel: int = Field(7, ge=1, le=51)
    border_margin_px: int = Field(4, ge=0)
    downscale: int = Field(2, ge=1, le=8)
    mm_per_px: Optional[float] = Field(None, gt=0)   # escala medida en Calibración (para informar mm)
    # Control de tamaño por SKU, contra la mediana de sus sanas de entrenamiento (medida al entrenar).
    # Las tolerancias se suman a lo que ya varían las sanas del SKU (cada medida por separado), así la
    # variación normal (p. ej. el área cuando una zona clara del envase se confunde con la banda) no rechaza.
    # Faltante (corte limpio): defecto "tamaño" si área o largo < referencia x (peor sana - size_tolerance).
    size_check: bool = True
    size_tolerance: float = Field(0.05, ge=0.005, le=0.5)
    # Excedente: defecto "excedente" si el largo > referencia x (mayor sana + size_excess_tolerance).
    # Sólo el largo: una mano o una sombra agrandan el área y el ancho de la mancha.
    size_excess_check: bool = True
    size_excess_tolerance: float = Field(0.03, ge=0.005, le=0.5)


class NormalizationConfig(BaseModel):
    """Recorte canónico: rectángulo rotado del producto -> imagen fija, lado largo horizontal."""
    crop_width: int = Field(448, ge=64)
    crop_height: int = Field(192, ge=64)
    pad_frac: float = Field(0.04, ge=0, le=0.3)
    # Ajuste del rectángulo de tamaño conocido del SKU (ignora sombra, mano u objetos pegados)
    fit_known_size: bool = True
    # fracción mínima del rectángulo cubierta (envolvente convexa) si la mancha está entera a la vista.
    # Debajo: fragmento de segmentación (medido ~0,5). Entre 0,75 y 1 se inspecciona: puede faltar un
    # pedazo (defecto real) o haber una zona blanca del envase (etiqueta en un extremo: medido 0,87).
    min_coverage: float = Field(0.75, ge=0.3, le=1.0)
    border_coverage: float = Field(0.97, ge=0.5, le=1.0)  # exigida si la mancha toca el borde (mano vs. punta afuera)
    fit_angle_range: float = Field(8.0, ge=0, le=45)    # búsqueda de ángulo alrededor del estimado (grados)
    # Protrusión: fracción de la mancha fuera del rectángulo del SKU (1 - fill) mayor que la vista en las
    # sanas de entrenamiento + este margen => defecto por forma (solapa abierta, producto reventado).
    protrusion_margin: float = Field(0.02, ge=0, le=0.5)
    photometric: bool = True                            # corregir brillo/color contra la banda vacía de referencia


class AnomalyConfig(BaseModel):
    backbone: str = "wide_resnet50_2"
    feature_dim: int = Field(1024, ge=64)
    weights: str = "IMAGENET1K_V1"        # pesos estándar de PatchCore
    max_bank_patches: int = Field(30000, ge=1000)   # si se supera, coreset greedy
    device: Literal["auto", "cuda", "cpu"] = "auto"
    blur_sigma: float = Field(4.0, ge=0)
    rot180_augment: bool = True          # el producto puede entrar girado 180° en la banda
    cv_folds: int = Field(5, ge=2)
    threshold_quantile: float = Field(0.99, gt=0.5, le=1)
    default_margin: float = Field(0.15, ge=0, le=5)
    edge_ignore_frac: float = Field(0.03, ge=0, lt=0.3)
    test_fraction: float = Field(0.2, ge=0, lt=0.9)
    min_train_samples: int = Field(3, ge=2)
    batch_size: int = Field(8, ge=1)
    # Muestras sin imagen original (recortes de versiones anteriores del procesamiento): no se pueden
    # regenerar y mezclarían recortes distintos. Por defecto no se usan; el resultado lo informa.
    use_legacy_crops: bool = False


class SkuIdConfig(BaseModel):
    top_k: int = Field(3, ge=1)
    unknown_slack: float = Field(0.05, ge=0, le=1)   # similitud por debajo del mínimo visto - slack => desconocido


class TrackingConfig(BaseModel):
    iou_match: float = Field(0.2, ge=0, le=1)
    max_center_dist_frac: float = Field(0.25, gt=0, le=1)
    max_age_frames: int = Field(15, ge=1)
    min_hits: int = Field(3, ge=1)


class LiveConfig(BaseModel):
    inspect_frames_per_track: int = Field(5, ge=1, le=30)
    inspect_every_n_frames: int = Field(3, ge=1)
    max_inferences_per_frame: int = Field(2, ge=1)
    count_line_frac: float = Field(0.5, ge=0.05, le=0.95)
    count_axis: Literal["x", "y"] = "x"
    # line = al cruzar la línea virtual | exit = al salir del cuadro |
    # live = en cuanto se juntan `live_min_frames` cuadros completos del producto (sin línea)
    count_on: Literal["line", "exit", "live"] = "line"
    live_min_frames: int = Field(3, ge=1, le=10)
    # modo live: si ya tuvo cuadros buenos y queda este número de cuadros seguidos incompleto (saliendo de la
    # franja donde entra entero), se decide con lo juntado en vez de esperar a que salga del cuadro
    live_leave_frames: int = Field(3, ge=1, le=60)
    aggregate: Literal["median", "max", "mean"] = "median"
    # Disparo por software: se juntan los cuadros completos del producto y se analizan los mejores
    min_sharpness_ratio: float = Field(0.5, ge=0, le=1.5)   # nitidez mínima relativa a las muestras del SKU
    min_frame_gap: int = Field(2, ge=1)                     # separación mínima entre cuadros elegidos
    decision_wait_frames: int = Field(12, ge=0, le=120)     # tras cruzar la línea, cuadros extra para juntar candidatos


class PerformanceConfig(BaseModel):
    """Uso del equipo.

    cudnn_benchmark: sólo GPU. Apagado: con la GPU limitada por energía (medido 2026-12-23: 10 W, 139 MHz)
    medir algoritmos para cada tamaño de lote hacía muy lento el inicio del vivo y el primer producto.
    cpu_threads: hilos de cálculo de la red en CPU (0 = núcleos físicos - 1: queda uno para captura y
    seguimiento, que no deben esperar a la inferencia)."""
    cudnn_benchmark: bool = False
    process_priority: Literal["normal", "above_normal", "high"] = "above_normal"
    # Lote de inferencia en vivo (cuadros por pasada de la red). 0 = live.max_inferences_per_frame.
    infer_batch: int = Field(0, ge=0, le=32)
    warmup_batches: bool = False     # precalentar todos los tamaños de lote (sólo útil con cudnn_benchmark)
    cpu_threads: int = Field(0, ge=0, le=64)


class SystemConfig(BaseModel):
    data_dir: str = "data"
    camera: CameraConfig = CameraConfig()
    reconnect: ReconnectConfig = ReconnectConfig()
    stream: StreamConfig = StreamConfig()
    api: ApiConfig = ApiConfig()
    recording: RecordingConfig = RecordingConfig()
    segmentation: SegmentationConfig = SegmentationConfig()
    normalization: NormalizationConfig = NormalizationConfig()
    anomaly: AnomalyConfig = AnomalyConfig()
    sku_id: SkuIdConfig = SkuIdConfig()
    tracking: TrackingConfig = TrackingConfig()
    live: LiveConfig = LiveConfig()
    performance: PerformanceConfig = PerformanceConfig()


# Secciones que el operador puede editar desde la interfaz.
EDITABLE_SECTIONS = ("segmentation", "live", "tracking", "sku_id")


def load_config(path: str | Path) -> SystemConfig:
    """Carga el YAML. Los ajustes guardados desde la interfaz los aplica el servidor (apply_overrides)."""
    with Path(path).open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    return SystemConfig.model_validate(raw)


def apply_overrides(cfg: SystemConfig, overrides_path: Path) -> None:
    if not overrides_path.is_file():
        return
    data = json.loads(overrides_path.read_text(encoding="utf-8"))
    for section in EDITABLE_SECTIONS:
        if section in data:
            cur = getattr(cfg, section).model_dump()
            cur.update(data[section])
            setattr(cfg, section, type(getattr(cfg, section)).model_validate(cur))


def save_overrides(cfg: SystemConfig, overrides_path: Path) -> None:
    overrides_path.parent.mkdir(parents=True, exist_ok=True)
    data = {s: getattr(cfg, s).model_dump() for s in EDITABLE_SECTIONS}
    overrides_path.write_text(json.dumps(data, indent=2), encoding="utf-8")
