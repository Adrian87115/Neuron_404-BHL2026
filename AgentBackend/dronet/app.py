"""DroNet core: drone fleet (Unity + fly brain) → vision → incidents → bridge/dashboard + report, plus queries for the agent."""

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
from .missionfeed import MissionFeed, describe_vision
from .operator_actions import OperatorLink
from .report import generate_report
from .services import Services, is_up
from .drones import DIRECTIONS, Focus, PhotoEvent
from .fleet import Fleet
from .vision import VisionResult, VisionWorker

log = logging.getLogger(__name__)


class DroNet:
    def __init__(self, cfg: Config, reset: bool = False):
        self.cfg = cfg
        set_language(cfg.language)
        self.llm = make_llm(cfg)
        self.services = Services(cfg)
        self.feed = MissionFeed(self)                 # publishes to the bridge → dashboard
        self.operator = OperatorLink(self)            # waypoints / patrol areas set on the dashboard map
        self._services_started = False
        self._alert_listeners: list = []          # async callables(incident: dict); survive /reset
        self._background: set[asyncio.Task] = set()
        self._wipe_bridge = reset                     # --reset: also clear the bridge history we start
        if reset:
            _wipe_output()
        self._build()

    def _build(self) -> None:
        """(Re)create the database connection, drone fleet and vision worker."""
        C.ensure_dirs()
        self.conn = connect(C.DB_PATH)
        self.fleet = Fleet(self.cfg, self.conn, notify=lambda msg: self.feed.note(msg))
        self.vision = VisionWorker(self.cfg, self.conn, self.llm, self.fleet.photo_queue, self._on_vision_result)
        self._requeue_unanalysed()

    async def start(self) -> None:
        if not self._services_started:
            self._services_started = True
            await self.services.start(wipe_bridge=self._wipe_bridge)
        self.refresh_outputs()
        await self.fleet.start()
        self.vision.start()
        self.feed.start()
        self.operator.start()
        log.info("DroNet started (mock_llm=%s, models: text=%s vision=%s, bridge=%s, dashboard=%s)",
                 self.cfg.mock_llm, self.cfg.text_model, self.cfg.vision_model, self.cfg.bridge_url,
                 self.cfg.dashboard_url)

    async def stop(self) -> None:
        # The IDE may kill the agent soon after the chat closes: stop the services first (they also die with
        # the agent on Linux, see services.py), and don't wait long for a photo analysis in progress.
        await self.operator.stop()
        await self.feed.stop()
        await self.fleet.stop()
        await self.services.stop()
        try:
            await asyncio.wait_for(self.vision.stop(), timeout=2)
        except asyncio.TimeoutError:
            log.warning("Vision worker did not stop within 2 s")
        self.refresh_outputs()
        log.info("DroNet stopped")

    async def reset(self) -> None:
        """Wipe everything (database, photos, report, plan, bridge history) and restart the fleet."""
        log.warning("RESET requested: wiping %s and restarting the fleet", C.OUTPUT_DIR)
        await self.operator.stop()
        await self.feed.stop()
        await self.fleet.stop()
        await self.vision.stop()
        self.conn.close()
        _wipe_output()
        await self.services.reset_bridge()
        self.feed.activity.clear()
        self._build()
        await self.start()
        self.feed.note(t("feed.reset"))

    async def open_dashboard(self) -> bool:
        """Open the dashboard in the default browser (starting it first if needed)."""
        if not await asyncio.to_thread(is_up, self.services.dashboard_url):
            await self.services.start_dashboard()
        return open_in_browser(self.services.dashboard_url)

    # ------------------------------------------------------------------ pipeline
    async def _on_vision_result(self, photo: dict, res: VisionResult) -> None:
        change = apply_result(self.conn, self.cfg, photo, res)
        if res.confidence > 0 or res.incident_type != "unknown":        # not a failed analysis
            self.fleet.score(photo["id"], res.incident_type, res.severity, res.confidence)
        self.feed.note(describe_vision(photo, res, change), confidence=res.confidence)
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
        self.feed.note(t("feed.alert", kind=t(f"alert.{kind}"), id=inc["id"], type=inc["type_label"],
                         sev=inc["severity"]))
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
        """Rewrite report.md and push the new state to the dashboard right away."""
        try:
            generate_report(self.conn, self.cfg)
        except Exception:
            log.exception("Generating the report failed")
        self.feed.changed()

    def _requeue_unanalysed(self) -> None:
        """Photos received before a restart but never analysed go back on the queue."""
        for p in self.conn.execute("SELECT * FROM photos WHERE analyzed=0 ORDER BY id").fetchall():
            path = C.OUTPUT_DIR / p["path"]
            if path.is_file():
                self.fleet.photo_queue.put_nowait(
                    PhotoEvent(p["id"], p["drone_id"], p["ts"], p["lat"], p["lon"], Path(path), p["source"] or ""))

    # ------------------------------------------------------------------ queries (used by the agent)
    def status(self) -> dict:
        s = self.fleet.status()
        counts = row(self.conn, "SELECT COUNT(*) AS n, COALESCE(SUM(needs_review),0) AS review FROM incidents")
        photos = row(self.conn, "SELECT COUNT(*) AS n, COALESCE(SUM(analyzed),0) AS done FROM photos")
        s.update(
            analysing_photo=self.vision.busy.photo_id if self.vision.busy else None,
            photos_received=photos["n"], photos_analysed=photos["done"],
            incidents=counts["n"], incidents_needing_review=counts["review"],
            dashboard=self.services.dashboard_url, report=C.REPORT_PATH.as_uri(),
        )
        return s

    def status_text(self) -> str:
        s = self.status()
        lines = [
            f"**{t('status.header')}**",
            f"- {t('status.sim')}: {self.fleet.scene_label()} · {t('status.pilot')}: {self.fleet.pilot_label()} · "
            f"{t('status.paused') if s['paused'] else t('status.running')}",
            *([f"- ⚠️ {s['error']}"] if s.get("error") and s.get("backend") in ("offline", "waiting") else []),
            f"- {t('status.queue')}: {s['queue']}" + (f" (#{s['analysing_photo']}…)" if s["analysing_photo"] else ""),
            f"- {t('status.photos')}: {s['photos_received']} / {s['photos_analysed']}",
            f"- {t('status.incidents')}: {s['incidents']} ({s['incidents_needing_review']} {t('status.review')})",
            *([t("status.vision_eval", **s["vision_eval"],
                 pct=round(100 * (s["vision_eval"]["tp"] + s["vision_eval"]["tn"]) / s["vision_eval"]["scored"]))]
              if s.get("vision_eval", {}).get("scored") else []),
            *([f"- ⚠️ {t('status.no_photos')}"] if s.get("photos_ok") is False else []),
            "",
        ]
        for d in s["drones"]:
            area = focus_label(d["focus"]["label"]) if d["focus"] else t("status.whole_area")
            lines.append(f"- **{d['id']}**: {t('state.' + d['state'])}, {d['battery']:.0f}%, "
                         f"{d['lat']:.5f}, {d['lon']:.5f}, {d['altitude_m']:.0f} m · {t('status.focus')}: {area}"
                         + (f" · {t('pilot.' + d['pilot'])}" if d['pilot'] in ('flybrain', 'expert') else ""))
        return "\n".join(lines)

    # ------------------------------------------------------------------ drone control (agent tools / commands)
    def focus_drones(self, drone_ids: list[str] | None, direction: str | None = None,
                     incident_id: int | None = None, lat: float | None = None, lon: float | None = None,
                     radius_m: float | None = None) -> str:
        """Make drones patrol one part of the area. Raises ValueError with an operator-readable message."""
        if incident_id is not None:
            inc = row(self.conn, "SELECT lat, lon FROM incidents WHERE id=?", (int(incident_id),))
            if not inc:
                raise ValueError(t("msg.no_incident", id=incident_id))
            focus = self.fleet.point_focus(inc["lat"], inc["lon"], radius_m, f"#{int(incident_id)}")
        elif direction:
            focus = self.fleet.direction_focus(direction)
        elif lat is not None and lon is not None:
            focus = self.fleet.point_focus(float(lat), float(lon), radius_m, f"{float(lat):.5f}, {float(lon):.5f}")
        else:
            raise ValueError(t("msg.usage_focus", dirs=", ".join(DIRECTIONS)))
        ids = self.fleet.set_focus(drone_ids, focus)
        msg = t("msg.focus", drones=", ".join(ids), target=focus_label(focus.label), box=box_text(focus))
        self.feed.note(msg)
        return msg

    def clear_focus(self, drone_ids: list[str] | None) -> str:
        ids = self.fleet.set_focus(drone_ids, None)
        msg = t("msg.patrol", drones=", ".join(ids))
        self.feed.note(msg)
        return msg

    def focus_box(self, drone_ids: list[str] | None, lat_min: float, lat_max: float, lon_min: float,
                  lon_max: float, label: str | None = None) -> str:
        """Patrol a box drawn on the dashboard map (clipped to the drone area)."""
        focus = self.fleet.box_focus(lat_min, lat_max, lon_min, lon_max, label or "operator")
        ids = self.fleet.set_focus(drone_ids, focus)
        msg = t("msg.focus", drones=", ".join(ids), target=focus_label(focus.label), box=box_text(focus))
        self.feed.note(msg)
        return msg

    def set_waypoint(self, drone_ids: list[str] | None, lat: float | None = None, lon: float | None = None,
                     release_area: bool = False, incident_id: int | None = None) -> str:
        """Operator waypoint (a point or an incident). A drone patrolling an area that does not contain the point
        flies there and back to that area - or, with release_area, leaves the area for good (the drones still on
        it share it again) and patrols the whole area afterwards."""
        if incident_id is not None:
            inc = row(self.conn, "SELECT lat, lon FROM incidents WHERE id=?", (int(incident_id),))
            if not inc:
                raise ValueError(t("msg.no_incident", id=incident_id))
            lat, lon = inc["lat"], inc["lon"]
        if lat is None or lon is None:
            raise ValueError(t("msg.usage_waypoint"))
        lat, lon, moved = self.fleet.clamp_inside(float(lat), float(lon))
        drones = self.fleet.select(drone_ids)
        outside = [d for d in drones if d.focus and not d.focus.contains(lat, lon)]
        areas = {d.id: focus_label(d.focus.label) for d in outside}
        if release_area and outside:
            self.fleet.set_focus([d.id for d in outside], None)
        ids = self.fleet.set_waypoint([d.id for d in drones], lat, lon)
        parts = [t("msg.waypoint", drones=", ".join(ids), lat=lat, lon=lon)]
        if moved:
            parts.append(t("msg.waypoint_moved"))
        for area in dict.fromkeys(areas.values()):
            who = ", ".join(i for i, a in areas.items() if a == area)
            parts.append(t("msg.area_released" if release_area else "msg.area_kept", drones=who, area=area))
        msg = " ".join(parts)
        if release_area and outside:
            self.feed.note(msg)
        else:
            self.feed.changed()
        return msg

    def clear_waypoint(self, drone_ids: list[str] | None) -> str:
        ids = self.fleet.clear_waypoint(drone_ids)
        self.feed.changed()
        return t("msg.waypoint_cleared", drones=", ".join(ids)) if ids else t("msg.no_waypoint")

    def recall_drones(self, drone_ids: list[str] | None) -> str:
        ids = self.fleet.recall(drone_ids)
        msg = t("msg.recalled", drones=", ".join(ids)) if ids else t("msg.none_flying")
        self.feed.note(msg)
        return msg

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
    if label == "operator":
        return t("dir.operator")
    return label


def box_text(f: Focus) -> str:
    h = haversine_m(f.lat_min, f.lon_min, f.lat_max, f.lon_min)
    w = haversine_m(f.lat_min, f.lon_min, f.lat_min, f.lon_max)
    if max(w, h) < 1000:
        return f"{w:.0f} × {h:.0f} m"
    return f"{w / 1000:.1f} × {h / 1000:.1f} km"


def _wipe_output() -> None:
    if C.OUTPUT_DIR.exists():
        shutil.rmtree(C.OUTPUT_DIR)
    C.ensure_dirs()


def open_in_browser(target: str | Path) -> bool:
    """Open a URL or file in the default browser without touching our stdio (stdin/stdout carry ACP)."""
    target = str(target)
    try:
        quiet = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
        if sys.platform.startswith("linux"):
            subprocess.Popen(["xdg-open", target], start_new_session=True, **quiet)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", target], start_new_session=True, **quiet)
        elif sys.platform == "win32":
            os.startfile(target)  # noqa: S606
        else:
            return webbrowser.open(target)
        log.info("Opened %s in the browser", target)
        return True
    except Exception:
        log.exception("Could not open %s in the browser", target)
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
