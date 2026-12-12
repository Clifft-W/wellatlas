"""Generic ArcGIS REST FeatureServer/MapServer layer reader.

Most government sources (North Dakota, Colorado, Montana, UK NSTA, Norway
Sodir) publish through ArcGIS REST, so one adapter covers many regions.
It handles:
  * paging (resultOffset/resultRecordCount, else object-id batches)
  * reprojecting to WGS84 server-side (outSR=4326)
  * automatic field mapping when the registry says "fields": "auto"
  * keeping every attribute plus the publisher's field aliases
"""
from __future__ import annotations

import logging
import time
from typing import Any, Iterator

import requests

from ..schema import Well, auto_field_map, build_well

log = logging.getLogger(__name__)
UA = "WellAtlas/0.1 (open-source well map; contact via project repo)"


class ArcGISLayer:
    def __init__(self, url: str, session: requests.Session | None = None,
                 timeout: int = 60, polite_delay: float = 0.25):
        self.url = url.rstrip("/")
        self.s = session or requests.Session()
        self.s.headers.setdefault("User-Agent", UA)
        self.timeout = timeout
        self.delay = polite_delay  # be gentle with state servers
        self._meta: dict[str, Any] | None = None

    def _get(self, path: str = "", **params: Any) -> dict[str, Any]:
        params.setdefault("f", "json")
        for attempt in range(4):
            try:
                r = self.s.get(self.url + path, params=params, timeout=self.timeout)
                r.raise_for_status()
                data = r.json()
                if "error" in data:
                    raise RuntimeError(f"ArcGIS error: {data['error']}")
                return data
            except (requests.RequestException, ValueError, RuntimeError) as e:
                if attempt == 3:
                    raise
                wait = 2 ** attempt
                log.warning("retry %s in %ss: %s", self.url, wait, e)
                time.sleep(wait)
        raise AssertionError("unreachable")

    @property
    def meta(self) -> dict[str, Any]:
        if self._meta is None:
            self._meta = self._get()
        return self._meta

    def labels(self) -> dict[str, str]:
        return {f["name"]: f.get("alias") or f["name"] for f in self.meta.get("fields", [])}

    def features(self, where: str = "1=1", page_size: int | None = None) -> Iterator[dict[str, Any]]:
        max_rc = int(self.meta.get("maxRecordCount") or 1000)
        size = min(page_size or max_rc, max_rc)
        adv = self.meta.get("advancedQueryCapabilities") or {}
        if adv.get("supportsPagination", self.meta.get("supportsPagination", False)):
            offset = 0
            while True:
                d = self._get("/query", where=where, outFields="*", outSR=4326,
                              returnGeometry="true", resultOffset=offset,
                              resultRecordCount=size, orderByFields=self._oid_field())
                feats = d.get("features", [])
                yield from feats
                if len(feats) < size and not d.get("exceededTransferLimit"):
                    break
                offset += len(feats)
                time.sleep(self.delay)
        else:
            ids = self._get("/query", where=where, returnIdsOnly="true").get("objectIds") or []
            ids.sort()
            for i in range(0, len(ids), size):
                chunk = ids[i:i + size]
                d = self._get("/query", objectIds=",".join(map(str, chunk)), outFields="*",
                              outSR=4326, returnGeometry="true")
                yield from d.get("features", [])
                time.sleep(self.delay)

    def _oid_field(self) -> str:
        for f in self.meta.get("fields", []):
            if f.get("type") == "esriFieldTypeOID":
                return f["name"]
        return "OBJECTID"


def _point(geom: dict[str, Any] | None) -> tuple[float | None, float | None]:
    if not geom:
        return None, None
    if "x" in geom and "y" in geom:
        return geom["y"], geom["x"]
    # Polylines (directional paths): use the first vertex as the surface location
    for key in ("paths", "points"):
        if geom.get(key):
            first = geom[key][0]
            first = first[0] if isinstance(first[0], list) else first
            return first[1], first[0]
    return None, None


def read_layer(region: str, source: str, cfg: dict[str, Any],
               session: requests.Session | None = None) -> Iterator[Well]:
    layer = ArcGISLayer(cfg["url"], session=session)
    labels = layer.labels()
    fields_cfg = cfg.get("fields", "auto")
    fmap = auto_field_map(layer.meta.get("fields", [])) if fields_cfg == "auto" else dict(fields_cfg)
    log.info("%s field map: %s", source, fmap)
    kind = "rig" if cfg.get("layer") == "rigs" else "well"
    st_labels, ty_labels = cfg.get("status_labels", {}), cfg.get("type_labels", {})
    for feat in layer.features(where=cfg.get("where", "1=1")):
        lat, lon = _point(feat.get("geometry"))
        w = build_well(region, source, feat.get("attributes", {}), fmap, labels,
                       lat, lon, kind=kind, source_url=cfg["url"])
        if w:
            # agency codes -> plain words, keeping the code: "Plugged and abandoned (PA)"
            if w.status in st_labels:
                lab = st_labels[w.status]
                w.status = lab if lab == w.status else f"{lab} ({w.status})"
            if w.well_type in ty_labels:
                lab = ty_labels[w.well_type]
                w.well_type = lab if lab == w.well_type else f"{lab} ({w.well_type})"
            yield w
