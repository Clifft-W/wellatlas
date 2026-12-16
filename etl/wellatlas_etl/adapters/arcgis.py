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

from ..schema import Well, apply_codes, auto_field_map, build_well, make_id

log = logging.getLogger(__name__)
UA = "WellAtlas/0.1 (open-source well map; contact via project repo)"


class ArcGISLayer:
    def __init__(self, url: str, session: requests.Session | None = None,
                 timeout: int = 60, polite_delay: float = 0.25):
        self.url = url.rstrip("/")
        self.s = session or requests.Session()
        self.s.headers["User-Agent"] = UA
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
            oid = self._oid_field()
            for i in range(0, len(ids), size):
                chunk = ids[i:i + size]
                # An ID range instead of a list of IDs: same rows (ids holds every match), but a
                # short URL; some servers answer 404 to a 2,000-ID query string.
                d = self._get("/query", where=f"({where}) AND {oid} >= {chunk[0]} AND {oid} <= {chunk[-1]}",
                              outFields="*", outSR=4326, returnGeometry="true")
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


def read_related(cfg: dict[str, Any], session: requests.Session | None) -> dict[str, dict[str, Any]]:
    """Fetch one related table and group its rows by the join key.

    cfg: {"url": ".../FeatureServer/5001", "label": "Casing", "kind": "completions",
          "key": "wlbNpdidWellbore", "drop": ["wlbName"]}
    """
    t = ArcGISLayer(cfg["url"], session=session)
    labels = t.labels()
    oid = t._oid_field()
    drop = {oid, cfg["key"], *cfg.get("drop", [])}
    grouped: dict[str, list[dict[str, Any]]] = {}
    for feat in t.features():
        a = feat.get("attributes", {})
        k = a.get(cfg["key"])
        if k is None:
            continue
        grouped.setdefault(str(k), []).append((a.get(oid) or 0, {c: v for c, v in a.items() if c not in drop}))
    return {k: {"kind": cfg.get("kind", "other"),
                "labels": {c: labels.get(c, c) for c in labels if c not in drop},
                "rows": [r for _, r in sorted(rows, key=lambda x: x[0])]}
            for k, rows in grouped.items()}


def read_layer(region: str, source: str, cfg: dict[str, Any],
               session: requests.Session | None = None) -> Iterator[Well]:
    if cfg.get("related"):
        # Small enough to hold in memory: read wells, then attach every related table to its well
        wells = list(_read_main(region, source, cfg, session))
        join = cfg.get("join_field") or cfg["related"][0]["key"]
        for rc in cfg["related"]:
            table = read_related(rc, session)
            log.info("%s related '%s': %d wells have rows", source, rc["label"], len(table))
            for w in wells:
                hit = table.get(str(w.raw.get(join)))
                if hit:
                    w.related[rc["label"]] = hit
        yield from wells
        return
    yield from _read_main(region, source, cfg, session)


def _read_main(region: str, source: str, cfg: dict[str, Any],
               session: requests.Session | None = None) -> Iterator[Well]:
    layer = ArcGISLayer(cfg["url"], session=session)
    labels = layer.labels()
    fields_cfg = cfg.get("fields", "auto")
    fmap = auto_field_map(layer.meta.get("fields", [])) if fields_cfg == "auto" else dict(fields_cfg)
    log.info("%s field map: %s", source, fmap)
    kind = "rig" if cfg.get("layer") == "rigs" else "well"
    seen: set[str] = set()
    exclude = set(cfg.get("exclude_fields", []))  # columns known to be wrong in a republished copy
    for feat in layer.features(where=cfg.get("where", "1=1")):
        lat, lon = _point(feat.get("geometry"))
        if exclude:
            feat["attributes"] = {k: v for k, v in (feat.get("attributes") or {}).items() if k not in exclude}
        w = build_well(region, source, feat.get("attributes", {}), fmap, labels,
                       lat, lon, kind=kind, source_url=cfg["url"])
        if w:
            apply_codes(w, cfg)
            if cfg.get("api_state"):  # e.g. Wyoming stores 105001 for API 49-001-05001
                d = "".join(ch for ch in str(w.native_id) if ch.isdigit())
                if d and len(d) <= 8:
                    d = d.zfill(8)
                    w.native_id = f"{cfg['api_state']}-{d[:3]}-{d[3:]}"
                    w.id = make_id(region, w.native_id)
            if cfg.get("skip_duplicates"):  # one row per completion (e.g. Saskatchewan): keep the first
                if w.id in seen:
                    continue
                seen.add(w.id)
            fb = cfg.get("fallback_id_field")  # e.g. Kansas KID: wells with no API, or an API shared by two wells
            if fb:
                a = feat.get("attributes", {})
                if not str(w.native_id or "").strip() or w.id.endswith(":unknown"):
                    w.native_id = f"{fb}-{a.get(fb)}"
                    w.id = make_id(region, w.native_id)
                elif w.id in seen:
                    w.id = make_id(region, f"{w.native_id}-{a.get(fb)}")
                seen.add(w.id)
            if cfg.get("name_fields"):  # e.g. California: LeaseName + WellNumber
                a = feat.get("attributes", {})
                w.name = " ".join(str(a.get(f) or "").strip() for f in cfg["name_fields"]).strip() or w.name
            yield w
