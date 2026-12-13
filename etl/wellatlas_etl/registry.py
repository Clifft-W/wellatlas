"""Load the coverage registry and list the runnable sources in it."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .adapters import READERS

REGISTRY_PATH = Path(__file__).resolve().parents[2] / "registry" / "sources.json"


@dataclass
class Runnable:
    key: str            # e.g. "US-ND:rigs"
    region: str
    kind: str
    cfg: dict[str, Any]


def load(path: Path = REGISTRY_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def runnable_sources(reg: dict[str, Any]) -> list[Runnable]:
    """Datasets whose adapter is implemented and has a URL. Others stay listed
    in the app as 'planned' with the reason shown to the user."""
    out: list[Runnable] = []
    for region in reg["regions"]:
        for ds in region.get("datasets", []):
            a = ds.get("adapter")
            if not a or a.get("type") not in READERS or not a.get("url"):
                continue
            if a.get("todo"):
                continue  # needs a human to finish the adapter config first
            key = f"{region['id']}:{a.get('layer') or ds['kind']}"
            out.append(Runnable(key, region["id"], ds["kind"], a))
    return out


def production_sources(reg: dict[str, Any]) -> list[Runnable]:
    """Production feeds (adapter type ending in _production), linked to a well source."""
    out: list[Runnable] = []
    for region in reg["regions"]:
        for ds in region.get("datasets", []):
            a = ds.get("adapter") or {}
            if a.get("type", "").endswith("_production") and not a.get("todo"):
                out.append(Runnable(a["for_source"], region["id"], "production", a))
    return out
