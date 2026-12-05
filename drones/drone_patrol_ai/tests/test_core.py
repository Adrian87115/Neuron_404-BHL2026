import math

import numpy as np
import pytest

from drone_ai import DroneAI, FlightMode, OperatorCommand, SensorFrame, SystemConfig
from drone_ai.config import CameraConfig, EstimatorConfig
from drone_ai.estimator import NavigationEKF
from drone_ai.geo import LocalTangentPlane, body_to_world, point_in_polygon, world_to_body
from drone_ai.imu import GRAVITY, ImuSynthesizer
from drone_ai.planner import lawnmower_route
from drone_ai.telemetry import MemoryTransport, decode_packet
from drone_ai.types import NavState, VelocitySetpoint
from drone_ai.vision import CameraModel, VisualOdometry, phase_correlation
from sim.simulator import DroneSim, SensorSuite, run


def test_frame_conventions():
    assert body_to_world(1, 0, 0) == pytest.approx((1, 0))
    assert body_to_world(0, 1, 0) == pytest.approx((0, 1))          # right of a north-facing drone = east
    assert body_to_world(1, 0, math.pi / 2) == pytest.approx((0, 1))  # facing east, forward = east
    n, e = body_to_world(2.0, -1.0, 0.7)
    assert world_to_body(n, e, 0.7) == pytest.approx((2.0, -1.0))


def test_ltp_roundtrip():
    ltp = LocalTangentPlane(47.0, 8.0, 400, offset_north=5, offset_east=-3)
    lat, lon = ltp.to_geodetic(120.0, -80.0)
    assert ltp.to_local(lat, lon) == pytest.approx((120.0, -80.0), abs=1e-6)


def test_point_in_polygon():
    sq = [(0, 0), (0, 10), (10, 10), (10, 0)]
    assert point_in_polygon(5, 5, sq) and not point_in_polygon(15, 5, sq)


def test_imu_synthetic_hover_and_turn():
    imu = ImuSynthesizer()
    r = imu.update(0.0, 0, 0, 0, 0)
    assert r.accel == pytest.approx((0, 0, -GRAVITY)) and r.source == "synthetic"
    for k in range(1, 100):  # steady 5 m/s coordinated turn: centripetal accel to the right
        r = imu.update(k * 0.05, 5.0, 0, 0, 0.2)
    assert r.accel[1] == pytest.approx(1.0, abs=1e-6) and r.gyro == (0, 0, 0.2)


def test_imu_passthrough():
    r = ImuSynthesizer().update(0, 1, 0, 0, 0, (0.1, 0.2, -9.7), (0.01, 0.02, 0.03))
    assert r.source == "measured" and r.accel == (0.1, 0.2, -9.7)


def test_ekf_dead_reckoning_and_bias_learning():
    ekf = NavigationEKF(EstimatorConfig())
    for _ in range(100):
        ekf.predict(0.1, 5.0, 0.0, 0.0, 0.0)
    assert ekf.x[0] == pytest.approx(50.0) and ekf.x[1] == pytest.approx(0.0)
    for _ in range(200):  # VO repeatedly says true velocity is 0.4 m/s lower
        ekf.update_velocity((5.0, 1.0), (4.6, 1.0), 0.2)
    assert ekf.velocity_bias == pytest.approx((0.4, 0.0), abs=0.02)


def test_phase_correlation_sign():
    rng = np.random.default_rng(0)
    a = rng.normal(size=(64, 64))
    b = np.roll(a, (3, -5), axis=(0, 1))
    dr, dc, conf = phase_correlation(a, b)
    assert (round(dr), round(dc)) == (3, -5) and conf > 10


def test_visual_odometry_matches_truth():
    cfg = SystemConfig()
    sim = DroneSim(cfg.camera)
    sim.truth.alt, sim.truth.heading = 30.0, 0.6
    vo = VisualOdometry(CameraModel(cfg.camera), cfg.estimator)
    vo.update(0.0, sim.render(), 30.0, 0.6)
    sim.truth.vel[:] = 0
    n, e = body_to_world(0.5, -0.3, 0.6)  # move 0.5 m forward, 0.3 m left in 0.1 s
    sim.truth.north += n; sim.truth.east += e
    m = vo.update(0.1, sim.render(), 30.0, 0.6)
    assert m is not None
    assert (m.forward_velocity, m.right_velocity) == pytest.approx((5.0, -3.0), abs=0.4)


def test_camera_footprint_and_georef():
    cam = CameraModel(CameraConfig())
    nav = NavState(0, 100, 50, 30, math.pi / 2, np.eye(4))
    centre = cam.pixel_to_world(cam.cx, cam.cy, nav)
    top = cam.pixel_to_world(cam.cx, 0, nav)  # image top = nose = east here
    assert centre == pytest.approx((100, 50)) and top[1] > 50 and top[0] == pytest.approx(100)


def test_lawnmower_spacing():
    cam = CameraConfig()
    route = lawnmower_route(0, 100, 0, 60, 30, cam, 0.3)
    easts = sorted({round(w.east, 3) for w in route})
    width = cam.footprint_m(30)[1]
    assert easts[0] == 0 and easts[-1] == 60
    assert max(np.diff(easts)) <= width * 0.7 + 1e-6


def _frame(t, **kw):
    return SensorFrame(t, 0, 0, 0, 0, altitude_agl=kw.pop("alt", 20.0), **kw)


def test_mode_switching_and_link_loss():
    cfg = SystemConfig()
    ai = DroneAI(cfg)
    assert ai.step(_frame(0.0), OperatorCommand(0.0, forward=1, mode=1)).mode == FlightMode.MANUAL
    assert ai.step(_frame(0.1), OperatorCommand(0.1, mode=0)).mode == FlightMode.PATROL
    # no more commands -> hover, then return home
    assert ai.step(_frame(2.0)).mode == FlightMode.HOVER
    assert ai.step(_frame(2.0 + cfg.safety.hover_before_rth_s + 0.1)).mode in (
        FlightMode.RETURN_HOME, FlightMode.LAND)  # already at home -> lands


def test_manual_command_mapping():
    ai = DroneAI()
    out = None
    for k in range(60):  # let the slew limiter settle
        out = ai.step(_frame(k * 0.05), OperatorCommand(k * 0.05, forward=1, right=-1, up=0, mode=1))
    assert out.setpoint.forward == pytest.approx(ai.cfg.limits.max_forward_speed)
    assert out.setpoint.right == pytest.approx(-ai.cfg.limits.max_lateral_speed)


def test_battery_critical_lands_even_in_manual():
    ai = DroneAI()
    out = ai.step(_frame(0, battery_fraction=0.05), OperatorCommand(0, forward=1, mode=1))
    assert out.mode == FlightMode.LAND


def test_geofence_brake_in_manual():
    cfg = SystemConfig()
    cfg.safety.geofence = [(-50, -50), (-50, 50), (50, 50), (50, -50)]
    ai = DroneAI(cfg)
    ai.ekf.x[0] = 45.0  # near the north fence, facing north
    for k in range(40):
        out = ai.step(_frame(k * 0.05), OperatorCommand(k * 0.05, forward=1, mode=1))
    assert abs(out.setpoint.forward) < 1e-6


def test_packets_roundtrip():
    tr = MemoryTransport()
    ai = DroneAI(transport=tr)
    img = (np.random.default_rng(0).random((240, 320)) * 255).astype(np.uint8)
    ai.step(_frame(0.0, image=img), OperatorCommand(0.0, mode=1))
    headers = [decode_packet(f)[0] for f in tr.frames]
    kinds = {h["type"] for h in headers}
    assert kinds == {"telemetry", "image"}
    tel = next(h for h in headers if h["type"] == "telemetry")
    assert len(tel["accelerometer_frd_mps2"]) == 3 and len(tel["gyroscope_frd_radps"]) == 3
    imgh, payload = next(decode_packet(f) for f in tr.frames if decode_packet(f)[0]["type"] == "image")
    assert len(imgh["footprint_local_ne_m"]) == 4 and len(payload) > 1000


@pytest.mark.slow
def test_closed_loop_patrol_with_gps_outage():
    cfg = SystemConfig()
    ai = DroneAI(cfg)
    ai.set_patrol_area(0, 80, 0, 60)
    sim = DroneSim(cfg.camera, SensorSuite(gps_outage=(30, 1e9)))
    log = run(ai, sim, 90, lambda t: OperatorCommand(t, mode=0))
    err = np.hypot(*(log["truth"][:, :2] - log["est"][:, :2]).T)
    assert set(log["mode"]) == {"PATROL"}
    assert err.max() < 5.0 and log["images"] > 20


def test_boot_in_the_air_uses_rangefinder_altitude():
    ai = DroneAI()
    out = ai.step(SensorFrame(0.0, 0, 0, 0, 0, altitude_agl=30.0), OperatorCommand(0.0, mode=0))
    assert out.nav.alt == pytest.approx(30.0, abs=0.5)
    out = ai.step(SensorFrame(0.1, 0, 0, 0, 0, altitude_agl=30.0), OperatorCommand(0.1, mode=0))
    assert out.nav.alt == pytest.approx(30.0, abs=0.5)
