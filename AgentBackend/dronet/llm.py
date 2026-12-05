"""LLM access: Ollama's OpenAI-compatible API, or a deterministic mock (mock_llm = true)."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any

from openai import AsyncOpenAI

from .config import Config

log = logging.getLogger(__name__)


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ChatResult:
    content: str
    tool_calls: list[ToolCall] = field(default_factory=list)

    def as_message(self) -> dict:
        """The assistant message to append to the conversation history."""
        msg: dict[str, Any] = {"role": "assistant", "content": self.content or ""}
        if self.tool_calls:
            msg["tool_calls"] = [
                {"id": tc.id, "type": "function",
                 "function": {"name": tc.name, "arguments": json.dumps(tc.arguments, ensure_ascii=False)}}
                for tc in self.tool_calls
            ]
        return msg


def image_part(data_url: str) -> dict:
    return {"type": "image_url", "image_url": {"url": data_url}}


class LLM:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.client = AsyncOpenAI(base_url=cfg.llm_base_url, api_key="ollama", timeout=cfg.llm_timeout_s)

    async def chat(self, messages: list[dict], *, model: str, tools: list[dict] | None = None,
                   json_mode: bool = False, purpose: str = "chat") -> ChatResult:
        kwargs: dict[str, Any] = {"model": model, "messages": messages, "temperature": self.cfg.temperature}
        if tools:
            kwargs["tools"] = tools
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}
        if not self.cfg.think:
            kwargs["reasoning_effort"] = "none"  # Ollama: disables thinking
        resp = await self.client.chat.completions.create(**kwargs)
        msg = resp.choices[0].message
        calls = []
        for tc in msg.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            calls.append(ToolCall(tc.id, tc.function.name, args if isinstance(args, dict) else {}))
        log.info("LLM %s/%s: %d chars, %d tool calls, usage=%s", purpose, model, len(msg.content or ""),
                 len(calls), resp.usage)
        return ChatResult(_strip_think(msg.content or ""), calls)


def _strip_think(text: str) -> str:
    return re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()


# --------------------------------------------------------------------------- mock

_MOCK_KEYWORDS = {
    "fire": "fire", "pozar": "fire", "flood": "flood", "powodz": "flood", "collapse": "collapsed_building",
    "ruin": "collapsed_building", "traffic": "traffic_incident", "crash": "traffic_incident",
    "wypadek": "traffic_incident", "people": "people_in_danger", "rescue": "people_in_danger",
    "none": "none", "empty": "none", "clear": "none",
}
_MOCK_DESCRIPTIONS = {
    "fire": "Widoczny ogień i gęsty dym nad budynkiem.",
    "flood": "Zalana ulica, woda sięga do wysokości samochodów.",
    "collapsed_building": "Częściowo zawalony budynek, gruz na jezdni.",
    "traffic_incident": "Zderzenie pojazdów na skrzyżowaniu.",
    "people_in_danger": "Osoby na dachu budynku czekające na pomoc.",
    "none": "Brak oznak zdarzenia.",
}


class MockLLM(LLM):
    """Deterministic fake LLM/VLM for running the pipeline without a GPU."""

    def __init__(self, cfg: Config):  # noqa: D107 - no client needed
        self.cfg = cfg

    async def chat(self, messages: list[dict], *, model: str, tools: list[dict] | None = None,
                   json_mode: bool = False, purpose: str = "chat") -> ChatResult:
        if purpose == "vision":
            return ChatResult(self._vision(messages))
        if purpose == "plan":
            return ChatResult(self._plan(messages))
        return self._agent(messages, tools)

    @staticmethod
    def _vision(messages: list[dict]) -> str:
        hint = json.dumps(messages[-1]["content"][0] if isinstance(messages[-1]["content"], list) else "")
        name = re.search(r"source file: ([^\"\\]+)", hint)
        name = (name.group(1) if name else "").lower()
        h = int(hashlib.md5(name.encode()).hexdigest(), 16)
        kind = next((v for k, v in _MOCK_KEYWORDS.items() if k in name), None)
        kind = kind or ["fire", "flood", "collapsed_building", "traffic_incident", "people_in_danger", "none"][h % 6]
        return json.dumps({
            "incident_type": kind, "severity": 0 if kind == "none" else 1 + h % 5,
            "visible_people": h % 7, "description": _MOCK_DESCRIPTIONS[kind],
            "confidence": round(0.45 + (h % 50) / 100, 2),
        }, ensure_ascii=False)

    @staticmethod
    def _plan(messages: list[dict]) -> str:
        text = messages[-1]["content"]
        sources = re.findall(r"^### SOURCE: (.+)$", text, flags=re.M)
        ids = re.findall(r'"id": (\d+)', text)
        src = sources[0] if sources else "brak"
        lines = ["## Priorytety"]
        for i in ids[:5]:
            lines.append(f"- Incydent #{i}: zadysponować najbliższe jednostki [źródło: {src}]")
        lines += ["## Bezpieczeństwo", f"- Ratownicy stosują środki ochrony osobistej [źródło: {sources[-1] if sources else src}]"]
        return "\n".join(lines)

    @staticmethod
    def _agent(messages: list[dict], tools: list[dict] | None) -> ChatResult:
        last = messages[-1]
        if last["role"] == "tool":
            return ChatResult(f"(mock) Wynik narzędzia:\n{last['content'][:1500]}")
        text = str(last.get("content", "")).lower()
        routes = [("plan", "create_action_plan", {}), ("pauz", "pause_simulation", {}),
                  ("wstrzym", "pause_simulation", {}), ("wznów", "resume_simulation", {}),
                  ("wznow", "resume_simulation", {}),
                  ("północ", "focus_drones", {"drone_ids": ["drone-1"], "direction": "north"}),
                  ("baz", "return_to_base", {"drone_ids": ["all"]}),
                  ("cały obszar", "patrol_whole_area", {"drone_ids": ["all"]}),
                  ("zdję", "show_photo_report", {"limit": 2}), ("raport", "show_photo_report", {"limit": 2}),
                  ("incydent", "list_incidents", {}), ("status", "get_status", {}), ("dron", "get_status", {})]
        for kw, tool, args in routes:
            if kw in text and tools:
                return ChatResult("", [ToolCall("mock-1", tool, args)])
        return ChatResult("(mock) Jestem agentem DroNet. Wpisz /help lub zapytaj o status, incydenty albo plan.")


def make_llm(cfg: Config) -> LLM:
    return MockLLM(cfg) if cfg.mock_llm else LLM(cfg)
