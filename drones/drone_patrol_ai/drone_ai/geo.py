"""Frames, angle helpers and the local tangent plane."""
from __future__ import annotations

import math

import numpy as np

EARTH_RADIUS_M = 6_378_137.0


def wrap_angle(a: float) -> float:
    """Wrap to (-pi, pi]."""
    a = (a + math.pi) % (2.0 * math.pi) - math.pi
    return math.pi if a == -math.pi else a


def body_to_world(forward: float, right: float, heading: float) -> tuple[float, float]:
    """Rotate a horizontal body vector into (north, east)."""
    c, s = math.cos(heading), math.sin(heading)
    return forward * c - right * s, forward * s + right * c


def world_to_body(north: float, east: float, heading: float) -> tuple[float, float]:
    """Rotate a (north, east) vector into body (forward, right)."""
    c, s = math.cos(heading), math.sin(heading)
    return north * c + east * s, -north * s + east * c


class LocalTangentPlane:
    """Equirectangular projection around an origin.

    Accurate to well under a metre within ~10 km of the origin, which is ample
    for a patrol area. Use a proper ENU/UTM conversion for larger areas.
    ``offset`` lets the origin be anchored so that a GPS fix taken after
    take-off maps onto the already-estimated local position.
    """

    def __init__(self, lat0: float, lon0: float, alt0: float = 0.0,
                 offset_north: float = 0.0, offset_east: float = 0.0):
        self.lat0, self.lon0, self.alt0 = lat0, lon0, alt0
        self.offset_north, self.offset_east = offset_north, offset_east
        self._cos_lat0 = math.cos(math.radians(lat0))

    def to_local(self, lat: float, lon: float) -> tuple[float, float]:
        n = math.radians(lat - self.lat0) * EARTH_RADIUS_M
        e = math.radians(lon - self.lon0) * EARTH_RADIUS_M * self._cos_lat0
        return n + self.offset_north, e + self.offset_east

    def to_geodetic(self, north: float, east: float) -> tuple[float, float]:
        n, e = north - self.offset_north, east - self.offset_east
        lat = self.lat0 + math.degrees(n / EARTH_RADIUS_M)
        lon = self.lon0 + math.degrees(e / (EARTH_RADIUS_M * self._cos_lat0))
        return lat, lon


def point_in_polygon(n: float, e: float, poly: list[tuple[float, float]]) -> bool:
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        ni, ei = poly[i]
        nj, ej = poly[j]
        if (ei > e) != (ej > e):
            n_cross = ni + (e - ei) * (nj - ni) / (ej - ei)
            if n < n_cross:
                inside = not inside
        j = i
    return inside


def clamp(x: float, lo: float, hi: float) -> float:
    return lo if x < lo else hi if x > hi else x


def norm2(n: float, e: float) -> float:
    return float(np.hypot(n, e))
