"""HTTP fetching with retries, streamed hashing and deterministic gzip."""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import requests

from . import config

log = logging.getLogger(__name__)
RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}


class FetchError(Exception):
    """A download that failed after every retry, or returned something that is not a dataset."""


@dataclass
class Download:
    url: str
    status: int
    headers: dict
    raw_bytes: int
    raw_sha256: str
    gz_path: Path
    gz_bytes: int = 0
    gz_sha256: str = ""
    started_at: str = ""
    finished_at: str = ""


@dataclass
class CsvSummary:
    columns: list
    rows: int
    malformed_rows: int = 0
    bom: bool = False
    extra: dict = field(default_factory=dict)


def session() -> requests.Session:
    s = requests.Session()
    s.headers["User-Agent"] = config.USER_AGENT
    return s


def with_retries(fn: Callable, attempts: int = 5, base_delay: float = 30.0, sleep=time.sleep):
    """Call fn(); on a retryable failure wait base_delay * 2**n and try again."""
    last = None
    for n in range(attempts):
        try:
            return fn()
        except (requests.RequestException, FetchError) as e:
            last = e
            if n + 1 < attempts:
                wait = base_delay * 2 ** n
                log.warning("attempt %d/%d failed (%s); retrying in %.0fs", n + 1, attempts, e, wait)
                sleep(wait)
    raise FetchError(f"failed after {attempts} attempts: {last}") from last


def _check(resp: requests.Response) -> None:
    if resp.status_code in RETRYABLE_STATUS:
        raise FetchError(f"HTTP {resp.status_code} from {resp.url}")
    if resp.status_code != 200:
        # 4xx other than the retryable ones will not fix themselves; still retried, then reported.
        raise FetchError(f"HTTP {resp.status_code} from {resp.url}: {resp.text[:200]!r}")


def kept_headers(resp: requests.Response) -> dict:
    return {h: resp.headers[h] for h in config.KEPT_HEADERS if h in resp.headers}


def utcnow() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def download_gzip(sess: requests.Session, url: str, gz_path: Path, timeout: float = 600.0,
                  chunk: int = 1 << 20) -> Download:
    """Stream url to gz_path. Hashes the bytes exactly as served, and writes a gzip whose header carries
    no timestamp or filename, so the same input always gives the same gzip bytes."""
    started = utcnow()
    with sess.get(url, stream=True, timeout=timeout) as resp:
        _check(resp)
        h = hashlib.sha256()
        n = 0
        with open(gz_path, "wb") as raw_out:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw_out, compresslevel=9, mtime=0) as gz:
                for block in resp.iter_content(chunk_size=chunk):
                    if not block:
                        continue
                    h.update(block)
                    gz.write(block)
                    n += len(block)
        if n == 0:
            raise FetchError(f"empty body from {url}")
        d = Download(url=url, status=resp.status_code, headers=kept_headers(resp), raw_bytes=n,
                     raw_sha256=h.hexdigest(), gz_path=gz_path, started_at=started, finished_at=utcnow())
    d.gz_bytes = gz_path.stat().st_size
    d.gz_sha256 = sha256_file(gz_path)
    return d


def get_bytes(sess: requests.Session, url: str, timeout: float = 120.0) -> tuple[bytes, dict]:
    resp = sess.get(url, timeout=timeout)
    _check(resp)
    if not resp.content:
        raise FetchError(f"empty body from {url}")
    return resp.content, kept_headers(resp)


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def summarize_csv(gz_path: Path) -> CsvSummary:
    """Count data rows with a real CSV parser (fields can contain quoted newlines). Raises FetchError if
    the file is not CSV at all; rows with the wrong number of fields are counted, not rejected."""
    with gzip.open(gz_path, "rb") as fb:
        bom = fb.read(3) == b"\xef\xbb\xbf"
    with gzip.open(gz_path, "rt", encoding="utf-8-sig", newline="") as f:
        reader = csv.reader(f)
        try:
            header = next(reader)
        except StopIteration as e:
            raise FetchError("CSV has no header row") from e
        except (csv.Error, UnicodeDecodeError) as e:
            raise FetchError(f"not a CSV file: {e}") from e
        if len(header) < 2:
            raise FetchError(f"header has {len(header)} column(s); not the expected dataset")
        rows = bad = 0
        try:
            for row in reader:
                rows += 1
                if len(row) != len(header):
                    bad += 1
        except (csv.Error, UnicodeDecodeError) as e:
            raise FetchError(f"CSV parse error after {rows} rows: {e}") from e
    return CsvSummary(columns=header, rows=rows, malformed_rows=bad, bom=bom)


def gzip_bytes(data: bytes) -> bytes:
    """Deterministic gzip of an in-memory payload (same settings as download_gzip)."""
    buf = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=buf, compresslevel=9, mtime=0) as gz:
        gz.write(data)
    return buf.getvalue()
