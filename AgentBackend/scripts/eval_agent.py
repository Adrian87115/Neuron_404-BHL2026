"""Measure how well the agent understands natural-language commands (tool calling accuracy).

Each case in eval/cases.jsonl is an operator message with the tool call(s) we expect. The script runs the
agent's real decision loop: same system prompt, state snapshot, tool list and correction round as
dronet/agent.py, against the configured LLM. Tools run on a fixed fake state (3 drones, 4 incidents) and
reject what the real tools reject (unknown drones, points outside the area). Reading tools (status, incident
list) may be called in addition to what is expected; actions must match: drone, direction, incident, point.

    venv/bin/python scripts/eval_agent.py                       # all cases, model from config.toml
    venv/bin/python scripts/eval_agent.py --repeat 3            # each case 3x (the model is not deterministic)
    venv/bin/python scripts/eval_agent.py --only dir- typo-     # cases whose id starts with these
    venv/bin/python scripts/eval_agent.py --model qwen3.5:9b-16k --think

Results: a summary on stdout and every run in eval/results/<time>-<model>.json.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from dronet.agent import DroNetAgent, parse_direction, parse_drone_ids, run_turn  # noqa: E402
from dronet.config import Area, load_config  # noqa: E402
from dronet.i18n import set_language  # noqa: E402
from dronet.llm import make_llm  # noqa: E402
from dronet.drones import DIRECTIONS  # noqa: E402

READ_TOOLS = {"get_status", "list_incidents", "get_incident", "get_output_paths"}
DRONES = ["drone-1", "drone-2", "drone-3"]

# ------------------------------------------------------------------ fixed fake state
# The area the eval cases were written for (Warsaw centre), independent of config.toml.
EVAL_AREA = Area(lat_min=52.2150, lat_max=52.2450, lon_min=20.9900, lon_max=21.0400)

FAKE_DRONES = [
    {"id": "drone-1", "state": "flying", "battery": 81.0, "lat": 52.2301, "lon": 21.0102, "focus": None,
     "target": None, "photos_sent": 14},
    {"id": "drone-2", "state": "flying", "battery": 64.0, "lat": 52.2389, "lon": 21.0244, "focus": None,
     "target": None, "photos_sent": 11},
    {"id": "drone-3", "state": "flying", "battery": 23.0, "lat": 52.2197, "lon": 20.9981, "focus": None,
     "target": None, "photos_sent": 9},
]
FAKE_INCIDENTS = [
    {"id": 1, "type": "fire", "type_label": "pożar", "severity": 4, "visible_people": 3, "lat": 52.22471,
     "lon": 20.99754, "confidence": 0.83, "needs_review": False, "description": "Ogień i gęsty dym nad budynkiem."},
    {"id": 2, "type": "collapsed_building", "type_label": "zawalony budynek", "severity": 3, "visible_people": 2,
     "lat": 52.23453, "lon": 20.99362, "confidence": 0.62, "needs_review": False,
     "description": "Częściowo zawalony budynek, gruz na jezdni."},
    {"id": 3, "type": "flood", "type_label": "powódź", "severity": 2, "visible_people": 1, "lat": 52.23010,
     "lon": 21.02010, "confidence": 0.81, "needs_review": False, "description": "Zalana ulica."},
    {"id": 4, "type": "traffic_incident", "type_label": "wypadek drogowy", "severity": 2, "visible_people": 0,
     "lat": 52.22050, "lon": 21.03100, "confidence": 0.74, "needs_review": False,
     "description": "Zderzenie dwóch samochodów na skrzyżowaniu."},
]


class FakeApp:
    """Just enough of DroNet for DroNetAgent._state_snapshot()."""

    def __init__(self, cfg=None):
        self.cfg = cfg or load_config()
        self.cfg.area = EVAL_AREA
        self.fleet = SimpleNamespace(status=lambda: {"paused": False, "queue": 0, "drones": FAKE_DRONES})

    def incidents(self, min_severity: int = 0, limit: int | None = None) -> list[dict]:
        out = [i for i in FAKE_INCIDENTS if i["severity"] >= min_severity]
        return out[:limit] if limit else out


def snapshot() -> str:
    return DroNetAgent._state_snapshot(SimpleNamespace(app=FakeApp()))


# ------------------------------------------------------------------ fake tools (validate like the real ones)
def _drones(value) -> list[str] | None:
    ids = parse_drone_ids(value)
    if ids is not None:
        unknown = [i for i in ids if i not in DRONES]
        if unknown:
            raise ValueError(f"unknown drone(s): {', '.join(unknown)}; available: {', '.join(DRONES)}")
    return ids


def run_tool(name: str, args: dict, area) -> str:
    """Returns the text for the model; raises ValueError like the real tool would."""
    if name == "get_status":
        return json.dumps({"paused": False, "drones": FAKE_DRONES, "incidents": len(FAKE_INCIDENTS)},
                          ensure_ascii=False)
    if name == "list_incidents":
        return json.dumps(FakeApp().incidents(int(args.get("min_severity") or 0), args.get("limit")),
                          ensure_ascii=False)
    if name == "get_incident":
        inc = next((i for i in FAKE_INCIDENTS if i["id"] == int(args.get("id", 0))), None)
        if not inc:
            raise ValueError(f"no incident #{args.get('id')}")
        return json.dumps(inc, ensure_ascii=False)
    if name == "get_output_paths":
        return "Dashboard: http://127.0.0.1:5173 · report: output/report.md · plan: output/plan.md"
    if name == "focus_drones":
        ids = _drones(args.get("drone_ids"))
        who = ", ".join(ids or DRONES)
        if args.get("incident_id") is not None:
            if int(args["incident_id"]) not in {i["id"] for i in FAKE_INCIDENTS}:
                raise ValueError(f"no incident #{args['incident_id']}")
            return f"{who} → around incident #{int(args['incident_id'])}"
        if args.get("direction"):
            d = parse_direction(args["direction"]) or args["direction"]
            if d not in DIRECTIONS:
                raise ValueError(f"unknown direction {d!r}; use one of {DIRECTIONS}")
            return f"{who} → {d}"
        if args.get("lat") is not None and args.get("lon") is not None:
            lat, lon = float(args["lat"]), float(args["lon"])
            if not (area.lat_min <= lat <= area.lat_max and area.lon_min <= lon <= area.lon_max):
                raise ValueError(f"point {lat:.5f}, {lon:.5f} is outside the drone area")
            return f"{who} → around {lat:.5f}, {lon:.5f}"
        raise ValueError("give a direction, an incident_id or lat+lon")
    if name in ("patrol_whole_area", "return_to_base"):
        ids = _drones(args.get("drone_ids"))
        return f"{', '.join(ids or DRONES)}: {'patrolling the whole area' if name == 'patrol_whole_area' else 'returning to base'}"
    if name == "pause_simulation":
        return "Simulation paused."
    if name == "resume_simulation":
        return "Simulation resumed."
    if name == "show_incident_photos":
        if int(args.get("incident_id", 0)) not in {i["id"] for i in FAKE_INCIDENTS}:
            raise ValueError(f"no incident #{args.get('incident_id')}")
        return "Shown to the operator in the chat."
    if name == "show_latest_photos":
        if args.get("drone_id"):
            _drones(args["drone_id"])
        return "Shown to the operator in the chat."
    if name == "show_photo_report":
        return "Shown to the operator in the chat."
    if name == "create_action_plan":
        return "The plan was shown to the operator."
    raise ValueError(f"unknown tool {name}")


# ------------------------------------------------------------------ the agent's decision loop
async def run_case(llm, cfg, text: str) -> dict:
    """The agent's own loop (dronet.agent.run_turn) with fake tools. Returns calls, answer, latency."""
    history = [{"role": "user", "content": text}]
    calls = []

    async def execute(tc) -> str:
        try:
            result, ok = run_tool(tc.name, tc.arguments, cfg.area), True
        except (ValueError, TypeError, KeyError) as e:
            result, ok = f"Error: {e}", False
        calls.append({"tool": tc.name, "args": tc.arguments, "ok": ok, "result": result[:200]})
        return result

    started = time.perf_counter()
    turn = await run_turn(llm, cfg.text_model, history, snapshot, execute)
    return {"calls": calls, "answer": turn.answer, "corrections": turn.corrections, "corrected": bool(turn.corrections),
            "unverified": turn.unverified, "seconds": round(time.perf_counter() - started, 2)}


# ------------------------------------------------------------------ scoring
def _arg_ok(key: str, want, got) -> bool:
    if got is None:
        return want is None
    try:
        if key == "drone_ids":
            ids = parse_drone_ids(got)
            return (ids is None) if want == "all" else sorted(ids or []) == sorted(want)
        if key == "drone_id":
            return parse_drone_ids(got) == [want]
        if key == "direction":
            return (parse_direction(got) or got) == want
        if key in ("lat", "lon"):
            return abs(float(got) - float(want)) < 0.0011
        if key == "radius_m":
            return abs(float(got) - float(want)) < 1
        if key in ("incident_id", "id", "min_severity"):
            return int(got) == int(want)
    except (TypeError, ValueError):
        return False
    return got == want


def _matches(want: dict, got: dict) -> bool:
    if got["tool"] != want["tool"] or not got["ok"]:
        return False
    args, expected = got["args"], want.get("args", {})
    if want["tool"] == "focus_drones":
        # The real tool uses the first of: incident_id, direction, lat+lon. The right one must win.
        effective = ("incident_id" if args.get("incident_id") is not None else "direction" if args.get("direction")
                     else "point")
        wanted = "incident_id" if "incident_id" in expected else "direction" if "direction" in expected else "point"
        if effective != wanted:
            return False
    return all(_arg_ok(k, v, args.get(k)) for k, v in expected.items())


def score(case: dict, run: dict) -> tuple[bool, str]:
    done = [c for c in run["calls"] if c["ok"]]
    actions = [c for c in done if c["tool"] not in READ_TOOLS]
    alternatives = case.get("any_of") or [case["calls"]]
    for alt in alternatives:
        used, ok = set(), True
        for want in alt:
            hit = next((i for i, c in enumerate(done) if i not in used and _matches(want, c)), None)
            if hit is None:
                ok = False
                break
            used.add(hit)
        extra = [c for i, c in enumerate(done) if i not in used and c["tool"] not in READ_TOOLS]
        if ok and not extra:
            missing = [s for s in case.get("answer_has", []) if s not in run["answer"]]
            if missing:
                return False, f"answer lacks {missing}"
            if run.get("unverified"):
                return False, f"unverified facts in the answer: {run['unverified']}"
            return True, ""
    if not actions and any(alt for alt in alternatives):
        why = "no action" + (" (only: " + ", ".join(c["tool"] for c in run["calls"]) + ")" if run["calls"] else "")
        return False, why
    return False, "got " + "; ".join(f"{c['tool']}({json.dumps(c['args'], ensure_ascii=False)})"
                                     f"{'' if c['ok'] else ' ✗'}" for c in run["calls"])


# ------------------------------------------------------------------ main
async def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--cases", default=str(ROOT / "eval" / "cases.jsonl"))
    p.add_argument("--only", nargs="*", help="case id prefixes")
    p.add_argument("--repeat", type=int, default=1)
    p.add_argument("--model", help="text model (default: config.toml)")
    p.add_argument("--think", action="store_true", help="enable the model's thinking")
    p.add_argument("--temperature", type=float)
    p.add_argument("--mock", action="store_true", help="fake LLM (checks the script, not the model)")
    a = p.parse_args()

    cfg = load_config()
    update = {k: v for k, v in {"text_model": a.model, "temperature": a.temperature,
                                "think": True if a.think else None, "mock_llm": True if a.mock else None}.items()
              if v is not None}
    cfg = cfg.model_copy(update=update)
    cfg.area = EVAL_AREA          # the fake state's incidents lie here, whatever config.toml says
    set_language(cfg.language)
    llm = make_llm(cfg)

    cases = [json.loads(line) for line in Path(a.cases).read_text(encoding="utf-8").splitlines() if line.strip()]
    if a.only:
        cases = [c for c in cases if any(c["id"].startswith(x) for x in a.only)]
    print(f"Model {cfg.text_model} (think={cfg.think}, temperature={cfg.temperature}), "
          f"{len(cases)} cases × {a.repeat}\n")

    results, by_cat, times = [], defaultdict(lambda: [0, 0]), []
    for case in cases:
        for r in range(a.repeat):
            try:
                run = await run_case(llm, cfg, case["text"])
                ok, why = score(case, run)
            except Exception as e:                       # e.g. Ollama not running
                run, ok, why = ({"calls": [], "answer": "", "corrections": [], "corrected": False, "unverified": [],
                                 "seconds": 0}, False, f"error: {e}")
            results.append({"id": case["id"], "cat": case["cat"], "text": case["text"], "pass": ok, "why": why, **run})
            by_cat[case["cat"]][0] += ok
            by_cat[case["cat"]][1] += 1
            times.append(run["seconds"])
            mark = "✓" if ok else "✗"
            fix = f" (correction: {', '.join(run['corrections'])})" if run["corrections"] else ""
            print(f"{mark} {case['id']:<9} {run['seconds']:5.1f}s  {case['text']}{fix}"
                  + (f"\n    → {why}" if not ok else ""))

    passed = sum(r["pass"] for r in results)
    print(f"\nAccuracy: {passed}/{len(results)} = {passed / max(1, len(results)):.0%}")
    for cat, (ok, n) in by_cat.items():
        print(f"  {cat:<20} {ok}/{n}")
    if times:
        print(f"Latency: median {statistics.median(times):.1f} s, max {max(times):.1f} s")
        fixes = [c for r in results for c in r["corrections"]]
        print(f"Correction rounds: {fixes.count('action_claim')} action claims, {fixes.count('unverified')} "
              f"unverified facts; unverified facts left in final answers: {sum(bool(r['unverified']) for r in results)}")

    out_dir = ROOT / "eval" / "results"
    out_dir.mkdir(parents=True, exist_ok=True)
    tag = "mock" if cfg.mock_llm else cfg.text_model.replace(":", "_").replace("/", "_")
    out = out_dir / f"{datetime.now():%Y%m%d-%H%M%S}-{tag}{'-think' if cfg.think else ''}.json"
    out.write_text(json.dumps({"model": cfg.text_model, "think": cfg.think, "temperature": cfg.temperature,
                               "accuracy": passed / max(1, len(results)), "passed": passed, "total": len(results),
                               "by_category": {k: {"passed": v[0], "total": v[1]} for k, v in by_cat.items()},
                               "results": results}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"Saved {out.relative_to(ROOT)}")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
