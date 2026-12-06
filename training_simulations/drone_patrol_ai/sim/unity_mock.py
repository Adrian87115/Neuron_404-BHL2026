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

    # --------------------------------------------------- front camera (ray cast)
    def _front_rays(self) -> None:
        """Camera-frame rays (forward, right, up) of the front camera, at 1/3 resolution."""
        h2, w2 = max(self.h // 3, 1), max(self.w // 3, 1)
        tv = math.tan(math.radians(self.cfg_fov) / 2) if hasattr(self, "cfg_fov") else (self.h / 2) / self.f
        th = tv * self.w / self.h
        xn = (np.arange(w2) + 0.5) / w2 * 2 - 1           # left -> right
        yn = 1 - (np.arange(h2) + 0.5) / h2 * 2           # top -> bottom
        X, Y = np.meshgrid(xn, yn)
        c, s = math.cos(self.front_pitch), math.sin(self.front_pitch)
        fwd = c - Y * tv * s                               # F = (c, 0, -s), U = (s, 0, c)
        up = -s + Y * tv * c
        right = X * th
        self.front_rays = np.stack([fwd.ravel(), right.ravel(), up.ravel()], 1)
        self.front_shape = (h2, w2)
        self.front_rows = np.minimum(np.arange(self.h) * h2 // self.h, h2 - 1)
        self.front_cols = np.minimum(np.arange(self.w) * w2 // self.w, w2 - 1)

    def render_front(self, p: np.ndarray, yaw_deg: float) -> np.ndarray:
        hd = math.radians(yaw_deg)
        c, s = math.cos(hd), math.sin(hd)
        f, r, u = self.front_rays.T
        d = np.stack([f * s + r * c, u, f * c - r * s], 1)   # world x (east), y (up), z (north)
        d[np.abs(d) < 1e-6] = 1e-6
        t_ground = np.where(d[:, 1] < 0, (self.ground_y - p[1]) / d[:, 1], np.inf)
        t = t_ground.copy()
        shade = np.ones(len(d))
        base = np.full(len(d), -1.0)                        # -1 = ground
        boxes = []                                          # only boxes ahead (or close) within 150 m
        for b in self.boxes():
            bx, bz = (b[0] + b[1]) / 2 - p[0], (b[2] + b[3]) / 2 - p[2]
            dist = math.hypot(bx, bz)
            if dist < 150 and (dist < 20 or bx * s + bz * c > -0.3 * dist):
                boxes.append(b)
        if boxes:
            B = np.array(boxes)                             # x0, x1, z0, z1, h
            lo = np.stack([B[:, 0], np.full(len(B), self.ground_y), B[:, 2]], 1)
            hi = np.stack([B[:, 1], self.ground_y + B[:, 4], B[:, 3]], 1)
            inv = 1.0 / d
            t1 = (lo[None] - p[None, None]) * inv[:, None]  # (P, B, 3)
            t2 = (hi[None] - p[None, None]) * inv[:, None]
            tn, tf = np.minimum(t1, t2), np.maximum(t1, t2)
            tmin, tmax = tn.max(2), tf.min(2)
            hit = (tmax >= tmin) & (tmin > 0)
            tb = np.where(hit, tmin, np.inf)
            k = tb.argmin(1)
            tbest = tb[np.arange(len(d)), k]
            closer = tbest < t
            axis = tn[np.arange(len(d)), k].argmax(1)       # 0 = x face, 1 = top, 2 = z face
            t = np.where(closer, tbest, t)
            shade = np.where(closer, np.choose(axis, [0.8, 1.25, 1.0]), shade)
            base = np.where(closer, np.where(B[k, 4] > 25, 70.0, 170.0), base)
        hitp = p[None] + d * np.where(np.isfinite(t), t, 0)[:, None]
        tex = self.texture.sample(hitp[:, 2], hitp[:, 0])
        wall = base * shade * (0.85 + 0.15 * np.sin(1.3 * hitp[:, 1]) * np.cos(0.9 * (hitp[:, 0] + hitp[:, 2])))
        img = np.where(base < 0, tex, wall)
        fog = 1 - np.exp(-np.where(np.isfinite(t), t, 1e9) / 150.0)
        img = img * (1 - fog) + 205.0 * fog
        img = img.reshape(self.front_shape)[np.ix_(self.front_rows, self.front_cols)]
        return np.clip(img * self.sun, 0, 255).astype(np.uint8)

    def targets_in_view(self, p: np.ndarray, yaw_deg: float) -> np.ndarray:
        hd = math.radians(yaw_deg)
        dn, de = self.targets[:, 1] - p[2], self.targets[:, 0] - p[0]
        fwd = dn * math.cos(hd) + de * math.sin(hd)
        right = -dn * math.sin(hd) + de * math.cos(hd)
        depth = max(p[1] - self.ground_y, 0.1)
        return (np.abs(fwd / depth * self.f) <= self.h / 2) & (np.abs(right / depth * self.f) <= self.w / 2)

    # ---------------------------------------------------------- handlers
    def load_arena(self, a: dict) -> None:
        """Procedural obstacle map from arena/maps.py (the same data Unity builds)."""
        self.bounds = tuple(a["bounds"])
        self.ground_y = float(a.get("ground_y", 0.0))
        b = np.asarray(a.get("boxes", []), float).reshape(-1, 5)
        self.static_boxes = [(x - sx / 2, x + sx / 2, z - sz / 2, z + sz / 2, h) for x, z, sx, sz, h in b]
        self.obstacles = []
        self.targets = np.zeros((0, 2))
        self.arena_slots = np.asarray(a.get("spawn_slots", []), float).reshape(-1, 2)
        if len(self.arena_slots):
            self.spawn = tuple(self.arena_slots.mean(0))

    def on_config(self, cfg: dict) -> dict:
        if cfg.get("arena"):
            self.load_arena(cfg["arena"])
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
        if len(getattr(self, "arena_slots", ())):
            self.slots = self.arena_slots
        self.pos = np.column_stack([self.slots[:self.n, 0], np.full(self.n, self.ground_y + self.r + 0.1),
                                    self.slots[:self.n, 1]])
        self.yaw = np.zeros(self.n)
        self.seen = [set() for _ in range(self.n)]
        self.found = [set() for _ in range(self.n)]
        self.cams = int(cfg.get("cameras", 1))           # 2 = bottom + front camera
        self.front_pitch = math.radians(cfg.get("front_pitch_deg", 15.0))
        self._front_rays()
        self.capture = cfg.get("capture", True)
        self.capture_size = (cfg.get("capture_width", 1920), cfg.get("capture_height", 1080))
        x0, x1, z0, z1 = self.bounds
        top = max([12.0] + [b[4] for b in self.static_boxes if b[4] < 100])
        scene = cfg["arena"].get("name", "arena") if cfg.get("arena") else "mock"
        return {"protocol": PROTOCOL_VERSION, "unity_version": "mock", "scene": scene,
                "bounds": [x0, x1, z0, z1, self.ground_y - 1, self.ground_y + top],
                "n_agents": self.n, "width": self.w, "height": self.h, "n_targets": len(self.targets),
                "cameras": self.cams,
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
        images = np.zeros((self.n, self.cams * self.h, self.w), np.uint8)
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
            images[i, :self.h] = self.render(p, self.yaw[i])
            if self.cams > 1:
                images[i, self.h:2 * self.h] = self.render_front(p, self.yaw[i])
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
