"""
Mock data for the bridge. All content is invented for development and demos.

    python seed_mock.py              write the four files into dropzone/ once
    python seed_mock.py --simulate   write them, then update every 3 seconds

Both commands OVERWRITE the four data files and clock.json in dropzone/.
This script needs only the standard library, and the bridge does not have to be
running (it picks the files up when it starts).
"""

import argparse
import json
import logging
import math
import os
import random
import time
from pathlib import Path

log = logging.getLogger("seed")

DROPZONE = Path(__file__).resolve().parent / "dropzone"

# Simulation tuning (all values are "per tick")
DRONE_STEP = 0.0003        # degrees travelled, roughly 20-35 metres
SCAN_STEP = 5              # scan progress gained
FRESHNESS_DECAY = 1        # freshness lost by events nobody is scanning
MIN_FRESHNESS = 20
SIGNAL_RECOVERY = 8        # signal regained while reconnecting
RECONNECTED_AT = 60        # signal level at which a drone is back online
TRAIL_LIMIT = 20           # replay points kept per drone
START_SIM_TIME = 60.0      # simulation seconds at the start of the mock run

STAGES = ("BEGIN", "DEPLOY", "ANALYZE", "BRIEF")
TIE_BREAKER_EVENT = "evt-002"

# Two events share this exact point on different floors (a stacked incident).
STACKED_BUILDING = [52.2491, 21.0436]


# ===========================================================================
# Step 1: Initial mock data
# ===========================================================================

def make_event(event_id, title, coords, floor, state, progress, freshness, tags,
               annotations, steps, citations, conflict=None):
    """Build one event. `conflict` is (warning, suppressed_single_cause)."""
    warning, suppressed = conflict if conflict else ("", "")
    return {
        "id": event_id,
        "title": title,
        "coords": list(coords),
        "floor_level": floor,
        "corroboration_state": state,
        "scan_progress": progress,
        "freshness_pct": freshness,
        "discipline_tags": tags,
        "photo_url": f"media/{event_id}.jpg",  # placeholder, no image file exists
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


def build_events():
    return [
        make_event(
            "evt-001", "Partial collapse, residents trapped", STACKED_BUILDING, 1,
            "confirmed", 100, 72, ["medics", "engineers"],
            [("collapsed slab", [0.12, 0.40, 0.55, 0.30]), ("survivor signal", [0.62, 0.55, 0.14, 0.20])],
            ["Keep bystanders clear of the damaged wall",
             "Engineers to assess and shore the structure before entry",
             "Medics to stage at the safe perimeter"],
            [("medrescue", "Crush injuries"), ("disaster-response-messages", "Trapped persons")],
        ),
        make_event(
            "evt-002", "Smoke above collapsed section", STACKED_BUILDING, 2,
            "scanning", 40, 95, ["firefighters", "engineers"],
            [("smoke plume", [0.30, 0.05, 0.42, 0.38])],
            ["Treat gas as possible until readings rule it out",
             "Avoid ignition sources near the building",
             "Request utility shut-off"],
            [("disaster-response-messages", "Fire and gas reports")],
            conflict=("Smoke seen, but gas sensor and caller reports disagree",
                      "Electrical fire as the only cause"),
        ),
        make_event(
            "evt-003", "Flooded underpass with stranded car", [52.2468, 21.0471], 0,
            "scanning", 65, 58, ["firefighters", "medics"],
            [("vehicle", [0.35, 0.50, 0.30, 0.22]), ("water line", [0.00, 0.66, 1.00, 0.08])],
            ["Do not drive into the water",
             "Check the vehicle for occupants",
             "Prepare warming blankets"],
            [("FirstAidQA", "Cold water exposure")],
        ),
        make_event(
            "evt-004", "Caller reports person down in courtyard", [52.2503, 21.0418], 0,
            "unverified_ring", 0, 88, ["medics"],
            [],
            ["Send a drone to confirm the location",
             "Keep the caller on the line"],
            [("FirstAidQA", "Unresponsive adult")],
        ),
        make_event(
            "evt-005", "Possible downed tram power line", [52.2472, 21.0405], 0,
            "unverified_ring", 0, 34, ["engineers"],
            [],
            ["Assume the line is live",
             "Cordon off the area",
             "Contact the tram operator to cut power"],
            [("disaster-response-messages", "Infrastructure damage")],
        ),
        make_event(
            "evt-006", "Walking wounded gathering at school gym", [52.2512, 21.0467], 0,
            "confirmed", 100, 20, ["medics"],
            [("group of people", [0.20, 0.35, 0.60, 0.45])],
            ["Set up triage at the entrance",
             "Count and tag casualties"],
            [("medrescue", "Mass casualty triage")],
        ),
    ]


def trail_point(coords, note, sim_time):
    return {"time": round(sim_time, 1), "coords": list(coords), "note": note}


def make_drone(drone_id, name, coords, status, battery, signal, event_id,
               trail=None, found=None):
    return {
        "id": drone_id,
        "name": name,
        "coords": coords,
        "status": status,
        "battery_pct": battery,
        "signal_pct": signal,
        "assigned_event_id": event_id,
        "offline_replay_trail": trail or [],
        "found_history": found or [],
    }


def build_drones():
    return [
        make_drone("drone-1", "Wisla", list(STACKED_BUILDING), "SCANNING", 76, 91,
                   "evt-002", found=["evt-006"]),
        make_drone("drone-2", "Bielik", [52.2486, 21.0442], "EN_ROUTE", 88, 84,
                   "evt-004"),
        make_drone("drone-3", "Sokol", [52.2474, 21.0462], "RECONNECTING", 54, 18,
                   "evt-003",
                   trail=[
                       trail_point([52.2480, 21.0452], "Signal weakening", START_SIM_TIME - 24),
                       trail_point([52.2477, 21.0457], "Link lost, recording onboard", START_SIM_TIME - 16),
                       trail_point([52.2474, 21.0462], "Water detected under bridge", START_SIM_TIME - 8),
                   ]),
        make_drone("drone-4", "Syrenka", [52.2485, 21.0442], "IDLE", 97, 99,
                   None, found=["evt-001"]),
    ]


def build_ai_stream():
    return {
        "pipeline_stage": "ANALYZE",
        "active_model": "qwen2.5:7b-local",
        "confidence_pct": 68,
        "thought_summary": "Floor 2 smoke has conflicting evidence. Asking the operator.",
        "pending_tie_breaker": build_tie_breaker(),
    }


def build_tie_breaker():
    return {
        "id": "tb-001",
        "prompt": "Smoke on floor 2: how should it be handled until confirmed?",
        "options": ["Treat as gas leak", "Treat as electrical fire", "Request drone re-scan"],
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


def build_world():
    return {
        "events": build_events(),
        "drones": build_drones(),
        "ai_stream": build_ai_stream(),
        "resources": build_resources(),
    }


# ===========================================================================
# Step 2: Writing files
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


def write_clock(sim_time):
    """Tell the bridge the simulation time. Write this BEFORE the data files."""
    return write_json("clock", {"sim_timestamp": round(sim_time, 1)})


def write_channels(world, channels):
    results = [write_json(channel, world[channel]) for channel in channels]
    return all(results)


# ===========================================================================
# Step 3: Simulation (one function per moving part)
# ===========================================================================

def clamp(value, low, high):
    return max(low, min(high, value))


def jitter(coords, amount):
    return [round(value + random.uniform(-amount, amount), 6) for value in coords]


def move_towards(coords, target, step):
    """Return (new_coords, arrived)."""
    d_lat, d_lng = target[0] - coords[0], target[1] - coords[1]
    distance = math.hypot(d_lat, d_lng)
    if distance <= step:
        return list(target), True
    ratio = step / distance
    return [round(coords[0] + d_lat * ratio, 6), round(coords[1] + d_lng * ratio, 6)], False


def next_waiting_event(world):
    """The first unconfirmed event that no drone is assigned to, or None."""
    taken = {drone["assigned_event_id"] for drone in world["drones"]}
    for event in world["events"]:
        if event["corroboration_state"] != "confirmed" and event["id"] not in taken:
            return event
    return None


def update_idle(drone, world):
    drone["battery_pct"] = clamp(drone["battery_pct"] + 2, 0, 100)
    event = next_waiting_event(world)
    if event:
        drone["assigned_event_id"] = event["id"]
        drone["status"] = "EN_ROUTE"
        log.info("%s dispatched to %s", drone["name"], event["id"])


def update_en_route(drone, event):
    drone["coords"], arrived = move_towards(drone["coords"], event["coords"], DRONE_STEP)
    if arrived:
        drone["status"] = "SCANNING"
        log.info("%s arrived at %s", drone["name"], event["id"])


def update_scanning(drone, event):
    drone["coords"] = jitter(event["coords"], 0.00005)  # hover around the site
    event["corroboration_state"] = "scanning"
    event["scan_progress"] = clamp(event["scan_progress"] + SCAN_STEP, 0, 100)
    event["freshness_pct"] = 100

    if event["scan_progress"] == 100:
        event["corroboration_state"] = "confirmed"
        drone["found_history"].append(event["id"])
        drone["assigned_event_id"] = None
        drone["status"] = "IDLE"
        log.info("%s confirmed %s", drone["name"], event["id"])


def update_reconnecting(drone, sim_time):
    drone["coords"] = jitter(drone["coords"], 0.0001)
    drone["signal_pct"] = clamp(drone["signal_pct"] + SIGNAL_RECOVERY, 0, 100)

    if drone["signal_pct"] >= RECONNECTED_AT:
        drone["status"] = "EN_ROUTE" if drone["assigned_event_id"] else "IDLE"
        note = "Signal restored"
        log.info("%s is back online", drone["name"])
    else:
        note = "Offline, recording onboard"

    drone["offline_replay_trail"].append(trail_point(drone["coords"], note, sim_time))
    del drone["offline_replay_trail"][:-TRAIL_LIMIT]


def update_drones(world, sim_time):
    events = {event["id"]: event for event in world["events"]}

    for drone in world["drones"]:
        status = drone["status"]

        if status == "RECONNECTING":
            update_reconnecting(drone, sim_time)
            continue

        drone["signal_pct"] = clamp(drone["signal_pct"] + random.randint(-3, 3), 70, 99)

        if status == "IDLE":
            update_idle(drone, world)
            continue

        drone["battery_pct"] = clamp(drone["battery_pct"] - 1, 5, 100)
        event = events[drone["assigned_event_id"]]
        if status == "EN_ROUTE":
            update_en_route(drone, event)
        else:
            update_scanning(drone, event)


def age_events(world):
    """Lower the freshness of every event that no drone is scanning right now."""
    being_scanned = {
        drone["assigned_event_id"]
        for drone in world["drones"]
        if drone["status"] == "SCANNING"
    }
    for event in world["events"]:
        if event["id"] not in being_scanned:
            event["freshness_pct"] = clamp(
                event["freshness_pct"] - FRESHNESS_DECAY, MIN_FRESHNESS, 100
            )


def update_ai_stream(world, tick_number):
    ai = world["ai_stream"]
    stage = STAGES[tick_number % len(STAGES)]
    confirmed = sum(e["corroboration_state"] == "confirmed" for e in world["events"])
    total = len(world["events"])

    summaries = {
        "BEGIN": f"Reading new reports. {confirmed} of {total} incidents confirmed.",
        "DEPLOY": "Matching idle drones to unverified incidents.",
        "ANALYZE": "Comparing drone observations with caller reports.",
        "BRIEF": f"Preparing operator brief: {total - confirmed} incidents still open.",
    }

    ai["pipeline_stage"] = stage
    ai["thought_summary"] = summaries[stage]
    ai["confidence_pct"] = clamp(ai["confidence_pct"] + random.randint(-4, 6), 40, 97)

    # The question stays open until the smoke incident has been confirmed.
    still_open = any(
        e["id"] == TIE_BREAKER_EVENT and e["corroboration_state"] != "confirmed"
        for e in world["events"]
    )
    ai["pending_tie_breaker"] = build_tie_breaker() if still_open else None


def tick(world, tick_number, sim_time):
    """Advance the world by one step. Changes `world` in place."""
    update_drones(world, sim_time)
    age_events(world)
    update_ai_stream(world, tick_number)


def all_confirmed(world):
    return all(e["corroboration_state"] == "confirmed" for e in world["events"])


def simulate(world, interval, max_ticks=None):
    log.info("Simulating every %.1fs. Press Ctrl+C to stop.", interval)
    tick_number = 0

    while max_ticks is None or tick_number < max_ticks:
        time.sleep(interval)
        tick_number += 1
        # Keeps rising even when the scenario restarts, so replay stays in order.
        sim_time = START_SIM_TIME + tick_number * interval

        if all_confirmed(world):
            log.info("All incidents confirmed, restarting the scenario")
            world = build_world()
        else:
            tick(world, tick_number, sim_time)

        write_clock(sim_time)
        write_channels(world, ("events", "drones", "ai_stream"))
        log.info(
            "tick %-4d t=%-7.1f %-7s | %s",
            tick_number,
            sim_time,
            world["ai_stream"]["pipeline_stage"],
            "  ".join(f"{d['name']}:{d['status']}" for d in world["drones"]),
        )


# ===========================================================================
# Step 4: Command line
# ===========================================================================

def main():
    parser = argparse.ArgumentParser(
        description="Write mock data into dropzone/ (overwrites the JSON files)."
    )
    parser.add_argument("--simulate", action="store_true", help="keep updating the data")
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

    world = build_world()
    if not (write_clock(START_SIM_TIME) and write_channels(world, world.keys())):
        return 1
    log.info("Wrote %d events and %d drones to %s",
             len(world["events"]), len(world["drones"]), DROPZONE)

    if args.simulate:
        try:
            simulate(world, args.interval, args.ticks)
        except KeyboardInterrupt:
            log.info("Simulation stopped")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
