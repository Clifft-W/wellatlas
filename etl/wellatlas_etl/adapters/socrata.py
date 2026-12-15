"""Socrata open-data datasets (e.g. data.ny.gov). Pages with $limit/$offset ordered by :id.

Config: {"type": "socrata", "url": "https://data.ny.gov/resource/szye-wmt3.json",
         "lat_field": "surface_latitude", "lon_field": "surface_longitude", "fields": {...}}
"""
from __future__ import annotations

from typing import Any, Iterator

import requests

from ..schema import Well, apply_codes, build_well
from .arcgis import UA

PAGE = 50000


def rows(url: str, s: requests.Session, where: str | None = None) -> Iterator[dict[str, Any]]:
    off = 0
    while True:
        params = {"$limit": PAGE, "$offset": off, "$order": ":id"}
        if where:
            params["$where"] = where
        r = s.get(url, params=params, timeout=300)
        r.raise_for_status()
        page = r.json()
        yield from page
        if len(page) < PAGE:
            break
        off += PAGE


def read_layer(region: str, source: str, cfg: dict[str, Any],
               session: requests.Session | None = None) -> Iterator[Well]:
    s = session or requests.Session()
    s.headers["User-Agent"] = UA
    for row in rows(cfg["url"], s, cfg.get("where")):
        attrs = {k: (v.get("url") if isinstance(v, dict) and "url" in v else v) for k, v in row.items()
                 if not k.startswith(":@") and not (isinstance(v, dict) and "human_address" in v)}
        link = attrs.get(cfg.get("url_field", "")) if cfg.get("url_field") else None
        w = build_well(region, source, attrs, cfg["fields"], cfg.get("labels", {}), attrs.get(cfg["lat_field"]),
                       attrs.get(cfg["lon_field"]), source_url=link or cfg.get("page_url"))
        if w:
            if cfg.get("name_fields"):
                w.name = " ".join(str(attrs.get(f) or "").strip() for f in cfg["name_fields"]).strip() or w.name
            apply_codes(w, cfg)
            yield w
