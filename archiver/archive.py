"""One archive run: download, store write-once, write the chained manifest."""
from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import __version__, config, fetch, manifest as mf
from .store import AlreadyExists

log = logging.getLogger(__name__)


@dataclass
class Result:
    status: str  # "stored" or "skipped"
    run_id: str
    manifest_path: Path | None = None
    alerts: list = field(default_factory=list)


def _github_context() -> dict:
    env = os.environ
    ctx = {"code_commit": env.get("GITHUB_SHA"), "workflow_run": None}
    if env.get("GITHUB_RUN_ID") and env.get("GITHUB_REPOSITORY"):
        server = env.get("GITHUB_SERVER_URL", "https://github.com")
        ctx["workflow_run"] = f"{server}/{env['GITHUB_REPOSITORY']}/actions/runs/{env['GITHUB_RUN_ID']}"
    return ctx


def _city_info(sess, attempts: int, base_delay: float, sleep) -> tuple[dict, bytes | None]:
    """Metadata and row count from the city. Failures are recorded, never fatal: the export is the evidence."""
    info = {"row_count": None, "rows_updated_at": None, "metadata_sha256": None, "metadata_columns": None}
    meta_raw = None
    try:
        meta_raw, _ = fetch.with_retries(lambda: fetch.get_bytes(sess, config.METADATA_URL),
                                         attempts=attempts, base_delay=base_delay, sleep=sleep)
        info["metadata_sha256"] = mf.sha256_bytes(meta_raw)
        meta = json.loads(meta_raw)
        ts = meta.get("rowsUpdatedAt")
        if isinstance(ts, (int, float)):
            info["rows_updated_at"] = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        info["metadata_columns"] = [c.get("name") for c in meta.get("columns", [])]
    except Exception as e:  # noqa: BLE001 - recorded in the manifest
        info["metadata_error"] = str(e)[:500]
    try:
        raw, _ = fetch.with_retries(lambda: fetch.get_bytes(sess, config.COUNT_URL),
                                    attempts=attempts, base_delay=base_delay, sleep=sleep)
        info["row_count"] = int(json.loads(raw)[0]["count"])
    except Exception as e:  # noqa: BLE001
        info["count_error"] = str(e)[:500]
    return info, meta_raw


def run(store, manifests_root: Path, work_dir: Path, sess=None, now: str | None = None, force: bool = False,
        attempts: int = 5, base_delay: float = 30.0, sleep=None) -> Result:
    import time
    sleep = sleep or time.sleep
    sess = sess or fetch.session()
    started = now or fetch.utcnow()
    run_id = mf.run_id_from_time(started)
    date = run_id[:10]
    manifests_root = Path(manifests_root)

    if not force and mf.runs_on_date(manifests_root, date):
        log.info("already archived on %s; nothing to do (use --force for a second run)", date)
        return Result("skipped", run_id)

    work_dir.mkdir(parents=True, exist_ok=True)
    gz_path = work_dir / f"{run_id}-export.csv.gz"
    log.info("downloading %s", config.EXPORT_URL)
    dl = fetch.with_retries(lambda: fetch.download_gzip(sess, config.EXPORT_URL, gz_path),
                            attempts=attempts, base_delay=base_delay, sleep=sleep)
    summary = fetch.summarize_csv(gz_path)
    log.info("downloaded %d bytes, %d rows, %d columns", dl.raw_bytes, summary.rows, len(summary.columns))
    city, meta_raw = _city_info(sess, attempts=min(attempts, 3), base_delay=base_delay, sleep=sleep)

    prefix = f"raw/date={date}/{run_id}/"
    objects = {}
    objects["export"] = store.put(prefix + "export.csv.gz", gz_path, dl.gz_sha256, "application/gzip")
    if meta_raw is not None:
        meta_gz = fetch.gzip_bytes(meta_raw)
        city["metadata_gz_sha256"] = mf.sha256_bytes(meta_gz)
        objects["metadata"] = store.put(prefix + "metadata.json.gz", meta_gz, city["metadata_gz_sha256"],
                                        "application/gzip")

    prev_path = mf.previous(manifests_root, run_id)
    prev_bytes = prev_path.read_bytes() if prev_path else None
    m = {
        "schema": config.MANIFEST_SCHEMA,
        "run_id": run_id,
        "date": date,
        "archiver_version": __version__,
        **_github_context(),
        "source": {"dataset_id": config.DATASET_ID, "export_url": config.EXPORT_URL,
                   "metadata_url": config.METADATA_URL, "count_url": config.COUNT_URL},
        "export": {"http_status": dl.status, "headers": dl.headers, "started_at": dl.started_at,
                   "finished_at": dl.finished_at, "raw_bytes": dl.raw_bytes, "raw_sha256": dl.raw_sha256,
                   "gz_bytes": dl.gz_bytes, "gz_sha256": dl.gz_sha256, "columns": summary.columns,
                   "rows": summary.rows, "malformed_rows": summary.malformed_rows, "bom": summary.bom},
        "city": city,
        "store": {"bucket": store.bucket, "storage_class": config.STORAGE_CLASS, "objects": objects,
                  "manifest_key": prefix + "manifest.json"},
        "previous_manifest": prev_path.stem if prev_path else None,
        "previous_manifest_sha256": mf.sha256_bytes(prev_bytes) if prev_bytes else None,
    }
    flags, alerts = mf.compute_flags(m, json.loads(prev_bytes) if prev_bytes else None)
    m["flags"], m["alerts"] = flags, alerts
    body = mf.canonical(m)
    store.put(m["store"]["manifest_key"], body, mf.sha256_bytes(body), "application/json")

    out = mf.path_for(manifests_root, run_id)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(body)
    gz_path.unlink(missing_ok=True)
    for a in alerts:
        log.warning("ALERT: %s", a)
    log.info("stored %s; manifest %s", store.uri(prefix), out)
    return Result("stored", run_id, out, alerts)


__all__ = ["run", "Result", "AlreadyExists"]
