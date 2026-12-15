"""CSV well lists with lat/lon columns (e.g. Oklahoma RBDMS, Argentina Capítulo IV).

Config:
  {"type": "csv", "url": "...", "fields": {"native_id": "API", "lat": "LAT", ...} | "auto",
   "encoding": "utf-8", "delimiter": ",",
   "zip": true,                 # the URL is a zip; read `member` (default: the first file inside)
   "columns": ["API", ...],     # for files with no header row (e.g. BSEE borehole files)
   "operator_lookup": {"url": "...zip", "field": "OPERATOR_NUM", "key_col": 0, "value_col": 2}}
                                # operator numbers -> names from a second (zipped) delimited file
"""
from __future__ import annotations

import csv
import re
import io
import zipfile
from typing import Any, Iterator

import requests

from ..schema import Well, apply_codes, auto_field_map, build_well
from .arcgis import UA


def _fetch_text(s: requests.Session, url: str, zipped: bool, member: str | None, encoding: str) -> str:
    r = s.get(url, timeout=300)
    r.raise_for_status()
    data = r.content
    if zipped:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = [n for n in z.namelist() if not n.endswith("/")]
            data = z.read(member or names[0])
    return data.decode(encoding, errors="replace")


def read_layer(region: str, source: str, cfg: dict[str, Any],
               session: requests.Session | None = None) -> Iterator[Well]:
    s = session or requests.Session()
    s.headers["User-Agent"] = UA
    text = _fetch_text(s, cfg["url"], bool(cfg.get("zip")), cfg.get("member"), cfg.get("encoding", "utf-8-sig"))
    ops: dict[str, str] = {}
    lk = cfg.get("operator_lookup")
    if lk:
        t = _fetch_text(s, lk["url"], lk.get("zip", True), lk.get("member"), lk.get("encoding", "latin-1"))
        for row in csv.reader(io.StringIO(t), delimiter=lk.get("delimiter", ",")):
            if len(row) > max(lk["key_col"], lk["value_col"]):
                ops[row[lk["key_col"]].strip()] = row[lk["value_col"]].strip()
    for w in read_text(region, source, cfg, text):
        if ops:
            num = str(w.raw.get(lk["field"]) or "").strip()
            if num in ops:
                w.operator = ops[num]
        yield w


def read_text(region: str, source: str, cfg: dict[str, Any], text: str) -> Iterator[Well]:
    reader = csv.DictReader(io.StringIO(text), fieldnames=cfg.get("columns"), delimiter=cfg.get("delimiter", ","))
    cols = reader.fieldnames or []
    fields_cfg = cfg.get("fields", "auto")
    fmap = auto_field_map([{"name": c} for c in cols]) if fields_cfg == "auto" else dict(fields_cfg)
    labels = {c: cfg.get("labels", {}).get(c, c.replace("_", " ")) for c in cols}
    for row in reader:
        row = {k: (v.strip() if isinstance(v, str) else v) for k, v in row.items()}
        lat = lon = None
        if cfg.get("wkt_field"):  # "POINT (lon lat)" (e.g. Socrata exports)
            m = re.match(r"\s*POINT\s*\(\s*([-0-9.eE]+)\s+([-0-9.eE]+)", str(row.get(cfg["wkt_field"]) or ""))
            if m:
                lon, lat = float(m.group(1)), float(m.group(2))
        w = build_well(region, source, row, fmap, labels, lat, lon, source_url=cfg.get("page_url") or cfg.get("url"))
        if not w:
            continue
        if cfg.get("name_fields"):  # e.g. Oklahoma: WELL_NAME + WELL_NUM
            w.name = " ".join(str(row.get(f) or "").strip() for f in cfg["name_fields"]).strip() or w.name
        yield apply_codes(w, cfg)
