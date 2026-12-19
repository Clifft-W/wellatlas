import re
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
            m = re.search(r"OBJECTID >= (\d+) AND OBJECTID <= (\d+)", params.get("where", ""))
            if m:  # ID-range page
                lo, hi = int(m.group(1)), int(m.group(2))
                return FakeResp({"features": [f for f in self.feats if lo <= f["attributes"]["OBJECTID"] <= hi]})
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
    import gzip
    gz = lambda p: json.loads(gzip.decompress(p.read_bytes()))  # noqa: E731
    shard = gz(data / "out" / "detail" / "US-XX__wells" / "0.json.gz")
    assert shard["US-XX:33-053-00003"]["raw"]["WELL_NAME"] == "Test 3"
    # search shards replace the database; files are deterministic so unchanged data re-uploads nothing
    test1 = gz(data / "out" / "search" / "tes.json.gz")
    assert len(test1) == 5 and test1[0][0] == "US-XX:33-053-00001"
    assert (data / "out" / "search" / "id-330530.json.gz").exists()
    first = (data / "out" / "detail" / "US-XX__wells" / "0.json.gz").read_bytes()
    build_all(data, {})
    assert (data / "out" / "detail" / "US-XX__wells" / "0.json.gz").read_bytes() == first
    assert "fetched_at" not in shard["US-XX:33-053-00003"]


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
        # plain http only where the publisher offers no https, and the registry says why
        assert ds["url"].startswith("https://") or (ds["url"].startswith("http://") and (ds.get("adapter") or ds).get("plain_http"))
    for m in region["missing"]:
        for k in ("kind", "reason", "how_to_get", "price", "where"):
            assert k in m, f"{region['id']} missing-entry lacks {k}"


def test_runnable_sources_have_urls():
    rs = registry.runnable_sources(REG)
    assert {r.key for r in rs} >= {"US-ND:rigs", "US-ND:wells"}
    assert all(r.cfg["url"].startswith("https://") or r.cfg.get("plain_http") for r in rs)


@pytest.mark.parametrize("raw,cat", [("Plugged and Abandoned", "plugged"), ("PA", "plugged"),
    ("Producing", "producing"), ("Shut-In", "shut_in"), ("Drilling", "drilling"),
    ("Permitted Location", "permitted"), ("Water Injection", "injection"), (None, "other")])
def test_status_category(raw, cat):
    assert status_category(raw) == cat


# ---------- search keys ------------------------------------------------------------
def test_search_keys_skip_stopwords_and_number_tokens():
    from wellatlas_etl.build import search_keys
    k = search_keys("JOHNSON 15-28H", "Hess Bakken Investments II, LLC", "33-053-06512-00-00")
    assert {"joh", "hes", "bak", "inv", "ii", "id-330530"} <= k
    assert "llc" not in k and "15" not in k
    assert search_keys("Añelo x-1", None, None) == {"ane"}


# ---------- R2 publisher budget ------------------------------------------------------
from wellatlas_etl import publish as pub  # noqa: E402


def test_plan_uploads_only_changed_files(tmp_path):
    (tmp_path / "a.json").write_text("same")
    (tmp_path / "b.json").write_text("new")
    remote = {"a.json": ('"' + pub.md5_of(tmp_path / "a.json") + '"', 4), "old.json": ("x", 1),
              "_meta/ledger.json": ("y", 1)}
    ups, dels, size = pub.plan(tmp_path, remote)
    assert [k for k, _ in ups] == ["b.json"]
    assert dels == ["old.json"]            # ledger is never deleted
    assert size == 7


def test_budget_blocks_before_free_tier():
    led = {"month": pub.month(), "class_a": pub.CLASS_A_MONTHLY_CAP - 10}
    with pytest.raises(pub.BudgetExceeded):
        pub.check_budget(led, 1, 20, 100)
    with pytest.raises(pub.BudgetExceeded):
        pub.check_budget(None, 1, 1, 100)                    # unreadable ledger -> stop
    with pytest.raises(pub.BudgetExceeded):
        pub.check_budget({"month": pub.month(), "class_a": 0}, 1, pub.RUN_CAP, 100)
    with pytest.raises(pub.BudgetExceeded):
        pub.check_budget({"month": pub.month(), "class_a": 0}, 1, 1, pub.STORAGE_CAP_BYTES + 1)
    ok = pub.check_budget({"month": "1999-01", "class_a": 999_999}, 1, 10, 100)   # new month resets
    assert ok["class_a"] == 13
    assert pub.CLASS_A_MONTHLY_CAP <= pub.CLASS_A_FREE * 0.5   # never more than half of the free tier


def test_number_name_keys_only_for_north_sea_style():
    from wellatlas_etl.build import search_keys
    assert "n-650" in search_keys("6507/7-4", None, "853")
    assert "n-913" in search_keys("9/13a-A12", None, None)
    assert not any(k.startswith("n-") for k in search_keys("21-8 SUNMARKE-USX O", None, None))


def test_production_split_and_merge_keeps_latest_revision(tmp_path):
    import gzip, io, zipfile
    from wellatlas_etl import production as P
    head = "ReportMonth,ReportYear,OpName,ApiCountyCode,ApiSequenceNumber,ApiSidetrack,WellStatus,FormationCode," + ",".join(P.CO_NUMERIC)
    def year_zip(rows):
        b = io.BytesIO()
        with zipfile.ZipFile(b, "w") as z:
            z.writestr("p.csv", head + "\n" + "\n".join(rows))
        return b.getvalue()
    blank = ",".join(["NULL"] * (len(P.CO_NUMERIC) - 2))
    P.split_co_year(year_zip([f"1,2024,ACME,123,00001,00,PR,NBRR ,31,100,{blank}"]), tmp_path / "c" / "US-CO__wells" / "2024")
    P.split_co_year(year_zip([f"1,2024,ACME,123,00001,00,PR,NBRR ,31,120,{blank}",       # revised in next year's file
                              f"2,2024,NEWCO,123,00001,00,PR,NBRR ,29,90,{blank}"]), tmp_path / "c" / "US-CO__wells" / "2025")
    info = P.build_production(tmp_path / "c", tmp_path / "out", "US-CO:wells")
    assert info["wells"] == 1 and info["first_month"] == 202401 and info["last_month"] == 202402
    from wellatlas_etl.schema import shard_of
    b = shard_of("US-CO:05-123-00001", P.PROD_BUCKETS)
    raw = (tmp_path / "out" / "prod" / "US-CO__wells" / f"{b}.json.gz").read_bytes()
    w = __import__("json").loads(gzip.decompress(raw))["US-CO:05-123-00001"]
    assert [r[6] for r in w["rows"]] == [120, 90]          # revision wins, months in order
    assert w["ops"] == ["ACME", "NEWCO"] and w["rows"][1][4] == 1
    again = P.build_production(tmp_path / "c", tmp_path / "out2", "US-CO:wells")
    assert (tmp_path / "out2" / "prod" / "US-CO__wells" / f"{b}.json.gz").read_bytes() == raw   # byte-identical


def test_search_splits_big_prefixes(tmp_path, monkeypatch):
    import json as _j
    from wellatlas_etl import build
    monkeypatch.setattr(build, "SEARCH_MAX", 3)
    (tmp_path / "search").mkdir()
    by_word = {"occ": [(f"a{i}", f'["a{i}"]') for i in range(5)],          # too common as an exact word
               "occidental": [("b1", '["b1"]'), ("b2", '["b2"]')],
               "ocean": [("c1", '["c1"]')]}
    build.write_search(tmp_path, {"id-123456": [("z", '["z"]')]}, by_word)
    import gzip
    rd = lambda k: _j.loads(gzip.decompress((tmp_path / "search" / f"{k}.json.gz").read_bytes()))  # noqa: E731
    assert rd("occ") == {"split": 4} and rd("occ_")["common"] == 1 and len(rd("occ_")["sample"]) == 5
    assert rd("occi") == [["b1"], ["b2"]]
    assert rd("oce") == [["c1"]] and rd("id-123456") == [["z"]]


def test_publish_batches_big_updates(tmp_path):
    from wellatlas_etl.publish import batch
    ups = [("search/a.json", tmp_path), ("manifest.json", tmp_path), ("detail/x/1.json", tmp_path), ("wells.pmtiles", tmp_path)]
    got, done = batch(ups, 2)
    assert not done and [k for k, _ in got] == ["detail/x/1.json", "wells.pmtiles"]
    got, done = batch(ups, 10)
    assert done and len(got) == 4


class FakeS3:
    """In-memory bucket counting paid LIST calls."""
    def __init__(self, objects):
        self.objects = dict(objects)  # key -> bytes
        self.list_calls = 0

    def get_object(self, Bucket, Key):
        import io as _io
        if Key not in self.objects:
            raise KeyError(Key)
        return {"Body": _io.BytesIO(self.objects[Key])}

    def put_object(self, Bucket, Key, Body, **kw):
        self.objects[Key] = Body if isinstance(Body, bytes) else Body.read()

    def get_paginator(self, name):
        fake = self
        class P:
            def paginate(self, Bucket):
                fake.list_calls += 1
                import hashlib as _h
                yield {"Contents": [{"Key": k, "ETag": f'"{_h.md5(v).hexdigest()}"', "Size": len(v)} for k, v in fake.objects.items()]}
        return P()

    def delete_objects(self, Bucket, Delete):
        for o in Delete["Objects"]:
            self.objects.pop(o["Key"], None)


def test_publish_uses_cached_index_instead_of_listing(tmp_path, monkeypatch):
    import json as _j
    (tmp_path / "a.json").write_text("1")
    (tmp_path / "manifest.json").write_text("{}")
    s3 = FakeS3({pub.LEDGER_KEY: _j.dumps({"month": pub.month(), "class_a": 0}).encode()})
    monkeypatch.setattr(pub, "client", lambda: s3)
    pub.publish(tmp_path, "b")
    assert s3.list_calls == 1 and pub.INDEX_KEY in s3.objects       # first run lists and writes the index
    led = pub.publish(tmp_path, "b")
    assert s3.list_calls == 1                                          # second run: no LIST at all
    assert led["last_run_ops"] == 2                                    # nothing changed: only ledger + index writes
    (tmp_path / "a.json").write_text("2")
    led = pub.publish(tmp_path, "b")
    assert s3.list_calls == 1 and led["last_run_ops"] == 3 and s3.objects["a.json"] == b"2"


def test_search_id_keys_only_for_numeric_prefixes():
    from wellatlas_etl.build import search_keys
    assert "id-330530" in search_keys(None, None, "33-053-06512-00-00")
    assert not any(k.startswith("id-") for k in search_keys(None, None, "WS0797-A"))
    assert not any(k.startswith("id-") for k in search_keys(None, None, "126133", by_id=False))


def test_daily_pacing_spreads_the_rest_of_the_month():
    from datetime import datetime, timezone
    from wellatlas_etl import publish as pub
    now = datetime(2026, 12, 15, 12, tzinfo=timezone.utc)
    assert pub.days_left_in_month(now) == 17
    assert pub.days_left_in_month(datetime(2026, 12, 31, tzinfo=timezone.utc)) == 1
    assert pub.days_left_in_month(datetime(2027, 2, 1, tzinfo=timezone.utc)) == 28
    led = {"month": pub.month(), "class_a": pub.CLASS_A_MONTHLY_CAP - 1700, "day": "1999-01-01"}
    share = pub.daily_room(led)
    assert 0 < share <= 1700
    spent = dict(led, day=pub.today(), day_start=led["class_a"], class_a=led["class_a"] + share)  # today's share used
    assert pub.daily_room(spent) == 0   # near the cap: no spare above the reserve either
    roomy = {"month": pub.month(), "class_a": 0, "day": "1999-01-01"}
    assert pub.daily_room(roomy) >= pub.CLASS_A_MONTHLY_CAP - pub.DAILY_RESERVE * 31
    half = dict(spent, class_a=led["class_a"] + share // 2)
    assert pub.daily_room(half) == share - share // 2
    assert pub.daily_room(None) == 0


def test_oracle_style_dates_in_english_and_spanish():
    from wellatlas_etl.schema import to_iso_date
    assert to_iso_date("16-NOV-2017") == "2017-11-16"
    assert to_iso_date("04-DIC-2017") == "2017-12-04"
    assert to_iso_date("1-ENE-1990") == "1990-01-01"


def test_split_ut_keeps_amended_report_and_sums_nothing(tmp_path):
    import io, zipfile, gzip, json
    from wellatlas_etl.production import split_ut
    csv_text = ("ReportPeriod,Received,IsAmended,Operator,Oper_No,Old_Oper_No,API,WellBore,FormationName,Entity,WellStatus,WellType,DaysProd,Oil,Gas,Water\n"
                "01/01/2025,03/25/2025,0,Acme,1,NULL,4303716221,0,GREEN RIVER   ,1,P,OW,30,100.0,50.0,10.0\n"
                "01/01/2025,05/02/2025,1,Acme,1,NULL,4303716221,0,GREEN RIVER   ,1,P,OW,31,120.0,55.0,12.0\n"
                "02/01/2025,03/25/2025,0,Acme,1,NULL,4303716221,1,WASATCH,1,S,GW,0,0.0,0.0,NULL\n")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Production2025To2029.csv", csv_text)
    assert split_ut(buf.getvalue(), tmp_path) == 2
    rows = [r for f in tmp_path.glob("*.json.gz") for w in json.loads(gzip.decompress(f.read_bytes())).values() for r in w["rows"]]
    rows.sort()
    assert rows[0] == [202501, "", "GREEN RIVER", "P / OW", 0, 31, 120, 55, 12]
    assert rows[1][:4] == [202502, "1", "WASATCH", "S / GW"] and rows[1][8] is None


def test_split_wv_monthly_columns(tmp_path, monkeypatch):
    import io, gzip, json, openpyxl
    from wellatlas_etl import production as P
    monkeypatch.setattr(P, "_WV_IDS", {"__loaded__": "", "4700100060": "US-WV:47-001-00060-00-00"})
    wb = openpyxl.Workbook(); ws = wb.active
    mon = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    ws.append(["Year", "API", "County", "Reporting_RP", "Operator", "Well Type"] + [f"{m}_{p}" for p in ("Gas", "Oil", "Water") for m in mon])
    ws.append([2024, 4700100060, "Barbour", "RP LLC", "OP LLC", "VERT"] + [10] + [0] * 11 + [0] * 12 + [0, 5] + [0] * 10)
    ws.append([2024, 4799999999, "Nowhere", "X", "X", "VERT"] + [1] * 36)  # not on the map: skipped
    buf = io.BytesIO(); wb.save(buf)
    out = tmp_path / "prod" / "US-WV__wells" / "2024"
    assert P.split_wv(buf.getvalue(), out) == 2
    rows = [r for f in out.glob("*.json.gz") for w in json.loads(gzip.decompress(f.read_bytes())).values() for r in w["rows"]]
    assert sorted(rows) == [[202401, "RP LLC", "VERT", "Barbour", 0, None, 0, 10, 0], [202402, "RP LLC", "VERT", "Barbour", 0, None, 0, 0, 5]]


def test_split_br_rates_to_monthly_volumes(tmp_path, monkeypatch):
    import io, zipfile, gzip, json
    from wellatlas_etl import production as P
    monkeypatch.setattr(P, "_BR_IDS", {"__loaded__": "", "7MRO10BRJS": "BR:1"})
    head = "Estado;Bacia;Nome Poço ANP;Nome Poço Operador;Campo;Operador;Contrato;Período;Óleo;Cond;Petróleo;GA;GN;GT;Roy;Água;Instalação;Tipo;Tempo\n"
    row = "Rio de Janeiro;Santos;7-MRO-10B-RJS;x;MERO;Petrobras;1;2023/12;1000;0;1.000,5;10;0;10;0;2,5;FPSO GUANABARA;UEP;720\n"
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("2023_12_producao_PreSal.csv", ("﻿" + head + row).encode("utf-8"))
    out = tmp_path / "prod" / "BR__wells" / "2023-12"
    assert P.split_br(buf.getvalue(), out) == 1
    (w,) = [w for f in out.glob("*.json.gz") for w in json.loads(gzip.decompress(f.read_bytes())).values()]
    assert w["ops"] == ["Petrobras"]
    assert w["rows"][0] == [202312, "FPSO GUANABARA", "MERO", "Pre-salt", 0, 30.0, round(1000.5 * 31, 1), round(10 * 31 * 35.3147, 1), 77.5]


def test_overpass_reader_maps_osm_tags(monkeypatch):
    from wellatlas_etl.adapters import overpass
    monkeypatch.setattr(overpass, "PAUSE", 0)
    monkeypatch.setattr(overpass, "_run", {"queries": 0, "seconds": 0.0, "down": False})
    class R:
        status_code = 200
        def raise_for_status(self): pass
        def json(self): return {"elements": [
            {"type": "node", "id": 5, "lat": 25.1, "lon": 49.2, "tags": {"man_made": "petroleum_well", "name": "Ghawar 1", "operator": "Saudi Aramco", "source": "bing"}},
            {"type": "way", "id": 7, "center": {"lat": 10.2, "lon": -61.5}, "tags": {"disused:man_made": "petroleum_well", "ref": "FO-12"}},
            {"type": "node", "id": 9, "tags": {"man_made": "petroleum_well"}}]}  # no position: skipped
    class S:
        headers = {}
        def __init__(self): self.q = None
        def post(self, url, data, timeout): self.q = data["data"]; return R()
    s = S()
    wells = list(overpass.read_layer("SA", "SA:osm", {"iso": "SA"}, session=s))
    assert 'area["ISO3166-1"="SA"]' in s.q and "out center tags" in s.q
    assert [w.native_id for w in wells] == ["node/5", "way/7"]
    assert wells[0].name == "Ghawar 1" and wells[0].operator == "Saudi Aramco" and "source" not in wells[0].raw
    assert wells[0].source_url == "https://www.openstreetmap.org/node/5"
    assert wells[1].name == "FO-12" and wells[1].status.startswith("Disused")


def test_overpass_defers_instead_of_failing(monkeypatch):
    import pytest as _p
    import requests as _rq
    from wellatlas_etl.adapters import overpass
    monkeypatch.setattr(overpass, "PAUSE", 0)
    monkeypatch.setattr(overpass, "_run", {"queries": 0, "seconds": 0.0, "down": False, "fails": 0})
    class S:
        headers = {}
        calls = 0
        def post(self, *a, **k):
            S.calls += 1
            raise _rq.ConnectionError("down")
    with _p.raises(overpass.Deferred):
        list(overpass.read_layer("RU", "RU:osm", {"iso": "RU"}, session=S()))
    assert S.calls == 3 and not overpass._run["down"]   # one busy country doesn't stop the run
    with _p.raises(overpass.Deferred):
        list(overpass.read_layer("IQ", "IQ:osm", {"iso": "IQ"}, session=S()))
    assert S.calls == 6 and overpass._run["down"]       # two in a row does
    with _p.raises(overpass.Deferred):  # the rest of the run doesn't even try
        list(overpass.read_layer("SA", "SA:osm", {"iso": "SA"}, session=S()))
    assert S.calls == 6
    monkeypatch.setattr(overpass, "_run", {"queries": overpass.MAX_PER_RUN, "seconds": 0.0, "down": False})
    with _p.raises(overpass.Deferred):
        list(overpass.read_layer("SA", "SA:osm", {"iso": "SA"}, session=S()))


def test_osm_world_parses_qlever_and_assigns_regions(tmp_path):
    from wellatlas_etl import osm_world as ow
    from shapely.geometry import box
    from shapely.strtree import STRtree
    assert ow._point('"POINT(49.5 25.1)"^^<http://www.opengis.net/ont/geosparql#wktLiteral>') == (25.1, 49.5)
    assert ow._lit('"Ghawar 1"@en') == "Ghawar 1" and ow._lit("<https://www.openstreetmap.org/node/5>").endswith("node/5")
    geoms = [box(34, 16, 55, 32), box(-62, 10, -60.9, 11)]     # stand-ins for Saudi Arabia and Trinidad
    tree = STRtree(geoms)
    pts = [{"lat": 25, "lon": 49, "kind": "well"},                 # on land in SA
           {"lat": 27, "lon": 56, "kind": "platform"},             # in the Gulf box, off the coast
           {"lat": 10.5, "lon": -60.5, "kind": "platform"},        # just off Trinidad, no sea box: nearest country
           {"lat": -40, "lon": 0, "kind": "platform"}]             # mid-ocean: nobody's
    g = ow.assign(pts, tree, geoms, ["SA", "TT"], [("SEA-PERSIAN-GULF", [26.0, 50.0, 30.5, 57.0])])
    assert len(g["SA"]) == 1 and len(g["SEA-PERSIAN-GULF"]) == 1 and len(g["TT"]) == 1 and sum(map(len, g.values())) == 3


def test_search_fold_transliterates_any_script():
    from wellatlas_etl.build import fold, search_words
    assert fold("Añelo") == "anelo"
    assert "prudovoe" in search_words("Прудовое", None)
    assert search_words("大庆油田", None) == {"daqingyoutian"}


def test_sync_refuses_a_collapsed_fetch(tmp_path):
    import pytest
    from wellatlas_etl.__main__ import Collapsed, check_not_collapsed
    cur = tmp_path / "US-PA__wells.ndjson"
    cur.write_text("{}\n")
    with pytest.raises(Collapsed):
        check_not_collapsed("US-PA:wells", 0, {"count": 224876}, cur)
    check_not_collapsed("US-PA:wells", 224000, {"count": 224876}, cur)   # normal churn passes
    check_not_collapsed("NEW:src", 0, {}, cur)                            # no history: allowed
    cur.unlink()
    check_not_collapsed("US-PA:wells", 0, {"count": 224876}, cur)        # nothing to protect


def test_county_from_texas_api_and_location(tmp_path):
    import json as _j
    from wellatlas_etl.counties import Counties, usps_of
    geo = tmp_path / "geo"
    geo.mkdir()
    sq = lambda x, y: {"type": "Polygon", "coordinates": [[[x, y], [x + 1, y], [x + 1, y + 1], [x, y + 1], [x, y]]]}
    fc = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "id": "48461", "properties": {"STATE": "48", "NAME": "Upton", "LSAD": "County"}, "geometry": sq(-102, 31)},
        {"type": "Feature", "id": "48103", "properties": {"STATE": "48", "NAME": "Crane", "LSAD": "County"}, "geometry": sq(-103, 31)},
    ] + [{"type": "Feature", "id": "x", "properties": {"STATE": "00", "NAME": "pad"}, "geometry": sq(0, 0)}]}
    (geo / "us_counties.geojson").write_text(_j.dumps(fc) + " " * 1_000_000)
    c = Counties(geo)
    assert usps_of("US-TX:wells") == "TX" and usps_of("US-OCS:gulf") is None
    got = c.fill("TX", [("a", 31.5, -102.5, "42-461-34886"),     # API says Upton
                        ("b", 31.5, -101.5, "loc-100250"),       # no API: point is in Upton
                        ("c", 31.5, -102.5, "42-103-00001"),     # API wins over the point
                        ("d", 10.0, 10.0, None)])                # nowhere
    assert got == {"a": "Upton County", "b": "Upton County (from location)", "c": "Crane County"}


def test_unmojibake_repairs_only_broken_text():
    from wellatlas_etl.__main__ import unmojibake
    broken = "куст 1081".encode("utf-8").decode("latin-1")
    assert unmojibake({"name": broken, "raw": {"x": [broken]}}) == {"name": "куст 1081", "raw": {"x": ["куст 1081"]}}
    assert unmojibake("Añelo") == "Añelo" and unmojibake("Ghawar") == "Ghawar" and unmojibake(3) == 3
    assert unmojibake("حقل") == "حقل"
