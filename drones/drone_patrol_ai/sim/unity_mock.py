"""Stand-in for the Unity scene that speaks the bridge protocol (flybrain/unity_bridge.py).

It behaves like ``DroneTrainingBridge.cs``: Python listens, this connects, then it
answers config / environment / step messages. The world is flat textured ground,
one box "building", optional pole obstacles and a few targets. Use it to test the
Python side without Unity:

    python -m sim.unity_mock --port 5150 &          # pretend to be Unity
    python -m flybrain.train imitate --env unity --iters 2

It is a test double, not a renderer: buildings and obstacles affect height above
ground and collisions, but only the ground texture is drawn. Targets act like
EventObjects with an upright trigger column of ``detect_radius``: a drone inside it
"finds" the target once per episode, and the reply carries placeholder JPEG bytes for
the hdjpeg and the six renders (real JPEGs come from Unity).

Like Unity it reports a launch pad: ``spawn_slots`` on a 3 m grid around ``spawn``
on the ground, where the drones start (``UnityPatrolEnv(ground_start=True)``).
"""
from __future__ import annotations

import argparse
import json
import math
import socket
import threading
import time

import numpy as np

from flybrain.unity_bridge import (HOLD, MOVE, PLACE, PLACE_AGL, PROTOCOL_VERSION, STATE_DTYPE, pack_obs,
                                   recv_msg, send_msg, unpack_step)
from sim.simulator import GroundTexture


class MockUnity:
    def __init__(self, port: int, host: str = "127.0.0.1", bounds=(-150.0, 150.0, -120.0, 120.0),
                 ground_y: float = 3.0, building=(10.0, 30.0, 10.0, 40.0, 12.0),
                 targets=((0.0, 0.0), (40.0, -30.0), (-60.0, 50.0)), seed: int = 0,
                 detect_radius: float = 8.0, hdjpeg_targets=(0,), spawn=(-60.0, -60.0),
                 spawn_spacing: float = 3.0):
        self.addr = (host, port)
        self.bounds = bounds
        self.ground_y = ground_y
        self.static_boxes = [building] if building else []  # (x0, x1, z0, z1, top above ground)
        self.obstacles: list[tuple[float, float, float, float, float]] = []
        self.targets = np.array(targets, float).reshape(-1, 2)
        self.detect_radius = detect_radius
        self.hdjpeg_targets = set(hdjpeg_targets)  # targets with an hdjpeg attached
        self.spawn, self.spawn_spacing = spawn, spawn_spacing
        self.texture = GroundTexture(seed=seed)
        self.sun = 1.0
        self.n = 0
        self.thread: threading.Thread | None = None
        self.error: BaseException | None = None
        self.messages = 0

    # ------------------------------------------------------------ world
    def boxes(self):
        return self.static_boxes + self.obstacles

    def surface(self, x: float, z: float) -> float:
        top = self.ground_y
        for x0, x1, z0, z1, h in self.boxes():
            if x0 <= x <= x1 and z0 <= z <= z1:
                top = max(top, self.ground_y + h)
        return top

    def blocked(self, p: np.ndarray, r: float) -> bool:
        if p[1] < self.ground_y + r:
            return True
        for x0, x1, z0, z1, h in self.boxes():
            if x0 - r <= p[0] <= x1 + r and z0 - r <= p[2] <= z1 + r and p[1] <= self.ground_y + h + r:
                return True
        return False

    def render(self, p: np.ndarray, yaw_deg: float) -> np.ndarray:
        agl = max(p[1] - self.ground_y, 0.5)
        fwd, right = self.fwd_per_m * agl, self.right_per_m * agl
        hd = math.radians(yaw_deg)
        c, s = math.cos(hd), math.sin(hd)
        north = p[2] + fwd * c - right * s
        east = p[0] + fwd * s + right * c
        img = self.texture.sample(north, east)
        for x0, x1, z0, z1, _ in self.boxes():  # roofs drawn brighter
            img = np.where((east >= x0) & (east <= x1) & (north >= z0) & (north <= z1), img * 0.5 + 120, img)
        return np.clip(img * self.sun, 0, 255).astype(np.uint8)

    def targets_in_view(self, p: np.ndarray, yaw_deg: float) -> np.ndarray:
        hd = math.radians(yaw_deg)
        dn, de = self.targets[:, 1] - p[2], self.targets[:, 0] - p[0]
        fwd = dn * math.cos(hd) + de * math.sin(hd)
        right = -dn * math.sin(hd) + de * math.cos(hd)
        depth = max(p[1] - self.ground_y, 0.1)
        return (np.abs(fwd / depth * self.f) <= self.h / 2) & (np.abs(right / depth * self.f) <= self.w / 2)

    # ---------------------------------------------------------- handlers
    def on_config(self, cfg: dict) -> dict:
        self.n, self.w, self.h = cfg["n_agents"], cfg["width"], cfg["height"]
        self.r = cfg.get("collision_radius", 0.4)
        self.f = (self.h / 2) / math.tan(math.radians(cfg["fov_v_deg"]) / 2)
        cols, rows = np.meshgrid(np.arange(self.w), np.arange(self.h))
        self.fwd_per_m = (((self.h - 1) / 2.0) - rows) / self.f
        self.right_per_m = (cols - (self.w - 1) / 2.0) / self.f
        k = max(9, 2 * self.n)                     # launch pad: the k grid points nearest the spawn point
        m = int(math.ceil(math.sqrt(k))) + 1
        g = (np.arange(m) - (m - 1) // 2) * self.spawn_spacing
        pts = sorted(((a, b) for a in g for b in g), key=lambda q: (q[0] ** 2 + q[1] ** 2, q))[:k]
        self.slots = np.array([(self.spawn[0] + a, self.spawn[1] + b) for a, b in pts])
        self.pos = np.column_stack([self.slots[:self.n, 0], np.full(self.n, self.ground_y + self.r + 0.1),
                                    self.slots[:self.n, 1]])
        self.yaw = np.zeros(self.n)
        self.seen = [set() for _ in range(self.n)]
        self.found = [set() for _ in range(self.n)]
        self.capture = cfg.get("capture", True)
        self.capture_size = (cfg.get("capture_width", 1920), cfg.get("capture_height", 1080))
        x0, x1, z0, z1 = self.bounds
        top = max([12.0] + [b[4] for b in self.static_boxes if b[4] < 100])
        return {"protocol": PROTOCOL_VERSION, "unity_version": "mock", "scene": "mock",
                "bounds": [x0, x1, z0, z1, self.ground_y - 1, self.ground_y + top],
                "n_agents": self.n, "width": self.w, "height": self.h, "n_targets": len(self.targets),
                "spawn_slots": self.slots.ravel().tolist(), "spawn_ground_y": self.ground_y}

    def on_environment(self, msg: dict) -> dict:
        if "sun_intensity" in msg:
            self.sun = 0.6 + 0.4 * msg["sun_intensity"]
        if msg.get("set_obstacles"):
            self.obstacles = []
            ob = np.asarray(msg.get("obstacles", []), float).reshape(-1, 4)
            for x, z, h, rad in ob:
                clear = msg.get("keep_clear", 15.0)
                near = np.hypot(self.pos[:, 0] - x, self.pos[:, 2] - z).min() < clear \
                    or math.hypot(self.spawn[0] - x, self.spawn[1] - z) < clear
                if not near:
                    self.obstacles.append((x - rad, x + rad, z - rad, z + rad, h))
        return {"obstacles": len(self.obstacles)}

    def on_step(self, body: bytes) -> bytes:
        modes, poses = unpack_step(body)
        if len(modes) != self.n:
            raise ValueError(f"step for {len(modes)} agents, configured {self.n}")
        states = np.zeros(self.n, STATE_DTYPE)
        images = np.zeros((self.n, self.h, self.w), np.uint8)
        finds = []
        for i, (m, (x, y, z, yaw)) in enumerate(zip(modes, poses)):
            collided = False
            if m == PLACE_AGL:
                self.pos[i] = (x, self.surface(x, z) + y, z)
                self.seen[i] = set()
                self.found[i] = set()
            elif m == PLACE:
                self.pos[i] = (x, y, z)
                self.seen[i] = set()
                self.found[i] = set()
            elif m == MOVE:
                p0, p1 = self.pos[i].copy(), np.array([x, y, z])
                for k in range(1, 9):  # coarse sweep
                    q = p0 + (p1 - p0) * k / 8
                    if self.blocked(q, self.r):
                        collided = True
                        break
                    self.pos[i] = q
            elif m != HOLD:
                raise ValueError(f"bad mode {m}")
            if m != HOLD:
                self.yaw[i] = yaw
            p = self.pos[i]
            vis = np.nonzero(self.targets_in_view(p, self.yaw[i]))[0]
            new = [j for j in vis if j not in self.seen[i]]
            self.seen[i].update(new)
            states[i] = (p[0], p[1], p[2], p[1] - self.surface(p[0], p[2]), int(collided), len(new))
            images[i] = self.render(p, self.yaw[i])
            inside = np.hypot(self.targets[:, 0] - p[0], self.targets[:, 1] - p[2]) < self.detect_radius
            for j in np.nonzero(inside)[0]:
                if j in self.found[i]:
                    continue
                self.found[i].add(j)
                if self.capture:
                    finds.append(self.make_find(i, int(j)))
        return pack_obs(states, images, finds)

    def make_find(self, agent: int, j: int) -> dict:
        jpeg = lambda tag: b"\xff\xd8" + tag.encode() + b"\xff\xd9"  # noqa: E731  placeholder JPEG
        tx, tz = self.targets[j]
        p = self.pos[agent]
        name = f"Target {j}"
        return {"agent": agent,
                "meta": {"agent": agent, "object": name, "hdjpeg_name": f"hd_{j}" if j in self.hdjpeg_targets else "",
                         "object_position": [tx, self.ground_y, tz], "drone_position": p.tolist(),
                         "angles_deg": [60.0 * k for k in range(6)], "distances": [8.0] * 6,
                         "width": self.capture_size[0], "height": self.capture_size[1]},
                "hdjpeg": jpeg(f"hd_{j}") if j in self.hdjpeg_targets else b"",
                "renders": [jpeg(f"{name} {60 * k}deg") for k in range(6)]}

    # ------------------------------------------------------------ server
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
        try:
            while True:
                try:
                    kind, body = recv_msg(sock)
                except ConnectionError:
                    return
                self.messages += 1
                try:
                    if kind == b"C":
                        send_msg(sock, b"I", json.dumps(self.on_config(json.loads(body))).encode())
                    elif kind == b"E":
                        send_msg(sock, b"K", json.dumps(self.on_environment(json.loads(body))).encode())
                    elif kind == b"S":
                        send_msg(sock, b"O", self.on_step(body))
                    elif kind == b"Q":
                        return
                    else:
                        raise ValueError(f"unknown message {kind!r}")
                except Exception as e:  # report like Unity does, keep serving
                    send_msg(sock, b"X", f"{type(e).__name__}: {e}".encode())
        finally:
            sock.close()

    def start(self) -> "MockUnity":
        def run():
            try:
                self.serve_forever()
            except BaseException as e:  # surfaced by tests
                self.error = e
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        return self


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port", type=int, default=5150)
    a = ap.parse_args(argv)
    print(f"[mock-unity] connecting to 127.0.0.1:{a.port} (start the Python trainer) ...", flush=True)
    MockUnity(a.port).serve_forever(give_up_s=3600)
    print("[mock-unity] connection closed")


if __name__ == "__main__":
    main()
