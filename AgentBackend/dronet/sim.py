"""Drone simulator: N drones as asyncio tasks writing telemetry and "sending" photos.

The public surface (start / stop / pause / resume / status / photo_queue) is the
DroneSource interface; a real drone link only has to provide the same thing.
"""

from __future__ import annotations

import asyncio
import logging
import math
import random
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Protocol

from PIL import Image, ImageDraw

from . import config as C
from .config import Config, now_iso
from .geo import M_PER_DEG_LAT, step_towards

log = logging.getLogger(__name__)

IMAGE_EXTS = {".jpg", ".jpeg", ".png"}
BATTERY_DRAIN_PER_S = 0.08   # % per second of flight → ~17 min from 100% to 20%; the return leg fits in 20%
LOW_BATTERY = 20.0
CHARGE_TIME_S = 30.0


@dataclass
class PhotoEvent:
    photo_id: int
    drone_id: str
    ts: str
    lat: float
    lon: float
    path: Path           # absolute path of the copied photo
    source: str          # original file name (debug / mock LLM hint)


class DroneSource(Protocol):
    photo_queue: asyncio.Queue[PhotoEvent]

    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    def pause(self) -> None: ...
    def resume(self) -> None: ...
    def status(self) -> dict: ...
    def set_focus(self, drone_ids: list[str], focus: Focus | None) -> list[str]: ...
    def recall(self, drone_ids: list[str]) -> list[str]: ...


DIRECTIONS = ["north", "north_east", "east", "south_east", "south", "south_west", "west", "north_west", "center"]


@dataclass
class Focus:
    """A box the drone patrols instead of the whole area."""
    label: str
    lat_min: float
    lat_max: float
    lon_min: float
    lon_max: float

    def as_dict(self) -> dict:
        return {"label": self.label, "lat_min": round(self.lat_min, 6), "lat_max": round(self.lat_max, 6),
                "lon_min": round(self.lon_min, 6), "lon_max": round(self.lon_max, 6)}


@dataclass
class Drone:
    id: str
    lat: float
    lon: float
    battery: float = 100.0
    state: str = "flying"            # flying | returning | charging
    target: tuple[float, float] | None = None
    photos_sent: int = 0
    charge_left_s: float = 0.0
    next_photo_in_s: float = 0.0
    last_ts: str = field(default_factory=now_iso)
    focus: Focus | None = None


class Simulator:
    def __init__(self, cfg: Config, conn: sqlite3.Connection):
        self.cfg = cfg
        self.conn = conn
        self.photo_queue: asyncio.Queue[PhotoEvent] = asyncio.Queue()
        self._running = asyncio.Event()
        self._tasks: list[asyncio.Task] = []
        self.drones = [Drone(f"drone-{i + 1}", cfg.base_lat, cfg.base_lon) for i in range(cfg.num_drones)]
        for d in self.drones:
            d.next_photo_in_s = self._photo_interval()

    # ------------------------------------------------------------------ interface
    async def start(self) -> None:
        if self._tasks:
            return
        self._ensure_photos()
        self._running.set()
        self._tasks = [asyncio.create_task(self._fly(d), name=d.id) for d in self.drones]
        log.info("Simulator started with %d drones", len(self.drones))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        log.info("Simulator stopped")

    def pause(self) -> None:
        self._running.clear()
        log.info("Simulator paused")

    def resume(self) -> None:
        self._running.set()
        log.info("Simulator resumed")

    @property
    def paused(self) -> bool:
        return not self._running.is_set()

    def status(self) -> dict:
        return {
            "paused": self.paused,
            "queue": self.photo_queue.qsize(),
            "drones": [
                {"id": d.id, "lat": round(d.lat, 6), "lon": round(d.lon, 6), "battery": round(d.battery, 1),
                 "state": d.state, "photos_sent": d.photos_sent, "ts": d.last_ts,
                 "focus": d.focus.as_dict() if d.focus else None}
                for d in self.drones
            ],
        }

    # ------------------------------------------------------------------ control (operator / LLM)
    def select(self, drone_ids: list[str] | None) -> list[Drone]:
        """Drones by id; None, [] or ["all"] = every drone. Unknown ids raise ValueError."""
        if not drone_ids or "all" in drone_ids:
            return list(self.drones)
        by_id = {d.id: d for d in self.drones}
        unknown = [i for i in drone_ids if i not in by_id]
        if unknown:
            raise ValueError(f"unknown drone(s): {', '.join(unknown)}; available: {', '.join(by_id)}")
        return [by_id[i] for i in drone_ids]

    def set_focus(self, drone_ids: list[str] | None, focus: Focus | None) -> list[str]:
        """Patrol `focus` (None = the whole area again). Takes effect immediately unless returning/charging."""
        drones = self.select(drone_ids)
        for d in drones:
            d.focus = focus
            if d.state == "flying":
                d.target = None          # pick a new waypoint inside the focus right away
        log.info("Focus %s for %s", focus.label if focus else "whole area", [d.id for d in drones])
        return [d.id for d in drones]

    def recall(self, drone_ids: list[str] | None) -> list[str]:
        """Send drones back to base (they charge and then continue with their focus)."""
        drones = [d for d in self.select(drone_ids) if d.state == "flying"]
        for d in drones:
            d.state, d.target = "returning", (self.cfg.base_lat, self.cfg.base_lon)
        log.info("Recalled to base: %s", [d.id for d in drones])
        return [d.id for d in drones]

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

    def point_focus(self, lat: float, lon: float, radius_m: float, label: str) -> Focus:
        """A box of ±radius_m around a point; the point must lie inside the area."""
        a = self.cfg.area
        if not (a.lat_min <= lat <= a.lat_max and a.lon_min <= lon <= a.lon_max):
            raise ValueError(f"point {lat:.5f}, {lon:.5f} is outside the drone area "
                             f"({a.lat_min}-{a.lat_max}, {a.lon_min}-{a.lon_max})")
        radius_m = max(30.0, min(float(radius_m), 2000.0))
        dlat = radius_m / M_PER_DEG_LAT
        dlon = radius_m / (M_PER_DEG_LAT * math.cos(math.radians(lat)))
        return Focus(label, max(a.lat_min, lat - dlat), min(a.lat_max, lat + dlat),
                     max(a.lon_min, lon - dlon), min(a.lon_max, lon + dlon))

    # ------------------------------------------------------------------ internals
    def _photo_interval(self) -> float:
        return random.uniform(self.cfg.photo_interval_min_s, self.cfg.photo_interval_max_s)

    def _random_waypoint(self, focus: Focus | None = None) -> tuple[float, float]:
        a = focus or self.cfg.area
        return random.uniform(a.lat_min, a.lat_max), random.uniform(a.lon_min, a.lon_max)

    async def _fly(self, d: Drone) -> None:
        dt = self.cfg.telemetry_interval_s
        try:
            while True:
                await self._running.wait()
                try:
                    self._tick(d, dt)
                except Exception:
                    log.exception("Drone %s tick failed", d.id)
                await asyncio.sleep(dt)
        except asyncio.CancelledError:
            pass

    def _tick(self, d: Drone, dt: float) -> None:
        if d.state == "charging":
            d.charge_left_s -= dt
            if d.charge_left_s <= 0:
                d.battery, d.state, d.target = 100.0, "flying", None
                log.info("%s recharged, back in the air", d.id)
        else:
            if d.state == "flying" and d.battery < LOW_BATTERY:
                d.state, d.target = "returning", (self.cfg.base_lat, self.cfg.base_lon)
                log.info("%s low battery (%.0f%%), returning to base", d.id, d.battery)
            if d.target is None:
                d.target = self._random_waypoint(d.focus)
            d.lat, d.lon, arrived = step_towards(d.lat, d.lon, *d.target, self.cfg.drone_speed_mps * dt)
            d.battery = max(0.0, d.battery - BATTERY_DRAIN_PER_S * dt)
            if arrived:
                if d.state == "returning":
                    d.state, d.charge_left_s = "charging", CHARGE_TIME_S
                    log.info("%s landed at base, charging for %.0f s", d.id, CHARGE_TIME_S)
                d.target = None

        d.last_ts = now_iso()
        self.conn.execute(
            "INSERT INTO telemetry(drone_id, ts, lat, lon, battery, state) VALUES (?,?,?,?,?,?)",
            (d.id, d.last_ts, d.lat, d.lon, d.battery, d.state),
        )

        if d.state != "charging":
            d.next_photo_in_s -= dt
            if d.next_photo_in_s <= 0:
                d.next_photo_in_s = self._photo_interval()
                self._take_photo(d)

    def _take_photo(self, d: Drone) -> None:
        sources = self._list_photos()
        if not sources:
            log.warning("No photos available, %s skipped a photo", d.id)
            return
        src = random.choice(sources)
        ts = datetime.now()
        dst = C.OUTPUT_PHOTOS / f"{d.id}_{ts:%Y%m%d-%H%M%S}{src.suffix.lower()}"
        shutil.copyfile(src, dst)
        lat, lon, iso = d.lat, d.lon, now_iso()   # position at the moment the photo is taken
        cur = self.conn.execute(
            "INSERT INTO photos(drone_id, ts, lat, lon, path, source) VALUES (?,?,?,?,?,?)",
            (d.id, iso, lat, lon, dst.relative_to(C.OUTPUT_DIR).as_posix(), src.name),
        )
        d.photos_sent += 1
        self.photo_queue.put_nowait(PhotoEvent(cur.lastrowid, d.id, iso, lat, lon, dst, src.name))
        log.info("%s sent photo #%d (%s) at %.5f, %.5f", d.id, cur.lastrowid, src.name, lat, lon)

    def _list_photos(self) -> list[Path]:
        files = _find_images(C.path(self.cfg.photos_dir))
        return files or _find_images(C.OUTPUT_DIR / "placeholders")

    def _ensure_photos(self) -> None:
        photos_dir = C.path(self.cfg.photos_dir)
        if _find_images(photos_dir):
            return
        log.warning("photos_dir %s has no .jpg/.jpeg/.png images - generating placeholder images in %s",
                    photos_dir, C.OUTPUT_DIR / "placeholders")
        make_placeholders(C.OUTPUT_DIR / "placeholders")


def _find_images(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.rglob("*") if p.is_file() and p.suffix.lower() in IMAGE_EXTS)


def make_placeholders(folder: Path) -> None:
    """Draw a few simple synthetic scenes so the pipeline can run without real photos."""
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
