"""Replays of recorded 2D runs: an interactive HTML page and MP4 (or GIF) videos.

    python -m arena2d.replay runs2d/<folder>            # rebuild replay.html + videos
    python -m arena2d.replay runs2d/<folder> --no-video # only the HTML page

replay.html is one self-contained file (open it in any browser, works offline):
  * Compare pilots: every pilot side by side at the chosen training stage
  * Learning: one pilot at every recorded stage of its training, side by side
  play / pause, speed, time slider, trail length; explored ground fills in green,
  crashes flash red, live counters under each panel.
Videos: compare.mp4 (all pilots, fully trained) and learning_<pilot>.mp4 for each learned
pilot. MP4 needs ffmpeg (pip install imageio-ffmpeg is enough); otherwise GIFs are written.
"""
from __future__ import annotations

import argparse
import base64
import gzip
import json
import os
import shutil

import numpy as np


def load(out: str) -> dict:
    with gzip.open(os.path.join(out, "records.json.gz"), "rt") as fh:
        return json.load(fh)


# ------------------------------------------------------------------- HTML
HTML = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Drone arena replay</title>
<style>
:root{--bg:#f6f7f8;--ink:#1d2327;--mute:#66707a;--line:#d9dde1}
*{box-sizing:border-box}body{margin:0;font:14px/1.4 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;background:var(--bg);color:var(--ink)}
header{padding:14px 22px 6px}h1{font-size:20px;margin:0 0 2px}header p{margin:0;color:var(--mute)}
.bar{display:flex;flex-wrap:wrap;gap:10px 18px;align-items:center;padding:10px 22px;border-bottom:1px solid var(--line);position:sticky;top:0;background:var(--bg);z-index:2}
.tabs button{border:1px solid var(--line);background:#fff;padding:6px 12px;cursor:pointer;font:inherit}
.tabs button:first-child{border-radius:6px 0 0 6px}.tabs button:last-child{border-radius:0 6px 6px 0;border-left:none}
.tabs button.on{background:var(--ink);color:#fff;border-color:var(--ink)}
select,button.ctl{font:inherit;padding:5px 9px;border:1px solid var(--line);border-radius:6px;background:#fff;cursor:pointer}
button.play{min-width:84px;background:var(--ink);color:#fff;border-color:var(--ink)}
input[type=range]{width:min(420px,40vw)}label{color:var(--mute)}
#grid{display:grid;gap:14px;padding:16px 22px;grid-template-columns:repeat(auto-fill,minmax(300px,1fr))}
.panel{background:#fff;border:1px solid var(--line);border-radius:10px;padding:10px}
.panel h3{margin:0 0 6px;font-size:14px;display:flex;align-items:center;gap:8px}
.dot{width:10px;height:10px;border-radius:50%;display:inline-block}
.panel canvas{width:100%;aspect-ratio:1;display:block;border-radius:6px}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:4px;margin-top:8px;font-variant-numeric:tabular-nums}
.stats div{background:var(--bg);border-radius:6px;padding:4px 6px}.stats b{display:block;font-size:15px}.stats span{font-size:11px;color:var(--mute)}
.final{font-size:11px;color:var(--mute);margin-top:6px}
footer{padding:4px 22px 30px;color:var(--mute)}footer img{max-width:100%;border:1px solid var(--line);border-radius:8px;background:#fff;margin-top:8px}
</style></head><body>
<header><h1>Drone arena: stay alive, cover new ground</h1>
<p id="sub"></p></header>
<div class="bar">
 <div class="tabs"><button id="tCompare" class="on">Compare pilots</button><button id="tLearn">Learning progress</button></div>
 <span id="stageBox"><label>Training stage </label><select id="stage"></select></span>
 <span id="pilotBox" style="display:none"><label>Pilot </label><select id="pilot"></select></span>
 <button class="ctl play" id="play">▶ Play</button>
 <label>Speed</label><select id="speed"><option>1</option><option selected>2</option><option>4</option><option>8</option></select>
 <input type="range" id="time" min="0" value="0"><span id="clock">0.0 s</span>
 <label>Trail</label><select id="trail"><option value="20">2 s</option><option value="60" selected>6 s</option><option value="200">20 s</option><option value="100000">all</option></select>
</div>
<div id="grid"></div>
<footer id="foot"></footer>
<script>
const D = __DATA__;
const M = D.map, meta = D.meta, runs = D.runs, dt = meta.dt;
const [X0, X1, Z0, Z1] = M.bounds, SPAN = Math.max(X1 - X0, Z1 - Z0);
const boxes = []; for (let i = 0; i + 4 < M.boxes.length; i += 5) if (M.boxes[i + 4] > 25) boxes.push(M.boxes.slice(i, i + 5));
const pilots = Object.keys(runs);
const learned = pilots.filter(p => Object.keys(runs[p]).length > 1);
const iters = p => Object.keys(runs[p]).map(Number).sort((a, b) => a - b);
let mode = "compare", playing = false, t = 0, acc = 0, panels = [];
const T = runs[pilots[0]][iters(pilots[0])[0]].pos.length - 1;
document.getElementById("sub").textContent =
  `Unseen evaluation map ${meta.eval_map}. ${meta.n_eval} drones per run, ${(T * dt).toFixed(0)} s, identical starts. ` +
  `Learned pilots trained from scratch with PPO (${meta.iters} iterations). Green = ground explored, dark = towers, red × = crash.`;
const timeEl = document.getElementById("time"); timeEl.max = T;
const stageSel = document.getElementById("stage"), pilotSel = document.getElementById("pilot");
const nStages = Math.max(...pilots.map(p => iters(p).length));
const stageNames = i => i === 0 ? "untrained" : i === nStages - 1 ? "fully trained" : `stage ${i}`;
for (let i = 0; i < nStages; i++) stageSel.add(new Option(stageNames(i), i));
stageSel.value = nStages - 1;
learned.forEach(p => pilotSel.add(new Option(meta.labels[p], p)));
if (learned.includes("fly2")) pilotSel.value = "fly2";

function runFor(p, stageIdx) { const its = iters(p); const it = its[Math.min(stageIdx, its.length - 1)]; return [it, runs[p][it]]; }

function prep(run) {   // per-drone respawn times, crash list sorted by time
  if (run._prep) return run._prep;
  const n = run.pos[0].length, resp = Array.from({length: n}, () => [0]);
  run.respawns.forEach(([tt, i]) => resp[i].push(tt));
  const nz = run.first_covered.length, nx = run.first_covered[0].length;
  const off = document.createElement("canvas"); off.width = nx; off.height = nz;
  return run._prep = {n, resp, nz, nx, off, octx: off.getContext("2d"), img: off.getContext("2d").createImageData(nx, nz), lastT: -1};
}

function build() {
  const grid = document.getElementById("grid"); grid.innerHTML = ""; panels = [];
  let items;
  if (mode === "compare") items = pilots.map(p => { const [it, run] = runFor(p, +stageSel.value);
      return {title: meta.labels[p], color: meta.colors[p], run, note: learned.includes(p) ? `iteration ${it}` : "not trained"}; });
  else { const p = pilotSel.value; items = iters(p).map((it, i) => ({title: `${meta.labels[p]}`, color: meta.colors[p],
      run: runs[p][it], note: i === 0 ? "untrained (iteration 0)" : `after ${it} iterations`})); }
  for (const it of items) {
    const div = document.createElement("div"); div.className = "panel";
    div.innerHTML = `<h3><span class="dot" style="background:${it.color}"></span>${it.title} <span style="color:var(--mute);font-weight:400">· ${it.note}</span></h3>
      <canvas width="600" height="600"></canvas>
      <div class="stats"><div><b class="s1">0 %</b><span>map explored</span></div><div><b class="s2">0</b><span>crashes</span></div><div><b class="s3">0</b><span>longest current life</span></div></div>
      <div class="final"></div>`;
    grid.appendChild(div);
    const m = it.run.metrics;
    div.querySelector(".final").textContent = `Full run: ${m.area_m2_per_min.toFixed(0)} m² new ground/min · ${m.crashes_per_min.toFixed(2)} crashes/min · mean life ${m.mean_life_s.toFixed(0)} s`;
    panels.push({...it, cv: div.querySelector("canvas"), s1: div.querySelector(".s1"), s2: div.querySelector(".s2"), s3: div.querySelector(".s3")});
  }
  draw();
}

const W = 600, px = x => (x - X0) / SPAN * W, pz = z => (Z1 - z) / SPAN * W;
function hexA(c, a) { const n = parseInt(c.slice(1), 16); return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`; }

function draw() {
  const trail = +document.getElementById("trail").value;
  document.getElementById("clock").textContent = (t * dt).toFixed(1) + " s";
  timeEl.value = t;
  for (const P of panels) {
    const run = P.run, pr = prep(run), ctx = P.cv.getContext("2d");
    if (pr.lastT !== t) {   // coverage image
      const d = pr.img.data, fc = run.first_covered;
      for (let k = 0; k < pr.nz; k++) for (let j = 0; j < pr.nx; j++) {
        const v = fc[k][j], o = ((pr.nz - 1 - k) * pr.nx + j) * 4;
        if (v >= 0 && v <= t) { d[o] = 120; d[o + 1] = 200; d[o + 2] = 120; d[o + 3] = 255; }
        else { d[o] = 246; d[o + 1] = 248; d[o + 2] = 246; d[o + 3] = 255; }
      }
      pr.octx.putImageData(pr.img, 0, 0); pr.lastT = t;
    }
    ctx.imageSmoothingEnabled = false;
    ctx.drawImage(pr.off, px(X0), pz(Z1), (X1 - X0) / SPAN * W, (Z1 - Z0) / SPAN * W);
    ctx.fillStyle = "#33383d";
    for (const [bx, bz, sx, sz] of boxes) ctx.fillRect(px(bx - sx / 2), pz(bz + sz / 2), sx / SPAN * W, sz / SPAN * W);
    ctx.strokeStyle = "#9aa3ab"; ctx.lineWidth = 2; ctx.strokeRect(1, 1, W - 2, W - 2);
    let alive = 0;
    for (let i = 0; i < pr.n; i++) {
      let start = 0; for (const r of pr.resp[i]) if (r <= t) start = r;
      alive = Math.max(alive, t - start);
      const t0 = Math.max(start, t - trail);
      ctx.lineWidth = 2.2; ctx.lineCap = "round";
      for (let s = t0 + 1; s <= t; s++) {
        const a = 0.15 + 0.85 * (s - t0) / Math.max(1, t - t0);
        ctx.strokeStyle = hexA(P.color, a); ctx.beginPath();
        ctx.moveTo(px(run.pos[s - 1][i][0]), pz(run.pos[s - 1][i][1])); ctx.lineTo(px(run.pos[s][i][0]), pz(run.pos[s][i][1])); ctx.stroke();
      }
      const [x, z] = run.pos[t][i], h = run.heading[t][i];
      ctx.save(); ctx.translate(px(x), pz(z)); ctx.rotate(h);
      ctx.fillStyle = P.color; ctx.strokeStyle = "#fff"; ctx.lineWidth = 1.5;
      ctx.beginPath(); ctx.moveTo(0, -11); ctx.lineTo(7, 8); ctx.lineTo(0, 4); ctx.lineTo(-7, 8); ctx.closePath(); ctx.fill(); ctx.stroke();
      ctx.restore();
    }
    let nc = 0;
    for (const [ct, , cx, cz] of run.crashes) {
      if (ct > t) continue; nc++;
      const age = t - ct, big = age < 15, s = big ? 14 - age * 0.4 : 6;
      ctx.strokeStyle = big ? "#ff2d2d" : "rgba(214,39,40,0.75)"; ctx.lineWidth = big ? 4 : 2.2;
      ctx.beginPath(); ctx.moveTo(px(cx) - s, pz(cz) - s); ctx.lineTo(px(cx) + s, pz(cz) + s);
      ctx.moveTo(px(cx) + s, pz(cz) - s); ctx.lineTo(px(cx) - s, pz(cz) + s); ctx.stroke();
      if (big) { ctx.beginPath(); ctx.arc(px(cx), pz(cz), 18 + age * 2, 0, 7); ctx.strokeStyle = `rgba(255,45,45,${1 - age / 15})`; ctx.lineWidth = 2; ctx.stroke(); }
    }
    let cov = 0; for (const [ct, f] of run.curve) if (ct <= t * dt + 1e-6) cov = f;
    P.s1.textContent = (100 * cov).toFixed(0) + " %"; P.s2.textContent = nc;
    P.s3.textContent = (alive * dt).toFixed(0) + " s";
  }
}

let last = performance.now();
function tick(now) {
  const el = (now - last) / 1000; last = now;
  if (playing) {
    acc += el * (+document.getElementById("speed").value) / dt;
    const k = Math.floor(acc); if (k > 0) { acc -= k; t = Math.min(T, t + k); draw(); if (t >= T) toggle(false); }
  }
  requestAnimationFrame(tick);
}
function toggle(on) { playing = on ?? !playing; if (playing && t >= T) t = 0; document.getElementById("play").textContent = playing ? "❚❚ Pause" : "▶ Play"; }
document.getElementById("play").onclick = () => toggle();
timeEl.oninput = () => { t = +timeEl.value; draw(); };
document.getElementById("trail").onchange = draw;
stageSel.onchange = build; pilotSel.onchange = build;
document.getElementById("tCompare").onclick = () => { mode = "compare"; tCompare.classList.add("on"); tLearn.classList.remove("on");
  stageBox.style.display = ""; pilotBox.style.display = "none"; build(); };
document.getElementById("tLearn").onclick = () => { if (!learned.length) return; mode = "learn"; tLearn.classList.add("on"); tCompare.classList.remove("on");
  stageBox.style.display = "none"; pilotBox.style.display = ""; build(); };
document.addEventListener("keydown", e => { if (e.code === "Space") { e.preventDefault(); toggle(); } });
if (D.curves) document.getElementById("foot").innerHTML = `Learning curves on the evaluation map:<br><img src="data:image/png;base64,${D.curves}">`;
build(); requestAnimationFrame(tick);
</script></body></html>
"""


def build_html(out: str, data: dict) -> str:
    payload = {"runs": data["runs"], "meta": data["meta"], "map": data["map"]}
    png = os.path.join(out, "learning_curves.png")
    if os.path.exists(png):
        payload["curves"] = base64.b64encode(open(png, "rb").read()).decode()
    path = os.path.join(out, "replay.html")
    with open(path, "w") as fh:
        fh.write(HTML.replace("__DATA__", json.dumps(payload, separators=(",", ":"))))
    return path


# ------------------------------------------------------------------ videos
def _writer(fps: int):
    import matplotlib
    from matplotlib import animation
    exe = None
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        exe = shutil.which("ffmpeg")
    if exe:
        matplotlib.rcParams["animation.ffmpeg_path"] = exe
        return animation.FFMpegWriter(fps=fps, bitrate=3000), ".mp4"
    return animation.PillowWriter(fps=fps), ".gif"


def make_video(path_noext: str, items: list, data: dict, title: str, stride: int = 3, fps: int = 20) -> str:
    """items: [(panel title, colour, run)]. Returns the written file."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import animation
    from matplotlib.patches import Rectangle

    writer, ext = _writer(fps)
    if ext == ".gif":
        stride, fps = stride * 2, max(fps // 2, 8)
        writer, _ = _writer(fps)
    m = data["map"]
    x0, x1, z0, z1 = m["bounds"]
    boxes = np.asarray(m["boxes"]).reshape(-1, 5)
    boxes = boxes[boxes[:, 4] > 25]
    dt = data["meta"]["dt"]
    k = len(items)
    cols = min(k, 3) if k > 4 else k
    rows = int(np.ceil(k / cols))
    fig, axes = plt.subplots(rows, cols, figsize=(4.2 * cols, 4.8 * rows + 0.5), squeeze=False)
    fig.suptitle(title, fontsize=12)
    arts = []
    for ax in axes.ravel()[k:]:
        ax.axis("off")
    for ax, (name, color, run) in zip(axes.ravel(), items):
        first = np.array(run["first_covered"])
        pos = np.array(run["pos"])
        n = pos.shape[1]
        resp = [[0] for _ in range(n)]
        for tt, i in run["respawns"]:
            resp[i].append(tt)
        img = np.ones(first.shape + (3,))
        im = ax.imshow(img, origin="lower", extent=(x0, x1, z0, z1), interpolation="nearest")
        for bx, bz, sx, sz, _ in boxes:
            ax.add_patch(Rectangle((bx - sx / 2, bz - sz / 2), sx, sz, color="#33383d", zorder=3))
        lines = [ax.plot([], [], color=color, lw=1.6, zorder=4)[0] for _ in range(n)]
        dots = ax.scatter(pos[0, :, 0], pos[0, :, 1], s=30, color=color, edgecolor="white", zorder=6)
        crash_sc = ax.scatter([], [], marker="x", s=55, color="#d62728", lw=2.2, zorder=7)
        ax.set_xlim(x0, x1)
        ax.set_ylim(z0, z1)
        ax.set_aspect("equal")
        ax.set_xticks([])
        ax.set_yticks([])
        ttl = ax.set_title(name, fontsize=9)
        arts.append(dict(first=first, pos=pos, resp=resp, im=im, lines=lines, dots=dots, crash=crash_sc, ttl=ttl,
                         name=name, run=run))
    fig.tight_layout(rect=(0, 0, 1, 0.95), h_pad=3.0)
    T = len(items[0][2]["pos"]) - 1
    frames = list(range(0, T + 1, stride))
    green, blank = np.array([0.47, 0.78, 0.47]), np.array([0.965, 0.972, 0.965])

    def update(t):
        out = []
        for a in arts:
            cov = (a["first"] >= 0) & (a["first"] <= t)
            img = np.where(cov[..., None], green, blank)
            a["im"].set_data(img)
            for i, ln in enumerate(a["lines"]):
                start = max(r for r in a["resp"][i] if r <= t)
                s0 = max(start, t - 60)
                ln.set_data(a["pos"][s0:t + 1, i, 0], a["pos"][s0:t + 1, i, 1])
            a["dots"].set_offsets(a["pos"][t])
            cr = [c for c in a["run"]["crashes"] if c[0] <= t]
            a["crash"].set_offsets(np.array([[c[2], c[3]] for c in cr]) if cr else np.zeros((0, 2)))
            explored = 100 * cov.sum() / max((a["first"] != -2).sum(), 1)
            a["ttl"].set_text(f"{a['name']}\n{t * dt:4.0f} s · {explored:3.0f} % explored · {len(cr)} crashes")
            out += [a["im"], a["dots"], a["crash"], a["ttl"], *a["lines"]]
        return out

    anim = animation.FuncAnimation(fig, update, frames=frames, blit=False)
    path = path_noext + ext
    anim.save(path, writer=writer, dpi=100)
    plt.close(fig)
    return path


def build_all(out: str, video: bool = True, log=print) -> None:
    data = load(out)
    html = build_html(out, data)
    log(f"replay page: {html}")
    if not video:
        return
    runs, meta = data["runs"], data["meta"]
    final = lambda p: runs[p][max(runs[p], key=int)]  # noqa: E731
    items = [(meta["labels"][p], meta["colors"][p], final(p)) for p in runs]
    try:
        path = make_video(os.path.join(out, "compare"), items, data, "All pilots, fully trained (unseen map)")
        log(f"video: {path}")
        for p in runs:
            its = sorted(runs[p], key=int)
            if len(its) < 2:
                continue
            items = [(f"{'untrained' if it == '0' else 'after ' + it + ' iterations'}", meta["colors"][p], runs[p][it])
                     for it in its]
            path = make_video(os.path.join(out, f"learning_{p}"), items, data,
                              f"{meta['labels'][p]}: learning from scratch (unseen map)")
            log(f"video: {path}")
    except Exception as e:   # the HTML page is the main deliverable; don't fail the run over a video
        log(f"video export failed ({type(e).__name__}: {e}); the HTML replay is still available")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder")
    ap.add_argument("--no-video", action="store_true")
    a = ap.parse_args(argv)
    build_all(a.folder, video=not a.no_video)


if __name__ == "__main__":
    main()
