"""
The unified "mission" contract with the AI agent team, and its normalization.

One mission payload carries the whole picture at one moment:

    {
      "sim_time": "2026-12-05T18:20:00Z",      ISO-8601 string or a number
      "drones": [...],                         drone_id, name, status, battery_pct,
                                               signal_pct, coordinates {lat, lon},
                                               assigned_danger_id, offline_replay_trail
      "dangers_found": [...],                  danger_id, description, coordinates,
                                               photos, confidence (0-1), detected_at,
                                               drone_ids, photo_count, danger_type,
                                               freshness_pct, instructions, citations
      "ai_thinking": {...},                    optional: active_model, current_step,
                                               confidence, thought_summary, thought_steps
      "resources": {...}                       optional: datasets, field_units
    }

normalize_mission() turns it into the payloads of the existing channels
(events, drones, ai_stream, resources), in the shape the dashboard reads.
Pure functions only: no I/O, no database, no locks.
"""

import math
import re
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath

# ===========================================================================
# Time
# ===========================================================================


def parse_sim_time(value):
    """
    Return (seconds as float, original label or None), or (None, None).

    Numbers pass through. ISO-8601 strings become Unix seconds (UTC; a time
    without a zone is taken as UTC). Numeric strings such as "12.5" count as
    numbers.
    """
    if isinstance(value, bool):
        return None, None
    if isinstance(value, (int, float)):
        return (float(value), None) if math.isfinite(value) else (None, None)
    if not isinstance(value, str) or not value.strip():
        return None, None

    text = value.strip()
    try:
        number = float(text)
    except ValueError:
        pass
    else:
        return (number, None) if math.isfinite(number) else (None, None)

    try:
        # Python 3.10 does not accept a trailing "Z".
        moment = datetime.fromisoformat(re.sub(r"[zZ]$", "+00:00", text))
    except ValueError:
        return None, None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.timestamp(), text


def iso_from_seconds(seconds):
    """Unix seconds -> "2026-12-05T18:20:00Z" (only for values that look like Unix time)."""
    if seconds is None or seconds < 1e9:
        return None
    moment = datetime.fromtimestamp(seconds, tz=timezone.utc)
    return moment.isoformat(timespec="seconds").replace("+00:00", "Z")


# ===========================================================================
# Danger types
# ===========================================================================

DANGER_TYPES = ("fire", "collapse", "hazmat", "medical")

# Checked in this order; the first match wins. English and Polish stems,
# because the agent's knowledge base is partly in Polish.
_DANGER_KEYWORDS = {
    "fire": r"fire|smoke|flame|burn|blaze|ember|thermal hotspot|pożar|pozar|dym|ogie|płom|plom|spalon",
    "collapse": r"collaps|structur|debris|rubble|crack|facade|façade|cave.?in|landslide|zawal|zawał|gruz|katastrof|osuw|pęknię|pekni",
    "hazmat": r"hazmat|gas|leak|chemical|toxic|spill|fume|ammonia|chlorine|radiat|biohazard|gaz|wyciek|chemicz|toksycz|skaż|skaz",
    "medical": r"medic|injur|casualt|wound|victim|unconscious|unresponsive|person down|bleed|trapped|survivor|triage|ranny|ranni|poszkodowan|nieprzytomn|ofiar|uwięzi|uwiezi",
}
_DANGER_PATTERNS = {kind: re.compile(pattern, re.IGNORECASE) for kind, pattern in _DANGER_KEYWORDS.items()}

# Free-form types the agent might send, mapped onto the four filter types.
_DANGER_ALIASES = {
    "smoke": "fire", "fire_smoke": "fire", "wildfire": "fire",
    "structural": "collapse", "structural_collapse": "collapse", "building_collapse": "collapse",
    "gas": "hazmat", "gas_leak": "hazmat", "chemical": "hazmat", "toxic": "hazmat",
    "injury": "medical", "casualty": "medical", "casualties": "medical", "trapped": "medical",
    "trapped_persons": "medical", "person_down": "medical",
}


def infer_danger_type(text):
    """'fire', 'collapse', 'hazmat', 'medical' from keywords in text, else 'unknown'."""
    text = text or ""
    for kind in DANGER_TYPES:
        if _DANGER_PATTERNS[kind].search(text):
            return kind
    return "unknown"


def canonical_danger_type(value, description):
    """Return (danger_type, inferred?). A given type is kept if it is one of the four."""
    if isinstance(value, str) and value.strip():
        key = value.strip().lower().replace(" ", "_").replace("-", "_")
        if key in DANGER_TYPES:
            return key, False
        if key in _DANGER_ALIASES:
            return _DANGER_ALIASES[key], False
        guessed = infer_danger_type(value)
        if guessed != "unknown":
            return guessed, False
    return infer_danger_type(description), True


# ===========================================================================
# Small field helpers
# ===========================================================================

def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _pct(value):
    number = _number(value)
    return None if number is None else max(0.0, min(100.0, number))


def confidence_pct(value):
    """0.0-1.0 -> 0-100. Values above 1 are taken as already being a percentage."""
    number = _number(value)
    if number is None:
        return None
    pct = number * 100 if number <= 1 else number
    return round(max(0.0, min(100.0, pct)), 1)


def coords_of(item):
    """[lat, lon] from coordinates {lat, lon|lng}, coords [lat, lon], or lat/lon fields."""
    for key in ("coordinates", "coords"):
        value = item.get(key)
        if isinstance(value, dict):
            lat, lon = _number(value.get("lat")), _number(value.get("lon", value.get("lng")))
            if lat is not None and lon is not None:
                return [lat, lon]
        if isinstance(value, (list, tuple)) and len(value) >= 2:
            lat, lon = _number(value[0]), _number(value[1])
            if lat is not None and lon is not None:
                return [lat, lon]
    lat, lon = _number(item.get("lat")), _number(item.get("lon", item.get("lng")))
    return [lat, lon] if lat is not None and lon is not None else None


def _text_list(value):
    if isinstance(value, str):
        return [value] if value.strip() else []
    if not isinstance(value, list):
        return []
    return [str(v) for v in value if isinstance(v, (str, int, float)) and str(v).strip()]


def _require_id(item, keys, what, index):
    if not isinstance(item, dict):
        raise ValueError(f"{what}[{index}] must be a JSON object")
    for key in keys:
        value = item.get(key)
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
            return str(value).strip()
    raise ValueError(f"{what}[{index}] needs a '{keys[0]}'")


def photo_path(value, photos_dir):
    """
    Keep a photo reference that the dashboard can resolve against /photos.

    Relative paths ("photos/DG_001_1.jpg", "DG_001_1.jpg") and URLs are kept.
    An absolute path inside the photos folder becomes "photos/<relative path>";
    any other absolute path is reduced to its file name (best guess).
    """
    text = str(value).strip().replace("\\", "/") if value is not None else ""
    if not text or re.match(r"^[a-z][a-z0-9+.-]*://", text, re.IGNORECASE) or text.startswith("data:"):
        return text or None
    is_windows_abs = PureWindowsPath(text).is_absolute() and re.match(r"^[A-Za-z]:/", text)
    if not (text.startswith("/") or is_windows_abs):
        return text
    if photos_dir is not None:
        try:
            relative = Path(text).resolve().relative_to(Path(photos_dir).resolve())
            return f"photos/{relative.as_posix()}"
        except (ValueError, OSError):
            pass
    return f"photos/{PurePosixPath(text).name}"


# ===========================================================================
# Normalizers, one per section of the mission payload
# ===========================================================================

_DRONE_KEYS = {"drone_id", "id", "coordinates", "coords", "lat", "lon", "lng", "offline_replay_trail"}


def normalize_trail_point(point):
    if not isinstance(point, dict):
        return None
    coords = coords_of(point)
    if coords is None:
        return None
    seconds, label = parse_sim_time(point.get("time", point.get("t")))
    out = {key: value for key, value in point.items() if key not in ("coordinates", "lat", "lon", "lng")}
    out["coords"] = coords
    if seconds is not None:
        out["t"] = seconds
    if label is not None:
        out["time"] = label
    return out


def normalize_drone(item, index):
    drone_id = _require_id(item, ("drone_id", "id"), "drones", index)
    out = {key: value for key, value in item.items() if key not in _DRONE_KEYS}
    out["id"] = drone_id
    out["name"] = str(item.get("name") or drone_id)
    out["coords"] = coords_of(item)
    trail = item.get("offline_replay_trail")
    out["offline_replay_trail"] = [
        p for p in (normalize_trail_point(p) for p in (trail if isinstance(trail, list) else [])) if p
    ]
    if "assigned_danger_id" not in out:
        out["assigned_danger_id"] = item.get("assigned_event_id")
    return out


def normalize_citation(item, index):
    if isinstance(item, str):
        return {"ref_id": f"#{index + 1}", "dataset": None, "section": item}
    if not isinstance(item, dict):
        return None
    out = dict(item)
    out.setdefault("ref_id", f"#{index + 1}")
    return out


_DANGER_KEYS = {"danger_id", "id", "description", "coordinates", "coords", "lat", "lon", "lng",
                "confidence", "drone_ids", "photos", "photo_count", "danger_type", "freshness_pct",
                "instructions", "citations", "detected_at"}


def normalize_danger(item, index, photos_dir=None):
    danger_id = _require_id(item, ("danger_id", "id"), "dangers_found", index)
    description = str(item.get("description") or item.get("title") or danger_id)
    danger_type, inferred = canonical_danger_type(item.get("danger_type"), description)
    photos = [p for p in (photo_path(p, photos_dir) for p in _text_list(item.get("photos"))) if p]
    photo_count = _number(item.get("photo_count"))
    detected_seconds, detected_label = parse_sim_time(item.get("detected_at"))
    citations = item.get("citations")

    out = {key: value for key, value in item.items() if key not in _DANGER_KEYS}
    out.update(
        id=danger_id,
        title=description,
        description=description,
        coords=coords_of(item),
        danger_type=danger_type,
        danger_type_inferred=inferred,
        confidence=_number(item.get("confidence")),
        confidence_pct=confidence_pct(item.get("confidence")),
        discovered_by=_text_list(item.get("drone_ids")),
        photos=photos,
        photo_count=int(photo_count) if photo_count is not None else len(photos),
        freshness_pct=_pct(item.get("freshness_pct")),
        instructions=_text_list(item.get("instructions")),
        citations=[c for c in (normalize_citation(c, i) for i, c in
                               enumerate(citations if isinstance(citations, list) else [])) if c],
        detected_at=detected_label if detected_label is not None else item.get("detected_at"),
        detected_ts=detected_seconds,
    )
    return out


def normalize_ai_thinking(item, sim_label=None):
    if not isinstance(item, dict):
        raise ValueError("'ai_thinking' must be a JSON object")
    out = dict(item)
    out["confidence_pct"] = confidence_pct(item.get("confidence"))
    out["thought_steps"] = _text_list(item.get("thought_steps"))
    if sim_label is not None:
        out["sim_time"] = sim_label
    return out


def normalize_unit(item, index):
    if not isinstance(item, dict):
        return None
    unit_id = str(item.get("unit_id") or item.get("id") or f"unit-{index + 1}")
    role = str(item.get("role") or item.get("type") or "")
    out = {key: value for key, value in item.items() if key not in ("coordinates", "lat", "lon", "lng")}
    out.update(id=unit_id, name=str(item.get("name") or unit_id), type=role.upper(), coords=coords_of(item))
    return out


def normalize_resources(item):
    if not isinstance(item, dict):
        raise ValueError("'resources' must be a JSON object")
    out = dict(item)
    units = item.get("field_units", item.get("units"))
    if isinstance(units, list):
        out.pop("units", None)
        out["field_units"] = [u for u in (normalize_unit(u, i) for i, u in enumerate(units)) if u]
    return out


# ===========================================================================
# The whole payload
# ===========================================================================

def normalize_mission(payload, photos_dir=None):
    """
    Split a mission payload into channel payloads.

    Returns (sim_seconds or None, sim_label or None, {channel: payload}).
    Sections that are absent are left out, so a partial update keeps the
    other channels as they are. Raises ValueError on a malformed payload.
    """
    if not isinstance(payload, dict):
        raise ValueError("a mission must be a JSON object")

    sections = ("drones", "dangers_found", "ai_thinking", "resources")
    if not any(key in payload for key in sections):
        raise ValueError("a mission needs at least one of: " + ", ".join(sections))

    seconds, label = None, None
    if payload.get("sim_time") is not None:
        seconds, label = parse_sim_time(payload["sim_time"])
        if seconds is None:
            raise ValueError("'sim_time' must be an ISO-8601 string or a number")

    channels = {}
    if "dangers_found" in payload:
        dangers = payload["dangers_found"]
        if not isinstance(dangers, list):
            raise ValueError("'dangers_found' must be a JSON array")
        channels["events"] = [normalize_danger(d, i, photos_dir) for i, d in enumerate(dangers)]
    if "drones" in payload:
        drones = payload["drones"]
        if not isinstance(drones, list):
            raise ValueError("'drones' must be a JSON array")
        channels["drones"] = [normalize_drone(d, i) for i, d in enumerate(drones)]
    if payload.get("ai_thinking") is not None:
        channels["ai_stream"] = normalize_ai_thinking(payload["ai_thinking"], label)
    if payload.get("resources") is not None:
        channels["resources"] = normalize_resources(payload["resources"])

    return seconds, label, channels
