"""output/map.html: a self-contained Leaflet map that works from file:// with no server and no internet."""

from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from urllib.parse import quote

from . import config as C
from .config import Config, now_iso
from .db import rows
from .i18n import STRINGS, lang, type_label
from .incidents import list_incidents


def rel_url(target: Path, start: Path = C.OUTPUT_DIR) -> str:
    """Relative URL from `start` to `target` (works for file:// pages)."""
    return quote(Path(os.path.relpath(target, start)).as_posix())


def write_atomic(target: Path, text: str) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)   # survives output/ being deleted while running
    tmp = target.with_name(f".{target.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)


def latest_drone_positions(conn: sqlite3.Connection) -> list[dict]:
    return rows(conn, (
        "SELECT t.drone_id, t.ts, t.lat, t.lon, t.battery, t.state FROM telemetry t"
        " JOIN (SELECT drone_id, MAX(id) AS mid FROM telemetry GROUP BY drone_id) m ON t.id = m.mid"
        " ORDER BY t.drone_id"
    ))


def map_data(conn: sqlite3.Connection, cfg: Config, focus: list[dict] | None = None) -> dict:
    incidents = []
    for i in list_incidents(conn):
        incidents.append({
            "id": i["id"], "type": i["type"], "type_label": type_label(i["type"]), "severity": i["severity"],
            "people": i["visible_people"], "description": i["description"], "confidence": i["confidence"],
            "needs_review": bool(i["needs_review"]), "lat": i["lat"], "lon": i["lon"], "time": i["last_seen"],
            "first_seen": i["first_seen"], "drone": i["drone_id"], "photos": i["photo_count"],
            "photo": quote(i["photo_path"]) if i["photo_path"] else None,
            "thumb": quote(i["photo_thumb"] or i["photo_path"]) if i["photo_path"] else None,
        })
    bg = C.path(cfg.background_image)
    return {
        "updated": now_iso(),
        "area": cfg.area.model_dump(),
        "base": {"lat": cfg.base_lat, "lon": cfg.base_lon},
        "background": rel_url(bg) if bg.is_file() else None,
        "drones": latest_drone_positions(conn),
        "focus": focus or [],
        "incidents": incidents,
        "t": {k[4:]: v for k, v in STRINGS[lang()].items() if k.startswith("map.")}
             | {"state_" + k[6:]: v for k, v in STRINGS[lang()].items() if k.startswith("state.")},
    }


def generate_map(conn: sqlite3.Connection, cfg: Config, focus: list[dict] | None = None) -> Path:
    """focus: drone patrol areas, [{drone, label, lat_min, lat_max, lon_min, lon_max}]."""
    data = json.dumps(map_data(conn, cfg, focus), ensure_ascii=False).replace("</", "<\\/")
    leaflet = rel_url(C.LEAFLET_DIR)
    html = (TEMPLATE.replace("__LEAFLET__", leaflet).replace("__DATA__", data)
            .replace("__LANG__", lang()).replace("__TITLE__", STRINGS[lang()]["map.title"]))
    write_atomic(C.MAP_PATH, html)
    return C.MAP_PATH


TEMPLATE = """<!DOCTYPE html>
<html lang="__LANG__">
<head>
<meta charset="utf-8">
<meta http-equiv="refresh" content="5">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<link rel="stylesheet" href="__LEAFLET__/leaflet.css">
<script src="__LEAFLET__/leaflet.js"></script>
<style>
  html, body { margin: 0; height: 100%; font-family: system-ui, sans-serif; }
  #map { position: absolute; inset: 0; background: #f4f4f0; }
  .panel { position: absolute; z-index: 1000; background: rgba(255,255,255,.93); padding: 8px 12px;
           border-radius: 6px; box-shadow: 0 1px 4px rgba(0,0,0,.3); font-size: 13px; }
  #legend { bottom: 16px; left: 12px; }
  #header { top: 10px; left: 56px; }
  #header b { font-size: 15px; }
  .dot { display: inline-block; width: 12px; height: 12px; border-radius: 50%; margin-right: 6px;
         vertical-align: middle; border: 2px solid #333; }
  .dashed { border-style: dashed; background: #fff; }
  .drone-label, .base-label { width: max-content; }
  .drone-label { background: #1d3557; color: #fff; padding: 2px 6px; border-radius: 10px; font-size: 11px;
                 white-space: nowrap; border: 2px solid #fff; box-shadow: 0 0 3px rgba(0,0,0,.5); }
  .base-label { background: #6a0dad; color: #fff; padding: 3px 7px; border-radius: 4px; font-size: 12px;
                font-weight: bold; white-space: nowrap; }
  .popup img { max-width: 260px; max-height: 200px; display: block; margin-bottom: 6px; border-radius: 4px; }
  .popup table { border-collapse: collapse; font-size: 12px; }
  .popup td { padding: 1px 6px 1px 0; vertical-align: top; }
  .popup td:first-child { color: #555; white-space: nowrap; }
  .review { color: #b00; font-weight: bold; }
</style>
</head>
<body>
<div id="map"></div>
<div id="header" class="panel"><b id="title"></b><br><span id="updated"></span></div>
<div id="legend" class="panel"></div>
<script>
const D = __DATA__;
const T = D.t;
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;","\\"":"&quot;","'":"&#39;"}[c]));
const color = s => s >= 4 ? "#d62828" : s >= 2 ? "#f77f00" : "#2a9d48";
const fmtTime = iso => iso ? new Date(iso).toLocaleString() : "";

const a = D.area;
const bounds = L.latLngBounds([a.lat_min, a.lon_min], [a.lat_max, a.lon_max]);
const map = L.map("map", { zoomSnap: 0.25 });
const saved = JSON.parse(sessionStorage.getItem("dronet-view") || "null");
if (saved) map.setView(saved.c, saved.z); else map.fitBounds(bounds.pad(0.05));
map.on("moveend", () => sessionStorage.setItem("dronet-view",
  JSON.stringify({ c: map.getCenter(), z: map.getZoom() })));

if (D.background) {
  L.imageOverlay(D.background, bounds).addTo(map);
} else {
  const step = 0.005;
  for (let lat = Math.ceil(a.lat_min / step) * step; lat <= a.lat_max; lat += step)
    L.polyline([[lat, a.lon_min], [lat, a.lon_max]], { color: "#bbb", weight: 1, interactive: false }).addTo(map);
  for (let lon = Math.ceil(a.lon_min / step) * step; lon <= a.lon_max; lon += step)
    L.polyline([[a.lat_min, lon], [a.lat_max, lon]], { color: "#bbb", weight: 1, interactive: false }).addTo(map);
}
L.rectangle(bounds, { color: "#555", weight: 2, fill: false, interactive: false }).addTo(map);

L.marker([D.base.lat, D.base.lon], { icon: L.divIcon({ className: "", iconSize: null, html:
  `<div class="base-label">&#9873; ${esc(T.base)}</div>`, iconAnchor: [20, 12] }) }).addTo(map);

for (const f of D.focus) {
  L.rectangle([[f.lat_min, f.lon_min], [f.lat_max, f.lon_max]], { color: "#1d3557", weight: 2,
    dashArray: "6 6", fillOpacity: 0.05 }).bindTooltip(`${esc(f.drone)}: ${esc(f.label)}`).addTo(map);
}

for (const d of D.drones) {
  const st = T["state_" + d.state] || d.state;
  L.marker([d.lat, d.lon], { icon: L.divIcon({ className: "", iconSize: null, iconAnchor: [30, 10], html:
    `<div class="drone-label">&#9992; ${esc(d.drone_id)} ${Math.round(d.battery)}%</div>` }) })
    .bindTooltip(`${esc(d.drone_id)}: ${esc(st)}<br>${d.lat.toFixed(5)}, ${d.lon.toFixed(5)}<br>${fmtTime(d.ts)}`)
    .addTo(map);
}

for (const i of D.incidents) {
  const img = i.photo ? `<a href="${i.photo}" target="_blank"><img src="${i.thumb}" alt=""></a>` : "";
  const html = `<div class="popup">${img}
    ${i.needs_review ? `<div class="review">${esc(T.needs_review)}</div>` : ""}
    <table>
      <tr><td>#</td><td>${i.id}</td></tr>
      <tr><td>${esc(T.type)}</td><td><b>${esc(i.type_label)}</b></td></tr>
      <tr><td>${esc(T.severity)}</td><td>${i.severity}/5</td></tr>
      <tr><td>${esc(T.people)}</td><td>${i.people}</td></tr>
      <tr><td>${esc(T.description)}</td><td>${esc(i.description)}</td></tr>
      <tr><td>${esc(T.confidence)}</td><td>${Math.round(i.confidence * 100)}%</td></tr>
      <tr><td>${esc(T.position)}</td><td>${i.lat.toFixed(5)}, ${i.lon.toFixed(5)}</td></tr>
      <tr><td>${esc(T.time)}</td><td>${fmtTime(i.time)}</td></tr>
      <tr><td>${esc(T.drone_id)}</td><td>${esc(i.drone)}</td></tr>
      <tr><td>${esc(T.photos)}</td><td>${i.photos}</td></tr>
    </table></div>`;
  L.circleMarker([i.lat, i.lon], {
    radius: 8 + i.severity * 2, color: "#222", weight: 2, dashArray: i.needs_review ? "4 4" : null,
    fillColor: color(i.severity), fillOpacity: 0.8,
  }).bindPopup(html, { maxWidth: 300 }).bindTooltip(`#${i.id} ${esc(i.type_label)} (${i.severity}/5)`).addTo(map);
}

document.getElementById("title").textContent = `${T.title} · ${T.incidents}: ${D.incidents.length}`;
document.getElementById("updated").textContent = `${T.updated}: ${fmtTime(D.updated)}`;
document.getElementById("legend").innerHTML = `<b>${esc(T.legend)}</b><br>
  <span class="dot" style="background:#2a9d48"></span>${esc(T.sev_low)}<br>
  <span class="dot" style="background:#f77f00"></span>${esc(T.sev_mid)}<br>
  <span class="dot" style="background:#d62828"></span>${esc(T.sev_high)}<br>
  <span class="dot dashed"></span>${esc(T.review)}<br>
  <span class="dot" style="border-radius:0;border:2px dashed #1d3557;background:#eef"></span>${esc(T.focus_area)}<br>
  <span class="drone-label">&#9992; ${esc(T.drone)}</span> &nbsp; <span class="base-label">&#9873; ${esc(T.base)}</span>`;
</script>
</body>
</html>
"""
