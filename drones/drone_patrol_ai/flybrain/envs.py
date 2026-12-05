"""Vectorised patrol environments with one interface, two backends.

* ``PySimPatrolEnv``  - the kinematic simulator in ``sim/`` (fast, no Unity needed;
  used for unit tests, debugging and pre-training).
* ``UnityPatrolEnv``  - a Unity build using ML-Agents (``unity/``) for 3-D scenes,
  obstacles, lighting and domain randomisation.

Both return, per step, batched numpy arrays:

    obs  : dict  image (N,H,W) uint8, vel (N,4), alt (N,), alt_target (N,),
                 compass (N,), compass_valid (N,), goal_dir (N,), goal_dist (N,),
                 goal_valid (N,), prev_action (N,4)
    reward (N,), done (N,)
    info : dict  expert_action (N,4)  - privileged expert, for imitation learning
                 ego_target (N,4)     - true angular ego-motion, for vision pre-training
                 privileged (N,P)     - true state, for the critic only
                 reset (N,) bool      - env was reset at this step (clear brain state)

The brain only ever receives ``obs``; ``info`` is used by the training losses.
"""
from __future__ import annotations

import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from drone_ai.config import CameraConfig, LimitsConfig, PatrolConfig  # noqa: E402
from drone_ai.control import WaypointFollower  # noqa: E402
from drone_ai.planner import Waypoint, lawnmower_route  # noqa: E402
from drone_ai.types import NavState, VelocitySetpoint  # noqa: E402
from sim.simulator import DroneSim, GroundTexture, SensorSuite  # noqa: E402

ACTION_SCALE = np.array([10.0, 6.0, 2.5, math.radians(60)])
PRIVILEGED_DIM = 8


def _wrap(a):
    return (a + np.pi) % (2 * np.pi) - np.pi


# --------------------------------------------------------------- reward spec
# Shared with unity/Assets/Scripts/DronePatrolAgent.cs - keep in sync.
REWARD = dict(
    progress=0.5,  # per metre of progress towards the active waypoint
    waypoint=2.0,  # waypoint reached
    altitude=-0.02,  # per metre of altitude error, per step
    smooth=-0.05,  # per unit squared change of normalised action
    crash=-10.0,  # hit ground/obstacle (episode ends)
    out_of_area=-10.0,  # left patrol area + margin (episode ends)
)


class PySimPatrolEnv:
    def __init__(self, n_envs: int = 8, episode_s: float = 90.0, rate_hz: float = 20.0,
                 seed: int = 0, camera: CameraConfig | None = None,
                 compass_dropout: float = 0.2, gps_like_noise_m: float = 1.0):
        self.n = n_envs
        self.dt = 1.0 / rate_hz
        self.max_steps = int(episode_s * rate_hz)
        self.rng = np.random.default_rng(seed)
        self.camera = camera or CameraConfig(width_px=128, height_px=96)
        self.texture = GroundTexture(seed=seed)
        self.limits = LimitsConfig()
        self.patrol_cfg = PatrolConfig(acceptance_radius=4.0)
        self.follower = WaypointFollower(self.limits, self.patrol_cfg)
        self.compass_dropout = compass_dropout
        self.pos_noise = gps_like_noise_m
        self.sims: list[DroneSim] = [None] * n_envs  # type: ignore
        self.routes: list[list[Waypoint]] = [[] for _ in range(n_envs)]
        self.wp_idx = np.zeros(n_envs, int)
        self.steps = np.zeros(n_envs, int)
        self.prev_action = np.zeros((n_envs, 4))
        self.prev_dist = np.zeros(n_envs)
        self.area = np.zeros((n_envs, 4))
        self.compass_ok = np.ones(n_envs, bool)

    # ------------------------------------------------------------------ api
    def reset(self) -> tuple[dict, dict]:
        for i in range(self.n):
            self._reset_one(i)
        obs, info = self._observe()
        info["reset"] = np.ones(self.n, bool)
        return obs, info

    def step(self, action: np.ndarray):
        action = np.clip(np.asarray(action, float), -1, 1)
        reward = np.zeros(self.n)
        done = np.zeros(self.n, bool)
        reached = np.zeros(self.n, bool)
        crashed = np.zeros(self.n, bool)
        for i, sim in enumerate(self.sims):
            sp = VelocitySetpoint(*(action[i] * ACTION_SCALE))
            sim.advance(sp, self.dt)
            self.steps[i] += 1
            tr = sim.truth
            wp = self.routes[i][self.wp_idx[i]]
            dist = math.hypot(wp.north - tr.north, wp.east - tr.east)
            r = REWARD["progress"] * (self.prev_dist[i] - dist)
            if dist < self.patrol_cfg.acceptance_radius:
                r += REWARD["waypoint"]
                reached[i] = True
                self.wp_idx[i] = (self.wp_idx[i] + 1) % len(self.routes[i])
                wp = self.routes[i][self.wp_idx[i]]
                dist = math.hypot(wp.north - tr.north, wp.east - tr.east)
            self.prev_dist[i] = dist
            r += REWARD["altitude"] * abs(wp.alt - tr.alt)
            r += REWARD["smooth"] * float(np.sum((action[i] - self.prev_action[i]) ** 2))
            n0, n1, e0, e1 = self.area[i]
            if tr.alt < 2.0:
                r += REWARD["crash"]
                done[i] = crashed[i] = True
            elif not (n0 - 40 < tr.north < n1 + 40 and e0 - 40 < tr.east < e1 + 40):
                r += REWARD["out_of_area"]
                done[i] = crashed[i] = True
            if self.steps[i] >= self.max_steps:
                done[i] = True
            reward[i] = r
        self.prev_action = action.copy()
        for i in np.nonzero(done)[0]:
            self._reset_one(i)
        obs, info = self._observe()
        info.update(reset=done.copy(), waypoint_reached=reached, failed=crashed)
        return obs, reward, done, info

    # ------------------------------------------------------------- internals
    def _reset_one(self, i: int) -> None:
        rng = self.rng
        sens = SensorSuite(gps=False, compass=False, rangefinder=False, camera_hz=1e-6,  # rendered in _observe
                           velocity_bias=tuple(rng.normal(0, 0.05, 2)),
                           velocity_scale_error=float(rng.normal(0, 0.02)))
        sim = DroneSim(self.camera, sens, texture=self.texture, seed=int(rng.integers(1 << 30)))
        alt = float(rng.uniform(20, 40))
        n0, e0 = rng.uniform(-200, 200, 2)
        size_n, size_e = rng.uniform(50, 120, 2)
        self.area[i] = (n0, n0 + size_n, e0, e0 + size_e)
        route = lawnmower_route(n0, n0 + size_n, e0, e0 + size_e, alt, self.camera, 0.3)
        k = int(rng.integers(len(route)))
        self.routes[i] = route[k:] + route[:k]
        sim.truth.north = float(rng.uniform(n0, n0 + size_n))
        sim.truth.east = float(rng.uniform(e0, e0 + size_e))
        sim.truth.alt = alt + float(rng.normal(0, 3))
        sim.truth.heading = float(rng.uniform(-math.pi, math.pi))
        sim.truth.vel[:] = 0
        self.sims[i] = sim
        self.wp_idx[i] = 0
        self.steps[i] = 0
        self.prev_action[i] = 0
        wp = self.routes[i][0]
        self.prev_dist[i] = math.hypot(wp.north - sim.truth.north, wp.east - sim.truth.east)
        self.compass_ok[i] = rng.random() > self.compass_dropout

    def _observe(self):
        n = self.n
        H, W = self.camera.height_px, self.camera.width_px
        obs = {k: np.zeros(n) for k in ("alt", "alt_target", "compass", "compass_valid",
                                         "goal_dir", "goal_dist", "goal_valid")}
        obs["image"] = np.zeros((n, H, W), np.uint8)
        obs["vel"] = np.zeros((n, 4))
        obs["prev_action"] = self.prev_action.copy()
        info = {"expert_action": np.zeros((n, 4)), "ego_target": np.zeros((n, 4)),
                "privileged": np.zeros((n, PRIVILEGED_DIM))}
        for i, sim in enumerate(self.sims):
            frame = sim.sense()
            tr = sim.truth
            wp = self.routes[i][self.wp_idx[i]]
            obs["image"][i] = sim.render()
            obs["vel"][i] = (frame.forward_velocity, frame.lateral_velocity,
                             frame.vertical_velocity, frame.yaw_rate)
            obs["alt"][i] = tr.alt + self.rng.normal(0, 0.1)
            obs["alt_target"][i] = wp.alt
            obs["compass"][i] = _wrap(tr.heading + self.rng.normal(0, math.radians(3)))
            obs["compass_valid"][i] = float(self.compass_ok[i])
            # goal from an estimated (noisy) position, as the EKF would provide
            en = tr.north + self.rng.normal(0, self.pos_noise)
            ee = tr.east + self.rng.normal(0, self.pos_noise)
            obs["goal_dir"][i] = math.atan2(wp.east - ee, wp.north - en)
            obs["goal_dist"][i] = math.hypot(wp.east - ee, wp.north - en)
            obs["goal_valid"][i] = 1.0

            nav = NavState(sim.t, tr.north, tr.east, tr.alt, tr.heading, np.eye(4))
            sp = self.follower.compute(nav, wp, self.patrol_cfg.speed)
            info["expert_action"][i] = np.clip(sp.as_array() / ACTION_SCALE, -1, 1)
            h = max(tr.alt, 2.0)
            info["ego_target"][i] = (tr.vel[0] / h, tr.vel[1] / h, tr.vel[2] / h, tr.vel[3])
            info["privileged"][i] = (math.sin(tr.heading), math.cos(tr.heading),
                                     (wp.north - tr.north) / 50, (wp.east - tr.east) / 50,
                                     (wp.alt - tr.alt) / 10, *(tr.vel[:3] / 10))
        return obs, info


class UnityPatrolEnv:
    """ML-Agents backend. Requires ``pip install mlagents-envs`` and a Unity build
    of ``unity/`` (or ``file_name=None`` to connect to the running Editor).

    Vector observation layout written by DronePatrolAgent.cs (keep in sync):
      [0:4]   vel (forward, right, up, yaw_rate)     [4] alt      [5] alt_target
      [6]     compass   [7] compass_valid             [8] goal_dir [9] goal_dist [10] goal_valid
      [11:15] expert_action   [15:19] ego_target      [19:27] privileged
    Visual observation 0: greyscale camera (H, W, 1) in 0..1.
    """

    VEC_DIM = 27

    def __init__(self, file_name: str | None, n_envs_hint: int = 8, worker_id: int = 0,
                 time_scale: float = 20.0, no_graphics: bool = False, seed: int = 0):
        from mlagents_envs.environment import UnityEnvironment
        from mlagents_envs.side_channel.engine_configuration_channel import EngineConfigurationChannel

        self._ch = EngineConfigurationChannel()
        # NB: camera sensors need rendering -> do not use no_graphics for training
        self.env = UnityEnvironment(file_name=file_name, worker_id=worker_id, seed=seed,
                                    no_graphics=no_graphics, side_channels=[self._ch])
        self._ch.set_configuration_parameters(time_scale=time_scale)
        self.env.reset()
        self.behavior = list(self.env.behavior_specs)[0]
        self.spec = self.env.behavior_specs[self.behavior]
        shapes = [o.shape for o in self.spec.observation_specs]
        self.vis_i = next(i for i, sh in enumerate(shapes) if len(sh) == 3)
        self.vec_i = next(i for i, sh in enumerate(shapes) if len(sh) == 1)
        if shapes[self.vec_i][0] != self.VEC_DIM:
            raise ValueError(f"vector obs size {shapes[self.vec_i][0]} != {self.VEC_DIM}; "
                             "check DronePatrolAgent.cs / Behavior Parameters")
        ds, _ = self.env.get_steps(self.behavior)
        self.agent_ids = list(ds.agent_id)
        self.n = len(self.agent_ids)
        self.prev_action = np.zeros((self.n, 4))
        self.dt = 0.05  # decision period set in the Unity scene (20 Hz)

    def _split(self, visual: np.ndarray, vec: np.ndarray):
        img = (visual[..., 0] * 255).astype(np.uint8)
        obs = {
            "image": img, "vel": vec[:, 0:4], "alt": vec[:, 4], "alt_target": vec[:, 5],
            "compass": vec[:, 6], "compass_valid": vec[:, 7], "goal_dir": vec[:, 8],
            "goal_dist": vec[:, 9], "goal_valid": vec[:, 10], "prev_action": self.prev_action.copy(),
        }
        info = {"expert_action": vec[:, 11:15], "ego_target": vec[:, 15:19], "privileged": vec[:, 19:27]}
        return obs, info

    def _gather(self):
        ds, ts = self.env.get_steps(self.behavior)
        n = self.n
        visual = np.zeros((n, *self.spec.observation_specs[self.vis_i].shape), np.float32)
        vec = np.zeros((n, self.VEC_DIM), np.float32)
        reward = np.zeros(n)
        done = np.zeros(n, bool)
        pos = {a: k for k, a in enumerate(self.agent_ids)}
        for steps, term in ((ts, True), (ds, False)):
            for j, a in enumerate(steps.agent_id):
                k = pos[a]
                if term:
                    done[k] = True
                    reward[k] += steps.reward[j]
                    continue
                visual[k], vec[k] = steps.obs[self.vis_i][j], steps.obs[self.vec_i][j]
                reward[k] += steps.reward[j]
        return visual, vec, reward, done

    def reset(self) -> tuple[dict, dict]:
        self.env.reset()
        visual, vec, _, _ = self._gather()
        obs, info = self._split(visual, vec)
        info["reset"] = np.ones(self.n, bool)
        return obs, info

    def step(self, action: np.ndarray):
        from mlagents_envs.base_env import ActionTuple

        action = np.clip(np.asarray(action, np.float32), -1, 1)
        ds, _ = self.env.get_steps(self.behavior)
        pos = {a: k for k, a in enumerate(self.agent_ids)}
        self.env.set_actions(self.behavior, ActionTuple(continuous=action[[pos[a] for a in ds.agent_id]]))
        self.env.step()
        visual, vec, reward, done = self._gather()
        self.prev_action = np.where(done[:, None], 0.0, action)
        obs, info = self._split(visual, vec)
        info["reset"] = done
        return obs, reward, done, info

    def close(self):
        self.env.close()


def make_env(kind: str, **kw):
    if kind == "pysim":
        return PySimPatrolEnv(**kw)
    if kind == "unity":
        return UnityPatrolEnv(**kw)
    raise ValueError(kind)
