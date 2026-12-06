"""Command line: python -m archiver {run,chain,verify}."""
from __future__ import annotations

import argparse
import logging
import os
import sys
import tempfile
from pathlib import Path

from . import archive, manifest as mf


def _write_github_output(**kv) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if not path:
        return
    with open(path, "a", encoding="utf-8") as f:
        for k, v in kv.items():
            f.write(f"{k}={v}\n")


def cmd_run(a) -> int:
    if a.dry_run:
        from .store import LocalStore
        store = LocalStore(Path(a.out))
    else:
        import boto3
        from .store import S3Store
        bucket = a.bucket or os.environ.get("S3_BUCKET")
        if not bucket:
            print("no bucket: pass --bucket or set S3_BUCKET (or use --dry-run)", file=sys.stderr)
            return 2
        store = S3Store(bucket, boto3.client("s3"))
    work = Path(a.work_dir or tempfile.mkdtemp(prefix="archiver-"))
    r = archive.run(store, Path(a.manifests_dir), work, force=a.force)
    _write_github_output(status=r.status, run_id=r.run_id, alerts=len(r.alerts),
                         manifest=str(r.manifest_path or ""), alert_text=" | ".join(r.alerts))
    print(f"{r.status} {r.run_id}" + (f" with {len(r.alerts)} alert(s)" if r.alerts else ""))
    return 0


def cmd_chain(a) -> int:
    root = Path(a.manifests_dir)
    problems = mf.verify_chain(root)
    n = len(mf.all_manifests(root))
    for p in problems:
        print("PROBLEM:", p)
    print(f"{n} manifest(s), {'chain intact' if not problems else f'{len(problems)} problem(s)'}")
    return 1 if problems else 0


def cmd_verify(a) -> int:
    import boto3
    from .verify import verify_run
    root = Path(a.manifests_dir)
    paths = [p for p in mf.all_manifests(root) if p.stem.startswith(a.run)] if a.run != "all" else mf.all_manifests(root)
    if not paths:
        print(f"no manifest matches {a.run}", file=sys.stderr)
        return 2
    client = boto3.client("s3")
    bad = 0
    for p in paths:
        print(p.stem)
        problems = verify_run(client, p, min_years=a.min_years)
        for x in problems:
            print("  PROBLEM:", x)
        bad += bool(problems)
    chain = mf.verify_chain(root)
    for x in chain:
        print("CHAIN PROBLEM:", x)
    print(f"{len(paths) - bad}/{len(paths)} run(s) verified; chain {'intact' if not chain else 'BROKEN'}")
    return 1 if (bad or chain) else 0


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    p = argparse.ArgumentParser(prog="archiver")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="download today's export and store it write-once")
    r.add_argument("--manifests-dir", default="manifests")
    r.add_argument("--bucket")
    r.add_argument("--dry-run", action="store_true", help="store into --out instead of S3")
    r.add_argument("--out", default="dry-run-out")
    r.add_argument("--work-dir")
    r.add_argument("--force", action="store_true", help="archive again even if today already has a run")
    r.set_defaults(fn=cmd_run)
    c = sub.add_parser("chain", help="check the manifests' hash chain (no AWS access needed)")
    c.add_argument("--manifests-dir", default="manifests")
    c.set_defaults(fn=cmd_chain)
    v = sub.add_parser("verify", help="re-hash stored objects and check Object Lock (needs read access)")
    v.add_argument("run", help="run id, date prefix (2026-12-07) or 'all'")
    v.add_argument("--manifests-dir", default="manifests")
    v.add_argument("--min-years", type=float, default=0.0, help="fail if retention ends sooner than this")
    v.set_defaults(fn=cmd_verify)
    a = p.parse_args(argv)
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
