"""One command: build the obstacle arenas, train the pilots, compare them on an unseen map.

    python -m arena.run                       # Unity Editor: press Play in the DroneArena scene
    python -m arena.run --unity-exe Builds/DroneArena/DroneArena.exe   # standalone build (faster)
    python -m arena.run --env mock            # no Unity: Python stand-in world (smoke test)

Pipeline (all in the same Unity session, the map is switched over the bridge):
  1. TRAIN map  - classical controller: nothing to train (reference)
                - fly brain: imitation of the classical controller (DAgger) -> PPO fine-tuning
                - plain RL : MLP trained by PPO only, same number of environment steps
  2. EVAL map   - a different layout no pilot has seen; every pilot flies the same
                  scenarios (same seed), deterministic actions
  3. results    - <out>/results.md, results.json, comparison.png, training.png

Budgets: --budget quick (~4 min with the mock, up to ~10 in Unity), standard (~12 / ~30 min), or set --imitate-iters,
--ppo-iters, --eval-steps yourself. --skip-train re-evaluates the checkpoints in <out>.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time

import numpy as np
import torch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from arena.maps import make_arena, summary  # noqa: E402
from arena.rl_agent import MLPAgent, load_agent, save_agent  # noqa: E402
from flybrain.envs import UnityPatrolEnv  # noqa: E402
from flybrain.train import fresh_state, handle_resets, load, save, to_torch, train_imitation, train_ppo  # noqa: E402
from flybrain.unity_bridge import UnityBridge  # noqa: E402

BUDGETS = {  # imitation iters (x100 steps), PPO iters (x128 steps), eval steps
    "smoke": dict(imitate=1, ppo=1, eval=60),
    "quick": dict(imitate=8, ppo=12, eval=600),
    "standard": dict(imitate=20, ppo=40, eval=1200),
}
PILOTS = ["classical", "fly_imitation", "fly_ppo", "plain_rl"]
LABELS = {"classical": "Classical controller", "fly_imitation": "Fly brain (imitation)",
          "fly_ppo": "Fly brain (imitation + PPO)", "plain_rl": "Plain RL (MLP, PPO only)"}


def log(msg: str) -> None:
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


def make_env(bridge, args, seed: int) -> UnityPatrolEnv:
    return UnityPatrolEnv(bridge=bridge, n_envs=args.n_envs, seed=seed, obstacles=0,
                          alt_range=tuple(args.patrol_alt), ground_start=args.ground_start,
                          episode_s=args.episode_s, relight_every=0, capture=False)


# ----------------------------------------------------------------- evaluation
@torch.no_grad()
def evaluate(env: UnityPatrolEnv, agent, steps: int) -> dict:
    """Deterministic rollout; agent=None flies the classical controller (env's expert)."""
    obs, info = env.reset()
    o = to_torch(obs)
    state = fresh_state(agent, o) if agent is not None else None
    crashes0 = dict(env.crashes)
    rew = 0.0
    wps = fails = 0
    metres = 0.0
    for _ in range(steps):
        if agent is None:
            action = info["expert_action"]
        else:
            state, feats, _ = agent.perceive(o, state)
            action = agent.act(feats).numpy()
        prev = env.pos.copy()
        obs, reward, _, info = env.step(action)
        o = to_torch(obs)
        if agent is not None:
            state = handle_resets(agent, state, o, info["reset"])
        moved = np.linalg.norm((env.pos - prev)[:, [0, 2]], axis=1)
        metres += float(moved[~info["reset"]].sum())
        rew += float(reward.mean())
        wps += int(info["waypoint_reached"].sum())
        fails += int(info["failed"].sum())
    drone_min = steps * env.dt * env.n / 60
    reasons = {k: env.crashes[k] - crashes0.get(k, 0) for k in env.crashes}
    return {"reward_per_step": rew / steps, "waypoints_per_min": wps / drone_min,
            "crashes_per_min": fails / drone_min, "crashes": fails, "crash_reasons": reasons,
            "metres_per_min": metres / drone_min, "drone_minutes": drone_min}


# ---------------------------------------------------------------------- report
def write_report(out: str, results: dict, histories: dict, meta: dict) -> None:
    with open(os.path.join(out, "results.json"), "w") as fh:
        json.dump({"results": results, "training": histories, "meta": meta}, fh, indent=1)
    rows = ["| Pilot | waypoints / min | crashes / min | crashes (hit / drone / left area) | m flown / min | reward / step |",
            "|---|---|---|---|---|---|"]
    for k in PILOTS:
        if k not in results:
            continue
        r = results[k]
        c = r["crash_reasons"]
        rows.append(f"| {LABELS[k]} | {r['waypoints_per_min']:.2f} | {r['crashes_per_min']:.2f} | "
                    f"{r['crashes']} ({c.get('collision', 0)} / {c.get('drone', 0)} / {c.get('out_of_area', 0)}) | "
                    f"{r['metres_per_min']:.0f} | {r['reward_per_step']:+.3f} |")
    md = [f"# Obstacle arena results ({meta['env']}, budget {meta['budget']})", "",
          f"Evaluated on **{meta['eval_map']}**, a layout no pilot trained on. "
          f"{meta['n_envs']} drones x {meta['eval_steps']} steps "
          f"({results[PILOTS[0]]['drone_minutes']:.1f} drone-minutes per pilot), same scenarios for every pilot.", "",
          *rows, "",
          f"Training map: {meta['train_map']}. Training time: {meta['train_minutes']:.1f} min. "
          f"Plain RL got the same number of environment steps as the fly brain (imitation + PPO).", "",
          "Parameters: " + ", ".join(f"{k} {v}" for k, v in meta["params"].items()), ""]
    with open(os.path.join(out, "results.md"), "w") as fh:
        fh.write("\n".join(md))
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        log("matplotlib not installed: skipping charts (pip install matplotlib)")
        return
    keys = [k for k in PILOTS if k in results]
    colors = ["#5b6770", "#e0a43a", "#2f7fc1", "#b5485d"][:len(keys)]
    fig, axes = plt.subplots(1, 3, figsize=(13, 4))
    for ax, (metric, title) in zip(axes, [("waypoints_per_min", "Waypoints / drone-minute (higher is better)"),
                                          ("crashes_per_min", "Crashes / drone-minute (lower is better)"),
                                          ("metres_per_min", "Metres flown / drone-minute")]):
        vals = [results[k][metric] for k in keys]
        ax.bar(range(len(keys)), vals, color=colors)
        ax.set_xticks(range(len(keys)), [LABELS[k].replace(" (", "\n(") for k in keys], fontsize=8)
        ax.set_title(title, fontsize=10)
        for i, v in enumerate(vals):
            ax.text(i, v, f"{v:.2f}", ha="center", va="bottom", fontsize=8)
        ax.spines[["top", "right"]].set_visible(False)
    fig.suptitle(f"Unseen evaluation map ({meta['eval_map']})")
    fig.tight_layout()
    fig.savefig(os.path.join(out, "comparison.png"), dpi=150)
    plt.close(fig)
    if histories:
        fig, ax = plt.subplots(figsize=(7, 4))
        for name, hist in histories.items():
            if hist:
                ax.plot(range(1, len(hist) + 1), [h["reward_per_step"] for h in hist], marker="o", ms=3, label=name)
        ax.set_xlabel("training iteration")
        ax.set_ylabel("reward / step")
        ax.set_title("Training reward on the training map")
        ax.legend()
        ax.spines[["top", "right"]].set_visible(False)
        fig.tight_layout()
        fig.savefig(os.path.join(out, "training.png"), dpi=150)
        plt.close(fig)


# ------------------------------------------------------------------------ main
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--env", default="unity", choices=["unity", "mock"])
    ap.add_argument("--unity-exe", default=None, help="standalone build; omit to attach to the Editor (press Play)")
    ap.add_argument("--port", type=int, default=5150)
    ap.add_argument("--xvfb", action="store_true", help="headless Linux build under xvfb-run")
    ap.add_argument("--budget", default="quick", choices=list(BUDGETS))
    ap.add_argument("--imitate-iters", type=int, default=None)
    ap.add_argument("--ppo-iters", type=int, default=None)
    ap.add_argument("--eval-steps", type=int, default=None)
    ap.add_argument("--n-envs", type=int, default=8, help="drones flying at once")
    ap.add_argument("--patrol-alt", type=float, nargs=2, default=(15.0, 25.0))
    ap.add_argument("--episode-s", type=float, default=60.0)
    ap.add_argument("--ground-start", action="store_true",
                    help="start on the launch pad (must learn take-off; slower). Default: start at patrol height")
    ap.add_argument("--fly-init", default=None, help="fly-brain checkpoint to start from (default checkpoints/ppo.pt)")
    ap.add_argument("--out", default=None, help="output folder (default runs/<time>)")
    ap.add_argument("--skip-train", action="store_true", help="only evaluate the checkpoints already in --out")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--threads", type=int, default=None)
    a = ap.parse_args(argv)
    if a.threads:
        torch.set_num_threads(a.threads)
    torch.manual_seed(a.seed)
    np.random.seed(a.seed)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    b = BUDGETS[a.budget]
    imit_iters = a.imitate_iters if a.imitate_iters is not None else b["imitate"]
    ppo_iters = a.ppo_iters if a.ppo_iters is not None else b["ppo"]
    eval_steps = a.eval_steps or b["eval"]
    out = a.out or os.path.join(root, "runs", time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(out, exist_ok=True)
    fly_init = a.fly_init or os.path.join(root, "checkpoints", "ppo.pt")

    train_map, eval_map = make_arena("train"), make_arena("eval")
    log(summary(train_map))
    log(summary(eval_map))

    if a.env == "mock":
        from sim.unity_mock import MockUnity
        MockUnity(a.port).start()
    bridge = UnityBridge(a.unity_exe, port=a.port, n_agents=a.n_envs, capture=False, xvfb=a.xvfb,
                         arena=train_map, fov_v_deg=55.4)
    histories: dict = {}
    t_train = time.time()
    paths = {k: os.path.join(out, f"{k}.pt") for k in ("fly_imitation", "fly_ppo", "plain_rl")}
    try:
        # ------------------------------------------------------------ training
        if not a.skip_train:
            env = make_env(bridge, a, seed=a.seed)
            log(f"fly brain: imitation x{imit_iters} -> PPO x{ppo_iters} (start {os.path.relpath(fly_init, root)})")
            brain = load(fly_init)[0]
            h = train_imitation(env, brain, imit_iters, log=log)["history"] if imit_iters else []
            save(brain, paths["fly_imitation"], history=h)
            histories["fly brain: imitation"] = h
            h = train_ppo(env, brain, ppo_iters, log=log)["history"] if ppo_iters else []
            save(brain, paths["fly_ppo"], history=h)
            histories["fly brain: PPO"] = h

            rl_iters = ppo_iters + int(round(imit_iters * 100 / 128))  # same env steps as the fly brain
            log(f"plain RL: PPO x{rl_iters} from scratch (same number of environment steps)")
            env = make_env(bridge, a, seed=a.seed + 1)
            agent = MLPAgent()
            h = train_ppo(env, agent, rl_iters, log=log)["history"] if rl_iters else []
            save_agent(agent, paths["plain_rl"], history=h)
            histories["plain RL: PPO"] = h
        train_min = (time.time() - t_train) / 60

        # ---------------------------------------------------------- evaluation
        log(f"switching Unity to the evaluation map ({eval_map['name']})")
        bridge.configure(eval_map)
        pilots = {"classical": None, "fly_imitation": load(paths["fly_imitation"])[0],
                  "fly_ppo": load(paths["fly_ppo"])[0], "plain_rl": load_agent(paths["plain_rl"])}
        results = {}
        for name, agent in pilots.items():
            env = make_env(bridge, a, seed=12345)          # identical scenarios for every pilot
            log(f"evaluating {LABELS[name]} for {eval_steps} steps ...")
            results[name] = evaluate(env, agent, eval_steps)
            r = results[name]
            log(f"  waypoints/min {r['waypoints_per_min']:.2f}  crashes/min {r['crashes_per_min']:.2f} "
                f"{r['crash_reasons']}  m/min {r['metres_per_min']:.0f}")
    finally:
        bridge.close()

    params = {"fly brain": sum(p.numel() for p in pilots["fly_ppo"].parameters()),
              "plain RL": pilots["plain_rl"].parameter_count()}
    meta = dict(env=a.env if not a.unity_exe else "unity build", budget=a.budget, n_envs=a.n_envs,
                eval_steps=eval_steps, train_map=train_map["name"], eval_map=eval_map["name"],
                train_minutes=train_min, params=params, ground_start=a.ground_start)
    write_report(out, results, histories, meta)
    log(f"done: {os.path.join(out, 'results.md')}")
    print(open(os.path.join(out, "results.md")).read())


if __name__ == "__main__":
    main()
