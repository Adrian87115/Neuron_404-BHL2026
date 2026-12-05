"""All tunable parameters in one place."""
from __future__ import annotations

import math
from dataclasses import dataclass, field


@dataclass
class CameraConfig:
    """Downward-looking (nadir) camera, image top = drone nose."""

    width_px: int = 320
    height_px: int = 240
    hfov_deg: float = 70.0

    @property
    def focal_px(self) -> float:
        return (self.width_px / 2.0) / math.tan(math.radians(self.hfov_deg) / 2.0)

    def footprint_m(self, altitude_m: float) -> tuple[float, float]:
        """Ground footprint (along-track length, cross-track width) in metres."""
        f = self.focal_px
        return altitude_m * self.height_px / f, altitude_m * self.width_px / f

    def ground_sample_distance(self, altitude_m: float) -> float:
        """Metres of ground per pixel at the image centre."""
        return altitude_m / self.focal_px


@dataclass
class LimitsConfig:
    max_forward_speed: float = 10.0  # m/s
    max_lateral_speed: float = 6.0  # m/s
    max_vertical_speed: float = 2.5  # m/s
    max_yaw_rate: float = math.radians(60)  # rad/s
    max_horizontal_accel: float = 3.0  # m/s^2  (setpoint slew limit)
    max_vertical_accel: float = 2.0  # m/s^2
    max_yaw_accel: float = math.radians(120)  # rad/s^2
    min_altitude: float = 5.0  # m above take-off (ignored while landing)
    max_altitude: float = 120.0  # m above take-off


@dataclass
class SafetyConfig:
    link_timeout_s: float = 1.5  # no operator command for this long => link lost
    hover_before_rth_s: float = 5.0  # wait for link recovery before returning home
    battery_rth_fraction: float = 0.25
    battery_land_fraction: float = 0.10
    max_position_sigma_m: float = 30.0  # above this, autonomous flight is refused
    rth_altitude: float = 40.0
    land_speed: float = 0.8  # m/s
    # Optional geofence polygon in local metres [(north, east), ...]
    geofence: list[tuple[float, float]] | None = None
    geofence_lookahead_s: float = 2.0


@dataclass
class PatrolConfig:
    altitude: float = 30.0
    speed: float = 6.0
    acceptance_radius: float = 3.0
    forward_overlap: float = 0.6  # image overlap along track
    side_overlap: float = 0.3  # overlap between lawnmower lanes
    min_capture_interval_s: float = 0.5
    max_capture_interval_s: float = 5.0  # capture at least this often (also when hovering)
    face_direction_of_travel: bool = True
    loop: bool = True


@dataclass
class EstimatorConfig:
    # 1-sigma noise of the reported velocities / yaw rate (process noise)
    sigma_forward_velocity: float = 0.05  # residual error after bias correction
    sigma_lateral_velocity: float = 0.05
    sigma_vertical_velocity: float = 0.10
    sigma_yaw_rate: float = math.radians(0.5)
    velocity_error_correlation_s: float = 2.0
    velocity_bias_random_walk: float = 0.003  # m/s per sqrt(s)
    initial_velocity_bias_sigma: float = 0.3  # m/s
    # measurement noise defaults (used when the sensor does not report accuracy)
    sigma_gps_m: float = 2.0
    sigma_altitude_m: float = 0.3
    sigma_heading: float = math.radians(4.0)
    # initial uncertainty
    initial_position_sigma: float = 0.5
    initial_altitude_sigma: float = 0.5
    initial_heading_sigma: float = math.radians(5.0)
    # visual odometry
    use_visual_odometry: bool = True
    vo_min_altitude: float = 3.0
    vo_max_yaw_change: float = math.radians(4.0)  # skip VO across big rotations
    vo_min_confidence: float = 6.0
    vo_sigma_px: float = 0.06  # per-frame shift uncertainty (pixels, after downscaling)
    # innovation gating (chi-square, Mahalanobis^2)
    gate_position: float = 25.0
    gate_scalar: float = 16.0


@dataclass
class SystemConfig:
    camera: CameraConfig = field(default_factory=CameraConfig)
    limits: LimitsConfig = field(default_factory=LimitsConfig)
    safety: SafetyConfig = field(default_factory=SafetyConfig)
    patrol: PatrolConfig = field(default_factory=PatrolConfig)
    estimator: EstimatorConfig = field(default_factory=EstimatorConfig)
    telemetry_rate_hz: float = 10.0
    imu_derivative_tau_s: float = 0.15
    manual_expo: float = 0.3  # stick expo 0 = linear, 1 = cubic
    manual_deadband: float = 0.05
