"""Operator actions from the dashboard (map), picked up through the bridge.

The dashboard POSTs to /api/operator/action; we poll /api/operator/actions?status=PENDING, apply the actions
we understand to the drone fleet and close each one as DONE or FAILED. Actions of other types (meant for other
clients) are left alone.

    SET_WAYPOINT        target_id: drone id            payload: {lat, lon, release_area?}
                        release_area: a drone whose patrol area does not contain the point leaves that area
    CLEAR_WAYPOINT      target_id: drone id
    SET_PATROL_AREA     target_id: drone ids, comma    payload: {lat_min, lat_max, lon_min, lon_max, label?}
    CLEAR_PATROL_AREA   target_id: drone ids, comma
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.request

from .i18n import t

log = logging.getLogger(__name__)

ACTION_TYPES = {"SET_WAYPOINT", "CLEAR_WAYPOINT", "SET_PATROL_AREA", "CLEAR_PATROL_AREA"}
EXPIRE_S = 30            # actions older than this when first seen (e.g. from before a restart) are not applied
ERROR_LOG_EVERY_S = 60


def _drone_ids(target_id: str) -> list[str]:
    return [i.strip() for i in str(target_id).split(",") if i.strip()]


class OperatorLink:
    def __init__(self, app):
        self.app = app
        self._task: asyncio.Task | None = None
        self._seen: set[int] = set()
        self._last_error = 0.0

    @property
    def base(self) -> str:
        return self.app.cfg.bridge_url.rstrip("/")

    def start(self) -> None:
        if self.app.cfg.operator_actions:
            self._task = self._task or asyncio.create_task(self._run(), name="operator-actions")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _run(self) -> None:
        while True:
            try:
                await self.poll()
            except Exception as e:
                if time.monotonic() - self._last_error > ERROR_LOG_EVERY_S:
                    log.warning("Polling operator actions failed (%s)", e)
                    self._last_error = time.monotonic()
            await asyncio.sleep(self.app.cfg.operator_poll_s)

    async def poll(self) -> int:
        """Apply the pending actions once. Returns how many were handled."""
        data = await asyncio.to_thread(_get_json, f"{self.base}/api/operator/actions?status=PENDING&limit=100")
        handled = 0
        for action in data.get("actions", []):
            aid, kind = action.get("id"), str(action.get("action_type", "")).upper()
            if aid in self._seen or kind not in ACTION_TYPES:
                continue
            self._seen.add(aid)
            age = time.time() - float(action.get("created_at") or time.time())
            if age > EXPIRE_S:
                log.info("Operator action #%s %s expired (%.0f s old) - not applied", aid, kind, age)
                await self._close(aid, "FAILED")
                continue
            try:
                msg = self.apply(kind, str(action.get("target_id", "")), action.get("payload") or {})
                status = "DONE"
            except (ValueError, TypeError, KeyError) as e:
                msg, status = t("feed.operator_failed", action=kind, error=e), "FAILED"
            log.info("Operator action #%s %s -> %s: %s", aid, kind, status, msg)
            self.app.feed.note(f"{t('feed.operator')}: {msg}")
            await self._close(aid, status)
            handled += 1
        return handled

    def apply(self, kind: str, target_id: str, payload: dict) -> str:
        app, ids = self.app, _drone_ids(target_id)
        if not ids:
            raise ValueError("no drone given")
        if kind == "SET_WAYPOINT":
            return app.set_waypoint(ids, float(payload["lat"]), float(payload["lon"]),
                                    release_area=bool(payload.get("release_area")))
        if kind == "CLEAR_WAYPOINT":
            return app.clear_waypoint(ids)
        if kind == "SET_PATROL_AREA":
            return app.focus_box(ids, float(payload["lat_min"]), float(payload["lat_max"]),
                                 float(payload["lon_min"]), float(payload["lon_max"]),
                                 str(payload.get("label") or "") or None)
        if kind == "CLEAR_PATROL_AREA":
            return app.clear_focus(ids)
        raise ValueError(f"unknown action {kind}")

    async def _close(self, aid, status: str) -> None:
        try:
            await asyncio.to_thread(_post_json, f"{self.base}/api/operator/action/{aid}/status", {"status": status})
        except Exception as e:
            log.warning("Closing operator action #%s as %s failed: %s", aid, status, e)


def _get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=3) as resp:
        return json.loads(resp.read().decode())


def _post_json(url: str, payload: dict) -> None:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=3) as resp:
        resp.read()
