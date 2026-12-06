"""Camera model, visual odometry, capture scheduling and detection hooks.

Assumes a nadir (straight-down) camera with the top of the image towards the
drone's nose. Pixel coordinates: column x to the right, row y downwards.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol

import numpy as np

from .config import CameraConfig, EstimatorConfig, PatrolConfig
from .geo import LocalTangentPlane, body_to_world
from .types import Detection, NavState


# ----------------------------------------------------------------- geometry
class CameraModel:
    def __init__(self, cfg: CameraConfig):
        self.cfg = cfg
        self.f = cfg.focal_px
        self.cx = (cfg.width_px - 1) / 2.0
        self.cy = (cfg.height_px - 1) / 2.0

    def pixel_to_body(self, col: float, row: float, altitude: float) -> tuple[float, float]:
        """Ground offset (forward, right) in metres of a pixel, flat ground, level drone."""
        return (self.cy - row) * altitude / self.f, (col - self.cx) * altitude / self.f

    def pixel_to_world(self, col: float, row: float, nav: NavState) -> tuple[float, float]:
        fwd, right = self.pixel_to_body(col, row, max(nav.alt, 0.0))
        dn, de = body_to_world(fwd, right, nav.heading)
        return nav.north + dn, nav.east + de

    def footprint(self, nav: NavState) -> list[tuple[float, float]]:
        w, h = self.cfg.width_px - 1, self.cfg.height_px - 1
        return [self.pixel_to_world(c, r, nav) for c, r in ((0, 0), (w, 0), (w, h), (0, h))]


def georeference(detections: list[Detection], nav: NavState, cam: CameraModel,
                 ltp: LocalTangentPlane | None) -> list[Detection]:
    for d in detections:
        x0, y0, x1, y1 = d.bbox
        d.north, d.east = cam.pixel_to_world((x0 + x1) / 2.0, (y0 + y1) / 2.0, nav)
        if ltp is not None:
            d.lat, d.lon = ltp.to_geodetic(d.north, d.east)
    return detections


# ---------------------------------------------------------- visual odometry
def to_gray(img: np.ndarray) -> np.ndarray:
    g = img.astype(np.float32)
    if g.ndim == 3:
        g = g[..., :3] @ np.array([0.299, 0.587, 0.114], dtype=np.float32)
    return g


def phase_correlation(a: np.ndarray, b: np.ndarray) -> tuple[float, float, float]:
    """Translation (d_row, d_col) such that b(p) ~= a(p - d), plus a confidence score.

    The confidence is the correlation peak height over the surface's std-dev.
    """
    win = np.outer(np.hanning(a.shape[0]), np.hanning(a.shape[1])).astype(np.float32)
    A = np.fft.fft2((a - a.mean()) * win)
    B = np.fft.fft2((b - b.mean()) * win)
    R = np.conj(A) * B
    R /= np.abs(R) + 1e-9
    r = np.fft.ifft2(R).real
    pr, pc = np.unravel_index(int(np.argmax(r)), r.shape)
    peak = r[pr, pc]
    confidence = float((peak - r.mean()) / (r.std() + 1e-12))

    def subpixel(m1: float, c0: float, p1: float) -> float:
        den = m1 - 2 * c0 + p1
        return 0.0 if abs(den) < 1e-12 else 0.5 * (m1 - p1) / den

    H, W = r.shape
    dr = pr + subpixel(r[(pr - 1) % H, pc], peak, r[(pr + 1) % H, pc])
    dc = pc + subpixel(r[pr, (pc - 1) % W], peak, r[pr, (pc + 1) % W])
    if dr > H / 2:
        dr -= H
    if dc > W / 2:
        dc -= W
    return float(dr), float(dc), confidence


@dataclass
class VoMeasurement:
    forward_velocity: float
    right_velocity: float
    sigma: float  # m/s
    confidence: float


class VisualOdometry:
    """Ground velocity from consecutive nadir frames (image registration).

    Gives a second, independent velocity source that keeps dead-reckoning drift
    low when GPS is unavailable or jammed.
    """

    def __init__(self, cam: CameraModel, cfg: EstimatorConfig, max_side: int = 128):
        self.cam, self.cfg, self.max_side = cam, cfg, max_side
        self._prev: np.ndarray | None = None
        self._prev_t = 0.0
        self._prev_heading = 0.0
        self._scale = 1

    def _prep(self, img: np.ndarray) -> np.ndarray:
        g = to_gray(img)
        self._scale = max(1, int(math.ceil(max(g.shape) / self.max_side)))
        if self._scale > 1:
            s = self._scale
            h, w = (g.shape[0] // s) * s, (g.shape[1] // s) * s
            g = g[:h, :w].reshape(h // s, s, w // s, s).mean(axis=(1, 3))
        return g

    def update(self, t: float, img: np.ndarray, altitude: float, heading: float
               ) -> VoMeasurement | None:
        g = self._prep(img)
        prev, prev_t, prev_heading = self._prev, self._prev_t, self._prev_heading
        self._prev, self._prev_t, self._prev_heading = g, t, heading
        if prev is None or prev.shape != g.shape or altitude < self.cfg.vo_min_altitude:
            return None
        dt = t - prev_t
        if dt <= 1e-3 or dt > 1.0:
            return None
        if abs(math.remainder(heading - prev_heading, 2 * math.pi)) > self.cfg.vo_max_yaw_change:
            return None  # registration is translation-only

        d_row, d_col, conf = phase_correlation(prev, g)
        if conf < self.cfg.vo_min_confidence:
            return None
        m_per_px = altitude / self.cam.f * self._scale
        # Scene features move opposite to the drone: forward flight -> features move down.
        fwd = d_row * m_per_px / dt
        right = -d_col * m_per_px / dt
        sigma = self.cfg.vo_sigma_px * m_per_px / dt * math.sqrt(2.0)
        return VoMeasurement(fwd, right, sigma, conf)


# ------------------------------------------------------------ image capture
class CaptureScheduler:
    """Decides when a photo is sent: by distance flown (for overlap) or by time."""

    def __init__(self, cam_cfg: CameraConfig, patrol_cfg: PatrolConfig):
        self.cam_cfg, self.cfg = cam_cfg, patrol_cfg
        self._last_t: float | None = None
        self._last_pos = (0.0, 0.0)

    def should_capture(self, nav: NavState) -> bool:
        if self._last_t is None:
            return self._mark(nav)
        dt = nav.t - self._last_t
        if dt < self.cfg.min_capture_interval_s:
            return False
        along_track, _ = self.cam_cfg.footprint_m(max(nav.alt, 1.0))
        spacing = along_track * (1.0 - self.cfg.forward_overlap)
        dist = math.hypot(nav.north - self._last_pos[0], nav.east - self._last_pos[1])
        if dist >= spacing or dt >= self.cfg.max_capture_interval_s:
            return self._mark(nav)
        return False

    def _mark(self, nav: NavState) -> bool:
        self._last_t, self._last_pos = nav.t, (nav.north, nav.east)
        return True


# --------------------------------------------------------------- detection
class Detector(Protocol):
    """Plug in any onboard model (e.g. a YOLO/RT-DETR network exported to ONNX/TensorRT)."""

    def detect(self, image: np.ndarray) -> list[Detection]: ...


class NullDetector:
    def detect(self, image: np.ndarray) -> list[Detection]:
        return []


class ChangeDetector:
    """Toy example detector: flags image blocks much brighter than the frame average.

    Replace with a trained model for people / vehicles / fire / intrusions.
    """

    def __init__(self, block: int = 16, z_threshold: float = 4.0, label: str = "anomaly"):
        self.block, self.z, self.label = block, z_threshold, label

    def detect(self, image: np.ndarray) -> list[Detection]:
        g = to_gray(image)
        b = self.block
        h, w = (g.shape[0] // b) * b, (g.shape[1] // b) * b
        blocks = g[:h, :w].reshape(h // b, b, w // b, b).mean(axis=(1, 3))
        z = (blocks - blocks.mean()) / (blocks.std() + 1e-6)
        out = []
        for r, c in zip(*np.nonzero(z > self.z)):
            out.append(Detection(self.label, float(min(1.0, z[r, c] / (2 * self.z))),
                                 (int(c * b), int(r * b), int((c + 1) * b), int((r + 1) * b))))
        return out
