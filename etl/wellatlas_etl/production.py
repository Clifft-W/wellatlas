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


ND_COLUMNS = [
    ("ym", "Month", ""), ("sidetrack", "Sidetrack", ""), ("formation", "Pool", ""), ("status", "Status", ""),
    ("operator", "Operator", ""), ("days", "Days produced", "days"), ("oil", "Oil produced", "bbl"),
    ("oil_sales", "Oil runs (sold)", "bbl"), ("gas", "Gas produced", "mcf"), ("gas_sales", "Gas sold", "mcf"),
    ("flared", "Gas flared", "mcf"), ("water", "Water produced", "bbl"),
]
NM_COLUMNS = [  # New Mexico Tech's GO-TECH file has yearly totals per well (from OCD's C-115 reports)
    ("ym", "Year", ""), ("sidetrack", "Sidetrack", ""), ("formation", "Pool", ""), ("status", "Completion status", ""),
    ("operator", "Operator", ""), ("days", "Days produced", "days"), ("oil", "Oil produced", "bbl"),
    ("gas", "Gas produced", "mcf"), ("water", "Water produced", "bbl"), ("water_inj", "Water injected", "bbl"),
]
COLUMNS = {"co_production": CO_COLUMNS, "nd_production": ND_COLUMNS, "nm_production": NM_COLUMNS}
PERIOD = {"nm_production": "year"}  # default: month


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


def split_nd_month(data: bytes, out_dir: Path) -> int:
    """Split one North Dakota Monthly Production Report workbook (sheet 'Oil') into bucket files."""
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    ws = wb["Oil"] if "Oil" in wb.sheetnames else wb[wb.sheetnames[0]]
    it = ws.iter_rows(values_only=True)
    head = [str(h) for h in next(it)]
    ix = {h: i for i, h in enumerate(head)}
    buckets: dict[int, dict[str, dict[str, Any]]] = defaultdict(dict)
    n = 0
    for r in it:
        api, rd = r[ix["API_WELLNO"]], r[ix["ReportDate"]]
        if api is None or rd is None:
            continue
        a = str(int(api)).rjust(14, "0")
        wid = f"US-ND:{a[0:2]}-{a[2:5]}-{a[5:10]}-{a[10:12]}-{a[12:14]}"
        ym = rd.year * 100 + rd.month
        w = buckets[shard_of(wid, PROD_BUCKETS)].setdefault(wid, {"ops": [], "rows": []})
        op = str(r[ix["Company"]] or "").strip()
        if op not in w["ops"]:
            w["ops"].append(op)
        g = lambda c: _num(None if r[ix[c]] is None else str(r[ix[c]]))  # noqa: E731
        w["rows"].append([ym, "", str(r[ix["Pool"]] or "").strip(), "", w["ops"].index(op),
                          g("Days"), g("Oil"), g("Runs"), g("Gas"), g("GasSold"), g("Flared"), g("Wtr")])
        n += 1
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.json.gz"):
        old.unlink()
    for b, wells in buckets.items():
        (out_dir / f"{b}.json.gz").write_bytes(_gz(wells))
    return n


def nd_monthly_files(index_url: str, session: requests.Session) -> dict[str, str]:
    """Discover North Dakota's monthly Excel files from its index page (new months appear monthly)."""
    import re
    html = session.get(index_url, timeout=120).text
    base = index_url.rsplit("/", 1)[0] + "/mpr/"
    return {f"{y}_{m}": base + fn for y, m, fn in
            re.findall(r'year: "(\d{4})", month: "(\d{2})", fileName: "([^"]+\.xlsx)"', html)}


def split_nm_gotech(data: bytes, out_dir: Path) -> int:
    """Split GO-TECH's AllWells.zip (an Access database, refreshed daily) into one cache folder per
    year (out_dir.parent/<year>), so years that later drop out of GO-TECH's rolling window are kept."""
    import re
    import tempfile
    from access_parser import AccessParser
    z = zipfile.ZipFile(io.BytesIO(data))
    name = next(n for n in z.namelist() if n.lower().endswith(".mdb"))
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / "w.mdb"
        path.write_bytes(z.read(name))
        t = AccessParser(str(path)).parse_table("AllWells")
    cols = list(t)
    years = sorted({int(m.group(1)) for c in cols if (m := re.fullmatch(r"oil_prod_(\d{4})", c))})
    per_year: dict[int, dict[int, dict[str, dict[str, Any]]]] = {y: defaultdict(dict) for y in years}
    n = 0
    clean = lambda v: str(v).strip() if v is not None else ""  # noqa: E731
    for i in range(len(t["API"])):
        api = re.sub(r"\D", "", clean(t["API"][i]))
        if len(api) < 10:
            continue
        wid = f"US-NM:{api[0:2]}-{api[2:5]}-{api[5:10]}"
        op = clean(t["OPERATOR"][i])
        for y in years:
            vals = [t[f"{k}_{y}"][i] for k in ("days_prod", "oil_prod", "gas_prod", "water_prod", "water_inj")]
            if all(v in (None, 0) for v in vals):
                continue
            w = per_year[y][shard_of(wid, PROD_BUCKETS)].setdefault(wid, {"ops": [op], "rows": []})
            w["rows"].append([y * 100, "", clean(t["ONE_PRODUCING_POOL_NAME"][i]), clean(t["COMPL_STATUS"][i]), 0]
                             + [_num(None if v is None else str(v)) for v in vals])
            n += 1
    for y, buckets in per_year.items():
        d = out_dir.parent / str(y)
        d.mkdir(parents=True, exist_ok=True)
        for old in d.glob("*.json.gz"):
            old.unlink()
        for b, wells in buckets.items():
            (d / f"{b}.json.gz").write_bytes(_gz(wells))
    return n


SPLITTERS = {"co_production": split_co_year, "nd_production": split_nd_month, "nm_production": split_nm_gotech}


def sync_production(region: str, key: str, cfg: dict[str, Any], cache_root: Path,
                    session: requests.Session | None = None) -> dict[str, Any]:
    """Refresh changed years. Returns a status dict for the manifest."""
    s = session or requests.Session()
    s.headers.setdefault("User-Agent", UA)
    cache = cache_root / key.replace(":", "__")
    files = cfg.get("year_urls") or ({"all": cfg["url"]} if cfg.get("url") else nd_monthly_files(cfg["index_url"], s))
    split = SPLITTERS[cfg["type"]]
    changed, rows = [], 0
    for name, url in sorted(files.items()):
        data = fetch_if_changed(url, cache, s)
        if data is None:
            continue
        n = split(data, cache / str(name))
        changed.append(name)
        rows += n
        log.info("%s %s: %d production rows", key, name, n)
    years = sorted(p.name for p in cache.iterdir() if p.is_dir()) if cache.exists() else []
    from datetime import date
    # the current year's file may not exist yet (yearly sources); monthly sources are discovered, so all are expected
    expected = [] if cfg.get("url") else [y for y in files if not cfg.get("year_urls") or int(y) < date.today().year]
    missing = sorted(set(expected) - set(years))
    if missing:
        log.warning("%s: no data for years %s (download failed or file not found)", key, missing)
    return {"changed_years": changed, "rows_processed": rows, "years": years, "missing_years": missing}


def build_production(cache_root: Path, out_root: Path, key: str, kind: str = "co_production") -> dict[str, Any] | None:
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
            "period": PERIOD.get(kind, "month"),
            "columns": [{"key": k, "label": l, "unit": u} for k, l, u in COLUMNS[kind]]}
