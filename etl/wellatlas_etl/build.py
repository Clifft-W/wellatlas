"""Turn synced NDJSON into what the app serves.

Outputs (data/out/):
  wells.pmtiles           vector tiles for the globe (needs tippecanoe on PATH)
  wells.geojson           same points as plain GeoJSON when the set is small (dev/fallback)
  detail/<src>/<n>.json   full records (all raw fields), sharded by SHA-1 bucket
  search.sql              D1 schema + FTS5 index for name/API/operator search
  manifest.json           per-source counts, buckets, sync time, errors + registry stamp
"""
from __future__ import annotations

import json
import logging
import math
import shutil
import subprocess
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .schema import shard_of, status_category

log = logging.getLogger(__name__)
SHARD_TARGET = 2000          # wells per detail shard (~1-3 MB JSON before gzip)
GEOJSON_FALLBACK_MAX = 50_000


def _sql(v: Any) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, (int, float)):
        return repr(v)
    return "'" + str(v).replace("'", "''") + "'"


def build_all(data: Path, reg: dict[str, Any]) -> dict[str, Any]:
    raw, out = data / "raw", data / "out"
    if out.exists():
        shutil.rmtree(out)
    (out / "detail").mkdir(parents=True)
    status = json.loads((data / "sync_status.json").read_text()) if (data / "sync_status.json").exists() else {}

    seq_path = out / "tiles_input.geojsonseq"
    sql = ["DROP TABLE IF EXISTS wells;", "DROP TABLE IF EXISTS wells_fts;",
           "CREATE TABLE wells (id TEXT PRIMARY KEY, native_id TEXT, name TEXT, operator TEXT,"
           " region TEXT, source TEXT, kind TEXT, lat REAL, lon REAL);",
           "CREATE VIRTUAL TABLE wells_fts USING fts5(id UNINDEXED, native_id, name, operator,"
           " tokenize='unicode61 remove_diacritics 2');"]
    manifest_sources: dict[str, Any] = {}
    fallback: list[dict[str, Any]] = []
    total = 0

    with seq_path.open("w", encoding="utf-8") as seq:
        for f in sorted(raw.glob("*.ndjson")):
            key = f.stem.replace("__", ":")
            recs = [json.loads(line) for line in f.open(encoding="utf-8") if line.strip()]
            seen: set[str] = set()
            uniq = []
            for r in recs:  # some services return duplicates across pages
                if r["id"] not in seen:
                    seen.add(r["id"])
                    uniq.append(r)
            buckets = max(1, math.ceil(len(uniq) / SHARD_TARGET))
            shards: dict[int, dict[str, Any]] = defaultdict(dict)
            safe = key.replace(":", "__")
            for r in uniq:
                props = {k: v for k, v in {"id": r["id"], "n": r.get("name"), "o": r.get("operator"),
                         "s": r.get("status"), "t": r.get("well_type"), "k": r.get("kind"),
                         "r": r.get("region"), "src": safe,
                         "c": status_category(r.get("status"), r.get("kind", "well"), r.get("well_type"))}.items() if v not in (None, "")}
                feat = {"type": "Feature", "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
                        "properties": props}
                seq.write(json.dumps(feat, ensure_ascii=False) + "\n")
                if total < GEOJSON_FALLBACK_MAX:
                    fallback.append(feat)
                total += 1
                shards[shard_of(r["id"], buckets)][r["id"]] = r
                sql.append("INSERT INTO wells VALUES (" + ",".join(_sql(r.get(c)) for c in (
                    "id", "native_id", "name", "operator", "region", "source", "kind", "lat", "lon")) + ");")
                sql.append("INSERT INTO wells_fts VALUES (" + ",".join(_sql(r.get(c)) for c in (
                    "id", "native_id", "name", "operator")) + ");")
            d = out / "detail" / safe
            d.mkdir(parents=True, exist_ok=True)
            for i, items in shards.items():
                (d / f"{i}.json").write_text(json.dumps(items, ensure_ascii=False, default=str), encoding="utf-8")
            st = status.get(key, {})
            manifest_sources[key] = {"path": safe, "count": len(uniq), "buckets": buckets,
                                     "synced_at": st.get("synced_at"), "ok": st.get("ok", True),
                                     "error": st.get("error")}
            log.info("%s: %d wells, %d shards", key, len(uniq), buckets)

    # sources that failed and never produced a file still appear, with their error
    for key, st in status.items():
        manifest_sources.setdefault(key, {"path": key.replace(":", "__"), "count": 0, "buckets": 0,
                                          "synced_at": st.get("synced_at"), "ok": False, "error": st.get("error")})

    if total <= GEOJSON_FALLBACK_MAX:
        (out / "wells.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": fallback}))
    if shutil.which("tippecanoe") and total:
        subprocess.run(["tippecanoe", "-o", str(out / "wells.pmtiles"), "-l", "wells", "-zg",
                        "--drop-densest-as-needed", "--extend-zooms-if-still-dropping", "-r1",
                        "--force", "-P", str(seq_path)], check=True)
    else:
        log.warning("tippecanoe not found or no data: skipped wells.pmtiles (GeoJSON fallback only)")
    (out / "search.sql").write_text("\n".join(sql) + "\n", encoding="utf-8")

    manifest = {"built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "total": total, "tiles": "wells.pmtiles" if (out / "wells.pmtiles").exists() else None,
                "geojson": "wells.geojson" if (out / "wells.geojson").exists() else None,
                "sources": manifest_sources}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    shutil.copy(data.parent / "registry" / "sources.json", out / "registry.json")
    seq_path.unlink()
    return manifest
