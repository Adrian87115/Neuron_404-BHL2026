"""Cut a piece of OpenStreetMap out for the dashboard's offline basemap.

    python3 -I scripts/osm_basemap.py fetch <cache_dir> [--bbox S,W,N,E]   # Overpass, in 3x3 tiles (cached)
    python3 -I scripts/osm_basemap.py build <cache_dir> [out.json]           # -> public/basemap/osm.json

The default box is the Warszawa Unity scene (map2model-52-221-20-986: 52.2038-52.2379 N, 20.9553-21.0165 E,
see AgentBackend/config.toml [georef.Warszawa]) plus about 300 m on every side.

Output (read by src/map/osmBasemap.ts): coordinates are integers in micro-degrees, [lon, lat] pairs, each
feature's first point relative to "origin" and the rest delta-encoded.
  areas:  [class, ring, ring, ...]   (rings filled together with the even-odd rule: holes stay empty)
  lines:  [class, line]
  labels: [text, minZoom, lon, lat, angle]   street names, angle in radians, screen space (y down)
Map data (c) OpenStreetMap contributors, ODbL.
"""

from __future__ import annotations

import json
import math
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

BBOX = (52.2005, 20.9505, 52.2410, 21.0215)
SERVERS = ["https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter"]
QUERY = """[out:json][timeout:170];(
way[building]({b});relation[building]({b});
way[highway]({b});
way[railway~"^(rail|tram|light_rail|subway|platform)$"]({b});
way[landuse]({b});relation[landuse]({b});way[leisure]({b});relation[leisure]({b});
way[natural~"^(water|wood|scrub|grassland)$"]({b});relation[natural=water]({b});way[waterway]({b});
way[amenity~"^(parking|school|hospital|university|college)$"]({b});
);out geom;"""
Q = 1_000_000

# area classes, drawn in this order (later on top)
AREA_ORDER = ["campus", "industrial", "rail", "parking", "pitch", "green", "forest", "cemetery", "water", "path_area",
              "building"]
LANDUSE = {"industrial": "industrial", "commercial": "industrial", "retail": "industrial", "construction": "industrial",
           "garages": "industrial", "railway": "rail", "grass": "green", "recreation_ground": "green",
           "village_green": "green", "meadow": "green", "allotments": "green", "flowerbed": "green",
           "forest": "forest", "cemetery": "cemetery", "religious": None, "residential": None, "basin": "water",
           "reservoir": "water"}
LEISURE = {"park": "green", "garden": "green", "playground": "green", "dog_park": "green", "pitch": "pitch",
           "sports_centre": "pitch", "track": "pitch", "stadium": "pitch", "swimming_pool": "water"}
NATURAL = {"water": "water", "wood": "forest", "scrub": "forest", "grassland": "green"}
AMENITY = {"parking": "parking", "school": "campus", "hospital": "campus", "university": "campus",
           "college": "campus"}
ROADS = {"motorway": "motorway", "trunk": "motorway", "motorway_link": "motorway", "trunk_link": "motorway",
         "primary": "primary", "primary_link": "primary", "secondary": "secondary", "secondary_link": "secondary",
         "tertiary": "tertiary", "tertiary_link": "tertiary", "residential": "street", "unclassified": "street",
         "living_street": "street", "road": "street", "service": "service", "pedestrian": "path",
         "footway": "path", "cycleway": "path", "path": "path", "steps": "path", "track": "service"}
LABEL_ZOOM = {"motorway": 14, "primary": 15, "secondary": 15, "tertiary": 16, "street": 17, "service": 18, "path": 18}
LABEL_EVERY_M = 450
M_PER_DEG = 111_320.0


def fetch(cache: Path, bbox=BBOX) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    (cache / "bbox.json").write_text(json.dumps(list(bbox)))
    s, w, n, e = bbox
    for i in range(3):
        for j in range(3):
            f = cache / f"t_{i}_{j}.json"
            if f.exists():
                continue
            b = (f"{s + (n - s) * i / 3:.5f},{w + (e - w) * j / 3:.5f},"
                 f"{s + (n - s) * (i + 1) / 3:.5f},{w + (e - w) * (j + 1) / 3:.5f}")
            data = urllib.parse.urlencode({"data": QUERY.format(b=b)}).encode()
            for attempt in range(6):
                url = SERVERS[attempt % len(SERVERS)]
                try:
                    req = urllib.request.Request(url, data, headers={"User-Agent": "osm-basemap-script/1.0"})
                    raw = urllib.request.urlopen(req, timeout=200).read()
                    json.loads(raw)["elements"]
                    f.write_bytes(raw)
                    print(f"{f.name}: {len(raw) // 1024} KiB")
                    break
                except Exception as exc:     # busy server: try the other one
                    print(f"{f.name}: {url}: {exc}")
                    time.sleep(5)
            else:
                raise SystemExit(f"could not download {f.name}")


def ring_of(geom) -> list[tuple[float, float]]:
    return [(p["lon"], p["lat"]) for p in geom if p]


def stitch(parts: list[list[tuple[float, float]]]) -> list[list[tuple[float, float]]]:
    """Join open member ways of a multipolygon into closed rings."""
    rings, open_ = [], []
    for p in parts:
        (rings if len(p) > 3 and p[0] == p[-1] else open_).append(list(p))
    while open_:
        cur = open_.pop()
        grown = True
        while cur[0] != cur[-1] and grown:
            grown = False
            for k, p in enumerate(open_):
                if p[0] == cur[-1]:
                    cur += p[1:]
                elif p[-1] == cur[-1]:
                    cur += p[::-1][1:]
                elif p[-1] == cur[0]:
                    cur = p[:-1] + cur
                elif p[0] == cur[0]:
                    cur = p[::-1][:-1] + cur
                else:
                    continue
                open_.pop(k)
                grown = True
                break
        if cur[0] == cur[-1] and len(cur) > 3:
            rings.append(cur)
    return rings


def area_class(tags: dict) -> str | None:
    if tags.get("building") and tags.get("building") != "no":
        return "building"
    for key, table in (("amenity", AMENITY), ("leisure", LEISURE), ("natural", NATURAL), ("landuse", LANDUSE)):
        if tags.get(key) in table:
            return table[tags[key]]
    if tags.get("waterway") == "riverbank":
        return "water"
    return None


def encode(points, origin) -> list[int]:
    out, px, py = [], origin[0], origin[1]
    for lon, lat in points:
        x, y = round(lon * Q), round(lat * Q)
        out += [x - px, y - py]
        px, py = x, y
    return out


def labels_for(name: str, cls: str, pts: list[tuple[float, float]], placed: list) -> list:
    """Anchors along a named road, every LABEL_EVERY_M, away from the ends; none near another label."""
    lat0 = pts[0][1]
    kx = M_PER_DEG * math.cos(math.radians(lat0))
    xy = [((lon - pts[0][0]) * kx, (lat - lat0) * M_PER_DEG) for lon, lat in pts]
    seg = [math.dist(a, b) for a, b in zip(xy, xy[1:])]
    total = sum(seg)
    need = 9.0 * len(name) + 30           # metres the text roughly covers at zoom 16
    if total < need:
        return []
    count = max(1, int(total // LABEL_EVERY_M))
    out = []
    for k in range(count):
        at, run = total * (k + 0.5) / count, 0.0
        for i, d in enumerate(seg):
            if run + d >= at and d > 0:
                f = (at - run) / d
                x, y = xy[i][0] + (xy[i + 1][0] - xy[i][0]) * f, xy[i][1] + (xy[i + 1][1] - xy[i][1]) * f
                ang = math.atan2(-(xy[i + 1][1] - xy[i][1]), xy[i + 1][0] - xy[i][0])   # screen y is down
                if ang > math.pi / 2:
                    ang -= math.pi
                if ang < -math.pi / 2:
                    ang += math.pi
                lon, lat = pts[0][0] + x / kx, lat0 + y / M_PER_DEG
                gap = 90 if cls in ("street", "service") else 140     # parallel carriageways: one label
                same = 300
                if all(math.dist((lon * kx, lat * M_PER_DEG), (p[0] * kx, p[1] * M_PER_DEG))
                       > (same if p[2] == name else gap) for p in placed):
                    placed.append((lon, lat, name))
                    out.append([name, LABEL_ZOOM[cls], round(lon * Q), round(lat * Q), round(ang, 3)])
                break
            run += d
    return out


def build(cache: Path, out: Path) -> None:
    seen, elements = set(), []
    for f in sorted(cache.glob("t_*.json")):
        for e in json.loads(f.read_text())["elements"]:
            if (e["type"], e["id"]) not in seen:
                seen.add((e["type"], e["id"]))
                elements.append(e)
    bbox_file = cache / "bbox.json"
    s, w, n, e_ = json.loads(bbox_file.read_text()) if bbox_file.exists() else BBOX
    origin = (round((w + e_) / 2 * Q), round((s + n) / 2 * Q))
    areas, lines, names = [], [], []
    for el in elements:
        tags = el.get("tags", {})
        if tags.get("tunnel") in ("yes", "building_passage") or tags.get("location") == "underground":
            continue
        if el["type"] == "relation":
            cls = area_class(tags)
            if not cls:
                continue
            outer = stitch([ring_of(m["geometry"]) for m in el.get("members", [])
                            if m.get("type") == "way" and m.get("geometry") and m.get("role") in ("outer", "")])
            inner = stitch([ring_of(m["geometry"]) for m in el.get("members", [])
                            if m.get("type") == "way" and m.get("geometry") and m.get("role") == "inner"])
            if outer:
                areas.append((cls, outer + inner))
            continue
        pts = ring_of(el.get("geometry") or [])
        if len(pts) < 2:
            continue
        closed = len(pts) > 3 and pts[0] == pts[-1]
        hw, rw = tags.get("highway"), tags.get("railway")
        if hw in ROADS and not (closed and tags.get("area") == "yes"):
            if hw == "service" and tags.get("service") in ("parking_aisle", "drive-through"):
                continue
            lines.append((ROADS[hw], pts))
            if tags.get("name") and ROADS[hw] != "path":
                names.append((tags["name"], ROADS[hw], pts))
        elif rw in ("rail", "light_rail", "subway"):
            lines.append(("rail" if tags.get("service") is None else "railsvc", pts))   # sidings: thinner
        elif rw == "tram":
            lines.append(("tram", pts))
        elif tags.get("waterway") in ("river", "stream", "canal", "ditch", "drain") and not closed:
            lines.append(("waterway", pts))
        elif closed:
            cls = area_class(tags) or ("path_area" if hw == "pedestrian" else None)
            if cls:
                areas.append((cls, [pts]))
    order = {c: i for i, c in enumerate(AREA_ORDER)}
    areas.sort(key=lambda a: order.get(a[0], -1))
    rank = {"motorway": 0, "primary": 1, "secondary": 2, "tertiary": 3, "street": 4, "service": 5, "path": 6}
    names.sort(key=lambda x: (rank[x[1]], -len(x[2])))
    placed: list = []
    labels = [lab for name, cls, pts in names for lab in labels_for(name, cls, pts, placed)]
    doc = {
        "attribution": "© OpenStreetMap contributors",
        "bbox": [w, s, e_, n],
        "origin": list(origin),
        "areas": [[cls] + [encode(r, origin) for r in rings] for cls, rings in areas],
        "lines": [[cls, encode(pts, origin)] for cls, pts in lines],
        "labels": labels,
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, separators=(",", ":"), ensure_ascii=False))
    count = lambda xs: {c: sum(1 for x in xs if x[0] == c) for c in sorted({x[0] for x in xs})}
    print(f"{out}: {out.stat().st_size // 1024} KiB; areas {count(areas)}; lines {count(lines)}; "
          f"{len(labels)} labels")


if __name__ == "__main__":
    cmd, cache = sys.argv[1], Path(sys.argv[2])
    if cmd == "fetch":
        bbox = BBOX
        if "--bbox" in sys.argv:
            bbox = tuple(float(v) for v in sys.argv[sys.argv.index("--bbox") + 1].split(","))
        fetch(cache, bbox)
    elif cmd == "build":
        build(cache, Path(sys.argv[3]) if len(sys.argv) > 3 else Path(__file__).parent.parent / "public/basemap/osm.json")
    else:
        raise SystemExit(__doc__)
