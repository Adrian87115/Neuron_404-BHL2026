"""output/report.md: incidents sorted by severity, with photos (relative paths)."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from urllib.parse import quote

from . import config as C
from .config import Config, now_iso
from .i18n import t, type_label
from .incidents import list_incidents
from .mapgen import write_atomic


def generate_report(conn: sqlite3.Connection, cfg: Config) -> Path:
    incidents = list_incidents(conn)
    out = [f"# {t('report.title')}", "", f"{t('report.generated')}: {now_iso()}  ",
           f"{t('report.count')}: {len(incidents)}", ""]
    if not incidents:
        out.append(t("report.none"))
    for i in incidents:
        review = f" — **{t('map.needs_review')}**" if i["needs_review"] else ""
        out += [
            f"## #{i['id']} {type_label(i['type'])} — {t('map.severity').lower()} {i['severity']}/5{review}",
            "",
        ]
        if i["photo_path"]:
            out += [f"![#{i['id']}]({quote(i['photo_path'])})", ""]
        out += [
            f"- **{t('map.position')}:** {i['lat']:.5f}, {i['lon']:.5f}",
            f"- **{t('map.description')}:** {i['description']}",
            f"- **{t('map.people')}:** {i['visible_people']}",
            f"- **{t('map.confidence')}:** {i['confidence']:.0%}",
            f"- **{t('map.time')}:** {i['first_seen']} → {i['last_seen']}",
            f"- **{t('map.drone_id')}:** {i['drone_id']} · {t('map.photos')}: {i['photo_count']}",
            "",
        ]
    write_atomic(C.REPORT_PATH, "\n".join(out))
    return C.REPORT_PATH
