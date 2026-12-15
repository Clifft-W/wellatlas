"""Normalized well record.

Design rule: we NEVER drop source fields. Every well keeps a `raw` dict with
every attribute the publisher released, plus `labels` (the publisher's own
human-readable field names). The normalized fields on top are just for
search, styling, and cross-region comparison.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any

# Candidate source-field names for each normalized field, checked in order
# (case-insensitive, against both field names and aliases). Used when a
# registry adapter says `"fields": "auto"`.
FIELD_CANDIDATES: dict[str, list[str]] = {
    "native_id": ["api", "api_no", "api_number", "apino", "api14", "api_14", "uwi", "wellbore_id",
                  "wlbnpdidwellbore", "npdid", "well_id", "wellid", "fileno", "file_no", "borehole_id", "id"],
    "name": ["well_name", "wellname", "wlbwellborename", "name", "lease_name", "well_nm", "borehole_name"],
    "operator": ["operator", "operator_name", "welloperator", "operatorname", "coname", "company",
                 "wlbdrillingoperator", "licensee"],
    "status": ["status", "well_status", "wellstatus", "facility_status", "wlbstatus", "stat_code"],
    "well_type": ["well_type", "welltype", "type", "wlbpurpose", "purpose", "wlbcontent", "substance"],
    "spud_date": ["spud_date", "spuddate", "spud", "wlbentrydate", "date_spud"],
    "total_depth": ["td", "total_depth", "totaldepth", "td_ft", "wlbtotaldepth", "final_total_depth"],
    "county": ["county", "county_name", "cnty"],
    "field_name": ["field", "field_name", "fieldname", "wlbfield", "yacimiento"],
    "lat": ["lat", "latitude", "lat83", "surf_lat", "wlbnsdecdeg", "y"],
    "lon": ["lon", "long", "longitude", "long83", "surf_long", "wlbewdecdeg", "x"],
}


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def auto_field_map(fields: list[dict[str, Any]]) -> dict[str, str]:
    """Guess a normalized->source field mapping from ArcGIS-style field metadata."""
    by_key: dict[str, str] = {}
    for f in fields:
        by_key.setdefault(_norm(f["name"]), f["name"])
        if f.get("alias"):
            by_key.setdefault(_norm(f["alias"]), f["name"])
    out: dict[str, str] = {}
    for target, cands in FIELD_CANDIDATES.items():
        for c in cands:
            hit = by_key.get(_norm(c))
            if hit:
                out[target] = hit
                break
    return out


def make_id(region: str, native_id: Any) -> str:
    """Stable global id: REGION:native, safe for URLs."""
    nid = re.sub(r"[^A-Za-z0-9._-]", "-", str(native_id)).strip("-") or "unknown"
    return f"{region}:{nid}"


def shard_of(well_id: str, buckets: int) -> int:
    """Shard index for detail JSON. The web client computes the same SHA-1 bucket."""
    h = hashlib.sha1(well_id.encode()).hexdigest()
    return int(h[:8], 16) % max(1, buckets)


def to_iso_date(v: Any) -> str | None:
    """ArcGIS dates are epoch milliseconds; other sources send strings."""
    if v in (None, "", 0):
        return None
    if isinstance(v, (int, float)):
        try:
            return datetime.fromtimestamp(v / 1000, tz=timezone.utc).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    s = str(v).strip()
    for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y%m%d", "%d/%m/%Y", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(s[:19], fmt).date().isoformat()
        except ValueError:
            continue
    m = re.match(r"^(\d{1,2})-([A-Za-z]{3})-(\d{4})$", s)  # Oracle style "16-NOV-2017" (English or Spanish months)
    if m:
        mon = _MONTHS.get(m.group(2).upper())
        if mon:
            try:
                return datetime(int(m.group(3)), mon, int(m.group(1))).date().isoformat()
            except ValueError:
                pass
    return s  # keep unparsed text rather than losing it


_MONTHS = {k: i + 1 for i, ks in enumerate([("JAN", "ENE"), ("FEB",), ("MAR",), ("APR", "ABR"), ("MAY",), ("JUN",),
                                              ("JUL",), ("AUG", "AGO"), ("SEP", "SET"), ("OCT",), ("NOV",), ("DEC", "DIC")])
           for k in ks}


_CATS = [
    ("other", ("never", "predrill", "re-class", "reclass", "blowout")),
    ("plugged", ("junk",)),
    ("shut_in", ("temporarily", "shut", "closed", "inactive", "suspend", "ta ", "idle", "dormant")),
    ("plugged", ("plug", "p&a", "pa ", "abandon", "dry", "reclaim")),
    ("injection", ("inject", "disposal", "swd", "storage")),
    ("permitted", ("permit", "licen", "location", "proposed", "approved", "expired")),
    ("drilling", ("drill", "spud", "rig", "waiting on completion", "wo")),
    ("producing", ("produc", "active", "pr", "flowing", "pumping", "online")),
]


def status_category(status: str | None, kind: str = "well", well_type: str | None = None) -> str:
    """Bucket wildly different agency status codes into a few map colors."""
    if kind == "rig":
        return "rig"
    s = f"{(status or '').lower()} "
    t = (well_type or "").lower()
    if any(k in t for k in ("inject", "disposal", "storage")) and not any(k in s for k in ("plug", "abandon", "dry", "permit", "location", "expired", "cancel")):
        return "injection"
    for cat, needles in _CATS:
        if any(s.startswith(n) or f" {n}" in f" {s}" for n in needles):
            return cat
    return "other"


def to_float(v: Any) -> float | None:
    try:
        f = float(v)
        return f if f == f else None  # drop NaN
    except (TypeError, ValueError):
        return None


@dataclass
class Well:
    id: str
    region: str
    source: str               # registry dataset key, e.g. "US-ND:rigs"
    native_id: str
    lat: float
    lon: float
    name: str | None = None
    operator: str | None = None
    status: str | None = None
    well_type: str | None = None
    spud_date: str | None = None
    total_depth: float | None = None
    county: str | None = None
    field_name: str | None = None
    kind: str = "well"        # "well" | "rig" | "field"
    category: str | None = None  # map color; set by sources that declare status_categories
    depth_unit: str | None = None  # "ft" or "m", from the source config
    raw: dict[str, Any] = field(default_factory=dict)
    labels: dict[str, str] = field(default_factory=dict)
    # Related tables published by the source, e.g. {"Casing and leak-off tests": {"kind": "completions",
    #   "labels": {...}, "rows": [...]}}. Every column is kept.
    related: dict[str, Any] = field(default_factory=dict)
    source_url: str | None = None
    fetched_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))

    def valid(self) -> bool:
        return -90 <= self.lat <= 90 and -180 <= self.lon <= 180 and not (self.lat == 0 and self.lon == 0)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def tile_props(self) -> dict[str, Any]:
        """The few properties baked into map tiles (keep tiles small)."""
        return {k: v for k, v in {
            "id": self.id, "n": self.name, "o": self.operator, "s": self.status,
            "t": self.well_type, "k": self.kind, "r": self.region,
        }.items() if v not in (None, "")}


def build_well(region: str, source: str, attrs: dict[str, Any], fmap: dict[str, str],
               labels: dict[str, str], lat: float | None, lon: float | None,
               kind: str = "well", source_url: str | None = None) -> Well | None:
    def g(key: str) -> Any:
        src = fmap.get(key)
        return attrs.get(src) if src else None

    lat = to_float(lat) if lat is not None else to_float(g("lat"))
    lon = to_float(lon) if lon is not None else to_float(g("lon"))
    if lat is None or lon is None:
        return None
    native = g("native_id") or attrs.get("OBJECTID") or attrs.get("objectid")
    if native in (None, ""):
        return None
    w = Well(
        id=make_id(region, native), region=region, source=source, native_id=str(native),
        lat=round(lat, 6), lon=round(lon, 6),
        name=(str(g("name")).strip() or None) if g("name") is not None else None,
        operator=(str(g("operator")).strip() or None) if g("operator") is not None else None,
        status=(str(g("status")).strip() or None) if g("status") is not None else None,
        well_type=(str(g("well_type")).strip() or None) if g("well_type") is not None else None,
        spud_date=to_iso_date(g("spud_date")),
        total_depth=to_float(g("total_depth")),
        county=(str(g("county")).strip() or None) if g("county") is not None else None,
        field_name=(str(g("field_name")).strip() or None) if g("field_name") is not None else None,
        kind=kind,
        # keep only non-empty values, and only labels that say more than the field name (saves ~70% per record)
        raw={k: v for k, v in attrs.items() if v is not None and not (isinstance(v, str) and not v.strip())},
        labels={k: a for k, a in (labels or {}).items() if a and a != k and attrs.get(k) not in (None, "")
                and not (isinstance(attrs.get(k), str) and not attrs[k].strip())},
        source_url=source_url,
    )
    return w if w.valid() else None


def utm_to_latlon(easting: float, northing: float, zone: int, north: bool = True) -> tuple[float, float]:
    """UTM (GRS80/WGS84 ellipsoid; NAD83 is within ~1 m of WGS84) to latitude/longitude in degrees."""
    import math
    a, f, k0 = 6378137.0, 1 / 298.257222101, 0.9996
    e2 = f * (2 - f)
    ep2 = e2 / (1 - e2)
    x = easting - 500000.0
    y = northing if north else northing - 10000000.0
    m = y / k0
    mu = m / (a * (1 - e2 / 4 - 3 * e2 ** 2 / 64 - 5 * e2 ** 3 / 256))
    e1 = (1 - math.sqrt(1 - e2)) / (1 + math.sqrt(1 - e2))
    phi1 = (mu + (3 * e1 / 2 - 27 * e1 ** 3 / 32) * math.sin(2 * mu) + (21 * e1 ** 2 / 16 - 55 * e1 ** 4 / 32) * math.sin(4 * mu)
            + (151 * e1 ** 3 / 96) * math.sin(6 * mu) + (1097 * e1 ** 4 / 512) * math.sin(8 * mu))
    n1 = a / math.sqrt(1 - e2 * math.sin(phi1) ** 2)
    t1 = math.tan(phi1) ** 2
    c1 = ep2 * math.cos(phi1) ** 2
    r1 = a * (1 - e2) / (1 - e2 * math.sin(phi1) ** 2) ** 1.5
    d = x / (n1 * k0)
    lat = phi1 - (n1 * math.tan(phi1) / r1) * (d ** 2 / 2 - (5 + 3 * t1 + 10 * c1 - 4 * c1 ** 2 - 9 * ep2) * d ** 4 / 24
                                               + (61 + 90 * t1 + 298 * c1 + 45 * t1 ** 2 - 252 * ep2 - 3 * c1 ** 2) * d ** 6 / 720)
    lon = (d - (1 + 2 * t1 + c1) * d ** 3 / 6 + (5 - 2 * c1 + 28 * t1 - 3 * c1 ** 2 + 8 * ep2 + 24 * t1 ** 2) * d ** 5 / 120) / math.cos(phi1)
    return round(math.degrees(lat), 6), round((zone - 1) * 6 - 180 + 3 + math.degrees(lon), 6)


def apply_codes(w: "Well", cfg: dict[str, Any]) -> "Well":
    """Turn agency codes into plain words (keeping the code) and apply declared map colors."""
    w.depth_unit = cfg.get("depth_unit")
    cats, st, ty = cfg.get("status_categories", {}), cfg.get("status_labels", {}), cfg.get("type_labels", {})
    code_field = cfg.get("category_code_field")  # e.g. Manitoba STATUS code ("COOP", "ABD P", ...)
    code = str(w.raw.get(code_field) or "").strip().upper() if code_field else ""
    rule = next((cat for pre, cat in cfg.get("category_code_rules", []) if code.startswith(pre.upper())), None) if code else None
    if rule:
        w.category = rule
        if cfg.get("status_from_code_when") and str(w.status or "").startswith(cfg["status_from_code_when"]):
            w.status = f"{code} ({w.status.lower()})"
    elif w.status in cats:
        w.category = cats[w.status]
    else:  # substring rules for agencies with many status texts (e.g. Louisiana): first match wins
        up = str(w.status or "").upper()
        for sub, cat in cfg.get("status_category_rules", []):
            if sub.upper() in up:
                w.category = cat
                break
    if w.status in st:
        w.status = st[w.status] if st[w.status] == w.status else f"{st[w.status]} ({w.status})"
    if w.well_type in ty:
        w.well_type = ty[w.well_type] if ty[w.well_type] == w.well_type else f"{ty[w.well_type]} ({w.well_type})"
    return w
