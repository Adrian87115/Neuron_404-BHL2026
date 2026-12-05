"""Minimal ACP client for testing DroNet without an IDE.

    venv/bin/python scripts/acp_client.py "/status" "Jaki jest najpoważniejszy incydent?" "/plan"
    venv/bin/python scripts/acp_client.py --mock --wait 15 "/incidents"

Spawns the agent over stdio exactly like the IDE does and prints every session update.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path
from typing import Any

from acp import PROTOCOL_VERSION, Client, spawn_agent_process
from acp.schema import Implementation, TextContentBlock

ROOT = Path(__file__).resolve().parent.parent


class PrintClient(Client):
    async def session_update(self, session_id: str, update: Any, **kwargs: Any) -> None:
        kind = update.session_update
        if kind == "agent_message_chunk":
            c = update.content
            if c.type == "image":
                print(f"[IMAGE {c.mime_type}, {len(c.data) * 3 // 4 // 1024} KB, {c.uri}]", flush=True)
            else:
                print(getattr(c, "text", f"[{c.type}]"), end="", flush=True)
        elif kind in ("tool_call", "tool_call_update"):
            text = " ".join(c.content.text for c in (update.content or []) if hasattr(c.content, "text"))
            print(f"\n  [{kind} {update.tool_call_id} {getattr(update, 'title', '') or ''} "
                  f"{update.status}] {text[:300]}", flush=True)
        elif kind == "available_commands_update":
            print("  [commands] " + ", ".join("/" + c.name for c in update.available_commands), flush=True)
        else:
            print(f"  [{kind}]", flush=True)

    async def request_permission(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError


async def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("prompts", nargs="*", default=["/help", "/status"])
    p.add_argument("--mock", action="store_true")
    p.add_argument("--reset", action="store_true")
    p.add_argument("--wait", type=float, default=0, help="seconds to let the drones fly before prompting")
    p.add_argument("--hold", type=float, default=0, help="seconds to keep the session open after the last prompt")
    a = p.parse_args()

    args = [str(ROOT / "run_dronet.py")] + (["--mock"] if a.mock else []) + (["--reset"] if a.reset else [])
    async with spawn_agent_process(PrintClient(), sys.executable, *args, env=dict(os.environ), cwd="/",
                                   transport_kwargs={"stderr": None, "limit": 50 * 1024 * 1024}) as (conn, _):
        init = await conn.initialize(protocol_version=PROTOCOL_VERSION,
                                     client_info=Implementation(name="test-client", version="0"))
        print(f"initialized: {init.agent_info}")
        session = await conn.new_session(cwd=str(ROOT), mcp_servers=[])
        print(f"session: {session.session_id}")
        await asyncio.sleep(a.wait or 0.3)
        for text in a.prompts:
            print(f"\n>>> {text}")
            resp = await conn.prompt(session_id=session.session_id, prompt=[TextContentBlock(text=text)])
            print(f"\n<<< stop_reason={resp.stop_reason}")
        await asyncio.sleep(a.hold)


if __name__ == "__main__":
    asyncio.run(main())
