"""Pilots for the 2D arena and a compact PPO trainer (everything trained from scratch).

* ``PlainRL``     generic MLP (2 x 64) on every sensor: goal, self-motion, front eye.
* ``FlyBrain2D``  fly-inspired structure, small:
      front eye (1D compound eye) -> LPLC2-like looming sectors   (fixed pooling, no weights)
      goal from the planner       -> central complex steering     (PFL3 turn = sin, PFL2 drive = cos)
      self-motion (halteres / optic flow), previous command
      all of the above            -> descending neurons (32 units) -> forward, sideways, turn
  ``eyes=False`` removes the front eye (the regular fly brain, which only sees the ground below).

The connectome optic lobe from ``flybrain/`` needs camera images; in this 2D world the eye
measures nearness directly, so the fly brain here keeps the fly's circuit layout (sectors,
central complex, descending neurons) rather than the connectome itself.
"""
from __future__ import annotations

import copy
import time

import numpy as np
import torch
import torch.nn as nn

N_SECTORS = 8


def obs_tensor(obs: dict) -> dict:
    return {k: torch.as_tensor(v, dtype=torch.float32) for k, v in obs.items()}


class Pilot(nn.Module):
    kind = "pilot"

    def features(self, o: dict) -> torch.Tensor:
        raise NotImplementedError

    def critic_input(self, o: dict) -> torch.Tensor:
        return torch.cat([o["goal"], o["vel"], o["prev"], o["near"], o["loom"]], 1)

    def dist(self, o: dict) -> torch.distributions.Normal:
        mean = torch.tanh(self.actor(self.features(o)))
        return torch.distributions.Normal(mean, torch.exp(self.log_std).expand_as(mean))

    def act(self, o: dict, deterministic: bool = True) -> torch.Tensor:
        d = self.dist(o)
        return (d.mean if deterministic else d.sample()).clamp(-1, 1)

    def n_params(self) -> int:
        return sum(p.numel() for p in self.actor.parameters()) + self.log_std.numel()


class PlainRL(Pilot):
    kind = "plain_rl"

    def __init__(self, n_rays: int = 32, hidden: int = 64):
        super().__init__()
        d = 3 + 3 + 3 + 2 * n_rays
        self.actor = nn.Sequential(nn.Linear(d, hidden), nn.Tanh(), nn.Linear(hidden, hidden), nn.Tanh(),
                                   nn.Linear(hidden, 3))
        self.log_std = nn.Parameter(torch.full((3,), -0.5))
        with torch.no_grad():
            self.actor[-1].weight.mul_(0.01)
            self.actor[-1].bias.zero_()

    def features(self, o):
        return torch.cat([o["goal"], o["vel"], o["prev"], o["near"], o["loom"]], 1)


class FlyBrain2D(Pilot):
    kind = "fly2d"

    def __init__(self, n_rays: int = 32, eyes: bool = True, hidden: int = 32):
        super().__init__()
        self.eyes = eyes
        w = np.zeros((N_SECTORS, n_rays), np.float32)       # LPLC2-like sectors over the front eye
        for k in range(n_rays):
            w[min(k * N_SECTORS // n_rays, N_SECTORS - 1), k] = 1.0
        self.register_buffer("sector_w", torch.tensor(w / w.sum(1, keepdims=True)))
        d = 3 + 3 + 3 + (3 * N_SECTORS if eyes else 0)
        self.actor = nn.Sequential(nn.Linear(d, hidden), nn.Tanh(), nn.Linear(hidden, 3))
        self.log_std = nn.Parameter(torch.full((3,), -0.5))
        with torch.no_grad():
            self.actor[-1].weight.mul_(0.01)
            self.actor[-1].bias.zero_()

    def features(self, o):
        g = o["goal"]
        cx = torch.stack([g[:, 0], g[:, 1], g[:, 2]], 1)     # PFL3 turn (sin), PFL2 drive (cos), distance
        parts = [cx, o["vel"], o["prev"]]
        if self.eyes:
            near, loom = o["near"], o["loom"]
            mean_near = near @ self.sector_w.T
            max_near = torch.stack([near[:, self.sector_w[k] > 0].max(1).values for k in range(N_SECTORS)], 1)
            looming = loom.clamp(min=0) @ self.sector_w.T * 5.0  # only approaching things excite LPLC2
            parts += [mean_near, max_near, looming]
        return torch.cat(parts, 1)


# ---------------------------------------------------------------------- PPO
class Critic(nn.Module):
    def __init__(self, d: int, hidden: int = 128):
        super().__init__()
        self.net = nn.Sequential(nn.Linear(d, hidden), nn.Tanh(), nn.Linear(hidden, hidden), nn.Tanh(),
                                 nn.Linear(hidden, 1))

    def forward(self, x):
        return self.net(x).squeeze(-1)


def train_ppo(world, pilot: Pilot, iters: int, horizon: int = 128, epochs: int = 4, minibatch: int = 1024,
              lr: float = 3e-4, gamma: float = 0.99, lam: float = 0.95, clip: float = 0.2,
              ent_coef: float = 0.002, snapshot_at=(), on_snapshot=None, log=print, name: str = "") -> list:
    """PPO from scratch. ``on_snapshot(iteration, pilot)`` is called before training (iteration 0)
    and after every iteration listed in ``snapshot_at``."""
    obs = obs_tensor(world.reset())
    critic = Critic(pilot.critic_input(obs).shape[1])
    opt = torch.optim.Adam([*pilot.parameters(), *critic.parameters()], lr=lr)
    hist = []
    if on_snapshot and 0 in snapshot_at:
        on_snapshot(0, pilot)
    t0 = time.time()
    for it in range(1, iters + 1):
        O, A, LP, V, R, D = [], [], [], [], [], []
        crashes = cells = 0
        for _ in range(horizon):
            with torch.no_grad():
                d = pilot.dist(obs)
                a = d.sample()
                O.append(obs)
                A.append(a)
                LP.append(d.log_prob(a).sum(-1))
                V.append(critic(pilot.critic_input(obs)))
            nobs, r, done, info = world.step(a.clamp(-1, 1).numpy())
            R.append(torch.as_tensor(r, dtype=torch.float32))
            D.append(torch.as_tensor(done, dtype=torch.float32))
            crashes += int(info["crashed"].sum())
            cells += int(info["new_cells"].sum())
            obs = obs_tensor(nobs)
        with torch.no_grad():
            v_last = critic(pilot.critic_input(obs))
        adv = torch.zeros(horizon, world.n)
        gae = torch.zeros(world.n)
        for t in reversed(range(horizon)):
            nv = v_last if t == horizon - 1 else V[t + 1]
            delta = R[t] + gamma * nv * (1 - D[t]) - V[t]
            gae = delta + gamma * lam * (1 - D[t]) * gae
            adv[t] = gae
        ret = (adv + torch.stack(V)).flatten()
        Ob = {k: torch.cat([o[k] for o in O]) for k in O[0]}
        Ab, LPb, ADV = torch.cat(A), torch.cat(LP), adv.flatten()
        ADV = (ADV - ADV.mean()) / (ADV.std() + 1e-8)
        N = len(Ab)
        for _ in range(epochs):
            perm = torch.randperm(N)
            for b in range(0, N, minibatch):
                i = perm[b:b + minibatch]
                ob = {k: v[i] for k, v in Ob.items()}
                d = pilot.dist(ob)
                ratio = torch.exp(d.log_prob(Ab[i]).sum(-1) - LPb[i])
                pg = -torch.min(ratio * ADV[i], ratio.clamp(1 - clip, 1 + clip) * ADV[i]).mean()
                vl = ((critic(pilot.critic_input(ob)) - ret[i]) ** 2).mean()
                loss = pg + 0.5 * vl - ent_coef * d.entropy().sum(-1).mean()
                opt.zero_grad()
                loss.backward()
                nn.utils.clip_grad_norm_([*pilot.parameters(), *critic.parameters()], 0.5)
                opt.step()
        minutes = horizon * world.dt * world.n / 60
        h = {"iter": it, "reward_per_step": float(torch.stack(R).mean()), "crashes_per_min": crashes / minutes,
             "area_m2_per_min": cells * world.cell ** 2 / minutes}
        hist.append(h)
        if it % max(1, iters // 10) == 0 or it == iters:
            log(f"[{name}] iter {it}/{iters} reward/step {h['reward_per_step']:+.3f} "
                f"crashes/min {h['crashes_per_min']:.2f} new ground {h['area_m2_per_min']:.0f} m²/min "
                f"({time.time() - t0:.0f}s)")
        if on_snapshot and it in snapshot_at:
            on_snapshot(it, pilot)
    return hist


def snapshot(pilot: Pilot) -> Pilot:
    p = copy.deepcopy(pilot)
    p.eval()
    return p
