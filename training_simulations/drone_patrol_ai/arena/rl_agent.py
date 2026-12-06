"""Plain reinforcement-learning baseline: a generic MLP, no fly-brain structure.

Same observations, same action space and the same PPO code (``flybrain.train.train_ppo``)
as the fly brain, so the only difference is the architecture (and no imitation:
it learns from reward alone). Features are fixed, like the fly brain's during PPO:

  velocities, goal direction relative to heading, goal distance, altitude error,
  altitude, previous action, a 6x8 average-pooled camera image and its frame difference
  (a crude motion cue).
"""
from __future__ import annotations

import math

import torch
import torch.nn as nn
import torch.nn.functional as F

ACTION_SCALE = torch.tensor([10.0, 6.0, 2.5, math.radians(60)])
POOL = (6, 8)


class MLPAgent(nn.Module):
    kind = "mlp"

    def __init__(self, hidden: int = 64, frame_dt: float = 0.05):
        super().__init__()
        self.frame_dt = frame_dt
        n_pix = POOL[0] * POOL[1]
        self.feature_dim = 4 + 2 + 1 + 1 + 1 + 4 + 2 * n_pix
        self.dn = nn.Sequential(nn.Linear(self.feature_dim, hidden), nn.Tanh(),
                                nn.Linear(hidden, hidden), nn.Tanh(), nn.Linear(hidden, 4))
        with torch.no_grad():                    # start near "hover": small initial actions
            self.dn[-1].weight.mul_(0.01)
            self.dn[-1].bias.zero_()
        self.log_std = nn.Parameter(torch.full((4,), -0.7))

    # --- interface shared with FlyBrain (used by flybrain.train) ---------------
    def policy_parameters(self):
        return [*self.dn.parameters(), self.log_std]

    def initial_state(self, batch: int, heading: torch.Tensor | None = None) -> dict:
        h = torch.zeros(batch) if heading is None else heading.float().clone()
        return {"heading": h, "prev_img": torch.full((batch, POOL[0] * POOL[1]), -1.0)}

    @staticmethod
    def reset_where(state: dict, fresh: dict, mask: torch.Tensor) -> dict:
        return {k: torch.where(mask.view(-1, *([1] * (v.dim() - 1))), fresh[k], v) for k, v in state.items()}

    @staticmethod
    def detach_state(state: dict) -> dict:
        return {k: v.detach() for k, v in state.items()}

    def perceive(self, obs: dict, state: dict):
        img = obs["image"].float()[:, None] / 255.0
        pooled = F.adaptive_avg_pool2d(img, POOL).flatten(1)
        pooled = (pooled - pooled.mean(1, keepdim=True)) / (pooled.std(1, keepdim=True) + 1e-3)
        prev = torch.where(state["prev_img"][:, :1] < -0.5, pooled, state["prev_img"])
        vel = obs["vel"]
        # heading: compass when valid, otherwise integrate the gyro
        heading = state["heading"] + vel[:, 3] * self.frame_dt
        valid = obs["compass_valid"] > 0.5
        heading = torch.where(valid, obs["compass"], heading)
        rel = obs["goal_dir"] - heading
        feats = torch.cat([
            vel / ACTION_SCALE,
            torch.sin(rel)[:, None], torch.cos(rel)[:, None],
            torch.tanh(obs["goal_dist"] / 20.0)[:, None],
            torch.tanh((obs["alt_target"] - obs["alt"]) / 5.0)[:, None],
            torch.tanh(obs["alt"] / 20.0)[:, None],
            obs["prev_action"],
            pooled, pooled - prev,
        ], dim=1)
        return {"heading": heading, "prev_img": pooled}, feats, torch.zeros(len(feats), 4)

    def policy(self, feats: torch.Tensor) -> torch.distributions.Normal:
        mean = torch.tanh(self.dn(feats))
        return torch.distributions.Normal(mean, torch.exp(self.log_std).expand_as(mean))

    def act(self, feats: torch.Tensor, deterministic: bool = True) -> torch.Tensor:
        d = self.policy(feats)
        return (d.mean if deterministic else d.sample()).clamp(-1, 1)

    def parameter_count(self) -> int:
        return sum(p.numel() for p in self.parameters())


def save_agent(agent: MLPAgent, path: str, **extra) -> None:
    torch.save({"kind": "mlp", "state_dict": agent.state_dict(), **extra}, path)


def load_agent(path: str) -> MLPAgent:
    ck = torch.load(path, weights_only=False)
    a = MLPAgent()
    a.load_state_dict(ck["state_dict"])
    return a
