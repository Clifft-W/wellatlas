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
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from anyascii import anyascii

from .counties import Counties, usps_of
from .registry import runnable_sources
from .schema import shard_of, status_category

log = logging.getLogger(__name__)
SHARD_TARGET = 2000          # max wells per detail shard
SHARD_BYTES = 700_000        # ...and roughly this many bytes, so one click downloads ~100-200 KB gzipped
VOLATILE = {"fetched_at"}    # changes every run; kept out of shards so files stay identical

# Words too common to be useful as a search shard key (they'd make giant shards)
STOPWORDS = {"llc", "inc", "co", "corp", "company", "corporation", "oil", "gas", "the", "and", "of", "ltd", "lp",
             "usa", "us", "operating", "energy", "resources", "petroleum", "exploration", "production", "partners",
             "well", "unit", "fed", "federal", "state", "sa", "de", "la", "el", "y"}


def write_gz(path: Path, text: str) -> None:
    """Detail and search files are stored gzipped (~8x smaller in R2; the browser unzips them).
    mtime=0 and a fixed level keep the bytes identical when the content is, so unchanged files aren't re-uploaded."""
    import gzip
    path.with_name(path.name + ".gz").write_bytes(gzip.compress(text.encode("utf-8"), compresslevel=6, mtime=0))


def _dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def fold(s: str) -> str:
    """Lowercase ASCII spelling, so any script is searchable: 'Añelo' -> 'anelo', 'Прудовое' -> 'prudovoe'.
    Uses the same any-ascii tables as the web client (web/src/data.ts), so both derive identical keys."""
    return anyascii(s).lower()


def words(s: str | None) -> list[str]:
    return re.findall(r"[a-z0-9]+", fold(s or ""))


def digits(s: str | None) -> str:
    return re.sub(r"[^0-9a-z]", "", fold(s or ""))


def search_words(name: str | None, operator: str | None) -> set[str]:
    return {w for w in words(name) + words(operator) if len(w) >= 2 and w[0].isalpha() and w not in STOPWORDS}


def search_keys(name: str | None, operator: str | None, native_id: str | None, by_id: bool = True) -> set[str]:
    """Shard keys a well is filed under (before oversized word shards are split, see write_search).
    The web client derives the key from a query with the same rules (web/src/data.ts).
    ID keys are only made for numeric ID prefixes: the search box only looks those up, so a key like
    "id-ws0797" would be a file nobody can reach. by_id=False (registry "search_by_id": false) skips
    them for sources whose short IDs would give almost every well its own file."""
    keys = {w[:3] for w in search_words(name, operator)}
    compact = digits(native_id)
    if by_id and len(compact) >= 6 and compact[:6].isdigit():
        keys.add("id-" + compact[:6])
    # North Sea style names ("6507/7-4", "9/13a-A12") are searched by their leading numbers
    if name and re.match(r"^\s*\d+\s*/", name):
        cname = digits(name)
        if len(cname) >= 3:
            keys.add("n-" + cname[:3])
    return keys


SEARCH_SAMPLE = 200
SEARCH_MAX = 10000  # entries per word shard (~150 KB gzipped); bigger ones split into longer prefixes


def write_search(out: Path, other: dict[str, list[tuple[str, str]]], by_word: dict[str, list[tuple[str, str]]]) -> int:
    """Write search shards. Word shards are keyed by prefix: a prefix with more than SEARCH_MAX
    wells becomes {"split": n} and its wells move to n-letter prefixes; wells whose word is
    exactly the prefix go to "<prefix>_" (or {"common": 1, "sample": [...]} when even that is too big)."""
    d = out / "search"

    def rows(ws: list[str]) -> list[tuple[str, str]]:
        seen: dict[str, str] = {}
        for w in ws:
            for i, e in by_word[w]:
                seen.setdefault(i, e)
        return sorted(seen.items())

    def put(key: str, data: Any) -> None:
        txt = data if isinstance(data, str) else "[" + ",".join(e for _, e in data) + "]"
        write_gz(d / f"{key}.json", txt)

    n = 0

    def emit(prefix: str, ws: list[str]) -> None:
        nonlocal n
        r = rows(ws)
        n += 1
        if len(r) <= SEARCH_MAX or len(prefix) >= 12:
            put(prefix, r)
            return
        L = len(prefix) + 1
        put(prefix, _dump({"split": L}))
        exact = [w for w in ws if w == prefix]
        if exact:
            n += 1
            er = rows(exact)
            # too common to narrow a search on its own: keep an evenly spread sample (all regions) so a one-word search still shows wells
            put(prefix + "_", er if len(er) <= SEARCH_MAX else
                '{"common":1,"sample":[' + ",".join(e for _, e in er[::-(-len(er) // SEARCH_SAMPLE)][:SEARCH_SAMPLE]) + "]}")
        groups: dict[str, list[str]] = defaultdict(list)
        for w in ws:
            if w != prefix:
                groups[w[:L]].append(w)
        for k in sorted(groups):
            emit(k, groups[k])

    tops: dict[str, list[str]] = defaultdict(list)
    for w in by_word:
        tops[w[:3]].append(w)
    for k in sorted(tops):
        emit(k, sorted(tops[k]))
    for key, entries in sorted(other.items()):
        put(key, sorted(entries))
        n += 1
    return n


def _color(r: dict[str, Any]) -> str:
    c = r.get("category") or status_category(r.get("status"), r.get("kind", "well"), r.get("well_type"))
    t = (r.get("well_type") or "").lower()
    if c == "producing" and any(k in t for k in ("inject", "disposal", "storage", "steamflood", "waterflood", "cyclic steam", "pressure maintenance")):
        return "injection"
    return c


_COUNTIES: list = []


def derive_counties(f: Path, key: str, data: Path) -> dict[str, str]:
    """County for US wells the state publishes without one (see counties.py). Never fatal."""
    usps = usps_of(key)
    if not usps:
        return {}
    rows = []
    with f.open(encoding="utf-8") as fh:
        for line in fh:
            # cheap text check first: raw lines are json.dumps output, so a missing county reads "county": null
            if line.strip() and ('"county": null' in line or '"county": ""' in line or '"county"' not in line):
                r = json.loads(line)
                if not r.get("county") and r.get("lat") is not None:
                    rows.append((r["id"], r["lat"], r["lon"], r.get("native_id")))
    if not rows:
        return {}
    try:
        if not _COUNTIES:
            _COUNTIES.append(Counties(data / "cache" / "geo"))
        out = _COUNTIES[0].fill(usps, rows)
    except Exception as e:  # noqa: BLE001 - a missing county is not worth failing the build
        log.warning("%s: county lookup skipped: %s", key, e)
        return {}
    log.info("%s: county filled for %d of %d wells without one", key, len(out), len(rows))
    return out


def build_all(data: Path, reg: dict[str, Any]) -> dict[str, Any]:
    raw, out = data / "raw", data / "out"
    if out.exists():
        shutil.rmtree(out)
    (out / "detail").mkdir(parents=True)
    (out / "search").mkdir()
    status = json.loads((data / "sync_status.json").read_text()) if (data / "sync_status.json").exists() else {}

    seq_path = out / "tiles_input.geojsonseq"
    manifest_sources: dict[str, Any] = {}
    # Records are kept as compact JSON strings rather than Python dicts: about 10x less memory,
    # so ~1M wells fit comfortably on a 7 GB runner. Output is byte-identical to dumping dicts.
    search: dict[str, list[tuple[str, str]]] = defaultdict(list)
    by_word: dict[str, list[tuple[str, str]]] = defaultdict(list)
    total = 0
    no_id_search = {r.key for r in runnable_sources(reg) if r.cfg.get("search_by_id") is False} if "regions" in reg else set()

    with seq_path.open("w", encoding="utf-8") as seq:
        for f in sorted(raw.glob("*.ndjson")):
            key = f.stem.replace("__", ":")
            safe = key.replace(":", "__")
            kept: dict[str, tuple[str, str, int, list[str]]] = {}
            county = derive_counties(f, key, data)
            with f.open(encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    r = json.loads(line)
                    if r["id"] in kept:  # some services return duplicates across pages
                        continue
                    if r["id"] in county:
                        r["county"] = county[r["id"]]
                    base = {k: v for k, v in r.items() if k not in VOLATILE}
                    size = len(_dump(base)) + 24
                    props = {k: v for k, v in {"id": r["id"], "n": r.get("name"), "o": r.get("operator"),
                             "s": r.get("status"), "t": r.get("well_type"), "k": r.get("kind"),
                             "r": r.get("region"), "src": safe,
                             "c": _color(r)}.items()
                             if v not in (None, "")}
                    feat = {"type": "Feature", "geometry": {"type": "Point", "coordinates": [r["lon"], r["lat"]]},
                            "properties": props}
                    base["category"] = props["c"]  # same color category as the map dot
                    entry = _dump([r["id"], r.get("name"), r.get("operator"), r.get("native_id"), r.get("region"),
                                   r["lat"], r["lon"], safe])
                    for sk in search_keys(r.get("name"), r.get("operator"), r.get("native_id"), key not in no_id_search):
                        if sk.startswith(("id-", "n-")):
                            search[sk].append((r["id"], entry))
                    for w in search_words(r.get("name"), r.get("operator")):
                        by_word[w].append((r["id"], entry))
                    kept[r["id"]] = (_dump(base), _dump(feat), size, [])
            ids = sorted(kept)
            approx = sum(kept[i][2] for i in ids)
            buckets = max(1, math.ceil(len(ids) / SHARD_TARGET), math.ceil(approx / SHARD_BYTES))
            shards: dict[int, list[str]] = defaultdict(list)
            for i in ids:
                rec, feat, _, _ = kept[i]
                seq.write(feat + "\n")
                total += 1
                shards[shard_of(i, buckets)].append(_dump(i) + ":" + rec)
            n = len(ids)
            del kept, ids
            d = out / "detail" / safe
            d.mkdir(parents=True, exist_ok=True)
            for b, items in shards.items():
                write_gz(d / f"{b}.json", "{" + ",".join(items) + "}")
            del shards
            st = status.get(key, {})
            manifest_sources[key] = {"path": safe, "count": n, "buckets": buckets,
                                     "synced_at": st.get("synced_at"), "ok": st.get("ok", True),
                                     "error": st.get("error")}
            log.info("%s: %d wells, %d shards", key, n, buckets)

    log.info("search: %d shards", write_search(out, search, by_word))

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
        with (out / "wells.geojson").open("w", encoding="utf-8") as gj, seq_path.open(encoding="utf-8") as src:
            gj.write('{"features":[' + ",".join(l.rstrip("\n") for l in src) + '],"type":"FeatureCollection"}')

    manifest = {"built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "total": total, "tiles": "wells.pmtiles" if (out / "wells.pmtiles").exists() else None,
                "geojson": "wells.geojson" if (out / "wells.geojson").exists() else None,
                "search": "search/", "gz": True, "sources": manifest_sources}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2))
    shutil.copy(data.parent / "registry" / "sources.json", out / "registry.json")
    seq_path.unlink()
    return manifest
