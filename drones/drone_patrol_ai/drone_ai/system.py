"""DroneAI: the onboard loop that ties everything together.

Call :meth:`DroneAI.step` once per sensor frame (typically 10-50 Hz). It returns
the velocity setpoint for the flight controller and the packets to downlink.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

from .config import SystemConfig
from .control import (
    ManualController,
    SafetySupervisor,
    SetpointShaper,
    WaypointFollower,
    geofence_brake,
    limit_altitude,
    position_hold,
)
from .estimator import NavigationEKF
from .geo import LocalTangentPlane
from .imu import ImuSynthesizer
from .planner import PatrolPlanner, Waypoint, lawnmower_route, perimeter_route
from .telemetry import Transport
from .types import (
    FlightMode,
    ImagePacket,
    NavState,
    OperatorCommand,
    SensorFrame,
    TelemetryPacket,
    VelocitySetpoint,
)
from .vision import CameraModel, CaptureScheduler, Detector, NullDetector, VisualOdometry, georeference


@dataclass
class StepOutput:
    setpoint: VelocitySetpoint
    mode: FlightMode
    nav: NavState
    telemetry: TelemetryPacket | None = None
    image: ImagePacket | None = None
    alerts: list[str] = field(default_factory=list)


class DroneAI:
    def __init__(self, cfg: SystemConfig | None = None, detector: Detector | None = None,
                 transport: Transport | None = None, initial_heading: float = 0.0,
                 pilot=None):
        """pilot: optional learned controller for PATROL mode (e.g. flybrain.pilot.FlyBrainPilot)
        with ``act(frame, nav, waypoint) -> VelocitySetpoint``. Safety logic, limits and
        all other modes stay classical."""
        self.cfg = cfg or SystemConfig()
        self.pilot = pilot
        self.detector = detector or NullDetector()
        self.transport = transport
        self.camera = CameraModel(self.cfg.camera)

        self.ekf = NavigationEKF(self.cfg.estimator, heading=initial_heading)
        self.vo = VisualOdometry(self.camera, self.cfg.estimator)
        self.imu = ImuSynthesizer(self.cfg.imu_derivative_tau_s)
        self.ltp: LocalTangentPlane | None = None
        self.home_alt_msl: float | None = None

        self.planner = PatrolPlanner(self.cfg.patrol)
        self.follower = WaypointFollower(self.cfg.limits, self.cfg.patrol)
        self.manual = ManualController(self.cfg)
        self.shaper = SetpointShaper(self.cfg.limits)
        self.supervisor = SafetySupervisor(self.cfg)
        self.capture = CaptureScheduler(self.cfg.camera, self.cfg.patrol)

        self.home = (0.0, 0.0)
        self._last_t: float | None = None
        self._last_cmd: OperatorCommand | None = None
        self._last_tel_t = -1e9
        self._hold: tuple[float, float, float] | None = None
        self._prev_mode: FlightMode | None = None
        self._img_seq = 0
        self._vel_window: list[tuple[float, float]] = []

    # ------------------------------------------------------------- mission API
    def set_patrol_route(self, route: list[Waypoint]) -> None:
        self.planner.set_route(route)

    def set_patrol_area(self, north_min: float, north_max: float, east_min: float,
                        east_max: float, altitude: float | None = None) -> list[Waypoint]:
        alt = altitude or self.cfg.patrol.altitude
        route = lawnmower_route(north_min, north_max, east_min, east_max, alt,
                                self.cfg.camera, self.cfg.patrol.side_overlap)
        self.planner.set_route(route)
        return route

    def set_patrol_perimeter(self, polygon: list[tuple[float, float]],
                             altitude: float | None = None) -> list[Waypoint]:
        route = perimeter_route(polygon, altitude or self.cfg.patrol.altitude)
        self.planner.set_route(route)
        return route

    # -------------------------------------------------------------- main loop
    def step(self, frame: SensorFrame, cmd: OperatorCommand | None = None) -> StepOutput:
        if cmd is not None:
            self._last_cmd = cmd
        dt = 0.0 if self._last_t is None else max(0.0, frame.t - self._last_t)
        self._last_t = frame.t

        nav, vel = self._estimate(frame, dt)
        imu = self.imu.update(frame.t, frame.forward_velocity, frame.lateral_velocity,
                              frame.vertical_velocity, frame.yaw_rate,
                              frame.imu_accel, frame.imu_gyro)

        mode = self.supervisor.update(frame.t, self._last_cmd, nav, frame.battery_fraction,
                                      home_reached=self._home_reached(nav),
                                      landed=nav.alt < 0.3)
        setpoint = self.shaper.apply(self._control(mode, nav, frame), dt)
        alerts = list(self.supervisor.alerts)
        self._prev_mode = mode

        out = StepOutput(setpoint, mode, nav, alerts=alerts)
        if frame.t - self._last_tel_t >= 1.0 / self.cfg.telemetry_rate_hz - 1e-9:
            self._last_tel_t = frame.t
            out.telemetry = TelemetryPacket(frame.t, mode, imu, nav, vel, setpoint,
                                            frame.battery_fraction, alerts)
        if frame.image is not None and mode != FlightMode.LANDED and self.capture.should_capture(nav):
            out.image = self._make_image_packet(frame, nav, imu, mode)

        if self.transport is not None:
            for pkt in (out.telemetry, out.image):
                if pkt is not None:
                    self.transport.send(pkt)
        return out

    # -------------------------------------------------------------- internals
    def _estimate(self, frame: SensorFrame, dt: float):
        c = self.cfg.estimator
        fwd, right = frame.forward_velocity, frame.lateral_velocity
        if self._last_tel_t < -1e8 and frame.altitude_agl is not None:
            # first frame: start from the measured height (the system may boot in the air,
            # e.g. after a companion-computer restart); otherwise the outlier gate would
            # reject every later altitude reading
            self.ekf.x[2] = frame.altitude_agl
        self.ekf.predict(dt, fwd, right, frame.vertical_velocity, frame.yaw_rate)

        source = "reported(bias-corrected)"
        if c.use_visual_odometry and frame.image is not None:
            alt = frame.altitude_agl if frame.altitude_agl is not None else float(self.ekf.x[2])
            vo = self.vo.update(frame.t, frame.image, alt, float(self.ekf.x[3]))
            if vo is not None:
                # compare with the reported velocity averaged over the same frame interval
                rep = self._vel_window_mean()
                if self.ekf.update_velocity(rep, (vo.forward_velocity, vo.right_velocity), vo.sigma):
                    source = "reported+visual"
            self._vel_window = []
        self._vel_window.append((fwd, right))

        if frame.heading is not None:
            self.ekf.update_heading(frame.heading)
        if frame.altitude_agl is not None:
            self.ekf.update_altitude(frame.altitude_agl)
        if frame.gps is not None:
            g = frame.gps
            if self.ltp is None:
                # anchor the geodetic frame so this fix lands on the current estimate
                self.ltp = LocalTangentPlane(g.lat, g.lon, g.alt_msl,
                                             float(self.ekf.x[0]), float(self.ekf.x[1]))
                self.home_alt_msl = g.alt_msl - float(self.ekf.x[2])
            n, e = self.ltp.to_local(g.lat, g.lon)
            self.ekf.update_position(n, e, g.h_acc)
            if frame.altitude_agl is None:
                self.ekf.update_altitude(g.alt_msl - self.home_alt_msl, 4.0)

        nav = self.ekf.state(frame.t)
        nav.velocity_source = source
        if self.ltp is not None:
            nav.lat, nav.lon = self.ltp.to_geodetic(nav.north, nav.east)
            nav.absolute = True
        bf, br = self.ekf.velocity_bias
        return nav, (fwd - bf, right - br, frame.vertical_velocity, frame.yaw_rate)

    def _vel_window_mean(self) -> tuple[float, float]:
        if not self._vel_window:
            return 0.0, 0.0
        a = np.mean(self._vel_window, axis=0)
        return float(a[0]), float(a[1])

    def _home_reached(self, nav: NavState) -> bool:
        return math.hypot(nav.north - self.home[0], nav.east - self.home[1]) \
            < self.cfg.patrol.acceptance_radius

    def _control(self, mode: FlightMode, nav: NavState, frame: SensorFrame) -> VelocitySetpoint:
        L, S = self.cfg.limits, self.cfg.safety
        if mode == FlightMode.HOVER and (self._prev_mode != FlightMode.HOVER or self._hold is None):
            self._hold = (nav.north, nav.east, nav.alt)  # freeze the spot to hold

        if mode == FlightMode.MANUAL:
            sp = self.manual.compute(self._last_cmd) if self._last_cmd else VelocitySetpoint()
            sp = geofence_brake(sp, nav, S)
            return limit_altitude(sp, nav, L, enforce_min=False)

        if mode == FlightMode.PATROL:
            wp = self.planner.current(nav.north, nav.east, nav.alt)
            if wp is None:  # no route / route finished: hold here at patrol altitude
                wp = Waypoint(nav.north, nav.east, self.cfg.patrol.altitude)
            if self.pilot is not None:
                sp = self.pilot.act(frame, nav, wp)
            else:
                sp = self.follower.compute(nav, wp, self.cfg.patrol.speed)
            return limit_altitude(sp, nav, L, enforce_min=True)

        if mode == FlightMode.HOVER:
            if nav.position_sigma > S.max_position_sigma_m:
                return VelocitySetpoint()  # position unknown: just stop
            return position_hold(nav, self._hold, L)

        if mode in (FlightMode.RETURN_HOME, FlightMode.GEOFENCE_RETURN):
            target_alt = max(S.rth_altitude, nav.alt) if mode == FlightMode.RETURN_HOME else nav.alt
            target_alt = min(target_alt, L.max_altitude)
            if nav.alt < target_alt - 2.0:  # climb first, then fly home
                wp = Waypoint(nav.north, nav.east, target_alt)
            else:
                wp = Waypoint(self.home[0], self.home[1], target_alt)
            sp = self.follower.compute(nav, wp, self.cfg.patrol.speed, face_travel=True)
            return limit_altitude(sp, nav, L, enforce_min=True)

        if mode == FlightMode.LAND:
            speed = S.land_speed if nav.alt > 3.0 else 0.4
            return VelocitySetpoint(0.0, 0.0, -speed, 0.0)

        return VelocitySetpoint()  # LANDED

    def _make_image_packet(self, frame: SensorFrame, nav: NavState, imu, mode) -> ImagePacket:
        self._img_seq += 1
        footprint = self.camera.footprint(nav)
        footprint_ll = [self.ltp.to_geodetic(n, e) for n, e in footprint] if self.ltp else None
        dets = georeference(self.detector.detect(frame.image), nav, self.camera, self.ltp)
        return ImagePacket(frame.t, self._img_seq, frame.image, nav, imu, mode,
                           footprint, footprint_ll, dets)
