"""Unity backend: wire protocol + UnityPatrolEnv + training stages, against sim/unity_mock.py
(a Python stand-in that speaks the same protocol as DroneTrainingBridge.cs)."""
import socket

import numpy as np
import pytest

from flybrain.envs import UnityPatrolEnv
from flybrain.unity_bridge import (HOLD, MOVE, PLACE_AGL, STATE_DTYPE, pack_obs, pack_step, unpack_obs,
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
    out = unpack_obs(pack_obs(st, img))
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
        assert info["expert_action"].shape == (3, 4) and info["privileged"].shape == (3, 8)
        assert info["reset"].all()
        # areas lie inside the reported world, start heights are AGL
        assert (env.agl > 4).all() and np.allclose(env.pos[:, 1] - mock.ground_y, env.agl, atol=1e-3)
        wps = fails = 0
        for _ in range(600):
            obs, reward, done, info = env.step(info["expert_action"])
            wps += info["waypoint_reached"].sum()
            fails += info["failed"].sum()
        assert fails == 0 and wps >= 6
        assert np.isfinite(reward).all()
    finally:
        env.close()
    assert mock.error is None


def test_collision_ends_episode_and_resets():
    env, mock = make(n=2, building=None)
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
