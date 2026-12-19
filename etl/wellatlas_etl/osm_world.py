"""OpenStreetMap wells for every country and sea with no public well data, in one pass.

Overpass (one query per country) proved too slow and too often overloaded, so this asks QLever's
OpenStreetMap SPARQL endpoint (qlever.dev, free, no key) for every petroleum well and oil and gas
platform on the planet in a single query (a few seconds), then sorts them into WellAtlas regions:
  - a point inside a country's land border goes to that country (Natural Earth 1:50m borders)
  - an offshore point goes to the open-sea region whose box contains it, or else to the nearest
    country within ~150 km (territorial waters and nearshore fields)
Only regions whose registry entry uses OpenStreetMap ("overpass" adapters) get files; countries with
official data keep their official feeds.

Licence: (c) OpenStreetMap contributors, ODbL 1.0. Run by .github/workflows/osm.yml.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

from . import registry
from .adapters.arcgis import UA
from .adapters.overpass import LABELS
from .schema import build_well

log = logging.getLogger(__name__)

QLEVER = "https://qlever.dev/api/osm-planet"
BORDERS = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/ne_50m_admin_0_countries.geojson"
NEAR_DEG = 1.4  # offshore points this close (~150 km) to a country's coast belong to it

QUERY = """PREFIX osmkey: <https://www.openstreetmap.org/wiki/Key:>
PREFIX geo: <http://www.opengis.net/ont/geosparql#>
SELECT ?osm ?kind ?wkt ?name ?name_en ?ref ?operator ?substance ?start ?field WHERE {
  { ?osm osmkey:man_made "petroleum_well" . BIND("well" AS ?kind) }
  UNION { ?osm osmkey:disused:man_made "petroleum_well" . BIND("disused" AS ?kind) }
  UNION { ?osm osmkey:man_made "offshore_platform" . BIND("platform" AS ?kind)
          FILTER NOT EXISTS { ?osm osmkey:generator:source "wind" }
          FILTER NOT EXISTS { ?osm osmkey:power "generator" } }
  ?osm geo:hasGeometry/geo:asWKT ?wkt .
  OPTIONAL { ?osm osmkey:name ?name }
  OPTIONAL { ?osm osmkey:name:en ?name_en }
  OPTIONAL { ?osm osmkey:ref ?ref }
  OPTIONAL { ?osm osmkey:operator ?operator }
  OPTIONAL { ?osm osmkey:substance ?substance }
  OPTIONAL { ?osm osmkey:start_date ?start }
  OPTIONAL { ?osm osmkey:field ?field }
}"""


WIKIDATA = "https://qlever.dev/api/wikidata"
# oil field, natural gas field, oil and gas field (x2), petroleum reservoir
FIELDS_QUERY = """PREFIX wd: <http://www.wikidata.org/entity/>
PREFIX wdt: <http://www.wikidata.org/prop/direct/>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
SELECT ?f ?cls ?coord ?name ?iso ?operator ?disc WHERE {
  VALUES ?cls { wd:Q211748 wd:Q1349255 wd:Q4291415 wd:Q12132769 wd:Q1845437 }
  ?f wdt:P31 ?cls ; wdt:P625 ?coord .
  OPTIONAL { ?f rdfs:label ?name . FILTER(LANG(?name) = "en") }
  OPTIONAL { ?f wdt:P17 ?c . ?c wdt:P297 ?iso }
  OPTIONAL { ?f wdt:P137 ?op . ?op rdfs:label ?operator . FILTER(LANG(?operator) = "en") }
  OPTIONAL { ?f wdt:P575 ?disc }
}"""
FIELD_TYPE = {"Q211748": "Oil field", "Q1349255": "Gas field", "Q4291415": "Oil and gas field", "Q12132769": "Oil and gas field",
              "Q1845437": "Petroleum reservoir"}


def fetch_fields(session: requests.Session) -> list[dict[str, Any]]:
    """Oil and gas fields with coordinates from Wikidata (CC0): where wells aren't mapped, at least the field is."""
    r = session.post(WIKIDATA, data={"query": FIELDS_QUERY}, headers={"Accept": "text/tab-separated-values"}, timeout=300)
    if not r.ok:
        raise RuntimeError(f"QLever (Wikidata) answered {r.status_code}: {r.text[:300]}")
    r.encoding = "utf-8"  # QLever sends text/tab-separated-values with no charset; requests would guess latin-1
    rows = list(csv.reader(io.StringIO(r.text), delimiter="\t", quoting=csv.QUOTE_NONE))
    head = [h.lstrip("?") for h in rows[0]]
    seen: set[str] = set()
    out = []
    for row in rows[1:]:
        d = {h: (row[i] if i < len(row) else "") for i, h in enumerate(head)}
        q = (_lit(d["f"]) or "").rsplit("/", 1)[-1]
        pt = _point(d.get("coord", ""))
        if not q or not pt or q in seen:
            continue
        seen.add(q)
        disc = (_lit(d.get("disc")) or "")[:4]
        out.append({"wikidata": q, "lat": pt[0], "lon": pt[1], "name": _lit(d.get("name")), "iso": _lit(d.get("iso")),
                    "operator": _lit(d.get("operator")), "discovered": disc if disc.isdigit() else None,
                    "type": FIELD_TYPE.get((_lit(d.get("cls")) or "").rsplit("/", 1)[-1], "Oil or gas field")})
    return out


def _lit(v: str) -> str | None:
    """A TSV cell from QLever ("text"@lang, <iri>, or "x"^^type) as plain text."""
    v = (v or "").strip()
    if not v:
        return None
    if v.startswith("<") and v.endswith(">"):
        return v[1:-1]
    if v.startswith('"'):
        end = v.rfind('"')
        return v[1:end].replace('\\"', '"').replace("\\\\", "\\") if end > 0 else v.strip('"')
    return v


def _point(wkt: str) -> tuple[float, float] | None:
    """A WKT geometry's position: the point itself, or the centre of a mapped well pad / platform outline."""
    w = _lit(wkt) or ""
    try:
        if w.upper().startswith("POINT"):
            lon, lat = (float(x) for x in w[w.index("(") + 1:w.index(")")].split()[:2])
            return lat, lon
        from shapely import wkt as swkt
        c = swkt.loads(w).centroid
        return (c.y, c.x) if not c.is_empty else None
    except Exception:  # noqa: BLE001 - one odd geometry shouldn't stop the rest
        return None


def fetch_osm(session: requests.Session) -> list[dict[str, Any]]:
    for attempt in range(2):  # one polite retry if the endpoint is busy
        r = session.post(QLEVER, data={"query": QUERY}, headers={"Accept": "text/tab-separated-values"}, timeout=600)
        if r.ok or attempt:
            break
        time.sleep(90)
    if not r.ok:
        raise RuntimeError(f"QLever answered {r.status_code}: {r.text[:500]}")
    r.encoding = "utf-8"  # QLever sends text/tab-separated-values with no charset; requests would guess latin-1
    rows = list(csv.reader(io.StringIO(r.text), delimiter="\t", quoting=csv.QUOTE_NONE))
    head = [h.lstrip("?") for h in rows[0]]
    if "osm" not in head:
        raise RuntimeError(f"unexpected QLever answer: {r.text[:300]}")
    out = []
    for row in rows[1:]:
        d = {h: (row[i] if i < len(row) else "") for i, h in enumerate(head)}
        pt = _point(d.get("wkt", ""))
        if not pt:
            continue
        osm = (_lit(d["osm"]) or "").replace("https://www.openstreetmap.org/", "")
        out.append({"osm": osm, "kind": _lit(d.get("kind")) or "well", "lat": pt[0], "lon": pt[1],
                    **{k: _lit(d.get(k, "")) for k in ("name", "name_en", "ref", "operator", "substance", "start", "field")}})
    return out


def load_borders(cache: Path, session: requests.Session):
    from shapely.geometry import shape
    from shapely.strtree import STRtree
    f = cache / "ne_50m_admin_0_countries.geojson"
    if not f.exists():
        r = session.get(BORDERS, timeout=120)
        r.raise_for_status()
        f.write_bytes(r.content)
    feats = json.loads(f.read_text())["features"]
    geoms, isos = [], []
    for ft in feats:
        p = ft["properties"]
        iso = p.get("ISO_A2_EH") if p.get("ISO_A2_EH") not in (None, "-99") else p.get("ISO_A2")
        if not iso or iso == "-99":
            continue
        geoms.append(shape(ft["geometry"]))
        isos.append(iso)
    return STRtree(geoms), geoms, isos


def assign(points: list[dict[str, Any]], tree, geoms, isos, seas: list[tuple[str, list[float]]]) -> dict[str, list[dict[str, Any]]]:
    from shapely.geometry import Point
    out: dict[str, list[dict[str, Any]]] = {}
    for p in points:
        pt = Point(p["lon"], p["lat"])
        iso = None
        for i in tree.query(pt, predicate="intersects"):
            iso = isos[int(i)]
            break
        target = iso
        if iso is None:  # offshore
            sea = next((rid for rid, b in seas if b[0] <= p["lat"] <= b[2] and b[1] <= p["lon"] <= b[3]), None)
            if sea:
                target = sea
            else:
                i = tree.nearest(pt)
                if i is not None and geoms[int(i)].distance(pt) <= NEAR_DEG:
                    target = isos[int(i)]
        if target:
            out.setdefault(target, []).append(p)
    return out


def run(data: Path) -> int:
    """Write data/raw/<REGION>__osm.ndjson for every OpenStreetMap-backed region, and their status."""
    reg = registry.load()
    targets: dict[str, dict[str, Any]] = {}
    seas: list[tuple[str, list[float]]] = []
    for r in reg["regions"]:
        for d in r["datasets"]:
            a = d.get("adapter") or {}
            if a.get("type") == "overpass":
                key = f"{r['id']}:{a.get('layer', 'osm')}"
                targets[a.get("iso") or r["id"]] = {"region": r["id"], "key": key, "cfg": a}
                if a.get("features") == "platforms" and a.get("bbox"):
                    seas.append((r["id"], a["bbox"]))
                    targets[r["id"]] = {"region": r["id"], "key": key, "cfg": a}
    s = requests.Session()
    s.headers["User-Agent"] = UA
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    pts = fetch_osm(s)
    log.info("QLever: %d OpenStreetMap wells and platforms worldwide", len(pts))
    if len(pts) < 100_000:  # OSM has ~345,000 petroleum wells; far fewer means the query broke, so keep the old files
        raise RuntimeError(f"only {len(pts)} OpenStreetMap features came back; keeping the previous files")
    (data / "cache").mkdir(parents=True, exist_ok=True)
    tree, geoms, isos = load_borders(data / "cache", s)
    groups = assign(pts, tree, geoms, isos, seas)
    raw = data / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    sp = data / "sync_status.json"
    status = json.loads(sp.read_text()) if sp.exists() else {}
    fmap = {"native_id": "osm", "name": "name_any", "operator": "operator", "status": "status",
            "well_type": "type_any", "spud_date": "start", "field_name": "field"}
    for code, t in targets.items():
        mine = groups.get(code, [])
        n = 0
        tmp = raw / (t["key"].replace(":", "__") + ".ndjson.tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            for p in mine:
                a = {k: v for k, v in p.items() if v not in (None, "") and k not in ("lat", "lon", "kind")}
                a["name_any"] = p.get("name_en") or p.get("name") or p.get("ref")
                a["type_any"] = {"platform": "Offshore platform (the wells beneath it aren't mapped one by one)",
                                 "disused": "Petroleum well (disused)"}.get(p["kind"], p.get("substance") and f"Petroleum well ({p['substance']})" or "Petroleum well")
                if p["kind"] == "disused":
                    a["status"] = "Disused or abandoned (OpenStreetMap)"
                w = build_well(t["region"], t["key"], a, fmap, LABELS, p["lat"], p["lon"],
                               source_url=f"https://www.openstreetmap.org/{p['osm']}")
                if w:
                    fh.write(json.dumps(w.to_dict(), ensure_ascii=False, default=str) + "\n")
                    n += 1
        tmp.replace(tmp.with_suffix(""))
        status[t["key"]] = {"ok": True, "count": n, "synced_at": started, "error": None}
        log.info("%s: %d", t["key"], n)
    # Fields from Wikidata, for the same regions: shown as field markers, clearly labelled as fields, not wells
    try:
        fields = fetch_fields(s)
        log.info("Wikidata: %d oil and gas fields with coordinates", len(fields))
        fgroups: dict[str, list[dict[str, Any]]] = {}
        for code, got in assign([f for f in fields if not (f.get("iso") in targets)], tree, geoms, isos, seas).items():
            fgroups.setdefault(code, []).extend(got)
        for f in fields:
            if f.get("iso") in targets:
                fgroups.setdefault(f["iso"], []).append(f)
        ffmap = {"native_id": "wikidata", "name": "name", "operator": "operator", "well_type": "type_any", "spud_date": "discovered"}
        flabels = {"wikidata": "Wikidata item", "name": "Name", "operator": "Operator", "discovered": "Discovery year",
                   "type": "Kind of field", "iso": "Country code"}
        for code, t in targets.items():
            key = f"{t['region']}:fields"
            tmp = raw / (key.replace(":", "__") + ".ndjson.tmp")
            n = 0
            with tmp.open("w", encoding="utf-8") as fh:
                for f in fgroups.get(code, []):
                    a = {k: v for k, v in f.items() if v not in (None, "") and k not in ("lat", "lon")}
                    a["type_any"] = f"{f['type']} (marks the field, not a single well)"
                    w = build_well(t["region"], key, a, ffmap, flabels, f["lat"], f["lon"],
                                   source_url=f"https://www.wikidata.org/wiki/{f['wikidata']}")
                    if w:
                        fh.write(json.dumps(w.to_dict(), ensure_ascii=False, default=str) + "\n")
                        n += 1
            tmp.replace(tmp.with_suffix(""))
            status[key] = {"ok": True, "count": n, "synced_at": started, "error": None}
        log.info("fields: %s", {k: len(v) for k, v in fgroups.items() if k in targets})
    except Exception as e:  # noqa: BLE001 - fields are a bonus; wells are already written
        log.warning("Wikidata fields skipped: %s", e)
    sp.write_text(json.dumps(status, indent=2))
    return 0
