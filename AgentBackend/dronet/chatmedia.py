"""Photo reports for the IDE chat: lists of ACP content blocks (text + images).

chat_images in config.toml:
  "inline"   - ACP image blocks (base64 JPEG, max CHAT_IMAGE_SIDE px) + a link to the full photo
  "markdown" - only markdown ![](file://...) images, for clients that ignore image blocks
  "both"     - both of the above
"""

from __future__ import annotations

import asyncio
import base64
import io
import sqlite3
from pathlib import Path

from acp.schema import ImageContentBlock, TextContentBlock
from PIL import Image, ImageOps

from . import config as C
from .config import Config
from .i18n import t, type_label

CHAT_IMAGE_SIDE = 640
Block = TextContentBlock | ImageContentBlock


def _encode(path: Path) -> str:
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((CHAT_IMAGE_SIDE, CHAT_IMAGE_SIDE))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=80)
    return base64.b64encode(buf.getvalue()).decode()


async def photo_blocks(cfg: Config, rel_path: str, caption: str) -> list[Block]:
    """Caption + the photo (as configured). rel_path is relative to output/."""
    path = C.OUTPUT_DIR / rel_path
    if not path.is_file():
        return [TextContentBlock(text=caption + f"\n_({t('chat.photo_missing')})_\n\n")]
    uri = path.as_uri()
    blocks: list[Block] = [TextContentBlock(text=caption + "\n")]
    if cfg.chat_images in ("inline", "both"):
        data = await asyncio.to_thread(_encode, path)
        blocks.append(ImageContentBlock(data=data, mime_type="image/jpeg", uri=uri))
    if cfg.chat_images in ("markdown", "both"):
        blocks.append(TextContentBlock(text=f"\n![{path.name}]({uri})\n"))
    blocks.append(TextContentBlock(text=f"\n[{t('chat.full_photo')}]({uri})\n\n---\n\n"))
    return blocks


def incident_caption(i: dict) -> str:
    review = f" — ⚠ **{t('map.needs_review')}**" if i["needs_review"] else ""
    return (f"### #{i['id']} {type_label(i['type'])} — {t('map.severity').lower()} {i['severity']}/5{review}\n"
            f"{i['description']}\n\n"
            f"{t('map.people')}: **{i['visible_people']}** · {t('map.confidence')}: {i['confidence']:.0%} · "
            f"{t('map.position')}: {i['lat']:.5f}, {i['lon']:.5f} · {t('map.photos')}: {i['photo_count']} · "
            f"{t('map.drone_id')}: {i['drone_id']} · {t('map.time')}: {i['last_seen']}")


def _photo_caption(p: dict) -> str:
    if not p["analyzed"]:
        what = t("chat.not_analysed")
    else:
        inc = f" → #{p['incident_id']}" if p["incident_id"] else ""
        what = (f"{type_label(p['incident_type'])} {p['severity']}/5, {t('map.people').lower()} "
                f"{p['visible_people']}, {t('map.confidence').lower()} {p['confidence']:.0%}{inc}\n{p['description']}")
    return (f"**{t('chat.photo')} #{p['id']}** — {p['drone_id']}, {p['ts']}, {p['lat']:.5f}, {p['lon']:.5f}\n"
            f"{what}")


async def incident_report(conn: sqlite3.Connection, cfg: Config, incidents: list[dict]) -> list[Block]:
    """One section per incident with its latest photo."""
    if not incidents:
        return [TextContentBlock(text=t("msg.no_incidents"))]
    blocks: list[Block] = [TextContentBlock(text=f"## {t('chat.report_title')} ({len(incidents)})\n\n")]
    for i in incidents:
        blocks += await photo_blocks(cfg, i["photo_path"] or "", incident_caption(i))
    return blocks


async def incident_photos(conn: sqlite3.Connection, cfg: Config, incident: dict, limit: int) -> list[Block]:
    """An incident and its most recent photos."""
    photos = [dict(r) for r in conn.execute(
        "SELECT * FROM photos WHERE incident_id=? ORDER BY id DESC LIMIT ?", (incident["id"], limit))]
    blocks: list[Block] = [TextContentBlock(text=incident_caption(incident) + "\n\n")]
    for p in photos:
        blocks += await photo_blocks(cfg, p["path"], _photo_caption(p))
    return blocks


async def latest_photos(conn: sqlite3.Connection, cfg: Config, drone_id: str | None, limit: int) -> list[Block]:
    """The most recent photos sent by the drones (also those without an incident)."""
    sql, params = "SELECT * FROM photos", ()
    if drone_id:
        sql, params = sql + " WHERE drone_id=?", (drone_id,)
    photos = [dict(r) for r in conn.execute(sql + " ORDER BY id DESC LIMIT ?", (*params, limit))]
    if not photos:
        return [TextContentBlock(text=t("chat.no_photos"))]
    blocks: list[Block] = [TextContentBlock(text=f"## {t('chat.latest_photos')}\n\n")]
    for p in photos:
        blocks += await photo_blocks(cfg, p["path"], _photo_caption(p))
    return blocks
