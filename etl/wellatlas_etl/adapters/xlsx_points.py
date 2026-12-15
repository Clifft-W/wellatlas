"""Excel well lists with lat/lon columns (e.g. Florida DEP's O_G_WELLS_WEBSITE.xlsx).

Config:
  {"type": "xlsx", "url": "...", "sheet": "WELLS", "fields": {"native_id": "API_NO", "lat": "LATITUDE", ...},
   "name_fields": [...], "zip_member": "dir/file.xlsx"}
Formula cells (e.g. HYPERLINK) are dropped; repeated header names get a numeric suffix.
"""
from __future__ import annotations

import io
from datetime import date, datetime
from typing import Any, Iterator

import requests

from ..schema import Well, apply_codes, build_well, make_id
from .arcgis import UA


def _cell(v: Any) -> Any:
    if isinstance(v, datetime):
        return v.date().isoformat()
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, str):
        v = v.strip()
        return None if v.startswith("=") else v
    return v


def read_layer(region: str, source: str, cfg: dict[str, Any],
               session: requests.Session | None = None) -> Iterator[Well]:
    import openpyxl
    s = session or requests.Session()
    s.headers["User-Agent"] = UA
    r = s.get(cfg["url"], timeout=300)
    r.raise_for_status()
    data = r.content
    if cfg.get("zip_member"):  # workbook inside a zip (e.g. South Dakota's SDOILexport.zip)
        import zipfile
        data = zipfile.ZipFile(io.BytesIO(data)).read(cfg["zip_member"])
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    ws = wb[cfg["sheet"]] if cfg.get("sheet") else wb[wb.sheetnames[0]]
    it = ws.iter_rows(values_only=True)
    head: list[str] = []
    for h in next(it):
        h = str(h or "").strip() or f"COL{len(head) + 1}"
        base, k = h, 2
        while h in head:
            h, k = f"{base}_{k}", k + 1
        head.append(h)
    labels = {c: cfg.get("labels", {}).get(c, c.replace("_", " ").title()) for c in head}
    fmap = dict(cfg["fields"])
    seen: set[str] = set()
    for vals in it:
        row = {h: _cell(v) for h, v in zip(head, vals)}
        if not any(v not in (None, "") for v in row.values()):
            continue
        w = build_well(region, source, row, fmap, labels, None, None, source_url=cfg.get("page_url") or cfg.get("url"))
        if not w:
            continue
        fb = cfg.get("fallback_id_field")  # wells with no API, or an API shared by two rows
        if fb and (w.id.endswith(":unknown") or w.id in seen) and row.get(fb) not in (None, ""):
            w.native_id = f"{fb}-{row[fb]}"
            w.id = make_id(region, w.native_id)
        seen.add(w.id)
        if cfg.get("name_fields"):
            w.name = " ".join(str(row.get(f) or "").strip() for f in cfg["name_fields"]).strip() or w.name
        yield apply_codes(w, cfg)
