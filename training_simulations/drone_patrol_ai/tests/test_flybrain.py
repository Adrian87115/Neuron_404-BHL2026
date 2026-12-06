import math
import pathlib
import re

import numpy as np
import pytest
import torch

from drone_ai import DroneAI, OperatorCommand, SensorFrame, SystemConfig
from flybrain.brain import BrainConfig, FlyBrain
from flybrain.envs import PySimPatrolEnv
from flybrain.optic_lobe import MOTION_TYPES, OpticLobe, load_connectome
from flybrain.pilot import FlyBrainPilot, MushroomBodyNoveltyDetector
from flybrain.regions import CentralComplex, MushroomBody
from flybrain.stimuli import FlowStimulus

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def brain():
    torch.manual_seed(0)
    return FlyBrain(BrainConfig(extent=4))


def test_pruned_connectome_keeps_motion_pathway():
    c = load_connectome()
    for t in ["Mi1", "Tm3", "Mi4", "Mi9", "Tm1", "Tm2", "Tm4", "Tm9", "L1", "L2", *MOTION_TYPES]:
        assert t in c.cell_types
    assert "R7" not in c.cell_types and "R8" not in c.cell_types
    assert len(c.cell_types) < 65
    assert all(e["sign"] in (-1.0, 1.0) for e in c.edges)


def test_parameter_count_independent_of_lattice_size():
    c = load_connectome()
    small, large = OpticLobe(c, extent=3), OpticLobe(c, extent=6)
    assert small.n_parameters() == large.n_parameters()
    assert large.n_neurons > small.n_neurons


def test_resting_potential_calibration(brain):
    ol = brain.optic_lobe
    V = ol.initial_state(1)
    W = ol.weight_matrix()
    with torch.no_grad():
        for _ in range(80):
            V = ol.step(V, torch.full((1, ol.n_columns), 0.5), W)
    assert V[0, ol.type_indices("L1")].mean() == pytest.approx(0.5, abs=0.05)
    assert V[0, ol.type_indices("T4a")].mean() == pytest.approx(0.0, abs=0.05)


def test_gradients_reach_connectome_parameters(brain):
    stim = FlowStimulus(brain.retina.xy, brain.rad_per_lattice_unit)
    lum, tgt = stim.sample(4, 6, 0.05, torch.Generator().manual_seed(0))
    st = brain.initial_state(4)
    for t in range(6):
        st, _, ego = brain.see(lum[t], st)
    ((ego - tgt[-1]) ** 2).mean().backward()
    for p in brain.optic_lobe.parameters():
        assert p.grad is not None and torch.isfinite(p.grad).all() and p.grad.abs().sum() > 0
    brain.zero_grad()


@pytest.mark.slow
def test_untrained_connectome_is_motion_sensitive():
    """Biologically initialised T4/T5 already carry ego-motion information."""
    b = FlyBrain(BrainConfig(extent=6))
    stim = FlowStimulus(b.retina.xy, b.rad_per_lattice_unit)
    X, Y = [], []
    with torch.no_grad():
        for rep in range(3):
            lum, tgt = stim.sample(64, 18, 0.05, torch.Generator().manual_seed(rep))
            st = b.initial_state(64)
            for t in range(18):
                st, _, _ = b.see(lum[t], st)
                if t >= 10:
                    m = b.optic_lobe.read(st["V"], MOTION_TYPES)
                    X.append(torch.einsum("bdc,rc->bdr", m, b.lobula_plate.phi).flatten(1).numpy())
                    Y.append(tgt[t, :, :2].numpy())
    X, Y = np.concatenate(X), np.concatenate(Y)
    n = len(X) // 2
    A = np.c_[(X - X[:n].mean(0)) / (X[:n].std(0) + 1e-9), np.ones(len(X))]
    W = np.linalg.solve(A[:n].T @ A[:n] + 1e-2 * n * np.eye(A.shape[1]), A[:n].T @ Y[:n])
    r2 = 1 - ((A[n:] @ W - Y[n:]) ** 2).mean(0) / Y[n:].var(0)
    assert (r2 > 0.25).all(), r2


def test_central_complex_steering_and_path_integration():
    cx = CentralComplex()
    st = cx.initial_state(2)
    _, f = cx(st, torch.zeros(2), torch.zeros(2, 2), None, None,
              torch.tensor([0.6, -0.6]), torch.ones(2))
    turn = f[:, 2 * cx.N]
    assert turn[0] > 0 > turn[1]  # goal clockwise -> turn right
    st = cx.initial_state(1, torch.tensor([math.pi / 2]))  # facing east
    for _ in range(400):  # 20 s at 5 m/s forward = 100 m east
        st, _ = cx(st, torch.zeros(1), torch.tensor([[5.0, 0.0]]), None, None, torch.zeros(1), torch.zeros(1))
    home_n, home_e = CentralComplex.decode_home(st, cx.N)
    assert home_e.item() == pytest.approx(-100, abs=3) and abs(home_n.item()) < 3


def test_mushroom_body_familiarity():
    rng = np.random.default_rng(0)
    mb = MushroomBody(100, n_kc=2000, sparsity=0.02, lr=0.5)
    seen = [rng.random(100) for _ in range(20)]
    mb.learning = True
    for x in seen:
        mb.step(x)
    mb.learning = False
    familiar = np.mean([mb.step(x) for x in seen])
    novel = np.mean([mb.step(rng.random(100)) for _ in range(20)])
    assert familiar < novel - 0.2 and novel > 0.8


def test_pysim_env_and_brain_shapes(brain):
    env = PySimPatrolEnv(n_envs=2, episode_s=2.0)
    obs, info = env.reset()
    assert obs["image"].shape == (2, 96, 128) and info["expert_action"].shape == (2, 4)
    o = {k: torch.as_tensor(v, dtype=torch.float32) for k, v in obs.items()}
    st, feats, ego = brain.perceive(o, brain.initial_state(2))
    assert feats.shape == (2, brain.feature_dim) and ego.shape == (2, 4)
    a = brain.act(feats)
    assert a.shape == (2, 4) and (a.abs() <= 1).all()
    for _ in range(45):  # crosses the 2 s episode limit -> auto reset
        obs, r, done, info = env.step(info["expert_action"])
    assert np.isfinite(r).all()


def test_unity_protocol_constants_match_csharp():
    from flybrain import unity_bridge as ub

    cs_path = ROOT.parents[1] / "Unity/Musca_BHL2026/Assets/Scripts/DroneTraining/DroneTrainingBridge.cs"
    if not cs_path.exists():
        pytest.skip("Unity project not next to this repository")
    cs = cs_path.read_text()
    const = lambda name: int(re.search(rf"\b{name}\s*=\s*(\d+)", cs).group(1))  # noqa: E731
    assert const("ProtocolVersion") == ub.PROTOCOL_VERSION
    assert const("StateBytes") == ub.STATE.size
    assert (const("ModeMove"), const("ModePlaceAgl"), const("ModePlace"), const("ModeHold")) == \
        (ub.MOVE, ub.PLACE_AGL, ub.PLACE, ub.HOLD)
    assert f"public int port = {ub.DEFAULT_PORT};" in cs


def test_pilot_flies_inside_drone_ai(brain):
    ai = DroneAI(SystemConfig(), pilot=FlyBrainPilot(brain=brain))
    ai.set_patrol_area(0, 50, 0, 50)
    img = (np.random.default_rng(0).random((96, 128)) * 255).astype(np.uint8)
    out = None
    for k in range(10):
        f = SensorFrame(k * 0.05, 1.0, 0.0, 0.0, 0.0, image=img, altitude_agl=30.0, heading=0.0)
        out = ai.step(f, OperatorCommand(k * 0.05, mode=0))
    assert out.mode.value == "PATROL" and np.isfinite(out.setpoint.as_array()).all()


def test_novelty_detector_interface():
    det = MushroomBodyNoveltyDetector(extent=5, n_kc=1000)
    img = (np.random.default_rng(0).random((96, 128)) * 255).astype(np.uint8)
    other = (np.random.default_rng(1).random((96, 128)) * 255).astype(np.uint8)
    det.learning = True
    for _ in range(3):  # a few passes over the same spot
        assert det.detect(img) == []
    det.learning = False
    assert det.novelty(img) < 0.5 < det.novelty(other)
    assert det.detect(other)[0].label == "novel_scene"
