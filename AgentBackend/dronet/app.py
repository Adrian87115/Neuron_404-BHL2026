"""DroNet application core: wires simulator → vision → incidents → map/report, plus queries for the agent."""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path

from . import config as C
from .config import Config
from .db import connect, row
from .geo import haversine_m
from .i18n import set_language, t, type_label
from .incidents import Change, apply_result, list_incidents
from .llm import make_llm
from .mapgen import generate_map
from .report import generate_report
from .sim import DIRECTIONS, Focus, PhotoEvent, Simulator
from .vision import VisionResult, VisionWorker

log = logging.getLogger(__name__)

MAP_REFRESH_S = 5   # refresh drone positions on the map even when no incident changes


class DroNet:
    def __init__(self, cfg: Config, reset: bool = False):
        self.cfg = cfg
        set_language(cfg.language)
        self.llm = make_llm(cfg)
        self._map_task: asyncio.Task | None = None
        self._alert_listeners: list = []          # async callables(incident: dict); survive /reset
        self._background: set[asyncio.Task] = set()
        if reset:
            _wipe_output()
        self._build()

    def _build(self) -> None:
        """(Re)create the database connection, simulator and vision worker."""
        C.ensure_dirs()
        self.conn = connect(C.DB_PATH)
        self.sim = Simulator(self.cfg, self.conn)
        self.vision = VisionWorker(self.cfg, self.conn, self.llm, self.sim.photo_queue, self._on_vision_result)
        self._requeue_unanalysed()

    async def start(self) -> None:
        self.refresh_outputs()
        await self.sim.start()
        self.vision.start()
        self._map_task = asyncio.create_task(self._map_loop(), name="map-refresh")
        log.info("DroNet started (mock_llm=%s, models: text=%s vision=%s)", self.cfg.mock_llm,
                 self.cfg.text_model, self.cfg.vision_model)

    async def stop(self) -> None:
        if self._map_task:
            self._map_task.cancel()
        await self.sim.stop()
        await self.vision.stop()
        self.refresh_outputs()
        log.info("DroNet stopped")

    async def reset(self) -> None:
        """Wipe everything (database, photos, map, report, plan) and restart the simulation from scratch."""
        log.warning("RESET requested: wiping %s and restarting the simulation", C.OUTPUT_DIR)
        if self._map_task:
            self._map_task.cancel()
            await asyncio.gather(self._map_task, return_exceptions=True)
        await self.sim.stop()
        await self.vision.stop()
        self.conn.close()
        _wipe_output()
        self._build()
        await self.start()

    def open_map(self) -> bool:
        """Open output/map.html in the default browser. Returns False if that failed."""
        if not C.MAP_PATH.exists():
            self.refresh_outputs()
        return open_in_browser(C.MAP_PATH)

    # ------------------------------------------------------------------ pipeline
    async def _on_vision_result(self, photo: dict, res: VisionResult) -> None:
        change = apply_result(self.conn, self.cfg, photo, res)
        if change is None:
            return
        self.refresh_outputs()
        kind = self._alert_kind(change)
        if kind:
            self._raise_alert(change.incident_id, kind)

    # ------------------------------------------------------------------ proactive alerts
    def add_alert_listener(self, callback) -> None:
        """callback(incident: dict) is awaited for every alert; incident["alert"] is "new" or "escalated"."""
        self._alert_listeners.append(callback)

    def _serious(self, severity: int, people: int) -> bool:
        return severity >= self.cfg.alert_min_severity or (self.cfg.alert_on_people and people > 0 and severity >= 2)

    def _alert_kind(self, ch: Change) -> str | None:
        inc = row(self.conn, "SELECT severity, visible_people FROM incidents WHERE id=?", (ch.incident_id,))
        if not inc or not self._serious(inc["severity"], inc["visible_people"]):
            return None
        if ch.created:
            return "new"
        was_serious = self._serious(ch.old_severity, ch.old_people)
        if not was_serious or inc["severity"] > ch.old_severity:
            return "escalated"
        return None                                   # same incident seen again: no new alert

    def _raise_alert(self, incident_id: int, kind: str) -> None:
        inc = next((i for i in self.incidents() if i["id"] == incident_id), None)
        if not inc:
            return
        inc["alert"] = kind
        log.warning("ALERT (%s) incident #%d %s sev=%d people=%d", kind, inc["id"], inc["type"], inc["severity"],
                    inc["visible_people"])
        if self.cfg.desktop_notifications:
            desktop_notify(
                t("alert.desktop_title", kind=t(f"alert.{kind}"), id=inc["id"], type=inc["type_label"]),
                t("alert.desktop_body", sev=inc["severity"], people=inc["visible_people"], desc=inc["description"]),
                critical=inc["severity"] >= self.cfg.alert_min_severity)
        for cb in self._alert_listeners:
            task = asyncio.create_task(cb(dict(inc)))
            self._background.add(task)
            task.add_done_callback(self._background.discard)

    def refresh_outputs(self) -> None:
        try:
            generate_map(self.conn, self.cfg, self.focus_areas())
            generate_report(self.conn, self.cfg)
        except Exception:
            log.exception("Generating map/report failed")

    async def _map_loop(self) -> None:
        while True:
            await asyncio.sleep(MAP_REFRESH_S)
            if not self.sim.paused:
                try:
                    generate_map(self.conn, self.cfg, self.focus_areas())
                except Exception:
                    log.exception("Map refresh failed")

    def _requeue_unanalysed(self) -> None:
        """Photos received before a restart but never analysed go back on the queue."""
        for p in self.conn.execute("SELECT * FROM photos WHERE analyzed=0 ORDER BY id").fetchall():
            path = C.OUTPUT_DIR / p["path"]
            if path.is_file():
                self.sim.photo_queue.put_nowait(
                    PhotoEvent(p["id"], p["drone_id"], p["ts"], p["lat"], p["lon"], Path(path), p["source"] or ""))

    # ------------------------------------------------------------------ queries (used by the agent)
    def status(self) -> dict:
        s = self.sim.status()
        counts = row(self.conn, "SELECT COUNT(*) AS n, COALESCE(SUM(needs_review),0) AS review FROM incidents")
        photos = row(self.conn, "SELECT COUNT(*) AS n, COALESCE(SUM(analyzed),0) AS done FROM photos")
        s.update(
            analysing_photo=self.vision.busy.photo_id if self.vision.busy else None,
            photos_received=photos["n"], photos_analysed=photos["done"],
            incidents=counts["n"], incidents_needing_review=counts["review"],
            map=C.MAP_PATH.as_uri(), report=C.REPORT_PATH.as_uri(),
        )
        return s

    def status_text(self) -> str:
        s = self.status()
        lines = [
            f"**{t('status.header')}**",
            f"- {t('status.sim')}: {t('status.paused') if s['paused'] else t('status.running')}",
            f"- {t('status.queue')}: {s['queue']}" + (f" (#{s['analysing_photo']}…)" if s["analysing_photo"] else ""),
            f"- {t('status.photos')}: {s['photos_received']} / {s['photos_analysed']}",
            f"- {t('status.incidents')}: {s['incidents']} ({s['incidents_needing_review']} {t('status.review')})",
            "",
        ]
        for d in s["drones"]:
            area = focus_label(d["focus"]["label"]) if d["focus"] else t("status.whole_area")
            lines.append(f"- **{d['id']}**: {t('state.' + d['state'])}, {d['battery']:.0f}%, "
                         f"{d['lat']:.5f}, {d['lon']:.5f} · {t('status.focus')}: {area}")
        return "\n".join(lines)

    # ------------------------------------------------------------------ drone control (agent tools / commands)
    def focus_drones(self, drone_ids: list[str] | None, direction: str | None = None,
                     incident_id: int | None = None, lat: float | None = None, lon: float | None = None,
                     radius_m: float = 150.0) -> str:
        """Make drones patrol one part of the area. Raises ValueError with an operator-readable message."""
        if incident_id is not None:
            inc = row(self.conn, "SELECT lat, lon FROM incidents WHERE id=?", (int(incident_id),))
            if not inc:
                raise ValueError(t("msg.no_incident", id=incident_id))
            focus = self.sim.point_focus(inc["lat"], inc["lon"], radius_m, f"#{int(incident_id)}")
        elif direction:
            focus = self.sim.direction_focus(direction)
        elif lat is not None and lon is not None:
            focus = self.sim.point_focus(float(lat), float(lon), radius_m, f"{float(lat):.5f}, {float(lon):.5f}")
        else:
            raise ValueError(t("msg.usage_focus", dirs=", ".join(DIRECTIONS)))
        ids = self.sim.set_focus(drone_ids, focus)
        self.refresh_outputs()
        return t("msg.focus", drones=", ".join(ids), target=focus_label(focus.label), box=box_text(focus))

    def clear_focus(self, drone_ids: list[str] | None) -> str:
        ids = self.sim.set_focus(drone_ids, None)
        self.refresh_outputs()
        return t("msg.patrol", drones=", ".join(ids))

    def recall_drones(self, drone_ids: list[str] | None) -> str:
        ids = self.sim.recall(drone_ids)
        return t("msg.recalled", drones=", ".join(ids)) if ids else t("msg.none_flying")

    def focus_areas(self) -> list[dict]:
        return [{"drone": d.id, "label": focus_label(d.focus.label), **d.focus.as_dict()}
                for d in self.sim.drones if d.focus]

    def incidents(self, min_severity: int = 0, limit: int | None = None) -> list[dict]:
        keys = ("id", "type", "severity", "visible_people", "description", "confidence", "needs_review", "lat",
                "lon", "first_seen", "last_seen", "drone_id", "photo_count", "photo_path")
        out = []
        for i in list_incidents(self.conn, min_severity, limit):
            d = {k: i[k] for k in keys}
            d["type_label"] = type_label(i["type"])
            d["needs_review"] = bool(d["needs_review"])
            d["lat"], d["lon"] = round(d["lat"], 5), round(d["lon"], 5)
            out.append(d)
        return out

    def incidents_text(self, limit: int = 30) -> str:
        incs = self.incidents(limit=limit)
        if not incs:
            return t("msg.no_incidents")
        lines = [f"| # | {t('map.type')} | {t('map.severity')} | {t('map.people')} | {t('map.position')} | "
                 f"{t('map.confidence')} | {t('map.description')} |", "|---|---|---|---|---|---|---|"]
        for i in incs:
            flag = " ⚠" if i["needs_review"] else ""
            lines.append(f"| {i['id']} | {i['type_label']}{flag} | {i['severity']}/5 | {i['visible_people']} | "
                         f"{i['lat']:.5f}, {i['lon']:.5f} | {i['confidence']:.0%} | {i['description']} |")
        return "\n".join(lines)


def focus_label(label: str) -> str:
    """Operator-facing name of a focus area: a direction, '#<incident>' or 'lat, lon'."""
    if label in DIRECTIONS:
        return t(f"dir.{label}")
    if label.startswith("#"):
        return f"{t('dir.incident')} {label}"
    return label


def box_text(f: Focus) -> str:
    h = haversine_m(f.lat_min, f.lon_min, f.lat_max, f.lon_min)
    w = haversine_m(f.lat_min, f.lon_min, f.lat_min, f.lon_max)
    return f"{w / 1000:.1f} × {h / 1000:.1f} km"


def _wipe_output() -> None:
    if C.OUTPUT_DIR.exists():
        shutil.rmtree(C.OUTPUT_DIR)
    C.ensure_dirs()


def open_in_browser(path: Path) -> bool:
    """Open a local file in the default browser without touching our stdio (stdin/stdout carry ACP)."""
    try:
        quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if sys.platform.startswith("linux"):
            subprocess.Popen(["xdg-open", str(path)], start_new_session=True, **quiet)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", str(path)], start_new_session=True, **quiet)
        elif sys.platform == "win32":
            os.startfile(str(path))  # noqa: S606
        else:
            return webbrowser.open(path.as_uri())
        log.info("Opened %s in the browser", path)
        return True
    except Exception:
        log.exception("Could not open %s in the browser", path)
        return False


def desktop_notify(title: str, body: str, critical: bool = False) -> None:
    """Desktop notification (Linux: notify-send). Critical ones stay on screen until dismissed (GNOME)."""
    if not sys.platform.startswith("linux") or not shutil.which("notify-send"):
        return
    try:
        subprocess.Popen(["notify-send", "-a", "DroNet", "-u", "critical" if critical else "normal",
                          "-i", "dialog-warning", title, body],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except Exception:
        log.exception("Desktop notification failed")
