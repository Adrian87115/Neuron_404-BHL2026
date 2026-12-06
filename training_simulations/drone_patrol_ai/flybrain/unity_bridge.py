"""TCP bridge between Python and the Unity scene (no ML-Agents needed).

Unity is used as a 3-D *renderer and collision checker*: Python owns the drone
dynamics, sensor noise, routes, rewards and the expert (``envs.UnityPatrolEnv``),
so the Unity backend runs exactly the same task logic as the Python simulator.

Unity side: ``Assets/Scripts/DroneTraining/DroneTrainingBridge.cs`` in the Unity
project. Python listens, Unity connects (press Play in the Editor, or let
``UnityBridge(file_name=...)`` start a built player).

Wire format (little-endian). Every message is ``uint32 length`` + payload; the
payload starts with one ASCII type byte.

Python -> Unity                          Unity -> Python
  'C' + JSON config                        'I' + JSON info (bounds, targets, ...)
  'E' + JSON environment (sun, obstacles)  'K' + JSON ack
  'S' + int32 n + n x AGENT_CMD            'O' + int32 n, h, w + n x AGENT_STATE
                                                 + n*h*w uint8 greyscale images
                                                 + int32 k + k x FIND
  'Q' (close)                              'X' + UTF-8 error text (any time)

AGENT_CMD   = int32 mode, float32 x, y, z, yaw_deg     (Unity world frame)
AGENT_STATE = float32 x, y, z, agl, int32 collided, int32 new_targets
FIND        = int32 agent, int32 len + JSON metadata, int32 len + hdjpeg bytes (0 = none attached),
              int32 m + m x (int32 len + JPEG bytes)    (m = 6 renders, every 60 deg)

mode: 0 MOVE      sweep the drone from its pose to (x, y, z); stop at the first hit
      1 PLACE_AGL teleport to (x, z), y = surface height under it + y (episode start)
      2 PLACE     teleport to (x, y, z)
      3 HOLD      do not move, only render

Frames: Unity +x = east, +z = north, +y = up; yaw_deg = heading clockwise from north.
Images: row 0 = top of the picture = the drone's nose, column 0 = its left side.

Finds: when a drone enters an EventObject's trigger volume (EventObject.OnTriggerEnter in
Unity), its Searcher fetches the object's ``hdjpeg`` texture and Unity renders six HD JPEG
views around the object (camera bearings 0, 60, ..., 300 deg clockwise from north, looking
at it). They arrive with the reply to the step in which the drone entered the volume
(Unity runs one physics step per control step). Each drone reports an object once per episode.
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import struct
import subprocess
import time

import numpy as np

PROTOCOL_VERSION = 2
DEFAULT_PORT = 5150

MOVE, PLACE_AGL, PLACE, HOLD = 0, 1, 2, 3

CMD = struct.Struct("<iffff")
STATE = struct.Struct("<ffffii")
STATE_DTYPE = np.dtype([("x", "<f4"), ("y", "<f4"), ("z", "<f4"), ("agl", "<f4"),
                        ("collided", "<i4"), ("new_targets", "<i4")])
assert STATE_DTYPE.itemsize == STATE.size


class UnityError(RuntimeError):
    pass


# --------------------------------------------------------------- framing
def send_msg(sock: socket.socket, kind: bytes, body: bytes = b"") -> None:
    payload = kind + body
    sock.sendall(struct.pack("<I", len(payload)) + payload)


def recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray(n)
    view = memoryview(buf)
    got = 0
    while got < n:
        k = sock.recv_into(view[got:], n - got)
        if k == 0:
            raise ConnectionError("Unity closed the connection")
        got += k
    return bytes(buf)


def recv_msg(sock: socket.socket) -> tuple[bytes, bytes]:
    (length,) = struct.unpack("<I", recv_exact(sock, 4))
    payload = recv_exact(sock, length)
    return payload[:1], payload[1:]


def pack_step(modes: np.ndarray, poses: np.ndarray) -> bytes:
    n = len(modes)
    rec = np.zeros(n, np.dtype([("mode", "<i4"), ("x", "<f4"), ("y", "<f4"), ("z", "<f4"), ("yaw", "<f4")]))
    rec["mode"] = modes
    rec["x"], rec["y"], rec["z"], rec["yaw"] = poses[:, 0], poses[:, 1], poses[:, 2], poses[:, 3]
    return struct.pack("<i", n) + rec.tobytes()


def unpack_step(body: bytes) -> tuple[np.ndarray, np.ndarray]:
    (n,) = struct.unpack_from("<i", body)
    rec = np.frombuffer(body, np.dtype([("mode", "<i4"), ("x", "<f4"), ("y", "<f4"), ("z", "<f4"),
                                        ("yaw", "<f4")]), count=n, offset=4)
    return rec["mode"].astype(int), np.stack([rec["x"], rec["y"], rec["z"], rec["yaw"]], 1).astype(np.float64)


def pack_obs(states: np.ndarray, images: np.ndarray, finds: list[dict] = ()) -> bytes:
    n, h, w = images.shape
    out = [struct.pack("<iii", n, h, w), states.astype(STATE_DTYPE).tobytes(), images.astype(np.uint8).tobytes(),
           struct.pack("<i", len(finds))]
    for f in finds:
        meta = json.dumps(f["meta"]).encode()
        hd = f.get("hdjpeg") or b""
        out += [struct.pack("<ii", f["agent"], len(meta)), meta, struct.pack("<i", len(hd)), hd,
                struct.pack("<i", len(f["renders"]))]
        out += [struct.pack("<i", len(r)) + r for r in f["renders"]]
    return b"".join(out)


def _unpack_finds(body: bytes, off: int) -> list[dict]:
    def i32():
        nonlocal off
        (v,) = struct.unpack_from("<i", body, off)
        off += 4
        return v

    def blob():
        nonlocal off
        k = i32()
        b = body[off:off + k]
        off += k
        return b

    finds = []
    for _ in range(i32()):
        agent = i32()
        meta = _json_loads(blob())
        hd = blob()
        renders = [blob() for _ in range(i32())]
        finds.append({"agent": agent, "meta": meta, "object": meta.get("object") or "",
                      "hdjpeg": hd or None, "renders": renders})
    return finds


def unpack_obs(body: bytes) -> dict:
    n, h, w = struct.unpack_from("<iii", body)
    off = 12
    st = np.frombuffer(body, STATE_DTYPE, count=n, offset=off)
    off += n * STATE.size
    img = np.frombuffer(body, np.uint8, count=n * h * w, offset=off).reshape(n, h, w)
    off += n * h * w
    return {
        "finds": _unpack_finds(body, off),
        "pos": np.stack([st["x"], st["y"], st["z"]], 1).astype(np.float64),
        "agl": st["agl"].astype(np.float64),
        "collided": st["collided"] != 0,
        "new_targets": st["new_targets"].astype(int),
        "image": img.copy(),
    }


# ---------------------------------------------------------------- client
class UnityBridge:
    """Python end of the bridge. Listens on ``port`` and waits for Unity to connect.

    file_name=None  -> attach to the Unity Editor (press Play in the scene).
    file_name=path  -> start that built player with ``-bridgePort <port>``.
    xvfb=True       -> wrap the player in ``xvfb-run`` (headless Linux; cameras
                       still need rendering, so do not use -nographics).
    """

    def __init__(self, file_name: str | None = None, port: int = DEFAULT_PORT, n_agents: int = 8,
                 width: int = 128, height: int = 96, fov_v_deg: float = 55.4,
                 collision_radius: float = 0.4, dt: float = 0.05, capture: bool = True,
                 capture_size: tuple[int, int] = (1920, 1080), jpeg_quality: int = 92,
                 connect_timeout_s: float | None = None,
                 step_timeout_s: float = 120.0, host: str = "127.0.0.1", xvfb: bool = False,
                 player_args: tuple[str, ...] = (), log_file: str | None = None, verbose: bool = True,
                 arena: dict | None = None, extra_config: dict | None = None):
        self.port, self.n = port, n_agents
        self.collision_radius = collision_radius
        self.proc: subprocess.Popen | None = None
        self.sock: socket.socket | None = None
        self._log_fh = None
        server = socket.create_server((host, port))
        server.settimeout(1.0)
        try:
            if file_name:
                self._launch(file_name, port, xvfb, player_args, log_file)
                timeout = connect_timeout_s or 180.0
                if verbose:
                    print(f"[unity] started {file_name}, waiting for it on port {port} ...", flush=True)
            else:
                timeout = connect_timeout_s
                if verbose:
                    print(f"[unity] waiting for the Unity Editor on port {port}: open the scene with "
                          f"DroneTrainingBridge / DroneArenaBridge and press Play ...", flush=True)
            t0 = time.time()
            while True:
                try:
                    self.sock, _ = server.accept()
                    break
                except socket.timeout:
                    if self.proc is not None and self.proc.poll() is not None:
                        raise UnityError(f"Unity player exited with code {self.proc.returncode} "
                                         f"before connecting (see its log: {log_file or 'player log'})")
                    if timeout is not None and time.time() - t0 > timeout:
                        raise UnityError(f"Unity did not connect to port {port} within {timeout:.0f} s")
        finally:
            server.close()
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.sock.settimeout(step_timeout_s)
        cfg = dict(protocol=PROTOCOL_VERSION, n_agents=n_agents, width=width, height=height,
                   fov_v_deg=fov_v_deg, collision_radius=collision_radius, dt=dt, capture=capture,
                   capture_width=capture_size[0], capture_height=capture_size[1], jpeg_quality=jpeg_quality)
        cfg.update(extra_config or {})   # e.g. cameras=2 (bottom + front) for the DroneArena scene
        self._cfg = cfg
        self.verbose = verbose
        self.configure(arena)

    def configure(self, arena: dict | None = None) -> dict:
        """(Re)send the config. ``arena`` (see ``arena/maps.py``) makes Unity build that procedural
        obstacle map; on the same connection this switches maps (e.g. train -> evaluation)."""
        cfg = dict(self._cfg)
        if arena is not None:
            cfg["arena"] = arena
        n_agents, verbose = cfg["n_agents"], self.verbose
        self.info = self._request(b"C", json.dumps(cfg).encode(), b"I", json=True)
        if self.info.get("protocol") != PROTOCOL_VERSION:
            raise UnityError(f"protocol mismatch: Unity speaks {self.info.get('protocol')}, "
                             f"Python {PROTOCOL_VERSION}; update the C# scripts")
        if verbose:
            b = self.info["bounds"]
            print(f"[unity] connected: scene '{self.info.get('scene')}', Unity {self.info.get('unity_version')}, "
                  f"{n_agents} drones, world x {b[0]:.0f}..{b[1]:.0f} z {b[2]:.0f}..{b[3]:.0f} m, "
                  f"{self.info.get('n_targets', 0)} targets", flush=True)
        return self.info

    # world box of the scene: x (east) / z (north) / y (up) ranges, metres
    @property
    def bounds(self) -> tuple[float, float, float, float, float, float]:
        return tuple(float(v) for v in self.info["bounds"])  # type: ignore[return-value]

    def _launch(self, exe: str, port: int, xvfb: bool, extra: tuple[str, ...], log_file: str | None):
        cmd = [exe, "-bridgePort", str(port), "-bridgeQuitOnDisconnect",
               "-screen-fullscreen", "0", "-screen-width", "640", "-screen-height", "400", *extra]
        if log_file:
            cmd += ["-logFile", log_file]
        if xvfb:
            if not shutil.which("xvfb-run"):
                raise UnityError("xvfb-run not found (apt install xvfb)")
            cmd = ["xvfb-run", "-a", "-s", "-screen 0 1024x768x24"] + cmd
        self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     cwd=os.path.dirname(os.path.abspath(exe)) or None)

    def _request(self, kind: bytes, body: bytes, expect: bytes, json: bool = False):
        send_msg(self.sock, kind, body)
        rk, rb = recv_msg(self.sock)
        if rk == b"X":
            raise UnityError("Unity: " + rb.decode(errors="replace"))
        if rk != expect:
            raise UnityError(f"unexpected reply {rk!r} to {kind!r}")
        return _json_loads(rb) if json else rb

    # -------------------------------------------------------------- api
    def set_environment(self, sun: tuple[float, float, float] | None = None,
                        obstacles: np.ndarray | None = None, keep_clear: float = 15.0) -> dict:
        """sun = (intensity, pitch_deg, yaw_deg); obstacles = (k, 4) rows (x, z, height, radius)
        (k = 0 removes them all; None leaves them unchanged)."""
        msg: dict = {"keep_clear": keep_clear}
        if sun is not None:
            msg.update(sun_intensity=float(sun[0]), sun_pitch=float(sun[1]), sun_yaw=float(sun[2]))
        if obstacles is not None:
            msg.update(set_obstacles=True, obstacles=np.asarray(obstacles, float).reshape(-1).tolist())
        return self._request(b"E", json.dumps(msg).encode(), b"K", json=True)

    def step(self, modes, poses) -> dict:
        """modes (n,) int, poses (n, 4) = x, y, z, yaw_deg -> dict pos (n,3), agl (n,),
        collided (n,) bool, new_targets (n,) int, image (n, h, w) uint8,
        finds: list of {agent, object, meta, hdjpeg (bytes or None), renders [6 x bytes]}."""
        modes = np.asarray(modes, int)
        poses = np.asarray(poses, float)
        if modes.shape != (self.n,) or poses.shape != (self.n, 4):
            raise ValueError(f"expected {self.n} agents")
        return unpack_obs(self._request(b"S", pack_step(modes, poses), b"O"))

    def close(self) -> None:
        if self.sock is not None:
            try:
                send_msg(self.sock, b"Q")
            except OSError:
                pass
            self.sock.close()
            self.sock = None
        if self.proc is not None:
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            self.proc = None


def save_find(find: dict, directory: str, index: int) -> str:
    """Write one find as ``<directory>/<index>_drone<agent>_<object>/`` with hdjpeg.jpg (if the
    object has one), render_000deg.jpg ... render_300deg.jpg and meta.json. Returns the folder."""
    safe = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in find["object"]) or "object"
    folder = os.path.join(directory, f"{index:05d}_drone{find['agent']}_{safe}")
    os.makedirs(folder, exist_ok=True)
    if find["hdjpeg"]:
        with open(os.path.join(folder, "hdjpeg.jpg"), "wb") as fh:
            fh.write(find["hdjpeg"])
    angles = find["meta"].get("angles_deg") or [60 * k for k in range(len(find["renders"]))]
    for a, jpg in zip(angles, find["renders"]):
        with open(os.path.join(folder, f"render_{int(round(a)):03d}deg.jpg"), "wb") as fh:
            fh.write(jpg)
    with open(os.path.join(folder, "meta.json"), "w") as fh:
        json.dump(find["meta"], fh, indent=1)
    return folder


def _json_loads(b: bytes) -> dict:
    return json.loads(b.decode("utf-8")) if b else {}
