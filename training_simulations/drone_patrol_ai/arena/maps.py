"""Procedural obstacle maps, generated in Python and built by Unity (or the mock).

The whole layout travels to Unity inside the bridge's config message, so Unity
and Python always agree on the map and the same seed gives the same arena.

Map = flat textured ground + two kinds of boxes:
  * blocks  (3-10 m tall)  : below patrol height, change the height above ground
  * towers  (28-45 m tall) : taller than the patrol height (15-25 m) -> real obstacles
A launch pad (spawn slots on a 3 m grid) sits in one corner, kept clear.

"train" and "eval" use different seeds: evaluation flies a layout no pilot has seen.
"""
from __future__ import annotations

import math

import numpy as np

ARENAS = {
    "train": dict(seed=1),
    "eval": dict(seed=2),
    # exploration benchmark (arena/explore.py): denser towers, so avoidance matters
    "explore-train": dict(seed=11, n_towers=34, n_blocks=14),
    "explore-eval": dict(seed=12, n_towers=34, n_blocks=14),
}


def make_arena(name: str = "train", seed: int | None = None, size: float = 200.0, n_blocks: int | None = None,
               n_towers: int | None = None, pad_clear: float = 18.0) -> dict:
    preset = ARENAS.get(name, {})
    seed = preset.get("seed", 0) if seed is None else seed
    n_blocks = preset.get("n_blocks", 22) if n_blocks is None else n_blocks
    n_towers = preset.get("n_towers", 18) if n_towers is None else n_towers
    rng = np.random.default_rng(seed)
    h = size / 2
    pad = (-h + 14.0, -h + 14.0)                       # launch pad in the south-west corner
    placed: list[tuple[float, float, float]] = []       # (x, z, radius) for spacing
    boxes: list[tuple[float, float, float, float, float]] = []

    def try_place(sx: float, sz: float, height: float, gap: float) -> bool:
        r = 0.5 * math.hypot(sx, sz)
        for _ in range(200):
            x, z = rng.uniform(-h + r + 2, h - r - 2, 2)
            if math.hypot(x - pad[0], z - pad[1]) < pad_clear + r:
                continue
            if any(math.hypot(x - px, z - pz) < r + pr + gap for px, pz, pr in placed):
                continue
            placed.append((x, z, r))
            boxes.append((x, z, sx, sz, height))
            return True
        return False

    for _ in range(n_towers):
        try_place(*rng.uniform(4, 9, 2), rng.uniform(28, 45), gap=8.0)
    for _ in range(n_blocks):
        try_place(*rng.uniform(8, 22, 2), rng.uniform(3, 10), gap=4.0)

    g = (np.arange(4) - 1.5) * 3.0                       # 16 launch slots, 3 m apart
    slots = [(pad[0] + a, pad[1] + b) for a in g for b in g]
    return {
        "name": f"DroneArena-{name}",
        "seed": int(seed),
        "bounds": [-h, h, -h, h],                       # x (east) min/max, z (north) min/max
        "ground_y": 0.0,
        "boxes": [round(float(v), 3) for b in boxes for v in b],   # flat: x, z, size_x, size_z, height
        "spawn_slots": [float(v) for s in slots for v in s],       # flat: x, z
        "texture_seed": int(seed),
    }


def summary(arena: dict) -> str:
    b = np.asarray(arena["boxes"]).reshape(-1, 5)
    towers = int((b[:, 4] > 25).sum())
    return f"{arena['name']}: {len(b) - towers} blocks, {towers} towers (taller than patrol height)"
