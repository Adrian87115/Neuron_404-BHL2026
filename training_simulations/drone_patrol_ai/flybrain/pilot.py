"""Plug the fly brain into the onboard system (drone_ai.DroneAI).

    ai = DroneAI(cfg, pilot=FlyBrainPilot("checkpoints/ppo.pt"),
                 detector=MushroomBodyNoveltyDetector())

* In PATROL mode the fly brain flies (DroneAI's planner still supplies waypoints
  and its EKF the position estimate). Every other mode - manual, hover,
  return-home, landing, geofence, low battery - stays with the classical
  safety supervisor, which also clamps and slew-limits the brain's commands.
  The learned policy runs inside these safety limits and cannot override them.
* The mushroom body learns what the patrol area looks like on the first lap and
  reports novel views (possible intrusions / changes) as detections afterwards.
"""
from __future__ import annotations

import math

import numpy as np
import torch

from drone_ai.planner import Waypoint
from drone_ai.types import Detection, NavState, SensorFrame, VelocitySetpoint

from .brain import FlyBrain
from .hexlattice import PhotoreceptorSampler
from .regions import MushroomBody


class FlyBrainPilot:
    """classical_altitude=True hands only the climb command to a proportional loop
    on the rangefinder (a fallback while the brain's own altitude hold is being
    validated); the brain still steers horizontally and in yaw."""

    def __init__(self, checkpoint: str | None = None, brain: FlyBrain | None = None,
                 classical_altitude: bool = False, k_alt: float = 0.8, max_climb: float = 2.5):
        if brain is None:
            if checkpoint is None:
                raise ValueError("give a checkpoint or a brain")
            from .train import load
            brain = load(checkpoint)[0]
        self.brain = brain.eval()
        self.classical_altitude, self.k_alt, self.max_climb = classical_altitude, k_alt, max_climb
        self.state: dict | None = None
        self.prev_action = torch.zeros(1, 4)
        self.last_image: np.ndarray | None = None

    def reset(self) -> None:
        self.state = None
        self.prev_action.zero_()

    @torch.no_grad()
    def act(self, frame: SensorFrame, nav: NavState, wp: Waypoint) -> VelocitySetpoint:
        """The camera should run at the control rate (20 Hz); if a frame has no
        image the previous one is reused."""
        if frame.image is not None:
            self.last_image = frame.image if frame.image.ndim == 2 else frame.image.mean(axis=2)
        if self.last_image is None:
            return VelocitySetpoint()
        has_compass = frame.heading is not None
        obs = {
            "image": torch.as_tensor(self.last_image, dtype=torch.float32)[None],
            "vel": torch.tensor([[frame.forward_velocity, frame.lateral_velocity,
                                  frame.vertical_velocity, frame.yaw_rate]], dtype=torch.float32),
            "alt": torch.tensor([frame.altitude_agl if frame.altitude_agl is not None else nav.alt]),
            "alt_target": torch.tensor([wp.alt]),
            "compass": torch.tensor([frame.heading if has_compass else nav.heading]),
            "compass_valid": torch.tensor([1.0 if has_compass else 0.0]),
            "goal_dir": torch.tensor([math.atan2(wp.east - nav.east, wp.north - nav.north)]),
            "goal_dist": torch.tensor([math.hypot(wp.east - nav.east, wp.north - nav.north)]),
            "goal_valid": torch.tensor([1.0]),
            "prev_action": self.prev_action,
        }
        obs = {k: v.float() for k, v in obs.items()}
        if self.state is None:
            self.state = self.brain.initial_state(1, torch.tensor([nav.heading]))
        self.state, feats, _ = self.brain.perceive(obs, self.state)
        a = self.brain.act(feats)
        self.prev_action = a
        f, r, u, y = self.brain.to_physical(a)[0].tolist()
        if self.classical_altitude:
            err = wp.alt - float(obs["alt"][0])
            u = max(-self.max_climb, min(self.max_climb, self.k_alt * err))
        return VelocitySetpoint(f, r, u, y)


class MushroomBodyNoveltyDetector:
    """drone_ai Detector: flags views the mushroom body has not seen before.

    ``learning=True`` while flying the first (clean) patrol lap; afterwards a
    view whose novelty exceeds ``threshold`` is reported as a detection covering
    the whole frame. Calibrate ``threshold`` per site: fly a second clean lap and
    take the 99th percentile of ``novelty()``. In simulation, with +-1.5 m path
    jitter, about half the frames showing a new vehicle exceed that level, at
    about 1 % false alarms elsewhere.
    """

    def __init__(self, extent: int = 10, threshold: float = 0.15, n_kc: int = 8000,
                 sparsity: float = 0.02, lr: float = 0.3, seed: int = 0):
        self.sampler = PhotoreceptorSampler(extent)
        self.mb = MushroomBody(self.sampler.n_columns, n_kc=n_kc, sparsity=sparsity, lr=lr, seed=seed)
        self.threshold = threshold
        self.last_novelty = 0.0

    @property
    def learning(self) -> bool:
        return self.mb.learning

    @learning.setter
    def learning(self, on: bool) -> None:
        self.mb.learning = on

    def novelty(self, image: np.ndarray) -> float:
        img = image if image.ndim == 2 else image.mean(axis=2)
        with torch.no_grad():
            lum = self.sampler(torch.as_tensor(img, dtype=torch.float32)[None])[0].numpy()
        self.last_novelty = self.mb.step(lum)
        return self.last_novelty

    def detect(self, image: np.ndarray) -> list[Detection]:
        nov = self.novelty(image)
        if self.learning or nov < self.threshold:
            return []
        h, w = image.shape[:2]
        return [Detection("novel_scene", float(nov), (0, 0, w, h))]
