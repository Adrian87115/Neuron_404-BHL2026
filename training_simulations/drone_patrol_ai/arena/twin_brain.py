"""Two-eyed fly brain: the bottom eye of ``FlyBrain`` plus a FRONT eye for collision avoidance.

    bottom camera -> retina -> optic lobe -> lobula plate (ego-motion)  ┐
    front camera  -> retina -> optic lobe -> front lobula plate         ├─> descending neurons
                                          -> looming sectors -> danger  │   (policy)
    gyro, compass, goal (planner)         -> central complex            ┘

* The front eye **shares the connectome weights** with the bottom eye (same optic lobe
  module, separate neuron state), as both eyes of a fly share one wiring diagram. So the
  front eye adds only a front lobula plate (~1k parameters) and a 3-number danger read-out.
* **Looming sectors** (LPLC2 / LC-like): T4/T5 motion and luminance statistics pooled over
  left / centre / right x upper / lower parts of the front view.
* **Danger read-out**: closeness of the nearest tower in the left / centre / right part of
  the view, fitted in closed form (ridge regression, seconds) from simulator labels
  (``ExploreEnv.danger``, which uses the map). At flight time the brain only uses its cameras.
"""
from __future__ import annotations

import os
import sys

import numpy as np
import torch
import torch.nn as nn

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from flybrain.brain import BrainConfig, FlyBrain  # noqa: E402
from flybrain.hexlattice import PhotoreceptorAdaptation, hex_to_xy  # noqa: E402
from flybrain.optic_lobe import MOTION_TYPES  # noqa: E402
from flybrain.regions import LobulaPlate  # noqa: E402

N_SECTORS = 6                                   # 3 horizontal x 2 vertical
FRONT_RAW = N_SECTORS * 8 + N_SECTORS * 2       # motion per direction + luminance mean/std


class TwinEyeFlyBrain(FlyBrain):
    kind = "twin"

    def __init__(self, cfg: BrainConfig | None = None):
        super().__init__(cfg)
        cfg = self.cfg
        self.front_adaptation = PhotoreceptorAdaptation(cfg.contrast, dt=cfg.frame_dt)
        self.front_lp = LobulaPlate(self.retina.u, self.retina.v, cfg.lptc_units, dt=cfg.frame_dt, seed=1)
        x, y = hex_to_xy(self.retina.u, self.retina.v)
        span = max(np.abs(x).max(), 1e-6)
        col = np.digitize(x / span, [-1 / 3, 1 / 3])        # 0 left, 1 centre, 2 right
        row = (y < 0).astype(int)                            # 0 upper (far), 1 lower (near)
        w = np.zeros((N_SECTORS, len(x)), np.float32)
        for k in range(len(x)):
            w[row[k] * 3 + col[k], k] = 1.0
        w /= np.maximum(w.sum(1, keepdims=True), 1)
        self.register_buffer("sector_w", torch.tensor(w))
        self.register_buffer("front_mu", torch.zeros(FRONT_RAW))
        self.register_buffer("front_sd", torch.ones(FRONT_RAW))
        self.danger_head = nn.Linear(FRONT_RAW, 3)
        nn.init.zeros_(self.danger_head.weight)
        nn.init.zeros_(self.danger_head.bias)
        self.feature_dim = self.feature_dim + 3 + cfg.lptc_units
        self.dn = nn.Sequential(nn.Linear(self.feature_dim, cfg.dn_hidden), nn.Tanh(),
                                nn.Linear(cfg.dn_hidden, 4))

    def initial_state(self, batch: int, heading: torch.Tensor | None = None) -> dict:
        st = super().initial_state(batch, heading)
        dev = self.action_scale.device
        st.update(fV=self.optic_lobe.initial_state(batch).detach(),
                  fadapt=torch.full((batch, self.retina.n_columns), -1.0, device=dev),
                  flptc=self.front_lp.initial_state(batch, dev))
        return st

    def front_raw(self, motion: torch.Tensor, lum: torch.Tensor) -> torch.Tensor:
        """Looming sectors: (B, 8, C) motion + (B, C) luminance -> (B, FRONT_RAW)."""
        m = torch.einsum("bdc,sc->bds", motion * 30.0, self.sector_w).flatten(1)
        mean = lum @ self.sector_w.T
        std = (lum ** 2 @ self.sector_w.T - mean ** 2).clamp(min=0).sqrt()
        return torch.cat([m, mean, std], 1)

    def see_front(self, image: torch.Tensor, state: dict):
        lum = self.retina(image)
        adapt = torch.where(state["fadapt"] < 0, lum, state["fadapt"])
        pr, adapt = self.front_adaptation(lum, adapt)
        W = self.optic_lobe.weight_matrix()
        V = state["fV"]
        for _ in range(self.cfg.substeps):
            V = self.optic_lobe.step(V, pr, W)
        motion = self.optic_lobe.read(V, MOTION_TYPES)
        flptc_state, flptc = self.front_lp(motion, state["flptc"])
        raw = self.front_raw(motion, lum)
        return {**state, "fV": V, "fadapt": adapt, "flptc": flptc_state}, flptc, raw

    def danger(self, raw: torch.Tensor) -> torch.Tensor:
        return self.danger_head((raw - self.front_mu) / self.front_sd).clamp(-0.2, 1.2)

    def perceive(self, obs: dict, state: dict):
        state, feats, ego = super().perceive(obs, state)
        state, flptc, raw = self.see_front(obs["image_front"], state)
        feats = torch.cat([feats, self.danger(raw), flptc], 1)
        return state, feats, ego

    def parameter_report(self) -> dict:
        rep = super().parameter_report()
        count = lambda m: sum(p.numel() for p in m.parameters())  # noqa: E731
        rep["front_lobula_plate"] = count(self.front_lp)
        rep["danger_readout"] = count(self.danger_head)
        rep["total"] = count(self)
        return rep


# ------------------------------------------------------------------ fitting
@torch.no_grad()
def fit_danger(brain: TwinEyeFlyBrain, env, n: int = 3000, seed: int = 0, ridge: float = 5e-2, log=print) -> dict:
    """Fly the teacher with exploration noise, collect front looming features and the map-based
    danger labels, fit the read-out in closed form. Returns R^2 per sector on held-out data."""
    from flybrain.train import fresh_state, handle_resets, to_torch
    rng = np.random.default_rng(seed)
    obs, info = env.reset()
    o = to_torch(obs)
    st = fresh_state(brain, o)
    since = np.zeros(env.n)
    ou = np.zeros((env.n, 4))
    X, Y = [], []
    while sum(len(x) for x in X) < n:
        st, _, raw = brain.see_front(o["image_front"], st)
        keep = since >= 6
        if keep.any():
            X.append(raw.numpy()[keep])
            Y.append(info["danger"][keep])
        ou += 0.1 * -ou + 0.3 * rng.normal(size=ou.shape)
        # mostly the plain controller (which flies close to towers -> informative labels)
        base = np.where(rng.random((env.n, 1)) < 0.5, info["plain_action"], info["avoid_action"])
        obs, _, _, info = env.step(np.clip(base + 0.5 * ou, -1, 1))
        o = to_torch(obs)
        since = np.where(info["reset"], 0, since + 1)
        st = handle_resets(brain, st, o, info["reset"])
    X, Y = np.concatenate(X), np.concatenate(Y)
    perm = rng.permutation(len(X))                  # random 80 / 20 split (frames are correlated in time)
    X, Y = X[perm], Y[perm]
    k = int(0.8 * len(X))
    mu, sd = X[:k].mean(0), X[:k].std(0) + 1e-6
    A = (X - mu) / sd
    Atr, Ytr = A[:k], Y[:k]
    ym = Ytr.mean(0)
    W = np.linalg.solve(Atr.T @ Atr + ridge * k * np.eye(A.shape[1]), Atr.T @ (Ytr - ym))
    pred = A[k:] @ W + ym
    r2 = 1 - ((pred - Y[k:]) ** 2).mean(0) / (Y[k:].var(0) + 1e-9)
    brain.front_mu.copy_(torch.tensor(mu, dtype=torch.float32))
    brain.front_sd.copy_(torch.tensor(sd, dtype=torch.float32))
    brain.danger_head.weight.copy_(torch.tensor(W.T, dtype=torch.float32))
    brain.danger_head.bias.copy_(torch.tensor(ym, dtype=torch.float32))
    log(f"[front eye] danger read-out fitted on {k} frames; held-out R^2 left/centre/right "
        f"{np.array2string(r2, precision=2)} (label mean {np.array2string(Y.mean(0), precision=2)})")
    return {"r2_heldout": r2.tolist(), "samples": len(X)}


# --------------------------------------------------------------- save / load
def twin_from_checkpoint(path: str) -> TwinEyeFlyBrain:
    """New two-eyed brain with the trained vision / central complex of a one-eyed checkpoint
    (the descending neurons have a wider input and start fresh)."""
    ck = torch.load(path, weights_only=False)
    brain = TwinEyeFlyBrain(BrainConfig(**ck["cfg"]))
    own = brain.state_dict()
    keep = {k: v for k, v in ck["state_dict"].items()
            if k in own and own[k].shape == v.shape and not k.startswith("dn.")}
    brain.load_state_dict(keep, strict=False)
    return brain


def save_twin(brain: TwinEyeFlyBrain, path: str, **extra) -> None:
    params = {k: v.detach().clone() for k, v in brain.named_parameters()}
    for k in ("front_mu", "front_sd"):
        params[k] = getattr(brain, k).clone()
    torch.save({"kind": "twin", "cfg": brain.cfg.__dict__, "state_dict": params, **extra}, path)


def load_twin(path: str) -> TwinEyeFlyBrain:
    ck = torch.load(path, weights_only=False)
    brain = TwinEyeFlyBrain(BrainConfig(**ck["cfg"]))
    brain.load_state_dict(ck["state_dict"], strict=False)
    return brain
