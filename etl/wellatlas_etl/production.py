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
import time
import re
import logging
import zipfile
from collections import defaultdict
from pathlib import Path
from typing import Any

import requests

from .adapters.arcgis import UA
from .schema import make_id, shard_of

log = logging.getLogger(__name__)
PROD_BUCKETS = 1024
_t = __import__("datetime").date.today()
NOW_YM = _t.year * 100 + _t.month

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
MT_COLUMNS = [
    ("ym", "Month", ""), ("sidetrack", "Sidetrack", ""), ("formation", "Formation", ""), ("status", "Lease / unit", ""),
    ("operator", "Operator", ""), ("days", "Days produced", "days"), ("oil", "Oil + condensate", "bbl"),
    ("gas", "Gas produced", "mcf"), ("water", "Water produced", "bbl"),
]
AB_COLUMNS = [
    ("ym", "Month", ""), ("sidetrack", "UWI event", ""), ("formation", "Reporting facility", ""), ("status", "Facility type", ""),
    ("operator", "Operator", ""), ("hours", "Hours on", "h"), ("oil", "Oil produced", "m³"), ("cond", "Condensate produced", "m³"),
    ("gas", "Gas produced", "e³m³"), ("water", "Water produced", "m³"), ("water_inj", "Water injected", "m³"),
    ("gas_inj", "Gas injected", "e³m³"), ("vent", "Gas vented", "e³m³"), ("flared", "Gas flared", "e³m³"),
]
BC_COLUMNS = [
    ("ym", "Month", ""), ("sidetrack", "Completion event", ""), ("formation", "Formation / pool", ""), ("status", "Area", ""),
    ("operator", "Operator", ""), ("days", "Days produced", "days"), ("oil", "Oil produced", "m³"),
    ("cond", "Condensate produced", "m³"), ("gas", "Gas produced", "e³m³"), ("water", "Water produced", "m³"),
]
NL_COLUMNS = [
    ("ym", "Month", ""), ("sidetrack", "Sidetrack", ""), ("formation", "Field", ""), ("status", "Status", ""),
    ("operator", "Operator", ""), ("days", "Days", "days"), ("oil", "Oil produced", "Sm³"), ("cond", "Condensate produced", "Sm³"),
    ("gas", "Gas produced", "10³ Sm³"), ("water", "Water produced", "Sm³"),
]
NY_COLUMNS = [
    ("ym", "Year", ""), ("sidetrack", "Sidetrack", ""), ("formation", "Producing formation", ""), ("status", "Status that year", ""),
    ("operator", "Operator", ""), ("months", "Months producing", "months"), ("oil", "Oil produced", "bbl"),
    ("gas", "Gas produced", "mcf"), ("water", "Water produced", "bbl"),
]
OH_COLUMNS = [
    ("ym", "Year", ""), ("sidetrack", "Sidetrack", ""), ("formation", "Well name and number", ""), ("status", "Quarters reported", ""),
    ("operator", "Owner", ""), ("days", "Days in production", "days"), ("oil", "Oil produced", "bbl"),
    ("gas", "Gas produced", "mcf"), ("water", "Brine produced", "bbl"),
]
OCS_COLUMNS = [
    ("ym", "Month", ""), ("sidetrack", "Completion", ""), ("formation", "Field", ""), ("status", "Well status code", ""),
    ("operator", "Operator", ""), ("days", "Days produced", "days"), ("oil", "Oil produced", "bbl"),
    ("gas", "Gas produced", "mcf"), ("water", "Water produced", "bbl"), ("water_inj", "Injected", "bbl"),
]
KS_COLUMNS = [
    ("ym", "Month", ""), ("sidetrack", "Lease ID (O oil / G gas)", ""), ("formation", "Producing zone", ""),
    ("status", "Lease (whole-lease total)", ""), ("operator", "Operator", ""), ("days", "Days produced", "days"),
    ("oil", "Oil, whole lease", "bbl"), ("gas", "Gas, whole lease", "mcf"), ("water", "Water produced", "bbl"),
]
MI_COLUMNS = [
    ("ym", "Month", ""), ("sidetrack", "PRU number", ""), ("formation", "Producing formation", ""),
    ("status", "Production reporting unit (whole-unit total)", ""), ("operator", "Reporting operator", ""),
    ("days", "Days produced", "days"), ("oil", "Oil + condensate, whole unit", "bbl"),
    ("gas", "Gas sold, whole unit", "mcf"), ("water", "Water, whole unit", "bbl"),
]
SD_COLUMNS = [
    ("ym", "Month", ""), ("sidetrack", "Enhanced recovery unit", ""), ("formation", "Field", ""), ("status", "Reported status", ""),
    ("operator", "Reporting operator", ""), ("days", "Days produced", "days"), ("oil", "Oil produced", "bbl"),
    ("gas", "Gas produced (total)", "mcf"), ("water", "Water produced", "bbl"),
]
UT_COLUMNS = [
    ("ym", "Month", ""), ("sidetrack", "Wellbore", ""), ("formation", "Producing formation", ""), ("status", "Reported status / type", ""),
    ("operator", "Reporting operator", ""), ("days", "Days produced", "days"), ("oil", "Oil produced", "bbl"),
    ("gas", "Gas produced", "mcf"), ("water", "Water produced", "bbl"),
]
FL_COLUMNS = [
    ("ym", "Month", ""), ("sidetrack", "Permit", ""), ("formation", "Field", ""), ("status", "Reported status", ""),
    ("operator", "County", ""), ("days", "Days on", "days"), ("oil", "Oil produced", "bbl"),
    ("gas", "Gas produced (units as reported by DEP)", ""), ("water", "Water produced", "bbl"),
]
WV_COLUMNS = [
    ("ym", "Month", ""), ("sidetrack", "Reporting operator", ""), ("formation", "Well type", ""), ("status", "County", ""),
    ("operator", "Operator", ""), ("days", "Days produced", "days"), ("oil", "Oil", "bbl"),
    ("gas", "Gas", "mcf"), ("water", "Water", "bbl"),
]
BR_COLUMNS = [
    ("ym", "Month", ""), ("sidetrack", "Production facility", ""), ("formation", "Field", ""), ("status", "Environment (land, sea, pre-salt)", ""),
    ("operator", "Operator", ""), ("days", "Days produced", "days"), ("oil", "Oil + condensate (from ANP's daily average)", "bbl"),
    ("gas", "Gas (from ANP's daily average)", "mcf"), ("water", "Water (from ANP's daily average)", "bbl"),
]
COLUMNS = {"br_production": BR_COLUMNS, "wv_production": WV_COLUMNS, "fl_production": FL_COLUMNS, "ut_production": UT_COLUMNS, "sd_production": SD_COLUMNS, "mi_production": MI_COLUMNS, "ks_production": KS_COLUMNS, "ocs_production": OCS_COLUMNS, "oh_production": OH_COLUMNS, "ny_production": NY_COLUMNS, "nl_production": NL_COLUMNS, "bc_production": BC_COLUMNS, "ab_production": AB_COLUMNS, "co_production": CO_COLUMNS, "nd_production": ND_COLUMNS, "nm_production": NM_COLUMNS,
           "mt_production": MT_COLUMNS}
PERIOD = {"nm_production": "year", "ny_production": "year", "oh_production": "year"}  # default: month
BASIS = {"ks_production": "lease", "mi_production": "lease"}  # default: well. "lease": every well on a lease shows the lease's totals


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
    for attempt in range(3):  # a dropped connection mid-download (IncompleteRead) usually works on a retry
        try:
            r = session.get(url, headers=h, timeout=600)
            break
        except (requests.ConnectionError, requests.exceptions.ChunkedEncodingError):
            if attempt == 2:
                raise
            log.warning("download interrupted, retrying: %s", url)
            time.sleep(10 * (attempt + 1))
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


def forget(url: str, cache: Path) -> None:
    meta_p = cache / "http_meta.json"
    if meta_p.exists():
        meta = json.loads(meta_p.read_text())
        meta.pop(url, None)
        meta_p.write_text(json.dumps(meta, indent=1))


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


def split_mt(data: bytes, out_dir: Path) -> int:
    """Split a Montana BOGC production zip (MT_HistoricalWellProduction.tab or MT_Update_Production_Well.tab)."""
    z = zipfile.ZipFile(io.BytesIO(data))
    # historical: MT_HistoricalWellProduction.tab; monthly: MT_Update_Production_Well.tab (skip PRU/lease and well-list files)
    name = next(n for n in z.namelist() if n.lower().endswith(".tab") and "production" in n.lower()
                and "pru" not in n.lower() and "welllist" not in n.lower().replace("_", ""))
    buckets: dict[int, dict[str, dict[str, Any]]] = defaultdict(dict)
    n = 0
    with z.open(name) as fh:
        for x in csv.DictReader(io.TextIOWrapper(fh, encoding="latin-1"), delimiter="\t"):
            api, rd = (x.get("API_WellNo") or "").strip(), (x.get("Rpt_Date") or "").strip()
            try:
                mo, _, yr = rd.split("/")
                ym = int(yr) * 100 + int(mo)
            except ValueError:
                continue
            if not api:
                continue
            wid = f"US-MT:{api}"
            w = buckets[shard_of(wid, PROD_BUCKETS)].setdefault(wid, {"ops": [], "rows": []})
            op = (x.get("CoName") or "").strip()
            if op not in w["ops"]:
                w["ops"].append(op)
            w["rows"].append([ym, "", (x.get("Formation") or "").strip(), (x.get("Lease_Unit") or "").strip(),
                              w["ops"].index(op), _num(x.get("DAYS_PROD")), _num(x.get("BBLS_OIL_COND")),
                              _num(x.get("MCF_GAS")), _num(x.get("BBLS_WTR"))])
            n += 1
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.json.gz"):
        old.unlink()
    for b, wells in buckets.items():
        (out_dir / f"{b}.json.gz").write_bytes(_gz(wells))
    return n


def ab_uwi(compact: str) -> str | None:
    """Petrinex '100010206504W400' -> ST37 '00/01-02-065-04W4/0'."""
    c = compact.strip()
    if len(c) != 16 or c[0] != "1":
        return None
    return f"{c[1:3]}/{c[3:5]}-{c[5:7]}-{c[7:10]}-{c[10:12]}{c[12:14]}/{c[15]}"


_AB_MAP: dict[str, str] = {}


def _ab_wells(data_root: Path) -> dict[str, str]:
    """UWI -> WellAtlas id for Alberta, from the wells file synced just before (every drilling event of a licence)."""
    if not _AB_MAP:
        raw = data_root / "raw" / "CA-AB__wells.ndjson"
        if raw.exists():
            with raw.open(encoding="utf-8") as fh:
                for line in fh:
                    r = json.loads(line)
                    rel = r.get("related") or {}
                    for u in ([r.get("native_id")]
                              + [e.get("Well_UWI") for e in rel.get("Drilling events (bottom holes)", {}).get("rows", [])]
                              + [e.get("Prod_String_UWI") for e in rel.get("Production strings", {}).get("rows", [])]):
                        if u:
                            _AB_MAP.setdefault(str(u), r["id"])
                            _AB_MAP.setdefault(str(u).rsplit("/", 1)[0], r["id"])  # same location, any event
            _AB_MAP["__loaded__"] = "1"
        else:
            log.warning("Alberta wells file not found; production will use UWI-based ids only")
    return _AB_MAP


AB_PRODUCTS = {("PROD", "OIL"): 6, ("PROD", "COND"): 7, ("PROD", "GAS"): 8, ("PROD", "WATER"): 9,
               ("INJ", "WATER"): 10, ("INJ", "GAS"): 11, ("VENT", "GAS"): 12, ("FLARE", "GAS"): 13}


def split_ab_month(data: bytes, out_dir: Path) -> int:
    """Split one Petrinex Alberta Conventional Volumetric month (zip in zip, CSV) into bucket files.
    Only rows whose From/To is a well (type WI) are kept; volumes are summed per well and month."""
    from .schema import make_id
    wells_map = _ab_wells(out_dir.parents[3])
    z = zipfile.ZipFile(io.BytesIO(data))
    inner = z.read(z.namelist()[0])
    if inner[:2] == b"PK":
        z2 = zipfile.ZipFile(io.BytesIO(inner))
        inner = z2.read(next(n for n in z2.namelist() if n.lower().endswith(".csv")))
    acc: dict[tuple[str, str], list[Any]] = {}
    for x in csv.DictReader(io.StringIO(inner.decode("latin-1"))):
        if x.get("FromToIDType") != "WI":
            continue
        col = AB_PRODUCTS.get((x.get("ActivityID") or "", x.get("ProductID") or ""))
        hours = _num(x.get("Hours"))
        if col is None and hours is None:
            continue
        uwi = ab_uwi(x.get("FromToIDIdentifier") or "")
        if not uwi:
            continue
        wid = wells_map.get(uwi) or wells_map.get(uwi.rsplit("/", 1)[0]) or make_id("CA-AB", uwi)
        y, m = (x.get("ProductionMonth") or "0-0").split("-")[:2]
        key = (wid, uwi + "|" + (x.get("ReportingFacilityID") or ""))
        row = acc.get(key)
        if row is None:
            row = acc[key] = [int(y) * 100 + int(m), uwi.rsplit("/", 1)[0], (x.get("ReportingFacilityName") or "").strip(),
                              (x.get("ReportingFacilitySubTypeDesc") or "").strip(), (x.get("OperatorName") or "").strip()] + [None] * 9
        if hours is not None:
            row[5] = max(row[5] or 0, hours)
        if col is not None:
            v = _num(x.get("Volume"))
            if v is not None:
                row[col] = round((row[col] or 0) + v, 3)
    buckets: dict[int, dict[str, dict[str, Any]]] = defaultdict(dict)
    for (wid, _), row in acc.items():
        w = buckets[shard_of(wid, PROD_BUCKETS)].setdefault(wid, {"ops": [], "rows": []})
        if row[4] not in w["ops"]:
            w["ops"].append(row[4])
        row[4] = w["ops"].index(row[4])
        w["rows"].append(row)
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.json.gz"):
        old.unlink()
    for b, wells in buckets.items():
        (out_dir / f"{b}.json.gz").write_bytes(_gz(wells))
    return len(acc)


def ab_monthly_files(cfg: dict[str, Any], cache: Path) -> dict[str, str]:
    """Petrinex keeps a rolling window (2022-01 onward when checked). It sends no ETag, so: fetch a month
    once, and re-fetch only the latest 3 months, at most weekly (operators amend recent months)."""
    import datetime as _dt
    today = _dt.date.today()
    first = cfg.get("first_month", "2022-01")
    y, m = map(int, first.split("-"))
    months = []
    while (y, m) <= (today.year, today.month):
        months.append(f"{y:04d}-{m:02d}")
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    stamp_p = cache / "fetched.json"
    stamps = json.loads(stamp_p.read_text()) if stamp_p.exists() else {}
    have = sorted(p.name for p in cache.iterdir() if p.is_dir()) if cache.exists() else []
    latest = have[-1] if have else None
    want = {}
    for mo in months:
        d = mo.replace("-", "_")
        recent = latest is not None and d >= _shift(latest, -2)
        age = (today - _dt.date.fromisoformat(stamps[mo])).days if mo in stamps else 999
        if d not in have or (recent and age >= 7) or (latest is not None and d > latest):
            want[d] = cfg["url_template"].format(month=mo)
    return want


def _shift(ym_dir: str, k: int) -> str:
    y, m = map(int, ym_dir.split("_"))
    m += k
    while m < 1:
        y, m = y - 1, m + 12
    return f"{y:04d}_{m:02d}"


def split_bc(data: bytes, out_dir: Path) -> int:
    """Split BCER's prod_csv.zip (zone_prd.csv: every zone's monthly volumes since 1954) into bucket files."""
    z = zipfile.ZipFile(io.BytesIO(data))
    name = next(n for n in z.namelist() if n.lower() == "zone_prd.csv")
    buckets: dict[int, dict[str, dict[str, Any]]] = defaultdict(dict)
    n = 0
    with z.open(name) as fh:
        text = io.TextIOWrapper(fh, encoding="latin-1")
        next(text)  # title line: "ZONE_PRD FILE"
        for x in csv.DictReader(text):
            x = {k.strip(): v for k, v in x.items() if k}
            wa, per = (x.get("Wa_num") or "").strip(), (x.get("Prod_period") or "").strip()
            if not wa or len(per) != 6 or not per.isdigit():
                continue
            wid = f"CA-BC:{wa}"
            w = buckets[shard_of(wid, PROD_BUCKETS)].setdefault(wid, {"ops": [""], "rows": []})
            zone = "-".join(v for v in ((x.get("Formtn_code") or "").strip(), (x.get("Pool_seq") or "").strip()) if v)
            w["rows"].append([int(per), (x.get("Compltn_event_seq") or "").strip(), zone, (x.get("Area_code") or "").strip(), 0,
                              _num(x.get("Prod_days")), _num(x.get("Oil_prod_vol (m3)")), _num(x.get("Cond_prod_vol (m3)")),
                              _num(x.get("Gas_prod_vol (e3m3)")), _num(x.get("Water_prod_vol (m3)"))])
            n += 1
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.json.gz"):
        old.unlink()
    for b, wells in buckets.items():
        (out_dir / f"{b}.json.gz").write_bytes(_gz(wells))
    return n


MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
NL_PRODUCTS = {"Oil": 6, "Condensate": 7, "Gas": 8, "Water": 9}


def _nl_norm(name: str) -> str:
    n = name.upper().strip().replace("-SIDETRACK", "-S")
    return re.sub(r"[^A-Z0-9]", "", n)


def _sync_nl(key: str, cfg: dict[str, Any], cache: Path, s: requests.Session) -> dict[str, Any]:
    """NLOG datacenter: monthly production per borehole and product since 2003 (four POSTs, weekly)."""
    import datetime as _dt
    stamp_p = cache / "fetched.json"
    out = cache / "all"
    if stamp_p.exists() and out.exists():
        age = (_dt.date.today() - _dt.date.fromisoformat(json.loads(stamp_p.read_text())["date"])).days
        if age < cfg.get("refresh_days", 7):
            return {"changed_years": [], "rows_processed": 0, "years": ["all"], "missing_years": []}
    names: dict[str, str] = {}
    raw = cache.parents[2] / "raw" / "NL__wells.ndjson"
    if raw.exists():
        with raw.open(encoding="utf-8") as fh:
            for line in fh:
                r = json.loads(line)
                for v in (r.get("name"), r.get("native_id")):
                    if v:
                        names.setdefault(_nl_norm(v), r["id"])
    from .schema import make_id
    acc: dict[tuple[str, int], list[Any]] = {}
    ops: dict[str, list[str]] = {}
    year_end = _dt.date.today().year
    for product, col in NL_PRODUCTS.items():
        r = s.post(cfg["url"], json={"yearStart": cfg.get("first_year", 2003), "yearEnd": year_end,
                                     "product": product, "production": "Produced"}, timeout=300)
        r.raise_for_status()
        for x in r.json():
            wn = (x.get("wellNm") or "").strip()
            if not wn:
                continue
            wid = names.get(_nl_norm(wn)) or make_id("NL", wn)
            op = (x.get("operatorNm") or "").strip()
            ol = ops.setdefault(wid, [])
            if op not in ol:
                ol.append(op)
            for i, mo in enumerate(MONTHS):
                v = x.get(mo)
                if v in (None, 0, 0.0):
                    continue
                ym = int(x["year"]) * 100 + i + 1
                row = acc.setdefault((wid, ym), [ym, "", (x.get("fieldNm") or "").strip(), "", ol.index(op), None, None, None, None, None])
                row[col] = round((row[col] or 0) + float(v), 3)
        time.sleep(1)
    buckets: dict[int, dict[str, dict[str, Any]]] = defaultdict(dict)
    for (wid, _), row in acc.items():
        buckets[shard_of(wid, PROD_BUCKETS)].setdefault(wid, {"ops": ops[wid], "rows": []})["rows"].append(row)
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.json.gz"):
        old.unlink()
    for b, wells in buckets.items():
        (out / f"{b}.json.gz").write_bytes(_gz(wells))
    stamp_p.write_text(json.dumps({"date": _dt.date.today().isoformat()}))
    log.info("%s: %d well-months for %d wells (%d matched to the map)", key, len(acc),
             len(ops), sum(1 for w in ops if not w.startswith("NL:") or w in names.values()))
    return {"changed_years": ["all"], "rows_processed": len(acc), "years": ["all"], "missing_years": []}


def _sync_ny(key: str, cfg: dict[str, Any], cache: Path, s: requests.Session) -> dict[str, Any]:
    """New York DEC annual production per well (Socrata datasets: 1985-2000 and 2001 onward). Weekly."""
    import datetime as _dt
    from .adapters.socrata import rows as socrata_rows
    stamp_p, out = cache / "fetched.json", cache / "all"
    if stamp_p.exists() and out.exists():
        age = (_dt.date.today() - _dt.date.fromisoformat(json.loads(stamp_p.read_text())["date"])).days
        if age < cfg.get("refresh_days", 7):
            return {"changed_years": [], "rows_processed": 0, "years": ["all"], "missing_years": []}
    buckets: dict[int, dict[str, dict[str, Any]]] = defaultdict(dict)
    n = 0
    for ds in cfg["datasets"]:  # [{"url":..., "map": {api, year, oil, gas, water, months, form, status, op, sidetrack}}]
        m = ds["map"]
        for x in socrata_rows(ds["url"], s):
            api, yr = str(x.get(m["api"]) or "").strip(), str(x.get(m["year"]) or "").strip()
            if len(api) < 10 or not yr.isdigit():
                continue
            wid = f"US-NY:{api}"
            w = buckets[shard_of(wid, PROD_BUCKETS)].setdefault(wid, {"ops": [], "rows": []})
            op = str(x.get(m["op"]) or "").strip()
            if op not in w["ops"]:
                w["ops"].append(op)
            w["rows"].append([int(yr) * 100, str(x.get(m.get("sidetrack", "")) or "").strip(), str(x.get(m["form"]) or "").strip(),
                              str(x.get(m["status"]) or "").strip(), w["ops"].index(op), _num(x.get(m["months"])),
                              _num(x.get(m["oil"])) if m.get("oil") else None, _num(x.get(m["gas"])), _num(x.get(m["water"])) if m.get("water") else None])
            n += 1
        time.sleep(1)
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.json.gz"):
        old.unlink()
    for b, wells in buckets.items():
        (out / f"{b}.json.gz").write_bytes(_gz(wells))
    stamp_p.write_text(json.dumps({"date": _dt.date.today().isoformat()}))
    return {"changed_years": ["all"], "rows_processed": n, "years": ["all"], "missing_years": []}


def _mi_date(v: str) -> int | None:
    """'3/1/2009 12:00:00 AM' -> 200903"""
    d = (v or "").split(" ")[0].split("/")
    return int(d[2]) * 100 + int(d[0]) if len(d) == 3 and d[0].isdigit() and d[2].isdigit() else None


def _sync_mi(key: str, cfg: dict[str, Any], cache: Path, s: requests.Session) -> dict[str, Any]:
    """Michigan EGLE Data Miner: monthly production per production reporting unit (PRU, 1997 on) plus a
    PRU-to-well table with connection dates. Each well gets its PRU's totals for the months it was
    connected, labeled as whole-unit totals. Weekly."""
    import datetime as _dt
    import tempfile
    stamp_p, out = cache / "fetched.json", cache / "all"
    if stamp_p.exists() and out.exists():
        age = (_dt.date.today() - _dt.date.fromisoformat(json.loads(stamp_p.read_text())["date"])).days
        if age < cfg.get("refresh_days", 7):
            return {"changed_years": [], "rows_processed": 0, "years": ["all"], "missing_years": []}
    r = s.get(cfg["wells_url"], timeout=600)
    r.raise_for_status()
    links: dict[str, list[tuple[str, int, int]]] = defaultdict(list)  # PRU -> (well id, from ym, to ym)
    for x in csv.DictReader(io.StringIO(r.content.decode("utf-8-sig", "replace"))):
        api = (x.get("API_WellNo") or "").strip()
        if len(api) >= 10:
            links[(x.get("PRUNumber") or "").strip()].append(
                (f"US-MI:{api}", _mi_date(x.get("DateStart", "")) or 0, _mi_date(x.get("DateEnd", "")) or 999999))
    sizes = {pru: len(ws) for pru, ws in links.items()}
    buckets: dict[int, dict[str, dict[str, Any]]] = defaultdict(dict)
    n = 0
    with tempfile.TemporaryFile() as tmp:  # ~0.5 GB: stream to disk, not memory
        with s.get(cfg["url"], timeout=1800, stream=True) as rr:
            rr.raise_for_status()
            for chunk in rr.iter_content(1 << 20):
                tmp.write(chunk)
        tmp.seek(0)
        for x in csv.DictReader(io.TextIOWrapper(tmp, encoding="utf-8-sig", errors="replace")):
            ym = _mi_date(x.get("rptdate", ""))
            pru = (x.get("PRUNumber") or "").strip()
            if not ym or pru not in links or ym > NOW_YM:
                continue
            oil = sum(v for v in (_num(x.get("oilprod")), _num(x.get("condprod"))) if v is not None)
            label = f"{(x.get('PRUName') or '').strip()} ({sizes[pru]} well{'s' if sizes[pru] != 1 else ''} in unit)"
            op = (x.get("entityname") or x.get("CurrentOpName") or "").strip()
            for wid, a, b in links[pru]:
                if not a <= ym <= b:
                    continue
                w = buckets[shard_of(wid, PROD_BUCKETS)].setdefault(wid, {"ops": [], "rows": []})
                if op not in w["ops"]:
                    w["ops"].append(op)
                w["rows"].append([ym, pru, (x.get("ProdForm") or "").strip(), label, w["ops"].index(op), None,
                                  oil, _num(x.get("gassold")), _num(x.get("wtrprod"))])
                n += 1
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.json.gz"):
        old.unlink()
    for b, wells in buckets.items():
        (out / f"{b}.json.gz").write_bytes(_gz(wells))
    stamp_p.write_text(json.dumps({"date": _dt.date.today().isoformat()}))
    return {"changed_years": ["all"], "rows_processed": n, "years": ["all"], "missing_years": []}


def split_oh_year(data: bytes, out_dir: Path) -> int:
    """ODNR yearly 'Horizontal and Vertical Production' workbook: one row per well (vertical) or per
    quarter (horizontal); summed to one row per well and year."""
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True)
    it = wb[wb.sheetnames[0]].iter_rows(values_only=True)
    head = [str(h or "").strip().lower() for h in next(it)]
    ix = lambda *names: next(i for i, h in enumerate(head) if any(h.startswith(n) for n in names))  # noqa: E731
    c_api, c_yr, c_q, c_own = ix("api"), ix("production year", "year"), ix("quarter"), ix("owner")
    c_nm, c_oil, c_gas, c_wat, c_days = ix("well name"), ix("oil"), ix("gas"), ix("brine", "water"), ix("days")
    acc: dict[tuple[str, int], list[Any]] = {}
    ops: dict[str, list[str]] = {}
    for r in it:
        if not r or r[c_api] in (None, ""):
            continue
        api = re.sub(r"\D", "", str(r[c_api]).split(".")[0])
        if len(api) < 10 or not str(r[c_yr] or "").strip().isdigit():
            continue
        api = api.ljust(14, "0")
        wid, yr = f"US-OH:{api}", int(r[c_yr])
        op = str(r[c_own] or "").strip()
        ol = ops.setdefault(wid, [])
        if op not in ol:
            ol.append(op)
        row = acc.get((wid, yr))
        if row is None:
            row = acc[(wid, yr)] = [yr * 100, "", str(r[c_nm] or "").strip(), "", ol.index(op), 0, 0, 0, 0]
        q = str(r[c_q] or "").strip()
        if q not in ("", "n/a"):
            row[3] = ",".join(sorted(set(filter(None, row[3].split(","))) | {f"Q{q}"}))
        for col, c in ((5, c_days), (6, c_oil), (7, c_gas), (8, c_wat)):
            v = _num(None if r[c] is None else str(r[c]))
            if v is not None:
                row[col] = round(row[col] + v, 3)
    buckets: dict[int, dict[str, dict[str, Any]]] = defaultdict(dict)
    for (wid, _), row in acc.items():
        buckets[shard_of(wid, PROD_BUCKETS)].setdefault(wid, {"ops": ops[wid], "rows": []})["rows"].append(row)
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.json.gz"):
        old.unlink()
    for b, wells in buckets.items():
        (out_dir / f"{b}.json.gz").write_bytes(_gz(wells))
    return len(acc)


def split_ocs_ogora(data: bytes, out_dir: Path) -> int:
    """BSEE OGOR-A (one zipped, quoted delimited text per year): monthly oil, gas, water and injection per
    completion, keyed by the 12-digit API (with sidetrack) that the borehole file uses too."""
    z = zipfile.ZipFile(io.BytesIO(data))
    name = next(n for n in z.namelist() if n.lower().endswith(".txt"))
    buckets: dict[int, dict[str, dict[str, Any]]] = defaultdict(dict)
    n = 0
    with z.open(name) as fh:
        for x in csv.reader(io.TextIOWrapper(fh, encoding="latin-1")):
            if len(x) < 16:
                continue
            api, ym = x[8].strip(), x[2].strip()
            if len(api) < 10 or len(ym) != 6 or not ym.isdigit():
                continue
            wid = f"US-OCS:{api}"
            w = buckets[shard_of(wid, PROD_BUCKETS)].setdefault(wid, {"ops": [], "rows": []})
            op = x[12].strip()
            if op not in w["ops"]:
                w["ops"].append(op)
            w["rows"].append([int(ym), x[1].strip(), x[13].strip(), x[9].strip(), w["ops"].index(op),
                              _num(x[3]), _num(x[5]), _num(x[6]), _num(x[7]), _num(x[14])])
            n += 1
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.json.gz"):
        old.unlink()
    for b, wells in buckets.items():
        (out_dir / f"{b}.json.gz").write_bytes(_gz(wells))
    return n


_KS_IDS: set[str] = set()


def _ks_ids(data_root: Path) -> set[str]:
    """Kansas well ids from the wells file synced just before (some carry a -0001 style event suffix)."""
    if not _KS_IDS:
        raw = data_root / "raw" / "US-KS__wells.ndjson"
        if raw.exists():
            with raw.open(encoding="utf-8") as fh:
                for line in fh:
                    i = line.find('"id": "')
                    if i >= 0:
                        _KS_IDS.add(line[i + 7:line.index('"', i + 7)])
        _KS_IDS.add("__loaded__")
    return _KS_IDS


def split_ks_leases(data: bytes, out_dir: Path) -> int:
    """KGS oil_leases_*/gas_leases_* archives: monthly production per lease, each row listing the API numbers
    of the lease's wells. Kansas reports by lease, so each well gets its whole lease's volumes, labeled as such."""
    ids = _ks_ids(out_dir.parents[3])
    z = zipfile.ZipFile(io.BytesIO(data))
    name = next(n for n in z.namelist() if n.lower().endswith(".txt"))
    buckets: dict[int, dict[str, dict[str, Any]]] = defaultdict(dict)
    n = 0
    with z.open(name) as fh:
        rd = csv.reader(io.TextIOWrapper(fh, encoding="latin-1"))
        head = next(rd)
        ix = {h: i for i, h in enumerate(head)}
        c_kid, c_lease, c_api, c_zone, c_op = ix["LEASE_KID"], ix["LEASE"], ix["API_NUMBER"], ix["PRODUCING_ZONE"], ix["OPERATOR"]
        c_my, c_prod, c_wells, c_vol = ix["MONTH-YEAR"], ix["PRODUCT"], ix["WELLS"], ix["PRODUCTION"]
        for x in rd:
            if len(x) <= c_vol:
                continue
            mo, _, yr = x[c_my].partition("-")
            if not (mo.isdigit() and yr.isdigit()) or not 1 <= int(mo) <= 12:
                continue  # yearly summary rows use month 0
            ym, prod = int(yr) * 100 + int(mo), x[c_prod].strip().upper()
            vol = _num(x[c_vol])
            label = f"{x[c_lease].strip()} ({x[c_wells].strip() or '?'} wells reporting)"
            op = x[c_op].strip()
            for api in {a.strip() for a in x[c_api].split(",") if a.strip()}:
                wid = f"US-KS:{api}"
                if len(ids) > 1 and wid not in ids:
                    wid = f"US-KS:{api[:12]}"
                    if wid not in ids:
                        continue
                w = buckets[shard_of(wid, PROD_BUCKETS)].setdefault(wid, {"ops": [], "rows": []})
                if op not in w["ops"]:
                    w["ops"].append(op)
                w["rows"].append([ym, f"{x[c_kid].strip()}-{prod[:1]}", x[c_zone].strip(), label, w["ops"].index(op),
                                  None, vol if prod == "O" else None, vol if prod == "G" else None, None])
                n += 1
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.json.gz"):
        old.unlink()
    for b, wells in buckets.items():
        (out_dir / f"{b}.json.gz").write_bytes(_gz(wells))
    return n


def split_sd(data: bytes, out_dir: Path) -> int:
    """South Dakota DANR SDOILexport.zip -> Oil_Gas_Production_All_Years.xlsx (Strict Open XML):
    monthly oil, gas and water per well since 1950. Confidential months are skipped."""
    from .xlsx_strict import rows as strict_rows
    z = zipfile.ZipFile(io.BytesIO(data))
    member = next(n for n in z.namelist() if n.lower().endswith("oil_gas_production_all_years.xlsx"))
    it = strict_rows(io.BytesIO(z.read(member)))
    head = [str(h or "").strip() for h in next(it)]
    ix = {h: i for i, h in enumerate(head)}
    g = lambda r, k: (r[ix[k]] if ix.get(k) is not None and ix[k] < len(r) else None)  # noqa: E731
    buckets: dict[int, dict[str, dict[str, Any]]] = defaultdict(dict)
    n = 0
    for r in it:
        api, d = str(g(r, "API_No") or "").strip(), str(g(r, "Date_Production") or "")
        if not api or len(d) < 7 or not d[:4].isdigit() or str(g(r, "Production_Confidential") or "0").strip() not in ("0", "", "False"):
            continue
        ym = int(d[:4]) * 100 + int(d[5:7])
        if ym > NOW_YM:
            continue
        wid = make_id("US-SD", api)  # same id rule as the wells ("40 033 05005" -> "40-033-05005")
        w = buckets[shard_of(wid, PROD_BUCKETS)].setdefault(wid, {"ops": [], "rows": []})
        op = str(g(r, "Reported_Operator_Name") or "").strip()
        if op not in w["ops"]:
            w["ops"].append(op)
        eru = str(g(r, "Enhanced_Recovery_Unit") or "").strip()
        w["rows"].append([ym, "" if eru == "None" else eru, str(g(r, "Field_Name") or "").strip(), str(g(r, "Reported_Well_Status_A") or "").strip(),
                          w["ops"].index(op), _num(g(r, "Prod_Days")), _num(g(r, "Oil_bbls")), _num(g(r, "Total_Gas_mcf")), _num(g(r, "Water_bbls"))])
        n += 1
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.json.gz"):
        old.unlink()
    for b, wells in buckets.items():
        (out_dir / f"{b}.json.gz").write_bytes(_gz(wells))
    return n


def split_ut(data: bytes, out_dir: Path) -> int:
    """Utah DOGM ProductionYYYYToYYYY.zip: monthly oil, gas and water per well, wellbore and formation.
    An amended report replaces the original for the same month, wellbore and formation."""
    z = zipfile.ZipFile(io.BytesIO(data))
    name = next(n for n in z.namelist() if n.lower().endswith(".csv"))
    latest: dict[tuple, tuple] = {}
    with z.open(name) as fh:
        rd = csv.reader(io.TextIOWrapper(fh, encoding="latin-1", newline=""))
        ix = {h.strip(): i for i, h in enumerate(next(rd))}
        need = max(ix.values())
        for x in rd:
            if len(x) <= need:
                continue
            per, api = x[ix["ReportPeriod"]], x[ix["API"]].strip()
            if len(per) < 10 or not api.isdigit():
                continue
            ym = int(per[6:10]) * 100 + int(per[0:2])
            if ym > NOW_YM:
                continue
            rec = x[ix["Received"]]
            rk = rec[6:10] + rec[0:2] + rec[3:5] if len(rec) >= 10 else ""
            bore = x[ix["WellBore"]].strip()
            k = (api, ym, "" if bore in ("0", "NULL") else bore, x[ix["FormationName"]].strip())
            if k in latest and latest[k][0] > rk:
                continue
            latest[k] = (rk, x)
    buckets: dict[int, dict[str, dict[str, Any]]] = defaultdict(dict)
    for (api, ym, bore, form), (_, x) in latest.items():
        wid = f"US-UT:{api}"
        w = buckets[shard_of(wid, PROD_BUCKETS)].setdefault(wid, {"ops": [], "rows": []})
        op = x[ix["Operator"]].strip()
        if op not in w["ops"]:
            w["ops"].append(op)
        st = " / ".join(v for v in (x[ix["WellStatus"]].strip(), x[ix["WellType"]].strip()) if v and v != "NULL")
        w["rows"].append([ym, bore, form, st, w["ops"].index(op), _num(x[ix["DaysProd"]]),
                          _num(x[ix["Oil"]]), _num(x[ix["Gas"]]), _num(x[ix["Water"]])])
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.json.gz"):
        old.unlink()
    for b, wells in buckets.items():
        (out_dir / f"{b}.json.gz").write_bytes(_gz(wells))
    return len(latest)


def split_fl(data: bytes, out_dir: Path) -> int:
    """Florida DEP historical individual well production: monthly oil, gas, water and days on per well since 1967.
    The file names no operator, so the operator column carries the county."""
    z = zipfile.ZipFile(io.BytesIO(data))
    name = next(n for n in z.namelist() if n.lower().endswith((".txt", ".csv")))
    buckets: dict[int, dict[str, dict[str, Any]]] = defaultdict(dict)
    n = 0
    with z.open(name) as fh:
        rd = csv.reader(io.TextIOWrapper(fh, encoding="latin-1", newline=""))
        ix = {h.strip(): i for i, h in enumerate(next(rd))}
        need = max(ix.values())
        for x in rd:
            if len(x) <= need:
                continue
            api = x[ix["API_NO"]].strip()
            m, _, rest = x[ix["REPORT_DATE"]].strip().partition("/")
            yr = rest.rpartition("/")[2][:4]
            if not api or not (m.isdigit() and yr.isdigit()) or not 1 <= int(m) <= 12:
                continue
            ym = int(yr) * 100 + int(m)
            if ym > NOW_YM:
                continue
            wid = f"US-FL:{api}"
            w = buckets[shard_of(wid, PROD_BUCKETS)].setdefault(wid, {"ops": [], "rows": []})
            cty = x[ix["COUNTY"]].strip()
            if cty not in w["ops"]:
                w["ops"].append(cty)
            w["rows"].append([ym, x[ix["PERMITNO"]].strip(), x[ix["OILFIELD"]].strip(), x[ix["STATUS"]].strip(), w["ops"].index(cty),
                              _num(x[ix["DAYSON"]]), _num(x[ix["OIL"]]), _num(x[ix["GAS"]]), _num(x[ix["WATER"]])])
            n += 1
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.json.gz"):
        old.unlink()
    for b, wells in buckets.items():
        (out_dir / f"{b}.json.gz").write_bytes(_gz(wells))
    return n


_WV_IDS: dict[str, str] = {}
_MON = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]


def _wv_ids(data_root: Path) -> dict[str, str]:
    """10-digit API -> WellAtlas id for West Virginia (NETL ids carry a sidetrack/event suffix: 47-039-02482-00-00)."""
    if not _WV_IDS:
        raw = data_root / "raw" / "US-WV__wells.ndjson"
        if raw.exists():
            with raw.open(encoding="utf-8") as fh:
                for line in fh:
                    i = line.find('"id": "')
                    if i < 0:
                        continue
                    wid = line[i + 7:line.index('"', i + 7)]
                    api = "".join(c for c in wid.partition(":")[2] if c.isdigit())[:10]
                    if len(api) == 10 and (api not in _WV_IDS or wid < _WV_IDS[api]):
                        _WV_IDS[api] = wid  # "-00-00" sorts first, so the original hole wins
        _WV_IDS["__loaded__"] = ""
    return _WV_IDS


def split_wv(data: bytes, out_dir: Path) -> int:
    """WVDEP yearly production workbooks (2010 on): one row per well and reporting operator, with monthly gas,
    oil, water and NGL columns. Wells are matched to the map by their 10-digit API."""
    import openpyxl
    if data[:2] == b"PK" and not any(n.startswith("xl/") for n in zipfile.ZipFile(io.BytesIO(data)).namelist()):
        z = zipfile.ZipFile(io.BytesIO(data))  # a zip holding the workbook
        data = z.read(next(n for n in z.namelist() if n.lower().endswith(".xlsx")))
    ids = _wv_ids(out_dir.parents[3])
    ws = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True).worksheets[0]
    it = ws.iter_rows(values_only=True)
    head = [str(h or "").strip().lower().replace(" ", "_") for h in next(it)]
    ix = {h: i for i, h in enumerate(head)}
    col = lambda *names: next((ix[n] for n in names if n in ix), None)  # noqa: E731
    c_year, c_api, c_cty = col("year", "prod_year"), col("api"), col("county")
    c_rp, c_op, c_type = col("reporting_rp", "reporting_operator"), col("operator"), col("well_type")
    months = {prod: [col(f"{m}_{prod}") for m in _MON] for prod in ("gas", "oil", "water")}
    if c_year is None or c_api is None or months["gas"][0] is None:
        raise ValueError(f"unexpected WV production header: {head[:12]}")
    buckets: dict[int, dict[str, dict[str, Any]]] = defaultdict(dict)
    n = 0
    v = lambda r, c: _num(str(r[c])) if c is not None and c < len(r) and r[c] is not None else None  # noqa: E731
    for r in it:
        if not r or r[c_api] is None or r[c_year] is None:
            continue
        api = "".join(ch for ch in str(r[c_api]).split(".")[0] if ch.isdigit())
        if len(api) == 8:
            api = "47" + api
        wid = ids.get(api) if len(ids) > 1 else f"US-WV:{api}"
        if not wid:
            continue
        yr = int(float(r[c_year]))
        w = buckets[shard_of(wid, PROD_BUCKETS)].setdefault(wid, {"ops": [], "rows": []})
        op = str(r[c_op] or "").strip() if c_op is not None else ""
        if op not in w["ops"]:
            w["ops"].append(op)
        rp = str(r[c_rp] or "").strip() if c_rp is not None else ""
        for k in range(12):
            gas, oil, wat = (v(r, months[p][k]) for p in ("gas", "oil", "water"))
            if not (gas or oil or wat):
                continue
            ym = yr * 100 + k + 1
            if ym > NOW_YM:
                continue
            w["rows"].append([ym, rp, str(r[c_type] or "").strip() if c_type is not None else "",
                              str(r[c_cty] or "").strip() if c_cty is not None else "", w["ops"].index(op), None, oil, gas, wat])
            n += 1
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.json.gz"):
        old.unlink()
    for b, wells in buckets.items():
        wells = {k: w for k, w in wells.items() if w["rows"]}
        if wells:
            (out_dir / f"{b}.json.gz").write_bytes(_gz(wells))
    return n


_BR_IDS: dict[str, str] = {}


def _br_ids(data_root: Path) -> dict[str, str]:
    """ANP well name ("7-MRO-10B-RJS") -> WellAtlas id, from the wells file synced just before."""
    if not _BR_IDS:
        raw = data_root / "raw" / "BR__wells.ndjson"
        if raw.exists():
            with raw.open(encoding="utf-8") as fh:
                for line in fh:
                    r = json.loads(line)
                    if r.get("name"):
                        _BR_IDS.setdefault(_br_key(r["name"]), r["id"])
        _BR_IDS["__loaded__"] = ""
    return _BR_IDS


def _br_key(name: str) -> str:
    return "".join(c for c in name.upper() if c.isalnum())


def _br_num(v: str) -> float | None:
    v = (v or "").strip()
    if not v:
        return None
    try:
        return float(v.replace(".", "").replace(",", ".")) if "," in v else float(v)
    except ValueError:
        return None


def split_br(data: bytes, out_dir: Path) -> int:
    """ANP monthly production per well (open-data zips, 2005-2023): one CSV per environment and month with
    average daily oil, condensate, gas and water rates. Rates are turned into monthly volumes (x days in the
    month; gas Mm3 -> mcf) so the totals and charts work like other sources."""
    import calendar
    ids = _br_ids(out_dir.parents[3])
    z = zipfile.ZipFile(io.BytesIO(data))
    buckets: dict[int, dict[str, dict[str, Any]]] = defaultdict(dict)
    n = 0
    for member in z.namelist():
        if not member.lower().endswith(".csv"):
            continue
        env = "Pre-salt" if "presal" in member.lower() else "Sea" if "_mar" in member.lower() else "Land"
        raw_b = z.read(member)
        try:
            text = raw_b.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw_b.decode("latin-1")
        for x in csv.reader(io.StringIO(text), delimiter=";"):
            if len(x) < 19 or len(x[7]) != 7 or x[7][4] != "/" or not x[7][:4].isdigit():
                continue
            ym = int(x[7][:4]) * 100 + int(x[7][5:7])
            if ym > NOW_YM:
                continue
            key = _br_key(x[2])
            wid = ids.get(key) if len(ids) > 1 else f"BR:{key}"
            if not wid:
                continue
            days = calendar.monthrange(ym // 100, ym % 100)[1]
            oil, gas, wat = _br_num(x[10]), _br_num(x[13]), _br_num(x[15])
            hours = _br_num(x[18])
            w = buckets[shard_of(wid, PROD_BUCKETS)].setdefault(wid, {"ops": [], "rows": []})
            op = x[5].strip()
            if op not in w["ops"]:
                w["ops"].append(op)
            vol = lambda r, f=1.0: None if r is None else round(r * days * f, 1)  # noqa: E731
            w["rows"].append([ym, x[16].strip(), x[4].strip(), env, w["ops"].index(op),
                              None if hours is None else round(hours / 24, 1), vol(oil), vol(gas, 35.3147), vol(wat)])
            n += 1
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.json.gz"):
        old.unlink()
    for b, wells in buckets.items():
        (out_dir / f"{b}.json.gz").write_bytes(_gz(wells))
    return n


SPLITTERS = {"br_production": split_br, "wv_production": split_wv, "fl_production": split_fl, "ut_production": split_ut, "sd_production": split_sd, "ks_production": split_ks_leases, "ocs_production": split_ocs_ogora, "oh_production": split_oh_year, "bc_production": split_bc, "ab_production": split_ab_month, "mt_production": split_mt, "co_production": split_co_year, "nd_production": split_nd_month, "nm_production": split_nm_gotech}


def sync_production(region: str, key: str, cfg: dict[str, Any], cache_root: Path,
                    session: requests.Session | None = None) -> dict[str, Any]:
    """Refresh changed years. Returns a status dict for the manifest."""
    s = session or requests.Session()
    s.headers["User-Agent"] = UA
    cache = cache_root / key.replace(":", "__")
    if cfg["type"] == "ab_production":
        return _sync_ab(key, cfg, cache, s)
    if cfg["type"] == "ny_production":
        cache.mkdir(parents=True, exist_ok=True)
        return _sync_ny(key, cfg, cache, s)
    if cfg["type"] == "mi_production":
        cache.mkdir(parents=True, exist_ok=True)
        return _sync_mi(key, cfg, cache, s)
    if cfg["type"] == "nl_production":
        cache.mkdir(parents=True, exist_ok=True)
        return _sync_nl(key, cfg, cache, s)
    # "file_urls": named files merged in name order, later names win (e.g. historical, then update)
    files = cfg.get("year_urls") or cfg.get("file_urls") or ({"all": cfg["url"]} if cfg.get("url") else nd_monthly_files(cfg["index_url"], s))
    split = SPLITTERS[cfg["type"]]
    changed, rows = [], 0
    for name, url in sorted(files.items()):
        data = fetch_if_changed(url, cache, s)
        if data is None:
            continue
        if url.lower().endswith(".zip") and data[:2] != b"PK":
            # e.g. BSEE answers 200 with an HTML page for a year it hasn't published yet
            forget(url, cache)
            log.info("%s %s: not published yet (got a web page, not a zip)", key, name)
            continue
        try:
            n = split(data, cache / str(name))
        except Exception:
            forget(url, cache)  # so the next run downloads it again instead of treating it as unchanged
            raise
        changed.append(name)
        rows += n
        log.info("%s %s: %d production rows", key, name, n)
    years = sorted(p.name for p in cache.iterdir() if p.is_dir()) if cache.exists() else []
    from datetime import date
    # the current year's file may not exist yet (yearly sources); monthly sources are discovered, so all are expected
    expected = list(cfg["file_urls"]) if cfg.get("file_urls") else [] if cfg.get("url") else [y for y in files if not cfg.get("year_urls") or int(y) < date.today().year]
    missing = sorted(set(expected) - set(years))
    if missing:
        log.warning("%s: no data for years %s (download failed or file not found)", key, missing)
    return {"changed_years": changed, "rows_processed": rows, "years": years, "missing_years": missing}


def _sync_ab(key: str, cfg: dict[str, Any], cache: Path, s: requests.Session) -> dict[str, Any]:
    import datetime as _dt
    stamp_p = cache / "fetched.json"
    changed, rows, missing = [], 0, []
    for d, url in sorted(ab_monthly_files(cfg, cache).items()):
        r = s.get(url, timeout=600)
        if r.status_code == 404:  # not published yet (current month) or past the rolling window
            continue
        if not r.ok or r.content[:2] != b"PK":
            missing.append(d)
            continue
        n = split_ab_month(r.content, cache / d)
        stamps = json.loads(stamp_p.read_text()) if stamp_p.exists() else {}
        stamps[d.replace("_", "-")] = _dt.date.today().isoformat()
        stamp_p.write_text(json.dumps(stamps, indent=1, sort_keys=True))
        changed.append(d)
        rows += n
        log.info("%s %s: %d well-months", key, d, n)
    years = sorted(p.name for p in cache.iterdir() if p.is_dir()) if cache.exists() else []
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
        for wid in list(merged):
            merged[wid]["rows"] = [r for r in merged[wid]["rows"] if r[0] <= NOW_YM]  # typo'd future dates
            if not merged[wid]["rows"]:
                del merged[wid]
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
            "period": PERIOD.get(kind, "month"), "basis": BASIS.get(kind, "well"),
            "columns": [{"key": k, "label": l, "unit": u} for k, l, u in COLUMNS[kind]]}
