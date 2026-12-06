"""Extended Kalman filter for position, heading and velocity-sensor bias.

State x = [north, east, alt, heading, bias_forward, bias_right].

Prediction uses the body velocities (forward, right, up) and yaw rate the drone
already reports, corrected by the estimated bias - dead reckoning, whose error
grows roughly linearly with time/distance (much better than double-integrating
raw accelerometer data, whose error grows with time squared).

Corrections, whenever available:
* GPS              -> north, east (also calibrates heading and velocity bias)
* rangefinder/baro -> alt
* magnetometer     -> heading
* visual odometry  -> velocity bias (reported velocity - optical ground velocity)

Because bias is learnt while GPS/VO are healthy, dead reckoning stays
calibrated through GPS outages (jamming, urban canyons).
"""
from __future__ import annotations

import math

import numpy as np

from .config import EstimatorConfig
from .geo import wrap_angle
from .types import NavState

N_STATES = 6

class NavigationEKF:
    def __init__(self, cfg: EstimatorConfig, north: float = 0.0, east: float = 0.0,
                 alt: float = 0.0, heading: float = 0.0):
        self.cfg = cfg
        self.x = np.array([north, east, alt, wrap_angle(heading), 0.0, 0.0], dtype=float)
        self.P = np.diag([
            cfg.initial_position_sigma ** 2,
            cfg.initial_position_sigma ** 2,
            cfg.initial_altitude_sigma ** 2,
            cfg.initial_heading_sigma ** 2,
            cfg.initial_velocity_bias_sigma ** 2,
            cfg.initial_velocity_bias_sigma ** 2,
        ])
        self.rejected_updates = 0

    # ---------------------------------------------------------------- predict
    def predict(self, dt: float, forward: float, right: float, up: float, yaw_rate: float) -> None:
        if dt <= 0.0:
            return
        c = self.cfg
        n, e, a, psi, bf, br = self.x
        f, r = forward - bf, right - br  # bias-corrected body velocity
        cp, sp = math.cos(psi), math.sin(psi)

        self.x = np.array([
            n + (f * cp - r * sp) * dt,
            e + (f * sp + r * cp) * dt,
            a + up * dt,
            wrap_angle(psi + yaw_rate * dt),
            bf,
            br,
        ])

        F = np.eye(N_STATES)
        F[0, 3] = (-f * sp - r * cp) * dt
        F[1, 3] = (f * cp - r * sp) * dt
        F[0, 4], F[0, 5] = -cp * dt, sp * dt
        F[1, 4], F[1, 5] = -sp * dt, -cp * dt

        # Residual (un-modelled) velocity errors are slowly varying, not white,
        # so they are modelled as a random walk on position with spectral density
        # sigma^2 * tau_c. This keeps error growth independent of the loop rate.
        Gr = np.array([
            [cp, -sp, 0.0, 0.0],
            [sp, cp, 0.0, 0.0],
            [0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 1.0],
        ])
        Qu = np.diag([c.sigma_forward_velocity ** 2, c.sigma_lateral_velocity ** 2,
                      c.sigma_vertical_velocity ** 2, c.sigma_yaw_rate ** 2])
        Q = np.zeros((N_STATES, N_STATES))
        Q[:4, :4] = Gr @ Qu @ Gr.T * dt * c.velocity_error_correlation_s
        Q[4, 4] = Q[5, 5] = c.velocity_bias_random_walk ** 2 * dt
        self.P = F @ self.P @ F.T + Q
        self.P = 0.5 * (self.P + self.P.T)

    # ---------------------------------------------------------------- updates
    def _update(self, z: np.ndarray, H: np.ndarray, R: np.ndarray, gate: float,
                angle_rows: tuple[int, ...] = ()) -> bool:
        y = z - H @ self.x
        for i in angle_rows:
            y[i] = wrap_angle(y[i])
        S = H @ self.P @ H.T + R
        S_inv = np.linalg.inv(S)
        if float(y @ S_inv @ y) > gate:
            self.rejected_updates += 1
            return False
        K = self.P @ H.T @ S_inv
        self.x = self.x + K @ y
        self.x[3] = wrap_angle(self.x[3])
        I_KH = np.eye(N_STATES) - K @ H
        self.P = I_KH @ self.P @ I_KH.T + K @ R @ K.T  # Joseph form, numerically stable
        return True

    def _row(self, *idx: int) -> np.ndarray:
        H = np.zeros((len(idx), N_STATES))
        for k, i in enumerate(idx):
            H[k, i] = 1.0
        return H

    def update_position(self, north: float, east: float, sigma: float | None = None) -> bool:
        s = sigma if sigma else self.cfg.sigma_gps_m
        return self._update(np.array([north, east]), self._row(0, 1), np.eye(2) * s * s,
                            self.cfg.gate_position)

    def update_altitude(self, alt: float, sigma: float | None = None) -> bool:
        s = sigma if sigma else self.cfg.sigma_altitude_m
        return self._update(np.array([alt]), self._row(2), np.array([[s * s]]), self.cfg.gate_scalar)

    def update_heading(self, heading: float, sigma: float | None = None) -> bool:
        s = sigma if sigma else self.cfg.sigma_heading
        return self._update(np.array([heading]), self._row(3), np.array([[s * s]]),
                            self.cfg.gate_scalar, angle_rows=(0,))

    def update_velocity(self, reported: tuple[float, float], measured: tuple[float, float],
                        sigma: float) -> bool:
        """An independent ground-velocity measurement (e.g. visual odometry).

        reported - measured observes the bias of the reported velocity.
        """
        z = np.array([reported[0] - measured[0], reported[1] - measured[1]])
        return self._update(z, self._row(4, 5), np.eye(2) * sigma * sigma, self.cfg.gate_position)

    # ------------------------------------------------------------------ state
    @property
    def velocity_bias(self) -> tuple[float, float]:
        return float(self.x[4]), float(self.x[5])

    def state(self, t: float) -> NavState:
        return NavState(t=t, north=float(self.x[0]), east=float(self.x[1]),
                        alt=float(self.x[2]), heading=float(self.x[3]), cov=self.P[:4, :4].copy())
