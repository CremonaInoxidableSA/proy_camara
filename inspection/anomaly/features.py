"""Extractor de características CNN preentrenado (ImageNet), compartido por PatchCore y la
identificación de SKU: una sola pasada por la red por recorte.

- Características por parche: layer2 + layer3 (layer3 re-muestreada a la grilla de layer2),
  agregación local 3x3 y reducción de canales a `feature_dim` (como PatchCore original).
- Descriptor global: promedio espacial de layer3, normalizado L2 (para comparar SKUs).
"""
from __future__ import annotations

import logging
import threading

import numpy as np
import torch
import torch.nn.functional as F
import torchvision
from torchvision.models.feature_extraction import create_feature_extractor

log = logging.getLogger(__name__)

_MEAN = torch.tensor([0.485, 0.456, 0.406]).view(1, 3, 1, 1)
_STD = torch.tensor([0.229, 0.224, 0.225]).view(1, 3, 1, 1)


def pick_device(pref: str) -> torch.device:
    if pref == "cpu":
        return torch.device("cpu")
    if torch.cuda.is_available():
        try:
            torch.zeros(1, device="cuda").sum().item()  # verifica que el build soporte la GPU (sm_61)
            return torch.device("cuda")
        except Exception as exc:  # noqa: BLE001
            log.warning("CUDA disponible pero no utilizable (%s): se usa CPU", exc)
    if pref == "cuda":
        log.warning("Se pidió CUDA pero no está disponible: se usa CPU")
    return torch.device("cpu")


class FeatureExtractor:
    def __init__(self, backbone: str = "wide_resnet50_2", feature_dim: int = 1024, device: str = "auto",
                 weights: str = "IMAGENET1K_V1", cudnn_benchmark: bool = True) -> None:
        self.device = pick_device(device)
        if self.device.type == "cuda" and cudnn_benchmark:
            # recorte de tamaño fijo: cuDNN mide y elige el algoritmo más rápido (una vez por tamaño de lote)
            torch.backends.cudnn.benchmark = True
        self.backbone = backbone
        self.feature_dim = feature_dim
        model = torchvision.models.get_model(backbone, weights=weights).eval()
        self._mean, self._std = _MEAN.to(self.device), _STD.to(self.device)
        self._net = create_feature_extractor(model, return_nodes={"layer2": "l2", "layer3": "l3"}).to(self.device)
        self._lock = threading.Lock()  # la red se comparte entre entrenamiento e inspección en vivo
        log.info("Extractor %s en %s", backbone, self.device)

    def _to_tensor(self, imgs_bgr: list[np.ndarray]) -> torch.Tensor:
        # se sube a la GPU en uint8 (4 veces menos datos) y se convierte/normaliza allá
        arr = torch.from_numpy(np.ascontiguousarray(np.stack(imgs_bgr)[..., ::-1]))
        if self.device.type == "cuda":
            arr = arr.pin_memory().to(self.device, non_blocking=True)
        t = arr.permute(0, 3, 1, 2).float().div_(255.0)
        return (t - self._mean) / self._std

    @torch.no_grad()
    def extract(self, imgs_bgr: list[np.ndarray]) -> tuple[torch.Tensor, torch.Tensor]:
        """Devuelve (parches [B, D, h, w], globales [B, G]) en el dispositivo de la red."""
        x = self._to_tensor(imgs_bgr)
        with self._lock:
            out = self._net(x)
        l2, l3 = out["l2"], out["l3"]
        glob = F.normalize(l3.mean(dim=(2, 3)), dim=1)
        l2 = F.avg_pool2d(l2, 3, 1, 1)
        l3 = F.avg_pool2d(l3, 3, 1, 1)
        l3 = F.interpolate(l3, size=l2.shape[-2:], mode="bilinear", align_corners=False)
        feat = torch.cat([l2, l3], 1)                       # [B, C, h, w]
        b, c, h, w = feat.shape
        feat = feat.permute(0, 2, 3, 1).reshape(-1, 1, c)  # reducción de canales por promedio adaptativo
        feat = F.adaptive_avg_pool1d(feat, self.feature_dim).reshape(b, h, w, self.feature_dim)
        return feat.permute(0, 3, 1, 2).contiguous(), glob

    def extract_batched(self, imgs: list[np.ndarray], batch: int = 8, progress=None):
        patches, globs = [], []
        for i in range(0, len(imgs), batch):
            p, g = self.extract(imgs[i:i + batch])
            patches.append(p.half().cpu())
            globs.append(g.cpu())
            if progress:
                progress(min(i + batch, len(imgs)), len(imgs))
        if not patches:
            return torch.empty(0), torch.empty(0)
        return torch.cat(patches), torch.cat(globs)


_SHARED: dict[tuple, FeatureExtractor] = {}
_SHARED_LOCK = threading.Lock()


def shared_extractor(backbone: str, feature_dim: int, device: str, weights: str,
                     cudnn_benchmark: bool = True) -> FeatureExtractor:
    key = (backbone, feature_dim, device, weights)
    with _SHARED_LOCK:
        if key not in _SHARED:
            _SHARED[key] = FeatureExtractor(backbone, feature_dim, device, weights, cudnn_benchmark)
        return _SHARED[key]
