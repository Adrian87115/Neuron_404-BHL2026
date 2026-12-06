"""Obstacle arena: map generation and the full pipeline against the Unity stand-in."""
import json
import os

import numpy as np

from arena.maps import make_arena


def test_maps_differ_and_keep_pad_clear():
    tr, ev = make_arena("train"), make_arena("eval")
    assert tr["boxes"] != ev["boxes"]
    assert make_arena("train") == tr                      # deterministic
    b = np.asarray(tr["boxes"]).reshape(-1, 5)
    assert (b[:, 4] > 25).sum() >= 10                     # towers taller than patrol height
    pad = np.asarray(tr["spawn_slots"]).reshape(-1, 2).mean(0)
    assert np.hypot(b[:, 0] - pad[0], b[:, 1] - pad[1]).min() > 15
    json.dumps(tr)                                        # travels over the bridge as JSON


def test_pipeline_smoke(tmp_path):
    from arena.run import main
    out = str(tmp_path / "run")
    main(["--env", "mock", "--budget", "smoke", "--port", "5177", "--n-envs", "4", "--out", out])
    res = json.load(open(os.path.join(out, "results.json")))["results"]
    assert set(res) == {"classical", "fly_imitation", "fly_ppo", "plain_rl"}
    assert os.path.exists(os.path.join(out, "results.md"))


def test_explore_smoke(tmp_path):
    from arena.explore import main
    out = str(tmp_path / "explore")
    main(["--env", "mock", "--budget", "smoke", "--port", "5178", "--n-envs", "4", "--fit-samples", "100",
          "--eval-steps", "40", "--out", out])
    res = json.load(open(os.path.join(out, "results.json")))["results"]
    assert set(res) == {"classical", "fly", "fly2"}
    for f in ("results.md", "comparison.png", "coverage_maps.png", "coverage_over_time.png", "training.png"):
        assert os.path.exists(os.path.join(out, f)), f


def test_twin_brain_shapes():
    import torch
    from arena.twin_brain import twin_from_checkpoint
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    b = twin_from_checkpoint(os.path.join(root, "checkpoints", "ppo.pt"))
    obs = {"image": torch.rand(2, 96, 128) * 255, "image_front": torch.rand(2, 96, 128) * 255,
           "vel": torch.zeros(2, 4), "compass": torch.zeros(2), "compass_valid": torch.ones(2),
           "goal_dir": torch.zeros(2), "goal_dist": torch.ones(2) * 10, "goal_valid": torch.ones(2),
           "alt": torch.ones(2) * 20, "alt_target": torch.ones(2) * 20, "prev_action": torch.zeros(2, 4)}
    st, feats, _ = b.perceive(obs, b.initial_state(2))
    assert feats.shape == (2, b.feature_dim)
    assert b.act(feats).shape == (2, 4)


def test_arena2d_smoke(tmp_path):
    from arena2d.run import main
    out = str(tmp_path / "a2d")
    main(["--budget", "smoke", "--eval-steps", "40", "--snapshots", "3", "--no-video", "--out", out])
    res = json.load(open(os.path.join(out, "results.json")))
    assert set(res["final"]) == {"regular", "plain_rl", "fly", "fly2"}
    html = open(os.path.join(out, "replay.html")).read()
    assert "__DATA__" not in html and '"runs"' in html
