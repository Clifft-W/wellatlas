"""Monthly production history, stored pre-compressed and split by well.

Pipeline for each production source in the registry (adapter type "co_production"):
  1. For each year's file, a conditional GET (If-None-Match / If-Modified-Since).
     Unchanged files cost one tiny request and are not re-processed.
  2. A changed year is streamed and split into PROD_BUCKETS bucket files under
     data/cache/prod/<source>/<year>/<b>.json.gz (kept between runs by Actions cache).
  3. build_production() merges every year's bucket b into one gzip file
     data/out/prod/<source>/<b>.json.gz, deterministically (gzip mtime=0), so a
     bucket whose wells didn't change has identical bytes and is never re-uploaded.

Row layout per well: [yyyymm, sidetrack, formation, status, operator_index, *NUMERIC]
"""
from __future__ import annotations

import csv
import gzip
import io
import json
import logging
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any

import requests

from .adapters.arcgis import UA
from .schema import shard_of

log = logging.getLogger(__name__)
PROD_BUCKETS = 1024

CO_NUMERIC = ["DaysProduced", "OilProduced", "OilSales", "OilAdjustment", "OilGravity", "GasProduced", "GasSales",
              "GasBtuSales", "GasUsedOnLease", "GasSrinkage", "GasPressureTubing", "GasPressureCasing", "FlaredVented",
              "WaterProduced", "WaterPressureTubing", "WaterPressureCasing", "BOMInvent", "EOMInvent"]
CO_COLUMNS = [  # (key, label, unit) in row order
    ("ym", "Month", ""), ("sidetrack", "Sidetrack", ""), ("formation", "Formation", ""), ("status", "Status", ""),
    ("operator", "Operator", ""), ("days", "Days produced", "days"), ("oil", "Oil produced", "bbl"),
    ("oil_sales", "Oil sales", "bbl"), ("oil_adj", "Oil adjustment", "bbl"), ("gravity", "Oil gravity", "°API"),
    ("gas", "Gas produced", "mcf"), ("gas_sales", "Gas sales", "mcf"), ("gas_btu", "Gas BTU (sales)", "BTU/cf"),
    ("gas_lease", "Gas used on lease", "mcf"), ("gas_shrink", "Gas shrinkage", "mcf"),
    ("gas_p_tbg", "Gas tubing pressure", "psi"), ("gas_p_csg", "Gas casing pressure", "psi"),
    ("flared", "Flared / vented", "mcf"), ("water", "Water produced", "bbl"),
    ("water_p_tbg", "Water tubing pressure", "psi"), ("water_p_csg", "Water casing pressure", "psi"),
    ("bom", "Oil inventory, start of month", "bbl"), ("eom", "Oil inventory, end of month", "bbl"),
]


def _num(v: str | None) -> int | float | None:
    if v in (None, "", "NULL"):
        return None
    try:
        x = float(v)
    except ValueError:
        return None
    return int(x) if x.is_integer() else round(x, 3)


def _gz(obj: Any) -> bytes:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0, compresslevel=9) as g:  # mtime=0 => identical bytes
        g.write(raw)
    return buf.getvalue()


def fetch_if_changed(url: str, cache: Path, session: requests.Session) -> bytes | None:
    """Download url only if it changed since last time. Returns bytes, or None if unchanged/missing."""
    meta_p = cache / "http_meta.json"
    meta = json.loads(meta_p.read_text()) if meta_p.exists() else {}
    h = {}
    if url in meta:
        if meta[url].get("etag"):
            h["If-None-Match"] = meta[url]["etag"]
        if meta[url].get("last_modified"):
            h["If-Modified-Since"] = meta[url]["last_modified"]
    r = session.get(url, headers=h, timeout=600)
    if r.status_code == 304:
        return None
    if r.status_code == 404:
        log.info("not published (yet): %s", url)
        return None
    r.raise_for_status()
    meta[url] = {"etag": r.headers.get("ETag"), "last_modified": r.headers.get("Last-Modified")}
    meta_p.parent.mkdir(parents=True, exist_ok=True)
    meta_p.write_text(json.dumps(meta, indent=1))
    return r.content


def split_co_year(data: bytes, out_dir: Path) -> int:
    """Split one Colorado yearly file into bucket files of {well_id: {"ops": [...], "rows": [...]}}."""
    z = zipfile.ZipFile(io.BytesIO(data))
    name = next(n for n in z.namelist() if n.lower().endswith(".csv"))
    buckets: dict[int, dict[str, dict[str, Any]]] = defaultdict(dict)
    n = 0
    with z.open(name) as fh:
        for x in csv.DictReader(io.TextIOWrapper(fh, encoding="latin-1")):
            try:
                ym = int(x["ReportYear"]) * 100 + int(x["ReportMonth"])
            except (TypeError, ValueError):
                continue
            wid = f"US-CO:05-{x['ApiCountyCode'].strip()}-{x['ApiSequenceNumber'].strip()}"
            w = buckets[shard_of(wid, PROD_BUCKETS)].setdefault(wid, {"ops": [], "rows": []})
            op = (x.get("OpName") or "").strip()
            if op not in w["ops"]:
                w["ops"].append(op)
            w["rows"].append([ym, (x.get("ApiSidetrack") or "").strip(), (x.get("FormationCode") or "").strip(),
                              (x.get("WellStatus") or "").strip(), w["ops"].index(op)] + [_num(x.get(c)) for c in CO_NUMERIC])
            n += 1
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.json.gz"):
        old.unlink()
    for b, wells in buckets.items():
        (out_dir / f"{b}.json.gz").write_bytes(_gz(wells))
    return n


def sync_production(region: str, key: str, cfg: dict[str, Any], cache_root: Path,
                    session: requests.Session | None = None) -> dict[str, Any]:
    """Refresh changed years. Returns a status dict for the manifest."""
    s = session or requests.Session()
    s.headers.setdefault("User-Agent", UA)
    cache = cache_root / key.replace(":", "__")
    changed, rows = [], 0
    for year, url in sorted(cfg["year_urls"].items()):
        data = fetch_if_changed(url, cache, s)
        if data is None:
            continue
        n = split_co_year(data, cache / str(year))
        changed.append(year)
        rows += n
        log.info("%s %s: %d production rows", key, year, n)
    years = sorted(p.name for p in cache.iterdir() if p.is_dir()) if cache.exists() else []
    from datetime import date
    expected = [y for y in cfg["year_urls"] if int(y) < date.today().year]  # the current year's file may not exist yet
    missing = sorted(set(expected) - set(years))
    if missing:
        log.warning("%s: no data for years %s (download failed or file not found)", key, missing)
    return {"changed_years": changed, "rows_processed": rows, "years": years, "missing_years": missing}


def build_production(cache_root: Path, out_root: Path, key: str) -> dict[str, Any] | None:
    """Merge cached years into per-bucket gzip files. Returns manifest info or None if no data."""
    cache = cache_root / key.replace(":", "__")
    years = sorted(p for p in cache.iterdir() if p.is_dir()) if cache.exists() else []
    if not years:
        return None
    safe = key.replace(":", "__")
    out = out_root / "prod" / safe
    out.mkdir(parents=True, exist_ok=True)
    wells_with_data, first, last = 0, 999999, 0
    for b in range(PROD_BUCKETS):
        merged: dict[str, dict[str, Any]] = {}
        for ydir in years:
            p = ydir / f"{b}.json.gz"
            if not p.exists():
                continue
            for wid, w in json.loads(gzip.decompress(p.read_bytes())).items():
                m = merged.setdefault(wid, {"ops": [], "rows": []})
                remap = []
                for op in w["ops"]:
                    if op not in m["ops"]:
                        m["ops"].append(op)
                    remap.append(m["ops"].index(op))
                for r in w["rows"]:
                    m["rows"].append(r[:4] + [remap[r[4]]] + r[5:])
        if not merged:
            continue
        for w in merged.values():
            # A report can be revised in a later year's file: keep the last one received per month/sidetrack/formation
            dedup: dict[tuple, list] = {}
            for r in w["rows"]:
                dedup[(r[0], r[1], r[2])] = r
            w["rows"] = sorted(dedup.values(), key=lambda r: (r[0], r[1], r[2]))
            first = min(first, w["rows"][0][0])
            last = max(last, w["rows"][-1][0])
        wells_with_data += len(merged)
        (out / f"{b}.json.gz").write_bytes(_gz(merged))
    return {"path": f"prod/{safe}", "buckets": PROD_BUCKETS, "wells": wells_with_data,
            "first_month": first, "last_month": last, "years": [p.name for p in years],
            "columns": [{"key": k, "label": l, "unit": u} for k, l, u in CO_COLUMNS]}
