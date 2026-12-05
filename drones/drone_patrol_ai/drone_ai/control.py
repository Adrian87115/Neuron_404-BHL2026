"""Mode arbitration (safety supervisor) and velocity-setpoint generation."""
from __future__ import annotations

import math

import numpy as np

from .config import LimitsConfig, PatrolConfig, SafetyConfig, SystemConfig
from .geo import body_to_world, clamp, point_in_polygon, world_to_body, wrap_angle
from .planner import Waypoint
from .types import FlightMode, NavState, OperatorCommand, VelocitySetpoint


# ------------------------------------------------------------------ manual
class ManualController:
    """Maps operator sticks (mode 1) to body velocity setpoints."""

    def __init__(self, cfg: SystemConfig):
        self.limits = cfg.limits
        self.expo = cfg.manual_expo
        self.deadband = cfg.manual_deadband

    def _shape(self, x: float) -> float:
        x = clamp(x, -1.0, 1.0)
        if abs(x) < self.deadband:
            return 0.0
        x = math.copysign((abs(x) - self.deadband) / (1.0 - self.deadband), x)
        return (1.0 - self.expo) * x + self.expo * x ** 3

    def compute(self, cmd: OperatorCommand) -> VelocitySetpoint:
        L = self.limits
        return VelocitySetpoint(
            forward=self._shape(cmd.forward) * L.max_forward_speed,
            right=self._shape(cmd.right) * L.max_lateral_speed,
            up=self._shape(cmd.up) * L.max_vertical_speed,
            yaw_rate=self._shape(cmd.yaw) * L.max_yaw_rate,
        )


# -------------------------------------------------------------- autonomous
class WaypointFollower:
    """Flies towards a 3-D point; the multirotor can translate in any direction."""

    def __init__(self, limits: LimitsConfig, patrol: PatrolConfig,
                 k_pos: float = 0.5, k_alt: float = 0.8, k_yaw: float = 1.5):
        self.limits, self.patrol = limits, patrol
        self.k_pos, self.k_alt, self.k_yaw = k_pos, k_alt, k_yaw

    def compute(self, nav: NavState, wp: Waypoint, speed: float,
                face_travel: bool | None = None) -> VelocitySetpoint:
        L = self.limits
        dn, de = wp.north - nav.north, wp.east - nav.east
        dist = math.hypot(dn, de)
        v = min(speed, self.k_pos * dist)  # slow down near the waypoint
        vn, ve = (dn / dist * v, de / dist * v) if dist > 1e-6 else (0.0, 0.0)
        fwd, right = world_to_body(vn, ve, nav.heading)

        yaw_rate = 0.0
        face = self.patrol.face_direction_of_travel if face_travel is None else face_travel
        if face and dist > self.patrol.acceptance_radius:
            err = wrap_angle(math.atan2(de, dn) - nav.heading)
            yaw_rate = clamp(self.k_yaw * err, -L.max_yaw_rate, L.max_yaw_rate)

        up = clamp(self.k_alt * (wp.alt - nav.alt), -L.max_vertical_speed, L.max_vertical_speed)
        return VelocitySetpoint(fwd, right, up, yaw_rate)


def position_hold(nav: NavState, hold: tuple[float, float, float], limits: LimitsConfig,
                  k: float = 0.6) -> VelocitySetpoint:
    dn, de = hold[0] - nav.north, hold[1] - nav.east
    vn, ve = k * dn, k * de
    sp = math.hypot(vn, ve)
    if sp > limits.max_lateral_speed:
        vn, ve = vn / sp * limits.max_lateral_speed, ve / sp * limits.max_lateral_speed
    fwd, right = world_to_body(vn, ve, nav.heading)
    up = clamp(k * (hold[2] - nav.alt), -limits.max_vertical_speed, limits.max_vertical_speed)
    return VelocitySetpoint(fwd, right, up, 0.0)


# ------------------------------------------------------------------ shaping
class SetpointShaper:
    """Clamps to limits and slew-rate-limits setpoints so mode switches are smooth."""

    def __init__(self, limits: LimitsConfig):
        self.L = limits
        self.prev = np.zeros(4)

    def apply(self, sp: VelocitySetpoint, dt: float) -> VelocitySetpoint:
        L = self.L
        target = np.array([
            clamp(sp.forward, -L.max_forward_speed, L.max_forward_speed),
            clamp(sp.right, -L.max_lateral_speed, L.max_lateral_speed),
            clamp(sp.up, -L.max_vertical_speed, L.max_vertical_speed),
            clamp(sp.yaw_rate, -L.max_yaw_rate, L.max_yaw_rate),
        ])
        if dt > 0:
            step = np.array([L.max_horizontal_accel, L.max_horizontal_accel,
                             L.max_vertical_accel, L.max_yaw_accel]) * dt
            target = self.prev + np.clip(target - self.prev, -step, step)
        self.prev = target
        return VelocitySetpoint.from_array(target)


def limit_altitude(sp: VelocitySetpoint, nav: NavState, limits: LimitsConfig,
                   enforce_min: bool, k: float = 1.0) -> VelocitySetpoint:
    up = min(sp.up, k * (limits.max_altitude - nav.alt))
    if enforce_min:
        up = max(up, k * (limits.min_altitude - nav.alt))
    return VelocitySetpoint(sp.forward, sp.right, up, sp.yaw_rate)


def geofence_brake(sp: VelocitySetpoint, nav: NavState, safety: SafetyConfig) -> VelocitySetpoint:
    """Stop horizontal motion that would carry the drone out of the geofence soon."""
    if not safety.geofence:
        return sp
    vn, ve = body_to_world(sp.forward, sp.right, nav.heading)
    t = safety.geofence_lookahead_s
    if point_in_polygon(nav.north + vn * t, nav.east + ve * t, safety.geofence):
        return sp
    return VelocitySetpoint(0.0, 0.0, sp.up, sp.yaw_rate)


# --------------------------------------------------------------- supervisor
class SafetySupervisor:
    """Chooses the flight mode. Safety rules override the operator's mode switch.

    Priority (highest first):
      1. critical battery           -> LAND
      2. operator link lost         -> HOVER, then RETURN_HOME (LAND if position unknown)
      3. outside geofence           -> GEOFENCE_RETURN
      4. low battery                -> RETURN_HOME (operator may still take MANUAL control)
      5. operator mode 1            -> MANUAL
      6. operator mode 0            -> PATROL (HOVER if position too uncertain)
    """

    def __init__(self, cfg: SystemConfig):
        self.cfg = cfg
        self.mode = FlightMode.HOVER
        self.link_lost_since: float | None = None
        self.alerts: list[str] = []

    def update(self, t: float, cmd: OperatorCommand | None, nav: NavState,
               battery: float | None, home_reached: bool, landed: bool) -> FlightMode:
        s = self.cfg.safety
        self.alerts = []
        loc_ok = nav.position_sigma <= s.max_position_sigma_m
        link_ok = cmd is not None and (t - cmd.t) <= s.link_timeout_s
        if not loc_ok:
            self.alerts.append(f"POSITION_UNCERTAIN sigma={nav.position_sigma:.1f}m")

        # landing sequence completes
        if self.mode == FlightMode.LAND and landed:
            self.mode = FlightMode.LANDED
        if self.mode == FlightMode.LANDED:
            # only the operator can take off again (manual mode, stick up)
            if link_ok and cmd.mode == 1 and cmd.up > 0.5 and (battery is None or battery > s.battery_rth_fraction):
                self.mode = FlightMode.MANUAL
            return self.mode
        if self.mode == FlightMode.RETURN_HOME and home_reached:
            self.mode = FlightMode.LAND
            return self.mode

        if battery is not None and battery <= s.battery_land_fraction:
            self.alerts.append("BATTERY_CRITICAL")
            self.mode = FlightMode.LAND
            return self.mode

        if not link_ok:
            self.alerts.append("LINK_LOST")
            if self.link_lost_since is None:
                self.link_lost_since = t
            if self.mode in (FlightMode.RETURN_HOME, FlightMode.LAND):
                return self.mode
            if not loc_ok:
                self.mode = FlightMode.LAND
            elif t - self.link_lost_since < s.hover_before_rth_s:
                self.mode = FlightMode.HOVER
            else:
                self.mode = FlightMode.RETURN_HOME
            return self.mode
        self.link_lost_since = None

        if s.geofence and not point_in_polygon(nav.north, nav.east, s.geofence):
            self.alerts.append("GEOFENCE_BREACH")
            self.mode = FlightMode.GEOFENCE_RETURN
            return self.mode

        low_battery = battery is not None and battery <= s.battery_rth_fraction
        if low_battery:
            self.alerts.append("BATTERY_LOW")

        if cmd.mode == 1:
            self.mode = FlightMode.MANUAL
        elif low_battery:
            self.mode = FlightMode.RETURN_HOME
        elif not loc_ok:
            self.alerts.append("AUTONOMY_REFUSED")
            self.mode = FlightMode.HOVER
        else:
            self.mode = FlightMode.PATROL
        return self.mode
