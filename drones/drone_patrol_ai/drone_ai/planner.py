"""Patrol routes for self-fly mode."""
from __future__ import annotations

import math
from dataclasses import dataclass

from .config import CameraConfig, PatrolConfig


@dataclass
class Waypoint:
    north: float
    east: float
    alt: float


def perimeter_route(polygon: list[tuple[float, float]], altitude: float) -> list[Waypoint]:
    """Fly along the boundary of an area (e.g. a fence line)."""
    return [Waypoint(n, e, altitude) for n, e in polygon]


def lawnmower_route(north_min: float, north_max: float, east_min: float, east_max: float,
                    altitude: float, camera: CameraConfig, side_overlap: float) -> list[Waypoint]:
    """Back-and-forth coverage of a rectangle so every point is photographed.

    Lanes run north-south; lane spacing = image cross-track width * (1 - overlap).
    """
    _, width = camera.footprint_m(altitude)
    spacing = max(width * (1.0 - side_overlap), 1.0)
    n_lanes = max(1, math.ceil((east_max - east_min) / spacing) + 1)
    spacing = (east_max - east_min) / (n_lanes - 1) if n_lanes > 1 else 0.0
    route: list[Waypoint] = []
    for i in range(n_lanes):
        e = east_min + i * spacing
        ends = (north_min, north_max) if i % 2 == 0 else (north_max, north_min)
        route += [Waypoint(ends[0], e, altitude), Waypoint(ends[1], e, altitude)]
    return route


class PatrolPlanner:
    def __init__(self, cfg: PatrolConfig, route: list[Waypoint] | None = None):
        self.cfg = cfg
        self.route: list[Waypoint] = route or []
        self.index = 0
        self.laps_completed = 0

    def set_route(self, route: list[Waypoint]) -> None:
        self.route, self.index = list(route), 0

    def current(self, north: float, east: float, alt: float) -> Waypoint | None:
        """Active waypoint, advancing when the drone is within the acceptance radius."""
        if not self.route:
            return None
        wp = self.route[self.index]
        if math.hypot(wp.north - north, wp.east - east) < self.cfg.acceptance_radius \
                and abs(wp.alt - alt) < 2.0 * self.cfg.acceptance_radius:
            if self.index + 1 < len(self.route):
                self.index += 1
            elif self.cfg.loop:
                self.index = 0
                self.laps_completed += 1
            else:
                return None  # route finished -> caller hovers
            wp = self.route[self.index]
        return wp
