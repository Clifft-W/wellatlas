"""Alberta Energy Regulator ST37: List of Wells in Alberta (free current-month Excel package).

The package has one sheet per object, joined here by well licence number:
  ST37_SH.xlsx                surface hole per licence: location, licensee, licence status, spud date
  ST37_BH.xlsx                bottom holes / drilling events: UWI, well name, total depth
  ST37_ Production_Strings    every production string: fluid, mode (flowing, pumping, ...), type, field, pool

One map point per licence (surface location). The current status comes from the most
active production string, falling back to the licence status. Every bottom hole and
production string is kept as a related table for the Records tab.

Config: {"type": "ab_st37", "url": "https://static.aer.ca/prd/documents/sts/st37/ST_37_Excel.zip"}
"""
from __future__ import annotations

import datetime as dt
import io
import zipfile
from collections import defaultdict
from typing import Any, Iterator

import requests

from ..schema import Well, build_well
from .arcgis import UA

ACTIVE = ("FLOWING", "PUMPING", "GAS LIFT")
RANK = {m: i for i, m in enumerate(["FLOWING", "PUMPING", "GAS LIFT", "DRILLING AND COMPLETING", "TESTING",
                                    "TEST COMPLETED", "POTENTIAL", "PRESET", "DRILLED AND CASED", "SUSPENDED",
                                    "CLOSED", "ABANDONED ZONE", "ABANDONED & RE-ENTERED", "ABANDONED & WHIPSTOCKED",
                                    "ABANDONED", "JUNKED & ABANDONED", "NOT APPLICABLE"])}
INJ_TYPES = ("INJECTION", "DISPOSAL", "STORAGE", "CYCLICAL", "STEAM ASSIS GRAVITY DRAIN")
LICENCE_LABELS = {"RecCertified": "Reclamation certified", "RecExempt": "Reclamation exempt",
                  "Re-entered": "Re-Entered"}
LICENCE_CATEGORY = {"Abandoned": "plugged", "Reclamation certified": "plugged", "Reclamation exempt": "plugged",
                    "Suspension": "shut_in", "Cancelled": "other"}


def _v(x: Any) -> Any:
    if isinstance(x, dt.datetime):
        return x.date().isoformat()
    if isinstance(x, str):
        return x.strip()
    return x


def _sheet(z: zipfile.ZipFile, needle: str) -> Iterator[dict[str, Any]]:
    import openpyxl
    name = next(n for n in z.namelist() if needle.lower() in n.lower().replace(" ", ""))
    wb = openpyxl.load_workbook(io.BytesIO(z.read(name)), read_only=True)
    it = wb[wb.sheetnames[0]].iter_rows(values_only=True)
    head = [str(h).strip() for h in next(it)]
    for r in it:
        yield {h: _v(v) for h, v in zip(head, r)}
    wb.close()


def _date(s: Any) -> str | None:
    """ST37 mixes '19490528' and '05/28/1949' formats."""
    if not s:
        return None
    s = str(s)
    try:
        if len(s) == 8 and s.isdigit():
            return dt.date(int(s[:4]), int(s[4:6]), int(s[6:])).isoformat()
        if "/" in s:
            m, d, y = s.split("/")[:3]
            return dt.date(int(y[:4]), int(m), int(d)).isoformat()
    except ValueError:
        return None
    return s[:10]


def classify(strings: list[dict[str, Any]], licence_status: str, spud: str | None) -> tuple[str, str | None, str]:
    """(status text, well type, map category) for one licence."""
    if strings:
        best = min(strings, key=lambda s: RANK.get((s.get("Status_Mode") or "").upper(), 99))
        mode = (best.get("Status_Mode") or "").upper()
        fluid = (best.get("Status_Fluid") or "").title() if best.get("Status_Fluid") not in (None, "Not Applicable") else ""
        typ = (best.get("Status_Type") or "").upper()
        typ_txt = typ.title() if typ not in ("", "NOT APPLICABLE") else ""
        if mode not in ("", "NOT APPLICABLE"):
            status = " ".join(x for x in (mode.title(), fluid, typ_txt and f"({typ_txt})") if x)
            if typ in INJ_TYPES and mode not in ("SUSPENDED",) and not mode.startswith("ABANDON"):
                cat = "injection"
            elif mode in ACTIVE:
                cat = "producing"
            elif mode.startswith("ABANDON") or mode.startswith("JUNKED"):
                cat = "plugged"
            elif mode == "DRILLING AND COMPLETING":
                cat = "drilling"
            else:
                cat = "shut_in"
            return status, " ".join(x for x in (fluid, typ_txt) if x) or None, cat
        if typ in INJ_TYPES or typ in ("OBSERVATION", "SOURCE", "FARM", "INDUSTRIAL"):
            return f"{licence_status} ({typ_txt})", typ_txt, "other" if typ not in INJ_TYPES else "injection"
    cat = LICENCE_CATEGORY.get(licence_status)
    if cat is None:
        cat = "permitted" if licence_status == "Issued" and not spud else "other"
    return licence_status or "Unknown", None, cat


def read_layer(region: str, source: str, cfg: dict[str, Any],
               session: requests.Session | None = None) -> Iterator[Well]:
    s = session or requests.Session()
    s.headers["User-Agent"] = UA
    r = s.get(cfg["url"], timeout=1200)
    r.raise_for_status()
    yield from read_zip(region, source, cfg, r.content)


def read_zip(region: str, source: str, cfg: dict[str, Any], data: bytes) -> Iterator[Well]:
    z = zipfile.ZipFile(io.BytesIO(data))
    bh: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in _sheet(z, "ST37_BH"):
        bh[str(row.get("Well_Licence_Number") or "").strip()].append(row)
    ps: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in _sheet(z, "Production_Strings"):
        ps[str(row.get("Well_Licence_Number") or "").strip()].append(row)
    keep_ps = ["Prod_String_UWI", "Field_Code", "Pool_Code", "Status_Fluid", "Status_Mode", "Status_Type",
               "Status_Structure", "Scheme_Type", "Scheme_Sub_Type", "Oil_Sands_Area", "Oil_Sands_Deposit"]
    keep_bh = ["Well_UWI", "Well_Name", "Well_Confidential_Type", "Spud_Date", "Final_Drill_Date", "Final_Total_Depth",
               "Max_True_Vertical_Depth", "Kelly_Bushing_Elevation", "BH_Latitude", "BH_Longitude"]
    url = cfg.get("page_url")
    for sh in _sheet(z, "ST37_SH"):
        lic = str(sh.get("Well_Licence_Number") or "").strip()
        if not lic:
            continue
        holes = sorted(bh.get(lic, []), key=lambda b: str(b.get("Well_UWI") or ""))
        main = holes[0] if holes else {}
        strings = ps.get(lic, [])
        lic_status = LICENCE_LABELS.get(sh.get("Licence_Status") or "", sh.get("Licence_Status") or "")
        spud = _date(sh.get("Spud_Date"))
        status, wtype, cat = classify(strings, lic_status, spud)
        attrs = {**{k: v for k, v in sh.items() if v not in (None, "")},
                 "UWI": main.get("Well_UWI"), "Well_Name": main.get("Well_Name"),
                 "Final_Total_Depth": main.get("Final_Total_Depth"),
                 "Max_True_Vertical_Depth": main.get("Max_True_Vertical_Depth"),
                 "Kelly_Bushing_Elevation": main.get("Kelly_Bushing_Elevation"),
                 "Well_Confidential_Type": main.get("Well_Confidential_Type"),
                 "Field_Code": next((p.get("Field_Code") for p in strings if p.get("Field_Code") not in (None, "")), None),
                 "Current_Status": status, "Licence_Status": lic_status}
        attrs = {k: v for k, v in attrs.items() if v not in (None, "")}
        fmap = {"native_id": "UWI" if main.get("Well_UWI") else "Well_Licence_Number", "name": "Well_Name",
                "operator": "Licensee", "status": "Current_Status", "total_depth": "Final_Total_Depth"}
        w = build_well(region, source, attrs, fmap, {}, sh.get("SH_Actual_Latitude"), sh.get("SH_Actual_Longitude"),
                       source_url=url)
        if w is None:
            continue
        w.spud_date = spud
        w.well_type = wtype
        w.category = cat
        w.depth_unit = "m"
        if len(holes) > 1 or (holes and len(strings) > 1):
            w.related["Drilling events (bottom holes)"] = {
                "kind": "headers", "labels": {k: k.replace("_", " ") for k in keep_bh},
                "rows": [{k: b.get(k) for k in keep_bh if b.get(k) not in (None, "")} for b in holes]}
        if strings:
            w.related["Production strings"] = {
                "kind": "completions", "labels": {k: k.replace("_", " ") for k in keep_ps},
                "rows": [{k: p.get(k) for k in keep_ps if p.get(k) not in (None, "", "Not Applicable")} for p in
                         sorted(strings, key=lambda p: str(p.get("Prod_String_UWI") or ""))]}
        yield w
