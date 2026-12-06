"""ACP agent (agent-client-protocol 1.x): the operator talks to DroNet from the IDE over stdio.

Slash commands (/status, /incidents, /plan, /pause, /resume, /map, /help) run directly.
Free text goes to the text model, which answers via tools that read the database.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from typing import Any

from acp import PROTOCOL_VERSION, Agent, InitializeResponse, NewSessionResponse, PromptResponse
from acp.schema import (
    AgentCapabilities,
    AgentMessageChunk,
    AvailableCommand,
    AvailableCommandsUpdate,
    ContentToolCallContent,
    Implementation,
    PromptCapabilities,
    TextContentBlock,
    ToolCallProgress,
    ToolCallStart,
)

from . import __version__
from . import chatmedia
from . import config as C
from .app import DroNet
from .drones import DIRECTIONS
from .i18n import lang_name, t
from .planner import create_action_plan

log = logging.getLogger(__name__)

MAX_TOOL_ROUNDS = 6
MAX_HISTORY = 24

TOOLS = [
    {"type": "function", "function": {
        "name": "get_status",
        "description": "Current state of the drones (position, battery, state), analysis queue and incident counts.",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "list_incidents",
        "description": "Incidents from the database, most severe first. Coordinates come from drone telemetry.",
        "parameters": {"type": "object", "properties": {
            "min_severity": {"type": "integer", "description": "Only incidents with severity >= this (0-5)"},
            "limit": {"type": "integer", "description": "Max number of incidents"}}, "required": []}}},
    {"type": "function", "function": {
        "name": "get_incident",
        "description": "One incident by id, with all of its photos.",
        "parameters": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}}},
    {"type": "function", "function": {
        "name": "create_action_plan",
        "description": "Create an action plan for emergency services from all incidents and the knowledge base. "
                       "The plan is shown to the operator directly.",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "pause_simulation", "description": "Pause the drones (no new photos).",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "resume_simulation", "description": "Resume the drones.",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "get_output_paths", "description": "Dashboard URL and paths of the report and latest plan.",
        "parameters": {"type": "object", "properties": {}, "required": []}}},
    {"type": "function", "function": {
        "name": "focus_drones",
        "description": "Make drones patrol only one part of the area. Give exactly ONE target: a direction "
                       "(part of the area), an incident_id (patrol around that incident), or lat+lon (ONLY if the "
                       "operator typed these coordinates). Use when the operator wants drones to look somewhere.",
        "parameters": {"type": "object", "properties": {
            "drone_ids": {"type": "array", "items": {"type": "string"},
                          "description": 'Drone ids like "drone-1", or ["all"]'},
            "direction": {"type": "string", "enum": DIRECTIONS, "description": "Part of the drone area"},
            "incident_id": {"type": "integer", "description": "Patrol around this incident"},
            "lat": {"type": "number"}, "lon": {"type": "number"},
            "radius_m": {"type": "number", "description": "Half-size of the patrol box around an incident or "
                                                          "point, metres on the map (default: a small box)"}},
            "required": ["drone_ids"]}}},
    {"type": "function", "function": {
        "name": "patrol_whole_area", "description": "Cancel the focus: drones patrol the whole area again.",
        "parameters": {"type": "object", "properties": {
            "drone_ids": {"type": "array", "items": {"type": "string"}, "description": '["drone-1"] or ["all"]'}},
            "required": ["drone_ids"]}}},
    {"type": "function", "function": {
        "name": "set_waypoint",
        "description": "Send drones to fly over one spot (an incident, or lat+lon ONLY if the operator typed them), "
                       "then back to patrol. A drone with a patrol area returns to that area afterwards, unless "
                       "release_area is true: then it leaves its patrol area for good (use when the operator wants "
                       "the drone off that area / reassigned / free).",
        "parameters": {"type": "object", "properties": {
            "drone_ids": {"type": "array", "items": {"type": "string"}, "description": '["drone-2"] or ["all"]'},
            "incident_id": {"type": "integer", "description": "Fly over this incident"},
            "lat": {"type": "number"}, "lon": {"type": "number"},
            "release_area": {"type": "boolean", "description": "Remove the drone from its patrol area if the "
                                                               "point is outside it (default false)"}},
            "required": ["drone_ids"]}}},
    {"type": "function", "function": {
        "name": "clear_waypoint", "description": "Cancel the operator waypoint: drones go straight back to patrol.",
        "parameters": {"type": "object", "properties": {
            "drone_ids": {"type": "array", "items": {"type": "string"}, "description": '["drone-1"] or ["all"]'}},
            "required": ["drone_ids"]}}},
    {"type": "function", "function": {
        "name": "return_to_base", "description": "Send drones back to base (they recharge and continue).",
        "parameters": {"type": "object", "properties": {
            "drone_ids": {"type": "array", "items": {"type": "string"}, "description": '["drone-1"] or ["all"]'}},
            "required": ["drone_ids"]}}},
    {"type": "function", "function": {
        "name": "show_photo_report",
        "description": "Show the operator, in the chat, a report of the most severe incidents WITH their photos.",
        "parameters": {"type": "object", "properties": {
            "min_severity": {"type": "integer", "description": "0-5, default 0"},
            "incident_type": {"type": "string", "enum": ["flood", "fire", "collapsed_building",
                                                         "traffic_incident", "people_in_danger", "unknown"]},
            "limit": {"type": "integer", "description": "Max incidents, default 5"}}, "required": []}}},
    {"type": "function", "function": {
        "name": "show_incident_photos", "description": "Show the operator, in the chat, one incident with its photos.",
        "parameters": {"type": "object", "properties": {
            "incident_id": {"type": "integer"}, "limit": {"type": "integer", "description": "Max photos, default 4"}},
            "required": ["incident_id"]}}},
    {"type": "function", "function": {
        "name": "show_latest_photos",
        "description": "Show the operator, in the chat, the latest photos sent by the drones (also without incidents).",
        "parameters": {"type": "object", "properties": {
            "drone_id": {"type": "string", "description": "Only this drone, e.g. drone-2"},
            "limit": {"type": "integer", "description": "Max photos, default 3"}}, "required": []}}},
]

TOOL_KIND = {"pause_simulation": "execute", "resume_simulation": "execute", "create_action_plan": "think",
             "focus_drones": "execute", "patrol_whole_area": "execute", "return_to_base": "execute",
             "set_waypoint": "execute", "clear_waypoint": "execute"}
DISPLAY_TOOLS = {"show_photo_report", "show_incident_photos", "show_latest_photos"}

COMMANDS = ["status", "incidents", "report", "photos", "incident", "focus", "waypoint", "patrol", "recall", "plan",
            "pause",
            "resume", "map", "reset", "help"]
RESET_CONFIRM = ("tak", "yes", "confirm", "potwierdzam")

DIRECTION_ALIASES = {
    "north": ["n", "north", "polnoc", "pn", "gora"],
    "north_east": ["ne", "north_east", "northeast", "polnocny_wschod", "pn_wsch", "pnwsch"],
    "east": ["e", "east", "wschod", "wsch", "prawo"],
    "south_east": ["se", "south_east", "southeast", "poludniowy_wschod", "pd_wsch", "pdwsch"],
    "south": ["s", "south", "poludnie", "pd", "dol"],
    "south_west": ["sw", "south_west", "southwest", "poludniowy_zachod", "pd_zach", "pdzach"],
    "west": ["w", "west", "zachod", "zach", "lewo"],
    "north_west": ["nw", "north_west", "northwest", "polnocny_zachod", "pn_zach", "pnzach"],
    "center": ["c", "center", "centre", "centrum", "srodek"],
}
_DIR_LOOKUP = {alias: d for d, aliases in DIRECTION_ALIASES.items() for alias in aliases}


def _ascii(text: str) -> str:
    text = text.lower().replace("ł", "l")
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def parse_direction(text: str | None) -> str | None:
    """'północny-wschód', 'NE', 'north east' → 'north_east'. Unknown → None."""
    if not text:
        return None
    return _DIR_LOOKUP.get(re.sub(r"[\s\-]+", "_", _ascii(text).strip()))


def parse_drone_ids(value: Any) -> list[str] | None:
    """'drone-1', '2', 'dron 3', ['drone-1', 'drone-2'], 'all', 'wszystkie' → ids, None = all drones."""
    items = value if isinstance(value, list) else re.split(r"[,;]\s*|\s+i\s+", str(value or ""))
    ids = []
    for item in items:
        item = _ascii(str(item)).strip()
        if not item or item in ("all", "wszystkie", "wszystkich", "*"):
            return None
        m = re.search(r"(\d+)", item)
        ids.append(f"drone-{int(m.group(1))}" if m else item)
    return ids or None


# A reply that claims a drone action although no tool was called gets one correction round. Only claims
# ("skierowałem", "wysłano", "wracają"), not offers or questions ("czy mam skierować…?"): eval/cases.jsonl.
ACTION_CLAIM = re.compile(r"skierowal|skierowan|wyslal|wyslan|odeslal|odeslan|zawrocil|wstrzymal|wstrzyman|wznowil|"
                          r"wznowion|uruchomion|uruchomil|zatrzymal|zatrzyman|odzyskan|kieruje|kierujemy|wysylam|"
                          r"wracaja|wraca do bazy|leca |leci |patroluja|redirected|i sent|sent the|recalled|paused|"
                          r"resumed|zwolnil|zwolnion|released")


def claims_action(reply: str) -> bool:
    """The reply states that something was done; questions ("czy mam skierować…?") are not claims."""
    statements = re.sub(r"[^.!?\n]*\?", " ", reply)
    return bool(ACTION_CLAIM.search(_ascii(statements)))

# What operators call the drones in Polish ("wyślij dwójkę"): shown next to each drone in the state snapshot,
# otherwise the model reads "dwójka" as "two drones".
NICKNAMES = ["jedynka", "dwójka", "trójka", "czwórka", "piątka", "szóstka", "siódemka", "ósemka", "dziewiątka"]


CORRECTION = ("[system] You did not call any tool, so NOTHING happened. Call the correct tool now "
              "(focus_drones / set_waypoint / patrol_whole_area / return_to_base / pause_simulation / "
              "resume_simulation), "
              "or say that you cannot do it.")


def system_prompt(state: str = "") -> str:
    # Keep this short: with a long rule list the 9B model stops calling tools and just "says" it acted.
    return (
        f"You are DroNet, assistant of an emergency-services operator. Reply briefly in {lang_name()}.\n"
        "Use the tools for every action (directing drones, return to base, pause) and for showing photos. "
        "Take facts only from tools and the state below; never invent incidents or coordinates. "
        "Drones fly only inside the drone area below: for a place outside it, or one you cannot locate in it, "
        "say so and do not move any drone. "
        "Photos and plans shown by tools already appear in the chat - only add a short comment.\n\n"
        f"STATE:\n{state}"
    )


FACTS_CORRECTION = ("[system] Your reply contains {items}, which is not in the state or in any tool result, so it "
                    "may be invented. Answer again using only facts from the state and the tools (call a tool if "
                    "you need data), or say that you do not know.")

_NUM = re.compile(r"(?<![\d.])\d{1,3}\.\d{3,}(?![\d.])")          # coordinates and other precise numbers
_URL = re.compile(r"\b(?:https?|file)://[^\s)\]>'\"`*]+")
_KNOWN_NUM = re.compile(r"(?<![\d.])\d{1,3}\.\d+(?![\d.])")      # any decimal in the state / tool results


def unverified(answer: str, known: str) -> list[str]:
    """Precise numbers (coordinates) and links in the answer that appear nowhere in `known` (state + tool results).

    Deterministic anti-hallucination check: the model may round (52.2247 for 52.22471), but not make numbers up.
    """
    known_nums = [float(x) for x in _KNOWN_NUM.findall(known)]
    bad = [x for x in _NUM.findall(answer) if not any(abs(float(x) - k) < 0.0006 for k in known_nums)]
    bad += [u for u in (u.rstrip(".,;:!?") for u in _URL.findall(answer)) if u not in known]
    return list(dict.fromkeys(bad))


@dataclass
class Turn:
    answer: str = ""
    tool_calls: int = 0
    corrections: list[str] = field(default_factory=list)   # "action_claim" / "unverified" rounds used
    unverified: list[str] = field(default_factory=list)    # still in the final answer after the correction


async def run_turn(llm, model: str, history: list[dict], state, execute, busy=None) -> Turn:
    """One operator message: LLM ↔ tools until a final answer. Shared by the ACP agent and scripts/eval_agent.py.

    state(): the state snapshot text; execute(tool_call) -> result text; busy(bool): optional UI hook.
    Two guards, each used at most once per message: a reply claiming a drone action without any tool call,
    and a reply with coordinates or links found nowhere in the state or tool results.
    """
    turn = Turn()
    for _ in range(MAX_TOOL_ROUNDS):
        messages = [{"role": "system", "content": system_prompt(state())}] + _trim(history)
        if busy:
            busy(True)
        try:
            res = await llm.chat(messages, model=model, tools=TOOLS, purpose="agent")
        finally:
            if busy:
                busy(False)
        if not res.tool_calls:
            if (not turn.tool_calls and "action_claim" not in turn.corrections
                    and claims_action(res.content)):
                log.warning("Model claimed an action without a tool call: %r", res.content[:200])
                turn.corrections.append("action_claim")
                history += [res.as_message(), {"role": "user", "content": CORRECTION}]
                continue
            bad = unverified(res.content, "\n".join(str(m.get("content") or "") for m in messages))
            if bad and "unverified" not in turn.corrections:
                log.warning("Reply with facts not in the state/tool results %s: %r", bad, res.content[:200])
                turn.corrections.append("unverified")
                history += [res.as_message(),
                            {"role": "user", "content": FACTS_CORRECTION.format(items=", ".join(bad))}]
                continue
            history.append(res.as_message())
            turn.answer, turn.unverified = res.content or "…", bad
            return turn
        history.append(res.as_message())
        for tc in res.tool_calls:
            turn.tool_calls += 1
            history.append({"role": "tool", "tool_call_id": tc.id, "content": await execute(tc)})
    turn.answer = "…"
    return turn


@dataclass
class Session:
    history: list[dict] = field(default_factory=list)
    task: asyncio.Task | None = None
    cancelled: bool = False
    pending_alerts: list[str] = field(default_factory=list)   # repeated at the start of the next reply


class DroNetAgent(Agent):
    def __init__(self, app: DroNet):
        self.app = app
        self.conn: Any = None
        self.sessions: dict[str, Session] = {}
        self._background: set[asyncio.Task] = set()

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    def on_connect(self, conn) -> None:
        self.conn = conn
        self.app.add_alert_listener(self._on_alert)

    # ------------------------------------------------------------------ ACP methods
    async def initialize(self, protocol_version: int, client_capabilities=None, client_info=None,
                         **kwargs: Any) -> InitializeResponse:
        log.info("ACP initialize from %s (protocol %s)", client_info, protocol_version)
        return InitializeResponse(
            protocol_version=PROTOCOL_VERSION,
            agent_capabilities=AgentCapabilities(prompt_capabilities=PromptCapabilities()),
            agent_info=Implementation(name="dronet", title="DroNet", version=__version__),
        )

    async def new_session(self, cwd: str, mcp_servers=None, **kwargs: Any) -> NewSessionResponse:
        sid = uuid.uuid4().hex
        self.sessions[sid] = Session()
        log.info("New session %s (cwd=%s)", sid, cwd)
        if self.app.cfg.open_dashboard_on_session:
            self._spawn(self.app.open_dashboard())
        asyncio.get_running_loop().call_later(0.1, lambda: asyncio.create_task(self._send_commands(sid)))
        return NewSessionResponse(session_id=sid)

    async def prompt(self, session_id: str, prompt: list, **kwargs: Any) -> PromptResponse:
        session = self.sessions.setdefault(session_id, Session())
        text = "\n".join(getattr(b, "text", "") for b in prompt if getattr(b, "type", None) == "text").strip()
        log.info("Prompt [%s]: %s", session_id[:8], text[:200])
        session.cancelled = False
        if session.pending_alerts:
            # Fallback for clients that do not show messages sent outside a prompt turn.
            alerts, session.pending_alerts = session.pending_alerts[-10:], []
            await self._say(session_id, t("alert.pending") + "\n" + "\n".join(alerts) + "\n\n---\n\n")
        session.task = asyncio.create_task(self._handle(session_id, session, text))
        try:
            await session.task
        except asyncio.CancelledError:
            if session.cancelled:
                return PromptResponse(stop_reason="cancelled")
            raise
        except Exception as e:
            log.exception("Prompt failed")
            await self._say(session_id, t("msg.llm_error", err=e, url=self.app.cfg.llm_base_url))
        finally:
            session.task = None
        return PromptResponse(stop_reason="cancelled" if session.cancelled else "end_turn")

    async def cancel(self, session_id: str, **kwargs: Any) -> None:
        session = self.sessions.get(session_id)
        if session and session.task:
            session.cancelled = True
            session.task.cancel()
            log.info("Session %s cancelled", session_id[:8])

    async def authenticate(self, method_id: str, **kwargs: Any) -> None:
        return None

    # ------------------------------------------------------------------ conversation
    async def _handle(self, sid: str, session: Session, text: str) -> None:
        if text.startswith("/"):
            parts = text[1:].split()
            cmd = parts[0].lower() if parts else "help"
            try:
                await self._command(sid, cmd, parts[1:])
            except ValueError as e:
                await self._say(sid, t("msg.error", err=e))
            return

        session.history.append({"role": "user", "content": text})

        def busy(on: bool) -> None:
            self.app.feed.step = t("feed.chat", text=text[:80]) if on else None
            self.app.feed.changed()

        turn = await run_turn(self.app.llm, self.app.cfg.text_model, session.history, self._state_snapshot,
                              lambda tc: self._run_tool(sid, tc.id, tc.name, tc.arguments), busy)
        answer = turn.answer
        if turn.unverified:     # still unverifiable after the correction round: tell the operator
            answer += "\n\n" + t("msg.unverified", items=", ".join(turn.unverified))
        await self._say(sid, answer)

    async def _command(self, sid: str, cmd: str, args: list[str]) -> None:
        app = self.app
        call = uuid.uuid4().hex[:8]
        num = next((int(a.lstrip("#")) for a in args if a.lstrip("#").isdigit()), None)
        if cmd in ("report", "raport"):
            await self._run_tool(sid, call, "show_photo_report", {"limit": num or 5})
        elif cmd in ("photos", "zdjecia"):
            drone = next((a for a in args if not a.isdigit()), None)
            await self._run_tool(sid, call, "show_latest_photos",
                                 {"drone_id": drone, "limit": num or 3} if drone else {"limit": num or 3})
        elif cmd in ("incident", "incydent"):
            if num is None:
                raise ValueError("/incident <id>")
            await self._run_tool(sid, call, "show_incident_photos", {"incident_id": num})
        elif cmd in ("focus", "skieruj"):
            drones, target = self._parse_focus(args)
            await self._say(sid, app.focus_drones(drones, **target))
        elif cmd in ("waypoint", "wp"):
            drones, target = self._parse_waypoint(args)
            if target is None:
                await self._say(sid, app.clear_waypoint(drones))
            else:
                await self._say(sid, app.set_waypoint(drones, **target))
        elif cmd == "patrol":
            await self._say(sid, app.clear_focus(parse_drone_ids(args[0] if args else "all")))
        elif cmd in ("recall", "baza"):
            await self._say(sid, app.recall_drones(parse_drone_ids(args[0] if args else "all")))
        elif cmd == "status":
            await self._say(sid, app.status_text())
        elif cmd in ("incidents", "incydenty"):
            await self._say(sid, app.incidents_text())
        elif cmd == "plan":
            await self._run_tool(sid, uuid.uuid4().hex[:8], "create_action_plan", {})
        elif cmd in ("pause", "pauza"):
            app.fleet.pause()
            app.feed.note(t("msg.paused"))
            await self._say(sid, t("msg.paused"))
        elif cmd in ("resume", "wznow"):
            app.fleet.resume()
            app.feed.note(t("msg.resumed"))
            await self._say(sid, t("msg.resumed"))
        elif cmd in ("map", "mapa"):
            opened = await app.open_dashboard()
            await self._say(sid, (t("msg.map_opened") if opened else t("msg.map_open_failed")) + "\n\n"
                            + self._paths_text())
        elif cmd == "reset":
            if not args or args[0].lower() not in RESET_CONFIRM:
                await self._say(sid, t("msg.reset_confirm"))
                return
            await asyncio.shield(app.reset())   # never leave a half-reset state behind on cancel
            for s in self.sessions.values():
                s.history.clear()              # old incident ids no longer exist
            await self._say(sid, t("msg.reset_done"))
        else:
            await self._say(sid, t("msg.help"))

    @staticmethod
    def _parse_waypoint(args: list[str]) -> tuple[list[str] | None, dict | None]:
        """'/waypoint drone-2 #3 [zwolnij]' | '/waypoint 2 52.2195 20.9840 [release]' | '/waypoint 2 usun' (None)."""
        usage = t("msg.usage_waypoint")
        if len(args) < 2:
            raise ValueError(usage)
        drones, rest = parse_drone_ids(args[0]), [_ascii(a) for a in args[1:]]
        if rest[0] in ("usun", "clear", "off", "cancel", "anuluj"):
            return drones, None
        release = any(a in ("zwolnij", "release", "free", "uwolnij") for a in rest)
        nums = []
        for a in rest:
            try:
                nums.append(float(a.replace(",", ".").lstrip("#")))
            except ValueError:
                break
        if len(nums) >= 2 and "." in rest[0]:
            return drones, {"lat": nums[0], "lon": nums[1], "release_area": release}
        if nums and nums[0].is_integer() and "." not in rest[0]:
            return drones, {"incident_id": int(nums[0]), "release_area": release}
        raise ValueError(usage)

    @staticmethod
    def _parse_focus(args: list[str]) -> tuple[list[str] | None, dict]:
        """'/focus drone-1 północny wschód' | '/focus all #3' | '/focus 2 52.23 21.01 [200]'."""
        usage = t("msg.usage_focus", dirs=", ".join(DIRECTIONS))
        if len(args) < 2:
            raise ValueError(usage)
        drones, rest = parse_drone_ids(args[0]), args[1:]
        nums = []
        for a in rest:
            try:
                nums.append(float(a.replace(",", ".").lstrip("#")))
            except ValueError:
                break
        if len(nums) >= 2 and "." in rest[0]:
            target = {"lat": nums[0], "lon": nums[1]}
            if len(nums) >= 3:
                target["radius_m"] = nums[2]
        elif nums and float(nums[0]).is_integer() and "." not in rest[0]:
            target = {"incident_id": int(nums[0])}
            if len(nums) >= 2:
                target["radius_m"] = nums[1]
        else:
            direction = parse_direction(" ".join(rest))
            if not direction:
                raise ValueError(usage)
            target = {"direction": direction}
        return drones, target

    def _state_snapshot(self) -> str:
        """Short, factual context for the LLM so it knows the real drone and incident ids."""
        a = self.app.cfg.area
        services = getattr(self.app, "services", None)
        dashboard = services.dashboard_url if services else self.app.cfg.dashboard_url
        lines = [f"Drone area: lat {a.lat_min}-{a.lat_max}, lon {a.lon_min}-{a.lon_max}. Dashboard (map): {dashboard}",
                 "Drones (nickname in brackets):"]
        st = self.app.fleet.status()
        if st.get("backend"):
            pilot = {"flybrain": "fly-brain neural pilot (Drosophila connectome)",
                     "expert": "classical autopilot"}.get(st.get("pilot"), "-")
            lines[0] += (f"\nFleet: {st['backend']} scene {st.get('scene') or '-'}, pilot: {pilot}; drones report "
                         f"photos only when they find something (Unity scene objects).")
        for d in st["drones"]:
            focus = d["focus"]["label"] if d["focus"] else "whole area"
            num = int(d["id"].rsplit("-", 1)[-1]) if d["id"].rsplit("-", 1)[-1].isdigit() else 0
            nick = f" ({NICKNAMES[num - 1]})" if 0 < num <= len(NICKNAMES) else ""
            wp = d["target"] if d["target"] and d["target"]["kind"] == "operator" else None
            wp_text = f", flying to operator waypoint {wp['lat']:.5f}, {wp['lon']:.5f}" if wp else ""
            lines.append(f"- {d['id']}{nick}: {d['state']}, battery {d['battery']:.0f}%, patrol area: {focus}{wp_text}")
        incs = self.app.incidents(limit=8)
        lines.append("Incidents, most severe first:" if incs else "Incidents: none yet.")
        for i in incs:
            review = ", needs_review" if i["needs_review"] else ""
            lines.append(f"- #{i['id']} {i['type']}, severity {i['severity']}/5, people {i['visible_people']}, "
                         f"at {i['lat']:.5f}, {i['lon']:.5f}{review}")
        return "\n".join(lines)

    def _paths_text(self) -> str:
        return t("msg.map", map_url=self.app.services.dashboard_url, report_url=C.REPORT_PATH.as_uri(),
                 plan_url=C.PLAN_PATH.as_uri() if C.PLAN_PATH.exists() else "-")

    async def _run_tool(self, sid: str, call_id: str, name: str, args: dict) -> str:
        """Execute a tool, showing it in the IDE as a tool call. Returns the text given back to the LLM."""
        await self.conn.session_update(session_id=sid, update=ToolCallStart(
            tool_call_id=call_id, title=name, kind=TOOL_KIND.get(name, "read"), status="in_progress",
            raw_input=args))
        status, shown = "completed", None
        try:
            app = self.app
            if name == "get_status":
                result = json.dumps(app.status(), ensure_ascii=False)
            elif name == "list_incidents":
                result = json.dumps(app.incidents(int(args.get("min_severity") or 0), args.get("limit") or 30),
                                    ensure_ascii=False)
            elif name == "get_incident":
                result = json.dumps(self._incident(int(args.get("id", 0))), ensure_ascii=False)
            elif name == "create_action_plan":
                app.feed.step = t("feed.planning")
                app.feed.changed()
                try:
                    plan = await create_action_plan(app.conn, app.cfg, app.llm,
                                                    progress=lambda msg: self._tool_progress(sid, call_id, msg))
                finally:
                    app.feed.step = None
                app.feed.note(t("feed.plan_done"))     # instructions + citations now appear per danger
                await self._say(sid, plan + "\n\n")
                shown = C.PLAN_PATH.as_uri()
                result = "The plan was shown to the operator and saved to " + str(C.PLAN_PATH)
            elif name == "pause_simulation":
                app.fleet.pause()
                app.feed.note(t("msg.paused"))
                result = t("msg.paused")
            elif name == "resume_simulation":
                app.fleet.resume()
                app.feed.note(t("msg.resumed"))
                result = t("msg.resumed")
            elif name == "get_output_paths":
                result = self._paths_text()
            elif name == "focus_drones":
                direction = args.get("direction")
                result = app.focus_drones(
                    parse_drone_ids(args.get("drone_ids")),
                    direction=(parse_direction(direction) or direction) if direction else None,
                    incident_id=args.get("incident_id"), lat=args.get("lat"), lon=args.get("lon"),
                    radius_m=float(args["radius_m"]) if args.get("radius_m") else None)
            elif name == "set_waypoint":
                result = app.set_waypoint(parse_drone_ids(args.get("drone_ids")), lat=args.get("lat"),
                                          lon=args.get("lon"), incident_id=args.get("incident_id"),
                                          release_area=bool(args.get("release_area")))
            elif name == "clear_waypoint":
                result = app.clear_waypoint(parse_drone_ids(args.get("drone_ids")))
            elif name == "patrol_whole_area":
                result = app.clear_focus(parse_drone_ids(args.get("drone_ids")))
            elif name == "return_to_base":
                result = app.recall_drones(parse_drone_ids(args.get("drone_ids")))
            elif name in DISPLAY_TOOLS:
                blocks, result = await self._display(name, args)
                await self._say_blocks(sid, blocks)
            else:
                status, result = "failed", (f"Unknown tool {name}. Available tools: "
                                            + ", ".join(tl["function"]["name"] for tl in TOOLS))
        except asyncio.CancelledError:
            await self._tool_done(sid, call_id, "failed", t("msg.cancelled"))
            raise
        except Exception as e:
            log.exception("Tool %s failed", name)
            status, result = "failed", f"Error: {e}"
        await self._tool_done(sid, call_id, status, shown or result[:2000])
        return result

    async def _display(self, name: str, args: dict) -> tuple[list, str]:
        """Photo tools: (blocks shown in the chat, short summary for the LLM)."""
        app = self.app

        def limit(default: int) -> int:
            return max(1, min(int(args.get("limit") or default), 10))

        if name == "show_photo_report":
            incs = app.incidents(int(args.get("min_severity") or 0))
            if args.get("incident_type"):
                incs = [i for i in incs if i["type"] == args["incident_type"]]
            incs = incs[:limit(5)]
            blocks = await chatmedia.incident_report(app.conn, app.cfg, incs)
            summary = [{k: i[k] for k in ("id", "type", "severity", "visible_people", "needs_review")} for i in incs]
            return blocks, "Shown to the operator with photos: " + json.dumps(summary, ensure_ascii=False)
        if name == "show_incident_photos":
            inc = next((i for i in app.incidents() if i["id"] == int(args.get("incident_id") or 0)), None)
            if not inc:
                raise ValueError(t("msg.no_incident", id=args.get("incident_id")))
            blocks = await chatmedia.incident_photos(app.conn, app.cfg, inc, limit(4))
            return blocks, f"Incident #{inc['id']} and its photos were shown to the operator."
        drone = (parse_drone_ids(args.get("drone_id")) or [None])[0] if args.get("drone_id") else None
        if drone:
            app.fleet.select([drone])          # validates the id
        blocks = await chatmedia.latest_photos(app.conn, app.cfg, drone, limit(3))
        return blocks, f"The latest photos{' of ' + drone if drone else ''} were shown to the operator."

    def _incident(self, incident_id: int) -> dict:
        inc = next((i for i in self.app.incidents() if i["id"] == incident_id), None)
        if not inc:
            return {"error": f"incident #{incident_id} not found"}
        inc["photos_list"] = [dict(r) for r in self.app.conn.execute(
            "SELECT id, drone_id, ts, lat, lon, path, severity, visible_people, description, confidence"
            " FROM photos WHERE incident_id=? ORDER BY id", (incident_id,))]
        return inc

    # ------------------------------------------------------------------ ACP output helpers
    async def _say(self, sid: str, text: str) -> None:
        await self.conn.session_update(session_id=sid, update=AgentMessageChunk(content=TextContentBlock(text=text)))

    async def _say_blocks(self, sid: str, blocks: list) -> None:
        for block in blocks:
            await self.conn.session_update(session_id=sid, update=AgentMessageChunk(content=block))

    async def _tool_progress(self, sid: str, call_id: str, text: str) -> None:
        await self.conn.session_update(session_id=sid, update=ToolCallProgress(
            tool_call_id=call_id, status="in_progress",
            content=[ContentToolCallContent(content=TextContentBlock(text=text))]))

    async def _tool_done(self, sid: str, call_id: str, status: str, text: str) -> None:
        await self.conn.session_update(session_id=sid, update=ToolCallProgress(
            tool_call_id=call_id, status=status,
            content=[ContentToolCallContent(content=TextContentBlock(text=text))]))

    async def _on_alert(self, inc: dict) -> None:
        """Proactive message: the coordinator tells the operator about a serious incident by itself."""
        kind = t(f"alert.{inc['alert']}")
        review = f" ({t('alert.unconfirmed')})" if inc["needs_review"] else ""
        # One short line (no photo): the operator opens details with /incident N when needed.
        line = (f"🚨 **{kind} #{inc['id']}** · {inc['type_label']} {inc['severity']}/5 · "
                f"{t('map.people').lower()}: {inc['visible_people']}{review} → `/incident {inc['id']}`")
        blocks = [TextContentBlock(text=line + "\n\n")]
        for sid, session in list(self.sessions.items()):
            if session.task is None:          # not answering right now → might not be shown, repeat it later
                session.pending_alerts.append("- " + line.removeprefix("🚨 "))
            try:
                for block in blocks:
                    await self.conn.session_update(session_id=sid, update=AgentMessageChunk(content=block))
            except Exception:
                log.exception("Pushing alert to session %s failed", sid[:8])

    async def _send_commands(self, sid: str) -> None:
        try:
            await self.conn.session_update(session_id=sid, update=AvailableCommandsUpdate(available_commands=[
                AvailableCommand(name=c, description=t(f"cmd.{c}")) for c in COMMANDS
            ]))
        except Exception:
            log.exception("Sending available commands failed")


def _trim(history: list[dict]) -> list[dict]:
    """Keep the last MAX_HISTORY messages, starting at a user message (never at a dangling tool result)."""
    h = history[-MAX_HISTORY:]
    while h and h[0]["role"] != "user":
        h = h[1:]
    return h
