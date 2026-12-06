"""Simple kinematic drone + sensor simulator for testing DroneAI on a desk.

Not a physics simulator: the flight controller is modelled as a first-order lag
on the velocity setpoint. Good enough to exercise estimation, mode logic,
patrol planning, image capture and the downlink.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable

import numpy as np

from drone_ai.config import CameraConfig
from drone_ai.geo import LocalTangentPlane, body_to_world
from drone_ai.types import GpsFix, OperatorCommand, SensorFrame, VelocitySetpoint


class GroundTexture:
    """Procedural terrain image (metres -> grey level), tiled infinitely."""

    def __init__(self, size: int = 2048, res_m: float = 0.25, seed: int = 0,
                 objects: list[tuple[float, float]] | None = None):
        rng = np.random.default_rng(seed)
        fy = np.fft.fftfreq(size)[:, None]
        fx = np.fft.fftfreq(size)[None, :]
        f2 = fx ** 2 + fy ** 2
        tex = np.zeros((size, size))
        # roughly 1/f (natural-scene-like) mix of scales: 0.4 m .. 10 m features
        for sigma_px, w in ((1.5, 0.25), (4.0, 0.25), (10.0, 0.25), (40.0, 0.25)):
            noise = np.fft.fft2(rng.standard_normal((size, size)))
            blurred = np.fft.ifft2(noise * np.exp(-2 * (math.pi * sigma_px) ** 2 * f2)).real
            tex += w * blurred / blurred.std()
        tex = (tex - tex.min()) / (tex.max() - tex.min()) * 160 + 30
        self.size, self.res = size, res_m
        self.objects = objects or []
        for n, e in self.objects:  # bright 4 m x 2 m "vehicles"
            i, j = int(round(n / res_m)) % size, int(round(e / res_m)) % size
            tex[np.ix_([(i + k) % size for k in range(-8, 8)],
                       [(j + k) % size for k in range(-4, 4)])] = 255
        self.tex = tex.astype(np.float32)

    def sample(self, north: np.ndarray, east: np.ndarray) -> np.ndarray:
        i = north / self.res
        j = east / self.res
        i0, j0 = np.floor(i).astype(int), np.floor(j).astype(int)
        di, dj = i - i0, j - j0
        s = self.size
        i0, j0 = i0 % s, j0 % s
        i1, j1 = (i0 + 1) % s, (j0 + 1) % s
        t = self.tex
        return ((1 - di) * (1 - dj) * t[i0, j0] + (1 - di) * dj * t[i0, j1]
                + di * (1 - dj) * t[i1, j0] + di * dj * t[i1, j1])


@dataclass
class SensorSuite:
    camera_hz: float = 10.0
    gps: bool = True
    gps_hz: float = 5.0
    gps_sigma_m: float = 1.5
    gps_outage: tuple[float, float] | None = None  # (t_start, t_end)
    compass: bool = True
    compass_sigma_deg: float = 3.0
    rangefinder: bool = True
    # errors of the drone's reported velocities (from its flight controller)
    velocity_scale_error: float = 0.03
    velocity_bias: tuple[float, float] = (0.08, -0.06)  # forward, right m/s
    velocity_noise: float = 0.10
    yaw_rate_bias_deg: float = 0.3
    yaw_rate_noise_deg: float = 0.5
    battery_drain_per_s: float = 1 / 1500
    initial_battery: float = 1.0


@dataclass
class TruthState:
    north: float = 0.0
    east: float = 0.0
    alt: float = 0.0
    heading: float = 0.0
    vel: np.ndarray = field(default_factory=lambda: np.zeros(4))  # fwd, right, up, yaw_rate


class DroneSim:
    def __init__(self, camera: CameraConfig, sensors: SensorSuite | None = None,
                 texture: GroundTexture | None = None, seed: int = 1,
                 origin: tuple[float, float, float] = (47.3769, 8.5417, 410.0)):
        self.cam = camera
        self.s = sensors or SensorSuite()
        self.tex = texture or GroundTexture(seed=seed)
        self.rng = np.random.default_rng(seed)
        self.truth = TruthState()
        self.t = 0.0
        self.battery = self.s.initial_battery
        self.ltp = LocalTangentPlane(origin[0], origin[1], origin[2])
        self._next = {"cam": 0.0, "gps": 0.0, "compass": 0.0, "range": 0.0}
        f = camera.focal_px
        cols, rows = np.meshgrid(np.arange(camera.width_px), np.arange(camera.height_px))
        self._fwd_per_m = (((camera.height_px - 1) / 2.0) - rows) / f
        self._right_per_m = (cols - (camera.width_px - 1) / 2.0) / f

    # ----------------------------------------------------------- dynamics
    def advance(self, sp: VelocitySetpoint, dt: float) -> None:
        tau = np.array([0.5, 0.5, 0.4, 0.25])
        target = sp.as_array()
        if self.truth.alt <= 0.0 and target[2] <= 0.0:
            target[:] = 0.0  # on the ground
        self.truth.vel += (target - self.truth.vel) * (1 - np.exp(-dt / tau))
        f, r, u, w = self.truth.vel
        dn, de = body_to_world(f, r, self.truth.heading)
        self.truth.north += dn * dt
        self.truth.east += de * dt
        self.truth.alt = max(0.0, self.truth.alt + u * dt)
        self.truth.heading = math.remainder(self.truth.heading + w * dt, 2 * math.pi)
        self.battery = max(0.0, self.battery - self.s.battery_drain_per_s * dt)
        self.t += dt

    # ------------------------------------------------------------ sensors
    def render(self) -> np.ndarray:
        alt = max(self.truth.alt, 0.5)
        fwd, right = self._fwd_per_m * alt, self._right_per_m * alt
        c, s = math.cos(self.truth.heading), math.sin(self.truth.heading)
        n = self.truth.north + fwd * c - right * s
        e = self.truth.east + fwd * s + right * c
        img = self.tex.sample(n, e) + self.rng.normal(0, 2.0, n.shape)
        return np.clip(img, 0, 255).astype(np.uint8)

    def _due(self, key: str, hz: float) -> bool:
        if self.t + 1e-9 >= self._next[key]:
            self._next[key] += 1.0 / hz
            return True
        return False

    def sense(self) -> SensorFrame:
        s, rng, tr = self.s, self.rng, self.truth
        f, r, u, w = tr.vel
        fr = f * (1 + s.velocity_scale_error) + s.velocity_bias[0] + rng.normal(0, s.velocity_noise)
        rr = r * (1 + s.velocity_scale_error) + s.velocity_bias[1] + rng.normal(0, s.velocity_noise)
        ur = u + rng.normal(0, s.velocity_noise / 2)
        wr = w + math.radians(s.yaw_rate_bias_deg) + rng.normal(0, math.radians(s.yaw_rate_noise_deg))
        frame = SensorFrame(self.t, fr, rr, ur, wr, battery_fraction=self.battery)

        if self._due("cam", s.camera_hz):
            frame.image = self.render()
        if s.gps and self._due("gps", s.gps_hz):
            out = s.gps_outage and s.gps_outage[0] <= self.t < s.gps_outage[1]
            if not out:
                lat, lon = self.ltp.to_geodetic(tr.north + rng.normal(0, s.gps_sigma_m),
                                                tr.east + rng.normal(0, s.gps_sigma_m))
                frame.gps = GpsFix(lat, lon, self.ltp.alt0 + tr.alt + rng.normal(0, 3.0), s.gps_sigma_m)
        if s.compass and self._due("compass", 10.0):
            frame.heading = math.remainder(tr.heading + math.radians(rng.normal(0, s.compass_sigma_deg)),
                                           2 * math.pi)
        if s.rangefinder and self._due("range", 10.0):
            frame.altitude_agl = max(0.0, tr.alt + rng.normal(0, 0.1))
        return frame


OperatorScript = Callable[[float], OperatorCommand | None]


def run(ai, sim: DroneSim, duration_s: float, operator: OperatorScript, rate_hz: float = 20.0,
        on_step: Callable | None = None) -> dict:
    """Closed loop: sim sensors -> DroneAI -> setpoint -> sim dynamics."""
    dt = 1.0 / rate_hz
    log = {"t": [], "truth": [], "est": [], "sigma": [], "mode": [], "images": 0, "telemetry": 0,
           "detections": [], "alerts": set()}
    for _ in range(int(duration_s * rate_hz)):
        frame = sim.sense()
        out = ai.step(frame, operator(sim.t))
        sim.advance(out.setpoint, dt)
        tr = sim.truth
        log["t"].append(frame.t)
        log["truth"].append((tr.north, tr.east, tr.alt, tr.heading))
        log["est"].append((out.nav.north, out.nav.east, out.nav.alt, out.nav.heading))
        log["sigma"].append(out.nav.position_sigma)
        log["mode"].append(out.mode.value)
        log["alerts"].update(a.split()[0] for a in out.alerts)
        log["telemetry"] += out.telemetry is not None
        if out.image is not None:
            log["images"] += 1
            log["detections"] += out.image.detections
        if on_step:
            on_step(frame, out, sim)
    for k in ("truth", "est"):
        log[k] = np.array(log[k])
    log["sigma"] = np.array(log["sigma"])
    return log
