"""CSV well lists with lat/lon columns (e.g. Oklahoma RBDMS, Argentina Capítulo IV).

Config:
  {"type": "csv", "url": "...", "fields": {"native_id": "API", "lat": "LAT", ...} | "auto",
   "encoding": "utf-8", "delimiter": ","}
"""
from __future__ import annotations

import csv
import io
from typing import Any, Iterator

import requests

from ..schema import Well, auto_field_map, build_well
from .arcgis import UA


def read_layer(region: str, source: str, cfg: dict[str, Any],
               session: requests.Session | None = None) -> Iterator[Well]:
    s = session or requests.Session()
    s.headers.setdefault("User-Agent", UA)
    r = s.get(cfg["url"], timeout=300)
    r.raise_for_status()
    text = r.content.decode(cfg.get("encoding", "utf-8"), errors="replace")
    yield from read_text(region, source, cfg, text)


def read_text(region: str, source: str, cfg: dict[str, Any], text: str) -> Iterator[Well]:
    reader = csv.DictReader(io.StringIO(text), delimiter=cfg.get("delimiter", ","))
    cols = reader.fieldnames or []
    fields_cfg = cfg.get("fields", "auto")
    fmap = auto_field_map([{"name": c} for c in cols]) if fields_cfg == "auto" else dict(fields_cfg)
    labels = {c: c for c in cols}
    for row in reader:
        w = build_well(region, source, dict(row), fmap, labels, None, None,
                       source_url=cfg.get("url"))
        if w:
            yield w
