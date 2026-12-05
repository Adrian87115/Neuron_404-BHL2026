"""Fleet runner: flies DroNet's drones in the Unity scene with the fly-brain pilot.

A standalone script, started by dronet/fleet.py as a child process with a Python that has numpy (and torch for
the fly brain). It imports only the drone stack in drones/drone_patrol_ai (flybrain, drone_ai, sim), never the
dronet package. Talks JSON lines: commands on stdin, events on stdout (everything else goes to stderr).

World: the Unity scene (Unity/Musca_BHL2026, DroneTrainingBridge.cs) or, when Unity is not running, its stand-in
sim/unity_mock.py. Python listens on --port; Unity in Play mode connects by itself (it retries every second), so
pressing Play later switches the fleet from the mock to Unity on the fly.

Per drone: launch pad -> take-off -> lawnmower patrol of its strip of the patrol area (or an operator waypoint)
-> back to its pad when recalled or the battery is low -> land, charge, take off again. The fly brain
(flybrain.FlyBrain, checkpoint ppo.pt) flies; the classical expert (the patrol controller it learned from) takes
over during take-off and landing and whenever another drone is close, the drone is low or near the scene's edge,
like the safety supervisor in drone_ai.

Photos: DroNet asks for them ({"cmd": "photo", "ids": [i]}); Unity renders a colour JPEG from the drone's camera
('P' -> 'J' in DroneTrainingBridge.cs) with the ground point at the image centre and, for scoring the vision model
only, the search targets inside the picture. Whether a photo shows an incident is decided by DroNet's vision
model. The mock scene answers with a grey picture of its ground texture. Unity's own finds (a drone flew into an
EventObject's trigger volume) are off unless --finds.

Commands (stdin), drone indices 0..n-1, metres in Unity's frame (north = +z, east = +x):
  {"cmd": "patrol", "ids": [0, 1], "area": [n_min, n_max, e_min, e_max] | null}   null = the whole scene
  {"cmd": "goto", "ids": [2], "north": 12.0, "east": -40.0}    fly there, then back to the patrol
  {"cmd": "cancel_goto", "ids": [2]}     {"cmd": "home", "ids": [0]}     {"cmd": "pause"} / {"cmd": "resume"}
  {"cmd": "photo", "ids": [3]}           one camera photo from each drone (only while flying)
Events (stdout): hello, waiting, state, photo, find, event, error (see emit() calls).
"""
from __future__ import annotations

import argparse
import json
import math
import os
import queue
import socket
import struct
import sys
import threading
import time

OUT = sys.stdout
sys.stdout = sys.stderr          # stray prints (libraries) must not corrupt the JSON lines
_emit_lock = threading.Lock()


def emit(kind: str, **data) -> None:
    with _emit_lock:
        OUT.write(json.dumps({"type": kind, **data}, separators=(",", ":")) + "\n")
        OUT.flush()


def log(msg: str) -> None:
    print(f"[fleet] {msg}", file=sys.stderr, flush=True)


# ---------------------------------------------------------------------------------------------- arguments
ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--drones-dir", required=True, help="drones/drone_patrol_ai")
ap.add_argument("--n", type=int, default=5)
ap.add_argument("--backend", choices=["auto", "unity", "mock"], default="auto")
ap.add_argument("--port", type=int, default=5150)
ap.add_argument("--unity-exe", default="", help="a built Unity player to start (default: attach to the Editor)")
ap.add_argument("--unity-wait", type=float, default=20.0, help="auto: seconds to wait for Unity before the mock")
ap.add_argument("--unity-log", default="", help="log file of the started Unity player")
ap.add_argument("--unity-window", default="1280x720", help="window size of the started Unity player")
ap.add_argument("--pilot", choices=["flybrain", "expert"], default="flybrain")
ap.add_argument("--checkpoint", default="checkpoints/ppo.pt")
ap.add_argument("--cruise-alt", type=float, default=20.0)
ap.add_argument("--rate", type=float, default=20.0)
ap.add_argument("--finds-dir", required=True)
ap.add_argument("--photos-dir", required=True, help="camera photos are written here")
ap.add_argument("--photo-pitch", type=float, default=75.0, help="camera tilt for photos: 90 = straight down")
ap.add_argument("--finds", action="store_true", help="let Unity send finds (EventObject triggers) as well")
ap.add_argument("--battery-drain", type=float, default=0.08, help="%% per second in the air")
ap.add_argument("--charge-s", type=float, default=30.0)
ap.add_argument("--low-battery", type=float, default=20.0)
ap.add_argument("--state-every", type=float, default=0.5)
ap.add_argument("--seed", type=int, default=0)
ARGS = ap.parse_args()

sys.path.insert(0, os.path.abspath(ARGS.drones_dir))
import numpy as np  # noqa: E402

from drone_ai.planner import Waypoint, lawnmower_route  # noqa: E402
from flybrain.envs import ACTION_SCALE, UnityPatrolEnv, _wrap  # noqa: E402
from flybrain.unity_bridge import (HOLD, MOVE, PLACE_AGL, PROTOCOL_VERSION, UnityBridge, UnityError,  # noqa: E402
                                   recv_msg, save_find, send_msg)

SIDE_OVERLAP = 0.5        # lawnmower lanes ~14 m apart at 20 m: every point passes within Unity's 8 m find radius
EDGE_M = 8.0              # closer than this to the scene's edge: the expert flies
NEIGHBOUR_M = 6.0         # another drone closer than this: the expert flies (it keeps separation)
LAUNCH_GAP_S = 2.5        # staggered take-offs from the launch pad
RELAUNCH_BATTERY = 95.0


# ---------------------------------------------------------------------------------------------- connection
class AcceptedBridge(UnityBridge):
    """UnityBridge on a socket we accepted ourselves (we keep listening, so Unity can connect any time)."""

    def __init__(self, sock: socket.socket, n_agents: int, width: int, height: int, fov_v_deg: float, dt: float):
        self.port, self.n = ARGS.port, n_agents
        self.collision_radius = 0.4
        self.proc = None
        self._log_fh = None
        self.sock = sock
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        sock.settimeout(120.0)
        cfg = dict(protocol=PROTOCOL_VERSION, n_agents=n_agents, width=width, height=height, fov_v_deg=fov_v_deg,
                   collision_radius=self.collision_radius, dt=dt, capture=ARGS.finds, capture_width=1280,
                   capture_height=720, jpeg_quality=90)
        self.info = self._request(b"C", json.dumps(cfg).encode(), b"I", json=True)
        if self.info.get("protocol") != PROTOCOL_VERSION:
            raise UnityError(f"protocol mismatch: Unity {self.info.get('protocol')}, Python {PROTOCOL_VERSION}")


class Listener:
    """Our end of the Unity bridge: one listening socket for the whole run."""

    def __init__(self, port: int):
        self.server = socket.create_server(("127.0.0.1", port))
        self.server.settimeout(0.5)
        self.mock = None

    def accept(self, timeout: float | None) -> socket.socket | None:
        t0 = time.monotonic()
        while timeout is None or time.monotonic() - t0 < timeout:
            try:
                sock, _ = self.server.accept()
                return sock
            except socket.timeout:
                drain_commands()
        return None

    def poll(self) -> socket.socket | None:
        self.server.setblocking(False)
        try:
            sock, _ = self.server.accept()
            sock.setblocking(True)
            return sock
        except (BlockingIOError, socket.timeout):
            return None
        finally:
            self.server.settimeout(0.5)

    def start_mock(self) -> None:
        targets = ((0.0, 0.0), (40.0, -30.0), (-60.0, 50.0), (100.0, 80.0), (-110.0, -70.0), (70.0, -95.0))
        self.mock = mock_with_camera()(ARGS.port, targets=targets, hdjpeg_targets=range(len(targets)), seed=ARGS.seed)
        self.mock.start()


def mock_with_camera():
    """sim/unity_mock.MockUnity plus the 'P' photo message: a grey picture of the ground texture under the drone
    (the mock draws no objects, so its photos never show an incident; Unity's do)."""
    from sim.unity_mock import MockUnity

    class MockCam(MockUnity):
        W, H = 480, 360

        def on_photo(self, body: bytes) -> bytes:
            agent, _pitch = struct.unpack_from("<if", body)
            p, yaw = self.pos[agent], float(self.yaw[agent])
            agl = max(p[1] - self.ground_y, 1.0)
            f = (self.H / 2) / math.tan(math.radians(60.0) / 2)
            cols, rows = np.meshgrid(np.arange(self.W), np.arange(self.H))
            fwd, right = (((self.H - 1) / 2) - rows) / f * agl, (cols - (self.W - 1) / 2) / f * agl
            hd = math.radians(yaw)
            north = p[2] + fwd * math.cos(hd) - right * math.sin(hd)
            east = p[0] + fwd * math.sin(hd) + right * math.cos(hd)
            img = np.clip(self.texture.sample(north, east) * self.sun, 0, 255).astype(np.uint8)
            half_n, half_e = agl * (self.H / 2) / f, agl * (self.W / 2) / f
            inside = [j for j, (tx, tz) in enumerate(self.targets)
                      if abs(tz - p[2]) < max(half_n, half_e) and abs(tx - p[0]) < max(half_n, half_e)]
            meta = {"agent": agent, "camera_position": p.tolist(), "pitch_deg": 90.0, "yaw_deg": yaw,
                    "fov_v_deg": 60.0, "width": self.W, "height": self.H, "ground_hit": True,
                    "ground_point": [float(p[0]), self.ground_y, float(p[2])], "ground_object": "ground",
                    "targets_in_view": [], "target_positions": [], "format": "pgm",
                    "note": f"mock: {len(inside)} invisible target(s) under the drone, not drawn"}
            pgm = b"P5\n%d %d\n255\n" % (self.W, self.H) + img.tobytes()
            m = json.dumps(meta).encode()
            return struct.pack("<ii", agent, len(m)) + m + struct.pack("<i", len(pgm)) + pgm

        def serve_forever(self, retry_s: float = 0.2, give_up_s: float = 60.0) -> None:
            t0 = time.time()
            while True:
                try:
                    sock = socket.create_connection(self.addr, timeout=2.0)
                    break
                except OSError:
                    if time.time() - t0 > give_up_s:
                        raise
                    time.sleep(retry_s)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            sock.settimeout(None)
            handlers = {b"C": (b"I", lambda b: json.dumps(self.on_config(json.loads(b))).encode()),
                        b"E": (b"K", lambda b: json.dumps(self.on_environment(json.loads(b))).encode()),
                        b"S": (b"O", self.on_step), b"P": (b"J", self.on_photo)}
            try:
                while True:
                    try:
                        kind, body = recv_msg(sock)
                    except ConnectionError:
                        return
                    if kind == b"Q":
                        return
                    try:
                        reply, fn = handlers[kind]
                        send_msg(sock, reply, fn(body))
                    except Exception as e:
                        send_msg(sock, b"X", f"{type(e).__name__}: {e}".encode())
            finally:
                sock.close()

    return MockCam


# ---------------------------------------------------------------------------------------------- commands
COMMANDS: "queue.Queue[dict]" = queue.Queue()
PENDING: list[dict] = []          # commands that arrived before the world was ready


def read_stdin() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            COMMANDS.put(json.loads(line))
        except json.JSONDecodeError:
            log(f"bad command: {line[:200]}")
    COMMANDS.put({"cmd": "quit"})


def drain_commands() -> None:
    """While waiting for Unity: keep the commands for later, but honour quit."""
    while True:
        try:
            c = COMMANDS.get_nowait()
        except queue.Empty:
            return
        if c.get("cmd") == "quit":
            raise SystemExit(0)
        PENDING.append(c)


# ---------------------------------------------------------------------------------------------- pilot
class Pilot:
    def __init__(self, kind: str, checkpoint: str):
        self.kind, self.brain, self.state = kind, None, None
        if kind == "flybrain":
            try:
                import torch
                from flybrain.train import load
                torch.set_num_threads(2)
                path = checkpoint if os.path.isabs(checkpoint) else os.path.join(ARGS.drones_dir, checkpoint)
                self.brain = load(path)[0].eval()
                self.torch = torch
                log(f"fly brain loaded from {path}")
            except Exception as e:  # no torch / no checkpoint: the classical controller flies
                log(f"fly brain unavailable ({type(e).__name__}: {e}); the classical controller flies")
                self.kind = "expert"

    def act(self, obs: dict, reset: np.ndarray) -> np.ndarray | None:
        if self.brain is None:
            return None
        from flybrain.train import fresh_state, to_torch
        torch = self.torch
        o = to_torch(obs)
        if self.state is None:
            self.state = fresh_state(self.brain, o)
        elif reset.any():
            from flybrain.brain import FlyBrain
            self.state = FlyBrain.reset_where(self.state, fresh_state(self.brain, o), torch.as_tensor(reset))
        with torch.no_grad():
            self.state, feats, _ = self.brain.perceive(o, self.state)
            return self.brain.act(feats).numpy().astype(float)


# ---------------------------------------------------------------------------------------------- mission
class Mission(UnityPatrolEnv):
    """UnityPatrolEnv's world model (flight dynamics, sensors, expert) driven by missions instead of episodes."""

    def __init__(self, bridge, n: int):
        super().__init__(n_envs=n, bridge=bridge, seed=ARGS.seed, rate_hz=ARGS.rate, episode_s=1e9,
                         alt_range=(ARGS.cruise_alt, ARGS.cruise_alt), compass_dropout=0.0, max_wind=1.0,
                         obstacles=0, relight_every=0, ground_start=True)
        self.phase = ["landed"] * n               # landed | takeoff | flying | landing
        self.battery = np.full(n, 100.0)
        self.patrol: list[list[Waypoint]] = [[] for _ in range(n)]
        self.patrol_idx = np.zeros(n, int)
        self.goto: list[Waypoint | None] = [None] * n
        self.home = np.zeros(n, bool)             # recalled (or low battery): back to the pad
        self.low = np.zeros(n, bool)
        self.launch_at = np.zeros(n)
        self.flown_by = ["-"] * n
        self.target_kind = [None] * n
        self.crashes_total = 0
        self.finds_count = 0
        self.wall = 0.0
        self.brain_reset = np.ones(n, bool)
        self.photo_requests: set[int] = set()
        self.photos_ok = True
        self.photos_count = 0
        for i in range(n):
            self.routes[i] = [Waypoint(0.0, 0.0, ARGS.cruise_alt)]
        self._choose_slots(np.ones(n, bool))      # every drone keeps its own launch slot
        self.pad = self.launch.copy()             # x (east), z (north)
        self.bad_pads: list[np.ndarray] = []
        try:
            self.bridge.set_environment(obstacles=np.zeros((0, 4)))
        except UnityError as e:
            log(f"set_environment: {e}")
        self.place_on_pad(np.ones(n, bool))
        self.assign_patrol(list(range(n)), None)
        for k in range(n):
            self.launch_at[k] = k * LAUNCH_GAP_S

    # ---------------------------------------------------------------- routes
    def world_box(self) -> tuple[float, float, float, float]:
        return self.world                         # north_min, north_max, east_min, east_max (inset)

    def assign_patrol(self, ids: list[int], area) -> None:
        """Split the area into vertical strips, one per drone, each covered by a lawnmower route."""
        wn0, wn1, we0, we1 = self.world
        if area is None:
            n0, n1, e0, e1 = wn0, wn1, we0, we1
        else:
            n0, n1 = sorted((max(wn0, float(area[0])), min(wn1, float(area[1]))))
            e0, e1 = sorted((max(we0, float(area[2])), min(we1, float(area[3]))))
            if n1 - n0 < 5:
                n0, n1 = (n0 + n1) / 2 - 2.5, (n0 + n1) / 2 + 2.5
            if e1 - e0 < 5:
                e0, e1 = (e0 + e1) / 2 - 2.5, (e0 + e1) / 2 + 2.5
        ids = sorted(ids, key=lambda i: self.pos[i, 0])   # western drone gets the western strip
        w = (e1 - e0) / len(ids)
        for k, i in enumerate(ids):
            route = lawnmower_route(n0, n1, e0 + k * w, e0 + (k + 1) * w, ARGS.cruise_alt, self.camera, SIDE_OVERLAP)
            self.patrol[i] = route
            d = [math.hypot(wp.north - self.pos[i, 2], wp.east - self.pos[i, 0]) for wp in route]
            self.patrol_idx[i] = int(np.argmin(d))

    def clamp(self, north: float, east: float) -> tuple[float, float]:
        n0, n1, e0, e1 = self.world
        return min(max(north, n0), n1), min(max(east, e0), e1)

    def current_target(self, i: int) -> Waypoint:
        if self.home[i] or self.phase[i] == "landing":
            self.target_kind[i] = "home"
            return Waypoint(self.pad[i, 1], self.pad[i, 0], ARGS.cruise_alt)
        if self.goto[i] is not None:
            self.target_kind[i] = "goto"
            return self.goto[i]
        self.target_kind[i] = "patrol"
        return self.patrol[i][self.patrol_idx[i] % len(self.patrol[i])]

    def move_pad(self, i: int) -> None:
        """Give drone i another launch slot (its own one has something overhead: a tree, a lamp, a balcony)."""
        self.bad_pads.append(self.pad[i].copy())
        taken = [self.pad[j] for j in range(self.n) if j != i] + self.bad_pads
        free = [s for s in self.slots if all(np.hypot(*(s - t)) > 2.5 for t in taken)]
        if not free:
            return
        centre = self.slots.mean(0)
        new = min(free, key=lambda s: float(np.hypot(*(s - centre))))
        log(f"drone {i} crashed taking off from pad {self.pad[i].round(1)}; moving it to {np.round(new, 1)}")
        self.pad[i] = new
        emit("event", i=i, what="pad_moved", x=round(float(new[0]), 1), z=round(float(new[1]), 1))

    # ---------------------------------------------------------------- unity
    def place_on_pad(self, which: np.ndarray) -> None:
        modes = np.where(which, PLACE_AGL, HOLD)
        poses = self._poses(self.pos)
        poses[which, 0] = self.pad[which, 0]
        poses[which, 2] = self.pad[which, 1]
        poses[which, 1] = self.radius + 0.15
        res = self.bridge.step(modes, poses)
        self._take(res)
        for i in np.nonzero(which)[0]:
            self.phase[i] = "landed"
            self.airborne[i] = False
            self.vel[i] = 0
            self.prev_action[i] = 0
            self.brain_reset[i] = True

    def move(self, action: np.ndarray, moving: np.ndarray) -> dict:
        action = np.clip(action, -1, 1)
        action[~moving] = 0
        target = action * ACTION_SCALE
        self.vel += (target - self.vel) * (1 - np.exp(-self.dt / self.TAU))
        self.vel[~moving] = 0
        f, r, u, w = self.vel.T
        c, s = np.cos(self.heading), np.sin(self.heading)
        drift = 0.2 * self.wind * moving[:, None]
        vn = f * c - r * s + drift[:, 0]
        ve = f * s + r * c + drift[:, 1]
        self.heading = _wrap(self.heading + w * self.dt)
        goal = self.pos + np.stack([ve, u, vn], 1) * self.dt
        res = self.bridge.step(np.where(moving, MOVE, HOLD), self._poses(goal))
        self._take(res)
        self.airborne |= moving & (self.agl >= self.takeoff_height)
        self.prev_action = action.copy()
        self.t += self.dt
        self.total_steps += 1
        return res

    # ---------------------------------------------------------------- one control step
    def tick(self, pilot: Pilot) -> None:
        n, dt = self.n, self.dt
        self.wall += dt
        for i in range(n):
            if self.phase[i] == "landed":
                self.battery[i] = min(100.0, self.battery[i] + 100.0 / max(ARGS.charge_s, 1.0) * dt)
                if self.battery[i] >= RELAUNCH_BATTERY and self.wall >= self.launch_at[i]:
                    self.home[i] = self.low[i] = False
                    self.phase[i] = "takeoff"
                    self.launch[i] = self.pos[i, [0, 2]]
                    self.brain_reset[i] = True
                    emit("event", i=i, what="takeoff")
            self.routes[i] = [self.current_target(i)]
            self.wp_idx[i] = 0
        obs, info = self._observe()
        expert = info["expert_action"]
        brain = pilot.act(obs, self.brain_reset.copy()) if pilot.brain is not None else None
        self.brain_reset[:] = False

        action = expert.copy()
        n0, n1, e0, e1 = self.city
        others = np.linalg.norm(self.pos[:, None, :] - self.pos[None, :, :], axis=2)
        np.fill_diagonal(others, np.inf)
        for i in range(n):
            if self.phase[i] == "landed":
                self.flown_by[i] = "-"
                continue
            if self.phase[i] == "landing":                 # hold over the pad, sink
                action[i, 2] = -0.5 if self.agl[i] > 3.0 else -0.25
                self.flown_by[i] = "expert"
                continue
            x, z = self.pos[i, 0], self.pos[i, 2]
            edge = min(z - n0, n1 - z, x - e0, e1 - x) - 5.0   # self.city has a 5 m margin
            unsafe = (self.phase[i] == "takeoff" or others[i].min() < NEIGHBOUR_M or edge < EDGE_M
                      or self.agl[i] < 0.6 * self.takeoff_height)
            if brain is not None and not unsafe:
                action[i] = brain[i]
                self.flown_by[i] = "flybrain"
            else:
                self.flown_by[i] = "expert"

        moving = np.array([p != "landed" for p in self.phase])
        res = self.move(action, moving)

        crashed = moving & (res["collided"] | self._too_close())
        for i in range(n):
            if not moving[i]:
                continue
            self.battery[i] = max(0.0, self.battery[i] - ARGS.battery_drain * dt)
            if self.phase[i] == "takeoff" and self.airborne[i]:
                self.phase[i] = "flying"
            if self.battery[i] < ARGS.low_battery and not self.home[i]:
                self.home[i] = self.low[i] = True
                self.goto[i] = None
                emit("event", i=i, what="low_battery", battery=round(float(self.battery[i]), 1))
            wp = self.routes[i][0]
            dist = math.hypot(wp.north - self.pos[i, 2], wp.east - self.pos[i, 0])
            if self.target_kind[i] == "home":
                if dist < 2.0 and self.phase[i] != "landing":
                    self.phase[i] = "landing"
                if self.phase[i] == "landing" and self.agl[i] < self.radius + 0.8:
                    self.place_on_pad(np.arange(n) == i)
                    self.launch_at[i] = self.wall + ARGS.charge_s      # charge, then back to the patrol
                    emit("event", i=i, what="landed", battery=round(float(self.battery[i]), 1))
            elif dist < self.patrol_cfg.acceptance_radius:
                if self.target_kind[i] == "goto":
                    self.goto[i] = None
                    emit("event", i=i, what="reached", north=round(wp.north, 2), east=round(wp.east, 2))
                else:
                    self.patrol_idx[i] += 1
        for i in np.nonzero(crashed)[0]:
            self.crashes_total += 1
            reason = "drone" if self._too_close()[i] and not res["collided"][i] else "collision"
            emit("event", i=int(i), what="crash", reason=reason, x=round(float(self.pos[i, 0]), 1),
                 z=round(float(self.pos[i, 2]), 1))
            log(f"drone {i} crashed ({reason}) at {self.pos[i].round(1)}; back to its pad")
        for i in np.nonzero(crashed & ~self.airborne)[0]:   # hit something while taking off: this pad is bad
            self.move_pad(int(i))
        if crashed.any():
            self.place_on_pad(crashed)
            self.launch_at[crashed] = self.wall + 5.0
        out_of_city = moving & ~((n0 < self.pos[:, 2]) & (self.pos[:, 2] < n1) &
                                 (e0 < self.pos[:, 0]) & (self.pos[:, 0] < e1))
        if out_of_city.any():
            for i in np.nonzero(out_of_city)[0]:
                emit("event", i=int(i), what="crash", reason="out_of_area")
            self.place_on_pad(out_of_city)

        for i in sorted(self.photo_requests):
            self.take_photo(i)
        self.photo_requests.clear()

        for f in self._finds:
            folder = save_find(f, ARGS.finds_dir, self.finds_count)
            self.finds_count += 1
            meta = f["meta"]
            emit("find", i=int(f["agent"]), object=f["object"], folder=folder, meta=meta, hd=bool(f["hdjpeg"]))
        self._finds = []

    def take_photo(self, i: int) -> None:
        if self.phase[i] == "landed":
            emit("photo_skipped", i=i, reason="landed")
            return
        if not self.photos_ok:
            emit("photo_skipped", i=i, reason="unsupported")
            return
        try:
            body = self.bridge._request(b"P", struct.pack("<if", i, ARGS.photo_pitch), b"J")
        except UnityError as e:
            self.photos_ok = False             # an older DroneTrainingBridge.cs without 'P'
            emit("error", msg=f"the scene cannot take photos ({e}): update DroneTrainingBridge.cs in Unity")
            emit("photo_skipped", i=i, reason="unsupported")
            return
        agent, k = struct.unpack_from("<ii", body)
        meta = json.loads(body[8:8 + k].decode())
        (m,) = struct.unpack_from("<i", body, 8 + k)
        img = body[12 + k:12 + k + m]
        ext = ".pgm" if meta.get("format") == "pgm" else ".jpg"
        path = os.path.join(ARGS.photos_dir, f"photo_{self.photos_count:05d}_drone{agent}{ext}")
        with open(path, "wb") as fh:
            fh.write(img)
        self.photos_count += 1
        emit("photo", i=agent, path=path, meta=meta, x=round(float(self.pos[agent, 0]), 2),
             z=round(float(self.pos[agent, 2]), 2), agl=round(float(self.agl[agent]), 1))

    def snapshot(self) -> list[dict]:
        out = []
        for i in range(self.n):
            tgt = None
            if self.phase[i] != "landed":
                wp = self.routes[i][0]
                tgt = {"north": round(wp.north, 2), "east": round(wp.east, 2), "kind": self.target_kind[i]}
            out.append({"i": i, "x": round(float(self.pos[i, 0]), 2), "z": round(float(self.pos[i, 2]), 2),
                        "agl": round(float(self.agl[i]), 1), "heading_deg": round(math.degrees(self.heading[i]) % 360, 1),
                        "speed": round(float(np.hypot(self.vel[i, 0], self.vel[i, 1])), 1), "phase": self.phase[i],
                        "battery": round(float(self.battery[i]), 1), "home": bool(self.home[i]), "low": bool(self.low[i]),
                        "target": tgt, "pilot": self.flown_by[i]})
        return out

    # ---------------------------------------------------------------- commands
    def apply(self, c: dict) -> None:
        cmd = c.get("cmd")
        ids = [int(i) for i in c.get("ids", range(self.n)) if 0 <= int(i) < self.n]
        if cmd == "patrol" and ids:
            self.assign_patrol(ids, c.get("area"))
        elif cmd == "goto":
            north, east = self.clamp(float(c["north"]), float(c["east"]))
            for i in ids:
                self.goto[i] = Waypoint(north, east, ARGS.cruise_alt)
        elif cmd == "cancel_goto":
            for i in ids:
                self.goto[i] = None
        elif cmd == "photo":
            self.photo_requests.update(ids)
        elif cmd == "home":
            for i in ids:
                if self.phase[i] != "landed":
                    self.home[i] = True
                    self.goto[i] = None
        else:
            log(f"unknown command {c}")


# ---------------------------------------------------------------------------------------------- main loop
def hello(m: Mission, backend: str) -> None:
    info = m.bridge.info
    emit("hello", backend=backend, scene=info.get("scene"), unity_version=info.get("unity_version"),
         bounds=[float(v) for v in m.bridge.bounds], world=[float(v) for v in m.world], n=m.n,
         pads=m.pad.round(2).tolist(), n_targets=info.get("n_targets", 0), pilot=PILOT.kind,
         checkpoint=ARGS.checkpoint if PILOT.kind == "flybrain" else None, cruise_alt=ARGS.cruise_alt,
         takeoff_height=round(float(m.takeoff_height), 1))


def start_player(listener: Listener) -> None:
    """Start the built Unity player (a window next to the IDE); it quits when we disconnect."""
    proc = getattr(listener, "proc", None)
    if proc is not None and proc.poll() is None:
        return
    w, _, h = ARGS.unity_window.partition("x")
    cmd = [ARGS.unity_exe, "-bridgePort", str(ARGS.port), "-bridgeQuitOnDisconnect", "-screen-fullscreen", "0",
           "-screen-width", w or "1280", "-screen-height", h or "720"]
    if ARGS.unity_log:
        cmd += ["-logFile", ARGS.unity_log]
    import subprocess
    listener.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, cwd=os.path.dirname(os.path.abspath(ARGS.unity_exe)))
    log(f"started the Unity player {ARGS.unity_exe} (pid {listener.proc.pid})")


def connect(listener: Listener, sock: socket.socket | None) -> tuple[Mission, str]:
    cam_w, cam_h, hfov = 128, 96, 70.0
    fov_v = math.degrees(2 * math.atan(math.tan(math.radians(hfov) / 2) * cam_h / cam_w))
    if sock is None:
        if ARGS.backend == "mock":
            listener.start_mock()
            sock = listener.accept(30.0)
        else:
            wait = ARGS.unity_wait
            if ARGS.unity_exe and os.path.isfile(ARGS.unity_exe):
                start_player(listener)
                wait = max(wait, 90.0)                 # the player loads the whole city first
            elif ARGS.unity_exe:
                log(f"no Unity player at {ARGS.unity_exe} (build it, see README); waiting for the Unity Editor")
            emit("waiting", port=ARGS.port, backend=ARGS.backend, wait_s=wait if ARGS.backend == "auto" else None,
                 player=bool(getattr(listener, "proc", None)))
            sock = listener.accept(wait if ARGS.backend == "auto" else None)
            if sock is None:
                log(f"no Unity on port {ARGS.port} after {ARGS.unity_wait:.0f} s: flying in the mock scene "
                    f"(press Play in Unity any time to switch)")
                listener.start_mock()
                sock = listener.accept(30.0)
        if sock is None:
            raise UnityError("the mock scene did not connect")
    bridge = AcceptedBridge(sock, ARGS.n, cam_w, cam_h, fov_v, 1.0 / ARGS.rate)
    backend = "mock" if bridge.info.get("scene") == "mock" else "unity"
    b = bridge.bounds
    log(f"connected to {backend} scene '{bridge.info.get('scene')}': x {b[0]:.0f}..{b[1]:.0f}, "
        f"z {b[2]:.0f}..{b[3]:.0f} m, {bridge.info.get('n_targets', 0)} targets, pilot {PILOT.kind}")
    m = Mission(bridge, ARGS.n)
    hello(m, backend)
    return m, backend


def run() -> None:
    threading.Thread(target=read_stdin, daemon=True).start()
    os.makedirs(ARGS.finds_dir, exist_ok=True)
    os.makedirs(ARGS.photos_dir, exist_ok=True)
    listener = Listener(ARGS.port)
    paused = False
    sock = None
    while True:
        try:
            m, backend = connect(listener, sock)
        except (UnityError, OSError, ConnectionError) as e:
            emit("error", msg=f"{type(e).__name__}: {e}")
            log(f"connect failed: {e}; retrying")
            sock = None
            time.sleep(2.0)
            continue
        sock = None
        for c in PENDING:
            if c.get("cmd") in ("pause", "resume"):
                paused = c["cmd"] == "pause"
            else:
                m.apply(c)
        PENDING.clear()
        next_state = 0.0
        period = 1.0 / ARGS.rate
        try:
            while True:
                t0 = time.monotonic()
                while True:
                    try:
                        c = COMMANDS.get_nowait()
                    except queue.Empty:
                        break
                    if c.get("cmd") == "quit":
                        m.bridge.close()
                        return
                    if c.get("cmd") in ("pause", "resume"):
                        paused = c["cmd"] == "pause"
                    else:
                        try:
                            m.apply(c)
                        except Exception as e:
                            emit("error", msg=f"command {c}: {e}")
                if backend == "mock" and ARGS.backend == "auto":
                    sock = listener.poll()             # Unity pressed Play: switch to the real scene
                    if sock is not None:
                        log("Unity connected: leaving the mock scene")
                        m.bridge.close()
                        break
                if not paused:
                    m.tick(PILOT)
                if t0 >= next_state:
                    next_state = t0 + ARGS.state_every
                    emit("state", t=round(m.t, 2), paused=paused, backend=backend, crashes=m.crashes_total,
                         finds=m.finds_count, drones=m.snapshot())
                time.sleep(max(0.0, period - (time.monotonic() - t0)))
        except (UnityError, OSError, ConnectionError) as e:
            emit("error", msg=f"{backend} connection lost: {type(e).__name__}: {e}")
            log(f"{backend} connection lost ({e}); reconnecting")
            try:
                m.bridge.close()
            except Exception:
                pass


if __name__ == "__main__":
    PILOT = Pilot(ARGS.pilot, ARGS.checkpoint)
    try:
        run()
    except SystemExit:
        pass
    except KeyboardInterrupt:
        pass
