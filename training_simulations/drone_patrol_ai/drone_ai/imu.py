"""Accelerometer / gyroscope output.

If the drone has a real IMU (``SensorFrame.imu_accel`` / ``imu_gyro``) its
readings are passed through unchanged. Otherwise readings are synthesised from
the reported body velocities and yaw rate, assuming level flight:

    a_body = dV/dt + omega x V,  omega = (0, 0, r)  (FRD frame)
    accel  = a_body - g,         g = (0, 0, +9.81)  (FRD: z down)

With V = (forward, right, -up):
    accel_x = d(forward)/dt - r * right
    accel_y = d(right)/dt   + r * forward
    accel_z = -d(up)/dt     - 9.81
    gyro    = (0, 0, r)      roll/pitch rates are NOT observable from the inputs

Synthetic readings are marked ``source="synthetic"`` so the ground station
knows they carry no roll/pitch information. A real IMU is strongly recommended.
"""
from __future__ import annotations

from .types import ImuReading

GRAVITY = 9.80665


class ImuSynthesizer:
    def __init__(self, tau_s: float = 0.15):
        self.tau = tau_s
        self._prev: tuple[float, float, float, float] | None = None  # t, f, r, u
        self._dv = [0.0, 0.0, 0.0]

    def update(self, t: float, forward: float, right: float, up: float, yaw_rate: float,
               measured_accel=None, measured_gyro=None) -> ImuReading:
        if measured_accel is not None and measured_gyro is not None:
            self._prev = (t, forward, right, up)
            return ImuReading(tuple(map(float, measured_accel)), tuple(map(float, measured_gyro)),
                              "measured")

        if self._prev is not None:
            dt = t - self._prev[0]
            if dt > 1e-6:
                raw = ((forward - self._prev[1]) / dt,
                       (right - self._prev[2]) / dt,
                       (up - self._prev[3]) / dt)
                alpha = dt / (self.tau + dt)  # first-order low-pass on the derivative
                self._dv = [d + alpha * (r - d) for d, r in zip(self._dv, raw)]
        self._prev = (t, forward, right, up)

        dfwd, dright, dup = self._dv
        accel = (dfwd - yaw_rate * right,
                 dright + yaw_rate * forward,
                 -dup - GRAVITY)
        return ImuReading(accel, (0.0, 0.0, float(yaw_rate)), "synthetic")
