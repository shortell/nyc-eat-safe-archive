"""Manifests: one JSON file per run, chained to the previous run by its SHA-256.

Layout in the manifests branch: manifests/YYYY/MM/<run_id>.json, run_id like 2026-12-07T071702Z.
Run ids sort in time order, so the previous manifest is the one just before this run id."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from . import config


def canonical(m: dict) -> bytes:
    """The exact bytes that are stored and hashed: sorted keys, two-space indent, trailing newline."""
    return (json.dumps(m, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def run_id_from_time(utc_iso: str) -> str:
    """'2026-12-07T07:17:02Z' -> '2026-12-07T071702Z'."""
    return utc_iso.replace(":", "")


def path_for(root: Path, run_id: str) -> Path:
    return root / run_id[:4] / run_id[5:7] / f"{run_id}.json"


def all_manifests(root: Path) -> list[Path]:
    return sorted(root.glob("*/*/*.json"), key=lambda p: p.stem)


def previous(root: Path, run_id: str) -> Path | None:
    earlier = [p for p in all_manifests(root) if p.stem < run_id]
    return earlier[-1] if earlier else None


def runs_on_date(root: Path, date: str) -> list[Path]:
    return [p for p in all_manifests(root) if p.stem.startswith(date)]


def compute_flags(current: dict, prev: dict | None) -> tuple[dict, list[str]]:
    """Checks that never block storage. Returns (flags, human-readable alerts)."""
    flags, alerts = {}, []
    data = current["export"]
    city_count = current["city"].get("row_count")
    flags["row_count_matches_city"] = city_count is not None and city_count == data["rows"]
    if city_count is None:
        alerts.append("city row count unavailable")
    elif not flags["row_count_matches_city"]:
        alerts.append(f"row count {data['rows']} differs from city count {city_count}")
    flags["malformed_rows"] = data["malformed_rows"]
    if data["malformed_rows"]:
        alerts.append(f"{data['malformed_rows']} rows have the wrong number of fields")
    if current["city"].get("metadata_sha256") is None:
        alerts.append("city metadata unavailable")
    if prev is None:
        flags["columns_changed"] = None
        flags["size_outlier"] = None
        return flags, alerts
    pcols = prev["export"]["columns"]
    flags["columns_changed"] = data["columns"] != pcols
    if flags["columns_changed"]:
        added = [c for c in data["columns"] if c not in pcols]
        removed = [c for c in pcols if c not in data["columns"]]
        alerts.append(f"columns changed: added {added}, removed {removed}" if (added or removed)
                      else "column order changed")
    praw = prev["export"]["raw_bytes"]
    ratio = abs(data["raw_bytes"] - praw) / praw if praw else 1.0
    flags["size_outlier"] = ratio > config.SIZE_OUTLIER_RATIO
    if flags["size_outlier"]:
        alerts.append(f"size changed {ratio:.0%} from the previous run ({praw} -> {data['raw_bytes']} bytes)")
    return flags, alerts


def verify_chain(root: Path) -> list[str]:
    """Return a list of problems with the hash chain (empty when every link holds)."""
    problems, prev_sha = [], None
    for p in all_manifests(root):
        b = p.read_bytes()
        m = json.loads(b)
        if m.get("run_id") != p.stem:
            problems.append(f"{p.name}: run_id {m.get('run_id')} does not match file name")
        if m.get("previous_manifest_sha256") != prev_sha:
            problems.append(f"{p.name}: previous_manifest_sha256 {m.get('previous_manifest_sha256')} "
                            f"but the previous file hashes to {prev_sha}")
        if canonical(m) != b:
            problems.append(f"{p.name}: not in canonical form (edited by hand?)")
        prev_sha = sha256_bytes(b)
    return problems
