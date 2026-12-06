"""Downstream brain regions: lobula plate, central complex, mushroom body.

These are anatomically *structured* models taken from the fly literature, not
loaded from EM data (the optic-lobe connectome above is). Each can be swapped
for FlyWire/hemibrain connectivity later without changing interfaces.
"""
from __future__ import annotations

import math

import numpy as np
import torch
import torch.nn as nn

from .hexlattice import hex_to_xy


# =============================================================== lobula plate
class LobulaPlate(nn.Module):
    """Lobula plate tangential cells (HS/VS-like) and looming detectors (LPLC2-like).

    Each unit pools the 8 directional motion channels (T4a-d ON, T5a-d OFF)
    over a few large receptive-field regions (smooth spatial basis), with a
    learnable signed weight (positive = preferred direction, negative =
    opponent inhibition via lobula-plate interneurons). Output is low-pass
    filtered, as in the graded responses of real LPTCs.

    Parameters: n_units * 8 * n_regions + 3 * n_units + 1.
    """

    def __init__(self, u: np.ndarray, v: np.ndarray, n_units: int = 16, dt: float = 0.05,
                 seed: int = 0):
        super().__init__()
        x, y = hex_to_xy(u, v)
        r = max(np.abs(x).max(), np.abs(y).max())
        centres = [(0.0, 0.0)] + [(0.6 * r * math.cos(a), 0.6 * r * math.sin(a))
                                  for a in np.linspace(0, 2 * math.pi, 7)[:-1]]
        sig = 0.45 * r
        phi = np.stack([np.exp(-((x - cx) ** 2 + (y - cy) ** 2) / (2 * sig * sig)) for cx, cy in centres])
        phi /= phi.sum(axis=1, keepdims=True)
        self.register_buffer("phi", torch.tensor(phi, dtype=torch.float32))  # (R, C)
        g = torch.Generator().manual_seed(seed)
        self.coef = nn.Parameter(0.5 * torch.randn(n_units, 8, len(centres), generator=g))
        self.bias = nn.Parameter(torch.zeros(n_units))
        self.log_tau = nn.Parameter(torch.full((n_units,), math.log(0.1)))
        # T4/T5 outputs are small rectified signals; a learnable input gain (synaptic
        # convergence of thousands of T4/T5 terminals onto each LPTC) scales them up.
        self.log_gain = nn.Parameter(torch.tensor(math.log(30.0)))
        self.n_units, self.dt = n_units, dt

    def initial_state(self, batch: int, device=None) -> torch.Tensor:
        return torch.zeros(batch, self.n_units, device=device)

    def forward(self, motion: torch.Tensor, state: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        """motion: (B, 8, C) activity of T4a-d,T5a-d. Returns (new_state, output)."""
        m = (motion - motion.mean(dim=(1, 2), keepdim=True)) * torch.exp(self.log_gain)
        pooled = torch.einsum("bdc,rc->bdr", m, self.phi)
        drive = torch.einsum("bdr,kdr->bk", pooled, self.coef) + self.bias
        a = self.dt / (torch.exp(self.log_tau) + self.dt)
        state = state + a * (drive - state)
        return state, torch.tanh(state)


# ============================================================ central complex
class CentralComplex(nn.Module):
    """Heading, path integration and goal-directed steering (fly central complex).

    * E-PG compass (ellipsoid body ring, N wedges): a bump at the heading
      estimate. P-EN neurons shift it by angular velocity (from the
      halteres = gyroscope yaw rate); ring neurons pull it to a sky/landmark
      cue (here the magnetometer) when available.
    * PFN -> hDelta/FC "memory" layer: integrates velocity rotated into the
      world frame (PFNd/PFNv-style +-45 / +-135 deg projections),
      giving a home vector as a sinusoid (amplitude = distance).
    * FC2 goal bump: desired direction (from the patrol planner).
    * PFL3: compares goal with heading shifted left/right -> turn signal.
      PFL2: goal-heading alignment -> forward-drive signal.

    Trainable: angular-velocity gain, cue gain, memory leak (3 numbers).
    """

    def __init__(self, n_wedges: int = 16, dt: float = 0.05):
        super().__init__()
        self.N, self.dt = n_wedges, dt
        self.register_buffer("phi", torch.arange(n_wedges) * (2 * math.pi / n_wedges))
        self.pen_gain = nn.Parameter(torch.tensor(1.0))
        self.log_ring_gain = nn.Parameter(torch.tensor(math.log(1.0)))
        self.log_leak = nn.Parameter(torch.tensor(math.log(1e-3)))
        self.out_dim = 2 * n_wedges + 6

    def initial_state(self, batch: int, heading: torch.Tensor | None = None, device=None) -> dict:
        th = heading if heading is not None else torch.zeros(batch, device=device)
        return {"theta": th.clone(), "mem": torch.zeros(batch, self.N, device=device)}

    def forward(self, st: dict, yaw_rate: torch.Tensor, vel_fr: torch.Tensor,
                cue: torch.Tensor | None, cue_valid: torch.Tensor | None,
                goal_dir: torch.Tensor, goal_valid: torch.Tensor) -> tuple[dict, torch.Tensor]:
        """yaw_rate (B,), vel_fr (B,2) forward/right m/s, cue (B,) heading rad,
        goal_dir (B,) world direction rad. Returns (state, features)."""
        dt = self.dt
        theta = st["theta"] + self.pen_gain * yaw_rate * dt  # P-EN shift
        if cue is not None:
            k = torch.exp(self.log_ring_gain) * dt * cue_valid
            theta = theta + k * torch.sin(cue - theta)  # ring-neuron correction
        theta = torch.remainder(theta + math.pi, 2 * math.pi) - math.pi
        epg = torch.cos(self.phi[None] - theta[:, None])  # E-PG bump (signed rate code)

        # PFN: body velocity -> allocentric velocity sinusoid; integrate in memory
        vf, vr = vel_fr[:, 0:1], vel_fr[:, 1:2]
        allo = vf * torch.cos(self.phi[None] - theta[:, None]) \
            + vr * torch.cos(self.phi[None] - theta[:, None] - math.pi / 2)
        mem = st["mem"] * (1 - torch.exp(self.log_leak) * dt) + allo * dt

        # FC2 goal and PFL3/PFL2 read-out
        fc2 = torch.cos(self.phi[None] - goal_dir[:, None]) * goal_valid[:, None]
        # PFL3 populations with heading inputs shifted to the right (+90 deg,
        # clockwise) and left; turn > 0 means "goal is clockwise, yaw right"
        right = torch.relu(torch.cos(self.phi[None] - theta[:, None] - math.pi / 2) + fc2).mean(1)
        left = torch.relu(torch.cos(self.phi[None] - theta[:, None] + math.pi / 2) + fc2).mean(1)
        pfl2 = (epg * fc2).mean(1) * 2

        # home vector in body frame (decoded population vector of -mem)
        hx = -(mem * torch.cos(self.phi)).sum(1) * 2 / self.N
        hy = -(mem * torch.sin(self.phi)).sum(1) * 2 / self.N
        home_dir_body = torch.atan2(hy, hx) - theta
        home_dist = torch.sqrt(hx ** 2 + hy ** 2 + 1e-6)

        feats = torch.cat([
            epg, fc2,
            (right - left)[:, None] * 2, pfl2[:, None],
            torch.sin(home_dir_body)[:, None], torch.cos(home_dir_body)[:, None],
            torch.tanh(home_dist / 50.0)[:, None], goal_valid[:, None],
        ], dim=1)
        return {"theta": theta, "mem": mem}, feats

    @staticmethod
    def decode_home(st: dict, n: int) -> tuple[torch.Tensor, torch.Tensor]:
        phi = torch.arange(n, device=st["mem"].device) * (2 * math.pi / n)
        hx = -(st["mem"] * torch.cos(phi)).sum(1) * 2 / n
        hy = -(st["mem"] * torch.sin(phi)).sum(1) * 2 / n
        return hx, hy  # north, east of home relative to the drone


# ============================================================== mushroom body
class MushroomBody:
    """Visual familiarity / novelty memory (Kenyon cells + one MBON).

    * ~2000 Kenyon cells, each summing a few random ommatidia (fixed random
      sparse projection, like the PN->KC wiring), APL feedback keeps only the
      top 5 % active.
    * One familiarity MBON. While ``learning`` is on, dopamine-gated depression
      weakens the KC->MBON synapses of active KCs (one-shot, local rule, no
      backprop). Familiar views then drive the MBON weakly.
    * novelty() in [0, 1]: 1 = never seen this view, ~0 = seen on earlier laps.

    Use: learn the patrol area on a clean lap, then flag novel views
    (intruders, vehicles, changes) in later laps.
    """

    def __init__(self, n_inputs: int, n_kc: int = 2000, inputs_per_kc: int = 8,
                 sparsity: float = 0.05, lr: float = 0.8, seed: int = 0):
        rng = np.random.default_rng(seed)
        self.idx = np.stack([rng.choice(n_inputs, inputs_per_kc, replace=False) for _ in range(n_kc)])
        self.k = max(1, int(sparsity * n_kc))
        self.w = np.ones(n_kc)
        self.lr = lr
        self.learning = False

    def kc_activity(self, lum: np.ndarray) -> np.ndarray:
        x = (lum - lum.mean()) / (lum.std() + 1e-6)
        drive = x[self.idx].sum(axis=1)
        kc = np.zeros_like(drive)
        top = np.argpartition(drive, -self.k)[-self.k:]
        kc[top] = 1.0
        return kc

    def step(self, lum: np.ndarray) -> float:
        kc = self.kc_activity(lum)
        novelty = float(self.w @ kc / kc.sum())
        if self.learning:
            self.w *= 1.0 - self.lr * kc
        return novelty
