"""Synthetic optic-flow stimuli for fast vision pre-training.

Random band-limited textures seen by the nadir eye while the drone translates,
yaws and climbs/descends at known rates, rendered directly on the ommatidia
lattice. Fully vectorised: a batch of sequences costs no simulator time.

Image-plane geometry (small-angle, nadir camera, lattice y = towards the nose):
a ground point seen at camera-frame angle p = (right, forward) [rad] is at
texture position  w = d + s * (p_r * e_right + p_f * e_forward)
with d the camera ground position [rad at the reference height], heading theta,
and s = h / h0 (image scale). The ego-motion targets are exactly what the
brain must report: (forward/h, right/h, up/h, yaw_rate).
"""
from __future__ import annotations

import math

import torch


class FlowStimulus:
    def __init__(self, lattice_xy: torch.Tensor, rad_per_unit: float, n_waves: int = 48,
                 min_period_units: float = 3.0, max_period_units: float = 60.0,
                 max_trans: float = 0.4, max_yaw: float = 1.0, max_climb: float = 0.1,
                 contrast: float = 0.25):
        self.p = lattice_xy * rad_per_unit  # (C, 2) [right, forward] in radians
        self.rad_per_unit = rad_per_unit
        self.n_waves = n_waves
        self.kmin = 2 * math.pi / (max_period_units * rad_per_unit)
        self.kmax = 2 * math.pi / (min_period_units * rad_per_unit)
        self.max_trans, self.max_yaw, self.max_climb = max_trans, max_yaw, max_climb
        self.contrast = contrast

    def sample(self, batch: int, steps: int, dt: float, generator: torch.Generator | None = None):
        """Returns luminance (T, B, C) in 0..1 and targets (T, B, 4)."""
        g = generator
        K = self.n_waves
        kmag = torch.exp(torch.empty(batch, K).uniform_(math.log(self.kmin), math.log(self.kmax), generator=g))
        kang = torch.rand(batch, K, generator=g) * 2 * math.pi
        k = torch.stack([kmag * torch.cos(kang), kmag * torch.sin(kang)], -1)  # (B, K, 2)
        phase = torch.rand(batch, K, generator=g) * 2 * math.pi
        # natural-scene-like 1/f amplitude spectrum, random overall contrast per sequence
        amp = torch.rand(batch, K, generator=g) * (self.kmin / kmag)
        amp = amp / amp.pow(2).sum(1, keepdim=True).sqrt() * (0.5 + torch.rand(batch, 1, generator=g))

        # ego-motion: constant per sequence plus a slow random drift
        u = lambda lim: (torch.rand(batch, generator=g) * 2 - 1) * lim  # noqa: E731
        fwd, right, climb, yaw = u(self.max_trans), u(self.max_trans), u(self.max_climb), u(self.max_yaw)
        theta = torch.rand(batch, generator=g) * 2 * math.pi
        d = torch.zeros(batch, 2)  # texture position [x=east-like, y=north-like]
        log_s = torch.zeros(batch)
        lum, tgt = [], []
        for _ in range(steps):
            s = torch.exp(log_s)[:, None]
            e_f = torch.stack([torch.sin(theta), torch.cos(theta)], -1)
            e_r = torch.stack([torch.cos(theta), -torch.sin(theta)], -1)
            w = d[:, None, :] + s[:, :, None] * (self.p[None, :, 0:1] * e_r[:, None, :]
                                                  + self.p[None, :, 1:2] * e_f[:, None, :])  # (B, C, 2)
            arg = torch.einsum("bcj,bkj->bck", w, k) + phase[:, None, :]
            L = 0.5 + self.contrast * (amp[:, None, :] * torch.sin(arg)).sum(-1) * math.sqrt(2)
            lum.append(L.clamp(0.0, 1.0))
            tgt.append(torch.stack([fwd, right, climb, yaw], -1))
            # integrate motion (translation scales with current height)
            d = d + dt * torch.exp(log_s)[:, None] * (fwd[:, None] * e_f + right[:, None] * e_r)
            theta = theta + dt * yaw
            log_s = log_s + dt * climb
            fwd = fwd + 0.05 * torch.randn(batch, generator=g) * self.max_trans
            right = right + 0.05 * torch.randn(batch, generator=g) * self.max_trans
            yaw = yaw + 0.05 * torch.randn(batch, generator=g) * self.max_yaw
        return torch.stack(lum), torch.stack(tgt)
