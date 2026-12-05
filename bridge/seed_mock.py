"""
Mock data for the bridge, in the unified "mission" format the AI agent sends.
All content is invented for development and demos.

A small drone swarm (D_01 "Hugo-1" ...) patrols central Warsaw around
52.2319, 21.0067. Every danger lives in HIDDEN_DANGERS below and reaches
dangers_found only when a drone comes within DISCOVERY_RANGE of it.

    python seed_mock.py              write one fixed "mid-mission" picture
    python seed_mock.py --simulate   start with an empty map and let the
                                     drones discover the dangers over time

Both commands OVERWRITE dropzone/mission.json, and the bridge splits it into
the events, drones, ai_stream and resources channels. Placeholder drone photos
(real JPEG files) are written to the photos folder the first time; use the
same folder as the bridge (--photos-dir or PHOTOS_DIR, default ./photos).

Standard library only; the bridge does not have to be running.
"""

import argparse
import copy
import json
import logging
import math
import os
import random
import time
from datetime import datetime, timezone
from pathlib import Path

from mission import infer_danger_type
from placeholder_photos import write_placeholder

log = logging.getLogger("seed")

BRIDGE_DIR = Path(__file__).resolve().parent
DROPZONE = BRIDGE_DIR / "dropzone"


# ===========================================================================
# Step 1: Tuning
# ===========================================================================

START_SIM_TIME = "2026-12-05T18:20:00Z"   # simulation clock at the start of a run

DISCOVERY_RANGE = 0.0010     # degrees (~100 m): how close a drone must be to sense a danger
DRONE_STEP = 0.0005          # degrees flown per tick
CONFIDENCE_START = 0.45      # confidence at the moment of discovery
CONFIDENCE_STEP = 0.10       # gained per tick while a drone scans
CORROBORATION_BOOST = 0.08   # gained when a second drone confirms it
CONFIRM_THRESHOLD = 0.75     # promoted to "confirmed" at or above this
MAX_CONFIDENCE = 0.95
FRESHNESS_DECAY = 1          # freshness lost per tick by dangers no drone is on
MIN_FRESHNESS = 20
RECONNECT_TICKS = 2          # ticks a drone stays RECONNECTING
HOLD_TICKS = 3               # ticks the finished picture is held before a reset
MAX_THOUGHT_STEPS = 6

BLACKOUT_DRONE = "D_01"
ACTIVE_MODEL = "qwen2.5:7b"

# Concrete around the burning building blocks the radio link. The zone is a
# little wider than the discovery range, so the drone is offline when it
# captures the danger (it uploads the capture when the link comes back).
DEAD_ZONE_CENTER = [52.2319, 21.0067]
DEAD_ZONE_RADIUS = 0.0018

# Two dangers share this exact point (a collapse and a person trapped in it),
# so the dashboard groups them as a "2 DANGERS" stack.
FACADE = [52.2338, 21.0112]


# ===========================================================================
# Step 2: Time helpers
# ===========================================================================

def to_seconds(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()


def to_iso(seconds):
    spec = "seconds" if float(seconds).is_integer() else "milliseconds"
    moment = datetime.fromtimestamp(seconds, tz=timezone.utc)
    return moment.isoformat(timespec=spec).replace("+00:00", "Z")


START_SECONDS = to_seconds(START_SIM_TIME)


# ===========================================================================
# Step 3: The hidden scenario pool
#
# These dangers exist "in the world". The bridge and the dashboard learn about
# one only when it is copied into dangers_found. danger_type is left out on
# purpose for two of them, so the bridge's keyword inference is exercised.
# ===========================================================================

def citation(number, dataset, section):
    # Sections are invented, so they are marked MOCK.
    return {"ref_id": f"#{number}", "dataset": dataset, "section": f"MOCK - {section}"}


HIDDEN_DANGERS = [
    {
        "danger_id": "DG_001",
        "description": "Smoke detected near building roof",
        "coords": [52.2319, 21.0067],
        "danger_type": "fire",
        "photo_total": 2,
        "instructions": [
            "Establish 50m upwind perimeter around roof smoke plume.",
            "Check adjacent stairwell for trapped occupants before ventilation.",
        ],
        "citations": [
            citation(1, "medrescue", "Smoke & Thermal Hazard §3.1"),
            citation(2, "FirstAidQA", "Inhalation Triage §1.4"),
        ],
    },
    {
        "danger_id": "DG_002",
        "description": "Partial facade collapse, debris across the pavement",
        "coords": FACADE,
        "danger_type": "collapse",
        "photo_total": 1,
        "instructions": [
            "Keep bystanders 30m clear of the damaged facade.",
            "Structural check before any team enters the building line.",
        ],
        "citations": [citation(1, "medrescue", "Structural Collapse §2.2")],
    },
    {
        "danger_id": "DG_003",
        "description": "Person trapped under facade debris, responsive",
        "coords": FACADE,
        "danger_type": "medical",
        "photo_total": 1,
        "instructions": [
            "Talk to the casualty and keep them still.",
            "Do not lift heavy debris before rescue shoring is in place.",
            "Prepare for crush-injury care on release.",
        ],
        "citations": [
            citation(1, "medrescue", "Crush Injuries §4.3"),
            citation(2, "FirstAidQA", "Trapped Casualty §2.1"),
        ],
    },
    {
        "danger_id": "DG_004",
        "description": "Gas leak suspected at street utility valve",  # type inferred: hazmat
        "coords": [52.2296, 21.0031],
        "danger_type": None,
        "photo_total": 1,
        "instructions": [
            "Evacuate 100m around the valve and remove ignition sources.",
            "Ask the gas utility to isolate the supply.",
        ],
        "citations": [citation(1, "medrescue", "Gas & Chemical Exposure §5.1")],
    },
    {
        "danger_id": "DG_005",
        "description": "Injured cyclist lying near tram stop",  # type inferred: medical
        "coords": [52.2283, 21.0098],
        "danger_type": None,
        "photo_total": 1,
        "instructions": [
            "Check airway and breathing; do not move the neck.",
            "Stop tram traffic on the adjacent track.",
        ],
        "citations": [citation(1, "FirstAidQA", "Road Trauma Primary Survey §1.2")],
    },
]


def find_hidden(danger_id):
    return next(d for d in HIDDEN_DANGERS if d["danger_id"] == danger_id)


def photo_name(danger_id, number):
    return f"photos/{danger_id}_{number}.jpg"


def ensure_photos(photos_dir):
    """Write the placeholder JPEGs that do not exist yet. Returns how many were written."""
    written = 0
    for hidden in HIDDEN_DANGERS:
        kind = hidden["danger_type"] or infer_danger_type(hidden["description"])
        for number in range(1, hidden["photo_total"] + 1):
            target = Path(photos_dir) / f"{hidden['danger_id']}_{number}.jpg"
            written += write_placeholder(target, kind, variant=number - 1)
    return written


def publish_danger(danger_id, drone_id, sim_seconds, confidence=CONFIDENCE_START,
                   photos=1, freshness=100, extra_drones=()):
    """Copy a danger out of the hidden pool in the mission format."""
    hidden = find_hidden(danger_id)
    lat, lon = hidden["coords"]
    danger = {
        "danger_id": danger_id,
        "description": hidden["description"],
        "coordinates": {"lat": lat, "lon": lon},
        "photos": [photo_name(danger_id, n) for n in range(1, min(photos, hidden["photo_total"]) + 1)],
        "confidence": round(confidence, 2),
        "detected_at": to_iso(sim_seconds),
        "drone_ids": [drone_id, *extra_drones],
        "photo_count": 0,  # set below
        "freshness_pct": freshness,
        "instructions": list(hidden["instructions"]),
        "citations": copy.deepcopy(hidden["citations"]),
    }
    if hidden["danger_type"]:
        danger["danger_type"] = hidden["danger_type"]
    danger["photo_count"] = len(danger["photos"])
    return danger


def danger_coords(danger):
    return [danger["coordinates"]["lat"], danger["coordinates"]["lon"]]


# ===========================================================================
# Step 4: Drones, patrol routes, resources
# ===========================================================================

DRONE_PLANS = {
    "D_01": {  # flies over the burning roof, through the radio dead zone
        "name": "Hugo-1", "battery": 87, "start": [52.2297, 21.0122],
        "route": [[52.2305, 21.0090], [52.2319, 21.0067], [52.2336, 21.0040],
                  [52.2312, 21.0030], [52.2297, 21.0122]],
    },
    "D_02": {  # facade first, then past the roof to corroborate it
        "name": "Hugo-2", "battery": 91, "start": [52.2352, 21.0128],
        "route": [[52.2338, 21.0112], [52.2330, 21.0095], [52.2323, 21.0074],
                  [52.2352, 21.0128]],
    },
    "D_03": {  # south-west: valve and tram stop
        "name": "Hugo-3", "battery": 78, "start": [52.2272, 21.0062],
        "route": [[52.2296, 21.0031], [52.2283, 21.0098], [52.2272, 21.0062]],
    },
}


def make_drone(drone_id, coords=None, status="PATROLLING", battery=None, signal=92,
               danger_id=None, trail=None):
    plan = DRONE_PLANS[drone_id]
    lat, lon = coords or plan["start"]
    return {
        "drone_id": drone_id,
        "name": plan["name"],
        "status": status,
        "battery_pct": plan["battery"] if battery is None else battery,
        "signal_pct": signal,
        "coordinates": {"lat": round(lat, 6), "lon": round(lon, 6)},
        "assigned_danger_id": danger_id,
        "offline_replay_trail": trail or [],
    }


def drone_coords(drone):
    return [drone["coordinates"]["lat"], drone["coordinates"]["lon"]]


def set_drone_coords(drone, coords):
    drone["coordinates"] = {"lat": round(coords[0], 6), "lon": round(coords[1], 6)}


def trail_point(coords, note, sim_seconds):
    point = {"time": to_iso(sim_seconds), "lat": round(coords[0], 6), "lon": round(coords[1], 6)}
    if note:
        point["note"] = note
    return point


def build_resources():
    return {
        "datasets": [
            {"name": "medrescue", "records": 1420, "status": "INDEXED_OFFLINE"},
            {"name": "FirstAidQA", "records": 890, "status": "INDEXED_OFFLINE"},
        ],
        "field_units": [
            {"unit_id": "FIRE-1", "role": "fire", "status": "AVAILABLE",
             "coordinates": {"lat": 52.2280, "lon": 21.0150}},
            {"unit_id": "MED-1", "role": "medical", "status": "AVAILABLE",
             "coordinates": {"lat": 52.2345, "lon": 21.0160}},
            {"unit_id": "USAR-1", "role": "rescue", "status": "DEPLOYED",
             "coordinates": {"lat": 52.2341, "lon": 21.0119}},
            {"unit_id": "HAZMAT-1", "role": "hazmat", "status": "AVAILABLE",
             "coordinates": {"lat": 52.2268, "lon": 21.0010}},
        ],
    }


def make_ai_thinking(step, confidence, summary, steps):
    return {
        "active_model": ACTIVE_MODEL,
        "current_step": step,
        "confidence": round(confidence, 2),
        "thought_summary": summary,
        "thought_steps": list(steps[-MAX_THOUGHT_STEPS:]),
    }


def make_mission(sim_seconds, drones, dangers, ai_thinking, resources=None):
    mission = {
        "sim_time": to_iso(sim_seconds),
        "drones": drones,
        "dangers_found": dangers,
        "ai_thinking": ai_thinking,
    }
    if resources is not None:
        mission["resources"] = resources
    return mission


def build_showcase():
    """
    A fixed mid-mission picture with every danger found, written by plain
    `python seed_mock.py`. DG_001 and D_01 match the contract example.
    """
    now = START_SECONDS
    dg1 = publish_danger("DG_001", "D_01", to_seconds("2026-12-05T18:17:42Z"),
                         confidence=0.82, photos=2, freshness=95, extra_drones=["D_02"])
    dangers = [
        dg1,
        publish_danger("DG_002", "D_02", now - 150, confidence=0.88, freshness=70),
        publish_danger("DG_003", "D_02", now - 120, confidence=0.79, freshness=74),
        publish_danger("DG_004", "D_03", now - 90, confidence=0.61, freshness=100),
        publish_danger("DG_005", "D_03", now - 30, confidence=0.52, freshness=100),
    ]
    drones = [
        make_drone("D_01", [52.2297, 21.0122], "PATROLLING", 87, 92, "DG_001", trail=[
            trail_point([52.2305, 21.0090], "Signal lost", to_seconds("2026-12-05T18:16:10Z")),
            trail_point([52.2319, 21.0067], "Captured DG_001", to_seconds("2026-12-05T18:17:42Z")),
        ]),
        make_drone("D_02", [52.2330, 21.0095], "PATROLLING", 74, 88),
        make_drone("D_03", [52.2283, 21.0098], "SCANNING", 66, 81, "DG_005"),
    ]
    thinking = make_ai_thinking(
        "Cross-checking D_01 & D_02 thermal captures", 0.82,
        "Two drones corroborated roof smoke at DG_001; retrieved fire/inhalation protocol from medrescue.",
        ["Ingested 2 frames from D_01 and D_02 at 52.2319, 21.0067",
         "Confidence 0.82 exceeds threshold — promoted DG_001 to confirmed",
         "Queried medrescue & FirstAidQA for extraction checklist"],
    )
    return make_mission(now, drones, dangers, thinking, build_resources())


# ===========================================================================
# Step 5: Writing the file
# ===========================================================================

def write_json(name, data):
    """
    Write dropzone/<name>.json through a temporary file and a rename, so the
    bridge never reads a half-written file. Returns True on success.
    """
    DROPZONE.mkdir(parents=True, exist_ok=True)
    target = DROPZONE / f"{name}.json"
    temp = DROPZONE / f"{name}.json.seed.tmp"
    error = None

    for _ in range(5):  # Windows may briefly refuse while the file is being read
        try:
            temp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(temp, target)
            return True
        except OSError as exc:
            error = exc
            time.sleep(0.1)

    log.warning("Could not write %s: %s", target.name, error)
    return False


# ===========================================================================
# Step 6: Geometry helpers
# ===========================================================================

def clamp(value, low, high):
    return max(low, min(high, value))


def distance(a, b):
    """Straight-line distance in degrees (good enough for a few city blocks)."""
    return math.hypot(a[0] - b[0], a[1] - b[1])


def move_towards(coords, target, step):
    """Return (new_coords, arrived)."""
    remaining = distance(coords, target)
    if remaining <= step:
        return list(target), True
    ratio = step / remaining
    return [coords[i] + (target[i] - coords[i]) * ratio for i in (0, 1)], False


# ===========================================================================
# Step 7: The live simulation
#
# `dangers`, `drones` and `ai_thinking` are what the bridge sees. Everything
# else on the object is the simulator's private memory.
# ===========================================================================

class Simulation:

    def __init__(self, sim_seconds=START_SECONDS, run=1):
        self.run = run

        # --- published ----------------------------------------------------
        self.dangers = []
        self.drones = [make_drone(drone_id) for drone_id in DRONE_PLANS]
        self.log_steps = [f"Run {run}: swarm launched, {len(self.drones)} drones on patrol"]
        self.ai_thinking = make_ai_thinking(
            "Deploying swarm", 0.0,
            "No dangers reported yet. Drones are patrolling their sectors.", self.log_steps)

        # --- private ------------------------------------------------------
        self.next_waypoint = {drone_id: 0 for drone_id in DRONE_PLANS}
        self.blackout_done = False
        self.offline_position = None  # where the blackout drone really is
        self.offline_trail = []       # recorded onboard, published on reconnect
        self.offline_capture = None   # danger captured while offline
        self.reconnect_ticks_left = 0
        self.ticks_since_complete = 0
        self.news = []                # (current_step, summary, confidence) this tick

    def mission(self, sim_seconds, with_resources=False):
        return make_mission(sim_seconds, self.drones, self.dangers, self.ai_thinking,
                            build_resources() if with_resources else None)

    # ----- questions about the world ---------------------------------------

    def danger(self, danger_id):
        return next(d for d in self.dangers if d["danger_id"] == danger_id)

    def hidden_in_range(self, coords):
        """A danger nobody has found yet (not published, not stored onboard)."""
        found = {d["danger_id"] for d in self.dangers}
        if self.offline_capture:
            found.add(self.offline_capture["danger_id"])
        for hidden in HIDDEN_DANGERS:
            if hidden["danger_id"] not in found and distance(coords, hidden["coords"]) <= DISCOVERY_RANGE:
                return hidden
        return None

    def corroboration_in_range(self, drone_id, coords):
        """A published danger this drone has not reported yet."""
        for danger in self.dangers:
            if (drone_id not in danger["drone_ids"]
                    and distance(coords, danger_coords(danger)) <= DISCOVERY_RANGE):
                return danger
        return None

    def is_complete(self):
        return (len(self.dangers) == len(HIDDEN_DANGERS)
                and all(d["confidence"] >= CONFIRM_THRESHOLD for d in self.dangers)
                and all(d["status"] == "PATROLLING" for d in self.drones))

    def should_reset(self):
        return self.ticks_since_complete >= HOLD_TICKS

    # ----- one tick ---------------------------------------------------------

    def tick(self, sim_seconds):
        was_complete = self.is_complete()
        self.news = []
        attended = set()

        handlers = {
            "PATROLLING": self.patrol,
            "SCANNING": self.scan,
            "OFFLINE": self.fly_offline,
            "RECONNECTING": self.recover_link,
        }
        for drone in self.drones:
            handlers[drone["status"]](drone, sim_seconds, attended)

        self.age_dangers(attended)
        self.update_ai_thinking()

        if was_complete:
            self.ticks_since_complete += 1

    def say(self, step, summary, confidence):
        self.news.append((step, summary, confidence))
        self.log_steps.append(summary)

    # ----- drone behaviour, one method per status ---------------------------

    def fly_route(self, drone_id, coords):
        route = DRONE_PLANS[drone_id]["route"]
        index = self.next_waypoint[drone_id]
        coords, arrived = move_towards(coords, route[index], DRONE_STEP)
        if arrived:
            self.next_waypoint[drone_id] = (index + 1) % len(route)
        return coords

    @staticmethod
    def drain(drone):
        drone["battery_pct"] = clamp(drone["battery_pct"] - 1, 5, 100)
        drone["signal_pct"] = clamp(drone["signal_pct"] + random.randint(-3, 3), 70, 99)

    def patrol(self, drone, sim_seconds, attended):
        self.drain(drone)
        coords = self.fly_route(drone["drone_id"], drone_coords(drone))
        set_drone_coords(drone, coords)

        enters_dead_zone = (
            drone["drone_id"] == BLACKOUT_DRONE
            and not self.blackout_done
            and distance(coords, DEAD_ZONE_CENTER) <= DEAD_ZONE_RADIUS
        )
        if enters_dead_zone:
            self.lose_link(drone, sim_seconds)
            return

        hidden = self.hidden_in_range(coords)
        if hidden:
            self.discover(drone, hidden, sim_seconds, attended)
            return

        known = self.corroboration_in_range(drone["drone_id"], coords)
        if known:
            self.corroborate(drone, known, attended)

    def discover(self, drone, hidden, sim_seconds, attended):
        danger = publish_danger(hidden["danger_id"], drone["drone_id"], sim_seconds)
        self.dangers.append(danger)
        self.start_scanning(drone, danger, attended)
        self.say(f"Analyzing {drone['drone_id']} capture of {danger['danger_id']}",
                 f"{drone['drone_id']} autonomously found {danger['danger_id']} "
                 f"({danger['description']}); checking offline SOPs.",
                 danger["confidence"])
        log.info("%s DISCOVERED %s: %s", drone["drone_id"], danger["danger_id"], danger["description"])

    @staticmethod
    def start_scanning(drone, danger, attended):
        drone["status"] = "SCANNING"
        drone["assigned_danger_id"] = danger["danger_id"]
        attended.add(danger["danger_id"])

    def corroborate(self, drone, danger, attended):
        hidden = find_hidden(danger["danger_id"])
        danger["drone_ids"].append(drone["drone_id"])
        danger["confidence"] = round(min(MAX_CONFIDENCE, danger["confidence"] + CORROBORATION_BOOST), 2)
        if len(danger["photos"]) < hidden["photo_total"]:
            danger["photos"].append(photo_name(danger["danger_id"], len(danger["photos"]) + 1))
            danger["photo_count"] = len(danger["photos"])
        danger["freshness_pct"] = 100
        attended.add(danger["danger_id"])
        drones = " & ".join(danger["drone_ids"])
        self.say(f"Cross-checking {drones} captures of {danger['danger_id']}",
                 f"{drone['drone_id']} corroborated {danger['danger_id']}; "
                 f"confidence now {danger['confidence']:.2f} from {len(danger['drone_ids'])} drones.",
                 danger["confidence"])
        log.info("%s corroborated %s", drone["drone_id"], danger["danger_id"])

    def scan(self, drone, sim_seconds, attended):
        self.drain(drone)
        danger = self.danger(drone["assigned_danger_id"])
        attended.add(danger["danger_id"])
        danger["confidence"] = round(min(MAX_CONFIDENCE, danger["confidence"] + CONFIDENCE_STEP), 2)
        danger["freshness_pct"] = 100
        if danger["confidence"] < CONFIRM_THRESHOLD:
            return

        drone["status"] = "PATROLLING"
        drone["assigned_danger_id"] = None
        datasets = " & ".join(sorted({c["dataset"] for c in danger["citations"]}))
        self.say(f"Retrieving {datasets} protocol for {danger['danger_id']}",
                 f"Confidence {danger['confidence']:.2f} exceeds threshold — "
                 f"promoted {danger['danger_id']} to confirmed",
                 danger["confidence"])
        log.info("%s confirmed %s", drone["drone_id"], danger["danger_id"])

    # ----- the offline blackout ---------------------------------------------

    def lose_link(self, drone, sim_seconds):
        """From now on the published drone is frozen at its last known position."""
        drone["status"] = "OFFLINE"
        drone["signal_pct"] = 0
        self.offline_position = drone_coords(drone)
        self.offline_trail = [trail_point(self.offline_position, "Signal lost", sim_seconds)]
        self.say(f"Waiting for {drone['drone_id']} to reconnect",
                 f"{drone['drone_id']} lost its link near {DEAD_ZONE_CENTER[0]}, {DEAD_ZONE_CENTER[1]}; "
                 "it keeps flying and recording onboard.", 0.3)
        log.info("%s lost its link and continues on its own", drone["drone_id"])

    def fly_offline(self, drone, sim_seconds, attended):
        self.offline_position = self.fly_route(drone["drone_id"], self.offline_position)

        if distance(self.offline_position, DEAD_ZONE_CENTER) > DEAD_ZONE_RADIUS:
            self.reconnect(drone, sim_seconds, attended)
            return

        note = None  # plain onboard breadcrumb
        if self.offline_capture is None:
            hidden = self.hidden_in_range(self.offline_position)
            if hidden:
                self.offline_capture = publish_danger(hidden["danger_id"], drone["drone_id"], sim_seconds)
                note = f"Captured {hidden['danger_id']}"
                log.info("%s captured %s while offline (not published yet)",
                         drone["drone_id"], hidden["danger_id"])
        self.offline_trail.append(trail_point(self.offline_position, note, sim_seconds))

    def reconnect(self, drone, sim_seconds, attended):
        """Publish everything recorded onboard, all in the same tick."""
        self.offline_trail.append(trail_point(self.offline_position, "Signal restored, uploading", sim_seconds))
        drone["status"] = "RECONNECTING"
        drone["signal_pct"] = 35
        set_drone_coords(drone, self.offline_position)
        drone["offline_replay_trail"] = self.offline_trail
        self.reconnect_ticks_left = RECONNECT_TICKS
        self.blackout_done = True  # one blackout per demo loop

        danger, self.offline_capture = self.offline_capture, None
        if danger:
            self.dangers.append(danger)
            drone["assigned_danger_id"] = danger["danger_id"]
            attended.add(danger["danger_id"])
            self.say(f"Ingesting offline capture of {danger['danger_id']} from {drone['drone_id']}",
                     f"{drone['drone_id']} reconnected and replayed {len(self.offline_trail)} trail points "
                     f"with an onboard capture of {danger['danger_id']} ({danger['description']}).",
                     danger["confidence"])
            log.info("%s is back and published %s", drone["drone_id"], danger["danger_id"])

    def recover_link(self, drone, sim_seconds, attended):
        drone["signal_pct"] = clamp(drone["signal_pct"] + 25, 0, 99)
        if drone["assigned_danger_id"]:
            attended.add(drone["assigned_danger_id"])
        self.reconnect_ticks_left -= 1
        if self.reconnect_ticks_left <= 0:
            drone["status"] = "SCANNING" if drone["assigned_danger_id"] else "PATROLLING"

    # ----- freshness and AI narration ---------------------------------------

    def age_dangers(self, attended):
        for danger in self.dangers:
            if danger["danger_id"] not in attended:
                danger["freshness_pct"] = clamp(danger["freshness_pct"] - FRESHNESS_DECAY, MIN_FRESHNESS, 100)

    def update_ai_thinking(self):
        """Describe the most important thing happening right now."""
        if self.news:
            step, summary, confidence = self.news[-1]
            summary = " ".join(item[1] for item in self.news)
        elif self.is_complete():
            step = "Briefing complete"
            confidence = sum(d["confidence"] for d in self.dangers) / len(self.dangers)
            summary = f"All {len(self.dangers)} dangers found and confirmed; checklists ready."
        elif any(d["status"] == "OFFLINE" for d in self.drones):
            step = f"Waiting for {BLACKOUT_DRONE} to reconnect"
            confidence = self.ai_thinking["confidence"]
            summary = f"No link to {BLACKOUT_DRONE}; it is recording onboard."
        elif any(d["status"] == "SCANNING" for d in self.drones):
            ids = [d["assigned_danger_id"] for d in self.drones if d["status"] == "SCANNING"]
            step = "Corroborating " + ", ".join(ids)
            confidence = min(self.danger(i)["confidence"] for i in ids)
            summary = f"Drones are scanning {', '.join(ids)} to raise confidence."
        else:
            step = "Monitoring swarm patrol"
            confidence = self.ai_thinking["confidence"]
            summary = f"Swarm patrolling. {len(self.dangers)} danger(s) on the map."

        self.ai_thinking = make_ai_thinking(step, confidence, summary, self.log_steps)


def simulate(sim, interval, max_ticks=None):
    log.info("Simulating every %.1fs. Press Ctrl+C to stop.", interval)
    tick_number = 0

    while max_ticks is None or tick_number < max_ticks:
        time.sleep(interval)
        tick_number += 1
        # Keeps rising across demo loops, so replay history stays in order.
        sim_seconds = START_SECONDS + tick_number * interval

        if sim.should_reset():
            sim = Simulation(sim_seconds, sim.run + 1)
            log.info("All dangers confirmed, starting demo loop %d", sim.run)
        else:
            sim.tick(sim_seconds)

        write_json("mission", sim.mission(sim_seconds))
        log.info(
            "tick %-4d %s dangers %d/%d | %s",
            tick_number, to_iso(sim_seconds), len(sim.dangers), len(HIDDEN_DANGERS),
            "  ".join(f"{d['drone_id']}:{d['status']}" for d in sim.drones),
        )


# ===========================================================================
# Step 8: Command line
# ===========================================================================

def main():
    parser = argparse.ArgumentParser(
        description="Write a mock mission into dropzone/mission.json (overwrites it)."
    )
    parser.add_argument("--simulate", action="store_true",
                        help="run the live danger-discovery demo")
    parser.add_argument("--interval", type=float, default=3.0, help="seconds between updates")
    parser.add_argument("--ticks", type=int, help="stop after this many updates")
    parser.add_argument("--photos-dir", default=os.environ.get("PHOTOS_DIR"),
                        help="where placeholder photos go; use the bridge's folder "
                             "(default: PHOTOS_DIR, else ./photos)")
    args = parser.parse_args()

    if args.interval <= 0:
        parser.error("--interval must be greater than 0")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    photos_dir = Path(args.photos_dir).expanduser().resolve() if args.photos_dir else BRIDGE_DIR / "photos"
    written = ensure_photos(photos_dir)
    if written:
        log.info("Wrote %d placeholder photo(s) to %s", written, photos_dir)

    if args.simulate:
        sim = Simulation()
        mission = sim.mission(START_SECONDS, with_resources=True)
    else:
        mission = build_showcase()

    if not write_json("mission", mission):
        return 1
    log.info("Wrote %d danger(s) and %d drones to %s",
             len(mission["dangers_found"]), len(mission["drones"]), DROPZONE / "mission.json")

    if args.simulate:
        try:
            simulate(sim, args.interval, args.ticks)
        except KeyboardInterrupt:
            log.info("Simulation stopped")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
