"""PatchCore (Roth et al., 2022) implementado sobre torch, entrenado solo con imágenes sanas.

Entrenamiento: banco de memoria = parches de las imágenes sanas, reducido por muestreo
greedy k-center (coreset). Inferencia: distancia de cada parche al vecino más cercano del
banco -> mapa de anomalía -> puntaje de imagen = máximo del mapa (fuera del margen de borde).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import torch
import torch.nn.functional as F
from torchvision.transforms.functional import gaussian_blur


def greedy_coreset(x: torch.Tensor, n: int, device: torch.device, proj_dim: int = 128, seed: int = 0) -> torch.Tensor:
    """Índices de `n` puntos que cubren `x` [N, D] (k-center greedy sobre proyección aleatoria).

    Distancias con |z|² - 2 z·c + |c|² (un producto matriz-vector por iteración) y sin
    sincronizar con la CPU dentro del bucle: ~0.8 ms/iteración para 67k parches en una GTX 1050.
    """
    N = x.shape[0]
    if n >= N:
        return torch.arange(N)
    g = torch.Generator().manual_seed(seed)
    P = (torch.randn(x.shape[1], proj_dim, generator=g) / math.sqrt(proj_dim)).to(device)
    z = torch.empty(N, proj_dim, device=device)
    for i in range(0, N, 16384):
        z[i:i + 16384] = x[i:i + 16384].to(device, torch.float32) @ P
    zn = (z * z).sum(1)
    sel = torch.empty(n, dtype=torch.long, device=device)
    idx = torch.randint(N, (1,), generator=g).to(device)
    mind = torch.full((N,), float("inf"), device=device)
    for i in range(n):
        sel[i:i + 1] = idx
        c = z.index_select(0, idx)[0]
        mind = torch.minimum(mind, zn - 2 * (z @ c) + zn.index_select(0, idx))
        idx = torch.argmax(mind).view(1)
    return sel.cpu()


def nn_distance(q: torch.Tensor, bank: torch.Tensor, chunk: int = 4096) -> torch.Tensor:
    """Distancia L2 de cada fila de q [M, D] a su vecino más cercano en bank [K, D] (mismo dispositivo)."""
    out = torch.empty(q.shape[0], device=bank.device)
    for i in range(0, q.shape[0], chunk):
        qi = q[i:i + chunk].to(bank.device, torch.float32)
        out[i:i + chunk] = torch.cdist(qi, bank).min(dim=1).values
    return out


def flatten_patches(p: torch.Tensor) -> torch.Tensor:
    """[B, D, h, w] -> [B*h*w, D]"""
    return p.permute(0, 2, 3, 1).reshape(-1, p.shape[1])


def build_bank(patches: torch.Tensor, owners: torch.Tensor, max_patches: int, device: torch.device,
               seed: int = 0) -> tuple[torch.Tensor, torch.Tensor]:
    """Banco de memoria con el dueño (índice de imagen) de cada parche.

    Se guardan todos los parches mientras quepan en `max_patches`; si no, coreset greedy.
    Conocer el dueño permite derivar los bancos de validación cruzada quitando las filas de las
    imágenes excluidas, sin recalcular el coreset (la cobertura de esas zonas baja un poco: el
    umbral resultante es conservador, es decir, tiende a no rechazar productos sanos).
    """
    flat = flatten_patches(patches)
    own = owners.repeat_interleave(patches.shape[2] * patches.shape[3])
    if flat.shape[0] > max_patches:
        idx = greedy_coreset(flat, max_patches, device, seed=seed)
        flat, own = flat[idx], own[idx]
    return flat.half().contiguous(), own


@dataclass
class ScoreResult:
    score: float
    amap: np.ndarray  # mapa de anomalía a resolución del recorte (float32)


class PatchCoreModel:
    def __init__(self, bank: torch.Tensor, crop_hw: tuple[int, int], blur_sigma: float, device: torch.device) -> None:
        self.bank_cpu = bank.half().cpu()
        self.crop_hw = crop_hw
        self.blur_sigma = blur_sigma
        self.device = device
        self._bank_dev: torch.Tensor | None = None

    @property
    def bank(self) -> torch.Tensor:
        if self._bank_dev is None:
            self._bank_dev = self.bank_cpu.to(self.device, torch.float32)
        return self._bank_dev

    def release(self) -> None:
        self._bank_dev = None

    @torch.no_grad()
    def anomaly_maps(self, patches: torch.Tensor) -> torch.Tensor:
        """patches [B, D, h, w] -> mapas [B, H, W] (dispositivo de la red)."""
        b, d, h, w = patches.shape
        dist = nn_distance(flatten_patches(patches), self.bank).reshape(b, 1, h, w)
        amap = F.interpolate(dist, size=self.crop_hw, mode="bilinear", align_corners=False)
        if self.blur_sigma > 0:
            k = int(2 * round(4 * self.blur_sigma) + 1)
            amap = gaussian_blur(amap, [k, k], [self.blur_sigma, self.blur_sigma])
        return amap[:, 0]

    @staticmethod
    def image_score(amap: torch.Tensor | np.ndarray, edge_ignore_frac: float) -> float:
        H, W = amap.shape[-2:]
        my, mx = int(H * edge_ignore_frac), int(W * edge_ignore_frac)
        inner = amap[..., my:H - my or None, mx:W - mx or None]
        return float(inner.max())

    def score(self, patches: torch.Tensor, edge_ignore_frac: float) -> list[ScoreResult]:
        maps = self.anomaly_maps(patches)
        return [ScoreResult(self.image_score(m, edge_ignore_frac), m.float().cpu().numpy()) for m in maps]
