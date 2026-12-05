"""Tiny geo helpers (spherical earth is fine at city scale)."""

from __future__ import annotations

import math

EARTH_R = 6_371_000.0
M_PER_DEG_LAT = 111_320.0


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_R * math.asin(math.sqrt(a))


def step_towards(lat: float, lon: float, tlat: float, tlon: float, meters: float) -> tuple[float, float, bool]:
    """Move up to `meters` from (lat, lon) towards (tlat, tlon). Returns (lat, lon, arrived)."""
    dist = haversine_m(lat, lon, tlat, tlon)
    if dist <= meters or dist == 0:
        return tlat, tlon, True
    f = meters / dist
    return lat + (tlat - lat) * f, lon + (tlon - lon) * f, False
