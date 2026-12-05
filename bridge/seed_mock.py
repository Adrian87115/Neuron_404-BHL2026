"""
Mock data for the bridge: a drone swarm that discovers hazards on its own.
All content is invented for development and demos.

The map starts (almost) empty: every hazard lives in HIDDEN_HAZARDS below and
reaches events.json only when a patrolling drone comes within DISCOVERY_RANGE
of it. Event IDs look like EVT-001 and drone IDs like D-01.

    python seed_mock.py              write a fixed "mid-mission" picture once
    python seed_mock.py --simulate   start with ONE radio tip on the map, then
                                     let four patrolling drones find the rest

Both commands OVERWRITE the four data files and clock.json in dropzone/.
This script needs only the standard library, and the bridge does not have to be
running (it picks the files up when it starts).
"""

import argparse
import copy
import json
import logging
import math
import os
import random
import time
from pathlib import Path

log = logging.getLogger("seed")

DROPZONE = Path(__file__).resolve().parent / "dropzone"


# ===========================================================================
# Step 1: Tuning
# ===========================================================================

START_SIM_TIME = 60.0        # simulation seconds at the start of a mock run

DISCOVERY_RANGE = 0.0025     # degrees: how close a drone must be to sense a hazard
DRONE_STEP = 0.0006          # degrees flown per tick
DISCOVERY_PROGRESS = 25      # scan progress at the moment of discovery
SCAN_STEP = 15               # scan progress gained per tick
FRESHNESS_DECAY = 1          # freshness lost per tick by events no drone is on
MIN_FRESHNESS = 20
RECONNECT_TICKS = 2          # ticks a drone stays RECONNECTING
TIE_BREAKER_TICKS = 5        # ticks until the mock operator answers
HOLD_TICKS = 2               # ticks the finished picture is held before reset

TIP_EVENT = "EVT-004"          # the only hazard known at the start
TIE_BREAKER_EVENT = "EVT-002"  # the dust-or-smoke conflict
BLACKOUT_DRONE = "D-03"

# Two hazards share this exact point on different floors (a stacked incident).
STACKED_BUILDING = [52.2491, 21.0436]

# Concrete around the collapsed building blocks the radio link. The zone is a
# little wider than the discovery range, so the drone is offline when it senses
# the building.
DEAD_ZONE_CENTER = STACKED_BUILDING
DEAD_ZONE_RADIUS = 0.0030

ACTIVE_MODEL = "qwen2.5:7b-local"  # the local LLM named in ai_stream.json

SWARM = "AUTONOMOUS_SWARM"
EXTERNAL = "EXTERNAL_TIP"
DISPATCH = "RADIO_DISPATCH"


# ===========================================================================
# Step 2: The hidden scenario pool
#
# These hazards exist "in the world". The bridge and dashboard learn about one
# only when it is copied into events.json. Order matters for the stacked
# building: a drone in range of both floors reports the first one listed.
# ===========================================================================

def make_hazard(hazard_id, title, coords, floor, tags, annotations, steps,
                citations, conflict=None):
    """The fixed facts of a hazard. `conflict` is (warning, suppressed_single_cause)."""
    warning, suppressed = conflict if conflict else ("", "")
    return {
        "id": hazard_id,
        "title": title,
        "coords": list(coords),
        "floor_level": floor,
        "discipline_tags": tags,
        "photo_url": f"media/{hazard_id}.jpg",  # placeholder, no image file exists
        # bbox is [x, y, width, height] as fractions (0-1) of the photo
        "annotations": [{"label": label, "bbox": bbox} for label, bbox in annotations],
        "conflict_flag": {
            "has_conflict": conflict is not None,
            "warning": warning,
            "suppressed_single_cause": suppressed,
        },
        "steps": steps,
        # Section names are invented and marked MOCK so nobody mistakes them
        # for real references.
        "citations": [
            {"ref_id": f"#{number}", "dataset": dataset, "section": f"MOCK - {section}"}
            for number, (dataset, section) in enumerate(citations, start=1)
        ],
    }


HIDDEN_HAZARDS = [
    make_hazard(
        "EVT-001", "Partial collapse, residents trapped", STACKED_BUILDING, 1,
        ["medics", "engineers"],
        [("collapsed slab", [0.12, 0.40, 0.55, 0.30]), ("survivor signal", [0.62, 0.55, 0.14, 0.20])],
        ["Keep bystanders clear of the damaged wall",
         "Engineers to assess and shore the structure before entry",
         "Medics to stage at the safe perimeter"],
        [("medrescue", "Crush injuries"), ("disaster-response-messages", "Trapped persons")],
    ),
    make_hazard(
        "EVT-002", "Dust or smoke plume above collapsed section", STACKED_BUILDING, 2,
        ["firefighters", "engineers"],
        [("plume", [0.30, 0.05, 0.42, 0.38])],
        ["Treat the plume as smoke until a thermal re-scan rules it out",
         "Avoid ignition sources near the building",
         "Request utility shut-off"],
        [("disaster-response-messages", "Fire and gas reports")],
        conflict=("Plume looks like smoke, but the low thermal reading suggests collapse dust",
                  "Structure fire as the only cause"),
    ),
    make_hazard(
        "EVT-003", "Flooded underpass with stranded car", [52.2442, 21.0505], 0,
        ["firefighters", "medics"],
        [("vehicle", [0.35, 0.50, 0.30, 0.22]), ("water line", [0.00, 0.66, 1.00, 0.08])],
        ["Do not drive into the water",
         "Check the vehicle for occupants",
         "Prepare warming blankets"],
        [("FirstAidQA", "Cold water exposure")],
    ),
    make_hazard(
        "EVT-004", "Caller reports person down in courtyard", [52.2530, 21.0385], 0,
        ["medics"],
        [],
        ["Send a drone to confirm the location",
         "Keep the caller on the line"],
        [("FirstAidQA", "Unresponsive adult")],
    ),
    make_hazard(
        "EVT-005", "Possible downed tram power line", [52.2440, 21.0378], 0,
        ["engineers"],
        [("cable on track", [0.18, 0.58, 0.64, 0.12])],
        ["Assume the line is live",
         "Cordon off the area",
         "Contact the tram operator to cut power"],
        [("disaster-response-messages", "Infrastructure damage")],
    ),
    make_hazard(
        "EVT-006", "Walking wounded gathering at school gym", [52.2532, 21.0505], 0,
        ["medics"],
        [("group of people", [0.20, 0.35, 0.60, 0.45])],
        ["Set up triage at the entrance",
         "Count and tag casualties"],
        [("medrescue", "Mass casualty triage")],
    ),
]


def find_hazard(hazard_id):
    return next(h for h in HIDDEN_HAZARDS if h["id"] == hazard_id)


def publish_event(hazard_id, discovery_type, discovered_by, discovered_at,
                  state, progress, freshness=100):
    """Copy a hazard out of the hidden pool and add the live fields."""
    return {
        **copy.deepcopy(find_hazard(hazard_id)),
        "discovery_type": discovery_type,
        "discovered_by": discovered_by,
        "discovered_at": round(discovered_at, 1),
        "corroboration_state": state,
        "scan_progress": progress,
        "freshness_pct": freshness,
    }


# ===========================================================================
# Step 3: Drones, patrol routes and the other channels
# ===========================================================================

# Each drone loops over its waypoints. One sector each.
DRONE_PLANS = {
    "D-01": {  # north-west
        "name": "Wisla", "battery": 92, "start": [52.2495, 21.0360],
        "route": [[52.2530, 21.0385], [52.2540, 21.0420], [52.2510, 21.0390], [52.2495, 21.0360]],
    },
    "D-02": {  # north-east, then back past the building
        "name": "Bielik", "battery": 88, "start": [52.2533, 21.0460],
        "route": [[52.2530, 21.0500], [52.2508, 21.0450], [52.2533, 21.0460]],
    },
    "D-03": {  # centre: flies into the dead zone
        "name": "Sokol", "battery": 81, "start": [52.2455, 21.0436],
        "route": [[52.2480, 21.0436], [52.2470, 21.0455], [52.2455, 21.0462], [52.2455, 21.0436]],
    },
    "D-04": {  # south
        "name": "Syrenka", "battery": 97, "start": [52.2430, 21.0440],
        "route": [[52.2440, 21.0505], [52.2428, 21.0440], [52.2440, 21.0378], [52.2428, 21.0440]],
    },
}


def trail_point(coords, note, sim_time):
    return {"time": round(sim_time, 1), "coords": list(coords), "note": note}


def make_drone(drone_id, coords=None, status="PATROLLING", battery=None, signal=95,
               event_id=None, trail=None, found=None):
    plan = DRONE_PLANS[drone_id]
    return {
        "id": drone_id,
        "name": plan["name"],
        "coords": list(coords or plan["start"]),
        "status": status,
        "battery_pct": plan["battery"] if battery is None else battery,
        "signal_pct": signal,
        "assigned_event_id": event_id,
        "offline_replay_trail": trail or [],
        "found_history": found or [],
    }


def make_ai_stream(stage, confidence, summary, tie_breaker=None):
    return {
        "pipeline_stage": stage,
        "active_model": ACTIVE_MODEL,
        "confidence_pct": confidence,
        "thought_summary": summary,
        "pending_tie_breaker": tie_breaker,
    }


def make_tie_breaker(run=1):
    return {
        "id": f"tb-{run:03d}",  # new id on every demo loop
        "prompt": "Plume on floor 2: dust or smoke? How should it be handled?",
        "options": ["Treat as fire smoke", "Treat as collapse dust", "Request thermal re-scan"],
    }


def build_resources():
    return {
        "datasets": [
            {"name": "medrescue", "offline": True, "use": "Rescue medicine guidance"},
            {"name": "FirstAidQA", "offline": True, "use": "First aid questions and answers"},
            {"name": "disaster-response-messages", "offline": True, "use": "Classifying incident reports"},
        ],
        "units": [
            {"id": "USAR-1", "type": "USAR", "status": "DEPLOYED", "coords": [52.2493, 21.0430]},
            {"id": "MED-1", "type": "MED", "status": "AVAILABLE", "coords": [52.2465, 21.0420]},
            {"id": "MED-2", "type": "MED", "status": "DEPLOYED", "coords": [52.2510, 21.0463]},
            {"id": "FIRE-1", "type": "FIRE", "status": "AVAILABLE", "coords": [52.2458, 21.0488]},
        ],
    }


def build_showcase():
    """
    A fixed mid-mission picture with all six hazards, written by plain
    `python seed_mock.py`. Useful for building dashboard views without waiting.
    """
    events = [
        publish_event("EVT-004", EXTERNAL, DISPATCH, 12, "unverified_ring", 0, 45),
        publish_event("EVT-006", SWARM, "D-02", 24, "confirmed", 100, 62),
        publish_event("EVT-005", SWARM, "D-04", 28, "confirmed", 100, 20),
        publish_event("EVT-001", SWARM, "D-03", 36, "scanning", 25, 95),
        publish_event("EVT-002", SWARM, "D-02", 42, "scanning", 100, 90),
        publish_event("EVT-003", SWARM, "D-04", 48, "scanning", 55, 100),
    ]
    drones = [
        make_drone("D-01"),
        make_drone("D-02", [52.2508, 21.0450], found=["EVT-006", "EVT-002"]),
        make_drone("D-03", [52.2465, 21.0459], "RECONNECTING", 62, 35, "EVT-001",
                   trail=[
                       trail_point([52.2461, 21.0436], "Link lost, recording onboard", 28),
                       trail_point([52.2467, 21.0436], "Anomaly detected, capture stored onboard", 36),
                       trail_point([52.2480, 21.0436], "Offline, recording onboard", 44),
                       trail_point([52.2465, 21.0459], "Link restored, uploading capture", 52),
                   ]),
        make_drone("D-04", [52.2440, 21.0485], "SCANNING", 74, 91, "EVT-003",
                   found=["EVT-005"]),
    ]
    return {
        "events": events,
        "drones": drones,
        "ai_stream": make_ai_stream(
            "ANALYZE", 55, "Floor 2 plume has conflicting evidence. Asking the operator.",
            make_tie_breaker()),
        "resources": build_resources(),
    }


# ===========================================================================
# Step 4: Writing files
# ===========================================================================

def write_json(channel, data):
    """
    Write dropzone/<channel>.json through a temporary file and a rename, so the
    bridge never reads a half-written file. Returns True on success.
    """
    DROPZONE.mkdir(parents=True, exist_ok=True)
    target = DROPZONE / f"{channel}.json"
    temp = DROPZONE / f"{channel}.json.seed.tmp"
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


def write_world(channels, sim_time):
    """Write the clock FIRST, so the bridge stamps the data with the new time."""
    results = [write_json("clock", {"sim_timestamp": round(sim_time, 1)})]
    results += [write_json(name, data) for name, data in channels.items()]
    return all(results)


# ===========================================================================
# Step 5: Geometry helpers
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
    return [round(coords[i] + (target[i] - coords[i]) * ratio, 6) for i in (0, 1)], False


# ===========================================================================
# Step 6: The live simulation
#
# `events`, `drones` and `ai_stream` are what the bridge sees. Everything else
# on the object is the simulator's private memory and is never written out.
# ===========================================================================

class Simulation:

    def __init__(self, sim_time=START_SIM_TIME, run=1):
        self.run = run

        # --- published ----------------------------------------------------
        self.events = [
            publish_event(TIP_EVENT, EXTERNAL, DISPATCH, sim_time, "unverified_ring", 0)
        ]
        self.drones = [make_drone(drone_id) for drone_id in DRONE_PLANS]
        self.ai_stream = make_ai_stream(
            "BEGIN", 30, "Radio dispatch reports a person down. Swarm is starting its patrol.")

        # --- private ------------------------------------------------------
        self.next_waypoint = {drone_id: 0 for drone_id in DRONE_PLANS}
        self.blackout_done = False
        self.offline_position = None  # where D-03 really is while offline
        self.offline_trail = []       # recorded onboard, published on reconnect
        self.offline_capture = None   # event found while offline
        self.reconnect_ticks_left = 0
        self.tie_ticks_left = None    # None means no question is open
        self.ticks_since_complete = 0
        self.discoveries = []         # news of the current tick
        self.briefs = []

    def channels(self):
        return {"events": self.events, "drones": self.drones, "ai_stream": self.ai_stream}

    # ----- questions about the world ---------------------------------------

    def event(self, event_id):
        return next(e for e in self.events if e["id"] == event_id)

    def tip_in_range(self, coords):
        """An unverified report on the map that no drone is working on yet."""
        taken = {d["assigned_event_id"] for d in self.drones}
        for event in self.events:
            if (event["corroboration_state"] == "unverified_ring"
                    and event["id"] not in taken
                    and distance(coords, event["coords"]) <= DISCOVERY_RANGE):
                return event
        return None

    def hidden_hazard_in_range(self, coords):
        """A hazard nobody has found yet (not on the map, not stored onboard)."""
        found = {e["id"] for e in self.events}
        if self.offline_capture:
            found.add(self.offline_capture["id"])
        for hazard in HIDDEN_HAZARDS:
            if hazard["id"] not in found and distance(coords, hazard["coords"]) <= DISCOVERY_RANGE:
                return hazard
        return None

    def is_complete(self):
        return (len(self.events) == len(HIDDEN_HAZARDS)
                and all(e["corroboration_state"] == "confirmed" for e in self.events))

    def should_reset(self):
        return self.ticks_since_complete >= HOLD_TICKS

    # ----- one tick ---------------------------------------------------------

    def tick(self, sim_time):
        was_complete = self.is_complete()
        self.discoveries, self.briefs = [], []

        self.resolve_tie_breaker()

        handlers = {
            "PATROLLING": self.patrol,
            "SCANNING": self.scan,
            "OFFLINE_RECON": self.fly_offline,
            "RECONNECTING": self.recover_link,
        }
        for drone in self.drones:
            handlers[drone["status"]](drone, sim_time)

        self.age_events()
        self.update_ai_stream()

        if was_complete:
            self.ticks_since_complete += 1

    # ----- drone behaviour, one method per status ---------------------------

    def fly_route(self, drone_id, coords):
        route = DRONE_PLANS[drone_id]["route"]
        index = self.next_waypoint[drone_id]
        coords, arrived = move_towards(coords, route[index], DRONE_STEP)
        if arrived:
            self.next_waypoint[drone_id] = (index + 1) % len(route)
        return coords

    def patrol(self, drone, sim_time):
        drone["battery_pct"] = clamp(drone["battery_pct"] - 1, 5, 100)
        drone["signal_pct"] = clamp(drone["signal_pct"] + random.randint(-3, 3), 70, 99)
        drone["coords"] = self.fly_route(drone["id"], drone["coords"])

        enters_dead_zone = (
            drone["id"] == BLACKOUT_DRONE
            and not self.blackout_done
            and distance(drone["coords"], DEAD_ZONE_CENTER) <= DEAD_ZONE_RADIUS
        )
        if enters_dead_zone:
            self.lose_link(drone, sim_time)
            return

        tip = self.tip_in_range(drone["coords"])
        if tip:
            self.verify_tip(drone, tip)
            return

        hazard = self.hidden_hazard_in_range(drone["coords"])
        if hazard:
            self.discover(drone, hazard, sim_time)

    def start_scanning(self, drone, event):
        drone["status"] = "SCANNING"
        drone["assigned_event_id"] = event["id"]

    def verify_tip(self, drone, event):
        event["corroboration_state"] = "scanning"
        event["scan_progress"] = DISCOVERY_PROGRESS
        event["freshness_pct"] = 100
        self.start_scanning(drone, event)
        self.discoveries.append(
            f"{drone['id']} reached the radio tip {event['id']}. The local LLM is "
            "analyzing the capture and checking offline SOPs.")
        log.info("%s is verifying the radio tip %s", drone["id"], event["id"])

    def discover(self, drone, hazard, sim_time):
        event = publish_event(hazard["id"], SWARM, drone["id"], sim_time,
                              "scanning", DISCOVERY_PROGRESS)
        self.events.append(event)
        self.start_scanning(drone, event)
        self.discoveries.append(self.describe_discovery(drone["id"], event))
        log.info("%s DISCOVERED %s: %s", drone["id"], event["id"], event["title"])

    @staticmethod
    def describe_discovery(drone_id, event):
        datasets = ", ".join(sorted({c["dataset"] for c in event["citations"]}))
        return (f"{drone_id} autonomously discovered {event['id']} ({event['title']}) while on patrol. "
                f"The local LLM ({ACTIVE_MODEL}) is analyzing the capture and checking "
                f"offline SOPs ({datasets}).")

    def scan(self, drone, sim_time):
        drone["battery_pct"] = clamp(drone["battery_pct"] - 1, 5, 100)
        drone["signal_pct"] = clamp(drone["signal_pct"] + random.randint(-3, 3), 70, 99)

        event = self.event(drone["assigned_event_id"])
        event["scan_progress"] = clamp(event["scan_progress"] + SCAN_STEP, 0, 100)
        event["freshness_pct"] = 100
        if event["scan_progress"] < 100:
            return

        # Scan finished: log it, free the drone, then confirm or ask the operator.
        drone["found_history"].append(event["id"])
        drone["assigned_event_id"] = None
        drone["status"] = "PATROLLING"

        if event["id"] == TIE_BREAKER_EVENT:
            self.tie_ticks_left = TIE_BREAKER_TICKS
            self.ai_stream["pending_tie_breaker"] = make_tie_breaker(self.run)
            self.briefs.append(f"Scan of {event['id']} is complete but dust and smoke "
                               "evidence conflict. Operator decision needed.")
            log.info("Tie-breaker opened for %s", event["id"])
        else:
            event["corroboration_state"] = "confirmed"
            self.briefs.append(f"{event['id']} confirmed by {drone['id']}: {event['title']}.")
            log.info("%s confirmed %s", drone["id"], event["id"])

    # ----- the offline blackout ---------------------------------------------

    def lose_link(self, drone, sim_time):
        """From now on the published drone is frozen at its last known position."""
        drone["status"] = "OFFLINE_RECON"
        drone["signal_pct"] = 0
        self.offline_position = list(drone["coords"])
        self.offline_trail = [trail_point(drone["coords"], "Link lost, recording onboard", sim_time)]
        log.info("%s lost its link and continues on its own", drone["id"])

    def fly_offline(self, drone, sim_time):
        self.offline_position = self.fly_route(drone["id"], self.offline_position)

        if distance(self.offline_position, DEAD_ZONE_CENTER) > DEAD_ZONE_RADIUS:
            self.reconnect(drone, sim_time)
            return

        note = "Offline, recording onboard"
        if self.offline_capture is None:
            hazard = self.hidden_hazard_in_range(self.offline_position)
            if hazard:
                self.offline_capture = publish_event(
                    hazard["id"], SWARM, drone["id"], sim_time, "scanning", DISCOVERY_PROGRESS)
                note = "Anomaly detected, capture stored onboard"
                log.info("%s found %s while offline (not published yet)", drone["id"], hazard["id"])

        self.offline_trail.append(trail_point(self.offline_position, note, sim_time))

    def reconnect(self, drone, sim_time):
        """Publish everything recorded onboard, all in the same tick."""
        self.offline_trail.append(
            trail_point(self.offline_position, "Link restored, uploading capture", sim_time))

        drone["status"] = "RECONNECTING"
        drone["signal_pct"] = 35
        drone["coords"] = list(self.offline_position)
        drone["offline_replay_trail"] = self.offline_trail
        self.reconnect_ticks_left = RECONNECT_TICKS
        self.blackout_done = True  # one blackout per demo loop

        event, self.offline_capture = self.offline_capture, None
        if event:
            self.events.append(event)
            drone["assigned_event_id"] = event["id"]
            self.discoveries.append(
                f"Replaying {len(self.offline_trail)} offline trail points. "
                + self.describe_discovery(drone["id"], event))
            log.info("%s is back and published %s", drone["id"], event["id"])

    def recover_link(self, drone, sim_time):
        drone["signal_pct"] = clamp(drone["signal_pct"] + 25, 0, 99)
        self.reconnect_ticks_left -= 1
        if self.reconnect_ticks_left <= 0:
            drone["status"] = "SCANNING" if drone["assigned_event_id"] else "PATROLLING"

    # ----- operator question, freshness and AI narration --------------------

    def resolve_tie_breaker(self):
        """The simulator does not read operator actions: it answers by itself."""
        if self.tie_ticks_left is None:
            return
        self.tie_ticks_left -= 1
        if self.tie_ticks_left > 0:
            return

        self.tie_ticks_left = None
        self.ai_stream["pending_tie_breaker"] = None
        self.event(TIE_BREAKER_EVENT)["corroboration_state"] = "confirmed"
        self.briefs.append(f"Mock operator answered the tie-breaker. {TIE_BREAKER_EVENT} confirmed.")
        log.info("Mock operator resolved the tie-breaker, %s confirmed", TIE_BREAKER_EVENT)

    def age_events(self):
        attended = {d["assigned_event_id"] for d in self.drones}
        for event in self.events:
            if event["id"] not in attended:
                event["freshness_pct"] = clamp(
                    event["freshness_pct"] - FRESHNESS_DECAY, MIN_FRESHNESS, 100)

    def update_ai_stream(self):
        """Describe the most important thing happening right now."""
        scanning = [self.event(d["assigned_event_id"])
                    for d in self.drones if d["status"] == "SCANNING"]
        offline = any(d["status"] == "OFFLINE_RECON" for d in self.drones)
        confidence = self.ai_stream["confidence_pct"]

        if self.discoveries:
            stage, confidence = "ANALYZE", 45
            summary = " ".join(self.discoveries)
        elif self.briefs:
            stage = "BRIEF"
            confidence = 55 if self.tie_ticks_left else 92
            summary = " ".join(self.briefs)
        elif self.tie_ticks_left:
            stage, confidence = "BRIEF", 55
            summary = f"Waiting for the operator decision on {TIE_BREAKER_EVENT}."
        elif self.is_complete():
            stage, confidence = "BRIEF", 95
            summary = f"All {len(self.events)} hazards discovered and confirmed."
        elif scanning:
            stage = "ANALYZE"
            average = sum(e["scan_progress"] for e in scanning) / len(scanning)
            confidence = int(40 + average / 2)
            summary = "Corroborating " + ", ".join(e["id"] for e in scanning) + "."
        else:
            stage = "DEPLOY"
            summary = f"Swarm patrolling. {len(self.events)} hazards on the map."

        if offline:
            summary += f" No link to {BLACKOUT_DRONE}."

        self.ai_stream.update(
            pipeline_stage=stage, confidence_pct=confidence, thought_summary=summary)


def simulate(sim, interval, max_ticks=None):
    log.info("Simulating every %.1fs. Press Ctrl+C to stop.", interval)
    tick_number = 0

    while max_ticks is None or tick_number < max_ticks:
        time.sleep(interval)
        tick_number += 1
        # Keeps rising across demo loops, so replay history stays in order.
        sim_time = START_SIM_TIME + tick_number * interval

        if sim.should_reset():
            sim = Simulation(sim_time, sim.run + 1)
            log.info("All hazards confirmed, starting demo loop %d", sim.run)
        else:
            sim.tick(sim_time)

        write_world(sim.channels(), sim_time)
        log.info(
            "tick %-4d t=%-7.1f %-7s hazards %d/%d | %s",
            tick_number, sim_time, sim.ai_stream["pipeline_stage"],
            len(sim.events), len(HIDDEN_HAZARDS),
            "  ".join(f"{d['id']}:{d['status']}" for d in sim.drones),
        )


# ===========================================================================
# Step 7: Command line
# ===========================================================================

def main():
    parser = argparse.ArgumentParser(
        description="Write mock data into dropzone/ (overwrites the JSON files)."
    )
    parser.add_argument("--simulate", action="store_true",
                        help="run the live hazard-discovery demo")
    parser.add_argument("--interval", type=float, default=3.0, help="seconds between updates")
    parser.add_argument("--ticks", type=int, help="stop after this many updates")
    args = parser.parse_args()

    if args.interval <= 0:
        parser.error("--interval must be greater than 0")

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
    )

    if args.simulate:
        sim = Simulation()
        channels = {**sim.channels(), "resources": build_resources()}
    else:
        channels = build_showcase()

    if not write_world(channels, START_SIM_TIME):
        return 1
    log.info("Wrote %d event(s) and %d drones to %s",
             len(channels["events"]), len(channels["drones"]), DROPZONE)

    if args.simulate:
        try:
            simulate(sim, args.interval, args.ticks)
        except KeyboardInterrupt:
            log.info("Simulation stopped")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
