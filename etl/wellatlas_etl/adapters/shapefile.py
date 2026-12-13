"""Zipped shapefile downloads (e.g. Colorado ECMC's statewide well file).

Config:
  {"type": "shapefile", "url": ".../WELLS_SHP.ZIP", "member": "Wells",
   "fields": {"native_id": "API_Label", "lat": "Latitude", "lon": "Longitude", ...},
   "encoding": "latin-1", "status_labels": {...}, "status_categories": {...}}

Uses the file's own latitude/longitude columns when present (NAD83 and WGS84
differ by about a metre, well under map precision).
"""
from __future__ import annotations

import io
import zipfile
from typing import Any, Iterator

import requests
import shapefile  # pyshp

from ..schema import Well, auto_field_map, build_well
from .arcgis import UA


def read_layer(region: str, source: str, cfg: dict[str, Any],
               session: requests.Session | None = None) -> Iterator[Well]:
    s = session or requests.Session()
    s.headers.setdefault("User-Agent", UA)
    r = s.get(cfg["url"], timeout=600)
    r.raise_for_status()
    yield from read_zip(region, source, cfg, r.content)


def read_zip(region: str, source: str, cfg: dict[str, Any], data: bytes) -> Iterator[Well]:
    z = zipfile.ZipFile(io.BytesIO(data))
    names = {n.rsplit(".", 1)[0] for n in z.namelist() if n.lower().endswith(".dbf")}
    member = cfg.get("member") or sorted(names)[0]
    dbf = next(n for n in z.namelist() if n.lower() == f"{member}.dbf".lower())
    reader = shapefile.Reader(dbf=io.BytesIO(z.read(dbf)), encoding=cfg.get("encoding", "latin-1"))
    cols = [f[0] for f in reader.fields[1:]]
    fields_cfg = cfg.get("fields", "auto")
    fmap = auto_field_map([{"name": c} for c in cols]) if fields_cfg == "auto" else dict(fields_cfg)
    labels = {c: cfg.get("labels", {}).get(c, c.replace("_", " ")) for c in cols}
    st_labels, st_cats = cfg.get("status_labels", {}), cfg.get("status_categories", {})
    ty_labels = cfg.get("type_labels", {})
    for rec in reader.iterRecords():
        attrs = {c: (v.isoformat() if hasattr(v, "isoformat") else v) for c, v in zip(cols, rec)}
        w = build_well(region, source, attrs, fmap, labels, None, None, source_url=cfg.get("page_url") or cfg["url"])
        if not w:
            continue
        w.depth_unit = cfg.get("depth_unit")
        if w.status in st_cats:
            w.category = st_cats[w.status]
        if w.well_type in ty_labels:
            w.well_type = f"{ty_labels[w.well_type]} ({w.well_type})"
        if w.status in st_labels:
            w.status = f"{st_labels[w.status]} ({w.status})"
        yield w
