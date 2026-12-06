"""Check stored objects against their manifests. Needs read access to the bucket (the owner's credentials,
not the archive job's role, which can only write)."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

from . import manifest as mf


def _sha_of_object(client, bucket: str, key: str, version_id: str | None) -> str:
    kw = {"Bucket": bucket, "Key": key}
    if version_id:
        kw["VersionId"] = version_id
    body = client.get_object(**kw)["Body"]
    h = hashlib.sha256()
    for block in iter(lambda: body.read(1 << 20), b""):
        h.update(block)
    return h.hexdigest()


def verify_run(client, manifest_path: Path, min_years: float = 0.0) -> list[str]:
    """Return problems for one run (empty list = verified)."""
    problems = []
    raw = manifest_path.read_bytes()
    m = json.loads(raw)
    bucket = m["store"]["bucket"]
    expected = {"export": m["export"]["gz_sha256"], "metadata": m["city"].get("metadata_gz_sha256")}
    for name, obj in m["store"]["objects"].items():
        got = _sha_of_object(client, bucket, obj["key"], obj.get("version_id"))
        if got != expected[name]:
            problems.append(f"{obj['key']}: SHA-256 {got} != manifest {expected[name]}")
        kw = {"Bucket": bucket, "Key": obj["key"]}
        if obj.get("version_id"):
            kw["VersionId"] = obj["version_id"]
        try:
            ret = client.get_object_retention(**kw)["Retention"]
            until = ret["RetainUntilDate"]
            years = (until - datetime.now(timezone.utc)).days / 365.25
            if years < min_years:
                problems.append(f"{obj['key']}: retained only until {until:%Y-%m-%d} ({years:.1f} years)")
            print(f"  {obj['key']}: {ret['Mode']} until {until:%Y-%m-%d}")
        except client.exceptions.ClientError as e:
            problems.append(f"{obj['key']}: no Object Lock retention ({e.response['Error']['Code']})")
    stored = _sha_of_object(client, bucket, m["store"]["manifest_key"], None)
    if stored != mf.sha256_bytes(raw):
        problems.append(f"{m['store']['manifest_key']}: stored manifest differs from {manifest_path.name}")
    return problems
