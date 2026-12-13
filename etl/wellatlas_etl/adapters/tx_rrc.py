"""Texas Railroad Commission (RRC): every well location joined with the Statewide API Data.

Locations: RRC "Well Layers by County" shapefiles (surface points with NAD83 lat/long, plus bottom holes),
from the same public download share. (RRC's GIS map server refuses cloud servers, so it isn't used.)
Attributes: RRC "Statewide API Data" (dBase, one file per county, updated twice a week) from RRC's
public GoAnywhere share, joined on the 8-digit API number (county + sequence): lease name,
well number, operator, field, oil/gas, completion and plug dates, total depth, permit number.

RRC's share is a web app: a file is fetched by posting its row in the share's form (the same
request the Download link makes) and following the redirect. Heavy: refresh weekly (refresh_days).

Config: {"type": "tx_rrc", "gis_url": ".../MapServer/1", "api_share": "https://mft.rrc.texas.gov/link/<id>"}
"""
from __future__ import annotations

import io
import logging
import zipfile
import re
import time
from typing import Any, Iterator

import requests
import shapefile  # pyshp

from ..schema import Well, build_well, to_iso_date
from .arcgis import UA

log = logging.getLogger(__name__)


def _get(s: requests.Session, url: str) -> str:
    for attempt in range(4):
        try:
            r = s.get(url, timeout=120)
            r.raise_for_status()
            return r.text
        except requests.RequestException as e:
            if attempt == 3:
                raise
            log.warning("retry %s in %ds: %s", url, 2 ** attempt * 5, e)
            time.sleep(2 ** attempt * 5)
    raise RuntimeError("unreachable")


def godrive_files(share: str, s: requests.Session, pattern: str = r".*") -> Iterator[tuple[str, bytes]]:
    """Yield (name, bytes) for every file in a public GoAnywhere GoDrive share matching pattern."""
    html = _get(s, share)
    fs = html.index('<form id="fileList"')
    form = html[fs:html.index("</form>", fs)]
    hidden = {m.group(1): m.group(2) for m in re.finditer(r'<input type="hidden" name="([^"]+)"[^>]*value="([^"]*)"', form)}
    rows = re.findall(r'<a id="(fileTable:\d+:[^"]+)"[^>]*>([^<]+)</a>', form)
    post = share.split("/link/")[0] + "/webclient/godrive/PublicGoDrive.xhtml"
    for cid, name in rows:
        if not re.fullmatch(pattern, name):
            continue
        for attempt in range(3):
            try:
                r = s.post(post, data={**hidden, "fileList": "fileList", cid: cid}, headers={"Referer": share}, timeout=600)
            except requests.RequestException as e:
                log.warning("retry %s: %s", name, e)
                r = None
            if r is not None and r.ok and "attachment" in (r.headers.get("content-disposition") or ""):
                yield name, r.content
                break
            # the share's session can expire mid-loop: reload it and retry this file
            html = _get(s, share)
            fs = html.index('<form id="fileList"')
            form = html[fs:html.index("</form>", fs)]
            hidden = {m.group(1): m.group(2) for m in re.finditer(r'<input type="hidden" name="([^"]+)"[^>]*value="([^"]*)"', form)}
            cid = next((c for c, n in re.findall(r'<a id="(fileTable:\d+:[^"]+)"[^>]*>([^<]+)</a>', form) if n == name), cid)
            time.sleep(2 * (attempt + 1))
        else:
            raise RuntimeError(f"couldn't download {name} from {share}")
        time.sleep(0.3)  # polite


def category(desc: str) -> str:
    d = (desc or "").lower()
    if d.startswith("plugged") or d == "dry hole":
        return "plugged"
    if d.startswith("canceled"):
        return "other"
    if d.startswith("permitted"):
        return "permitted"
    if d.startswith("shut-in"):
        return "shut_in"
    if d.startswith(("injection", "storage", "brine mining")):
        return "injection"
    if d in ("oil well", "gas well", "oil/gas well"):
        return "producing"
    return "other"


def read_layer(region: str, source: str, cfg: dict[str, Any],
               session: requests.Session | None = None) -> Iterator[Well]:
    s = session or requests.Session()
    s.headers["User-Agent"] = UA
    api: dict[str, list[dict[str, Any]]] = {}
    n_files = 0
    for name, data in godrive_files(cfg["api_share"], s, r"api\d{3}\.dbf"):
        rd = shapefile.Reader(dbf=io.BytesIO(data), encoding="latin-1")
        cols = [f[0] for f in rd.fields[1:]]
        for rec in rd.iterRecords():
            row = {c: (v.strip() if isinstance(v, str) else v) for c, v in zip(cols, rec)}
            if row.get("APINUM"):
                api.setdefault(row["APINUM"], []).append(row)
        n_files += 1
    log.info("%s: %d county API files, %d API numbers", source, n_files, len(api))
    symbols = cfg.get("symbols", {})
    seen: set[str] = set()
    for name, data in godrive_files(cfg["wells_share"], s, r"well\d{3}\.zip"):
        z = zipfile.ZipFile(io.BytesIO(data))
        base = name[:-4]
        if f"{base}s.dbf" not in z.namelist():
            continue
        bottoms: dict[Any, list[dict[str, Any]]] = {}
        if f"{base}b.dbf" in z.namelist():
            rb = shapefile.Reader(dbf=io.BytesIO(z.read(f"{base}b.dbf")), encoding="latin-1")
            bcols = [f[0] for f in rb.fields[1:]]
            for rec in rb.iterRecords():
                b = dict(zip(bcols, rec))
                bottoms.setdefault(b.get("SURFACE_ID"), []).append(
                    {"API10": b.get("API10"), "Status": symbols.get(str(b.get("SYMNUM")), f"Symbol {b.get('SYMNUM')}"),
                     "Latitude": b.get("LAT83"), "Longitude": b.get("LONG83"), "Well_Number": (b.get("CWELLNUM") or "").strip() or None})
        rs = shapefile.Reader(dbf=io.BytesIO(z.read(f"{base}s.dbf")), encoding="latin-1")
        scols = [f[0] for f in rs.fields[1:]]
        for rec in rs.iterRecords():
            a = {c: (v.strip() if isinstance(v, str) else v) for c, v in zip(scols, rec)}
            w = _well(region, source, cfg, a, api, symbols, bottoms.get(a.get("SURFACE_ID"), []), seen)
            if w:
                yield w
        time.sleep(0.2)


def _well(region: str, source: str, cfg: dict[str, Any], a: dict[str, Any], api: dict[str, list[dict[str, Any]]],
          symbols: dict[str, str], bottoms: list[dict[str, Any]], seen: set[str]) -> Well | None:
    num = (a.get("API") or "").strip()
    rows = api.get(num, []) if len(num) == 8 else []
    info = rows[0] if rows else {}
    status = symbols.get(str(a.get("SYMNUM")), f"Symbol {a.get('SYMNUM')}")
    if status.lower().startswith(("horizontal", "directional", "sidetrack", "symbol ")) and bottoms:
        # a horizontal/directional well's surface point is a marker; its status is on the bottom hole
        status = next((str(b["Status"]) for b in bottoms if b.get("Status") and not str(b["Status"]).lower().startswith(("horizontal", "directional", "sidetrack", "symbol "))), status)
    well_no = (info.get("WELLID") or a.get("WELLID") or "").strip()
    attrs = {"API": f"42-{num[:3]}-{num[3:]}" if len(num) == 8 else None,
             "Lease_Name": info.get("LEASE_NAME"), "Well_Number": well_no or None,
             "Name": " ".join(x for x in (info.get("LEASE_NAME"), well_no and f"#{well_no}") if x) or None,
             "Operator": info.get("OPERATOR"), "Field": info.get("FIELD_NAME"), "Status": status,
             "Oil_or_Gas": {"O": "Oil", "G": "Gas"}.get(info.get("OIL_GAS_CO") or "", info.get("OIL_GAS_CO")),
             "Completion_Date": to_iso_date(info.get("COMPLETION")) if (info.get("COMPLETION") or "0") not in ("0", "00000000") else None,
             "Plug_Date": to_iso_date(info.get("PLUG_DATE")) if (info.get("PLUG_DATE") or "0") not in ("0", "00000000") else None,
             "Total_Depth": info.get("TOTAL_DEPT"), "Permit_Number": (info.get("PERMIT_NUM") or "").lstrip("0") or None,
             "Survey": info.get("SURVEY"), "Abstract": info.get("ABSTRACT"), "Block": info.get("BLOCK"),
             "Section": info.get("SECTION"), "Offshore": info.get("ON_OFF_SCH") == "N" or None,
             "Location_Reliability": a.get("RELIAB"), "RRC_Surface_ID": a.get("SURFACE_ID")}
    attrs = {k: v for k, v in attrs.items() if v not in (None, "", "0")}
    native = attrs.get("API") or f"loc-{a.get('SURFACE_ID')}"
    if native in seen:  # a second surface location for the same API (e.g. a re-drill): keep both
        native = f"{native}-{a.get('SURFACE_ID')}"
    seen.add(native)
    attrs["_native"] = native
    fmap = {"native_id": "_native", "name": "Name", "operator": "Operator", "status": "Status",
            "well_type": "Oil_or_Gas", "total_depth": "Total_Depth", "field_name": "Field"}
    w = build_well(region, source, attrs, fmap, {}, a.get("LAT83"), a.get("LONG83"), source_url=cfg.get("page_url"))
    if w is None:
        return None
    w.raw.pop("_native", None)
    w.category = category(status)
    w.depth_unit = "ft"
    if bottoms:
        w.related["Bottom holes (RRC)"] = {"kind": "locations",
                                           "labels": {k: k.replace("_", " ") for k in ("API10", "Status", "Latitude", "Longitude", "Well_Number")},
                                           "rows": [{k: v for k, v in b.items() if v not in (None, "")} for b in bottoms]}
    if len(rows) > 1:
        w.related["Statewide API records"] = {"kind": "headers", "labels": {k: k.replace("_", " ").title() for k in rows[0]}, "rows": rows}
    return w
