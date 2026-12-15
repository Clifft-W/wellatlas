"""OGC WFS 2.0 layers served as GeoJSON (e.g. NLOG's GeoServer for Dutch boreholes).

Config: {"type": "wfs", "url": ".../ows", "type_name": "nlog:gdw_ng_wll_all_utm", "fields": {...}}
Pages with count/startIndex; asks the server to reproject to WGS84 (srsName=EPSG:4326).
"""
from __future__ import annotations

from typing import Any, Iterator

import requests

from ..schema import Well, apply_codes, build_well
from .arcgis import UA

PAGE = 2000


def read_layer(region: str, source: str, cfg: dict[str, Any],
               session: requests.Session | None = None) -> Iterator[Well]:
    s = session or requests.Session()
    s.headers["User-Agent"] = UA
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
