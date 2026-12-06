"""2D show-off benchmark: train pilots from scratch, record how they fly while they learn, replay it.

    python -m arena2d.run                    # quick budget (~3-5 min on a laptop CPU)
    python -m arena2d.run --budget standard  # longer training, better pilots
    python -m arena2d.replay runs2d/<folder> # rebuild the replay page and videos only

Pilots (all get goals from the same frontier planner; goal = stay alive and cover new ground):
  regular   regular controller: flies to its goal, no obstacle avoidance (no training)
  plain_rl  plain RL: generic MLP on all sensors, PPO from scratch
  fly       fly brain without front eye (only goal + self-motion), PPO from scratch
  fly2      fly brain with front eye (looming sectors), PPO from scratch
  teacher   (--teacher) avoids towers using the map: reference for what's possible

Every pilot is recorded on the unseen evaluation map at several points during training
(untrained ... fully trained), all from identical starting positions.
Output: runs2d/<time>/replay.html (interactive), compare.mp4 / learning_*.mp4 (or .gif),
results.md, results.json, learning_curves.png, records.json.gz, checkpoints.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
import time

import numpy as np
import torch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from arena.maps import make_arena, summary  # noqa: E402
from arena2d.agents import FlyBrain2D, PlainRL, obs_tensor, snapshot, train_ppo  # noqa: E402
from arena2d.world import World2D  # noqa: E402

BUDGETS = {  # PPO iterations (x n_envs x 128 steps), eval steps, parallel training drones
    "smoke": dict(iters=3, eval=100, envs=16),
    "quick": dict(iters=150, eval=600, envs=32),      # ~3-5 min on a laptop CPU
    "standard": dict(iters=400, eval=900, envs=64),   # ~15-25 min
}
LABELS = {"regular": "Regular controller", "plain_rl": "Plain RL (MLP)", "fly": "Fly brain (no front eye)",
          "fly2": "Fly brain (front eye)", "teacher": "Teacher (knows the map)"}
COLORS = {"regular": "#5b6770", "plain_rl": "#b5485d", "fly": "#e0a43a", "fly2": "#2f7fc1", "teacher": "#7a8b99"}


def log(msg):
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


# ------------------------------------------------------------------ recording
@torch.no_grad()
def record(eval_map: dict, pilot, steps: int, n: int, controller: str | None = None, seed: int = 777) -> dict:
    """Fly ``n`` drones for ``steps`` on the evaluation map (identical starts for every call)."""
    w = World2D(eval_map, n=n, seed=seed)
    obs = w.reset()
    T = steps
    pos = np.zeros((T + 1, n, 2), np.float32)
    hdg = np.zeros((T + 1, n), np.float32)
    pos[0], hdg[0] = w.pos, w.heading
    first = np.full((w.nz, w.nx), -1, np.int32)
    first[w.blocked] = -2
    for i in range(n):
        r, c = w.covered_cells(i)
        m = first[r, c] == -1
        first[r[m], c[m]] = 0
    crashes, respawns, curve = [], [], []
    cells = 0
    dist = 0.0
    alive_time = np.zeros(n)
    lives = []
    for t in range(1, T + 1):
        if controller == "plain":
            a = w.plain_action()
        elif controller == "avoid":
            a = w.avoid_action()
        else:
            a = pilot.act(obs_tensor(obs)).numpy()
        prev = w.pos.copy()
        obs, _, done, info = w.step(a)
        moved = np.hypot(*(w.pos - prev).T)
        dist += float(moved[~done].sum())
        cells += int(info["new_cells"].sum())
        alive_time += w.dt
        for i in np.nonzero(info["crashed"])[0]:
            crashes.append([t, int(i), round(float(info["crash_pos"][i, 0]), 1), round(float(info["crash_pos"][i, 1]), 1)])
            lives.append(alive_time[i])
            alive_time[i] = 0
        for i in np.nonzero(done)[0]:
            respawns.append([t, int(i)])
        for i in range(n):
            if not done[i]:
                r, c = w.covered_cells(i)
                m = first[r, c] == -1
                first[r[m], c[m]] = t
        pos[t], hdg[t] = w.pos, w.heading
        if t % 10 == 0 or t == T:
            curve.append([round(t * w.dt, 1), float(((first >= 0).sum()) / w.free_cells)])
    minutes = T * w.dt * n / 60
    mean_life = float(np.mean(lives + list(alive_time))) if lives else float(T * w.dt)
    return {
        "metrics": {"area_m2_per_min": cells * w.cell ** 2 / minutes, "crashes_per_min": len(crashes) / minutes,
                    "crashes": len(crashes), "metres_per_min": dist / minutes,
                    "map_explored": curve[-1][1], "mean_life_s": mean_life},
        "pos": np.round(pos, 1).tolist(), "heading": np.round(hdg, 2).tolist(), "crashes": crashes,
        "respawns": respawns, "first_covered": first.tolist(), "curve": curve,
    }


# ------------------------------------------------------------------- report
def write_report(out, runs, histories, meta, eval_map):
    final = {k: v[max(v, key=int)]["metrics"] for k, v in runs.items()}
    rows = ["| Pilot | new ground m²/min | crashes/min | mean life, s | map explored | m flown/min |",
            "|---|---|---|---|---|---|"]
    for k, m in final.items():
        rows.append(f"| {LABELS[k]} | {m['area_m2_per_min']:.0f} | {m['crashes_per_min']:.2f} | "
                    f"{m['mean_life_s']:.0f} | {100 * m['map_explored']:.0f} % | {m['metres_per_min']:.0f} |")
    md = [f"# 2D arena: stay alive and cover new ground (budget {meta['budget']})", "",
          f"Unseen evaluation map **{meta['eval_map']}**, {meta['n_eval']} drones x {meta['eval_s']:.0f} s, "
          "identical starts for every pilot. Learned pilots trained from scratch with PPO "
          f"({meta['iters']} iterations each, {meta['train_minutes']:.1f} min total).", "", *rows, "",
          "Parameters (policy): " + ", ".join(f"{LABELS[k]} {v}" for k, v in meta["params"].items()), "",
          "Open **replay.html** in a browser to watch every pilot at every stage of training.", ""]
    with open(os.path.join(out, "results.md"), "w") as fh:
        fh.write("\n".join(md))
    with open(os.path.join(out, "results.json"), "w") as fh:
        json.dump({"final": final, "by_iteration": {k: {it: r["metrics"] for it, r in v.items()} for k, v in runs.items()},
                   "training": histories, "meta": meta}, fh, indent=1)
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return
    fig, axes = plt.subplots(1, 3, figsize=(15, 4))
    for k, v in runs.items():
        its = sorted(v, key=int)
        if len(its) < 2:
            for ax, key in zip(axes, ("area_m2_per_min", "crashes_per_min", "mean_life_s")):
                ax.axhline(v[its[0]]["metrics"][key], color=COLORS[k], ls="--", lw=1.5, label=LABELS[k])
            continue
        x = [int(i) for i in its]
        for ax, key in zip(axes, ("area_m2_per_min", "crashes_per_min", "mean_life_s")):
            ax.plot(x, [v[i]["metrics"][key] for i in its], marker="o", color=COLORS[k], lw=2, label=LABELS[k])
    for ax, title in zip(axes, ("New ground, m² / drone-minute (higher is better)",
                                "Crashes / drone-minute (lower is better)", "Mean life before a crash, s (higher is better)")):
        ax.set_title(title, fontsize=10)
        ax.set_xlabel("training iteration")
        ax.spines[["top", "right"]].set_visible(False)
    axes[0].legend(frameon=False, fontsize=8)
    fig.suptitle("Learning on the unseen evaluation map (dashed: not trained)")
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    fig.savefig(os.path.join(out, "learning_curves.png"), dpi=150)
    plt.close(fig)


# --------------------------------------------------------------------- main
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--budget", default="quick", choices=list(BUDGETS))
    ap.add_argument("--iters", type=int, default=None, help="PPO iterations per learned pilot")
    ap.add_argument("--envs", type=int, default=None, help="drones training in parallel")
    ap.add_argument("--eval-steps", type=int, default=None, help="recorded steps per run (0.1 s each)")
    ap.add_argument("--n-eval", type=int, default=8, help="drones in each recorded run")
    ap.add_argument("--snapshots", type=int, default=6, help="recorded stages per learned pilot")
    ap.add_argument("--pilots", default="regular,plain_rl,fly,fly2", help="comma list; add teacher for the map-based reference")
    ap.add_argument("--teacher", action="store_true", help="add the map-based teacher as a reference")
    ap.add_argument("--no-video", action="store_true", help="skip MP4/GIF export (the HTML replay is always made)")
    ap.add_argument("--out", default=None)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--threads", type=int, default=None)
    a = ap.parse_args(argv)
    if a.threads:
        torch.set_num_threads(a.threads)
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    b = BUDGETS[a.budget]
    iters, envs = a.iters or b["iters"], a.envs or b["envs"]
    eval_steps = a.eval_steps or b["eval"]
    out = a.out or os.path.join(root, "runs2d", time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(out, exist_ok=True)
    pilots = [p.strip() for p in a.pilots.split(",") if p.strip()]
    if a.teacher and "teacher" not in pilots:
        pilots.append("teacher")
    snap_at = sorted({0, *[max(1, int(round(iters * f))) for f in np.linspace(0, 1, a.snapshots)[1:] ** 1.6]})

    train_map, eval_map = make_arena("explore-train"), make_arena("explore-eval")
    log(summary(train_map) + "  (2D: towers only)")
    runs: dict = {}
    histories: dict = {}
    params: dict = {}
    t0 = time.time()
    for k in pilots:
        if k in ("regular", "teacher"):
            log(f"recording {LABELS[k]} ...")
            runs[k] = {"0": record(eval_map, None, eval_steps, a.n_eval, "plain" if k == "regular" else "avoid")}
            continue
        torch.manual_seed(a.seed)
        pilot = {"plain_rl": PlainRL(), "fly": FlyBrain2D(eyes=False), "fly2": FlyBrain2D(eyes=True)}[k]
        params[k] = pilot.n_params()
        runs[k] = {}
        world = World2D(train_map, n=envs, seed=a.seed + len(runs))

        def on_snap(it, p, k=k):
            r = record(eval_map, snapshot(p), eval_steps, a.n_eval)
            runs[k][str(it)] = r
            m = r["metrics"]
            log(f"  [{k}] stage {it}: new ground {m['area_m2_per_min']:.0f} m²/min, crashes/min "
                f"{m['crashes_per_min']:.2f}, mean life {m['mean_life_s']:.0f} s")

        log(f"training {LABELS[k]} from scratch: PPO x{iters}, {envs} drones ({params[k]} policy parameters)")
        histories[k] = train_ppo(world, pilot, iters, snapshot_at=snap_at, on_snapshot=on_snap, log=log, name=k)
        torch.save({"kind": k, "state_dict": pilot.state_dict()}, os.path.join(out, f"{k}.pt"))
    train_min = (time.time() - t0) / 60

    meta = dict(budget=a.budget, iters=iters, envs=envs, n_eval=a.n_eval, eval_s=eval_steps * 0.1,
                eval_map=eval_map["name"], train_map=train_map["name"], train_minutes=train_min, params=params,
                labels={k: LABELS[k] for k in pilots}, colors={k: COLORS[k] for k in pilots}, dt=0.1)
    write_report(out, runs, histories, meta, eval_map)
    with gzip.open(os.path.join(out, "records.json.gz"), "wt") as fh:
        json.dump({"runs": runs, "meta": meta, "map": eval_map}, fh)
    from arena2d.replay import build_all
    build_all(out, video=not a.no_video, log=log)
    log(f"done: {out}")
    print(open(os.path.join(out, "results.md")).read())


if __name__ == "__main__":
    main()
