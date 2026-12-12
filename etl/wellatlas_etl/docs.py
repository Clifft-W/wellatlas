"""Index public well documents (PDF reports, summary sheets) for the AI assistant.

Input: a queue file, one JSON object per line:
    {"well_id": "NO:7-7-1", "url": "https://.../report.pdf", "title": "Well Data Summary Sheet"}
Region-specific link finders append to data/docs_queue.ndjson during sync.

For each document: download -> extract text (pypdf) -> chunk -> embed with
Cloudflare Workers AI -> upsert into Vectorize with {well_id, title, url, text}.
We store text passages and a link back to the source, never a copy of the PDF,
so licensing stays with the publisher.

Needs env: CF_ACCOUNT_ID, CF_API_TOKEN (Workers AI + Vectorize edit), VECTORIZE_INDEX.
Scanned PDFs with no text layer are logged as needs_ocr and skipped.

    python -m wellatlas_etl.docs data/docs_queue.ndjson
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import sys
from pathlib import Path
from typing import Iterator

import requests
from pypdf import PdfReader

from .adapters.arcgis import UA

log = logging.getLogger(__name__)
MAX_BYTES = 40 * 1024 * 1024
CHUNK, OVERLAP = 1200, 200
EMBED_MODEL = "@cf/baai/bge-base-en-v1.5"


def chunks(text: str) -> Iterator[str]:
    text = " ".join(text.split())
    i = 0
    while i < len(text):
        yield text[i:i + CHUNK]
        i += CHUNK - OVERLAP


def pdf_text(data: bytes) -> str:
    reader = PdfReader(io.BytesIO(data))
    return "\n".join((p.extract_text() or "") for p in reader.pages)


class CF:
    def __init__(self) -> None:
        acct = os.environ["CF_ACCOUNT_ID"]
        self.base = f"https://api.cloudflare.com/client/v4/accounts/{acct}"
        self.index = os.environ.get("VECTORIZE_INDEX", "wellatlas-docs")
        self.s = requests.Session()
        self.s.headers["Authorization"] = f"Bearer {os.environ['CF_API_TOKEN']}"

    def embed(self, texts: list[str]) -> list[list[float]]:
        r = self.s.post(f"{self.base}/ai/run/{EMBED_MODEL}", json={"text": texts}, timeout=120)
        r.raise_for_status()
        return r.json()["result"]["data"]

    def upsert(self, rows: list[dict]) -> None:
        body = "\n".join(json.dumps(x) for x in rows)
        r = self.s.post(f"{self.base}/vectorize/v2/indexes/{self.index}/upsert", data=body,
                        headers={"Content-Type": "application/x-ndjson"}, timeout=120)
        r.raise_for_status()


def ingest(queue: Path) -> dict[str, int]:
    cf = CF()
    http = requests.Session()
    http.headers["User-Agent"] = UA
    stats = {"docs": 0, "chunks": 0, "needs_ocr": 0, "failed": 0}
    for line in queue.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        job = json.loads(line)
        try:
            r = http.get(job["url"], timeout=120, stream=True)
            r.raise_for_status()
            data = r.raw.read(MAX_BYTES + 1, decode_content=True)
            if len(data) > MAX_BYTES:
                raise ValueError("document too large")
            text = pdf_text(data) if data[:4] == b"%PDF" else data.decode("utf-8", "replace")
            if len(text.strip()) < 200:
                stats["needs_ocr"] += 1
                log.warning("no text layer (needs OCR): %s", job["url"])
                continue
            parts = list(chunks(text))
            for i in range(0, len(parts), 50):
                batch = parts[i:i + 50]
                vecs = cf.embed(batch)
                cf.upsert([{"id": hashlib.sha1(f"{job['url']}#{i + j}".encode()).hexdigest(), "values": v,
                            "metadata": {"well_id": job["well_id"], "title": job.get("title") or job["url"],
                                         "url": job["url"], "text": t}}
                           for j, (t, v) in enumerate(zip(batch, vecs))])
            stats["docs"] += 1
            stats["chunks"] += len(parts)
        except Exception as e:  # noqa: BLE001 - one bad document must not stop the queue
            stats["failed"] += 1
            log.error("failed %s: %s", job.get("url"), e)
    return stats


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print(ingest(Path(sys.argv[1] if len(sys.argv) > 1 else "data/docs_queue.ndjson")))
