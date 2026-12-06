"""The drone fleet: DroNet's drones flown in the Unity scene by the fly-brain pilot.

fleet_runner.py does the flying in a child process (a Python with numpy + torch; the agent's venv needs neither).
This side translates between the operator's world (drone ids, lat/lon, patrol boxes) and the scene's metres and
writes telemetry. It also decides when each drone takes a photo with its camera.
- The vision model gets every photo and alone decides whether it shows an incident.
- Photos are rationed so the model always has work but no backlog: the drone that has flown farthest since its
  last photo goes next.
- Unity also says which search targets (car crash, person, ...) were really in the picture. That ground truth is
  never shown to the model; it only scores the model's answers (vision_eval).

Georeference: cfg.georef[scene] places a scene on the real map (anchor point, scale, heading). A scene without
one has its bounds' centre pinned to cfg.world_origin_lat / world_origin_lon at 1:1, north = +z. The drone area
(cfg.area) and the base become the scene's bounds and launch pad once the scene is connected.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import random
import shutil
import sqlite3
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from PIL import Image

from . import config as C
from .config import Area, Config, now_iso
from .drones import AreaMixin, Focus, PhotoEvent, find_images, make_placeholders
from .geo import M_PER_DEG_LAT

log = logging.getLogger(__name__)

RUNNER = Path(__file__).with_name("fleet_runner.py")
FINDS_DIR = C.OUTPUT_DIR / "finds"
CAMERA_DIR = C.OUTPUT_DIR / "camera"          # raw photos from the runner, moved to output/photos
EVAL_PATH = C.OUTPUT_DIR / "vision_eval.jsonl"
PHOTO_TIMEOUT_S = 15.0
MIN_PHOTO_AGL = 8.0
MOCK_KINDS = ["fire", "collapse", "flood", "traffic"]       # the mock scene's "Target j" -> a stand-in picture
RESTART_DELAY_S = 3.0


class Georef:
    """Unity metres (x, z) <-> lat/lon (equirectangular, fine at city scale). Unity point (x0, z0) lies at
    (lat0, lon0); one Unity metre is `scale` real metres and Unity +z points to compass heading `heading_deg`
    (+x is 90 degrees clockwise from it, as seen from above)."""

    def __init__(self, lat0: float, lon0: float, x0: float = 0.0, z0: float = 0.0, scale: float = 1.0,
                 heading_deg: float = 0.0):
        self.lat0, self.lon0, self.x0, self.z0, self.scale = lat0, lon0, x0, z0, scale
        self.m_lon = M_PER_DEG_LAT * math.cos(math.radians(lat0))
        h = math.radians(heading_deg)
        self.cos, self.sin = math.cos(h), math.sin(h)

    def latlon(self, x: float, z: float) -> tuple[float, float]:
        dx, dz = (x - self.x0) * self.scale, (z - self.z0) * self.scale
        east, north = dx * self.cos + dz * self.sin, dz * self.cos - dx * self.sin
        return self.lat0 + north / M_PER_DEG_LAT, self.lon0 + east / self.m_lon

    def metres(self, lat: float, lon: float) -> tuple[float, float]:
        """-> Unity (x, z)"""
        east, north = (lon - self.lon0) * self.m_lon, (lat - self.lat0) * M_PER_DEG_LAT
        return (self.x0 + (east * self.cos - north * self.sin) / self.scale,
                self.z0 + (east * self.sin + north * self.cos) / self.scale)

    def box(self, x0: float, x1: float, z0: float, z1: float) -> tuple[float, float, float, float]:
        """Unity box -> (lat_min, lat_max, lon_min, lon_max) around its corners."""
        pts = [self.latlon(x, z) for x in (x0, x1) for z in (z0, z1)]
        return min(p[0] for p in pts), max(p[0] for p in pts), min(p[1] for p in pts), max(p[1] for p in pts)


@dataclass
class FleetDrone:
    id: str
    index: int
    lat: float
    lon: float
    battery: float = 100.0
    state: str = "waiting"           # waiting (no scene yet) | flying | returning | charging
    phase: str = ""                  # runner phase: landed | takeoff | flying | landing
    agl: float = 0.0
    speed: float = 0.0
    pilot: str = "-"                 # flybrain | expert (safety supervisor) | -
    photos_sent: int = 0
    last_ts: str = field(default_factory=now_iso)
    focus: Focus | None = None
    waypoint: tuple[float, float] | None = None   # operator waypoint (lat, lon)
    target: dict | None = None


class Fleet(AreaMixin):
    def __init__(self, cfg: Config, conn: sqlite3.Connection, notify: Callable[[str], None] | None = None):
        self.cfg = cfg
        self.conn = conn
        self.notify = notify or (lambda msg: None)
        self.photo_queue: asyncio.Queue[PhotoEvent] = asyncio.Queue()
        self.geo = Georef(cfg.world_origin_lat, cfg.world_origin_lon)
        self.drones = [FleetDrone(f"drone-{i + 1}", i, cfg.base_lat, cfg.base_lon) for i in range(cfg.num_drones)]
        self.backend = "starting"        # starting | waiting | unity | mock | offline
        self.scene: str | None = None
        self.pilot_kind: str | None = None
        self.error: str | None = None
        self.crashes = 0
        self.finds = 0
        self._paused = False
        self._proc: asyncio.subprocess.Process | None = None
        self._task: asyncio.Task | None = None
        self._stopping = False
        self._last_telemetry = 0.0
        self._python: str | None = None
        self._photo_task: asyncio.Task | None = None
        self._requested: dict[int, float] = {}            # drone index -> monotonic time of the photo request
        self._last_shot: dict[int, tuple[float, float]] = {}   # drone index -> (east, north) of its last photo
        self._pos_m: dict[int, tuple[float, float]] = {}
        self.photos_ok = True
        self.truth: dict[int, list[str]] = {}             # photo id -> search targets really in the picture
        self.rejected: dict[int, list[str]] = {}          # photo id -> targets in view that did not count (debugging)
        self.eval = {"tp": 0, "fp": 0, "fn": 0, "tn": 0}

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        if self._task:
            return
        self._stopping = False
        FINDS_DIR.mkdir(parents=True, exist_ok=True)
        CAMERA_DIR.mkdir(parents=True, exist_ok=True)
        self._task = asyncio.create_task(self._supervise(), name="fleet")
        self._photo_task = asyncio.create_task(self._schedule_photos(), name="fleet-photos")

    async def stop(self) -> None:
        self._stopping = True
        proc = self._proc
        if proc and proc.returncode is None:
            try:
                proc.stdin.write(b'{"cmd": "quit"}\n')
                await proc.stdin.drain()
                await asyncio.wait_for(proc.wait(), timeout=3)
            except Exception:
                proc.terminate()
                try:
                    await asyncio.wait_for(proc.wait(), timeout=3)
                except asyncio.TimeoutError:
                    proc.kill()
        for task in (self._task, self._photo_task):
            if task:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        self._task = self._photo_task = None
        log.info("Fleet stopped")

    async def _supervise(self) -> None:
        """Run the fleet runner; restart it if it dies."""
        while not self._stopping:
            python = self._python or await asyncio.to_thread(find_python, self.cfg)
            if not python:
                self.backend = "offline"
                self.error = "no Python with numpy (+ torch) found for the drones: set fleet_python in config.toml"
                log.error(self.error)
                self.notify(self.error)
                return
            self._python = python
            args = self._runner_args()
            log.info("Starting the fleet runner: %s %s", python, " ".join(args))
            C.LOGS_DIR.mkdir(parents=True, exist_ok=True)
            with open(C.LOGS_DIR / "fleet.log", "ab") as err:
                self._proc = await asyncio.create_subprocess_exec(
                    python, str(RUNNER), *args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err,
                    limit=4 * 1024 * 1024, preexec_fn=_die_with_parent, start_new_session=True,
                    env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})   # no __pycache__ in drones_dir
            try:
                while True:
                    line = await self._proc.stdout.readline()
                    if not line:
                        break
                    try:
                        msg = json.loads(line)
                    except json.JSONDecodeError:
                        log.warning("fleet runner: %s", line[:200])
                        continue
                    try:
                        self._handle(msg)
                    except Exception:
                        log.exception("Handling fleet message %s failed", msg.get("type"))
            finally:
                code = await self._proc.wait()
            if self._stopping:
                return
            self.backend = "offline"
            for d in self.drones:
                d.state, d.pilot, d.target = "waiting", "-", None
            log.error("Fleet runner exited with code %s (see logs/fleet.log); restarting in %.0f s", code,
                      RESTART_DELAY_S)
            self.error = f"fleet runner exited with code {code} (see logs/fleet.log)"
            self.notify(self.error)
            await asyncio.sleep(RESTART_DELAY_S)

    def _runner_args(self) -> list[str]:
        c = self.cfg
        args = ["--drones-dir", str(C.path(c.drones_dir)), "--n", str(c.num_drones), "--backend", c.fleet_backend,
                "--port", str(c.unity_port), "--unity-wait", str(c.unity_wait_s), "--pilot", c.fleet_pilot,
                "--checkpoint", c.flybrain_checkpoint, "--cruise-alt", str(c.cruise_alt_m),
                "--finds-dir", str(FINDS_DIR), "--photos-dir", str(CAMERA_DIR), "--photo-pitch", str(c.photo_pitch_deg),
                "--battery-drain", str(c.battery_drain_pct_s),
                "--charge-s", str(c.charge_time_s), "--seed", str(c.fleet_seed)]
        if c.unity_finds:
            args.append("--finds")
        if c.unity_exe:
            args += ["--unity-exe", str(C.path(c.unity_exe)), "--unity-log", str(C.LOGS_DIR / "unity_player.log")]
        return args

    def _send(self, cmd: str, **data) -> None:
        proc = self._proc
        if proc is None or proc.returncode is not None or proc.stdin is None:
            return
        try:
            proc.stdin.write((json.dumps({"cmd": cmd, **data}) + "\n").encode())
        except (BrokenPipeError, ConnectionResetError):
            log.warning("Fleet runner is gone; command %s dropped", cmd)

    # ------------------------------------------------------------------ messages from the runner
    def _handle(self, msg: dict) -> None:
        kind = msg.get("type")
        if kind == "state":
            self._on_state(msg)
        elif kind == "photo":
            self._on_photo(msg)
        elif kind == "photo_skipped":
            self._requested.pop(msg.get("i", -1), None)
            if msg.get("reason") == "unsupported":
                self.photos_ok = False
        elif kind == "find":
            self._on_find(msg)
        elif kind == "event":
            self._on_event(msg)
        elif kind == "hello":
            self._on_hello(msg)
        elif kind == "waiting":
            self.backend = "waiting"
            log.info("Fleet waiting for Unity on port %s (backend %s)", msg.get("port"), msg.get("backend"))
        elif kind == "error":
            self.error = msg.get("msg")
            log.warning("Fleet: %s", self.error)

    def _on_hello(self, msg: dict) -> None:
        self.backend, self.scene, self.pilot_kind = msg["backend"], msg.get("scene"), msg.get("pilot")
        self.error = None
        self.photos_ok = True
        self._requested.clear()
        self._last_shot.clear()
        x0, x1, z0, z1 = msg["bounds"][:4]
        g = self.cfg.georef.get(self.scene or "")
        if g:
            self.geo = Georef(g.lat, g.lon, g.x, g.z, g.scale, g.heading_deg)
        else:   # the scene's centre lies at world_origin_lat/lon (the model is often far from Unity's x = z = 0)
            self.geo = Georef(self.cfg.world_origin_lat, self.cfg.world_origin_lon, (x0 + x1) / 2, (z0 + z1) / 2)
        self.cfg.map_scale = self.geo.scale
        lat_min, lat_max, lon_min, lon_max = self.geo.box(x0, x1, z0, z1)
        self.cfg.area = Area(lat_min=round(lat_min, 6), lat_max=round(lat_max, 6),
                             lon_min=round(lon_min, 6), lon_max=round(lon_max, 6))
        pads = msg.get("pads") or [[0.0, 0.0]]
        self.cfg.base_lat, self.cfg.base_lon = self.geo.latlon(sum(p[0] for p in pads) / len(pads),
                                                               sum(p[1] for p in pads) / len(pads))
        for d, p in zip(self.drones, pads):
            d.lat, d.lon = self.geo.latlon(*p)
        log.info("Fleet connected: %s scene %r, %d drones, pilot %s, area %s, base %.5f, %.5f", self.backend,
                 self.scene, msg.get("n"), self.pilot_kind, self.cfg.area, self.cfg.base_lat, self.cfg.base_lon)
        # the runner starts with every drone on the whole area: re-apply what the operator set
        self._send_patrols()
        for d in self.drones:
            if d.waypoint:
                self._send_goto([d])
        if self._paused:
            self._send("pause")
        from .i18n import t
        self.notify(t("feed.fleet_connected", scene=self.scene_label(), pilot=self.pilot_label()))

    def _on_state(self, msg: dict) -> None:
        self.crashes, self.finds = msg.get("crashes", 0), msg.get("finds", 0)
        ts = now_iso()
        for s in msg["drones"]:
            if s["i"] >= len(self.drones):
                continue
            d = self.drones[s["i"]]
            d.lat, d.lon = self.geo.latlon(s["x"], s["z"])
            self._pos_m[d.index] = (s["x"], s["z"])
            d.battery, d.agl, d.speed, d.phase, d.pilot = s["battery"], s["agl"], s["speed"], s["phase"], s["pilot"]
            d.state = ("charging" if s["phase"] == "landed" else
                       "returning" if s["phase"] == "landing" or s["home"] else "flying")
            d.last_ts = ts
            tg = s.get("target")
            if tg:
                lat, lon = self.geo.latlon(tg["east"], tg["north"])
                kind = {"home": "base", "goto": "operator"}.get(tg["kind"], "waypoint")
                d.target = {"lat": round(lat, 6), "lon": round(lon, 6), "kind": kind}
            else:
                d.target = None
            if d.state != "flying":
                d.waypoint = None
        now = time.monotonic()
        if now - self._last_telemetry >= self.cfg.telemetry_interval_s:
            self._last_telemetry = now
            self.conn.executemany(
                "INSERT INTO telemetry(drone_id, ts, lat, lon, battery, state) VALUES (?,?,?,?,?,?)",
                [(d.id, ts, d.lat, d.lon, d.battery, d.state) for d in self.drones])

    def _on_event(self, msg: dict) -> None:
        i, what = msg.get("i", -1), msg.get("what")
        if not 0 <= i < len(self.drones):
            return
        d = self.drones[i]
        from .i18n import t
        if what == "reached":
            log.info("%s reached the operator waypoint", d.id)
            d.waypoint = None
            self.notify(t("feed.reached", drone=d.id))
        elif what == "crash":
            log.warning("%s crashed (%s) - back on its launch pad", d.id, msg.get("reason"))
            self.notify(t("feed.crash", drone=d.id))
        elif what == "low_battery":
            log.info("%s low battery (%.0f%%), returning to base", d.id, msg.get("battery", 0))
        elif what in ("takeoff", "landed"):
            log.info("%s %s", d.id, what)

    def _on_find(self, msg: dict) -> None:
        i = msg.get("i", 0)
        d = self.drones[i] if 0 <= i < len(self.drones) else self.drones[0]
        obj, meta, folder = msg.get("object") or "object", msg.get("meta") or {}, Path(msg["folder"])
        src = _first_picture([folder / "hdjpeg.jpg"] + sorted(folder.glob("render_*.jpg")))
        source = f"unity: {obj}"
        if src is None:                                   # the mock scene sends no real pictures
            src = self._stand_in(obj)
            if src is None:
                log.warning("%s found %r but there is no picture to send", d.id, obj)
                return
            source = src.name
        pos = meta.get("object_position") or meta.get("drone_position")
        lat, lon = self.geo.latlon(pos[0], pos[2]) if pos and len(pos) >= 3 else (d.lat, d.lon)
        ts = datetime.now()
        safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in obj)[:40]
        dst = C.OUTPUT_PHOTOS / f"{d.id}_{ts:%Y%m%d-%H%M%S-%f}_{safe}{src.suffix.lower()}"
        shutil.copyfile(src, dst)
        iso = now_iso()
        cur = self.conn.execute(
            "INSERT INTO photos(drone_id, ts, lat, lon, path, source) VALUES (?,?,?,?,?,?)",
            (d.id, iso, lat, lon, dst.relative_to(C.OUTPUT_DIR).as_posix(), source))
        d.photos_sent += 1
        self.photo_queue.put_nowait(PhotoEvent(cur.lastrowid, d.id, iso, lat, lon, dst, source))
        log.info("%s found %r -> photo #%d (%s) at %.5f, %.5f", d.id, obj, cur.lastrowid, source, lat, lon)

    # ------------------------------------------------------------------ camera photos
    async def _schedule_photos(self) -> None:
        """Ask for the next photo whenever the vision model is about to run out of work."""
        while True:
            await asyncio.sleep(0.5)
            try:
                self._maybe_request_photo()
            except Exception:
                log.exception("Photo scheduling failed")

    def _maybe_request_photo(self) -> None:
        now = time.monotonic()
        for i, t0 in list(self._requested.items()):
            if now - t0 > PHOTO_TIMEOUT_S:
                del self._requested[i]
        if (self._paused or not self.photos_ok or self.backend not in ("unity", "mock")
                or self.photo_queue.qsize() + len(self._requested) >= self.cfg.photo_max_pending):
            return
        best, best_gap = None, self.cfg.photo_spacing_m
        for d in self.drones:
            if d.state != "flying" or d.agl < MIN_PHOTO_AGL or d.index in self._requested or d.index not in self._pos_m:
                continue
            last = self._last_shot.get(d.index)
            gap = math.inf if last is None else math.dist(last, self._pos_m[d.index])
            if gap >= best_gap:
                best, best_gap = d, gap
        if best is not None:
            self._requested[best.index] = now
            self._send("photo", ids=[best.index])

    def _on_photo(self, msg: dict) -> None:
        i = msg.get("i", 0)
        self._requested.pop(i, None)
        d = self.drones[i] if 0 <= i < len(self.drones) else self.drones[0]
        self._last_shot[d.index] = (msg["x"], msg["z"])
        raw, meta = Path(msg["path"]), msg.get("meta") or {}
        ts = datetime.now()
        dst = C.OUTPUT_PHOTOS / f"{d.id}_{ts:%Y%m%d-%H%M%S-%f}.jpg"
        try:
            if raw.suffix == ".pgm":                      # the mock scene: grey ground, no JPEG encoder there
                with Image.open(raw) as im:
                    im.convert("RGB").save(dst, quality=85)
                raw.unlink(missing_ok=True)
            else:
                shutil.move(raw, dst)
        except Exception:
            log.exception("Could not store the photo %s", raw)
            return
        gp = meta.get("ground_point") if meta.get("ground_hit") else None
        lat, lon = self.geo.latlon(gp[0], gp[2]) if gp else (d.lat, d.lon)
        truth = list(meta.get("targets_in_view") or [])
        # the real vision model never sees `source`; only the mock LLM reads it as a hint
        source = f"camera {'; '.join(truth) if truth else 'none'}"
        iso = now_iso()
        cur = self.conn.execute(
            "INSERT INTO photos(drone_id, ts, lat, lon, path, source) VALUES (?,?,?,?,?,?)",
            (d.id, iso, lat, lon, dst.relative_to(C.OUTPUT_DIR).as_posix(), source))
        self.truth[cur.lastrowid] = truth
        if meta.get("targets_rejected"):
            self.rejected[cur.lastrowid] = list(meta["targets_rejected"])
        d.photos_sent += 1
        self.photo_queue.put_nowait(PhotoEvent(cur.lastrowid, d.id, iso, lat, lon, dst, source))
        log.info("%s photo #%d at %.5f, %.5f (agl %.0f m, %d target(s) in view)", d.id, cur.lastrowid, lat, lon,
                 msg.get("agl", 0), len(truth))

    def score(self, photo_id: int, incident_type: str, severity: int, confidence: float) -> None:
        """Compare the vision model's answer with what Unity says was in the picture (ground truth)."""
        truth = self.truth.pop(photo_id, None)
        rejected = self.rejected.pop(photo_id, None)
        if truth is None:
            return
        said = incident_type not in ("none",) and severity > 0
        key = ("tp" if truth else "fp") if said else ("fn" if truth else "tn")
        self.eval[key] += 1
        try:
            with open(EVAL_PATH, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"photo_id": photo_id, "targets_in_view": truth, "vision": incident_type,
                                     "severity": severity, "confidence": confidence, "result": key,
                                     **({"targets_rejected": rejected} if rejected else {})},
                                    ensure_ascii=False) + "\n")
        except OSError:
            log.exception("Writing %s failed", EVAL_PATH)
        log.info("Vision vs Unity ground truth: photo #%d %s (targets %s, model said %s %d/5)", photo_id,
                 key.upper(), truth or "none", incident_type, severity)

    def _stand_in(self, obj: str) -> Path | None:
        """A picture for a mock-scene target ("Target 3" -> the 4th kind), from photos_dir or placeholders."""
        files = find_images(C.path(self.cfg.photos_dir))
        if not files:
            make_placeholders(C.OUTPUT_DIR / "placeholders")
            files = find_images(C.OUTPUT_DIR / "placeholders")
        num = int(obj.rsplit(" ", 1)[-1]) if obj.rsplit(" ", 1)[-1].isdigit() else 0
        kind = MOCK_KINDS[num % len(MOCK_KINDS)]
        name = lambda p: p.relative_to(p.parents[1]).as_posix().lower() if len(p.parents) > 1 else p.name.lower()
        pool = [p for p in files if kind in name(p)] or files
        return random.Random(num).choice(pool) if pool else None

    # ------------------------------------------------------------------ DroneSource interface
    def pause(self) -> None:
        self._paused = True
        self._send("pause")
        log.info("Fleet paused")

    def resume(self) -> None:
        self._paused = False
        self._send("resume")
        log.info("Fleet resumed")

    @property
    def paused(self) -> bool:
        return self._paused

    def scene_label(self) -> str:
        if self.backend == "unity":
            return f"Unity ({self.scene})"
        return {"mock": "mock Unity", "waiting": "waiting for Unity", "starting": "starting",
                "offline": "offline"}.get(self.backend, self.backend)

    def pilot_label(self) -> str:
        from .i18n import t
        return t(f"pilot.{self.pilot_kind}") if self.pilot_kind else "-"

    def status(self) -> dict:
        return {
            "paused": self.paused,
            "queue": self.photo_queue.qsize(),
            "backend": self.backend, "scene": self.scene, "pilot": self.pilot_kind, "error": self.error,
            "crashes": self.crashes, "finds": self.finds, "photos_ok": self.photos_ok,
            "vision_eval": dict(self.eval, scored=sum(self.eval.values())),
            "drones": [
                {"id": d.id, "lat": round(d.lat, 6), "lon": round(d.lon, 6), "battery": round(d.battery, 1),
                 "state": d.state, "photos_sent": d.photos_sent, "ts": d.last_ts, "altitude_m": round(d.agl, 1),
                 "speed_mps": round(d.speed, 1), "pilot": d.pilot,
                 "focus": d.focus.as_dict() if d.focus else None, "target": d.target}
                for d in self.drones
            ],
        }

    def select(self, drone_ids: list[str] | None) -> list[FleetDrone]:
        """Drones by id; None, [] or ["all"] = every drone. Unknown ids raise ValueError."""
        if not drone_ids or "all" in drone_ids:
            return list(self.drones)
        by_id = {d.id: d for d in self.drones}
        unknown = [i for i in drone_ids if i not in by_id]
        if unknown:
            raise ValueError(f"unknown drone(s): {', '.join(unknown)}; available: {', '.join(by_id)}")
        return [by_id[i] for i in drone_ids]

    def set_focus(self, drone_ids: list[str] | None, focus: Focus | None) -> list[str]:
        """Patrol `focus` (None = the whole area). Drones sharing a box split it into strips. An operator
        waypoint is kept: the drone flies there first, then patrols the new box."""
        drones = self.select(drone_ids)
        for d in drones:
            d.focus = focus
        self._send_patrols()
        log.info("Focus %s for %s", focus.label if focus else "whole area", [d.id for d in drones])
        return [d.id for d in drones]

    def _send_patrols(self) -> None:
        groups: dict[tuple | None, list[FleetDrone]] = {}
        for d in self.drones:
            key = tuple(d.focus.as_dict().values()) if d.focus else None
            groups.setdefault(key, []).append(d)
        for drones in groups.values():
            f = drones[0].focus
            area = None
            if f:
                e0, n0 = self.geo.metres(f.lat_min, f.lon_min)
                e1, n1 = self.geo.metres(f.lat_max, f.lon_max)    # (x, z): a turned scene swaps the corners
                area = [round(min(n0, n1), 2), round(max(n0, n1), 2), round(min(e0, e1), 2), round(max(e0, e1), 2)]
            self._send("patrol", ids=[d.index for d in drones], area=area)

    def recall(self, drone_ids: list[str] | None) -> list[str]:
        """Send drones back to their launch pad (they land, charge and then continue with their focus)."""
        drones = [d for d in self.select(drone_ids) if d.state == "flying"]
        for d in drones:
            d.waypoint = None
        if drones:
            self._send("home", ids=[d.index for d in drones])
        log.info("Recalled to base: %s", [d.id for d in drones])
        return [d.id for d in drones]

    def set_waypoint(self, drone_ids: list[str] | None, lat: float, lon: float) -> list[str]:
        """Operator waypoint: the drone flies straight there, looks around and goes back to its patrol."""
        self._check_inside(lat, lon)
        drones = self.select(drone_ids)
        busy = [d.id for d in drones if d.state == "returning"]
        if busy:
            raise ValueError(f"{', '.join(busy)}: returning to base - try again when it is flying")
        for d in drones:
            d.waypoint = (float(lat), float(lon))
        self._send_goto(drones)
        log.info("Waypoint %.5f, %.5f for %s", lat, lon, [d.id for d in drones])
        return [d.id for d in drones]

    def _send_goto(self, drones: list[FleetDrone]) -> None:
        """Several drones to one point: spread them on a 7 m ring so they keep their separation."""
        for k, d in enumerate(drones):
            east, north = self.geo.metres(*d.waypoint)
            if len(drones) > 1:
                a = 2 * math.pi * k / len(drones)
                east, north = east + 7 * math.sin(a), north + 7 * math.cos(a)
            self._send("goto", ids=[d.index], north=round(north, 2), east=round(east, 2))

    def clear_waypoint(self, drone_ids: list[str] | None) -> list[str]:
        drones = [d for d in self.select(drone_ids) if d.waypoint is not None]
        for d in drones:
            d.waypoint = None
        if drones:
            self._send("cancel_goto", ids=[d.index for d in drones])
        log.info("Waypoint cleared for %s", [d.id for d in drones])
        return [d.id for d in drones]


# ---------------------------------------------------------------------------------------------- helpers
def _first_picture(paths: list[Path]) -> Path | None:
    for p in paths:
        if not p.is_file():
            continue
        try:
            with Image.open(p) as im:
                im.verify()
            return p
        except Exception:
            continue
    return None


def _die_with_parent() -> None:
    from .services import _die_with_parent as die
    die()


def find_python(cfg: Config) -> str | None:
    """The Python for the fleet runner: cfg.fleet_python, else the first candidate that has numpy, preferring one
    that also has torch (the fly brain; without it the classical controller flies). The IDE starts the agent with
    its own PATH (often only the system python3, without numpy), so conda installations are tried as well."""
    if cfg.fleet_python:
        return str(C.path(os.path.expanduser(cfg.fleet_python)))
    home = Path.home()
    candidates = [sys.executable, os.environ.get("CONDA_PYTHON_EXE", ""),
                  *(str(home / d / "bin" / "python") for d in ("miniconda3", "anaconda3", "miniforge3", "mambaforge")),
                  str(C.path(cfg.drones_dir) / ".venv" / "bin" / "python"), str(C.path(cfg.drones_dir) / "venv" / "bin" / "python"),
                  shutil.which("python3") or "", "/usr/bin/python3"]
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")}
    with_numpy, tried = None, []
    for py in dict.fromkeys(c for c in candidates if c and os.path.exists(c)):
        tried.append(py)
        try:
            r = subprocess.run([py, "-c", "import importlib.util as u\n"
                                          "print('torch' if u.find_spec('torch') else 'numpy' if u.find_spec('numpy') else '-')"],
                               capture_output=True, text=True, timeout=30, env=env)
        except Exception:
            continue
        out = r.stdout.strip()
        if out == "torch":
            log.info("Fleet runner Python: %s (numpy + torch)", py)
            return py
        if out == "numpy" and with_numpy is None:
            with_numpy = py
    if with_numpy:
        log.warning("Fleet runner Python: %s has no torch - the fly brain is off, the classical controller flies",
                    with_numpy)
    else:
        log.error("No Python with numpy among %s", tried)
    return with_numpy
