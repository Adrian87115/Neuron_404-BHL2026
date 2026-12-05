"""Unity backend: wire protocol + UnityPatrolEnv + training stages, against sim/unity_mock.py
(a Python stand-in that speaks the same protocol as DroneTrainingBridge.cs)."""
import socket

import numpy as np
import pytest

from flybrain.envs import UnityPatrolEnv
from flybrain.unity_bridge import (HOLD, MOVE, PLACE, PLACE_AGL, STATE_DTYPE, pack_obs, pack_step, unpack_obs,
                                   unpack_step)
from sim.unity_mock import MockUnity


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def make(n=3, seed=0, **kw):
    port = free_port()
    mock = MockUnity(port, **{k: kw.pop(k) for k in ("building", "targets") if k in kw}).start()
    env = UnityPatrolEnv(n_envs=n, port=port, seed=seed, connect_timeout_s=20, verbose=False, **kw)
    return env, mock


def test_protocol_roundtrip():
    modes = np.array([MOVE, PLACE_AGL, HOLD])
    poses = np.array([[1.5, 2.0, -3.0, 90.0], [0, 30, 0, 0], [5, 6, 7, 359.0]])
    m2, p2 = unpack_step(pack_step(modes, poses)[0:])
    assert (m2 == modes).all() and np.allclose(p2, poses)
    st = np.zeros(2, STATE_DTYPE)
    st[0] = (1, 2, 3, 4, 1, 2)
    img = np.arange(2 * 4 * 5, dtype=np.uint8).reshape(2, 4, 5)
    find = {"agent": 1, "meta": {"object": "CarCrash (3)", "angles_deg": [0, 60, 120, 180, 240, 300]},
            "hdjpeg": b"\xff\xd8hd\xff\xd9", "renders": [bytes([k]) * (k + 1) for k in range(6)]}
    out = unpack_obs(pack_obs(st, img, [find, {**find, "hdjpeg": b""}]))
    assert len(out["finds"]) == 2 and out["finds"][0]["object"] == "CarCrash (3)"
    assert out["finds"][0]["hdjpeg"] == find["hdjpeg"] and out["finds"][0]["renders"] == find["renders"]
    assert out["finds"][1]["hdjpeg"] is None
    assert out["collided"].tolist() == [True, False] and out["new_targets"].tolist() == [2, 0]
    assert np.allclose(out["pos"][0], [1, 2, 3]) and out["agl"][0] == 4 and (out["image"] == img).all()


def test_env_shapes_and_expert_flight():
    env, mock = make(n=3, building=None)
    try:
        obs, info = env.reset()
        assert obs["image"].shape == (3, 96, 128) and obs["image"].dtype == np.uint8
        for k in ("vel", "prev_action"):
            assert obs[k].shape == (3, 4)
        for k in ("alt", "alt_target", "compass", "compass_valid", "goal_dir", "goal_dist", "goal_valid"):
            assert obs[k].shape == (3,)
        assert info["expert_action"].shape == (3, 4) and info["privileged"].shape == (3, env.privileged_dim)
        assert info["reset"].all()
        # everyone starts on the launch pad, on the ground, on different slots
        assert np.allclose(env.agl, env.radius + 0.15, atol=1e-3)
        assert np.allclose(env.pos[:, 1] - mock.ground_y, env.agl, atol=1e-3)
        pad = mock.slots
        assert all(np.hypot(*(pad - p[[0, 2]]).T).min() < 1e-3 for p in env.pos)
        assert len({tuple(p) for p in env.pos[:, [0, 2]].round(2)}) == 3
        wps = fails = 0
        for t in range(800):
            obs, reward, done, info = env.step(info["expert_action"])
            wps += info["waypoint_reached"].sum()
            fails += info["failed"].sum()
            if t == 20:   # the expert takes off straight up
                assert (env.agl > 1.5).all() and not env.airborne.any()
                assert np.hypot(*(env.pos[:, [0, 2]] - env.launch).T).max() < 1.0
        assert env.airborne.all()
        assert fails == 0 and wps >= 6
        assert np.isfinite(reward).all()
    finally:
        env.close()
    assert mock.error is None


def test_air_start_keeps_patrol_height_start():
    env, mock = make(n=3, building=None, ground_start=False)
    try:
        obs, info = env.reset()
        assert (env.agl > 4).all() and env.airborne.all()
        fails = 0
        for _ in range(300):
            obs, reward, done, info = env.step(info["expert_action"])
            fails += info["failed"].sum()
        assert fails == 0
    finally:
        env.close()


def test_many_drones_take_off_without_crashing():
    env, mock = make(n=8, seed=3)
    try:
        obs, info = env.reset()
        for _ in range(1200):
            obs, reward, done, info = env.step(info["expert_action"])
        assert env.crashes == {"collision": 0, "drone": 0, "out_of_area": 0}
    finally:
        env.close()


def test_drone_drone_collision_and_ground_hit():
    env, mock = make(n=3, building=None, max_wind=0.0)
    try:
        env.reset()
        # drone 1 flies into drone 0 (both crash); drone 2 dives into the ground
        x, y, z = env.pos[0]
        env.bridge.step([PLACE, PLACE, HOLD], [[x, y + 5, z, 0], [x + 2.0, y + 5, z, 0], [0, 0, 0, 0]])
        env.pos[:2] = env.bridge.step([HOLD] * 3, np.zeros((3, 4)))["pos"][:2]
        env.heading[:] = [0.0, -np.pi / 2, 0.0]
        a = np.array([[0, 0, 0, 0], [1, 0, 0, 0], [0, 0, -1, 0]], float)
        seen = {}
        for _ in range(40):
            obs, reward, done, info = env.step(a)
            for i in np.nonzero(info["failed"])[0]:
                seen.setdefault(int(i), info["crash_reason"][i])
                assert reward[i] < -9 and info["reset"][i]
            if len(seen) == 3:
                break
        assert seen == {0: "drone", 1: "drone", 2: "collision"}
        assert env.crashes["drone"] == 2 and env.crashes["collision"] == 1
    finally:
        env.close()


def test_leaving_the_city_ends_episode():
    env, mock = make(n=1, building=None, max_wind=0.0)
    try:
        env.reset()
        x, y, z = env.pos[0]
        e1 = mock.bounds[1]
        env.bridge.step([PLACE], [[e1 + 2.0, y + 10, z, 90.0]])        # just inside the margin
        env.pos[0] = env.bridge.step([HOLD], np.zeros((1, 4)))["pos"][0]
        env.heading[0] = np.pi / 2
        for _ in range(100):
            obs, reward, done, info = env.step(np.array([[1.0, 0, 0, 0]]))
            if info["failed"][0]:
                break
        assert info["crash_reason"][0] == "out_of_area" and env.crashes["out_of_area"] == 1
    finally:
        env.close()


def test_collision_ends_episode_and_resets():
    env, mock = make(n=2, building=None, max_wind=0.0)
    try:
        env.reset()
        x = env.pos[:, 0].max()
        mock.static_boxes = [(x + 3.0, x + 400.0, -1e4, 1e4, 60.0)]   # wall 3 m east of both drones
        env.heading[:] = [np.pi / 2, -np.pi / 2]                        # drone 0 faces it, drone 1 away
        hit = False
        for _ in range(200):
            obs, reward, done, info = env.step(np.array([[1, 0, 0, 0], [0, 0, 0, 0]], float))
            if info["failed"][0]:
                hit = True
                assert reward[0] < -9 and info["reset"][0] and not info["failed"][1]
                break
        assert hit
    finally:
        env.close()


def test_place_on_roof_and_targets():
    env, mock = make(n=1, building=(-1e4, 1e4, -1e4, 1e4, 12.0), targets=[(0.0, 0.0)])
    try:
        env.reset()
        assert np.isclose(env.pos[0, 1], mock.ground_y + 12.0 + env.agl[0], atol=1e-3)  # height above the roof
        env.pos[0, [0, 2]] = 0.0
        res = env.bridge.step([PLACE_AGL], [[0.0, 25.0, 0.0, 0.0]])                    # right above the target
        assert res["new_targets"][0] == 1 and np.isclose(res["agl"][0], 25.0)
        res = env.bridge.step([HOLD], [[0, 0, 0, 0]])
        assert res["new_targets"][0] == 0                                             # counted once per episode
    finally:
        env.close()


def test_environment_message_and_errors():
    env, mock = make(n=2, building=None)
    try:
        env.reset()
        ack = env.bridge.set_environment(sun=(1.0, 45, 0), obstacles=np.array([[1e3, 1e3, 20, 1.0]]))
        assert ack["obstacles"] == 1
        with pytest.raises(Exception, match="bad mode"):
            env.bridge.step([7, 7], np.zeros((2, 4)))
        env.bridge.step([HOLD, HOLD], np.zeros((2, 4)))  # still usable after an error
    finally:
        env.close()


@pytest.mark.parametrize("stage", ["imitate", "ppo"])
def test_training_stage_runs_on_unity_backend(stage, tmp_path, monkeypatch):
    import flybrain.train as train

    port = free_port()
    mock = MockUnity(port, building=None).start()
    monkeypatch.setattr(train, "train_imitation", _short(train.train_imitation, steps_per_iter=20, epochs=2))
    monkeypatch.setattr(train, "train_ppo", _short(train.train_ppo, horizon=16, epochs=1))
    out = tmp_path / f"{stage}.pt"
    train.main([stage, "--env", "unity", "--unity-port", str(port), "--n-envs", "2", "--iters", "1",
                "--init", "checkpoints/vision.pt", "--out", str(out)])
    assert out.exists() and mock.error is None


def _short(fn, **fixed):
    def wrapped(env, brain, iters, **kw):
        return fn(env, brain, iters, **{**fixed, **kw})
    return wrapped


def test_finds_through_env(tmp_path):
    env, mock = make(n=2, building=None, targets=[(0.0, 0.0), (50.0, 50.0)], capture_dir=str(tmp_path),
                     ground_start=False)
    try:
        env.reset()
        env._new_episode(0), env._new_episode(1)
        env.pos[:, [0, 2]] = [[0.0, 0.0], [50.0, 50.0]]          # start right above the targets
        env._start_agl[:] = [25.0, 30.0]
        env._place(np.ones(2, bool))
        obs, reward, done, info = env.step(np.zeros((2, 4)))
        finds = info["finds"]
        assert sorted(f["agent"] for f in finds) == [0, 1]
        by_agent = {f["agent"]: f for f in finds}
        assert by_agent[0]["hdjpeg"] is not None and by_agent[1]["hdjpeg"] is None
        for f in finds:
            assert len(f["renders"]) == 6 and f["meta"]["angles_deg"] == [0, 60, 120, 180, 240, 300]
            folder = tmp_path / f["path"].split("/")[-1]
            names = sorted(p.name for p in folder.iterdir())
            assert [n for n in names if n.startswith("render_")] == [f"render_{a:03d}deg.jpg" for a in range(0, 360, 60)]
            assert ("hdjpeg.jpg" in names) == (f["agent"] == 0) and "meta.json" in names
        obs, reward, done, info = env.step(np.zeros((2, 4)))
        assert info["finds"] == []                               # once per episode
    finally:
        env.close()
    assert mock.error is None


def test_no_captures_sends_no_finds():
    env, mock = make(n=1, building=None, targets=[(0.0, 0.0)], capture=False, ground_start=False)
    try:
        env.reset()
        env.pos[0, [0, 2]] = 0.0
        env._start_agl[0] = 25.0
        env._place(np.ones(1, bool))
        obs, reward, done, info = env.step(np.zeros((1, 4)))
        assert info["finds"] == []
    finally:
        env.close()
