"""Turn analysed photos into incidents: create new ones or merge into nearby ones of the same type."""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass

from .config import Config
from .db import row, rows
from .geo import haversine_m
from .vision import VisionResult

log = logging.getLogger(__name__)


@dataclass
class Change:
    incident_id: int
    created: bool                 # True = new incident, False = photo merged into an existing one
    old_severity: int | None      # before the merge (None when created)
    old_people: int | None


def apply_result(conn: sqlite3.Connection, cfg: Config, photo: dict, res: VisionResult) -> Change | None:
    """Store the result as an incident. Returns what changed, or None when there is nothing to report.

    "none" and severity 0 ("nothing", per the vision prompt) create no incident; "unknown" (failed or unclear
    analysis) does, marked for review.
    """
    if res.incident_type == "none" or (res.severity == 0 and res.incident_type != "unknown"):
        return None

    nearest, best = None, cfg.merge_radius_m * cfg.map_scale     # the radius is in scene metres
    for inc in rows(conn, "SELECT id, lat, lon FROM incidents WHERE type=?", (res.incident_type,)):
        d = haversine_m(photo["lat"], photo["lon"], inc["lat"], inc["lon"])
        if d <= best:
            nearest, best = inc, d

    if nearest:
        inc = row(conn, "SELECT * FROM incidents WHERE id=?", (nearest["id"],))
        confidence = max(inc["confidence"], res.confidence)
        conn.execute(
            "UPDATE incidents SET severity=?, visible_people=?, description=?, confidence=?, needs_review=?,"
            " last_seen=?, drone_id=?, photo_id=?, photo_count=photo_count+1 WHERE id=?",
            (max(inc["severity"], res.severity), max(inc["visible_people"], res.visible_people), res.description,
             confidence, int(confidence < cfg.min_confidence), photo["ts"], photo["drone_id"], photo["id"], inc["id"]),
        )
        incident_id = inc["id"]
        change = Change(incident_id, False, inc["severity"], inc["visible_people"])
        log.info("Photo #%d merged into incident #%d (%s, %.0f m away)", photo["id"], incident_id,
                 res.incident_type, best)
    else:
        cur = conn.execute(
            "INSERT INTO incidents(type, lat, lon, severity, visible_people, description, confidence, needs_review,"
            " first_seen, last_seen, drone_id, photo_id, photo_count) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1)",
            (res.incident_type, photo["lat"], photo["lon"], res.severity, res.visible_people, res.description,
             res.confidence, int(res.confidence < cfg.min_confidence), photo["ts"], photo["ts"], photo["drone_id"],
             photo["id"]),
        )
        incident_id = cur.lastrowid
        change = Change(incident_id, True, None, None)
        log.info("New incident #%d: %s sev=%d at %.5f, %.5f", incident_id, res.incident_type, res.severity,
                 photo["lat"], photo["lon"])

    conn.execute("UPDATE photos SET incident_id=? WHERE id=?", (incident_id, photo["id"]))
    return change


def list_incidents(conn: sqlite3.Connection, min_severity: int = 0, limit: int | None = None) -> list[dict]:
    """Incidents with their latest photo, most severe first."""
    sql = (
        "SELECT i.*, p.path AS photo_path, p.thumb AS photo_thumb FROM incidents i"
        " LEFT JOIN photos p ON p.id = i.photo_id WHERE i.severity >= ?"
        " ORDER BY i.severity DESC, i.visible_people DESC, i.last_seen DESC"
    )
    if limit:
        sql += f" LIMIT {int(limit)}"
    return rows(conn, sql, (min_severity,))
