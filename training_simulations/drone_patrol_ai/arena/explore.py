"""Exploration benchmark: explore new ground, don't crash. One command, Unity or the mock.

    python -m arena.explore                     # Unity Editor: press Play in the DroneArena scene
    python -m arena.explore --unity-exe Builds/DroneArena/DroneArena.exe   # standalone build (faster)
    python -m arena.explore --env mock          # no Unity: Python stand-in world

Pilots, all given goals by the same frontier planner (nearest unseen ground):
  classical   regular controller: flies to the goal, no obstacle avoidance
  fly         regular fly brain (bottom camera): imitation of the regular controller -> PPO
  fly2        new fly brain (bottom + front camera): front-eye danger read-out fitted ->
              imitation of a tower-avoiding teacher (teacher knows the map, the brain doesn't)
              -> PPO on the exploration reward (+ new ground, - crash)
  teacher     (--teacher) the map-based avoiding controller, as an upper reference

Trained on map "explore-train", evaluated on "explore-eval" (unseen layout, same scenarios
for every pilot). Output in runs/explore-<time>/: results.md, results.json, comparison.png,
coverage_over_time.png, coverage_maps.png, training.png and the checkpoints.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

import numpy as np
import torch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from arena.explore_env import ExploreEnv  # noqa: E402
from arena.maps import make_arena, summary  # noqa: E402
from arena.twin_brain import fit_danger, load_twin, save_twin, twin_from_checkpoint  # noqa: E402
from flybrain.train import fresh_state, handle_resets, load, save, to_torch, train_imitation, train_ppo  # noqa: E402
from flybrain.unity_bridge import UnityBridge  # noqa: E402

BUDGETS = {  # front-eye fit samples, imitation iters (x100 steps), PPO iters (x128 steps), eval steps
    "smoke": dict(fit=300, imitate=1, ppo=1, eval=60),
    "quick": dict(fit=3000, imitate=10, ppo=15, eval=800),
    "standard": dict(fit=6000, imitate=25, ppo=50, eval=1600),
}
LABELS = {"classical": "Regular controller", "fly": "Fly brain (bottom camera)",
          "fly2": "Fly brain 2 cameras + explore", "teacher": "Teacher (knows the map)"}
COLORS = {"classical": "#5b6770", "fly": "#e0a43a", "fly2": "#2f7fc1", "teacher": "#9aa5ad"}


def log(msg: str) -> None:
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


# ------------------------------------------------------------------ evaluation
@torch.no_grad()
def evaluate(env: ExploreEnv, agent, steps: int, action_key: str = "plain_action", traj_every: int = 4) -> dict:
    """Deterministic rollout. agent=None flies info[action_key] (a privileged controller)."""
    obs, info = env.reset()
    o = to_torch(obs)
    state = fresh_state(agent, o) if agent is not None else None
    crashes0 = dict(env.crashes)
    union = env.blocked.copy()
    x0, _, z0, _ = env.bounds
    cells = 0
    wps = fails = 0
    metres = 0.0
    curve, crash_pts = [], []
    trajs: list[list[list[float]]] = [[[float(env.pos[i, 0]), float(env.pos[i, 2])]] for i in range(env.n)]
    paths: list[list[list[float]]] = []
    for t in range(steps):
        if agent is None:
            action = info[action_key]
        else:
            state, feats, _ = agent.perceive(o, state)
            action = agent.act(feats).numpy()
        prev = env.pos.copy()
        obs, _, _, info = env.step(action)
        o = to_torch(obs)
        if agent is not None:
            state = handle_resets(agent, state, o, info["reset"])
        moved = np.linalg.norm((env.pos - prev)[:, [0, 2]], axis=1)
        metres += float(moved[~info["reset"]].sum())
        cells += int(info["new_cells"].sum())
        wps += int(info["waypoint_reached"].sum())
        fails += int(info["failed"].sum())
        for i, (fx, fz, r) in enumerate(info["footprint"]):
            if r > 0:
                union |= (env.cx - fx) ** 2 + (env.cz - fz) ** 2 <= r * r
            if info["failed"][i]:
                crash_pts.append([float(info["crash_pos"][i, 0]), float(info["crash_pos"][i, 1]), info["crash_reason"][i]])
            if info["reset"][i]:
                paths.append(trajs[i])
                trajs[i] = []
            if t % traj_every == 0 or info["reset"][i]:
                trajs[i].append([float(env.pos[i, 0]), float(env.pos[i, 2])])
        if t % 20 == 0 or t == steps - 1:
            curve.append([(t + 1) * env.dt, float((union & ~env.blocked).sum() / env.free_cells)])
    paths += trajs
    drone_min = steps * env.dt * env.n / 60
    reasons = {k: env.crashes[k] - crashes0.get(k, 0) for k in env.crashes}
    return {"area_m2_per_min": cells * env.cell ** 2 / drone_min, "crashes_per_min": fails / drone_min,
            "crashes": fails, "crash_reasons": reasons, "metres_per_min": metres / drone_min,
            "goals_per_min": wps / drone_min, "map_explored": curve[-1][1], "drone_minutes": drone_min,
            "coverage_curve": curve, "crash_points": crash_pts, "union": union.tolist(),
            "paths": [p for p in paths if len(p) > 1]}


# ---------------------------------------------------------------------- report
def write_report(out: str, results: dict, histories: dict, meta: dict, eval_map: dict) -> None:
    slim = {k: {kk: vv for kk, vv in v.items() if kk not in ("union", "paths")} for k, v in results.items()}
    with open(os.path.join(out, "results.json"), "w") as fh:
        json.dump({"results": slim, "training": histories, "meta": meta}, fh, indent=1)
    keys = list(results)
    rows = ["| Pilot | new ground m² / min | crashes / min | crashes (hit / drone / left) | map explored | m flown / min |",
            "|---|---|---|---|---|---|"]
    for k in keys:
        r, c = results[k], results[k]["crash_reasons"]
        rows.append(f"| {LABELS[k]} | {r['area_m2_per_min']:.0f} | {r['crashes_per_min']:.2f} | "
                    f"{r['crashes']} ({c['collision']} / {c['drone']} / {c['out_of_area']}) | "
                    f"{100 * r['map_explored']:.0f} % | {r['metres_per_min']:.0f} |")
    md = [f"# Exploration benchmark ({meta['env']}, budget {meta['budget']})", "",
          f"Task: explore new ground, don't crash. Evaluated on **{meta['eval_map']}** (a layout no pilot "
          f"trained on), {meta['n_envs']} drones x {meta['eval_steps']} steps "
          f"({results[keys[0]]['drone_minutes']:.1f} drone-minutes per pilot), identical scenarios.", "",
          *rows, "",
          f"Front-eye danger read-out, held-out R² (left / centre / right): {meta.get('danger_r2', 'n/a')}", "",
          f"Training map: {meta['train_map']}. Training time: {meta['train_minutes']:.1f} min.", ""]
    with open(os.path.join(out, "results.md"), "w") as fh:
        fh.write("\n".join(md))
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.patches import Rectangle
    except ImportError:
        log("matplotlib not installed: skipping charts (pip install matplotlib)")
        return
    names = [LABELS[k].replace(" (", "\n(").replace(" + ", "\n+ ") for k in keys]
    cols = [COLORS[k] for k in keys]

    # 1. comparison bars
    fig, axes = plt.subplots(1, 3, figsize=(14, 4.2))
    ax = axes[0]
    v = [results[k]["area_m2_per_min"] for k in keys]
    ax.bar(range(len(keys)), v, color=cols)
    ax.set_title("New ground explored, m² / drone-minute\n(higher is better)", fontsize=10)
    for i, x in enumerate(v):
        ax.text(i, x, f"{x:.0f}", ha="center", va="bottom", fontsize=8)
    ax = axes[1]
    bottom = np.zeros(len(keys))
    for reason, shade in (("collision", 1.0), ("drone", 0.6), ("out_of_area", 0.3)):
        vals = np.array([results[k]["crash_reasons"][reason] / results[k]["drone_minutes"] for k in keys])
        ax.bar(range(len(keys)), vals, bottom=bottom, color=cols, alpha=shade,
               label={"collision": "hit tower/ground", "drone": "hit drone", "out_of_area": "left arena"}[reason])
        bottom += vals
    for i, x in enumerate(bottom):
        ax.text(i, x, f"{x:.2f}", ha="center", va="bottom", fontsize=8)
    ax.set_title("Crashes / drone-minute\n(lower is better)", fontsize=10)
    ax.legend(fontsize=7, frameon=False)
    ax = axes[2]
    v = [results[k]["metres_per_min"] for k in keys]
    ax.bar(range(len(keys)), v, color=cols)
    ax.set_title("Metres flown / drone-minute", fontsize=10)
    for i, x in enumerate(v):
        ax.text(i, x, f"{x:.0f}", ha="center", va="bottom", fontsize=8)
    for ax in axes:
        ax.set_xticks(range(len(keys)), names, fontsize=8)
        ax.spines[["top", "right"]].set_visible(False)
    fig.suptitle(f"Explore and don't crash: unseen map ({meta['eval_map']})")
    fig.tight_layout(rect=(0, 0, 1, 0.95))
    fig.savefig(os.path.join(out, "comparison.png"), dpi=150)
    plt.close(fig)

    # 2. coverage over time
    fig, ax = plt.subplots(figsize=(7, 4))
    for k in keys:
        c = np.array(results[k]["coverage_curve"])
        ax.plot(c[:, 0], 100 * c[:, 1], color=COLORS[k], lw=2, label=LABELS[k])
    ax.set_xlabel("time, s")
    ax.set_ylabel("map explored by all drones, %")
    ax.set_title("Exploration over time (evaluation map)")
    ax.legend(frameon=False, fontsize=8)
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(os.path.join(out, "coverage_over_time.png"), dpi=150)
    plt.close(fig)

    # 3. coverage maps
    x0, x1, z0, z1 = eval_map["bounds"]
    boxes = np.asarray(eval_map["boxes"]).reshape(-1, 5)
    fig, axes = plt.subplots(1, len(keys), figsize=(4.6 * len(keys), 4.8), squeeze=False)
    for ax, k in zip(axes[0], keys):
        r = results[k]
        ax.imshow(np.array(r["union"], float), origin="lower", extent=(x0, x1, z0, z1), cmap="Greens",
                  vmin=0, vmax=2.2, interpolation="nearest")
        for bx, bz, sx, sz, h in boxes:
            tower = h > 25
            ax.add_patch(Rectangle((bx - sx / 2, bz - sz / 2), sx, sz, color="#3b3b3b" if tower else "#b9b9b9",
                                   zorder=3))
        for p in r["paths"][:40]:
            p = np.array(p)
            ax.plot(p[:, 0], p[:, 1], color=COLORS[k], lw=0.7, alpha=0.8, zorder=4)
        if r["crash_points"]:
            cp = np.array([c[:2] for c in r["crash_points"]], float)
            ax.scatter(cp[:, 0], cp[:, 1], marker="x", s=60, color="#d62728", lw=2.2, zorder=5)
        ax.set_title(f"{LABELS[k]}\n{100 * r['map_explored']:.0f} % explored, {r['crashes']} crashes (x)", fontsize=9)
        ax.set_xlim(x0, x1)
        ax.set_ylim(z0, z1)
        ax.set_aspect("equal")
        ax.set_xticks([])
        ax.set_yticks([])
    fig.suptitle("Where each pilot flew (green = explored, dark = towers, light = low blocks)")
    fig.tight_layout(rect=(0, 0, 1, 0.92))
    fig.savefig(os.path.join(out, "coverage_maps.png"), dpi=150)
    plt.close(fig)

    # 4. training curves
    if histories:
        fig, axes = plt.subplots(1, 2, figsize=(12, 4))
        for name, color in (("fly", COLORS["fly"]), ("fly2", COLORS["fly2"])):
            hist = histories.get(name)
            if not hist:
                continue
            xs = np.arange(1, len(hist) + 1)
            axes[0].plot(xs, [h["reward_per_step"] for h in hist], marker="o", ms=3, color=color, label=LABELS[name])
            axes[1].plot(xs, [h["failures"] for h in hist], marker="o", ms=3, color=color, label=LABELS[name])
            n_imit = sum(1 for h in hist if h.get("stage") == "imitation")
            for ax in axes:
                ax.axvline(n_imit + 0.5, color=color, ls=":", lw=1)
        axes[0].set_title("Training reward / step (dotted: imitation -> PPO)")
        axes[1].set_title("Crashes per training iteration")
        for ax in axes:
            ax.set_xlabel("iteration")
            ax.legend(frameon=False, fontsize=8)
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
    ap.add_argument("--fit-samples", type=int, default=None)
    ap.add_argument("--imitate-iters", type=int, default=None)
    ap.add_argument("--ppo-iters", type=int, default=None)
    ap.add_argument("--eval-steps", type=int, default=None)
    ap.add_argument("--n-envs", type=int, default=8)
    ap.add_argument("--front-pitch", type=float, default=15.0, help="front camera tilt below the horizon, deg")
    ap.add_argument("--teacher", action="store_true", help="also evaluate the map-based teacher (reference)")
    ap.add_argument("--fly-init", default=None, help="one-eyed checkpoint to start both brains (default checkpoints/ppo.pt)")
    ap.add_argument("--out", default=None)
    ap.add_argument("--skip-train", action="store_true", help="only evaluate the checkpoints in --out")
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--threads", type=int, default=None)
    a = ap.parse_args(argv)
    if a.threads:
        torch.set_num_threads(a.threads)
    torch.manual_seed(a.seed)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    b = BUDGETS[a.budget]
    fit_n = a.fit_samples if a.fit_samples is not None else b["fit"]
    imit = a.imitate_iters if a.imitate_iters is not None else b["imitate"]
    ppo = a.ppo_iters if a.ppo_iters is not None else b["ppo"]
    eval_steps = a.eval_steps or b["eval"]
    out = a.out or os.path.join(root, "runs", time.strftime("explore-%Y%m%d-%H%M%S"))
    os.makedirs(out, exist_ok=True)
    fly_init = a.fly_init or os.path.join(root, "checkpoints", "ppo.pt")
    paths = {"fly": os.path.join(out, "fly.pt"), "fly2": os.path.join(out, "fly2.pt")}

    train_map, eval_map = make_arena("explore-train"), make_arena("explore-eval")
    log(summary(train_map))
    log(summary(eval_map))
    if a.env == "mock":
        from sim.unity_mock import MockUnity
        MockUnity(a.port).start()
    bridge = UnityBridge(a.unity_exe, port=a.port, n_agents=a.n_envs, capture=False, xvfb=a.xvfb,
                         arena=train_map, extra_config={"cameras": 2, "front_pitch_deg": a.front_pitch})
    histories: dict = {}
    meta_extra: dict = {}
    t0 = time.time()
    try:
        if not a.skip_train:
            # regular fly brain: imitation of the regular controller, then PPO
            env = ExploreEnv(bridge, train_map, n_envs=a.n_envs, seed=a.seed, expert="plain")
            log(f"[fly] regular fly brain (bottom camera): imitation x{imit} -> PPO x{ppo}")
            brain = load(fly_init)[0]
            h1 = train_imitation(env, brain, imit, log=log)["history"] if imit else []
            h2 = train_ppo(env, brain, ppo, log=log)["history"] if ppo else []
            save(brain, paths["fly"], history=h1 + h2)
            histories["fly"] = [{**h, "stage": "imitation"} for h in h1] + [{**h, "stage": "ppo"} for h in h2]

            # new fly brain: two eyes, avoiding teacher, exploration reward
            env = ExploreEnv(bridge, train_map, n_envs=a.n_envs, seed=a.seed + 1, expert="avoid")
            log(f"[fly2] two-eyed fly brain: front-eye fit ({fit_n} frames) -> imitation of the "
                f"avoiding teacher x{imit} -> PPO x{ppo}")
            twin = twin_from_checkpoint(fly_init)
            fit = fit_danger(twin, env, n=fit_n, seed=a.seed, log=log)
            meta_extra["danger_r2"] = " / ".join(f"{v:.2f}" for v in fit["r2_heldout"])
            h1 = train_imitation(env, twin, imit, log=log)["history"] if imit else []
            h2 = train_ppo(env, twin, ppo, log=log)["history"] if ppo else []
            save_twin(twin, paths["fly2"], history=h1 + h2, danger_fit=fit)
            histories["fly2"] = [{**h, "stage": "imitation"} for h in h1] + [{**h, "stage": "ppo"} for h in h2]
        else:
            fit = torch.load(paths["fly2"], weights_only=False).get("danger_fit", {})
            if fit:
                meta_extra["danger_r2"] = " / ".join(f"{v:.2f}" for v in fit["r2_heldout"])
        train_min = (time.time() - t0) / 60

        log(f"switching Unity to the evaluation map ({eval_map['name']})")
        bridge.configure(eval_map)
        pilots = [("classical", None, "plain_action"), ("fly", load(paths["fly"])[0], None),
                  ("fly2", load_twin(paths["fly2"]), None)]
        if a.teacher:
            pilots.append(("teacher", None, "avoid_action"))
        results = {}
        for name, agent, key in pilots:
            env = ExploreEnv(bridge, eval_map, n_envs=a.n_envs, seed=777)   # identical scenarios
            log(f"evaluating {LABELS[name]} for {eval_steps} steps ...")
            r = evaluate(env, agent, eval_steps, key or "plain_action")
            results[name] = r
            log(f"  new ground {r['area_m2_per_min']:.0f} m²/min  crashes/min {r['crashes_per_min']:.2f} "
                f"{r['crash_reasons']}  explored {100 * r['map_explored']:.0f} %")
    finally:
        bridge.close()

    meta = dict(env=a.env if not a.unity_exe else "unity build", budget=a.budget, n_envs=a.n_envs,
                eval_steps=eval_steps, train_map=train_map["name"], eval_map=eval_map["name"],
                train_minutes=train_min, **meta_extra)
    write_report(out, results, histories, meta, eval_map)
    log(f"done: {out}")
    print(open(os.path.join(out, "results.md")).read())


if __name__ == "__main__":
    main()
