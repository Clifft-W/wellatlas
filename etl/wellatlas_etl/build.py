"""Turn synced NDJSON into the static files the app serves.

Outputs (data/out/):
  wells.pmtiles           vector tiles for the globe (needs tippecanoe on PATH)
  wells.geojson           plain GeoJSON, only when tippecanoe is missing (local preview)
  detail/<src>/<n>.json   full records (all raw fields), sharded by SHA-1 bucket
  search/<key>.json       search index shards (see search_keys), replacing any database
  manifest.json           per-source counts, buckets, sync time, errors
  registry.json           copy of the coverage registry

Every file is written deterministically (sorted keys, no timestamps inside
shards), so an unchanged well produces byte-identical files and the publisher
skips uploading it. That keeps storage writes close to zero between syncs.
"""
from __future__ import annotations

import json
import logging
import math
import re
import shutil
import subprocess
import unicodedata
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .schema import shard_of, status_category

log = logging.getLogger(__name__)
SHARD_TARGET = 2000          # max wells per detail shard
SHARD_BYTES = 700_000        # ...and roughly this many bytes, so one click downloads ~100-200 KB gzipped
VOLATILE = {"fetched_at"}    # changes every run; kept out of shards so files stay identical

# Words too common to be useful as a search shard key (they'd make giant shards)
STOPWORDS = {"llc", "inc", "co", "corp", "company", "corporation", "oil", "gas", "the", "and", "of", "ltd", "lp",
             "usa", "us", "operating", "energy", "resources", "petroleum", "exploration", "production", "partners",
             "well", "unit", "fed", "federal", "state", "sa", "de", "la", "el", "y"}


def _dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def fold(s: str) -> str:
    """Lowercase and strip accents: 'Añelo' -> 'anelo'."""
    return "".join(c for c in unicodedata.normalize("NFKD", s.lower()) if not unicodedata.combining(c))


def words(s: str | None) -> list[str]:
    return re.findall(r"[a-z0-9]+", fold(s or ""))


def digits(s: str | None) -> str:
    return re.sub(r"[^0-9a-z]", "", fold(s or ""))


def search_keys(name: str | None, operator: str | None, native_id: str | None) -> set[str]:
    """Shard keys a well is filed under. The web client derives the key from a
    query with the same rules (web/src/data.ts searchKey) and fetches one shard."""
    keys = {w[:3] for w in words(name) + words(operator)
            if len(w) >= 2 and w[0].isalpha() and w not in STOPWORDS}
    compact = digits(native_id)
    if len(compact) >= 6:
        keys.add("id-" + compact[:6])
    # North Sea style names ("6507/7-4", "9/13a-A12") are searched by their leading numbers
    if name and re.match(r"^\s*\d+\s*/", name):
        cname = digits(name)
        if len(cname) >= 3:
            keys.add("n-" + cname[:3])
    return keys


def _color(r: dict[str, Any]) -> str:
    c = r.get("category") or status_category(r.get("status"), r.get("kind", "well"), r.get("well_type"))
    t = (r.get("well_type") or "").lower()
    if c == "producing" and any(k in t for k in ("inject", "disposal", "storage")):
        return "injection"
    return c


def build_all(data: Path, reg: dict[str, Any]) -> dict[str, Any]:
    raw, out = data / "raw", data / "out"
    if out.exists():
        shutil.rmtree(out)
    (out / "detail").mkdir(parents=True)
    (out / "search").mkdir()
    status = json.loads((data / "sync_status.json").read_text()) if (data / "sync_status.json").exists() else {}

    seq_path = out / "tiles_input.geojsonseq"
    manifest_sources: dict[str, Any] = {}
    fallback: list[dict[str, Any]] = []
    search: dict[str, list[list[Any]]] = defaultdict(list)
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
            uniq.sort(key=lambda r: r["id"])
            approx = sum(len(_dump({k: v for k, v in r.items() if k not in VOLATILE})) + 24 for r in uniq)
            buckets = max(1, math.ceil(len(uniq) / SHARD_TARGET), math.ceil(approx / SHARD_BYTES))
            shards: dict[int, dict[str, Any]] = defaultdict(dict)
            safe = key.replace(":", "__")
            for r in uniq:
                props = {k: v for k, v in {"id": r["id"], "n": r.get("name"), "o": r.get("operator"),
                         "s": r.get("status"), "t": r.get("well_type"), "k": r.get("kind"),
                         "r": r.get("region"), "src": safe,
                         "c": _color(r)}.items()
                         if v not in (None, "")}
                feat = {"type": "Feature", "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
                        "properties": props}
                seq.write(_dump(feat) + "\n")
                fallback.append(feat)
                total += 1
                rec = {k: v for k, v in r.items() if k not in VOLATILE}
                rec["category"] = props["c"]  # same color category as the map dot
                shards[shard_of(r["id"], buckets)][r["id"]] = rec
                entry = [r["id"], r.get("name"), r.get("operator"), r.get("native_id"), r.get("region"),
                         r["lat"], r["lon"], safe]
                for sk in search_keys(r.get("name"), r.get("operator"), r.get("native_id")):
                    search[sk].append(entry)
            d = out / "detail" / safe
            d.mkdir(parents=True, exist_ok=True)
            for i, items in shards.items():
                (d / f"{i}.json").write_text(_dump(items), encoding="utf-8")
            st = status.get(key, {})
            manifest_sources[key] = {"path": safe, "count": len(uniq), "buckets": buckets,
                                     "synced_at": st.get("synced_at"), "ok": st.get("ok", True),
                                     "error": st.get("error")}
            log.info("%s: %d wells, %d shards", key, len(uniq), buckets)

    for sk, entries in search.items():
        entries.sort(key=lambda e: e[0])
        (out / "search" / f"{sk}.json").write_text(_dump(entries), encoding="utf-8")
    log.info("search: %d shards, largest %d entries", len(search), max((len(v) for v in search.values()), default=0))

    # sources that failed and never produced a file still appear, with their error
    for key, st in status.items():
        if key.startswith("prod:"):
            continue
        manifest_sources.setdefault(key, {"path": key.replace(":", "__"), "count": 0, "buckets": 0,
                                          "synced_at": st.get("synced_at"), "ok": False, "error": st.get("error")})

    if shutil.which("tippecanoe") and total:
        subprocess.run(["tippecanoe", "-o", str(out / "wells.pmtiles"), "-l", "wells", "-zg",
                        "--drop-densest-as-needed", "--extend-zooms-if-still-dropping", "-r1",
                        "--force", "--quiet", "-P", str(seq_path)], check=True)
    elif total:
        log.warning("tippecanoe not found: writing wells.geojson for local preview only")
        (out / "wells.geojson").write_text(_dump({"type": "FeatureCollection", "features": fallback}))

    manifest = {"built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "total": total, "tiles": "wells.pmtiles" if (out / "wells.pmtiles").exists() else None,
                "geojson": "wells.geojson" if (out / "wells.geojson").exists() else None,
                "search": "search/", "sources": manifest_sources}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    shutil.copy(data.parent / "registry" / "sources.json", out / "registry.json")
    seq_path.unlink()
    return manifest
