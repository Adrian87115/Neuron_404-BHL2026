"""Vision analysis: one worker, one photo at a time, strict JSON validated by pydantic."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import re
import sqlite3
from collections.abc import Awaitable, Callable
from typing import Literal

from PIL import Image, ImageOps
from pydantic import BaseModel, Field, ValidationError

from . import config as C
from .config import Config
from .i18n import lang_name, t
from .llm import LLM, image_part
from .drones import PhotoEvent

log = logging.getLogger(__name__)

MAX_SIDE = 1024
THUMB_SIDE = 320

IncidentType = Literal["flood", "fire", "collapsed_building", "traffic_incident", "people_in_danger", "none", "unknown"]


class VisionResult(BaseModel):
    incident_type: IncidentType
    severity: int = Field(ge=0, le=5)
    visible_people: int = Field(ge=0)
    description: str = Field(min_length=1)
    confidence: float = Field(ge=0.0, le=1.0)


def fallback() -> VisionResult:
    return VisionResult(incident_type="unknown", severity=0, visible_people=0,
                        description=t("vision.failed"), confidence=0.0)


def system_prompt() -> str:
    return (
        "You analyse aerial photos taken by emergency-response drones. "
        "Reply with ONLY one JSON object, no markdown, no extra text, exactly with these keys:\n"
        '{"incident_type": "flood|fire|collapsed_building|traffic_incident|people_in_danger|none|unknown", '
        '"severity": 0-5, "visible_people": integer, '
        f'"description": "1-2 sentences in {lang_name()}", "confidence": 0.0-1.0}}\n'
        "severity: 0 = nothing, 5 = life-threatening and large scale. "
        "Most drone photos show an ordinary street, roofs or parked cars with nothing wrong: then use \"none\" "
        "with severity 0. Report an incident only if you can see it (smoke or flames, a crashed or overturned "
        "vehicle, cars touching each other or standing across the road or on the grass, a person lying on the ground, "
        "rubble, water over the street). "
        "Seen from above, intact buildings often have irregular or angled shapes, many small windows and grey "
        "paths or bare ground around them: that is normal. Report a collapsed building only for a heap of rubble "
        "where a building stood or a building with a broken-off part lying next to it. "
        "Use \"unknown\" if you cannot tell. "
        "confidence = how sure you are about incident_type. Describe only what is visible; do not guess locations."
    )


def prepare_image(path) -> tuple[str, Image.Image]:
    """Return (data URL of the image resized to max 1024 px, thumbnail image)."""
    with Image.open(path) as im:
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((MAX_SIDE, MAX_SIDE))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=85)
        thumb = im.copy()
        thumb.thumbnail((THUMB_SIDE, THUMB_SIDE))
    return "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode(), thumb


def parse_result(text: str) -> VisionResult:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M).strip()
    m = re.search(r"\{.*\}", text, flags=re.S)
    if not m:
        raise ValueError(f"no JSON object in reply: {text[:200]!r}")
    return VisionResult.model_validate(json.loads(m.group(0)))


async def analyse(llm: LLM, cfg: Config, data_url: str, source: str) -> VisionResult:
    messages: list[dict] = [
        {"role": "system", "content": system_prompt()},
        {"role": "user", "content": [
            # The file name is a hint for the mock LLM only; a real model must judge the pixels.
            {"type": "text", "text": "Analyse this drone photo. JSON only."
                                     + (f" (source file: {source})" if cfg.mock_llm else "")},
            image_part(data_url),
        ]},
    ]
    for attempt in (1, 2):
        try:
            res = await llm.chat(messages, model=cfg.vision_model, json_mode=True, purpose="vision")
        except Exception as e:  # network / Ollama errors
            log.error("Vision LLM call failed (attempt %d): %s", attempt, e)
            return fallback()
        try:
            return parse_result(res.content)
        except (ValueError, ValidationError) as e:
            log.warning("Invalid vision reply (attempt %d): %s", attempt, e)
            messages += [
                {"role": "assistant", "content": res.content},
                {"role": "user", "content": f"Your reply was invalid: {e}. Reply again with ONLY the JSON object."},
            ]
    return fallback()


class VisionWorker:
    def __init__(self, cfg: Config, conn: sqlite3.Connection, llm: LLM, queue: asyncio.Queue[PhotoEvent],
                 on_result: Callable[[dict, VisionResult], Awaitable[None]]):
        self.cfg, self.conn, self.llm, self.queue, self.on_result = cfg, conn, llm, queue, on_result
        self.busy: PhotoEvent | None = None
        self._task: asyncio.Task | None = None

    def start(self) -> None:
        self._task = self._task or asyncio.create_task(self._run(), name="vision")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _run(self) -> None:
        while True:
            ev = await self.queue.get()
            self.busy = ev
            try:
                await self.process(ev)
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Processing photo #%d failed", ev.photo_id)
            finally:
                self.busy = None
                self.queue.task_done()

    async def process(self, ev: PhotoEvent) -> None:
        data_url, thumb = await asyncio.to_thread(prepare_image, ev.path)
        thumb_path = C.THUMBS_DIR / (ev.path.stem + ".jpg")
        await asyncio.to_thread(thumb.save, thumb_path, "JPEG", quality=80)

        res = await analyse(self.llm, self.cfg, data_url, ev.source)
        needs_review = res.confidence < self.cfg.min_confidence
        self.conn.execute(
            "UPDATE photos SET analyzed=1, thumb=?, incident_type=?, severity=?, visible_people=?, description=?,"
            " confidence=?, needs_review=? WHERE id=?",
            (thumb_path.relative_to(C.OUTPUT_DIR).as_posix(), res.incident_type, res.severity, res.visible_people,
             res.description, res.confidence, int(needs_review), ev.photo_id),
        )
        log.info("Photo #%d → %s sev=%d people=%d conf=%.2f%s", ev.photo_id, res.incident_type, res.severity,
                 res.visible_people, res.confidence, " (needs review)" if needs_review else "")
        photo = dict(self.conn.execute("SELECT * FROM photos WHERE id=?", (ev.photo_id,)).fetchone())
        await self.on_result(photo, res)
