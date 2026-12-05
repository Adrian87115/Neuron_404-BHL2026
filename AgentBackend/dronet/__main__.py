"""Entry point.

    python -m dronet                 # ACP agent over stdio (what the IDE runs)
    python -m dronet --headless 60   # no ACP: run the pipeline for 60 s (testing)
    python -m dronet --reset         # wipe output/ (database, photos, map) first
    python -m dronet --mock          # fake LLM/VLM (no GPU needed)
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import signal
import sys

import acp
from acp.core import DEFAULT_STDIO_BUFFER_LIMIT_BYTES

from .config import load_config, setup_logging

log = logging.getLogger("dronet")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="dronet", description="DroNet ACP agent")
    p.add_argument("--headless", type=float, metavar="SECONDS", help="run without ACP for SECONDS (0 = forever)")
    p.add_argument("--reset", action="store_true", help="delete output/ (database, photos, map) before starting")
    p.add_argument("--mock", action="store_true", help="use the fake LLM/VLM")
    p.add_argument("--config", help="config file (default: config.toml in DRONET_HOME)")
    return p.parse_args()


async def protected_stdio() -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Give the real stdout to ACP only; anything else writing to stdout ends up on stderr."""
    real_stdout = os.fdopen(os.dup(1), "wb", buffering=0)
    os.dup2(2, 1)                       # fd 1 (C-level writes, subprocesses) → stderr
    sys.stdout = real_stdout            # acp.stdio_streams() binds to sys.stdout
    try:
        reader, writer = await acp.stdio_streams(limit=DEFAULT_STDIO_BUFFER_LIMIT_BYTES)
    finally:
        sys.stdout = sys.stderr         # print() → stderr from now on
    return reader, writer


async def run(args: argparse.Namespace) -> None:
    from .agent import DroNetAgent
    from .app import DroNet

    cfg = load_config(args.config)
    if args.mock:
        cfg = cfg.model_copy(update={"mock_llm": True})
    app = DroNet(cfg, reset=args.reset)
    # The IDE stops the agent with SIGTERM: cancel cleanly so the bridge/dashboard we started are stopped too.
    main_task = asyncio.current_task()
    for sig in (signal.SIGTERM, signal.SIGHUP):
        asyncio.get_running_loop().add_signal_handler(sig, main_task.cancel)
    try:
        await app.start()
        if args.headless is not None:
            log.info("Headless mode for %s s", args.headless or "∞")
            await asyncio.sleep(args.headless or float("inf"))
            print(app.status_text(), file=sys.stderr)
        else:
            reader, writer = await protected_stdio()
            log.info("ACP agent listening on stdio")
            await acp.run_agent(DroNetAgent(app), writer, reader)
            log.info("ACP connection closed")
    finally:
        await app.stop()


def main() -> None:
    args = parse_args()
    setup_logging()
    try:
        asyncio.run(run(args))
    except (KeyboardInterrupt, asyncio.CancelledError):
        pass
    except Exception:
        log.exception("DroNet crashed")
        raise


if __name__ == "__main__":
    main()
