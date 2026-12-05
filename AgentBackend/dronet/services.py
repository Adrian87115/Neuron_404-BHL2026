"""Start / stop the mission bridge (FastAPI) and the tactical dashboard (Vite) next to the agent.

A service that already answers at its URL is used as it is (and never stopped by us), unless it is one we
started earlier and lost (same command line): that one is adopted and stopped with the agent.
Services we start get their own process group and log file, and are stopped with the agent. On Linux they also
get SIGTERM from the kernel if the agent dies without cleaning up (the IDE may kill it right after the chat
closes). Their stdio never touches ours: stdin/stdout of the agent carry the ACP protocol.
"""

from __future__ import annotations

import asyncio
import ctypes
import glob
import json
import logging
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import urlparse

from . import config as C
from .config import Config

log = logging.getLogger(__name__)

PR_SET_PDEATHSIG = 1
try:                                    # loaded before fork: the child must not import anything
    _libc = ctypes.CDLL(None, use_errno=True) if sys.platform.startswith("linux") else None
except OSError:
    _libc = None


def _die_with_parent() -> None:
    """preexec_fn: the kernel sends SIGTERM to the child when the agent dies (even on SIGKILL)."""
    if _libc is not None:
        _libc.prctl(PR_SET_PDEATHSIG, signal.SIGTERM)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _cmdline(pid: int | str) -> list[str]:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().decode(errors="replace").split("\0")[:-1]
    except OSError:
        return []


def _find_process(args: list[str]) -> int | None:
    """PID of a running process started with exactly these arguments (Linux /proc), e.g. our own orphan."""
    for entry in Path("/proc").glob("[0-9]*"):
        if _cmdline(entry.name) == args:
            return int(entry.name)
    return None


def _env_of(pid: int, name: str) -> str | None:
    try:
        for item in Path(f"/proc/{pid}/environ").read_bytes().split(b"\0"):
            key, _, value = item.decode(errors="replace").partition("=")
            if key == name:
                return value
    except OSError:
        pass
    return None


def is_up(url: str, timeout: float = 0.7) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return resp.status < 500
    except Exception:
        return False


def _port(url: str, default: int) -> int:
    return urlparse(url).port or default


def _find_npm() -> str | None:
    """npm from PATH, else from nvm (IDEs often start agents without the shell's PATH)."""
    found = shutil.which("npm")
    if found:
        return found
    candidates = sorted(glob.glob(os.path.expanduser("~/.nvm/versions/node/*/bin/npm")))
    return candidates[-1] if candidates else None


def _dotenv_api_url(dashboard_dir: Path) -> str | None:
    for name in (".env.local", ".env.development.local", ".env.development", ".env"):
        f = dashboard_dir / name
        if f.is_file():
            for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
                key, _, value = line.partition("=")
                if key.strip() == "VITE_API_URL" and value.strip():
                    return value.strip().strip("\"'")
    return None


def _running_vite_dev(dashboard_dir: Path) -> list[tuple[str, str]]:
    """(url, bridge url it reads) of Vite dev servers already running for this project.

    Vite 8 allows only one dev server per project unless --bypass-lock is given.
    """
    out = []
    for lock in (dashboard_dir / "node_modules" / ".vite" / "lock").glob("*.json"):
        try:
            record = json.loads(lock.read_text(encoding="utf-8"))
            pid = int(record["pid"])
        except (OSError, ValueError, KeyError, TypeError):
            continue
        urls = (record.get("urls") or {}).get("local") or []
        if record.get("command") == "dev" and urls and _alive(pid) and is_up(urls[0]):
            api = _env_of(pid, "VITE_API_URL") or _dotenv_api_url(dashboard_dir) or "http://127.0.0.1:8000"
            out.append((urls[0].rstrip("/"), api.rstrip("/")))
    return out


class Service:
    """One child process we own."""

    def __init__(self, name: str, check_url: str):
        self.name, self.check_url = name, check_url
        self.proc: subprocess.Popen | None = None
        self.pid: int | None = None          # our child, or an orphan of an earlier run we adopted
        self.log_file = None

    @property
    def owned(self) -> bool:
        if self.proc is not None:
            return self.proc.poll() is None
        return self.pid is not None and _alive(self.pid)

    def adopt(self, args: list[str]) -> bool:
        """Take over a process with this exact command line, left behind by an earlier DroNet run."""
        pid = _find_process(args)
        if pid is None:
            return False
        self.proc, self.pid = None, pid
        log.info("Adopted %s left by an earlier run (pid %d); it will be stopped with the agent", self.name, pid)
        return True

    def spawn(self, args: list[str], cwd: Path, env: dict | None = None) -> None:
        C.LOGS_DIR.mkdir(parents=True, exist_ok=True)
        self.log_file = open(C.LOGS_DIR / f"{self.name}.log", "ab")
        self.proc = subprocess.Popen(args, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=self.log_file,
                                     stderr=subprocess.STDOUT, start_new_session=True,
                                     preexec_fn=_die_with_parent)
        self.pid = self.proc.pid
        log.info("Started %s (pid %d): %s", self.name, self.proc.pid, " ".join(args))

    async def wait_up(self, seconds: float) -> bool:
        for _ in range(int(seconds * 4)):
            if await asyncio.to_thread(is_up, self.check_url):
                return True
            if self.proc is not None and self.proc.poll() is not None:
                log.error("%s exited with code %s, see logs/%s.log", self.name, self.proc.returncode, self.name)
                return False
            await asyncio.sleep(0.25)
        return False

    def _wait(self, seconds: float) -> bool:
        if self.proc is not None:
            try:
                self.proc.wait(seconds)
                return True
            except subprocess.TimeoutExpired:
                return False
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if not _alive(self.pid):
                return True
            time.sleep(0.1)
        return False

    async def stop(self) -> None:
        if not self.owned:
            return
        try:
            os.killpg(self.pid, signal.SIGTERM)            # whole group (started with its own session)
            if not await asyncio.to_thread(self._wait, 5):
                os.killpg(self.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        log.info("Stopped %s", self.name)
        self.proc = self.pid = None
        if self.log_file:
            self.log_file.close()
            self.log_file = None


class Services:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.bridge_dir = C.path(cfg.bridge_dir).resolve()
        self.dashboard_dir = C.path(cfg.dashboard_dir).resolve()
        self.bridge = Service("bridge", cfg.bridge_url.rstrip("/") + "/api/state")
        self.dashboard = Service("dashboard", cfg.dashboard_url)
        self.dashboard_url = cfg.dashboard_url          # may change to an already running dev server

    async def start(self, wipe_bridge: bool = False) -> None:
        if self.cfg.autostart_services:
            await self.start_bridge(wipe=wipe_bridge)
            await self.start_dashboard()

    async def stop(self) -> None:
        await self.dashboard.stop()
        await self.bridge.stop()

    def _bridge_args(self) -> list[str]:
        # The agent's own interpreter: fastapi + uvicorn are in requirements.txt.
        return [sys.executable, str(self.bridge_dir / "main.py"), "--port", str(_port(self.cfg.bridge_url, 8000)),
                "--photos-dir", str(C.OUTPUT_PHOTOS)]

    async def start_bridge(self, wipe: bool = False) -> bool:
        """wipe: clear the bridge's history (dashboard timeline, operator actions) first - only if we start it."""
        args = self._bridge_args()
        if await asyncio.to_thread(is_up, self.bridge.check_url):
            if not await asyncio.to_thread(self.bridge.adopt, args):
                log.info("Bridge already running at %s (not started by DroNet; photos must be served from %s)",
                         self.cfg.bridge_url, C.OUTPUT_PHOTOS)
            elif wipe:
                return await self.reset_bridge()
            return True
        if wipe:
            self._wipe_bridge_data()
        if not (self.bridge_dir / "main.py").is_file():
            log.error("Bridge not found at %s - set bridge_dir in config.toml", self.bridge_dir / "main.py")
            return False
        self.bridge.spawn(args, cwd=self.bridge_dir)
        ok = await self.bridge.wait_up(15)
        log.log(logging.INFO if ok else logging.ERROR, "Bridge %s", "ready" if ok else "did not start")
        return ok

    def _vite_args(self, npm: str) -> list[str]:
        # node + vite directly (not "npm run dev"), so the process we own and signal is vite itself.
        node = Path(npm).parent / "node"
        return [str(node) if node.exists() else "node", str(self.dashboard_dir / "node_modules" / "vite" / "bin" /
                "vite.js"), "--port", str(_port(self.cfg.dashboard_url, 5173)), "--strictPort"]

    async def start_dashboard(self) -> bool:
        self.dashboard_url = self.cfg.dashboard_url
        bridge = self.cfg.bridge_url.rstrip("/")
        npm = _find_npm()
        vite = self._vite_args(npm) if npm else None
        if await asyncio.to_thread(is_up, self.dashboard.check_url):
            if not (vite and await asyncio.to_thread(self.dashboard.adopt, vite)):
                log.info("Dashboard already running at %s (not started by DroNet)", self.cfg.dashboard_url)
            return True
        others = await asyncio.to_thread(_running_vite_dev, self.dashboard_dir)
        for url, api in others:
            if api == bridge:
                log.info("Using the dashboard dev server already running at %s (it reads %s)", url, api)
                self.dashboard_url = url
                return True
        port = str(_port(self.cfg.dashboard_url, 5173))
        if vite and (self.dashboard_dir / "node_modules" / "vite").is_dir():
            if others:   # another dev server of this project reads a different bridge: run our own next to it
                log.info("Dev server(s) %s read another bridge - starting DroNet's own with --bypass-lock",
                         ", ".join(f"{u} -> {a}" for u, a in others))
                vite = vite + ["--bypass-lock"]
            env = dict(os.environ, PATH=f"{Path(npm).parent}{os.pathsep}{os.environ.get('PATH', '')}",
                       VITE_API_URL=bridge)
            self.dashboard.spawn(vite, cwd=self.dashboard_dir, env=env)
        elif (self.dashboard_dir / "dist" / "index.html").is_file():
            # No node: serve the last production build (it talks to the bridge URL it was built with).
            log.warning("npm or node_modules not found - serving the prebuilt dashboard/dist instead")
            self.dashboard.spawn([sys.executable, "-m", "http.server", port, "--bind", "127.0.0.1",
                                  "--directory", str(self.dashboard_dir / "dist")], cwd=self.dashboard_dir)
        else:
            log.error("Dashboard cannot be started: no npm and no %s/dist", self.dashboard_dir)
            return False
        ok = await self.dashboard.wait_up(30)
        log.log(logging.INFO if ok else logging.ERROR, "Dashboard %s", "ready" if ok else "did not start")
        return ok

    async def reset_bridge(self) -> bool:
        """Clear the bridge's history (only if DroNet started it). Returns True if it was cleared."""
        if not self.bridge.owned:
            log.warning("Bridge was not started by DroNet - its history is kept, only the state is replaced")
            return False
        await self.bridge.stop()
        self._wipe_bridge_data()
        return await self.start_bridge()

    def _wipe_bridge_data(self) -> None:
        shutil.rmtree(self.bridge_dir / "data", ignore_errors=True)
        for f in (self.bridge_dir / "dropzone").glob("*.json"):
            f.unlink(missing_ok=True)
        log.info("Bridge history cleared (%s/data, dropzone)", self.bridge_dir)
