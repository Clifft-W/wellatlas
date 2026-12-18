"""Fill in the county for US wells whose state doesn't publish it (Texas RRC's GIS layer, for one).

Two ways, best first:
  * Texas API numbers are 42-CCC-NNNNN where CCC is the county's FIPS code, so the county is exact.
  * Otherwise the well's coordinates are placed in a county outline (US Census shapes, simplified,
    via plotly/datasets on GitHub). Wells within a few hundred metres of a county line can land in the
    neighbour, so those values are labelled "(from location)".
Only wells with no county at all are touched; a published value is never replaced.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import requests

log = logging.getLogger(__name__)
URL = "https://raw.githubusercontent.com/plotly/datasets/master/geojson-counties-fips.json"
UA = {"User-Agent": "WellAtlas/0.1 (open-source well map; contact via project repo)"}
STATE_FIPS = {
    "AL": "01", "AK": "02", "AZ": "04", "AR": "05", "CA": "06", "CO": "08", "CT": "09", "DE": "10", "DC": "11",
    "FL": "12", "GA": "13", "HI": "15", "ID": "16", "IL": "17", "IN": "18", "IA": "19", "KS": "20", "KY": "21",
    "LA": "22", "ME": "23", "MD": "24", "MA": "25", "MI": "26", "MN": "27", "MS": "28", "MO": "29", "MT": "30",
    "NE": "31", "NV": "32", "NH": "33", "NJ": "34", "NM": "35", "NY": "36", "NC": "37", "ND": "38", "OH": "39",
    "OK": "40", "OR": "41", "PA": "42", "RI": "44", "SC": "45", "SD": "46", "TN": "47", "TX": "48", "UT": "49",
    "VT": "50", "VA": "51", "WA": "53", "WV": "54", "WI": "55", "WY": "56",
}
# API state code -> USPS, for states whose API county codes are the FIPS county codes (checked against
# well coordinates: 99% agree for Texas, the misses all sit on county lines)
API_FIPS_COUNTY = {"42": "TX"}


class Counties:
    def __init__(self, cache: Path):
        f = cache / "us_counties.geojson"
        if not f.exists() or f.stat().st_size < 1_000_000:
            cache.mkdir(parents=True, exist_ok=True)
            r = requests.get(URL, headers=UA, timeout=120)
            r.raise_for_status()
            f.write_bytes(r.content)
        self.feats = json.loads(f.read_text())["features"]
        self.names = {ft["id"]: f'{ft["properties"]["NAME"]} {ft["properties"].get("LSAD") or "County"}'.strip()
                      for ft in self.feats}
        self._trees: dict[str, tuple] = {}

    def _tree(self, st: str):
        if st not in self._trees:
            import shapely
            from shapely.geometry import shape
            fs = [ft for ft in self.feats if ft["properties"]["STATE"] == st]
            geoms = [shape(ft["geometry"]) for ft in fs]
            self._trees[st] = (shapely.STRtree(geoms), [ft["id"] for ft in fs])
        return self._trees[st]

    def from_api(self, usps: str, native_id: str | None) -> str | None:
        d = re.sub(r"\D", "", native_id or "")
        if len(d) >= 10 and API_FIPS_COUNTY.get(d[:2]) == usps:
            return self.names.get(STATE_FIPS[usps] + d[2:5])
        return None

    def fill(self, usps: str, rows: list[tuple[str, float, float, str | None]]) -> dict[str, str]:
        """rows: (well id, lat, lon, native_id) of wells with no county -> {well id: county}."""
        st = STATE_FIPS.get(usps)
        if not st or not rows:
            return {}
        out: dict[str, str] = {}
        rest = []
        for wid, lat, lon, nid in rows:
            c = self.from_api(usps, nid)
            if c:
                out[wid] = c
            else:
                rest.append((wid, lat, lon))
        if rest:
            import shapely
            tree, ids = self._tree(st)
            pts = shapely.points([r[2] for r in rest], [r[1] for r in rest])
            pi, gi = tree.query(pts, predicate="within")
            for p, g in zip(pi.tolist(), gi.tolist()):
                out.setdefault(rest[p][0], self.names[ids[g]] + " (from location)")
        return out


def usps_of(source_key: str) -> str | None:
    m = re.match(r"US-([A-Z]{2}):", source_key)
    return m.group(1) if m and m.group(1) in STATE_FIPS else None
