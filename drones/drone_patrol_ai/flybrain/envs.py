"""Vectorised patrol environments with one interface, two backends.

* ``PySimPatrolEnv``  - the kinematic simulator in ``sim/`` (fast, no Unity needed;
  used for unit tests, debugging and pre-training).
* ``UnityPatrolEnv``  - the Unity scene (city model, buildings, cars, people, lighting)
  as the 3-D world, connected through ``flybrain/unity_bridge.py`` (plain TCP, no
  ML-Agents). Unity renders the camera and checks collisions; dynamics, sensor
  noise, routes, rewards and the expert are the same Python code as above.

Both return, per step, batched numpy arrays:

    obs  : dict  image (N,H,W) uint8, vel (N,4), alt (N,), alt_target (N,),
                 compass (N,), compass_valid (N,), goal_dir (N,), goal_dist (N,),
                 goal_valid (N,), prev_action (N,4)
    reward (N,), done (N,)
    info : dict  expert_action (N,4)  - privileged expert, for imitation learning
                 ego_target (N,4)     - true angular ego-motion, for vision pre-training
                 privileged (N,P)     - true state, for the critic only
                 reset (N,) bool      - env was reset at this step (clear brain state)
                 waypoint_reached, failed (N,) bool; targets_found (N,) int (Unity only)
                 finds  list (Unity only): drone entered an EventObject's trigger -> its
                        hdjpeg + 6 renders around the object (see unity_bridge.py)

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
# Used by both backends (the Unity C# side computes no reward).
REWARD = dict(
    progress=0.5,  # per metre of progress towards the active waypoint
    waypoint=2.0,  # waypoint reached
    altitude=-0.02,  # per metre of altitude error, per step
    smooth=-0.05,  # per unit squared change of normalised action
    crash=-10.0,  # hit ground/obstacle (episode ends)
    out_of_area=-10.0,  # left patrol area + margin (episode ends)
    target=0.0,  # per newly seen target (crash, person, ...) in the camera; Unity only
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
    """The Unity scene as a 3-D world for the patrol task (``n_envs`` drones fly in it at once).

    Unity renders each drone's downward camera, measures height above whatever is
    below it (street, roof, car: like a rangefinder) and stops a drone at the first
    collision. Everything else - first-order flight-controller model, wind, sensor
    errors, routes, rewards, termination and the expert - runs here, with the same
    code and constants as ``PySimPatrolEnv``, so both backends train the same task.

    Start Unity first or let ``file_name`` launch a build:
        env = UnityPatrolEnv(file_name=None)                  # Editor: press Play
        env = UnityPatrolEnv(file_name="Builds/Musca.x86_64") # standalone player

    Patrol areas are placed inside the scene's bounds (reported by Unity, inset by
    ``area_inset``), so the drones stay over the modelled city. ``alt`` in the
    observations, the expert and the reward is height above ground level (AGL).

    Ground start (default): every episode begins on the ground at one launch pad (slots
    found by Unity on open, flat street, ``spawnPoint`` in the scene). The drone has to
    take off, climb to its patrol height and fly its route. An episode ends with the crash
    penalty when the drone hits anything (buildings, cars, poles, the ground) or comes
    within ``separation`` metres of another drone (both crash), or when it leaves the
    city. The expert climbs straight up to ``takeoff_height`` (clear of the rooftops)
    before it flies horizontally. ``ground_start=False`` restores the old start at
    patrol height inside the area.

    Finds: when a drone flies into an EventObject's trigger volume, Unity sends that object's
    hdjpeg and six renders around it; they are in ``info["finds"]`` and, with ``capture_dir``,
    written to disk (``unity_bridge.save_find``). ``capture=False`` makes Unity skip them.
    """

    TAU = np.array([0.5, 0.5, 0.4, 0.25])  # flight-controller response, as sim/simulator.py

    def __init__(self, file_name: str | None = None, n_envs: int = 8, port: int | None = None,
                 worker_id: int = 0, seed: int = 0, episode_s: float = 90.0, rate_hz: float = 20.0,
                 camera: CameraConfig | None = None, alt_range: tuple[float, float] = (15.0, 30.0),
                 area_size: tuple[float, float] = (40.0, 120.0), area_inset: float = 20.0,
                 out_margin: float = 20.0, compass_dropout: float = 0.2, gps_like_noise_m: float = 1.0,
                 max_wind: float = 2.0, obstacles: int = 0, relight_every: int = 1200,
                 image_noise: float = 2.0, capture: bool = True, capture_dir: str | None = None,
                 ground_start: bool = True, separation: float = 1.2, world_margin: float = 5.0,
                 takeoff_height: float | None = None, bridge=None, **bridge_kw):
        from .unity_bridge import DEFAULT_PORT, UnityBridge

        self.n = n_envs
        self.dt = 1.0 / rate_hz
        self.max_steps = int(episode_s * rate_hz)
        self.rng = np.random.default_rng(seed)
        self.camera = camera or CameraConfig(width_px=128, height_px=96)
        c = self.camera
        fov_v = math.degrees(2 * math.atan(math.tan(math.radians(c.hfov_deg) / 2) * c.height_px / c.width_px))
        if bridge is None:
            bridge = UnityBridge(file_name, port=(port or DEFAULT_PORT) + worker_id, n_agents=n_envs,
                                 width=c.width_px, height=c.height_px, fov_v_deg=fov_v, dt=self.dt,
                                 capture=capture, **bridge_kw)
        self.bridge = bridge
        self.limits = LimitsConfig()
        self.patrol_cfg = PatrolConfig(acceptance_radius=4.0)
        self.follower = WaypointFollower(self.limits, self.patrol_cfg)
        self.alt_range, self.area_size = alt_range, area_size
        self.out_margin, self.compass_dropout, self.pos_noise = out_margin, compass_dropout, gps_like_noise_m
        self.max_wind, self.n_obstacles, self.relight_every = max_wind, obstacles, relight_every
        self.image_noise = image_noise
        x0, x1, z0, z1 = self.bridge.bounds[:4]
        inset = min(area_inset, 0.25 * (x1 - x0), 0.25 * (z1 - z0))
        self.world = (z0 + inset, z1 - inset, x0 + inset, x1 - inset)  # north_min, north_max, east_min, east_max
        self.city = (z0 - world_margin, z1 + world_margin, x0 - world_margin, x1 + world_margin)
        self.ground_start, self.separation = ground_start, separation
        self.radius = float(getattr(self.bridge, "collision_radius", 0.4))
        info_u = getattr(self.bridge, "info", {}) or {}
        ground_y = float(info_u.get("spawn_ground_y", self.bridge.bounds[4]))
        slots = np.asarray(info_u.get("spawn_slots", []), float).reshape(-1, 2)
        if len(slots) == 0:  # Unity scripts without spawn slots: a 3 m grid at the world centre
            cx, cz = (x0 + x1) / 2, (z0 + z1) / 2
            k = int(math.ceil(math.sqrt(2 * n_envs)))
            g = (np.arange(k) - (k - 1) / 2) * 3.0
            slots = np.array([(cx + a, cz + b) for a in g for b in g])
        self.slots = slots  # (k, 2): x (east), z (north) on the ground
        if takeoff_height is None:  # clear the tallest roof by 3 m
            takeoff_height = max(5.0, self.bridge.bounds[5] - ground_y + 3.0)
        self.takeoff_height = min(float(takeoff_height), float(min(alt_range)))
        self.privileged_dim = PRIVILEGED_DIM + 4

        n = n_envs
        self.pos = np.zeros((n, 3))  # Unity world x (east), y (up), z (north)
        self.heading = np.zeros(n)
        self.vel = np.zeros((n, 4))  # true forward, right, up, yaw rate
        self.agl = np.zeros(n)
        self.images = np.zeros((n, c.height_px, c.width_px), np.uint8)
        self.routes: list[list[Waypoint]] = [[] for _ in range(n)]
        self.wp_idx = np.zeros(n, int)
        self.steps = np.zeros(n, int)
        self.prev_action = np.zeros((n, 4))
        self.prev_dist = np.zeros(n)
        self.area = np.zeros((n, 4))
        self.compass_ok = np.ones(n, bool)
        self.vel_bias = np.zeros((n, 2))
        self.vel_scale = np.zeros(n)
        self.yaw_bias = np.zeros(n)
        self.wind = np.zeros((n, 2))  # north, east m/s
        self.gain = np.ones(n)
        self._start_agl = np.zeros(n)
        self.airborne = np.zeros(n, bool)
        self.launch = np.zeros((n, 2))  # launch slot x (east), z (north): the take-off expert holds it
        self.crashes = {"collision": 0, "drone": 0, "out_of_area": 0}
        self.total_steps = 0
        self.t = 0.0
        self.capture_dir = capture_dir
        self.finds_total = 0
        self._finds: list[dict] = []

    # ------------------------------------------------------------------ api
    def reset(self) -> tuple[dict, dict]:
        self._randomise_world()
        for i in range(self.n):
            self._new_episode(i)
        self._place(np.ones(self.n, bool))
        obs, info = self._observe()
        info["reset"] = np.ones(self.n, bool)
        info["finds"] = self._pop_finds()
        return obs, info

    def step(self, action: np.ndarray):
        from .unity_bridge import MOVE

        action = np.clip(np.asarray(action, float), -1, 1)
        # flight-controller model (same as DroneSim.advance) + wind drift
        target = action * ACTION_SCALE
        self.vel += (target - self.vel) * (1 - np.exp(-self.dt / self.TAU))
        f, r, u, w = self.vel.T
        c, s = np.cos(self.heading), np.sin(self.heading)
        vn = f * c - r * s + 0.2 * self.wind[:, 0]
        ve = f * s + r * c + 0.2 * self.wind[:, 1]
        self.heading = _wrap(self.heading + w * self.dt)
        goal = self.pos + np.stack([ve, u, vn], 1) * self.dt
        res = self.bridge.step(np.full(self.n, MOVE), self._poses(goal))
        self._take(res)
        near_drone = self._too_close()
        self.airborne |= self.agl >= self.takeoff_height
        self.steps += 1
        self.total_steps += 1
        self.t += self.dt

        reward = np.zeros(self.n)
        done = np.zeros(self.n, bool)
        reached = np.zeros(self.n, bool)
        crashed = np.zeros(self.n, bool)
        reason = np.full(self.n, "", dtype=object)
        for i in range(self.n):
            x, _, z = self.pos[i]
            wp = self.routes[i][self.wp_idx[i]]
            dist = math.hypot(wp.north - z, wp.east - x)
            rew = REWARD["progress"] * (self.prev_dist[i] - dist)
            if dist < self.patrol_cfg.acceptance_radius:
                rew += REWARD["waypoint"]
                reached[i] = True
                self.wp_idx[i] = (self.wp_idx[i] + 1) % len(self.routes[i])
                wp = self.routes[i][self.wp_idx[i]]
                dist = math.hypot(wp.north - z, wp.east - x)
            self.prev_dist[i] = dist
            rew += REWARD["altitude"] * abs(wp.alt - self.agl[i])
            rew += REWARD["smooth"] * float(np.sum((action[i] - self.prev_action[i]) ** 2))
            rew += REWARD["target"] * res["new_targets"][i]
            if self.ground_start:
                n0, n1, e0, e1 = self.city
                low = False                       # the ground is just another surface to avoid
            else:
                n0, n1, e0, e1 = self.area[i]
                n0, n1, e0, e1 = n0 - self.out_margin, n1 + self.out_margin, e0 - self.out_margin, e1 + self.out_margin
                low = self.agl[i] < 2.0
            if res["collided"][i] or low or near_drone[i]:
                rew += REWARD["crash"]
                done[i] = crashed[i] = True
                reason[i] = "drone" if near_drone[i] and not (res["collided"][i] or low) else "collision"
            elif not (n0 < z < n1 and e0 < x < e1):
                rew += REWARD["out_of_area"]
                done[i] = crashed[i] = True
                reason[i] = "out_of_area"
            if reason[i]:
                self.crashes[reason[i]] += 1
            if self.steps[i] >= self.max_steps:
                done[i] = True
            reward[i] = rew
        self.prev_action = action.copy()

        if self.relight_every and self.total_steps % self.relight_every == 0:
            self._randomise_world()
        if done.any():
            for i in np.nonzero(done)[0]:
                self._new_episode(i)
            self._place(done)
        obs, info = self._observe()
        info.update(reset=done.copy(), waypoint_reached=reached, failed=crashed, crash_reason=reason,
                    targets_found=res["new_targets"].copy(), finds=self._pop_finds())
        return obs, reward, done, info

    def close(self) -> None:
        self.bridge.close()

    # ------------------------------------------------------------- internals
    def _poses(self, xyz: np.ndarray) -> np.ndarray:
        return np.column_stack([xyz, np.degrees(self.heading) % 360.0])

    def _take(self, res: dict, which: np.ndarray | None = None) -> None:
        self._finds.extend(res.get("finds", []))  # from every drone, whichever ones moved
        k = slice(None) if which is None else which
        self.pos[k] = res["pos"][k]
        self.agl[k] = res["agl"][k]
        self.images[k] = res["image"][k]

    def _pop_finds(self) -> list[dict]:
        from .unity_bridge import save_find

        finds, self._finds = self._finds, []
        for f in finds:
            if self.capture_dir:
                f["path"] = save_find(f, self.capture_dir, self.finds_total)
            self.finds_total += 1
        return finds

    def _too_close(self) -> np.ndarray:
        """Drones closer than ``separation`` to another drone (both count as crashed)."""
        if self.n < 2:
            return np.zeros(self.n, bool)
        d = np.linalg.norm(self.pos[:, None, :] - self.pos[None, :, :], axis=2)
        np.fill_diagonal(d, np.inf)
        return (d < self.separation).any(1)

    def _choose_slots(self, which: np.ndarray) -> None:
        """Put each drone in ``which`` on a launch-pad slot away from the other drones."""
        occupied = [self.pos[j].copy() for j in range(self.n) if not which[j]]
        ground_y = float(self.bridge.info.get("spawn_ground_y", self.bridge.bounds[4])) \
            if hasattr(self.bridge, "info") else self.bridge.bounds[4]
        for i in self.rng.permutation(np.nonzero(which)[0]):
            cand = np.column_stack([self.slots[:, 0], np.full(len(self.slots), ground_y + 0.5), self.slots[:, 1]])
            if occupied:
                clear = np.linalg.norm(cand[:, None, :] - np.array(occupied)[None], axis=2).min(1)
            else:
                clear = np.full(len(cand), np.inf)
            free = np.nonzero(clear > 2.5)[0]
            k = int(self.rng.choice(free)) if len(free) else int(np.argmax(clear))
            self.pos[i] = cand[k]
            self.launch[i] = cand[k, [0, 2]]
            occupied.append(cand[k])

    def _place(self, which: np.ndarray) -> None:
        """Teleport the drones in ``which`` to their new start (height above the surface)."""
        from .unity_bridge import HOLD, PLACE_AGL

        if self.ground_start:
            self._choose_slots(which)
        modes = np.where(which, PLACE_AGL, HOLD)
        poses = self._poses(self.pos)
        poses[which, 1] = self._start_agl[which]
        res = self.bridge.step(modes, poses)
        self._take(res, which)
        for i in np.nonzero(which)[0]:
            wp = self.routes[i][0]
            self.prev_dist[i] = math.hypot(wp.north - self.pos[i, 2], wp.east - self.pos[i, 0])

    def _new_episode(self, i: int) -> None:
        rng = self.rng
        wn0, wn1, we0, we1 = self.world
        size_n = min(rng.uniform(*self.area_size), wn1 - wn0)
        size_e = min(rng.uniform(*self.area_size), we1 - we0)
        n0 = rng.uniform(wn0, wn1 - size_n)
        e0 = rng.uniform(we0, we1 - size_e)
        alt = float(rng.uniform(*self.alt_range))
        self.area[i] = (n0, n0 + size_n, e0, e0 + size_e)
        route = lawnmower_route(n0, n0 + size_n, e0, e0 + size_e, alt, self.camera, 0.3)
        k = int(rng.integers(len(route)))
        self.routes[i] = route[k:] + route[:k]
        if self.ground_start:                     # on the launch pad, just clear of the ground
            self._start_agl[i] = self.radius + 0.15  # (position chosen in _place)
        else:
            self._start_agl[i] = max(5.0, alt + float(rng.normal(0, 3)))
            self.pos[i, 0] = rng.uniform(e0, e0 + size_e)
            self.pos[i, 2] = rng.uniform(n0, n0 + size_n)
        self.airborne[i] = not self.ground_start
        self.heading[i] = rng.uniform(-math.pi, math.pi)
        self.vel[i] = 0
        self.wp_idx[i] = 0
        self.steps[i] = 0
        self.prev_action[i] = 0
        self.compass_ok[i] = rng.random() > self.compass_dropout
        self.vel_bias[i] = rng.normal(0, 0.05, 2)
        self.vel_scale[i] = rng.normal(0, 0.02)
        self.yaw_bias[i] = math.radians(0.3) * rng.normal()
        self.wind[i] = rng.normal(0, self.max_wind / 2, 2)
        self.gain[i] = rng.uniform(0.8, 1.2)

    def _randomise_world(self) -> None:
        rng = self.rng
        sun = (rng.uniform(0.4, 1.4), rng.uniform(20, 80), rng.uniform(0, 360))
        obstacles = None
        if self.n_obstacles:
            k = int(rng.integers(self.n_obstacles + 1))
            wn0, wn1, we0, we1 = self.world
            obstacles = np.column_stack([rng.uniform(we0, we1, k), rng.uniform(wn0, wn1, k),
                                         rng.uniform(5, 45, k), rng.uniform(0.5, 2.5, k)])
        self.bridge.set_environment(sun=sun, obstacles=obstacles)

    def _observe(self):
        n, rng = self.n, self.rng
        f, r, u, w = self.vel.T
        vel = np.column_stack([
            f * (1 + self.vel_scale) + self.vel_bias[:, 0] + rng.normal(0, 0.10, n),
            r * (1 + self.vel_scale) + self.vel_bias[:, 1] + rng.normal(0, 0.10, n),
            u + rng.normal(0, 0.05, n),
            w + self.yaw_bias + rng.normal(0, math.radians(0.5), n),
        ])
        img = self.images.astype(np.float32) * self.gain[:, None, None]
        if self.image_noise:
            img += rng.normal(0, self.image_noise, img.shape).astype(np.float32)
        obs = {
            "image": np.clip(img, 0, 255).astype(np.uint8), "vel": vel,
            "alt": self.agl + rng.normal(0, 0.1, n),
            "compass": _wrap(self.heading + rng.normal(0, math.radians(3), n)),
            "compass_valid": self.compass_ok.astype(float), "goal_valid": np.ones(n),
            "prev_action": self.prev_action.copy(),
        }
        wps = [self.routes[i][self.wp_idx[i]] for i in range(n)]
        wn = np.array([wp.north for wp in wps])
        we = np.array([wp.east for wp in wps])
        obs["alt_target"] = np.array([wp.alt for wp in wps])
        en = self.pos[:, 2] + rng.normal(0, self.pos_noise, n)  # noisy position, as the EKF would give
        ee = self.pos[:, 0] + rng.normal(0, self.pos_noise, n)
        obs["goal_dir"] = np.arctan2(we - ee, wn - en)
        obs["goal_dist"] = np.hypot(we - ee, wn - en)

        info = {"expert_action": np.zeros((n, 4)), "ego_target": np.zeros((n, 4)),
                "privileged": np.zeros((n, self.privileged_dim))}
        rel = self.pos[None, :, :] - self.pos[:, None, :]   # rel[i, j] = drone j seen from drone i
        dist = np.linalg.norm(rel, axis=2)
        np.fill_diagonal(dist, np.inf)
        for i, wp in enumerate(wps):
            north, east, agl, hd = self.pos[i, 2], self.pos[i, 0], self.agl[i], self.heading[i]
            nav = NavState(self.t, north, east, agl, hd, np.eye(4))
            sp = self.follower.compute(nav, wp, self.patrol_cfg.speed)
            expert = np.clip(sp.as_array() / ACTION_SCALE, -1, 1)
            if not self.airborne[i]:              # take-off: straight up over the launch slot (against
                dn, de = self.launch[i, 1] - north, self.launch[i, 0] - east   # the wind), turning to the route
                expert[0] = np.clip(0.8 * (dn * math.cos(hd) + de * math.sin(hd)) / ACTION_SCALE[0], -1, 1)
                expert[1] = np.clip(0.8 * (-dn * math.sin(hd) + de * math.cos(hd)) / ACTION_SCALE[1], -1, 1)
                expert[2] = 1.0
            close = [j for j in np.nonzero(dist[i] < 6.0)[0]     # (two drones still climbing from
                     if self.airborne[i] or self.airborne[j] or dist[i, j] < 2.5]  # their slots: no need)
            if len(close):                        # keep clear of other drones: push away from each
                away = np.zeros(3)                 # one closer than 6 m (east, up, north, m/s)
                for j in close:
                    d = rel[j, i]                  # from drone j to drone i
                    if abs(d[1]) < 0.3:            # level: the lower index climbs, the other sinks
                        d = d + np.array([0.0, 0.3 if i < j else -0.3, 0.0])
                    away += 1.5 * (6.0 - dist[i, j]) * d / max(np.linalg.norm(d), 1e-6)
                if agl < 2.0:                       # never push into the ground
                    away[1] = max(away[1], 0.0)
                expert[0] = np.clip(expert[0] + (away[2] * math.cos(hd) + away[0] * math.sin(hd)) / ACTION_SCALE[0], -1, 1)
                expert[1] = np.clip(expert[1] + (-away[2] * math.sin(hd) + away[0] * math.cos(hd)) / ACTION_SCALE[1], -1, 1)
                expert[2] = np.clip(expert[2] + away[1] / ACTION_SCALE[2], -1, 1)
            info["expert_action"][i] = expert
            h = max(agl, 2.0)
            v = self.vel[i]
            info["ego_target"][i] = (v[0] / h, v[1] / h, v[2] / h, v[3])
            j = int(np.argmin(dist[i])) if n > 1 else -1
            near = np.zeros(4)
            if j >= 0 and dist[i, j] < 10.0:      # nearest other drone (critic only): east, up, north, closeness
                near = np.array([*(rel[i, j] / 10.0), 1.0 - dist[i, j] / 10.0])
            info["privileged"][i] = (math.sin(hd), math.cos(hd), (wp.north - north) / 50,
                                     (wp.east - east) / 50, (wp.alt - agl) / 10, *(v[:3] / 10), *near)
        return obs, info


def make_env(kind: str, **kw):
    if kind == "pysim":
        return PySimPatrolEnv(**kw)
    if kind == "unity":
        return UnityPatrolEnv(**kw)
    raise ValueError(kind)
