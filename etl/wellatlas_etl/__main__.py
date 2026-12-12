"""WellAtlas ETL command line.

  python -m wellatlas_etl list                      # show runnable sources
  python -m wellatlas_etl sync [--only KEY ...]     # fetch to data/raw/*.ndjson
  python -m wellatlas_etl build                     # tiles input, detail shards, search SQL, manifest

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
from datetime import datetime, timezone
from pathlib import Path

from . import registry
from .adapters import READERS
from .build import build_all

DATA = Path(__file__).resolve().parents[2] / "data"


def cmd_list(_: argparse.Namespace) -> int:
    for r in registry.runnable_sources(registry.load()):
        print(f"{r.key:28} {r.kind:12} {r.cfg['url']}")
    return 0


def cmd_sync(args: argparse.Namespace) -> int:
    raw = DATA / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    status_path = DATA / "sync_status.json"
    status = json.loads(status_path.read_text()) if status_path.exists() else {}
    failures = 0
    for src in registry.runnable_sources(registry.load()):
        if args.only and src.key not in args.only:
            continue
        started = datetime.now(timezone.utc).isoformat(timespec="seconds")
        tmp = raw / f"{src.key.replace(':', '__')}.ndjson.tmp"
        try:
            n = 0
            with tmp.open("w", encoding="utf-8") as fh:
                for w in READERS[src.cfg["type"]](src.region, src.key, src.cfg):
                    fh.write(json.dumps(w.to_dict(), ensure_ascii=False, default=str) + "\n")
                    n += 1
            tmp.replace(tmp.with_suffix(""))  # atomic swap: old data survives a failed run
            status[src.key] = {"ok": True, "count": n, "synced_at": started, "error": None}
            logging.info("%s: %d records", src.key, n)
        except Exception as e:  # noqa: BLE001 - keep going, record the failure
            failures += 1
            tmp.unlink(missing_ok=True)
            prev = status.get(src.key, {})
            status[src.key] = {**prev, "ok": False, "error": f"{type(e).__name__}: {e}",
                               "failed_at": started}
            logging.error("%s failed:\n%s", src.key, traceback.format_exc())
    status_path.write_text(json.dumps(status, indent=2))
    return 1 if failures and args.strict else 0


def cmd_build(_: argparse.Namespace) -> int:
    build_all(DATA, registry.load())
    return 0


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    p = argparse.ArgumentParser(prog="wellatlas_etl")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    s = sub.add_parser("sync")
    s.add_argument("--only", nargs="*")
    s.add_argument("--strict", action="store_true", help="exit non-zero if any source fails")
    s.set_defaults(fn=cmd_sync)
    sub.add_parser("build").set_defaults(fn=cmd_build)
    args = p.parse_args()
    return args.fn(args)


if __name__ == "__main__":
    sys.exit(main())
