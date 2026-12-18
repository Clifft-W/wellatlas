"""Upload data/out to Cloudflare R2, spending as few billable operations as possible.

R2 is the only part of WellAtlas that can bill money (the Workers Free plan
just returns errors past its limits). R2's free tier is monthly: 10 GB-month
storage, 1,000,000 Class A ops (PutObject, ListObjects...), 10,000,000 Class B
ops (GetObject, HeadObject...). DeleteObject is free.

Safeguards, all enforced BEFORE any upload happens:
  1. Diff upload: list the bucket once, compare MD5 with each object's ETag,
     and upload only files whose bytes changed. Unchanged data costs nothing.
  2. A ledger at `_meta/ledger.json` in the bucket counts every Class A
     operation we make this calendar month (UTC). If a run would push the month
     past CLASS_A_MONTHLY_CAP (40% of the free tier), the run uploads nothing.
     If the ledger can't be read, we assume the worst and stop.
  3. Per-run cap: a single run never makes more than RUN_CAP Class A ops (15,000).
  4. Storage cap: refuses to publish if the bucket would exceed STORAGE_CAP_BYTES.
  5. Daily pacing: a run may use today's even share of what's left of the monthly cap, or
     anything above a 1,000-a-day reserve for the rest of the month, whichever is more, so a
     big load can't use up the month and freeze the map until the 1st. A run with more changes
     than that uploads part of them (well details first) and the rest goes up on later days.

Reads by visitors (Class B) are bounded separately: the Worker does at most
3 R2 reads per request and the Workers Free plan stops at 100,000
requests/day, so the worst case is ~9.3M/month, under the 10M free tier,
and caching keeps real usage far lower.

  python -m wellatlas_etl.publish            # upload changes
  python -m wellatlas_etl.publish --dry-run  # show what would be uploaded
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import logging
import mimetypes
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

CLASS_A_FREE = 1_000_000
CLASS_A_MONTHLY_CAP = 500_000          # half of the 1M free tier (40% until 2026-12-18; raised once so a wrongly wiped state could be restored the same month)
RUN_CAP = 15_000                       # Class A ops in one run (1.5% of the free tier; only a first load of a big region gets near it)
STORAGE_CAP_BYTES = 5 * 1024**3        # 5 GB of the 10 GB free
LEDGER_KEY = "_meta/ledger.json"
INDEX_KEY = "_meta/index.json.gz"       # cached listing of the bucket: one read instead of ~140 paid LIST calls a run
INDEX_MAX_AGE_DAYS = 7                  # re-list fully once a week so the cache can't drift for long


DAILY_RESERVE = 1_000                  # kept back for each remaining day; ordinary runs change only a handful of files
MIN_RUN = 50                            # below this much room left today, skip the run instead of trickling


class BudgetExceeded(RuntimeError):
    pass


def md5_of(p: Path) -> str:
    h = hashlib.md5()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def month() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def plan(local_dir: Path, remote: dict[str, tuple[str, int]]) -> tuple[list[tuple[str, Path]], list[str], int]:
    """Decide what to upload and delete. remote: key -> (etag, size)."""
    local = {p.relative_to(local_dir).as_posix(): p for p in local_dir.rglob("*") if p.is_file()}
    uploads = [(k, p) for k, p in sorted(local.items())
               if k not in remote or remote[k][0].strip('"') != md5_of(p)]
    deletes = sorted(k for k in remote if k not in local and not k.startswith("_meta/"))
    final_size = sum(p.stat().st_size for p in local.values())
    return uploads, deletes, final_size


def check_budget(ledger: dict[str, Any] | None, list_ops: int, uploads: int, final_size: int) -> dict[str, Any]:
    """Return the updated ledger, or raise BudgetExceeded without touching anything."""
    if ledger is None:
        raise BudgetExceeded("Couldn't read the usage ledger, so stopping to be safe.")
    used = ledger.get("class_a", 0) if ledger.get("month") == month() else 0
    run_ops = list_ops + uploads + 2  # + writing the ledger and the cached index
    if run_ops > RUN_CAP:  # callers trim the upload list first (see batch); this is the backstop
        raise BudgetExceeded(f"This run needs {run_ops} Class A ops, over the per-run cap of {RUN_CAP}.")
    if used + run_ops > CLASS_A_MONTHLY_CAP:
        raise BudgetExceeded(f"Month-to-date Class A ops {used} + {run_ops} would pass the safety cap "
                             f"{CLASS_A_MONTHLY_CAP} (free tier is {CLASS_A_FREE}).")
    if final_size > STORAGE_CAP_BYTES:
        raise BudgetExceeded(f"Data would be {final_size / 1e9:.2f} GB, over the {STORAGE_CAP_BYTES / 1e9:.0f} GB cap.")
    day_start = ledger.get("day_start", used) if ledger.get("day") == today() and ledger.get("month") == month() else used
    return {"month": month(), "class_a": used + run_ops, "last_run": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "last_run_ops": run_ops, "bytes": final_size, "day": today(), "day_start": day_start}


def today() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def days_left_in_month(now: datetime | None = None) -> int:
    """Days left in this UTC month, counting today."""
    now = now or datetime.now(timezone.utc)
    nxt = datetime(now.year + (now.month == 12), now.month % 12 + 1, 1, tzinfo=timezone.utc)
    return (nxt.date() - now.date()).days


def daily_room(ledger: dict[str, Any] | None, now: datetime | None = None) -> int:
    """Class A ops this run may still spend today: an even share of what's left of the monthly cap."""
    if ledger is None:
        return 0
    used = ledger.get("class_a", 0) if ledger.get("month") == month() else 0
    if ledger.get("day") == today() and ledger.get("month") == month():
        start, spent = ledger.get("day_start", used), used - ledger.get("day_start", used)
    else:
        start, spent = used, 0
    days = max(1, days_left_in_month(now))
    share = (CLASS_A_MONTHLY_CAP - start) // days
    # A one-off load (a new region) may use whatever is above a reserve for the days after today
    spare = CLASS_A_MONTHLY_CAP - used - DAILY_RESERVE * (days - 1)
    return max(0, share - spent, spare)


def client():
    import boto3  # imported here so tests don't need it
    from botocore.config import Config
    acct = os.environ["CF_ACCOUNT_ID"].strip()
    return boto3.client("s3", endpoint_url=f"https://{acct}.r2.cloudflarestorage.com", region_name="auto",
                        aws_access_key_id=os.environ["R2_ACCESS_KEY_ID"].strip(),
                        aws_secret_access_key=os.environ["R2_SECRET_ACCESS_KEY"].strip(),
                        config=Config(max_pool_connections=20))  # > the 16 upload threads


def batch(uploads: list[tuple[str, Path]], room: int) -> tuple[list[tuple[str, Path]], bool]:
    """Fit a big update under the per-run cap. Well details, production and tiles go first, then
    search; the manifest only in the run that finishes, so the site switches over all at once."""
    if len(uploads) <= room:
        return uploads, True
    order = sorted((kp for kp in uploads if kp[0] != "manifest.json"),
                   key=lambda kp: (kp[0].startswith("search/"), kp[0]))
    return order[:max(0, room)], False


def read_ledger(s3, bucket: str) -> dict[str, Any] | None:
    try:
        return json.loads(s3.get_object(Bucket=bucket, Key=LEDGER_KEY)["Body"].read())
    except s3.exceptions.NoSuchKey:
        return {"month": month(), "class_a": 0}   # first run ever
    except Exception as e:  # noqa: BLE001
        log.error("ledger read failed: %s", e)
        return None


def list_remote(s3, bucket: str) -> tuple[dict[str, tuple[str, int]], int]:
    out: dict[str, tuple[str, int]] = {}
    pages = 0
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket):
        pages += 1
        for o in page.get("Contents", []):
            out[o["Key"]] = (o["ETag"], o["Size"])
    return out, pages


def read_index(s3, bucket: str) -> dict[str, Any] | None:
    """The cached listing written by the last run (GetObject is a free-tier Class B read)."""
    try:
        idx = json.loads(gzip.decompress(s3.get_object(Bucket=bucket, Key=INDEX_KEY)["Body"].read()))
    except Exception:  # missing or unreadable: fall back to a full listing
        return None
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(idx["listed_at"])
    except (KeyError, ValueError):
        return None
    return idx if age.days < INDEX_MAX_AGE_DAYS else None


def remote_state(s3, bucket: str) -> tuple[dict[str, tuple[str, int]], int, str]:
    """(key -> (etag, size), Class A ops spent, when the bucket was last fully listed)."""
    idx = read_index(s3, bucket)
    if idx is not None:
        return {k: (v[0], v[1]) for k, v in idx["objects"].items()}, 0, idx["listed_at"]
    remote, ops = list_remote(s3, bucket)
    return remote, ops, datetime.now(timezone.utc).isoformat(timespec="seconds")


def publish(local_dir: Path, bucket: str, dry_run: bool = False) -> dict[str, Any]:
    s3 = client()
    ledger = read_ledger(s3, bucket)
    remote, list_ops, listed_at = remote_state(s3, bucket)
    log.info("bucket state from %s (%d LIST calls)", "a full listing" if list_ops else "the cached index", list_ops)
    uploads, deletes, final_size = plan(local_dir, remote)
    pending = len(uploads)
    today_room = daily_room(ledger) - list_ops - 2
    room = min(RUN_CAP - list_ops - 2, today_room)
    if pending and room < MIN_RUN:
        log.warning("pacing: today's share of the monthly budget is used up; %d changed files wait for tomorrow", pending)
        print(f"::notice::Pacing: {pending} changed files wait for tomorrow's share of the R2 budget")
        uploads, deletes = [], []
    uploads, complete = batch(uploads, room) if uploads else (uploads, True)
    if not complete:
        log.warning("big update: uploading %d of %d changed files now, the other %d on the next runs "
                    "(per-run cap %d, today's share %d)", len(uploads), pending, pending - len(uploads), RUN_CAP, today_room)
        deletes = []  # keep old files until the new set is fully up
    new_ledger = check_budget(ledger, list_ops, len(uploads), final_size)
    log.info("upload %d changed files, delete %d, skip %d unchanged; month-to-date Class A after run: %d of %d free",
             len(uploads), len(deletes), len(remote) - len(deletes), new_ledger["class_a"], CLASS_A_FREE)
    if dry_run:
        return new_ledger
    # write the ledger first, so an interrupted run is still counted
    s3.put_object(Bucket=bucket, Key=LEDGER_KEY, Body=json.dumps(new_ledger).encode(), ContentType="application/json")
    # Tiles and shards first, 16 at a time; the manifest last, so visitors never see a manifest
    # pointing at files that aren't there yet. A run cut short is safe: the next run's diff
    # simply uploads whatever is still missing.
    def put(kp: tuple[str, Path]) -> None:
        key, path = kp
        extra = {}
        if key.endswith(".gz"):
            ctype = "application/gzip"  # stored and sent compressed; the browser unzips it (DecompressionStream)
        else:
            ctype = "application/json" if key.endswith(".json") else (mimetypes.guess_type(key)[0] or "application/octet-stream")
        # single PUT (not multipart): exactly 1 Class A op, and the ETag stays the MD5 we diff against
        with path.open("rb") as body:
            s3.put_object(Bucket=bucket, Key=key, Body=body, ContentType=ctype, **extra)

    first = [kp for kp in uploads if kp[0] != "manifest.json"]
    last = [kp for kp in uploads if kp[0] == "manifest.json"]
    with ThreadPoolExecutor(max_workers=16) as pool:
        for i, _ in enumerate(pool.map(put, first), 1):
            if i % 1000 == 0:
                log.info("uploaded %d of %d", i, len(first))
    for kp in last:
        put(kp)
    for i in range(0, len(deletes), 1000):  # DeleteObjects is free
        s3.delete_objects(Bucket=bucket, Delete={"Objects": [{"Key": k} for k in deletes[i:i + 1000]]})
    # Written only after every upload succeeded: if a run dies midway, the next run sees the old index and
    # re-sends those files (wasteful but correct), and the weekly full listing catches anything else.
    objs = {k: list(v) for k, v in remote.items() if k not in set(deletes)}
    for key, path in uploads:
        objs[key] = [f'"{md5_of(path)}"', path.stat().st_size]
    s3.put_object(Bucket=bucket, Key=INDEX_KEY, ContentType="application/gzip",
                  Body=gzip.compress(json.dumps({"listed_at": listed_at, "objects": objs}).encode(), 6))
    return new_ledger


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=str(Path(__file__).resolve().parents[2] / "data" / "out"))
    ap.add_argument("--bucket", default="wellatlas-data")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    try:
        led = publish(Path(a.dir), a.bucket, a.dry_run)
    except BudgetExceeded as e:
        print(f"::error::Upload skipped to stay inside the R2 free tier: {e}")
        return 1
    print(f"::notice::R2 Class A ops this month: {led['class_a']:,} of {CLASS_A_FREE:,} free "
          f"(safety cap {CLASS_A_MONTHLY_CAP:,}); data size {led['bytes'] / 1e6:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
