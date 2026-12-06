"""Fast top-down 2D arena (no Unity): drones must stay alive and cover new ground.

* Map: the towers of ``arena.maps`` (the low blocks are below flight height, so in 2D
  they don't exist). Flying into a tower or out of the arena is a crash.
* Drone: moves forward / sideways and turns, with a first-order flight-controller lag.
* Coverage: every drone sees a circle of ``footprint`` metres below it (the bottom camera);
  cells it has not seen before in this life count as new ground.
* Planner: the goal is the nearest unseen cell (preferring cells ahead), as in the 3D task.
* Front eye: ``eye_rays`` ommatidia spread over the front ``eye_fov`` degrees, each measuring
  nearness (1 = touching, 0 = beyond ``eye_range``) and looming (how fast nearness grows).
  This is a 1D compound eye: the fly's horizontal visual field.

Reward: + new ground, + a small bonus for staying alive, + progress towards the goal, - crash.
Everything is vectorised over ``n`` drones with numpy: thousands of steps per second.
"""
from __future__ import annotations

import math

import numpy as np

ACTION_SCALE = np.array([8.0, 4.0, math.radians(90)])   # forward m/s, right m/s, yaw rate rad/s
TAU = np.array([0.4, 0.4, 0.2])
REWARD = dict(area=0.05, alive=0.01, progress=0.05, crash=-5.0)


def _wrap(a):
    return (a + np.pi) % (2 * np.pi) - np.pi


class World2D:
    def __init__(self, arena: dict, n: int = 32, seed: int = 0, dt: float = 0.1, episode_s: float = 90.0,
                 eye_rays: int = 32, eye_fov_deg: float = 180.0, eye_range: float = 40.0, cell: float = 4.0,
                 footprint: float = 10.0, radius: float = 0.6, goal_timeout_s: float = 20.0,
                 vel_noise: float = 0.05):
        self.n, self.dt = n, dt
        self.max_steps = int(episode_s / dt)
        self.rng = np.random.default_rng(seed)
        self.eye_range, self.radius, self.cell, self.footprint = eye_range, radius, cell, footprint
        self.goal_timeout = int(goal_timeout_s / dt)
        self.vel_noise = vel_noise
        x0, x1, z0, z1 = arena["bounds"]
        self.bounds = (x0, x1, z0, z1)
        b = np.asarray(arena["boxes"], float).reshape(-1, 5)
        b = b[b[:, 4] > 25]                                          # towers only
        self.rects = np.column_stack([b[:, 0] - b[:, 2] / 2, b[:, 0] + b[:, 2] / 2,
                                      b[:, 1] - b[:, 3] / 2, b[:, 1] + b[:, 3] / 2])
        self.ray_offsets = np.radians(np.linspace(-eye_fov_deg / 2, eye_fov_deg / 2, eye_rays))
        self.nx, self.nz = int(math.ceil((x1 - x0) / cell)), int(math.ceil((z1 - z0) / cell))
        cx = x0 + (np.arange(self.nx) + 0.5) * cell
        cz = z0 + (np.arange(self.nz) + 0.5) * cell
        self.cx, self.cz = np.meshgrid(cx, cz)
        blocked = np.zeros((self.nz, self.nx), bool)
        for rx0, rx1, rz0, rz1 in self.rects:
            blocked |= (self.cx > rx0 - 1) & (self.cx < rx1 + 1) & (self.cz > rz0 - 1) & (self.cz < rz1 + 1)
        self.blocked = blocked
        self.free_cells = int((~blocked).sum())
        k = int(math.ceil(footprint / cell))
        dj, dk = np.meshgrid(np.arange(-k, k + 1), np.arange(-k, k + 1))
        keep = (dj * cell) ** 2 + (dk * cell) ** 2 <= footprint ** 2
        self.stencil = (dk[keep], dj[keep])                         # (row, col) offsets of the footprint

        self.pos = np.zeros((n, 2))          # x (east), z (north)
        self.heading = np.zeros(n)           # clockwise from north
        self.vel = np.zeros((n, 3))
        self.cov = np.zeros((n, self.nz, self.nx), bool)
        self.goal = np.zeros((n, 2))
        self.goal_cell = np.zeros((n, 2), int)
        self.goal_age = np.zeros(n, int)
        self.prev_dist = np.zeros(n)
        self.steps = np.zeros(n, int)
        self.prev_action = np.zeros((n, 3))
        self.near = np.zeros((n, eye_rays))
        self.prev_near = np.zeros((n, eye_rays))

    # ------------------------------------------------------------------ api
    def reset(self):
        for i in range(self.n):
            self._spawn(i)
        self.near = self._rays()
        self.prev_near = self.near.copy()
        return self.observe()

    def step(self, action):
        action = np.clip(np.asarray(action, float), -1, 1)
        self.vel += (action * ACTION_SCALE - self.vel) * (1 - np.exp(-self.dt / TAU))
        f, r, w = self.vel.T
        c, s = np.cos(self.heading), np.sin(self.heading)
        self.pos += np.column_stack([f * s + r * c, f * c - r * s]) * self.dt
        self.heading = _wrap(self.heading + w * self.dt)
        self.steps += 1

        crashed = self._collided()
        new_cells = np.zeros(self.n, int)
        reached = np.zeros(self.n, bool)
        reward = np.full(self.n, REWARD["alive"])
        for i in range(self.n):
            if crashed[i]:
                continue
            new_cells[i] = self._cover(i)
            g = tuple(self.goal_cell[i][::-1])
            if self.cov[i][g] or self.goal_age[i] >= self.goal_timeout:
                reached[i] = bool(self.cov[i][g])
                self.cov[i][g] = True
                self._choose_goal(i)
            self.goal_age[i] += 1
        dist = np.hypot(*(self.goal - self.pos).T)
        progress = np.where(reached | crashed, 0.0, self.prev_dist - dist)
        self.prev_dist = dist
        reward += REWARD["area"] * new_cells + REWARD["progress"] * progress
        reward[crashed] += REWARD["crash"]
        timeout = self.steps >= self.max_steps
        done = crashed | timeout
        crash_pos = np.where(crashed[:, None], self.pos, np.nan)
        self.prev_action = action.copy()
        for i in np.nonzero(done)[0]:
            self._spawn(i)
        self.prev_near = self.near
        self.near = self._rays()
        self.prev_near[done] = self.near[done]
        info = {"crashed": crashed, "done": done, "new_cells": new_cells, "reached": reached,
                "crash_pos": crash_pos, "timeout": timeout}
        return self.observe(), reward, done, info

    def observe(self) -> dict:
        n = self.n
        rel = _wrap(np.arctan2(*(self.goal - self.pos).T) - self.heading)
        dist = np.hypot(*(self.goal - self.pos).T)
        vel = self.vel / ACTION_SCALE + self.rng.normal(0, self.vel_noise, (n, 3))
        loom = np.clip((self.near - self.prev_near) / self.dt / 2.0, -1, 1)
        return {"goal": np.column_stack([np.sin(rel), np.cos(rel), np.tanh(dist / 30.0)]),
                "vel": vel, "prev": self.prev_action.copy(), "near": self.near.copy(), "loom": loom}

    # ----------------------------------------------------- privileged controllers
    def plain_action(self) -> np.ndarray:
        """Regular controller: turn to the goal and fly there, no obstacle avoidance."""
        v = self._goal_velocity()
        return self._to_action(v)

    def avoid_action(self) -> np.ndarray:
        """Teacher: the same, but slides around towers using the map (reference only)."""
        v = self._goal_velocity()
        for i in range(self.n):
            v[i] = self._slide(i, v[i])
        return self._to_action(v)

    def _goal_velocity(self):
        d = self.goal - self.pos
        dist = np.hypot(*d.T)
        speed = np.minimum(6.0, 0.6 * dist)
        return d / np.maximum(dist, 1e-6)[:, None] * speed[:, None]

    def _slide(self, i, v):
        p = self.pos[i]
        g = self.goal[i] - p
        g /= max(np.linalg.norm(g), 1e-6)
        speed = np.linalg.norm(v)
        out = v.copy()
        dmin = np.inf
        for rx0, rx1, rz0, rz1 in self.rects:
            q = np.array([min(max(p[0], rx0), rx1), min(max(p[1], rz0), rz1)])
            nrm = p - q
            d = np.linalg.norm(nrm)
            if d > 15.0:
                continue
            nrm = nrm / d if d > 1e-6 else -g
            dmin = min(dmin, d)
            wgt = float(np.clip((15.0 - d) / 10.0, 0, 1))
            toward = -float(out @ nrm)
            if toward > 0:
                t = np.array([-nrm[1], nrm[0]])
                if t @ g < 0:
                    t = -t
                out += wgt * toward * (nrm + t)
            if d < 4.0:
                out += 2.0 * (4.0 - d) * nrm
        x0, x1, z0, z1 = self.bounds                       # keep off the arena edge too
        for axis, lo, hi in ((0, x0, x1), (1, z0, z1)):
            if p[axis] - lo < 6:
                out[axis] += 2.0 * (6 - (p[axis] - lo))
            if hi - p[axis] < 6:
                out[axis] -= 2.0 * (6 - (hi - p[axis]))
        if np.isfinite(dmin):
            out *= float(np.clip(dmin / 10.0, 0.4, 1.0))
        nrm = np.linalg.norm(out)
        if nrm > speed > 1e-6:
            out *= speed / nrm
        return out

    def _to_action(self, v):
        c, s = np.cos(self.heading), np.sin(self.heading)
        fwd = v[:, 1] * c + v[:, 0] * s
        right = -v[:, 1] * s + v[:, 0] * c
        err = _wrap(np.arctan2(v[:, 0], v[:, 1]) - self.heading)
        yaw = np.where(np.hypot(*v.T) > 0.5, np.clip(2.0 * err, -ACTION_SCALE[2], ACTION_SCALE[2]), 0.0)
        return np.clip(np.column_stack([fwd, right, yaw]) / ACTION_SCALE, -1, 1)

    # ------------------------------------------------------------- internals
    def _collided(self):
        x0, x1, z0, z1 = self.bounds
        p, r = self.pos, self.radius
        out = (p[:, 0] < x0 + r) | (p[:, 0] > x1 - r) | (p[:, 1] < z0 + r) | (p[:, 1] > z1 - r)
        if len(self.rects):
            R = self.rects
            dx = np.maximum(np.maximum(R[None, :, 0] - p[:, None, 0], 0), p[:, None, 0] - R[None, :, 1])
            dz = np.maximum(np.maximum(R[None, :, 2] - p[:, None, 1], 0), p[:, None, 1] - R[None, :, 3])
            out |= (np.hypot(dx, dz) < r).any(1)
        return out

    def _rays(self):
        """Nearness along each ommatidium's ray: towers and the arena edge."""
        ang = self.heading[:, None] + self.ray_offsets[None]          # (n, R)
        dx, dz = np.sin(ang), np.cos(ang)
        dx = np.where(np.abs(dx) < 1e-9, 1e-9, dx)
        dz = np.where(np.abs(dz) < 1e-9, 1e-9, dz)
        px, pz = self.pos[:, 0:1], self.pos[:, 1:2]
        x0, x1, z0, z1 = self.bounds
        tw = np.minimum(np.where(dx > 0, (x1 - px) / dx, (x0 - px) / dx),
                        np.where(dz > 0, (z1 - pz) / dz, (z0 - pz) / dz))
        d = np.minimum(tw, self.eye_range)
        if len(self.rects):
            R = self.rects
            tx1 = (R[None, None, :, 0] - px[..., None]) / dx[..., None]
            tx2 = (R[None, None, :, 1] - px[..., None]) / dx[..., None]
            tz1 = (R[None, None, :, 2] - pz[..., None]) / dz[..., None]
            tz2 = (R[None, None, :, 3] - pz[..., None]) / dz[..., None]
            tmin = np.maximum(np.minimum(tx1, tx2), np.minimum(tz1, tz2))
            tmax = np.minimum(np.maximum(tx1, tx2), np.maximum(tz1, tz2))
            hit = (tmax >= np.maximum(tmin, 0))
            tb = np.where(hit, np.maximum(tmin, 0), np.inf).min(2)
            d = np.minimum(d, tb)
        return np.clip(1.0 - d / self.eye_range, 0.0, 1.0)

    def _cover(self, i):
        x0, _, z0, _ = self.bounds
        ci = int((self.pos[i, 1] - z0) / self.cell)
        cj = int((self.pos[i, 0] - x0) / self.cell)
        rows, cols = ci + self.stencil[0], cj + self.stencil[1]
        ok = (rows >= 0) & (rows < self.nz) & (cols >= 0) & (cols < self.nx)
        rows, cols = rows[ok], cols[ok]
        new = ~self.cov[i, rows, cols]
        self.cov[i, rows, cols] = True
        return int(new.sum())

    def covered_cells(self, i):
        """(rows, cols) of the footprint of drone i (for recording)."""
        x0, _, z0, _ = self.bounds
        ci = int((self.pos[i, 1] - z0) / self.cell)
        cj = int((self.pos[i, 0] - x0) / self.cell)
        rows, cols = ci + self.stencil[0], cj + self.stencil[1]
        ok = (rows >= 0) & (rows < self.nz) & (cols >= 0) & (cols < self.nx)
        return rows[ok], cols[ok]

    def _choose_goal(self, i):
        free = ~self.cov[i]
        if not free.any():
            self.cov[i] = self.blocked.copy()
            free = ~self.cov[i]
        dx, dz = self.cx - self.pos[i, 0], self.cz - self.pos[i, 1]
        d = np.hypot(dx, dz)
        ahead = (dx * math.sin(self.heading[i]) + dz * math.cos(self.heading[i])) / np.maximum(d, 1e-6)
        cost = np.where(free, d - 6.0 * ahead + (d < 4.0) * 50.0, np.inf)
        k, j = np.unravel_index(int(np.argmin(cost)), cost.shape)
        self.goal_cell[i] = (j, k)
        self.goal[i] = (self.cx[k, j], self.cz[k, j])
        self.goal_age[i] = 0
        self.prev_dist[i] = math.hypot(*(self.goal[i] - self.pos[i]))

    def _spawn(self, i):
        x0, x1, z0, z1 = self.bounds
        for _ in range(500):
            p = self.rng.uniform([x0 + 10, z0 + 10], [x1 - 10, z1 - 10])
            if len(self.rects):
                R = self.rects
                dx = np.maximum(np.maximum(R[:, 0] - p[0], 0), p[0] - R[:, 1])
                dz = np.maximum(np.maximum(R[:, 2] - p[1], 0), p[1] - R[:, 3])
                if np.hypot(dx, dz).min() < 8:
                    continue
            break
        self.pos[i] = p
        self.heading[i] = self.rng.uniform(-math.pi, math.pi)
        self.vel[i] = 0
        self.steps[i] = 0
        self.prev_action[i] = 0
        self.cov[i] = self.blocked.copy()
        self._cover(i)
        self._choose_goal(i)
