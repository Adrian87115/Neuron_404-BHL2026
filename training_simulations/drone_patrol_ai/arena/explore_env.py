"""Exploration task in the obstacle arena: cover as much new ground as possible, do not crash.

Same Unity bridge, flight model and sensor noise as ``flybrain.envs.UnityPatrolEnv``; what
changes is the task:

* **Coverage map** per drone (cells of ``cell`` metres): the downward camera footprint
  (radius ~0.5 x height above ground) marks cells as seen. Cells inside towers never count.
* **Planner (frontier)**: the goal is the nearest unseen cell, preferring cells ahead.
  It goes to every pilot through the existing goal input (goal_dir / goal_dist), so the
  pilots only have to fly, not to remember the map. A goal is dropped after ``goal_timeout_s``.
* **Reward**: + new ground seen, + a little progress towards the goal, - altitude error,
  - jerky actions, - crash (hit anything, another drone, or leave the arena).
* **Two cameras** (``cameras=2``): bottom (as before) and front, pitched ``front_pitch_deg``
  down. Unity stacks them in one image per drone: rows 0..h-1 bottom, h..2h-1 front.

Two privileged controllers label the data (``info``):
  plain_action - flies to the goal, no obstacle avoidance (the regular controller)
  avoid_action - the same plus tower avoidance using the known map (the teacher)
``expert`` picks which one is ``info["expert_action"]`` (what imitation copies).
"""
from __future__ import annotations

import math
import os
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from drone_ai.config import CameraConfig  # noqa: E402
from flybrain.envs import ACTION_SCALE, _wrap  # noqa: E402
from flybrain.unity_bridge import HOLD, MOVE, PLACE_AGL  # noqa: E402

REWARD = dict(
    area=0.06,        # per new 16 m^2 cell seen
    progress=0.1,     # per metre closer to the goal
    altitude=-0.02,   # per metre of altitude error, per step
    smooth=-0.05,     # per unit squared change of normalised action
    crash=-10.0,      # hit something / another drone / left the arena (episode ends)
)
SECTORS_DEG = ((-27.7, -9.2), (-9.2, 9.2), (9.2, 27.7))   # front view: left, centre, right
DANGER_RANGE = 40.0
PRIVILEGED_DIM = 13


class ExploreEnv:
    TAU = np.array([0.5, 0.5, 0.4, 0.25])   # flight-controller response (as the simulator)

    def __init__(self, bridge, arena: dict, n_envs: int = 8, seed: int = 0, expert: str = "plain",
                 cameras: int = 2, alt_range=(15.0, 25.0), episode_s: float = 60.0, rate_hz: float = 20.0,
                 cell: float = 4.0, speed: float = 6.0, goal_timeout_s: float = 20.0, max_wind: float = 1.5,
                 image_noise: float = 2.0, compass_dropout: float = 0.2, gps_like_noise_m: float = 1.0,
                 separation: float = 1.2, margin: float = 5.0):
        self.bridge, self.n, self.expert = bridge, n_envs, expert
        self.dt = 1.0 / rate_hz
        self.max_steps = int(episode_s * rate_hz)
        self.rng = np.random.default_rng(seed)
        self.camera = CameraConfig(width_px=128, height_px=96)
        self.cameras = cameras
        got = int(bridge.info.get("cameras", 1))
        if got < cameras:
            raise RuntimeError(f"Unity sends {got} camera(s) per drone, {cameras} needed: update "
                               "DroneArenaBridge.cs (unity/DroneArena) in the Unity project")
        self.alt_range, self.speed, self.cell = alt_range, speed, cell
        self.goal_timeout = int(goal_timeout_s * rate_hz)
        self.max_wind, self.image_noise = max_wind, image_noise
        self.compass_dropout, self.pos_noise, self.separation = compass_dropout, gps_like_noise_m, separation
        self.privileged_dim = PRIVILEGED_DIM

        # ---- map
        x0, x1, z0, z1 = arena["bounds"]
        self.bounds = (x0, x1, z0, z1)
        self.margin = margin
        b = np.asarray(arena["boxes"], float).reshape(-1, 5)
        self.rects = np.column_stack([b[:, 0] - b[:, 2] / 2, b[:, 0] + b[:, 2] / 2,
                                      b[:, 1] - b[:, 3] / 2, b[:, 1] + b[:, 3] / 2, b[:, 4]])  # x0 x1 z0 z1 h
        self.nx, self.nz = int(math.ceil((x1 - x0) / cell)), int(math.ceil((z1 - z0) / cell))
        cx = x0 + (np.arange(self.nx) + 0.5) * cell
        cz = z0 + (np.arange(self.nz) + 0.5) * cell
        self.cx, self.cz = np.meshgrid(cx, cz)            # (nz, nx)
        blocked = np.zeros((self.nz, self.nx), bool)
        for rx0, rx1, rz0, rz1, h in self.rects:
            if h > min(alt_range) - 2:                     # towers: their ground can't be seen
                blocked |= (self.cx > rx0 - 1) & (self.cx < rx1 + 1) & (self.cz > rz0 - 1) & (self.cz < rz1 + 1)
        self.blocked = blocked
        self.free_cells = int((~blocked).sum())

        n, c = n_envs, self.camera
        self.pos = np.zeros((n, 3))           # Unity x (east), y (up), z (north)
        self.heading = np.zeros(n)
        self.vel = np.zeros((n, 4))
        self.agl = np.zeros(n)
        self.img = np.zeros((n, c.height_px, c.width_px), np.uint8)
        self.img_front = np.zeros_like(self.img)
        self.cov = np.zeros((n, self.nz, self.nx), bool)
        self.goal = np.zeros((n, 2))          # x, z
        self.goal_cell = np.zeros((n, 2), int)
        self.goal_age = np.zeros(n, int)
        self.alt = np.zeros(n)
        self.steps = np.zeros(n, int)
        self.prev_action = np.zeros((n, 4))
        self.prev_dist = np.zeros(n)
        self.compass_ok = np.ones(n, bool)
        self.vel_bias = np.zeros((n, 2))
        self.vel_scale = np.zeros(n)
        self.yaw_bias = np.zeros(n)
        self.wind = np.zeros((n, 2))
        self.gain = np.ones(n)
        self.crashes = {"collision": 0, "drone": 0, "out_of_area": 0}
        self.t = 0.0

    # ------------------------------------------------------------------ api
    def reset(self):
        self.bridge.set_environment(sun=(1.0, 60.0, 0.0), obstacles=np.zeros((0, 4)))
        which = np.ones(self.n, bool)
        for i in range(self.n):
            self._new_episode(i)
        self._place(which)
        obs, info = self._observe()
        info["reset"] = which.copy()
        return obs, info

    def step(self, action):
        action = np.clip(np.asarray(action, float), -1, 1)
        self.vel += (action * ACTION_SCALE - self.vel) * (1 - np.exp(-self.dt / self.TAU))
        f, r, u, w = self.vel.T
        c, s = np.cos(self.heading), np.sin(self.heading)
        vn = f * c - r * s + 0.2 * self.wind[:, 0]
        ve = f * s + r * c + 0.2 * self.wind[:, 1]
        self.heading = _wrap(self.heading + w * self.dt)
        target = self.pos + np.stack([ve, u, vn], 1) * self.dt
        res = self.bridge.step(np.full(self.n, MOVE), self._poses(target))
        self._take(res)
        near = self._too_close()
        self.steps += 1
        self.t += self.dt

        reward = np.zeros(self.n)
        done = np.zeros(self.n, bool)
        failed = np.zeros(self.n, bool)
        reached = np.zeros(self.n, bool)
        reason = np.full(self.n, "", dtype=object)
        new_cells = np.zeros(self.n, int)
        footprint = np.column_stack([self.pos[:, 0], self.pos[:, 2], self._radius()])
        crash_pos = np.full((self.n, 2), np.nan)
        x0, x1, z0, z1 = self.bounds
        m = self.margin
        for i in range(self.n):
            new_cells[i] = self._cover(i)
            rew = REWARD["area"] * new_cells[i]
            if self.cov[i][tuple(self.goal_cell[i][::-1])] or self.goal_age[i] >= self.goal_timeout:
                reached[i] = self.cov[i][tuple(self.goal_cell[i][::-1])]
                self.cov[i][tuple(self.goal_cell[i][::-1])] = True   # give up on a timed-out goal
                self._choose_goal(i)
            self.goal_age[i] += 1
            dist = math.hypot(self.goal[i, 0] - self.pos[i, 0], self.goal[i, 1] - self.pos[i, 2])
            if not reached[i] and self.goal_age[i] > 1:
                rew += REWARD["progress"] * (self.prev_dist[i] - dist)
            self.prev_dist[i] = dist
            rew += REWARD["altitude"] * abs(self.alt[i] - self.agl[i])
            rew += REWARD["smooth"] * float(np.sum((action[i] - self.prev_action[i]) ** 2))
            x, z = self.pos[i, 0], self.pos[i, 2]
            if res["collided"][i] or near[i]:
                reason[i] = "collision" if res["collided"][i] else "drone"
            elif not (x0 - m < x < x1 + m and z0 - m < z < z1 + m):
                reason[i] = "out_of_area"
            if reason[i]:
                rew += REWARD["crash"]
                done[i] = failed[i] = True
                crash_pos[i] = (x, z)
                self.crashes[reason[i]] += 1
            if self.steps[i] >= self.max_steps:
                done[i] = True
            reward[i] = rew
        self.prev_action = action.copy()
        if done.any():
            for i in np.nonzero(done)[0]:
                self._new_episode(i)
            self._place(done)
        obs, info = self._observe()
        info.update(reset=done.copy(), waypoint_reached=reached, failed=failed, crash_reason=reason,
                    new_cells=new_cells, footprint=footprint, crash_pos=crash_pos)
        return obs, reward, done, info

    def close(self):
        self.bridge.close()

    # ------------------------------------------------------------- internals
    def _poses(self, xyz):
        return np.column_stack([xyz, np.degrees(self.heading) % 360.0])

    def _take(self, res, which=None):
        k = slice(None) if which is None else which
        h = self.camera.height_px
        self.pos[k] = res["pos"][k]
        self.agl[k] = res["agl"][k]
        self.img[k] = res["image"][k, :h]
        if self.cameras > 1:
            self.img_front[k] = res["image"][k, h:2 * h]

    def _too_close(self):
        d = np.linalg.norm(self.pos[:, None] - self.pos[None], axis=2)
        np.fill_diagonal(d, np.inf)
        return (d < self.separation).any(1)

    def _radius(self):
        return np.where(self.agl > 5.0, 0.5 * self.agl, 0.0)

    def _cover(self, i: int) -> int:
        r = 0.5 * self.agl[i] if self.agl[i] > 5.0 else 0.0
        if r <= 0:
            return 0
        x, z = self.pos[i, 0], self.pos[i, 2]
        x0, _, z0, _ = self.bounds
        c = self.cell
        j0, j1 = max(int((x - r - x0) / c), 0), min(int((x + r - x0) / c) + 1, self.nx)
        k0, k1 = max(int((z - r - z0) / c), 0), min(int((z + r - z0) / c) + 1, self.nz)
        if j0 >= j1 or k0 >= k1:
            return 0
        sub = (self.cx[k0:k1, j0:j1] - x) ** 2 + (self.cz[k0:k1, j0:j1] - z) ** 2 <= r * r
        cov = self.cov[i, k0:k1, j0:j1]
        new = sub & ~cov
        cov |= sub
        return int(new.sum())

    def _choose_goal(self, i: int) -> None:
        free = ~self.cov[i]
        if not free.any():                                 # everything seen: start over
            self.cov[i] = self.blocked.copy()
            free = ~self.cov[i]
        dx, dz = self.cx - self.pos[i, 0], self.cz - self.pos[i, 2]
        d = np.hypot(dx, dz)
        ahead = (dx * math.sin(self.heading[i]) + dz * math.cos(self.heading[i])) / np.maximum(d, 1e-6)
        cost = np.where(free, d - 6.0 * ahead + (d < 4.0) * 50.0, np.inf)
        k, j = np.unravel_index(int(np.argmin(cost)), cost.shape)
        self.goal_cell[i] = (j, k)
        self.goal[i] = (self.cx[k, j], self.cz[k, j])
        self.goal_age[i] = 0
        self.prev_dist[i] = math.hypot(self.goal[i, 0] - self.pos[i, 0], self.goal[i, 1] - self.pos[i, 2])

    def _new_episode(self, i: int) -> None:
        rng = self.rng
        x0, x1, z0, z1 = self.bounds
        for _ in range(500):                               # start in the air, clear of every box
            x, z = rng.uniform(x0 + 15, x1 - 15), rng.uniform(z0 + 15, z1 - 15)
            dx = np.maximum.reduce([self.rects[:, 0] - x, np.zeros(len(self.rects)), x - self.rects[:, 1]])
            dz = np.maximum.reduce([self.rects[:, 2] - z, np.zeros(len(self.rects)), z - self.rects[:, 3]])
            if len(self.rects) and np.hypot(dx, dz).min() < 10:
                continue
            others = [j for j in range(self.n) if j != i]
            if others and np.hypot(self.pos[others, 0] - x, self.pos[others, 2] - z).min() < 10:
                continue
            break
        self.alt[i] = rng.uniform(*self.alt_range)
        self.pos[i] = (x, self.alt[i], z)
        self.heading[i] = rng.uniform(-math.pi, math.pi)
        self.vel[i] = 0
        self.steps[i] = 0
        self.prev_action[i] = 0
        self.cov[i] = self.blocked.copy()
        self.compass_ok[i] = rng.random() > self.compass_dropout
        self.vel_bias[i] = rng.normal(0, 0.05, 2)
        self.vel_scale[i] = rng.normal(0, 0.02)
        self.yaw_bias[i] = math.radians(0.3) * rng.normal()
        self.wind[i] = rng.normal(0, self.max_wind / 2, 2)
        self.gain[i] = rng.uniform(0.8, 1.2)

    def _place(self, which):
        modes = np.where(which, PLACE_AGL, HOLD)
        poses = self._poses(self.pos)
        poses[which, 1] = self.alt[which]                  # height above the surface below
        res = self.bridge.step(modes, poses)
        self._take(res, which)
        for i in np.nonzero(which)[0]:
            self._cover(i)
            self._choose_goal(i)

    # ------------------------------------------------------- privileged helpers
    def danger(self) -> np.ndarray:
        """(n, 3) closeness of the nearest tall box in the front camera's left / centre / right
        sector (1 = touching, 0 = beyond DANGER_RANGE). Uses the map: label for training only."""
        out = np.zeros((self.n, 3))
        for i in range(self.n):
            tall = self.rects[self.rects[:, 4] > self.agl[i] - 2]
            if not len(tall):
                continue
            x, z = self.pos[i, 0], self.pos[i, 2]
            for s, (a0, a1) in enumerate(SECTORS_DEG):
                ang = self.heading[i] + np.radians(np.linspace(a0, a1, 5))
                dx, dz = np.sin(ang)[:, None], np.cos(ang)[:, None]           # (5, 1)
                dx = np.where(np.abs(dx) < 1e-6, 1e-6, dx)
                dz = np.where(np.abs(dz) < 1e-6, 1e-6, dz)
                tx1, tx2 = (tall[None, :, 0] - x) / dx, (tall[None, :, 1] - x) / dx
                tz1, tz2 = (tall[None, :, 2] - z) / dz, (tall[None, :, 3] - z) / dz
                tmin = np.maximum(np.minimum(tx1, tx2), np.minimum(tz1, tz2))
                tmax = np.minimum(np.maximum(tx1, tx2), np.maximum(tz1, tz2))
                hit = (tmax >= np.maximum(tmin, 0))
                d = np.where(hit, np.maximum(tmin, 0), np.inf).min()
                out[i, s] = max(0.0, 1.0 - d / DANGER_RANGE)
        return out

    def _plain(self, i: int) -> np.ndarray:
        """World-frame velocity (east, north) towards the goal, slowing down near it."""
        dx, dz = self.goal[i, 0] - self.pos[i, 0], self.goal[i, 1] - self.pos[i, 2]
        d = math.hypot(dx, dz)
        v = min(self.speed, 0.5 * d)
        return np.array([dx, dz]) / max(d, 1e-6) * v

    def _avoid(self, i: int, v: np.ndarray) -> np.ndarray:
        """Slide around towers (known map): cancel motion towards a nearby tall box, redirect it
        along the box towards the goal side, push away when too close, slow down near boxes."""
        x, z = self.pos[i, 0], self.pos[i, 2]
        tall = self.rects[self.rects[:, 4] > self.agl[i] - 3]
        if not len(tall):
            return v
        speed = np.linalg.norm(v)
        goal_dir = np.array([self.goal[i, 0] - x, self.goal[i, 1] - z])
        goal_dir /= max(np.linalg.norm(goal_dir), 1e-6)
        out = v.copy()
        dmin = np.inf
        for rx0, rx1, rz0, rz1, _ in tall:
            px, pz = min(max(x, rx0), rx1), min(max(z, rz0), rz1)
            n = np.array([x - px, z - pz])
            d = np.linalg.norm(n)
            if d > 18.0:
                continue
            n = n / max(d, 1e-6) if d > 1e-6 else -goal_dir
            dmin = min(dmin, d)
            w = float(np.clip((18.0 - d) / 12.0, 0, 1))
            toward = -float(out @ n)
            if toward > 0:
                t = np.array([-n[1], n[0]])
                if t @ goal_dir < 0:
                    t = -t
                out += w * toward * (n + t)
            if d < 6.0:
                out += 2.0 * (6.0 - d) * n
        if np.isfinite(dmin):
            out *= float(np.clip(dmin / 12.0, 0.4, 1.0))
            nrm = np.linalg.norm(out)
            if nrm > speed and nrm > 1e-6:
                out *= speed / nrm
        return out

    def _to_action(self, i: int, v: np.ndarray, sep: np.ndarray) -> np.ndarray:
        h = self.heading[i]
        ve, vn = v
        fwd = vn * math.cos(h) + ve * math.sin(h)
        right = -vn * math.sin(h) + ve * math.cos(h)
        up = float(np.clip(0.8 * (self.alt[i] - self.agl[i]), -2.5, 2.5))
        yaw = 0.0
        if np.linalg.norm(v) > 0.5:
            err = _wrap(math.atan2(ve, vn) - h)
            yaw = float(np.clip(1.5 * err, -ACTION_SCALE[3], ACTION_SCALE[3]))
        a = np.array([fwd, right, up, yaw]) / ACTION_SCALE
        if sep.any():   # keep clear of other drones (east, up, north push in m/s)
            a[0] += (sep[2] * math.cos(h) + sep[0] * math.sin(h)) / ACTION_SCALE[0]
            a[1] += (-sep[2] * math.sin(h) + sep[0] * math.cos(h)) / ACTION_SCALE[1]
            a[2] += sep[1] / ACTION_SCALE[2]
        return np.clip(a, -1, 1)

    def _separation(self, rel, dist, i):
        away = np.zeros(3)
        for j in np.nonzero(dist[i] < 6.0)[0]:
            d = rel[j, i]
            if abs(d[1]) < 0.3:
                d = d + np.array([0.0, 0.3 if i < j else -0.3, 0.0])
            away += 1.5 * (6.0 - dist[i, j]) * d / max(np.linalg.norm(d), 1e-6)
        return away

    def _observe(self):
        n, rng = self.n, self.rng
        f, r, u, w = self.vel.T
        vel = np.column_stack([
            f * (1 + self.vel_scale) + self.vel_bias[:, 0] + rng.normal(0, 0.10, n),
            r * (1 + self.vel_scale) + self.vel_bias[:, 1] + rng.normal(0, 0.10, n),
            u + rng.normal(0, 0.05, n),
            w + self.yaw_bias + rng.normal(0, math.radians(0.5), n)])

        def noisy(img):
            x = img.astype(np.float32) * self.gain[:, None, None]
            if self.image_noise:
                x += rng.normal(0, self.image_noise, x.shape).astype(np.float32)
            return np.clip(x, 0, 255).astype(np.uint8)

        en = self.pos[:, 2] + rng.normal(0, self.pos_noise, n)
        ee = self.pos[:, 0] + rng.normal(0, self.pos_noise, n)
        obs = {"image": noisy(self.img), "vel": vel, "alt": self.agl + rng.normal(0, 0.1, n),
               "alt_target": self.alt.copy(),
               "compass": _wrap(self.heading + rng.normal(0, math.radians(3), n)),
               "compass_valid": self.compass_ok.astype(float), "goal_valid": np.ones(n),
               "goal_dir": np.arctan2(self.goal[:, 0] - ee, self.goal[:, 1] - en),
               "goal_dist": np.hypot(self.goal[:, 0] - ee, self.goal[:, 1] - en),
               "prev_action": self.prev_action.copy()}
        if self.cameras > 1:
            obs["image_front"] = noisy(self.img_front)

        danger = self.danger()
        rel = self.pos[None] - self.pos[:, None]
        dist = np.linalg.norm(rel, axis=2)
        np.fill_diagonal(dist, np.inf)
        plain, avoid = np.zeros((n, 4)), np.zeros((n, 4))
        priv = np.zeros((n, PRIVILEGED_DIM))
        ego = np.zeros((n, 4))
        for i in range(n):
            sep = self._separation(rel, dist, i)
            v = self._plain(i)
            plain[i] = self._to_action(i, v, sep)
            avoid[i] = self._to_action(i, self._avoid(i, v), sep)
            hd, x, z = self.heading[i], self.pos[i, 0], self.pos[i, 2]
            j = int(np.argmin(dist[i])) if n > 1 else -1
            close = max(0.0, 1.0 - dist[i, j] / 10.0) if j >= 0 else 0.0
            priv[i] = (math.sin(hd), math.cos(hd), (self.goal[i, 1] - z) / 50, (self.goal[i, 0] - x) / 50,
                       (self.alt[i] - self.agl[i]) / 10, *(self.vel[i, :3] / 10), *danger[i], close, 0.0)
            hh = max(self.agl[i], 2.0)
            ego[i] = (self.vel[i, 0] / hh, self.vel[i, 1] / hh, self.vel[i, 2] / hh, self.vel[i, 3])
        info = {"plain_action": plain, "avoid_action": avoid,
                "expert_action": avoid if self.expert == "avoid" else plain,
                "privileged": priv, "danger": danger, "ego_target": ego}
        return obs, info
