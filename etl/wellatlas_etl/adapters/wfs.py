"""OGC WFS 2.0 layers served as GeoJSON (e.g. NLOG's GeoServer for Dutch boreholes).

Config: {"type": "wfs", "url": ".../ows", "type_name": "nlog:gdw_ng_wll_all_utm", "fields": {...}}
Pages with count/startIndex; asks the server to reproject to WGS84 (srsName=EPSG:4326).
"""
from __future__ import annotations

import html
import re
from typing import Any, Iterator

import requests

from ..schema import Well, apply_codes, build_well
from .arcgis import UA

PAGE = 2000


_MEMBER = re.compile(r"<gml:featureMember>(.*?)</gml:featureMember>", re.S)
_COORDS = re.compile(r"<gml:Point[^>]*>\s*<gml:coordinates>\s*([-0-9.eE]+),([-0-9.eE]+)")
_PROP = re.compile(r"<ms:([A-Za-z0-9_]+)>([^<]*)</ms:\1>")


def read_gml2(region: str, source: str, cfg: dict[str, Any], text: str) -> Iterator[Well]:
    """MapServer WFS 1.0 GML2 (e.g. GEUS, which offers no JSON). Parsed with regular expressions rather
    than an XML parser, so entity tricks in a hostile response can't expand."""
    for m in _MEMBER.finditer(text):
        body = m.group(1)
        c = _COORDS.search(body)
        if not c:
            continue
        props = {k: html.unescape(v).strip() for k, v in _PROP.findall(body) if k != "msGeometry"}
        w = build_well(region, source, props, cfg["fields"], {}, float(c.group(2)), float(c.group(1)),
                       source_url=props.get(cfg.get("url_field", "")) or cfg.get("page_url"))
        if w:
            apply_codes(w, cfg)
            yield w


def read_layer(region: str, source: str, cfg: dict[str, Any],
               session: requests.Session | None = None) -> Iterator[Well]:
    s = session or requests.Session()
    s.headers["User-Agent"] = UA
    if cfg.get("format") == "gml2":  # one request; these layers are small
        r = s.get(cfg["url"], timeout=300, params={"SERVICE": "WFS", "VERSION": "1.0.0", "REQUEST": "GetFeature",
                                                   "TYPENAME": cfg["type_name"]})
        r.raise_for_status()
        # the XML declaration names the encoding; requests would guess latin-1 from a charset-less text/xml
        enc = re.search(rb'encoding="([\w.-]+)"', r.content[:200])
        r.encoding = enc.group(1).decode() if enc else "utf-8"
        yield from read_gml2(region, source, cfg, r.text)
        return
    start = 0
    seen: set[str] = set()
    while True:
        params = {"service": "WFS", "version": "2.0.0", "request": "GetFeature", "typeNames": cfg["type_name"],
                  "outputFormat": "application/json", "srsName": "EPSG:4326", "count": PAGE, "startIndex": start}
        if cfg.get("cql_filter"):  # GeoServer filter, e.g. "PURPOSE LIKE 'petroleum%'"
            params["cql_filter"] = cfg["cql_filter"]
        if cfg.get("sort_by"):  # stable paging on servers that need it
            params["sortBy"] = cfg["sort_by"]
        r = s.get(cfg["url"], timeout=300, params=params)
        r.raise_for_status()
        feats = r.json().get("features", [])
        for f in feats:
            g = f.get("geometry") or {}
            c = g.get("coordinates") or [None, None]
            if g.get("type") != "Point":
                continue
            # GeoJSON output is lon/lat; set xy_order "latlon" for a server that swaps axes
            lon, lat = (c[0], c[1]) if cfg.get("xy_order", "lonlat") == "lonlat" else (c[1], c[0])
            w = build_well(region, source, f.get("properties") or {}, cfg["fields"], {}, lat, lon,
                           source_url=(f.get("properties") or {}).get(cfg.get("url_field", "")) or cfg.get("page_url"))
            if w:
                if cfg.get("skip_duplicates"):  # a few publishers list the same well twice: keep the first
                    if w.id in seen:
                        continue
                    seen.add(w.id)
                apply_codes(w, cfg)
                yield w
        if len(feats) < PAGE:
            break
        start += PAGE
