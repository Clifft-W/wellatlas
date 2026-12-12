import json
from pathlib import Path

import pytest

from wellatlas_etl import registry
from wellatlas_etl.adapters import arcgis, csv_points
from wellatlas_etl.build import build_all
from wellatlas_etl.schema import auto_field_map, make_id, shard_of, status_category, to_iso_date


# ---------- fake ArcGIS server ------------------------------------------------
class FakeResp:
    def __init__(self, data):
        self._d = data
    def raise_for_status(self):
        pass
    def json(self):
        return self._d


class FakeArcGIS:
    """Mimics a FeatureServer layer with pagination and 5 features, page size 2."""
    headers: dict = {}

    def __init__(self, n=5, paginate=True):
        self.feats = [{"attributes": {"OBJECTID": i, "API_NO": f"33-053-{i:05d}", "WELL_NAME": f"Test {i}",
                                      "OPERATOR": "Acme", "SPUD_DATE": 1609459200000},
                       "geometry": {"x": -103.0 + i * 0.01, "y": 47.8}} for i in range(1, n + 1)]
        self.paginate = paginate
        self.calls = 0

    def get(self, url, params=None, timeout=None):
        self.calls += 1
        if url.endswith("/query"):
            if params.get("returnIdsOnly"):
                return FakeResp({"objectIds": [f["attributes"]["OBJECTID"] for f in self.feats]})
            if "objectIds" in params:
                ids = {int(x) for x in params["objectIds"].split(",")}
                return FakeResp({"features": [f for f in self.feats if f["attributes"]["OBJECTID"] in ids]})
            off, n = params["resultOffset"], params["resultRecordCount"]
            return FakeResp({"features": self.feats[off:off + n]})
        return FakeResp({"maxRecordCount": 2, "advancedQueryCapabilities": {"supportsPagination": self.paginate},
                         "fields": [{"name": "OBJECTID", "type": "esriFieldTypeOID"},
                                    {"name": "API_NO", "alias": "API Number"},
                                    {"name": "WELL_NAME", "alias": "Well Name"},
                                    {"name": "OPERATOR", "alias": "Operator"},
                                    {"name": "SPUD_DATE", "alias": "Spud Date"}]})


@pytest.mark.parametrize("paginate", [True, False])
def test_arcgis_reads_every_page_and_keeps_raw_fields(monkeypatch, paginate):
    monkeypatch.setattr(arcgis.time, "sleep", lambda *_: None)
    fake = FakeArcGIS(paginate=paginate)
    wells = list(arcgis.read_layer("US-XX", "US-XX:wells", {"url": "https://x/FeatureServer/0", "fields": "auto"},
                                   session=fake))
    assert len(wells) == 5
    w = wells[0]
    assert w.id == "US-XX:33-053-00001"
    assert w.name == "Test 1" and w.operator == "Acme"
    assert w.spud_date == "2021-01-01"
    assert w.raw["API_NO"] == "33-053-00001"          # nothing dropped
    assert w.labels["API_NO"] == "API Number"         # publisher's label kept


def test_auto_field_map_uses_aliases():
    m = auto_field_map([{"name": "F1", "alias": "Well Name"}, {"name": "wlbNsDecDeg"}, {"name": "wlbEwDecDeg"}])
    assert m["name"] == "F1" and m["lat"] == "wlbNsDecDeg" and m["lon"] == "wlbEwDecDeg"


def test_csv_reader_and_invalid_coords_dropped():
    text = "API,Well Name,Latitude,Longitude\n1,A,35.1,-97.2\n2,B,0,0\n3,C,,\n"
    wells = list(csv_points.read_text("US-OK", "US-OK:wells", {"fields": "auto"}, text))
    assert [w.native_id for w in wells] == ["1"]


def test_ids_dates_and_shards_are_stable():
    assert make_id("NO", "7/7-1 A") == "NO:7-7-1-A"
    assert to_iso_date("03/15/2019") == "2019-03-15"
    assert shard_of("US-ND:33-053-00001", 7) == shard_of("US-ND:33-053-00001", 7)


def test_build_writes_tiles_input_shards_search_and_manifest(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(arcgis.time, "sleep", lambda *_: None)
    data = tmp_path / "data"
    (data / "raw").mkdir(parents=True)
    (tmp_path / "registry").mkdir()
    (tmp_path / "registry" / "sources.json").write_text("{}")
    wells = list(arcgis.read_layer("US-XX", "US-XX:wells", {"url": "u", "fields": "auto"}, session=FakeArcGIS()))
    (data / "raw" / "US-XX__wells.ndjson").write_text("\n".join(json.dumps(w.to_dict()) for w in wells))
    (data / "sync_status.json").write_text(json.dumps({
        "US-XX:wells": {"ok": True, "count": 5, "synced_at": "2026-12-10T00:00:00+00:00"},
        "US-YY:wells": {"ok": False, "error": "HTTPError: 503"}}))
    m = build_all(data, {})
    assert m["total"] == 5
    assert m["sources"]["US-XX:wells"]["buckets"] == 1
    assert m["sources"]["US-YY:wells"]["error"] == "HTTPError: 503"   # failures surface in the app
    shard = json.loads((data / "out" / "detail" / "US-XX__wells" / "0.json").read_text())
    assert shard["US-XX:33-053-00003"]["raw"]["WELL_NAME"] == "Test 3"
    assert "CREATE VIRTUAL TABLE wells_fts" in (data / "out" / "search.sql").read_text()


# ---------- registry quality gate ---------------------------------------------
REG = registry.load()


@pytest.mark.parametrize("region", REG["regions"], ids=lambda r: r["id"])
def test_registry_entries_are_complete(region):
    for key in ("id", "name", "level", "agency", "status", "verification", "datasets", "missing"):
        assert key in region, f"{region['id']} missing {key}"
    assert region["status"] in {"integrated", "partial", "planned", "paid_only", "not_public", "unknown"}
    if region["verification"] != "unverified":
        assert region["verified_from"], "verified entries must cite sources"
        assert region["last_verified"]
    for ds in region["datasets"]:
        assert ds["kind"] in REG["kinds"] and ds["access"] in REG["access_levels"]
        assert ds["url"].startswith("https://")
    for m in region["missing"]:
        for k in ("kind", "reason", "how_to_get", "price", "where"):
            assert k in m, f"{region['id']} missing-entry lacks {k}"


def test_runnable_sources_have_urls():
    rs = registry.runnable_sources(REG)
    assert {r.key for r in rs} >= {"US-ND:rigs", "US-CO:wells"}
    assert all(r.cfg["url"].startswith("https://") for r in rs)


@pytest.mark.parametrize("raw,cat", [("Plugged and Abandoned", "plugged"), ("PA", "plugged"),
    ("Producing", "producing"), ("Shut-In", "shut_in"), ("Drilling", "drilling"),
    ("Permitted Location", "permitted"), ("Water Injection", "injection"), (None, "other")])
def test_status_category(raw, cat):
    assert status_category(raw) == cat
