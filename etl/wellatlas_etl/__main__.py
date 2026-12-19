"""WellAtlas ETL command line.

  python -m wellatlas_etl list                      # show runnable sources
  python -m wellatlas_etl sync [--only KEY ...]     # fetch to data/raw/*.ndjson
  python -m wellatlas_etl build                     # tiles, detail shards, search shards, manifest

A failed source never stops the others: its error is written to the manifest
so the app can say "this region's data couldn't be refreshed" instead of
silently showing stale data.
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import traceback
from pathlib import Path
from datetime import datetime, timezone

from . import production, registry
from .adapters import READERS
from .adapters.overpass import Deferred
from .build import build_all

import os

# WELLATLAS_DATA lets a second workflow (OpenStreetMap, see osm.yml) keep its own raw files and status
DATA = Path(os.environ.get("WELLATLAS_DATA") or Path(__file__).resolve().parents[2] / "data").resolve()


def cmd_list(_: argparse.Namespace) -> int:
    for r in registry.runnable_sources(registry.load()):
        print(f"{r.key:28} {r.kind:12} {r.cfg['url']}")
    return 0


class Collapsed(Exception):
    """A server answered, but with far fewer wells than last time (e.g. an empty reply while it restarts)."""


def check_not_collapsed(key: str, n: int, prev: dict, current: Path) -> None:
    """Refuse a fetch that would wipe most of a source. Pennsylvania's server once answered with zero
    wells; trusting it deleted 225,000 wells from the map and cost ~16,000 R2 writes to put back.
    A real shrink this large never happens between runs, so the old file stays and the run is a failure."""
    before = prev.get("count") or 0
    if current.exists() and before >= 100 and n < before * 0.5:
        raise Collapsed(f"got {n} records, down from {before} last time; keeping the previous data")


def cmd_sync(args: argparse.Namespace) -> int:
    raw = DATA / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    status_path = DATA / "sync_status.json"
    status = json.loads(status_path.read_text()) if status_path.exists() else {}
    failures = 0
    for src in registry.runnable_sources(registry.load()):
        if args.only and src.key not in args.only:
            continue
        if args.types and src.cfg["type"] not in args.types:
            continue
        if args.skip_types and src.cfg["type"] in args.skip_types:
            continue
        started = datetime.now(timezone.utc).isoformat(timespec="seconds")
        tmp = raw / f"{src.key.replace(':', '__')}.ndjson.tmp"
        # Heavy sources (e.g. Texas: ~1,700 requests) refresh every N days instead of every run
        days = src.cfg.get("refresh_days")
        prev_ok = status.get(src.key, {})
        if days and tmp.with_suffix("").exists() and prev_ok.get("ok") and prev_ok.get("synced_at"):
            age = datetime.now(timezone.utc) - datetime.fromisoformat(prev_ok["synced_at"])
            if age.total_seconds() < days * 86400:
                logging.info("%s: fresh (synced %s), next refresh after %d days", src.key, prev_ok["synced_at"], days)
                continue
        try:
            n = 0
            with tmp.open("w", encoding="utf-8") as fh:
                for w in READERS[src.cfg["type"]](src.region, src.key, src.cfg):
                    fh.write(json.dumps(w.to_dict(), ensure_ascii=False, default=str) + "\n")
                    n += 1
            check_not_collapsed(src.key, n, prev_ok, tmp.with_suffix(""))
            tmp.replace(tmp.with_suffix(""))  # atomic swap: old data survives a failed run
            status[src.key] = {"ok": True, "count": n, "synced_at": started, "error": None}
            logging.info("%s: %d records", src.key, n)
        except Deferred as e:  # waits for a later run; not a failure, old data (if any) kept
            tmp.unlink(missing_ok=True)
            logging.info("%s: deferred: %s", src.key, e)
        except Exception as e:  # noqa: BLE001 - keep going, record the failure
            failures += 1
            tmp.unlink(missing_ok=True)
            prev = status.get(src.key, {})
            status[src.key] = {**prev, "ok": False, "error": f"{type(e).__name__}: {e}",
                               "failed_at": started}
            logging.error("%s failed:\n%s", src.key, traceback.format_exc())
    for src in registry.production_sources(registry.load()):
        if (args.only and f"prod:{src.key}" not in args.only) or args.types:
            continue
        started = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            info = production.sync_production(src.region, src.key, src.cfg, DATA / "cache" / "prod")
            prev = status.get(f"prod:{src.key}", {})
            status[f"prod:{src.key}"] = {"ok": True, "error": None, "checked_at": started,
                                         "synced_at": started if info["changed_years"] else prev.get("synced_at", started),
                                         "changed_years": info["changed_years"], "years": info["years"],
                                         "missing_years": info["missing_years"]}
            logging.info("prod:%s: changed years %s", src.key, info["changed_years"] or "none")
        except Exception as e:  # noqa: BLE001
            failures += 1
            status[f"prod:{src.key}"] = {**status.get(f"prod:{src.key}", {}), "ok": False,
                                         "error": f"{type(e).__name__}: {e}", "failed_at": started}
            logging.error("prod:%s failed:\n%s", src.key, traceback.format_exc())
    status_path.write_text(json.dumps(status, indent=2))
    return 1 if failures and args.strict else 0


def unmojibake(v):
    """Undo UTF-8 that was read as latin-1 ('ÐºÑ\x83Ñ\x81Ñ\x82' -> 'куст'), as cached OSM files from before
    the fix in osm_world.py still hold. Real latin-1 text ('Añelo') isn't valid UTF-8 once re-encoded, so it is kept."""
    if isinstance(v, str):
        if any("\x80" <= c <= "\xff" for c in v):
            try:
                return v.encode("latin-1").decode("utf-8")
            except (UnicodeEncodeError, UnicodeDecodeError):
                return v
        return v
    if isinstance(v, dict):
        return {k: unmojibake(x) for k, x in v.items()}
    if isinstance(v, list):
        return [unmojibake(x) for x in v]
    return v


def merge_osm() -> None:
    """Bring in the OpenStreetMap wells fetched by the separate osm workflow (data/osm), if any."""
    osm = DATA / "osm"
    if not (osm / "raw").is_dir():
        return
    (DATA / "raw").mkdir(parents=True, exist_ok=True)
    n = 0
    for f in (osm / "raw").glob("*.ndjson"):
        if f.stat().st_size == 0 and (DATA / "raw" / f.name).exists():
            continue  # never replace wells we have with an empty file
        with f.open(encoding="utf-8") as src, (DATA / "raw" / f.name).open("w", encoding="utf-8") as dst:
            for line in src:
                if line.strip():
                    dst.write(json.dumps(unmojibake(json.loads(line)), ensure_ascii=False) + "\n")
        n += 1
    sp, op = DATA / "sync_status.json", osm / "sync_status.json"
    if op.exists():
        st = json.loads(sp.read_text()) if sp.exists() else {}
        st.update(json.loads(op.read_text()))
        sp.write_text(json.dumps(st, indent=2))
    logging.info("merged %d OpenStreetMap files from %s", n, osm)


def cmd_build(_: argparse.Namespace) -> int:
    merge_osm()
    reg = registry.load()
    manifest = build_all(DATA, reg)
    status = json.loads((DATA / "sync_status.json").read_text()) if (DATA / "sync_status.json").exists() else {}
    for src in registry.production_sources(reg):
        info = production.build_production(DATA / "cache" / "prod", DATA / "out", src.key, src.cfg["type"])
        if info and src.key in manifest["sources"]:
            st = status.get(f"prod:{src.key}", {})
            manifest["sources"][src.key]["prod"] = {**info, "synced_at": st.get("synced_at"), "ok": st.get("ok", True),
                                                    "error": st.get("error"), "missing_years": st.get("missing_years", [])}
            logging.info("prod:%s: %d wells with production, %s to %s", src.key, info["wells"],
                         info["first_month"], info["last_month"])
    (DATA / "out" / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return 0


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    p = argparse.ArgumentParser(prog="wellatlas_etl")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    s = sub.add_parser("sync")
    s.add_argument("--only", nargs="*")
    s.add_argument("--strict", action="store_true", help="exit non-zero if any source fails")
    s.add_argument("--types", nargs="*", help="only sources with these adapter types (e.g. overpass)")
    s.add_argument("--skip-types", nargs="*", help="skip sources with these adapter types")
    s.set_defaults(fn=cmd_sync)
    sub.add_parser("build").set_defaults(fn=cmd_build)
    sub.add_parser("osm", help="OpenStreetMap wells for every region without public data (QLever)").set_defaults(
        fn=lambda _: __import__("wellatlas_etl.osm_world", fromlist=["run"]).run(DATA))
    args = p.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
