"""OpenStreetMap petroleum wells through the Overpass API.

Used only for countries whose regulators or national oil companies publish no well data
(Saudi Arabia, Russia, most of Africa, Trinidad and Tobago...). Volunteers map wells from
aerial imagery, so most have only a location, sometimes a name, operator or field.

Licence: OpenStreetMap data is (c) OpenStreetMap contributors under the ODbL 1.0. WellAtlas
credits OSM on every such well and publishes these records openly under the same licence.

Overpass fair use: one query per country, at most once a month, sequential, with a pause
between queries and a fallback mirror (see https://wiki.openstreetmap.org/wiki/Overpass_API).
"""
from __future__ import annotations

import logging
import time
from typing import Any, Iterator

import requests

from ..schema import Well, apply_codes, build_well
from .arcgis import UA

log = logging.getLogger(__name__)

ENDPOINTS = ["https://overpass-api.de/api/interpreter", "https://overpass.private.coffee/api/interpreter",
             "https://overpass.kumi.systems/api/interpreter"]
import os
PAUSE = int(os.environ.get("OVERPASS_PAUSE", 10))             # seconds between queries (Overpass fair use)
MAX_PER_RUN = int(os.environ.get("OVERPASS_MAX_PER_RUN", 20))  # countries per run; the rest wait for later runs
MAX_SECONDS = int(os.environ.get("OVERPASS_MAX_SECONDS", 20 * 60))  # time spent on Overpass per run
_run = {"queries": 0, "seconds": 0.0, "down": False, "fails": 0}


class Deferred(Exception):
    """Not an error: this country waits for a later run (per-run limit reached, or Overpass is down)."""

LABELS = {"name": "Name", "ref": "Reference", "operator": "Operator", "substance": "Substance",
          "start_date": "Start date", "depth": "Depth", "description": "Description", "osm": "OpenStreetMap object"}


PLATFORMS = 'nwr["man_made"="offshore_platform"]["generator:source"!="wind"]["power"!="generator"]'


def query(iso: str, bbox: list[float] | None = None, features: str = "wells") -> str:
    sel = 'nwr["man_made"="petroleum_well"]'
    disused = 'nwr["disused:man_made"="petroleum_well"]'
    if features == "platforms" and bbox:  # open sea: oil and gas platforms (their wells aren't mapped one by one)
        b = ",".join(str(x) for x in bbox)
        return f"[out:json][timeout:300];({PLATFORMS}({b}););out center tags;"
    if bbox:  # south, west, north, east: for regions that aren't a country (an offshore area)
        b = ",".join(str(x) for x in bbox)
        return f"[out:json][timeout:300];({sel}({b});{disused}({b}););out center tags;"
    return (f'[out:json][timeout:300];area["ISO3166-1"="{iso}"][admin_level=2]->.a;'
            f"({sel}(area.a);{disused}(area.a););out center tags;")


def fetch(q: str, session: requests.Session) -> list[dict[str, Any]]:
    """One try per endpoint; if both fail, Overpass is treated as down for the rest of this run."""
    last: Exception | None = None
    for i, url in enumerate(ENDPOINTS):
        try:
            r = session.post(url, data={"data": q}, timeout=360)
            if r.status_code in (429, 504):
                raise requests.HTTPError(f"{r.status_code} busy")
            r.raise_for_status()
            els = r.json().get("elements", [])
            _run["fails"] = 0
            return els
        except (requests.RequestException, ValueError) as e:
            last = e
            log.warning("overpass %s failed: %s", url, e)
            if i + 1 < len(ENDPOINTS):
                time.sleep(PAUSE * 6)
    _run["fails"] = _run.get("fails", 0) + 1
    if _run["fails"] >= 2:  # two countries in a row failed on every mirror: stop trying this run
        _run["down"] = True
    raise Deferred(f"Overpass busy for this country ({last}); previous data kept")


def to_attrs(el: dict[str, Any]) -> tuple[dict[str, Any], float | None, float | None]:
    tags = dict(el.get("tags") or {})
    lat = el.get("lat", (el.get("center") or {}).get("lat"))
    lon = el.get("lon", (el.get("center") or {}).get("lon"))
    a: dict[str, Any] = {k: v for k, v in tags.items() if not k.startswith(("source", "created_by", "fixme", "note"))}
    a["osm"] = f"{el['type']}/{el['id']}"
    if "disused:man_made" in tags or tags.get("disused") == "yes" or tags.get("abandoned") == "yes":
        a["status"] = "Disused or abandoned (OpenStreetMap)"
    a["name_any"] = tags.get("name") or tags.get("name:en") or tags.get("ref")
    if tags.get("man_made") == "offshore_platform":
        a["type_any"] = "Offshore platform (the wells beneath it aren't mapped one by one)"
    return a, lat, lon


def read_layer(region: str, source: str, cfg: dict[str, Any], session: requests.Session | None = None) -> Iterator[Well]:
    if _run["down"] or _run["queries"] >= MAX_PER_RUN or _run["seconds"] >= MAX_SECONDS:
        raise Deferred("per-run Overpass limit reached; this country refreshes on a later run")
    s = session or requests.Session()
    s.headers["User-Agent"] = UA  # overpass-api.de answers 406 to the generic python-requests agent
    _run["queries"] += 1
    t0 = time.monotonic()
    try:
        els = fetch(query(cfg.get("iso", region), cfg.get("bbox"), cfg.get("features", "wells")), s)
    finally:
        _run["seconds"] += time.monotonic() - t0
    log.info("%s: %d OpenStreetMap petroleum wells", source, len(els))
    fmap = {"native_id": "osm", "name": "name_any", "operator": "operator", "status": "status",
            "well_type": "type_any" if cfg.get("features") == "platforms" else "substance", "spud_date": "start_date", "field_name": "field"}
    for el in els:
        a, lat, lon = to_attrs(el)
        w = build_well(region, source, a, fmap, LABELS, lat, lon,
                       source_url=f"https://www.openstreetmap.org/{a['osm']}")
        if w:
            apply_codes(w, cfg)
            yield w
    time.sleep(PAUSE)
