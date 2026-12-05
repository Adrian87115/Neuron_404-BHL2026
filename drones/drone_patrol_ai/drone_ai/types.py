"""Data exchanged between the drone, the AI and the operator.

Coordinate conventions (used everywhere in this package)
--------------------------------------------------------
* World frame: local North-East-Up, metres, origin = take-off point
  (or the first GPS fix, see :mod:`drone_ai.geo`).
* Heading ``psi``: radians from North, positive clockwise seen from above
  (towards East). Range (-pi, pi].
* Body velocities (inputs): ``forward`` along the nose, ``lateral`` positive to
  the RIGHT, ``vertical`` positive UP. Yaw rate positive = clockwise from above.
* IMU outputs use the aerospace body frame FRD (x forward, y right, z down),
  so a level, hovering drone reads accel = (0, 0, -9.81) m/s^2.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

import numpy as np


# --------------------------------------------------------------------- inputs
@dataclass
class GpsFix:
    lat: float  # deg
    lon: float  # deg
    alt_msl: float  # m
    h_acc: float | None = None  # 1-sigma horizontal accuracy, m


@dataclass
class SensorFrame:
    """Everything the drone reports in one control cycle."""

    t: float  # seconds, monotonic
    # --- available today ---
    forward_velocity: float  # m/s
    lateral_velocity: float  # m/s (right positive)
    vertical_velocity: float  # m/s (up positive)
    yaw_rate: float  # rad/s (clockwise positive)
    image: np.ndarray | None = None  # HxW or HxWx3 uint8, nadir camera
    # --- recommended additions (all optional; the system degrades gracefully) ---
    gps: GpsFix | None = None
    altitude_agl: float | None = None  # rangefinder / barometer, m above take-off
    heading: float | None = None  # magnetometer heading, rad
    imu_accel: tuple[float, float, float] | None = None  # raw accel FRD m/s^2
    imu_gyro: tuple[float, float, float] | None = None  # raw gyro FRD rad/s
    battery_fraction: float | None = None  # 0..1


@dataclass
class OperatorCommand:
    """Operator stick input. Values are normalised to [-1, 1]."""

    t: float  # time the command was received
    forward: float = 0.0  # +forward / -back
    right: float = 0.0  # +right / -left
    up: float = 0.0  # +up / -down
    mode: int = 0  # 1 = command direction (manual), 0 = self fly (autonomous)
    yaw: float = 0.0  # optional (recommended addition): +clockwise / -anticlockwise


# -------------------------------------------------------------------- outputs
@dataclass
class VelocitySetpoint:
    """Sent to the flight controller (e.g. PX4/ArduPilot offboard velocity mode)."""

    forward: float = 0.0  # m/s
    right: float = 0.0  # m/s
    up: float = 0.0  # m/s
    yaw_rate: float = 0.0  # rad/s

    def as_array(self) -> np.ndarray:
        return np.array([self.forward, self.right, self.up, self.yaw_rate], dtype=float)

    @staticmethod
    def from_array(a: np.ndarray) -> "VelocitySetpoint":
        return VelocitySetpoint(float(a[0]), float(a[1]), float(a[2]), float(a[3]))


class FlightMode(str, Enum):
    MANUAL = "MANUAL"  # operator mode 1
    PATROL = "PATROL"  # operator mode 0
    HOVER = "HOVER"  # holding position (link lost / localisation lost)
    RETURN_HOME = "RETURN_HOME"
    GEOFENCE_RETURN = "GEOFENCE_RETURN"
    LAND = "LAND"
    LANDED = "LANDED"


@dataclass
class ImuReading:
    accel: tuple[float, float, float]  # m/s^2 FRD (specific force)
    gyro: tuple[float, float, float]  # rad/s FRD
    source: str  # "measured" | "synthetic"


@dataclass
class NavState:
    t: float
    north: float
    east: float
    alt: float
    heading: float
    cov: np.ndarray  # 4x4 covariance of [north, east, alt, heading]
    lat: float | None = None
    lon: float | None = None
    absolute: bool = False  # True once tied to GPS (lat/lon valid)
    velocity_source: str = "reported"

    @property
    def position_sigma(self) -> float:
        """Horizontal 1-sigma position uncertainty (m)."""
        return float(np.sqrt(max(self.cov[0, 0], 0.0) + max(self.cov[1, 1], 0.0)))

    def to_dict(self) -> dict[str, Any]:
        return {
            "t": self.t,
            "north_m": self.north,
            "east_m": self.east,
            "alt_m": self.alt,
            "heading_deg": float(np.degrees(self.heading)),
            "lat": self.lat,
            "lon": self.lon,
            "absolute": self.absolute,
            "sigma_north_m": float(np.sqrt(self.cov[0, 0])),
            "sigma_east_m": float(np.sqrt(self.cov[1, 1])),
            "sigma_alt_m": float(np.sqrt(self.cov[2, 2])),
            "sigma_heading_deg": float(np.degrees(np.sqrt(self.cov[3, 3]))),
            "velocity_source": self.velocity_source,
        }


@dataclass
class Detection:
    label: str
    score: float
    bbox: tuple[int, int, int, int]  # x0, y0, x1, y1 pixels
    north: float | None = None  # filled in by georeferencing
    east: float | None = None
    lat: float | None = None
    lon: float | None = None


@dataclass
class TelemetryPacket:
    t: float
    mode: FlightMode
    imu: ImuReading
    nav: NavState
    velocity: tuple[float, float, float, float]  # forward, right, up, yaw_rate used by EKF
    setpoint: VelocitySetpoint
    battery_fraction: float | None
    alerts: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": "telemetry",
            "t": self.t,
            "mode": self.mode.value,
            "accelerometer_frd_mps2": list(self.imu.accel),
            "gyroscope_frd_radps": list(self.imu.gyro),
            "imu_source": self.imu.source,
            "nav": self.nav.to_dict(),
            "velocity_body": dict(zip(("forward", "right", "up", "yaw_rate"), self.velocity)),
            "setpoint": self.setpoint.__dict__,
            "battery_fraction": self.battery_fraction,
            "alerts": list(self.alerts),
        }


@dataclass
class ImagePacket:
    t: float
    seq: int
    image: np.ndarray
    nav: NavState
    imu: ImuReading
    mode: FlightMode
    footprint_local: list[tuple[float, float]]  # 4 corners (north, east)
    footprint_latlon: list[tuple[float, float]] | None
    detections: list[Detection] = field(default_factory=list)

    def metadata(self) -> dict[str, Any]:
        return {
            "type": "image",
            "t": self.t,
            "seq": self.seq,
            "mode": self.mode.value,
            "shape": list(self.image.shape),
            "nav": self.nav.to_dict(),
            "accelerometer_frd_mps2": list(self.imu.accel),
            "gyroscope_frd_radps": list(self.imu.gyro),
            "imu_source": self.imu.source,
            "footprint_local_ne_m": [list(c) for c in self.footprint_local],
            "footprint_latlon": [list(c) for c in self.footprint_latlon] if self.footprint_latlon else None,
            "detections": [d.__dict__ for d in self.detections],
        }
