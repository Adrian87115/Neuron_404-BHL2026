"""Generates the user-view-only textures for the Musca Unity project.

Facades keep the original layout (4x4 windows per tile, 128 px cells at 512 -> 256 px
cells at 1024) so they drop onto the model's existing UVs.
Usage: python3 -I gen_textures.py <out_dir> <original_textures_dir>
"""
import os, sys, math
import numpy as np
from PIL import Image, ImageFilter, ImageDraw

OUT = sys.argv[1]
ORIG = sys.argv[2]
os.makedirs(OUT, exist_ok=True)
rng = np.random.default_rng(1234)


# ------------------------------------------------------------------ helpers
def blur_wrap(a, r):
    """Gaussian blur (sigma r px) with wrap-around via FFT, keeps textures tileable."""
    a = np.asarray(a, np.float32)
    if r <= 0:
        return a
    h, w = a.shape
    fy = np.fft.fftfreq(h)[:, None]
    fx = np.fft.rfftfreq(w)[None, :]
    k = np.exp(-2 * (math.pi * r) ** 2 * (fx * fx + fy * fy))
    return np.fft.irfft2(np.fft.rfft2(a) * k, s=(h, w)).astype(np.float32)


def blur(a, r):
    return blur_wrap(a, r)


def noise(h, w, r, seed=None):
    g = np.random.default_rng(seed) if seed is not None else rng
    n = blur_wrap(g.standard_normal((h, w)), r)
    n -= n.mean()
    s = n.std()
    return n / (s if s > 0 else 1)


def fbm(h, w, radii, weights, seed=0):
    out = np.zeros((h, w), np.float32)
    for i, (r, wt) in enumerate(zip(radii, weights)):
        out += wt * noise(h, w, r, seed + i)
    return out / sum(weights)


def save_rgb(path, rgb, alpha=None):
    rgb = np.clip(rgb, 0, 255).astype(np.uint8)
    if alpha is not None:
        a = np.clip(alpha, 0, 255).astype(np.uint8)
        Image.fromarray(np.dstack([rgb, a]), "RGBA").save(path, optimize=True)
    else:
        Image.fromarray(rgb, "RGB").save(path, optimize=True)
    print("wrote", path)


def normal_from_height(h, strength):
    """Tangent-space normal map (OpenGL convention: +G = up in the image = +v)."""
    dx = (np.roll(h, -1, 1) - np.roll(h, 1, 1)) * 0.5
    dy = (np.roll(h, 1, 0) - np.roll(h, -1, 0)) * 0.5     # image rows grow downwards, v grows upwards
    nx, ny, nz = -dx * strength, -dy * strength, np.ones_like(h)
    l = np.sqrt(nx * nx + ny * ny + nz * nz)
    n = np.dstack([nx / l, ny / l, nz / l])
    return (n * 0.5 + 0.5) * 255


def rect(a, x0, y0, x1, y1, val):
    a[y0:y1, x0:x1] = val


# ------------------------------------------------------------------ facades
S = 1024
CELL = 256


def facade(kind, wall_rgb):
    h = np.full((S, S), 0.5, np.float32)                    # height
    smooth = np.full((S, S), 0.10, np.float32)              # smoothness (alpha)
    yy, xx = np.mgrid[0:S, 0:S]

    if kind == "brick":
        bh, bw, mort = 16, 64, 3
        row = yy // bh
        off = (row % 2) * (bw // 2)
        bx = ((xx + off) % S) // bw
        brick_id = row * 97 + bx * 31
        g = np.random.default_rng(7)
        tint = g.normal(1.0, 0.09, size=(S // bh + 1) * 97 + S // bw * 31 + 200)
        dark = g.random(tint.shape) < 0.08
        tint[dark] *= 0.72
        t = tint[brick_id]
        col = np.dstack([wall_rgb[0] * t, wall_rgb[1] * t, wall_rgb[2] * t])
        col *= (1 + 0.06 * fbm(S, S, [1, 3], [1, 0.6], 11))[..., None]
        in_mortar = ((yy % bh) < mort) | (((xx + off) % bw) < mort)
        mortar = np.array([176, 166, 152], np.float32) * (1 + 0.05 * noise(S, S, 1, 3))[..., None]
        col = np.where(in_mortar[..., None], mortar, col)
        h = np.where(in_mortar, 0.42, 0.5 + 0.02 * noise(S, S, 1, 5)).astype(np.float32)
        smooth[:] = np.where(in_mortar, 0.05, 0.14)
        trim = np.array([226, 218, 202], np.float32)          # plaster trim on a brick house
    else:
        base = np.array(wall_rgb, np.float32)
        n = 0.03 * noise(S, S, 0.8, 21) + 0.018 * noise(S, S, 6, 22) + 0.018 * noise(S, S, 40, 23)
        col = base[None, None, :] * (1 + n)[..., None]
        h = (0.5 + 0.012 * noise(S, S, 0.8, 24)).astype(np.float32)
        trim = np.minimum(base * 1.06 + 8, 250)

    col = col.astype(np.float32)
    ao = np.ones((S, S), np.float32)                          # baked occlusion / grime multiplier
    g = np.random.default_rng({"grey": 1, "cream": 2, "brick": 3}[kind])

    for fr in range(4):
        y0 = fr * CELL
        # cornice band between floors (bottom of each floor cell)
        cb0, cb1 = y0 + 236, y0 + 250
        col[cb0:cb1] = trim
        h[cb0:cb1] = 0.72
        smooth[cb0:cb1] = 0.12
        col[cb0:cb0 + 3] = np.minimum(trim * 1.08, 255)       # lit top edge
        rows = np.arange(cb1, cb1 + 10) % S                    # shadow under the ledge (wraps to the top)
        ao[rows] *= np.linspace(0.72, 1.0, 10)[:, None]
        for c in range(4):
            x0 = c * CELL
            fx0, fx1, fy0, fy1 = x0 + 60, x0 + 196, y0 + 36, y0 + 204
            # plaster surround on brick
            if kind == "brick":
                col[fy0 - 10:fy1, fx0 - 10:fx1 + 10] = trim
                h[fy0 - 10:fy1, fx0 - 10:fx1 + 10] = 0.56
                col[fy0 - 22:fy0 - 10, fx0 - 14:fx1 + 14] = trim * 0.97   # lintel
                h[fy0 - 22:fy0 - 10, fx0 - 14:fx1 + 14] = 0.6
            # frame
            frame = np.array([236, 236, 232], np.float32)
            col[fy0:fy1, fx0:fx1] = frame
            h[fy0:fy1, fx0:fx1] = 0.40
            smooth[fy0:fy1, fx0:fx1] = 0.35
            ao[fy0:fy0 + 5, fx0:fx1] *= np.linspace(0.7, 1.0, 5)[:, None]   # reveal shadow on the frame
            ao[fy0:fy1, fx0:fx0 + 4] *= np.linspace(0.8, 1.0, 4)[None, :]
            # glass panes: transom + two casements
            panes = [(x0 + 68, y0 + 44, x0 + 188, y0 + 88),
                     (x0 + 68, y0 + 100, x0 + 122, y0 + 196),
                     (x0 + 134, y0 + 100, x0 + 188, y0 + 196)]
            style = g.random()
            for (gx0, gy0, gx1, gy1) in panes:
                ph, pw = gy1 - gy0, gx1 - gx0
                v = np.linspace(0, 1, ph)[:, None]
                u = np.linspace(0, 1, pw)[None, :]
                top = np.array([128, 150, 172], np.float32)
                bot = np.array([40, 48, 62], np.float32)
                glass = (top * (1 - v[..., None]) + bot * v[..., None]) * np.ones((1, pw, 1), np.float32)
                streak = np.exp(-((u - v * 0.7 - 0.15) ** 2) / 0.004)  # sky-reflection streak
                glass += (streak * 60)[..., None]
                glass *= 0.85 + 0.3 * g.random()
                if style < 0.25 and gy0 > y0 + 90:              # curtains
                    cw = int(pw * 0.32)
                    ccol = np.array(g.choice([[200, 190, 170], [170, 60, 50], [210, 210, 205], [120, 140, 110]]), np.float32)
                    glass[:, :cw] = ccol * (0.8 + 0.1 * np.sin(np.arange(cw) / 2.0))[None, :, None]
                    glass[:, pw - cw:] = ccol * (0.8 + 0.1 * np.sin(np.arange(cw) / 2.0))[None, :, None]
                elif style < 0.40 and gy0 > y0 + 90:            # half-closed blind
                    bl = int(ph * g.uniform(0.25, 0.6))
                    slats = 0.85 + 0.15 * (np.arange(bl) % 6 < 4)
                    glass[:bl] = np.array([214, 208, 196], np.float32) * slats[:, None, None]
                elif style > 0.93:                               # warm lit room
                    glass = glass * 0.4 + np.array([230, 190, 120], np.float32) * 0.6
                col[gy0:gy1, gx0:gx1] = glass
                h[gy0:gy1, gx0:gx1] = 0.30
                smooth[gy0:gy1, gx0:gx1] = 0.92
                ao[gy0:gy0 + 6, gx0:gx1] *= np.linspace(0.6, 1.0, 6)[:, None]   # frame shadow on glass
            # sill
            sx0, sx1, sy0, sy1 = x0 + 52, x0 + 204, y0 + 204, y0 + 214
            col[sy0:sy1, sx0:sx1] = np.array([210, 210, 206], np.float32)
            col[sy0:sy0 + 2, sx0:sx1] = 245
            h[sy0:sy1, sx0:sx1] = 0.75
            smooth[sy0:sy1, sx0:sx1] = 0.3
            ao[sy1:sy1 + 8, sx0:sx1] *= np.linspace(0.62, 1.0, 8)[:, None]
            # rain streaks under the sill
            for _ in range(int(g.integers(3, 8))):
                sx = int(g.integers(sx0 + 6, sx1 - 6))
                ln = int(g.integers(14, 34))
                wd = int(g.integers(2, 6))
                fade = np.linspace(0.9, 1.0, ln)[:, None]
                ao[sy1:sy1 + ln, sx:sx + wd] *= fade

    # large-scale grime: darker towards the bottom of each floor cell + blotches
    grime = 1 - 0.03 * np.clip(noise(S, S, 25, 99), -1.5, 2.0)
    col *= (ao * grime)[..., None]
    nrm = normal_from_height(blur_wrap(h, 1.2), 9.0)
    return col, smooth * 255, nrm


walls = {"grey": (196, 198, 200), "cream": (232, 220, 192), "brick": (154, 81, 59)}
for k, rgb in walls.items():
    c, s, n = facade(k, rgb)
    save_rgb(os.path.join(OUT, f"facade_{k}_hq.png"), c, s)
    save_rgb(os.path.join(OUT, f"facade_{k}_hq_n.png"), n)


# ------------------------------------------------------------------ roof (flat bitumen roll roofing)
def roof():
    yy, xx = np.mgrid[0:S, 0:S]
    base = np.array([96, 94, 92], np.float32)
    gran = 0.10 * noise(S, S, 0.6, 31) + 0.06 * noise(S, S, 2, 32)
    patch = 0.10 * noise(S, S, 60, 33) + 0.05 * noise(S, S, 18, 34)
    col = base[None, None] * (1 + gran + patch)[..., None]
    h = 0.5 + 0.05 * noise(S, S, 0.6, 35)
    # roll seams every 128 px with a lap highlight and shadow
    seam = (yy % 128)
    lap = seam < 3
    col[lap] *= 1.18
    col[(seam >= 3) & (seam < 7)] *= 0.8
    h = np.where(seam < 3, 0.62, h)
    # dusty light areas and water stains
    stain = np.clip(noise(S, S, 45, 36), 0.6, 3) - 0.6
    col *= (1 - 0.18 * stain)[..., None]
    dust = np.clip(noise(S, S, 30, 37), 0.9, 3) - 0.9
    col = col + (dust * 25)[..., None]
    # sparse moss
    moss = (np.clip(noise(S, S, 8, 38), 1.9, 4) - 1.9)
    col = col * (1 - moss[..., None] * 0.5) + moss[..., None] * np.array([70, 85, 40]) * 0.5
    sm = np.full((S, S), 18.0)
    nrm = normal_from_height(blur_wrap(h.astype(np.float32), 0.8), 6.0)
    return col, sm, nrm


c, s, n = roof()
save_rgb(os.path.join(OUT, "roof_hq.png"), c, s)
save_rgb(os.path.join(OUT, "roof_hq_n.png"), n)


# ------------------------------------------------------------------ ground detail (x2 detail map: 128 = neutral)
D = 512
d = 0.10 * noise(D, D, 0.7, 41) + 0.07 * noise(D, D, 3, 42) + 0.06 * noise(D, D, 14, 43)
spk = np.random.default_rng(44).random((D, D)) < 0.01
d = d + spk * 0.12
v = 128 * (1 + np.clip(d, -0.45, 0.45))
save_rgb(os.path.join(OUT, "ground_detail.png"), np.dstack([v, v, v]))


# ------------------------------------------------------------------ trees (cone foliage, lightly textured)
# Mapped around the cone: u = angle (2 repeats, wraps left/right), v = 0 at the base .. 1 at the tip.
def foliage():
    N = 512
    g = np.random.default_rng(81)
    hgt = np.zeros((N, N), np.float32)
    clump_id = np.zeros((N, N), np.float32)
    yy, xx = np.mgrid[0:N, 0:N]
    for i in range(420):
        cx, cy = g.random() * N, g.random() * N
        r = g.uniform(18, 42) * (0.75 + 0.5 * cy / N)          # bigger clumps near the base
        y0, y1 = int(max(cy - r, 0)), int(min(cy + r + 1, N))
        xs = (np.arange(int(cx - r), int(cx + r) + 1)) % N       # wrap in u
        sub_y = yy[y0:y1, :][:, xs] - cy
        sub_x = (np.arange(int(cx - r), int(cx + r) + 1) - cx)[None, :].repeat(y1 - y0, 0)
        d2 = (sub_x ** 2 + (sub_y * 1.25) ** 2) / (r * r)       # a bit flattened: drooping layers
        dome = np.sqrt(np.clip(1 - d2, 0, 1)) * r / 40
        cur = hgt[y0:y1][:, xs]
        upd = dome > cur
        cur = np.where(upd, dome, cur)
        ids = clump_id[y0:y1][:, xs]
        ids = np.where(upd, g.random(), ids)
        hgt[y0:y1, xs] = cur
        clump_id[y0:y1, xs] = ids
    leaf = 0.5 * noise(N, N, 0.7, 82) + 0.3 * noise(N, N, 2.0, 83)
    hgt = hgt + 0.035 * leaf
    nrm = normal_from_height(blur_wrap(hgt, 0.8), 14.0)
    up = (nrm[..., 1] / 255 - 0.5) * 2                         # how much a clump faces up (+v)
    base = np.array([74, 104, 50], np.float32)
    tint = 1 + 0.10 * (clump_id - 0.5)                         # clump to clump variation
    hue = np.dstack([1 + 0.06 * (clump_id - 0.5), np.ones_like(clump_id), 1 - 0.08 * (clump_id - 0.5)])
    shade = 0.78 + 0.35 * np.clip(up, -1, 1) + 0.18 * np.clip(hgt * 40 / 42, 0, 1)
    gaps = np.clip(hgt * 6, 0, 1)                              # dark gaps between clumps
    v = 1 - yy / (N - 1)                                       # 0 at the base, 1 at the tip
    grad = 0.72 + 0.38 * v
    col = base[None, None] * hue * (tint * shade * (0.55 + 0.45 * gaps) * grad * (1 + 0.08 * leaf))[..., None]
    smooth = np.full((N, N), 22.0) + 18 * np.clip(up, 0, 1)
    return col, smooth, nrm


c, s, n = foliage()
save_rgb(os.path.join(OUT, "tree_foliage.png"), c, s)
save_rgb(os.path.join(OUT, "tree_foliage_n.png"), n)


# ------------------------------------------------------------------ road (asphalt, world-tiled)
def asphalt():
    N = 512
    g = np.random.default_rng(91)
    grain = 0.55 * noise(N, N, 0.6, 92) + 0.25 * noise(N, N, 1.5, 93)
    stones = (g.random((N, N)) < 0.02).astype(np.float32)
    stones = blur_wrap(stones, 0.7) * 6
    patch = noise(N, N, 70, 94)
    worn = noise(N, N, 25, 95)
    base = np.array([72, 72, 75], np.float32)
    k = 1 + 0.07 * grain + 0.10 * np.clip(stones, 0, 1) - 0.09 * np.clip(patch - 0.6, 0, 2) + 0.05 * np.clip(worn, -1, 1)
    col = base[None, None] * k[..., None]
    # a few thin tar-sealed cracks
    img = Image.new("L", (N, N), 0)
    dr = ImageDraw.Draw(img)
    for i in range(7):
        x, y = g.random() * N, g.random() * N
        a = g.random() * 6.283
        pts = [(x, y)]
        for j in range(14):
            a += g.normal(0, 0.5)
            x, y = x + 9 * math.cos(a), y + 9 * math.sin(a)
            pts.append((x, y))
        for dx in (-N, 0, N):
            for dy in (-N, 0, N):
                dr.line([(p[0] + dx, p[1] + dy) for p in pts], fill=255, width=2)
    crack = blur_wrap(np.asarray(img, np.float32) / 255, 0.6)
    col *= (1 - 0.22 * crack)[..., None]
    hgt = 0.04 * grain + 0.06 * np.clip(stones, 0, 1) - 0.05 * crack
    nrm = normal_from_height(blur_wrap(hgt, 0.6), 10.0)
    smooth = np.clip(40 + 25 * np.clip(-patch, 0, 2) - 20 * crack, 0, 255)
    return col, smooth, nrm


c, s, n = asphalt()
save_rgb(os.path.join(OUT, "road_hq.png"), c, s)
save_rgb(os.path.join(OUT, "road_hq_n.png"), n)


# ------------------------------------------------------------------ FX
def radial(n, cx=0.5, cy=0.5):
    yy, xx = np.mgrid[0:n, 0:n] / (n - 1)
    return np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)


def smoothstep(e0, e1, x):
    t = np.clip((x - e0) / (e1 - e0), 0, 1)
    return t * t * (3 - 2 * t)


# smoke: 2x2 flipbook of soft puffs, shading baked (lighter on top)
F = 128
sheet = np.zeros((2 * F, 2 * F, 4), np.float32)
for i in range(4):
    g = np.random.default_rng(50 + i)
    r = radial(F)
    yy, xx = np.mgrid[0:F, 0:F] / (F - 1)
    blob = np.zeros((F, F), np.float32)
    for _ in range(7):                                       # a few overlapping lobes
        cx, cy, rr = g.uniform(0.32, 0.68), g.uniform(0.32, 0.68), g.uniform(0.16, 0.27)
        blob = np.maximum(blob, 1 - smoothstep(rr * 0.35, rr, np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)))
    nz = blur(g.standard_normal((F, F)), 3)
    nz = (nz - nz.min()) / (nz.max() - nz.min())
    a = np.clip(blob * (0.55 + 0.6 * nz) - 0.08, 0, 1) * (1 - smoothstep(0.38, 0.5, r))
    a = blur(a, 1.5)
    shade = 0.62 + 0.38 * (1 - yy)                           # top lit
    shade = shade * (0.85 + 0.15 * nz)
    rgb = np.dstack([shade] * 3) * 255
    oy, ox = (i // 2) * F, (i % 2) * F
    sheet[oy:oy + F, ox:ox + F, :3] = rgb
    sheet[oy:oy + F, ox:ox + F, 3] = a * 255
save_rgb(os.path.join(OUT, "fx_smoke.png"), sheet[..., :3], sheet[..., 3])

# fire: 2x2 flipbook of flame tongues (additive: rgb * a)
sheet = np.zeros((2 * F, 2 * F, 4), np.float32)
for i in range(4):
    g = np.random.default_rng(60 + i)
    yy, xx = np.mgrid[0:F, 0:F] / (F - 1)
    up = 1 - yy                                              # 0 bottom .. 1 top
    wob = 0.06 * np.sin(up * g.uniform(6, 10) + g.uniform(0, 6)) * up
    width = 0.24 * (1 - up) ** 0.6 * (0.6 + 0.4 * (1 - up)) + 0.02
    dx = np.abs(xx - 0.5 - wob)
    shape = 1 - smoothstep(width * 0.4, width, dx)
    shape *= smoothstep(0.0, 0.12, yy) * (1 - smoothstep(0.86, 1.0, yy))
    nz = blur(g.standard_normal((F, F)), 2.5)
    nz = (nz - nz.min()) / (nz.max() - nz.min())
    a = np.clip(shape * (0.7 + 0.5 * nz), 0, 1)
    a = blur(a, 1.2)
    heat = np.clip(a * 1.4 - up * 0.35, 0, 1)
    r_ = 255 * np.ones_like(heat)
    g_ = 255 * np.clip(0.18 + heat * 0.72, 0, 1)
    b_ = 255 * np.clip(heat - 0.7, 0, 1) * 1.2
    oy, ox = (i // 2) * F, (i % 2) * F
    sheet[oy:oy + F, ox:ox + F, 0] = r_
    sheet[oy:oy + F, ox:ox + F, 1] = g_
    sheet[oy:oy + F, ox:ox + F, 2] = b_
    sheet[oy:oy + F, ox:ox + F, 3] = a * 255
save_rgb(os.path.join(OUT, "fx_fire.png"), sheet[..., :3], sheet[..., 3])

# spark / ember
r = radial(64)
a = np.clip(1 - r / 0.5, 0, 1) ** 2.2
save_rgb(os.path.join(OUT, "fx_spark.png"), np.dstack([np.full_like(a, 255)] * 3), a * 255)

# decals for multiply blending: rgb = tint, alpha = coverage (white where alpha 0)
N = 256
g = np.random.default_rng(70)
r = radial(N)
edge = noise(N, N, 6, 71) * 0.06 + noise(N, N, 2, 72) * 0.02
cov = 1 - smoothstep(0.22, 0.48, r + edge)
soot = np.clip(cov * (0.85 + 0.25 * noise(N, N, 4, 73)), 0, 1)
rgb = np.dstack([np.full_like(cov, 22), np.full_like(cov, 19), np.full_like(cov, 17)])
save_rgb(os.path.join(OUT, "fx_scorch.png"), rgb, soot * 235)

cov = 1 - smoothstep(0.18, 0.36, r + noise(N, N, 10, 74) * 0.08 + noise(N, N, 3, 75) * 0.02)
rgb = np.dstack([np.full_like(cov, 14), np.full_like(cov, 12), np.full_like(cov, 11)])
save_rgb(os.path.join(OUT, "fx_oil.png"), rgb, cov * 215)

# skid marks: two tyre tracks along v, fading at both ends
yy, xx = np.mgrid[0:N, 0:N] / (N - 1)
track = np.zeros((N, N), np.float32)
for cx in (0.27, 0.73):
    track = np.maximum(track, 1 - smoothstep(0.05, 0.09, np.abs(xx - cx)))
tread = 0.75 + 0.25 * np.sin(yy * N * 0.9)
fade = smoothstep(0.0, 0.25, yy) * (1 - smoothstep(0.85, 1.0, yy))
cov = track * tread * fade * (0.6 + 0.4 * np.clip(noise(N, N, 5, 76) * 0.5 + 0.5, 0, 1))
rgb = np.dstack([np.full_like(cov, 25)] * 3)
save_rgb(os.path.join(OUT, "fx_skid.png"), rgb, cov * 200)

# broken glass: angular little shards (alpha blended, unlit)
img = Image.new("RGBA", (N, N), (0, 0, 0, 0))
dr = ImageDraw.Draw(img)
for _ in range(160):
    rr = abs(g.normal(0, 0.2))
    if rr > 0.46:
        continue
    ang = g.uniform(0, 2 * math.pi)
    cx, cy = 0.5 + rr * math.cos(ang), 0.5 + rr * math.sin(ang)
    s = g.uniform(1.2, 4.5) * (1.2 - rr)
    pts = [((cx * N + s * math.cos(t) * g.uniform(0.5, 1.4)), (cy * N + s * math.sin(t) * g.uniform(0.5, 1.4)))
           for t in sorted(g.uniform(0, 2 * math.pi, 3))]
    v = int(g.uniform(190, 255))
    dr.polygon(pts, fill=(v, v, min(255, v + 12), int(g.uniform(150, 240))))
img.save(os.path.join(OUT, "fx_glass.png"))
print("wrote", os.path.join(OUT, "fx_glass.png"))
