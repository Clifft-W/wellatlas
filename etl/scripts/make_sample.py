"""Generate clearly-labelled SYNTHETIC preview data for the web app.

Runs the real build pipeline on fake records so the UI can be developed and
demoed before the live sync job has network access. Every name starts with
"SAMPLE" and the manifest carries `"sample": true`, which makes the app show a
banner saying the points are not real wells.

  python etl/scripts/make_sample.py   ->  web/public/data/
"""
import json
import random
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "etl"))
from wellatlas_etl import registry  # noqa: E402
from wellatlas_etl.build import build_all  # noqa: E402
from wellatlas_etl.schema import Well, make_id  # noqa: E402

rng = random.Random(7)
STATUSES = ["Producing", "Producing", "Producing", "Shut-In", "Plugged and Abandoned", "Permitted Location", "Drilling", "Water Injection"]
AREAS = [  # region, source key, centre lat/lon, spread, n, field labels
    ("US-ND", "US-ND:wells", 47.9, -103.3, 0.9, 900, {"API_NO": "API Number", "WELL_NAME": "Well Name", "OPERATOR": "Operator",
        "STATUS": "Well Status", "SPUD_DATE": "Spud Date", "TD": "Total Depth (ft)", "COUNTY": "County", "FIELD": "Field", "LEG_LOC": "Legal Location"}),
    ("US-CO", "US-CO:wells", 40.3, -104.6, 0.5, 500, {"API": "API", "Well_Name": "Well Name", "Operator": "Operator", "Facil_Stat": "Facility Status",
        "Spud_Date": "Spud Date", "Max_MD": "Measured Depth", "County": "County", "Field_Name": "Field"}),
    ("AR", "AR:wells", -38.4, -69.1, 0.7, 450, {"idpozo": "ID pozo", "sigla": "Sigla", "empresa": "Empresa", "estado": "Estado",
        "fecha_inicio": "Fecha inicio", "profundidad": "Profundidad (m)", "provincia": "Provincia", "areayacimiento": "Yacimiento"}),
    ("NO", "NO:wellbore", 60.6, 2.6, 1.6, 300, {"wlbNpdidWellbore": "NPDID wellbore", "wlbWellboreName": "Wellbore name", "wlbDrillingOperator": "Drilling operator",
        "wlbStatus": "Status", "wlbEntryDate": "Entry date", "wlbTotalDepth": "Total depth (MD) [m RKB]", "wlbField": "Field", "wlbPurpose": "Purpose"}),
]


def main() -> None:
    out_data = ROOT / "web" / "public" / "data"
    tmp = ROOT / "data_sample"
    shutil.rmtree(tmp, ignore_errors=True)
    (tmp / "raw").mkdir(parents=True)
    status = {}
    for region, key, lat0, lon0, spread, n, labels in AREAS:
        rows = []
        keys = list(labels)
        for i in range(n):
            lat, lon = lat0 + rng.gauss(0, spread / 2), lon0 + rng.gauss(0, spread)
            st = rng.choice(STATUSES)
            raw = {keys[0]: f"SAMPLE-{region}-{i:05d}", keys[1]: f"SAMPLE {rng.choice(['Johnson','Larsen','Rio','Fjord','Prairie'])} {i % 40 + 1}-{rng.randint(1, 36)}H",
                   keys[2]: "Sample Operator LLC", keys[3]: st, keys[4]: f"20{rng.randint(5, 25):02d}-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}",
                   keys[5]: rng.randint(6000, 21000), keys[6]: "Sample County", keys[7]: "Sample Field"}
            if len(keys) > 8:
                raw[keys[8]] = f"SEC {rng.randint(1, 36)} T{rng.randint(140, 160)}N R{rng.randint(90, 104)}W"
            raw["NOTE"] = "Synthetic preview record. Not a real well."
            w = Well(id=make_id(region, raw[keys[0]]), region=region, source=key, native_id=raw[keys[0]], lat=round(lat, 6), lon=round(lon, 6),
                     name=raw[keys[1]], operator=raw[keys[2]], status=st, spud_date=raw[keys[4]], total_depth=float(raw[keys[5]]),
                     county=raw[keys[6]], field_name=raw[keys[7]], raw=raw, labels={**labels, "NOTE": "Note"}, source_url=None)
            rows.append(w.to_dict())
        (tmp / "raw" / f"{key.replace(':', '__')}.ndjson").write_text("\n".join(json.dumps(r) for r in rows))
        status[key] = {"ok": True, "count": n, "synced_at": "2026-12-10T21:00:00+00:00", "error": None}
    rigs = []
    for i in range(14):
        lat, lon = 47.9 + rng.gauss(0, 0.4), -103.3 + rng.gauss(0, 0.8)
        raw = {"api": f"SAMPLE-RIG-{i:03d}", "rig": f"Sample Rig {i + 1}", "rigoperator": "Sample Drilling Co", "well_name": f"SAMPLE Target {i + 1}-H",
               "welloperator": "Sample Operator LLC", "rigstatus": "Active", "county": "MCK", "lat": lat, "long": lon}
        rigs.append(Well(id=make_id("US-ND", raw["api"]), region="US-ND", source="US-ND:rigs", native_id=raw["api"], lat=round(lat, 6), lon=round(lon, 6),
                         name=raw["well_name"], operator=raw["welloperator"], status="Drilling", kind="rig", raw=raw,
                         labels={"api": "Api", "rig": "Rig Name", "rigoperator": "Rig Operator", "well_name": "Well_Name", "welloperator": "WellOperator",
                                 "rigstatus": "Rig Status", "county": "County", "lat": "lat", "long": "Long"}).to_dict())
    (tmp / "raw" / "US-ND__rigs.ndjson").write_text("\n".join(json.dumps(r) for r in rigs))
    status["US-ND:rigs"] = {"ok": True, "count": len(rigs), "synced_at": "2026-12-10T21:00:00+00:00", "error": None}
    status["US-CO:wells"]["ok"] = True
    status["GB:wells"] = {"ok": False, "error": "Sample of a failed feed: HTTPError 503 from source", "synced_at": None}
    (tmp / "sync_status.json").write_text(json.dumps(status))

    (tmp.parent / "registry").exists() or None
    m = build_all(tmp, registry.load())
    m["sample"] = True
    (tmp / "out" / "manifest.json").write_text(json.dumps(m, indent=2))
    shutil.rmtree(out_data, ignore_errors=True)
    shutil.copytree(tmp / "out", out_data)
    shutil.rmtree(tmp)
    print(f"sample data: {m['total']} points -> {out_data}")


if __name__ == "__main__":
    main()
