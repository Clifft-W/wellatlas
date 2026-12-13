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

from ..schema import Well, apply_codes, auto_field_map, build_well
from .arcgis import UA


def read_layer(region: str, source: str, cfg: dict[str, Any],
               session: requests.Session | None = None) -> Iterator[Well]:
    s = session or requests.Session()
    s.headers.setdefault("User-Agent", UA)
    r = s.get(cfg["url"], timeout=300)
    r.raise_for_status()
    text = r.content.decode(cfg.get("encoding", "utf-8-sig"), errors="replace")
    yield from read_text(region, source, cfg, text)


def read_text(region: str, source: str, cfg: dict[str, Any], text: str) -> Iterator[Well]:
    reader = csv.DictReader(io.StringIO(text), delimiter=cfg.get("delimiter", ","))
    cols = reader.fieldnames or []
    fields_cfg = cfg.get("fields", "auto")
    fmap = auto_field_map([{"name": c} for c in cols]) if fields_cfg == "auto" else dict(fields_cfg)
    labels = {c: cfg.get("labels", {}).get(c, c.replace("_", " ")) for c in cols}
    for row in reader:
        row = {k: (v.strip() if isinstance(v, str) else v) for k, v in row.items()}
        w = build_well(region, source, row, fmap, labels, None, None, source_url=cfg.get("page_url") or cfg.get("url"))
        if not w:
            continue
        if cfg.get("name_fields"):  # e.g. Oklahoma: WELL_NAME + WELL_NUM
            w.name = " ".join(str(row.get(f) or "").strip() for f in cfg["name_fields"]).strip() or w.name
        yield apply_codes(w, cfg)
