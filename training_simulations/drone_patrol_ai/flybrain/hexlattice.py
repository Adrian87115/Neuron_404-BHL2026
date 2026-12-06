"""Hexagonal ommatidia lattice and camera -> photoreceptor sampling.

Axial hex coordinates (u, v) with the same conventions as flyvis:
pixel x = 1.5 v, y = -sqrt(3) (u + v / 2), lattice of radius ``extent``
(extent 15 = 721 columns as in the fly; smaller lattices keep the same
per-cell-type parameters because weights are shared across columns).
"""
from __future__ import annotations

import math

import numpy as np
import torch
import torch.nn.functional as F


def hex_coords(extent: int) -> tuple[np.ndarray, np.ndarray]:
    u, v = [], []
    for uu in range(-extent, extent + 1):
        for vv in range(max(-extent, -extent - uu), min(extent, extent - uu) + 1):
            u.append(uu)
            v.append(vv)
    return np.array(u), np.array(v)


def hex_to_xy(u: np.ndarray, v: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    return 1.5 * v, -math.sqrt(3) * (u + v / 2.0)


class PhotoreceptorAdaptation(torch.nn.Module):
    """Light adaptation + contrast gain control of the early visual system.

        dev = L - L_adapted                (L_adapted: low-passed, local + global mix)
        out = 0.5 + c_target * dev / (std(dev) + eps)

    Photoreceptors discount the mean brightness, and lamina gain control
    (e.g. Drews et al. 2020) rescales contrast. Motion signals then look the same
    under haze, shadow or full sun, and in simulator, Unity or camera images.
    """

    def __init__(self, contrast: float = 3.0, tau: float = 0.3, dt: float = 0.05,
                 local: float = 0.5, eps: float = 0.01):
        super().__init__()
        self.contrast, self.a, self.local, self.eps = contrast, dt / (tau + dt), local, eps

    def forward(self, lum: torch.Tensor, state: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        state = state + self.a * (lum - state)
        ref = self.local * state + (1 - self.local) * state.mean(dim=1, keepdim=True)
        dev = lum - ref
        out = 0.5 + self.contrast * dev / (dev.std(dim=1, keepdim=True) + self.eps)
        return out.clamp(-0.5, 1.5), state


class PhotoreceptorSampler(torch.nn.Module):
    """Maps a camera image to one luminance value per ommatidium.

    The image is centre-cropped to a square and the lattice fitted inside it; each ommatidium averages a Gaussian
    patch (its acceptance angle). The image is first pooled to ``grid`` x ``grid``
    so the sampling matrix stays small.
    """

    def __init__(self, extent: int, grid: int = 64, acceptance_sigma: float = 0.6):
        super().__init__()
        u, v = hex_coords(extent)
        x, y = hex_to_xy(u, v)
        # image convention: column right, row down; lattice y up -> row = -y
        span = max(np.abs(x).max(), np.abs(y).max()) + 1.0
        cols = (x / span * 0.5 + 0.5) * (grid - 1)
        rows = (-y / span * 0.5 + 0.5) * (grid - 1)
        spacing_px = (grid - 1) / (2 * span) * math.sqrt(3)  # neighbour distance in pixels
        sig = acceptance_sigma * spacing_px
        gr, gc = np.meshgrid(np.arange(grid), np.arange(grid), indexing="ij")
        d2 = (gr.ravel()[None, :] - rows[:, None]) ** 2 + (gc.ravel()[None, :] - cols[:, None]) ** 2
        W = np.exp(-d2 / (2 * sig * sig))
        W[W < 1e-3] = 0.0
        W /= W.sum(axis=1, keepdims=True)
        self.grid = grid
        self.span = span  # lattice units from centre to the edge of the crop
        self.register_buffer("W", torch.tensor(W, dtype=torch.float32))
        self.register_buffer("xy", torch.tensor(np.stack([x, y], 1), dtype=torch.float32))
        self.u, self.v = u, v
        self.n_columns = len(u)

    def forward(self, images: torch.Tensor) -> torch.Tensor:
        """images: (B, H, W) or (B, 1, H, W), values 0..255 or 0..1 -> (B, n_columns) in 0..1."""
        if images.dim() == 3:
            images = images[:, None]
        x = images.float()
        if x.max() > 1.5:
            x = x / 255.0
        H, W = x.shape[-2:]
        m = min(H, W)  # centre square crop keeps the lattice geometry isotropic
        x = x[..., (H - m) // 2:(H - m) // 2 + m, (W - m) // 2:(W - m) // 2 + m]
        x = F.adaptive_avg_pool2d(x, (self.grid, self.grid)).flatten(1)
        return x @ self.W.T
