"""Staged training of the fly-brain controller.

Why staged instead of end-to-end RL from pixels: RL from pixels needs tens of
millions of frames. Here every stage uses the cheapest signal that works:

  0. vision-synthetic  SUPERVISED on synthetic moving textures rendered straight
               onto the eye lattice (no simulator, large decorrelated batches).
  1. vision    SUPERVISED. Optic lobe + lobula plate learn ego-motion from
               simulator ground truth (free labels). ~450 connectome
               parameters + ~1k lobula-plate parameters.
  2. imitate   IMITATION (behaviour cloning + DAgger). Descending neurons copy
               the classical patrol controller (privileged expert). Gets a
               working flier in minutes. Vision frozen.
  3. ppo       REINFORCEMENT LEARNING (PPO) fine-tunes only the descending
               neurons (~2.4k parameters) on the task reward: smoother, faster,
               and (in Unity) obstacle- and wind-aware beyond what the expert
               does. Asymmetric critic sees privileged simulator state.

Usage:
    python -m flybrain.train vision-synthetic --iters 400 --out checkpoints/vision_synthetic.pt
    python -m flybrain.train vision  --init checkpoints/vision_synthetic.pt --out checkpoints/vision.pt
    python -m flybrain.train imitate --init checkpoints/vision.pt --out checkpoints/imitate.pt
    python -m flybrain.train ppo     --init checkpoints/imitate.pt --out checkpoints/ppo.pt
    python -m flybrain.train evaluate --init checkpoints/ppo.pt
    python -m flybrain.train watch    --init checkpoints/ppo.pt --env unity   # just fly
  add  --env unity  to train in the Unity scene (Musca_BHL2026): press Play in the
  Editor when asked, or pass  --unity-exe path/to/MuscaTraining.x86_64  for a build.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import time

import numpy as np
import torch

from .brain import BrainConfig, Critic, FlyBrain
from .optic_lobe import MOTION_TYPES
from .envs import PRIVILEGED_DIM, make_env

EGO_SCALE = torch.tensor([0.3, 0.2, 0.08, 0.5])  # typical magnitude of each ego-motion target


# ------------------------------------------------------------------ helpers
def to_torch(obs: dict) -> dict:
    return {k: torch.as_tensor(v, dtype=torch.float32) for k, v in obs.items()}


def fresh_state(brain: FlyBrain, o: dict) -> dict:
    heading = o["compass"] * o["compass_valid"]
    return brain.initial_state(o["image"].shape[0], heading)


def handle_resets(brain: FlyBrain, state: dict, o: dict, reset: np.ndarray) -> dict:
    if reset.any():
        state = FlyBrain.reset_where(state, fresh_state(brain, o), torch.as_tensor(reset))
    return state


def save(brain: FlyBrain, path: str, **extra) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    # only learned parameters: the connectome wiring (buffers) is rebuilt from the JSON
    params = {k: v.detach().clone() for k, v in brain.named_parameters()}
    torch.save({"cfg": brain.cfg.__dict__, "state_dict": params, **extra}, path)


def load(path: str) -> tuple[FlyBrain, dict]:
    ck = torch.load(path, weights_only=False)
    brain = FlyBrain(BrainConfig(**ck["cfg"]))
    brain.load_state_dict(ck["state_dict"], strict=False)
    return brain, ck


def r2(pred: np.ndarray, true: np.ndarray) -> np.ndarray:
    return 1 - ((pred - true) ** 2).mean(0) / (true.var(0) + 1e-9)


def vision_optimizer(brain: FlyBrain, lr: float) -> torch.optim.Optimizer:
    """Read-out learns fast; the connectome parameters move gently (lr / 10) so the
    biologically initialised motion detectors are refined rather than scrambled."""
    return torch.optim.Adam([
        {"params": list(brain.optic_lobe.parameters()), "lr": lr / 10},
        {"params": [*brain.lobula_plate.parameters(), *brain.ego_head.parameters()], "lr": lr},
    ])


# ------------------------------------------- closed-form read-out warm start
def pooled_motion(brain: FlyBrain, state: dict) -> torch.Tensor:
    """The lobula plate's input exactly as it sees it: (B, 8 directions * regions)."""
    lp = brain.lobula_plate
    m = brain.optic_lobe.read(state["V"], MOTION_TYPES)
    m = (m - m.mean(dim=(1, 2), keepdim=True)) * torch.exp(lp.log_gain)
    return torch.einsum("bdc,rc->bdr", m, lp.phi).flatten(1)


@torch.no_grad()
def fit_readout_least_squares(brain: FlyBrain, X: np.ndarray, Y: np.ndarray, ridge: float = 1e-2,
                              unit_std: float = 0.3) -> np.ndarray:
    """Write the ridge-regression solution of ego-motion from pooled T4/T5 activity
    into lobula-plate units 0-3 and the read-out (other units start silent).
    Gradient training then refines a good solution instead of searching from random.
    Returns the in-sample R^2."""
    lp, head = brain.lobula_plate, brain.ego_head
    scale = EGO_SCALE.numpy()
    mu, sd = X.mean(0), X.std(0) + 1e-6
    A = (X - mu) / sd
    Yn = Y / scale
    W = np.linalg.solve(A.T @ A + ridge * len(A) * np.eye(A.shape[1]), A.T @ (Yn - Yn.mean(0)))
    pred = A @ W
    s = unit_std / (pred.std(0) + 1e-6)  # keep each unit in the linear range of tanh
    n_dir, n_reg = lp.coef.shape[1], lp.coef.shape[2]
    lp.coef.zero_()
    lp.bias.zero_()
    head.weight.zero_()
    for k in range(4):
        w = W[:, k] / sd * s[k]
        lp.coef[k] = torch.tensor(w.reshape(n_dir, n_reg), dtype=torch.float32)
        lp.bias[k] = float(-(mu / sd * W[:, k]).sum() * s[k])
        head.weight[k, k] = float(scale[k] / s[k])
    head.bias.copy_(torch.tensor(Yn.mean(0) * scale, dtype=torch.float32))
    lp.coef[4:].normal_(0, 0.01)
    return 1 - ((pred - (Yn - Yn.mean(0))) ** 2).mean(0) / Yn.var(0)


@torch.no_grad()
def collect_motion_dataset(brain: FlyBrain, source, n: int = 3000, seed: int = 0):
    """Pooled T4/T5 activity + ego-motion targets from an env or from FlowStimulus."""
    X, Y = [], []
    if hasattr(source, "sample"):  # synthetic stimulus generator
        gen = torch.Generator().manual_seed(seed)
        while sum(len(x) for x in X) < n:
            lum, tgt = source.sample(64, 20, brain.cfg.frame_dt, gen)
            st = brain.initial_state(64)
            for t in range(20):
                st, _, _ = brain.see(lum[t], st)
                if t >= 8:
                    X.append(pooled_motion(brain, st).numpy())
                    Y.append(tgt[t].numpy())
        return np.concatenate(X), np.concatenate(Y)
    env, rng = source, np.random.default_rng(seed)
    obs, info = env.reset()
    o = to_torch(obs)
    st, since, ou = fresh_state(brain, o), np.zeros(env.n), np.zeros((env.n, 4))
    while sum(len(x) for x in X) < n:
        target = info["ego_target"]
        st, _, _ = brain.perceive(o, st)
        keep = since >= 8
        if keep.any():
            X.append(pooled_motion(brain, st).numpy()[keep])
            Y.append(target[keep])
        ou += 0.1 * -ou + 0.35 * rng.normal(size=ou.shape)
        obs, _, _, info = env.step(np.clip(info["expert_action"] + 0.6 * ou, -1, 1))
        o = to_torch(obs)
        since = np.where(info["reset"], 0, since + 1)
        st = handle_resets(brain, st, o, info["reset"])
    return np.concatenate(X), np.concatenate(Y)


# ------------------------------------------------- 0. synthetic optic flow
def pretrain_vision_synthetic(brain: FlyBrain, iters: int, batch: int = 32, steps: int = 20,
                              warmup: int = 8, lr: float = 3e-3, seed: int = 0, lsq_init: bool = True,
                              log=print) -> dict:
    """Ego-motion regression on synthetic moving textures (no simulator needed).

    Cheap, decorrelated, perfectly labelled: this is where the connectome's T4/T5
    cells become direction selective. Then fine-tune on simulator/Unity images.
    """
    from .stimuli import FlowStimulus

    stim = FlowStimulus(brain.retina.xy, brain.rad_per_lattice_unit)
    if lsq_init:
        X, Y = collect_motion_dataset(brain, stim, seed=seed + 1000)
        log(f"[vision-synthetic] least-squares read-out init, in-sample R^2 "
            f"{np.array2string(fit_readout_least_squares(brain, X, Y), precision=2)}")
    gen = torch.Generator().manual_seed(seed)
    opt = vision_optimizer(brain, lr)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, iters)
    hist, preds, trues = [], [], []
    t0 = time.time()
    for it in range(iters):
        lum, tgt = stim.sample(batch, steps, brain.cfg.frame_dt, gen)
        state = brain.initial_state(batch)
        out = []
        for t in range(steps):
            state, _, ego = brain.see(lum[t], state)
            out.append(ego)
        pred = torch.stack(out[warmup:])
        target = tgt[warmup:]
        loss = (((pred - target) / EGO_SCALE) ** 2).mean()
        opt.zero_grad()
        loss.backward()
        torch.nn.utils.clip_grad_norm_(brain.vision_parameters(), 1.0)
        opt.step()
        sched.step()
        preds.append(pred.detach().reshape(-1, 4).numpy())
        trues.append(target.reshape(-1, 4).numpy())
        if (it + 1) % max(1, iters // 10) == 0 or it == iters - 1:
            score = r2(np.concatenate(preds[-20:]), np.concatenate(trues[-20:]))
            hist.append({"iter": it + 1, "loss": loss.item(), "r2": score.round(3).tolist()})
            log(f"[vision-synthetic] iter {it + 1}/{iters} loss {loss.item():.3f}  R^2 fwd/right/up/yaw "
                f"{np.array2string(score, precision=2)}  ({time.time() - t0:.0f}s)")
    return {"history": hist}


# ------------------------------------------------------------ 1. vision
def train_vision(env, brain: FlyBrain, iters: int, chunk: int = 12, warmup: int = 6,
                 lr: float = 1e-3, noise: float = 0.6, seed: int = 0, lsq_init: bool = True,
                 log=print) -> dict:
    """Truncated BPTT on ego-motion regression while flying an exploratory policy."""
    rng = np.random.default_rng(seed)
    if lsq_init:
        X, Y = collect_motion_dataset(brain, env, seed=seed + 1000)
        log(f"[vision] least-squares read-out init on env images, in-sample R^2 "
            f"{np.array2string(fit_readout_least_squares(brain, X, Y), precision=2)}")
    opt = vision_optimizer(brain, lr)
    obs, info = env.reset()
    o = to_torch(obs)
    state = fresh_state(brain, o)
    since_reset = np.zeros(env.n)
    ou = np.zeros((env.n, 4))
    preds, trues = [], []
    hist = []
    t0 = time.time()
    for it in range(iters):
        state = FlyBrain.detach_state(state)
        loss_terms = []
        for _ in range(chunk):
            target = torch.as_tensor(info["ego_target"], dtype=torch.float32)
            state, _, ego = brain.perceive(o, state)
            mask = torch.as_tensor(since_reset >= warmup, dtype=torch.float32)[:, None]
            loss_terms.append((((ego - target) / EGO_SCALE) ** 2 * mask).sum() / (mask.sum() * 4 + 1e-6))
            if mask.any():
                m = mask[:, 0].bool()
                preds.append(ego[m].detach().numpy())
                trues.append(target[m].numpy())
            # exploration: expert + Ornstein-Uhlenbeck noise (strafe, climb, yaw too)
            ou += 0.1 * -ou + 0.35 * rng.normal(size=ou.shape)
            action = np.clip(info["expert_action"] + noise * ou, -1, 1)
            obs, _, _, info = env.step(action)
            o = to_torch(obs)
            since_reset = np.where(info["reset"], 0, since_reset + 1)
            state = handle_resets(brain, state, o, info["reset"])
        loss = torch.stack(loss_terms).mean()
        opt.zero_grad()
        loss.backward()
        torch.nn.utils.clip_grad_norm_(brain.vision_parameters(), 1.0)
        opt.step()
        if (it + 1) % max(1, iters // 10) == 0 or it == iters - 1:
            p, t = np.concatenate(preds[-400:]), np.concatenate(trues[-400:])
            score = r2(p, t)
            hist.append({"iter": it + 1, "loss": loss.item(), "r2": score.round(3).tolist()})
            log(f"[vision] iter {it + 1}/{iters} loss {loss.item():.3f}  R^2 fwd/right/up/yaw "
                f"{np.array2string(score, precision=2)}  ({time.time() - t0:.0f}s)")
    return {"history": hist}


# --------------------------------------------------------- 2. imitation
def train_imitation(env, brain: FlyBrain, iters: int, steps_per_iter: int = 100,
                    epochs: int = 30, lr: float = 3e-3, seed: int = 0, log=print) -> dict:
    """Behaviour cloning + DAgger: the drone increasingly flies itself, the expert labels."""
    rng = np.random.default_rng(seed)
    opt = torch.optim.Adam(brain.dn.parameters(), lr=lr)
    feats_buf, label_buf = [], []
    obs, info = env.reset()
    o = to_torch(obs)
    state = fresh_state(brain, o)
    hist = []
    for it in range(iters):
        beta = max(0.0, 1.0 - it / max(1, 0.5 * iters))  # P(expert flies)
        rew, wps, fails = 0.0, 0, 0
        for _ in range(steps_per_iter):
            with torch.no_grad():
                state, feats, _ = brain.perceive(o, state)
                own = brain.act(feats).numpy()
            feats_buf.append(feats.numpy())
            label_buf.append(info["expert_action"].copy())
            use_expert = rng.random(env.n) < beta
            action = np.where(use_expert[:, None], info["expert_action"], own)
            obs, reward, _, info = env.step(action)
            o = to_torch(obs)
            state = handle_resets(brain, state, o, info["reset"])
            rew += reward.mean()
            wps += int(info.get("waypoint_reached", np.zeros(1)).sum())
            fails += int(info.get("failed", np.zeros(1)).sum())
        X = torch.as_tensor(np.concatenate(feats_buf[-20000:]), dtype=torch.float32)
        Y = torch.as_tensor(np.concatenate(label_buf[-20000:]), dtype=torch.float32)
        for _ in range(epochs):
            perm = torch.randperm(len(X))
            for b in range(0, len(X), 512):
                idx = perm[b:b + 512]
                loss = ((torch.tanh(brain.dn(X[idx])) - Y[idx]) ** 2).mean()
                opt.zero_grad()
                loss.backward()
                opt.step()
        minutes = steps_per_iter * env.dt * env.n / 60 if hasattr(env, "dt") else float("nan")
        hist.append({"iter": it + 1, "beta": beta, "bc_loss": loss.item(),
                     "reward_per_step": rew / steps_per_iter, "waypoints_per_min": wps / minutes,
                     "failures": fails})
        log(f"[imitate] iter {it + 1}/{iters} beta {beta:.2f} bc_loss {loss.item():.4f} "
            f"reward/step {rew / steps_per_iter:+.3f} waypoints/min {wps / minutes:.2f} failures {fails}")
    return {"history": hist}


# --------------------------------------------------------------- 3. PPO
def train_ppo(env, brain: FlyBrain, iters: int, horizon: int = 128, epochs: int = 4,
              minibatch: int = 512, lr: float = 3e-4, gamma: float = 0.99, lam: float = 0.95,
              clip: float = 0.2, ent_coef: float = 0.0, log=print) -> dict:
    critic = Critic(brain.feature_dim, getattr(env, "privileged_dim", PRIVILEGED_DIM))
    opt = torch.optim.Adam([*brain.policy_parameters(), *critic.parameters()], lr=lr)
    obs, info = env.reset()
    o = to_torch(obs)
    state = fresh_state(brain, o)
    hist = []
    for it in range(iters):
        F, P, A, LP, V, R, D = [], [], [], [], [], [], []
        wps = fails = 0
        for _ in range(horizon):
            with torch.no_grad():
                state, feats, _ = brain.perceive(o, state)
                priv = torch.as_tensor(info["privileged"], dtype=torch.float32)
                dist = brain.policy(feats)
                a = dist.sample()
                F.append(feats); P.append(priv); A.append(a)
                LP.append(dist.log_prob(a).sum(-1)); V.append(critic(feats, priv))
            obs, reward, done, info = env.step(a.clamp(-1, 1).numpy())
            o = to_torch(obs)
            state = handle_resets(brain, state, o, info["reset"])
            R.append(torch.as_tensor(reward, dtype=torch.float32))
            D.append(torch.as_tensor(done, dtype=torch.float32))
            wps += int(info.get("waypoint_reached", np.zeros(1)).sum())
            fails += int(info.get("failed", np.zeros(1)).sum())
        with torch.no_grad():
            _, feats_last, _ = brain.perceive(o, FlyBrain.detach_state(state))
            v_last = critic(feats_last, torch.as_tensor(info["privileged"], dtype=torch.float32))
        # GAE
        adv = torch.zeros(horizon, env.n)
        gae = torch.zeros(env.n)
        for t in reversed(range(horizon)):
            nv = v_last if t == horizon - 1 else V[t + 1]
            delta = R[t] + gamma * nv * (1 - D[t]) - V[t]
            gae = delta + gamma * lam * (1 - D[t]) * gae
            adv[t] = gae
        ret = adv + torch.stack(V)
        Fb, Pb, Ab = torch.cat(F), torch.cat(P), torch.cat(A)
        LPb, ADV, RET = torch.cat(LP), adv.flatten(), ret.flatten()
        ADV = (ADV - ADV.mean()) / (ADV.std() + 1e-8)
        for _ in range(epochs):
            perm = torch.randperm(len(Fb))
            for b in range(0, len(Fb), minibatch):
                i = perm[b:b + minibatch]
                d = brain.policy(Fb[i])
                ratio = torch.exp(d.log_prob(Ab[i]).sum(-1) - LPb[i])
                pg = -torch.min(ratio * ADV[i], ratio.clamp(1 - clip, 1 + clip) * ADV[i]).mean()
                vloss = ((critic(Fb[i], Pb[i]) - RET[i]) ** 2).mean()
                loss = pg + 0.5 * vloss - ent_coef * d.entropy().sum(-1).mean()
                opt.zero_grad()
                loss.backward()
                torch.nn.utils.clip_grad_norm_([*brain.policy_parameters(), *critic.parameters()], 0.5)
                opt.step()
        minutes = horizon * env.dt * env.n / 60 if hasattr(env, "dt") else float("nan")
        rps = float(torch.stack(R).mean())
        hist.append({"iter": it + 1, "reward_per_step": rps, "waypoints_per_min": wps / minutes,
                     "failures": fails, "std": torch.exp(brain.log_std).tolist()})
        log(f"[ppo] iter {it + 1}/{iters} reward/step {rps:+.3f} waypoints/min {wps / minutes:.2f} "
            f"failures {fails} action-std {np.array2string(torch.exp(brain.log_std).detach().numpy(), precision=2)}")
    return {"history": hist, "critic": critic.state_dict()}


def watch(env, brain: FlyBrain, steps: int | None = None, log=print) -> dict:
    """Fly the brain deterministically (e.g. in the Unity scene, to look at it); Ctrl+C stops."""
    obs, info = env.reset()
    o = to_torch(obs)
    state = fresh_state(brain, o)
    t, rew, wps, fails, found, n_finds = 0, 0.0, 0, 0, 0, 0
    try:
        while steps is None or t < steps:
            with torch.no_grad():
                state, feats, _ = brain.perceive(o, state)
                action = brain.act(feats).numpy()
            obs, reward, _, info = env.step(action)
            o = to_torch(obs)
            state = handle_resets(brain, state, o, info["reset"])
            t += 1
            rew += reward.mean()
            wps += int(info.get("waypoint_reached", np.zeros(1)).sum())
            fails += int(info.get("failed", np.zeros(1)).sum())
            found += int(info.get("targets_found", np.zeros(1)).sum())
            for f in info.get("finds", []):
                n_finds += 1
                log(f"[watch] drone {f['agent']} found {f['object']}: "
                    + (f"hdjpeg {len(f['hdjpeg']) // 1024} KB, " if f["hdjpeg"] else "no hdjpeg attached, ")
                    + f"{len(f['renders'])} renders" + (f" -> {f['path']}" if f.get("path") else ""))
            if t % 200 == 0:
                why = getattr(env, "crashes", None)
                log(f"[watch] {t * env.dt:.0f} s: reward/step {rew / t:+.3f} waypoints {wps} "
                    f"failures {fails}" + (f" {why}" if why else "") + f" targets seen {found}")
    except KeyboardInterrupt:
        pass
    return {"steps": t, "reward_per_step": rew / max(t, 1), "waypoints": wps, "failures": fails,
            "targets_seen": found, "finds": n_finds}


# ----------------------------------------------------------- evaluation
def evaluate(env, brain: FlyBrain | None, steps: int = 600) -> dict:
    """Deterministic rollout. brain=None evaluates the classical expert controller."""
    obs, info = env.reset()
    o = to_torch(obs)
    state = fresh_state(brain, o) if brain else None
    rew = wps = fails = 0
    for _ in range(steps):
        if brain is None:
            action = info["expert_action"]
        else:
            with torch.no_grad():
                state, feats, _ = brain.perceive(o, state)
                action = brain.act(feats).numpy()
        obs, reward, _, info = env.step(action)
        o = to_torch(obs)
        if brain is not None:
            state = handle_resets(brain, state, o, info["reset"])
        rew += reward.mean()
        wps += int(info.get("waypoint_reached", np.zeros(1)).sum())
        fails += int(info.get("failed", np.zeros(1)).sum())
    minutes = steps * env.dt * env.n / 60 if hasattr(env, "dt") else float("nan")
    return {"reward_per_step": rew / steps, "waypoints_per_min": wps / minutes, "failures": fails}


# ------------------------------------------------------------------ CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stage", choices=["vision-synthetic", "vision", "imitate", "ppo", "evaluate", "watch", "report"])
    ap.add_argument("--env", default="pysim", choices=["pysim", "unity"])
    ap.add_argument("--unity-exe", default=None, help="Unity build; omit to attach to the Editor (press Play)")
    ap.add_argument("--unity-port", type=int, default=5150, help="TCP port Unity connects to (DroneTrainingBridge.port)")
    ap.add_argument("--unity-log", default=None, help="log file for a launched Unity build")
    ap.add_argument("--xvfb", action="store_true", help="run the Unity build under xvfb-run (headless Linux)")
    ap.add_argument("--obstacles", type=int, default=0,
                    help="Unity: up to this many random poles (5-45 m tall) in the scene, e.g. 15 for PPO")
    ap.add_argument("--n-envs", type=int, default=8, help="parallel drones (Unity: drones flying in the scene)")
    ap.add_argument("--steps", type=int, default=None, help="evaluate / watch: number of control steps")
    ap.add_argument("--patrol-alt", type=float, nargs=2, default=(15.0, 30.0), metavar=("MIN", "MAX"),
                    help="Unity: patrol height above ground, metres (default 15 30)")
    ap.add_argument("--air-start", action="store_true",
                    help="Unity: start episodes at patrol height instead of on the ground launch pad")
    ap.add_argument("--capture-dir", default=None,
                    help="Unity: save finds (hdjpeg + 6 renders per found EventObject) here; watch defaults to ./captures")
    ap.add_argument("--no-captures", action="store_true",
                    help="Unity: do not render/send finds (faster training)")
    ap.add_argument("--iters", type=int, default=None)
    ap.add_argument("--extent", type=int, default=6)
    ap.add_argument("--init", default=None, help="checkpoint to start from")
    ap.add_argument("--out", default=None)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--threads", type=int, default=None)
    a = ap.parse_args(argv)
    if a.threads:
        torch.set_num_threads(a.threads)
    torch.manual_seed(a.seed)

    brain = load(a.init)[0] if a.init else FlyBrain(BrainConfig(extent=a.extent))
    if a.stage == "report":
        print(json.dumps(brain.parameter_report(), indent=1))
        return
    if a.stage == "vision-synthetic":
        result = pretrain_vision_synthetic(brain, a.iters or 400, seed=a.seed)
        out = a.out or "checkpoints/vision_synthetic.pt"
        save(brain, out, history=result["history"])
        print(f"saved {out}")
        return
    if a.env == "pysim":
        env = make_env("pysim", n_envs=a.n_envs, seed=a.seed)
    else:
        capture_dir = a.capture_dir or ("captures" if a.stage == "watch" else None)
        env = make_env("unity", file_name=a.unity_exe, n_envs=a.n_envs, port=a.unity_port, seed=a.seed,
                       obstacles=a.obstacles, xvfb=a.xvfb, log_file=a.unity_log,
                       capture=not a.no_captures, capture_dir=None if a.no_captures else capture_dir,
                       alt_range=tuple(a.patrol_alt), ground_start=not a.air_start)
    try:
        if a.stage == "evaluate":
            steps = a.steps or 600
            res = {"fly_brain": evaluate(env, brain, steps), "classical_expert": evaluate(env, None, steps)}
            print(json.dumps(res, indent=1))
            return
        if a.stage == "watch":
            print(json.dumps(watch(env, brain, a.steps), indent=1))
            return
        default_iters = {"vision": 300, "imitate": 30, "ppo": 100}[a.stage]
        fn = {"vision": train_vision, "imitate": train_imitation, "ppo": train_ppo}[a.stage]
        result = fn(env, brain, a.iters or default_iters)
    finally:
        if hasattr(env, "close"):
            env.close()
    out = a.out or f"checkpoints/{a.stage}.pt"
    save(brain, out, **{k: v for k, v in result.items() if k != "history"}, history=result["history"])
    print(f"saved {out}")


if __name__ == "__main__":
    main()
