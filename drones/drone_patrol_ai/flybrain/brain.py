"""FlyBrain: the assembled controller.

    camera ─► photoreceptors (hex lattice)
           ─► OPTIC LOBE (connectome: lamina, medulla, T4/T5 motion detectors)
           ─► LOBULA PLATE (HS/VS-like wide-field motion, looming)  ─► ego-motion read-out
    gyro yaw rate (halteres), compass (sky compass), velocities, goal direction
           ─► CENTRAL COMPLEX (heading ring, path integration, goal steering)
    all of the above ─► DESCENDING NEURONS (policy, trained by imitation + RL)
                     ─► velocity command (forward, right, up, yaw rate)

The mushroom body (novelty memory) is used for patrol anomaly detection and
lives outside the motor loop (see :mod:`flybrain.pilot`).
"""
from __future__ import annotations

import math
from dataclasses import dataclass

import torch
import torch.nn as nn

from .hexlattice import PhotoreceptorAdaptation, PhotoreceptorSampler
from .optic_lobe import MOTION_TYPES, OpticLobe, load_connectome
from .regions import CentralComplex, LobulaPlate

# action scaling (normalised [-1, 1] <-> physical), matches drone_ai LimitsConfig
ACTION_SCALE = torch.tensor([10.0, 6.0, 2.5, math.radians(60)])
# ego-motion targets are angular image velocities: (forward, right, up) / altitude, yaw rate
EGO_DIM = 4


@dataclass
class BrainConfig:
    extent: int = 6  # hex lattice radius: 6 -> 127 columns, 8 -> 217, 15 -> 721 (full fly eye)
    frame_dt: float = 0.05  # camera / control period (20 Hz)
    substeps: int = 2  # optic-lobe integration steps per frame
    min_input_fraction: float = 0.10  # connectome pruning threshold
    lptc_units: int = 16
    cx_wedges: int = 16
    dn_hidden: int = 32
    sampler_grid: int = 64
    contrast: float = 3.0  # photoreceptor output contrast after gain control (compressive)
    # field of view of the square centre crop of the camera image = the camera's
    # VERTICAL field of view for a landscape image (Unity: Camera.fieldOfView).
    # 128x96 px with 70 deg horizontal FOV -> 55.4 deg.
    crop_fov_deg: float = 55.4


class FlyBrain(nn.Module):
    def __init__(self, cfg: BrainConfig | None = None):
        super().__init__()
        self.cfg = cfg = cfg or BrainConfig()
        conn = load_connectome(min_input_fraction=cfg.min_input_fraction)
        self.retina = PhotoreceptorSampler(cfg.extent, grid=cfg.sampler_grid)
        self.adaptation = PhotoreceptorAdaptation(cfg.contrast, dt=cfg.frame_dt)
        self.optic_lobe = OpticLobe(conn, extent=cfg.extent, dt=cfg.frame_dt / cfg.substeps)
        self.optic_lobe.calibrate_resting_potentials()
        self.lobula_plate = LobulaPlate(self.retina.u, self.retina.v, cfg.lptc_units, dt=cfg.frame_dt)
        self.ego_head = nn.Linear(cfg.lptc_units, EGO_DIM)
        self.central_complex = CentralComplex(cfg.cx_wedges, dt=cfg.frame_dt)
        self.feature_dim = cfg.lptc_units + self.central_complex.out_dim + 4 + EGO_DIM + 2 + 4
        self.dn = nn.Sequential(nn.Linear(self.feature_dim, cfg.dn_hidden), nn.Tanh(),
                                nn.Linear(cfg.dn_hidden, 4))
        self.log_std = nn.Parameter(torch.full((4,), -1.0))
        self.register_buffer("action_scale", ACTION_SCALE.clone())

    # ----------------------------------------------------------------- groups
    @property
    def rad_per_lattice_unit(self) -> float:
        return math.radians(self.cfg.crop_fov_deg) / 2 / self.retina.span

    def vision_parameters(self):
        return [*self.optic_lobe.parameters(), *self.lobula_plate.parameters(),
                *self.ego_head.parameters()]

    def policy_parameters(self):
        return [*self.dn.parameters(), self.log_std]

    def parameter_report(self) -> dict[str, int]:
        count = lambda m: sum(p.numel() for p in m.parameters())  # noqa: E731
        return {
            "optic_lobe (connectome)": count(self.optic_lobe),
            "lobula_plate": count(self.lobula_plate),
            "ego_motion_readout": count(self.ego_head),
            "central_complex": count(self.central_complex),
            "descending_neurons (policy)": count(self.dn) + self.log_std.numel(),
            "total": count(self),
            "simulated_neurons": self.optic_lobe.n_neurons + self.cfg.lptc_units
            + 4 * self.cfg.cx_wedges + self.cfg.dn_hidden + 4,
            "synapses": self.optic_lobe.n_synapses,
        }

    # ------------------------------------------------------------------ state
    def initial_state(self, batch: int, heading: torch.Tensor | None = None) -> dict:
        dev = self.action_scale.device
        st = {"V": self.optic_lobe.initial_state(batch).detach(),
              # -1 = "not adapted yet": adopt the first frame's brightness
              "adapt": torch.full((batch, self.retina.n_columns), -1.0, device=dev),
              "lptc": self.lobula_plate.initial_state(batch, dev)}
        st.update({f"cx_{k}": v for k, v in
                   self.central_complex.initial_state(batch, heading, dev).items()})
        return st

    @staticmethod
    def reset_where(state: dict, fresh: dict, mask: torch.Tensor) -> dict:
        """Replace the state of the envs where mask is True (episode restarted)."""
        out = {}
        for k, v in state.items():
            m = mask.view(-1, *([1] * (v.dim() - 1)))
            out[k] = torch.where(m, fresh[k], v)
        return out

    @staticmethod
    def detach_state(state: dict) -> dict:
        return {k: v.detach() for k, v in state.items()}

    # ------------------------------------------------------------- perception
    def see(self, lum: torch.Tensor, state: dict) -> tuple[dict, torch.Tensor, torch.Tensor]:
        """Visual pathway only: ommatidia luminance (B, C) -> (state, LPTC output, ego-motion)."""
        adapt = torch.where(state["adapt"] < 0, lum, state["adapt"])
        pr, adapt = self.adaptation(lum, adapt)
        W = self.optic_lobe.weight_matrix()
        V = state["V"]
        for _ in range(self.cfg.substeps):
            V = self.optic_lobe.step(V, pr, W)
        motion = self.optic_lobe.read(V, MOTION_TYPES)
        lptc_state, lptc = self.lobula_plate(motion, state["lptc"])
        ego = self.ego_head(lptc)
        return {**state, "V": V, "adapt": adapt, "lptc": lptc_state}, lptc, ego

    def perceive(self, obs: dict, state: dict) -> tuple[dict, torch.Tensor, torch.Tensor]:
        """One camera frame. Returns (new_state, features for the DNs, ego-motion prediction)."""
        state, lptc, ego = self.see(self.retina(obs["image"]), state)

        vel = obs["vel"]
        cx_state, cx = self.central_complex(
            {"theta": state["cx_theta"], "mem": state["cx_mem"]},
            yaw_rate=vel[:, 3], vel_fr=vel[:, :2],
            cue=obs["compass"], cue_valid=obs["compass_valid"],
            goal_dir=obs["goal_dir"], goal_valid=obs["goal_valid"])

        feats = torch.cat([
            lptc, cx,
            vel / self.action_scale,
            ego,
            torch.tanh((obs["alt_target"] - obs["alt"]) / 5.0)[:, None],
            torch.tanh(obs["goal_dist"] / 20.0)[:, None],
            obs["prev_action"],
        ], dim=1)
        new_state = {**state, "cx_theta": cx_state["theta"], "cx_mem": cx_state["mem"]}
        return new_state, feats, ego

    # ----------------------------------------------------------------- policy
    def policy(self, feats: torch.Tensor) -> torch.distributions.Normal:
        mean = torch.tanh(self.dn(feats))
        return torch.distributions.Normal(mean, torch.exp(self.log_std).expand_as(mean))

    def act(self, feats: torch.Tensor, deterministic: bool = True) -> torch.Tensor:
        d = self.policy(feats)
        a = d.mean if deterministic else d.sample()
        return a.clamp(-1, 1)

    def to_physical(self, action: torch.Tensor) -> torch.Tensor:
        return action * self.action_scale


def ego_targets(true_vel: torch.Tensor, alt: torch.Tensor) -> torch.Tensor:
    """Ground-truth angular ego-motion: (forward, right, up) / altitude, yaw rate."""
    h = alt.clamp(min=2.0)[:, None]
    return torch.cat([true_vel[:, :3] / h, true_vel[:, 3:4]], dim=1)


class Critic(nn.Module):
    """Value function for PPO (training only). May see privileged simulator state."""

    def __init__(self, feature_dim: int, privileged_dim: int, hidden: int = 128):
        super().__init__()
        self.net = nn.Sequential(nn.Linear(feature_dim + privileged_dim, hidden), nn.Tanh(),
                                 nn.Linear(hidden, hidden), nn.Tanh(), nn.Linear(hidden, 1))

    def forward(self, feats: torch.Tensor, priv: torch.Tensor) -> torch.Tensor:
        return self.net(torch.cat([feats, priv], dim=1)).squeeze(-1)
