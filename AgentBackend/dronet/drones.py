"""What DroNet needs from a drone source, and the area geometry shared by every source.

The drones themselves are flown by fleet.py (Unity scene + fly-brain pilot, see fleet_runner.py).
"""

from __future__ import annotations

import asyncio
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from PIL import Image, ImageDraw

from .config import Config
from .geo import M_PER_DEG_LAT

IMAGE_EXTS = {".jpg", ".jpeg", ".png"}
DIRECTIONS = ["north", "north_east", "east", "south_east", "south", "south_west", "west", "north_west", "center"]
# In scene metres (Unity); the map's metres are cfg.map_scale times as many when the scene is scaled down.
CLAMP_M = 150.0           # waypoints this close outside the drone area go to its edge instead of failing
MIN_BOX_M = 20.0          # smallest patrol box the operator may draw (the Unity scene is a few hundred metres)
FOCUS_RADIUS_M = 40.0     # default half-size of a patrol box around an incident or point


@dataclass
class PhotoEvent:
    photo_id: int
    drone_id: str
    ts: str
    lat: float
    lon: float
    path: Path           # absolute path of the copied photo
    source: str          # original file name / scene object (debug / mock LLM hint)


@dataclass
class Focus:
    """A box the drone patrols instead of the whole area."""
    label: str
    lat_min: float
    lat_max: float
    lon_min: float
    lon_max: float

    def contains(self, lat: float, lon: float) -> bool:
        return self.lat_min <= lat <= self.lat_max and self.lon_min <= lon <= self.lon_max

    def as_dict(self) -> dict:
        return {"label": self.label, "lat_min": round(self.lat_min, 6), "lat_max": round(self.lat_max, 6),
                "lon_min": round(self.lon_min, 6), "lon_max": round(self.lon_max, 6)}


class DroneSource(Protocol):
    photo_queue: asyncio.Queue[PhotoEvent]

    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    def pause(self) -> None: ...
    def resume(self) -> None: ...
    def status(self) -> dict: ...
    def set_focus(self, drone_ids: list[str] | None, focus: Focus | None) -> list[str]: ...
    def recall(self, drone_ids: list[str] | None) -> list[str]: ...
    def set_waypoint(self, drone_ids: list[str] | None, lat: float, lon: float) -> list[str]: ...
    def clear_waypoint(self, drone_ids: list[str] | None) -> list[str]: ...


class AreaMixin:
    """Boxes inside cfg.area: compass parts, a point ± radius, a box drawn on the map."""

    cfg: Config

    def box_focus(self, lat_min: float, lat_max: float, lon_min: float, lon_max: float, label: str) -> Focus:
        """A box drawn by the operator, clipped to the area (at least MIN_BOX_M on each side)."""
        a = self.cfg.area
        lat_min, lat_max = sorted((float(lat_min), float(lat_max)))
        lon_min, lon_max = sorted((float(lon_min), float(lon_max)))
        lat_min, lat_max = max(a.lat_min, lat_min), min(a.lat_max, lat_max)
        lon_min, lon_max = max(a.lon_min, lon_min), min(a.lon_max, lon_max)
        min_m = MIN_BOX_M * self.cfg.map_scale
        min_dlat = min_m / M_PER_DEG_LAT
        min_dlon = min_m / (M_PER_DEG_LAT * math.cos(math.radians((lat_min + lat_max) / 2)))
        if lat_max - lat_min < min_dlat or lon_max - lon_min < min_dlon:
            raise ValueError(f"the patrol area must lie inside the drone area and be at least {min_m:.0f} m "
                             f"wide and high")
        return Focus(label, lat_min, lat_max, lon_min, lon_max)

    def clamp_inside(self, lat: float, lon: float) -> tuple[float, float, bool]:
        """A point just outside the drone area (up to CLAMP_M) moves to the nearest point on its edge, so a click
        next to the edge of the map still works. Returns (lat, lon, moved); farther points stay as they are."""
        a = self.cfg.area
        clat, clon = min(max(lat, a.lat_min), a.lat_max), min(max(lon, a.lon_min), a.lon_max)
        if (clat, clon) == (lat, lon):
            return lat, lon, False
        off_m = math.hypot((lat - clat) * M_PER_DEG_LAT, (lon - clon) * M_PER_DEG_LAT * math.cos(math.radians(clat)))
        return (clat, clon, True) if off_m <= CLAMP_M * self.cfg.map_scale else (lat, lon, False)

    def _check_inside(self, lat: float, lon: float) -> None:
        a = self.cfg.area
        if not (a.lat_min <= lat <= a.lat_max and a.lon_min <= lon <= a.lon_max):
            raise ValueError(f"point {lat:.5f}, {lon:.5f} is outside the drone area "
                             f"({a.lat_min:.5f}-{a.lat_max:.5f}, {a.lon_min:.5f}-{a.lon_max:.5f})")

    def direction_focus(self, direction: str) -> Focus:
        """Part of the area: north = northern third, north_east = NE corner (1/9), center = middle (1/9)."""
        if direction not in DIRECTIONS:
            raise ValueError(f"unknown direction {direction!r}; use one of {DIRECTIONS}")
        a = self.cfg.area
        h, w = (a.lat_max - a.lat_min) / 3, (a.lon_max - a.lon_min) / 3
        lat = (a.lat_min, a.lat_max)
        lon = (a.lon_min, a.lon_max)
        if "north" in direction:
            lat = (a.lat_max - h, a.lat_max)
        if "south" in direction:
            lat = (a.lat_min, a.lat_min + h)
        if "east" in direction:
            lon = (a.lon_max - w, a.lon_max)
        if "west" in direction:
            lon = (a.lon_min, a.lon_min + w)
        if direction == "center":
            lat, lon = (a.lat_min + h, a.lat_max - h), (a.lon_min + w, a.lon_max - w)
        return Focus(direction, lat[0], lat[1], lon[0], lon[1])

    def point_focus(self, lat: float, lon: float, radius_m: float | None, label: str) -> Focus:
        """A box of ±radius_m (map metres; None = the default) around a point; the point must lie inside the area."""
        self._check_inside(lat, lon)
        a = self.cfg.area
        k = self.cfg.map_scale
        radius_m = FOCUS_RADIUS_M * k if radius_m is None else float(radius_m)
        radius_m = max(MIN_BOX_M * k, min(radius_m, 2000.0 * k))
        dlat = radius_m / M_PER_DEG_LAT
        dlon = radius_m / (M_PER_DEG_LAT * math.cos(math.radians(lat)))
        return Focus(label, max(a.lat_min, lat - dlat), min(a.lat_max, lat + dlat),
                     max(a.lon_min, lon - dlon), min(a.lon_max, lon + dlon))


def find_images(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_EXTS)


def make_placeholders(folder: Path) -> None:
    """Draw a few simple synthetic scenes (stand-ins for the mock scene's targets, which have no real pictures)."""
    folder.mkdir(parents=True, exist_ok=True)
    scenes = {
        "placeholder_fire": ((90, 90, 90), [((300, 200, 700, 600), (200, 40, 20)), ((380, 120, 620, 260), (255, 140, 0))]),
        "placeholder_flood": ((60, 110, 200), [((100, 350, 400, 600), (120, 120, 120)), ((550, 300, 900, 600), (150, 150, 150))]),
        "placeholder_collapse": ((170, 160, 140), [((200, 350, 800, 650), (110, 100, 90)), ((300, 250, 450, 400), (80, 75, 70))]),
        "placeholder_traffic": ((70, 70, 70), [((250, 300, 450, 420), (200, 20, 20)), ((420, 320, 640, 440), (20, 60, 200))]),
        "placeholder_none": ((80, 150, 70), [((350, 250, 650, 550), (150, 120, 90))]),
    }
    for name, (bg, rects) in scenes.items():
        img = Image.new("RGB", (1024, 768), bg)
        draw = ImageDraw.Draw(img)
        for box, color in rects:
            draw.rectangle(box, fill=color)
        draw.text((20, 20), f"DroNet placeholder: {name.split('_')[1]}", fill=(255, 255, 255))
        img.save(folder / f"{name}.jpg", quality=85)
