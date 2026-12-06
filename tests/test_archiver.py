import gzip
import hashlib
import json

import boto3
import pytest
import requests
import responses
from botocore.stub import Stubber

from archiver import archive, config, fetch, manifest as mf
from archiver.__main__ import main
from archiver.store import AlreadyExists, LocalStore, S3Store, b64_sha256

CSV = (b'"CAMIS","DBA","VIOLATION DESCRIPTION","SCORE"\n'
       b'"1","A PLACE","line one\nline two, with comma","12"\n'
       b'"2","B ""QUOTED"" PLACE","plain","13"\n')
META = json.dumps({"rowsUpdatedAt": 1796429585, "columns": [{"name": "CAMIS"}, {"name": "DBA"}]}).encode()
NOSLEEP = dict(attempts=3, base_delay=0, sleep=lambda s: None)


def mock_city(csv=CSV, count=2, export_status=200):
    responses.add(responses.GET, config.EXPORT_URL, body=csv, status=export_status,
                  headers={"ETag": '"abc"', "Sunset": "never"})
    responses.add(responses.GET, config.METADATA_URL, body=META)
    responses.add(responses.GET, config.COUNT_URL, json=[{"count": str(count)}])


# ---------- fetch ----------
@responses.activate
def test_download_hashes_raw_bytes_and_gzip_is_deterministic(tmp_path):
    mock_city()
    s = fetch.session()
    a = fetch.download_gzip(s, config.EXPORT_URL, tmp_path / "a.gz")
    b = fetch.download_gzip(s, config.EXPORT_URL, tmp_path / "b.gz")
    assert a.raw_sha256 == hashlib.sha256(CSV).hexdigest()
    assert a.raw_bytes == len(CSV)
    assert gzip.decompress((tmp_path / "a.gz").read_bytes()) == CSV
    assert (tmp_path / "a.gz").read_bytes() == (tmp_path / "b.gz").read_bytes()
    assert a.gz_sha256 == b.gz_sha256 == fetch.sha256_file(tmp_path / "a.gz")
    assert a.headers["ETag"] == '"abc"' and a.headers["Sunset"] == "never"
    assert fetch.gzip_bytes(CSV) == (tmp_path / "a.gz").read_bytes()


@responses.activate
def test_empty_body_is_an_error(tmp_path):
    responses.add(responses.GET, config.EXPORT_URL, body=b"")
    with pytest.raises(fetch.FetchError, match="empty"):
        fetch.download_gzip(fetch.session(), config.EXPORT_URL, tmp_path / "x.gz")


@responses.activate
def test_retries_then_succeeds(tmp_path):
    responses.add(responses.GET, config.EXPORT_URL, status=503)
    responses.add(responses.GET, config.EXPORT_URL, body=requests.ConnectionError("reset"))
    responses.add(responses.GET, config.EXPORT_URL, body=CSV)
    waits = []
    d = fetch.with_retries(lambda: fetch.download_gzip(fetch.session(), config.EXPORT_URL, tmp_path / "x.gz"),
                           attempts=3, base_delay=10, sleep=waits.append)
    assert d.raw_bytes == len(CSV) and waits == [10, 20]


@responses.activate
def test_gives_up_after_attempts(tmp_path):
    for _ in range(3):
        responses.add(responses.GET, config.EXPORT_URL, status=500)
    with pytest.raises(fetch.FetchError, match="after 3 attempts"):
        fetch.with_retries(lambda: fetch.download_gzip(fetch.session(), config.EXPORT_URL, tmp_path / "x.gz"),
                           **NOSLEEP)


def test_csv_summary_handles_quoted_newlines_and_counts_bad_rows(tmp_path):
    p = tmp_path / "x.gz"
    p.write_bytes(fetch.gzip_bytes(CSV + b'"3","short row"\n'))
    s = fetch.summarize_csv(p)
    assert s.columns == ["CAMIS", "DBA", "VIOLATION DESCRIPTION", "SCORE"]
    assert s.rows == 3 and s.malformed_rows == 1 and s.bom is False


def test_csv_summary_rejects_non_csv(tmp_path):
    p = tmp_path / "x.gz"
    p.write_bytes(fetch.gzip_bytes(b"<html>error</html>\n"))
    with pytest.raises(fetch.FetchError):
        fetch.summarize_csv(p)


# ---------- store ----------
def test_s3_put_sends_lock_friendly_parameters():
    client = boto3.client("s3", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x")
    sha = hashlib.sha256(b"data").hexdigest()
    with Stubber(client) as st:
        st.add_response("put_object", {"VersionId": "v1", "ETag": '"e"', "ChecksumSHA256": b64_sha256(sha)},
                        {"Bucket": "bkt", "Key": "raw/k", "Body": b"data", "ContentType": "application/gzip",
                         "StorageClass": "GLACIER_IR", "ChecksumAlgorithm": "SHA256",
                         "ChecksumSHA256": b64_sha256(sha), "IfNoneMatch": "*"})
        r = S3Store("bkt", client).put("raw/k", b"data", sha, "application/gzip")
    assert r["version_id"] == "v1" and r["storage_class"] == "GLACIER_IR"


def test_s3_existing_key_raises_already_exists():
    client = boto3.client("s3", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="x")
    with Stubber(client) as st:
        st.add_client_error("put_object", service_error_code="PreconditionFailed", http_status_code=412)
        with pytest.raises(AlreadyExists):
            S3Store("bkt", client).put("raw/k", b"data", hashlib.sha256(b"data").hexdigest(), "x")


def test_local_store_never_overwrites(tmp_path):
    st = LocalStore(tmp_path)
    st.put("a/b", b"1", hashlib.sha256(b"1").hexdigest(), "x")
    with pytest.raises(AlreadyExists):
        st.put("a/b", b"2", hashlib.sha256(b"2").hexdigest(), "x")
    assert (tmp_path / "a/b").read_bytes() == b"1"


# ---------- full run, chain, flags ----------
@responses.activate
def test_run_stores_everything_and_chains(tmp_path):
    mock_city()
    store, mroot = LocalStore(tmp_path / "bucket"), tmp_path / "manifests"
    r1 = archive.run(store, mroot, tmp_path / "work", now="2026-12-07T07:17:02Z", **NOSLEEP)
    assert r1.status == "stored" and r1.alerts == []
    m1 = json.loads(r1.manifest_path.read_bytes())
    assert r1.manifest_path == mroot / "2026" / "12" / "2026-12-07T071702Z.json"
    assert m1["previous_manifest_sha256"] is None
    assert m1["export"]["rows"] == 2 and m1["city"]["row_count"] == 2
    assert m1["city"]["rows_updated_at"] == "2026-12-05T00:13:05Z"
    stored = tmp_path / "bucket" / "raw" / "date=2026-12-07" / "2026-12-07T071702Z"
    assert gzip.decompress((stored / "export.csv.gz").read_bytes()) == CSV
    assert gzip.decompress((stored / "metadata.json.gz").read_bytes()) == META
    assert (stored / "manifest.json").read_bytes() == r1.manifest_path.read_bytes()

    # same day again: skipped, nothing written
    assert archive.run(store, mroot, tmp_path / "work", now="2026-12-07T09:00:00Z", **NOSLEEP).status == "skipped"

    # next day: chained to the first; the city now reports a different count and a new column
    responses.reset()
    mock_city(csv=CSV.replace(b'"SCORE"\n', b'"SCORE","NEW"\n', 1), count=5)
    r2 = archive.run(store, mroot, tmp_path / "work", now="2026-12-08T07:17:02Z", **NOSLEEP)
    m2 = json.loads(r2.manifest_path.read_bytes())
    assert m2["previous_manifest"] == "2026-12-07T071702Z"
    assert m2["previous_manifest_sha256"] == hashlib.sha256(r1.manifest_path.read_bytes()).hexdigest()
    assert m2["flags"]["columns_changed"] is True and m2["flags"]["row_count_matches_city"] is False
    assert any("columns changed" in a for a in r2.alerts) and any("city count" in a for a in r2.alerts)
    assert mf.verify_chain(mroot) == []


@responses.activate
def test_chain_detects_tampering(tmp_path):
    mock_city()
    store, mroot = LocalStore(tmp_path / "b"), tmp_path / "m"
    r1 = archive.run(store, mroot, tmp_path / "w", now="2026-12-07T07:00:00Z", **NOSLEEP)
    archive.run(store, mroot, tmp_path / "w", now="2026-12-08T07:00:00Z", **NOSLEEP)
    m = json.loads(r1.manifest_path.read_bytes())
    m["export"]["rows"] = 999
    r1.manifest_path.write_bytes(mf.canonical(m))
    problems = mf.verify_chain(mroot)
    assert len(problems) == 1 and "previous file hashes to" in problems[0]
    assert main(["chain", "--manifests-dir", str(mroot)]) == 1


@responses.activate
def test_city_metadata_failure_is_recorded_not_fatal(tmp_path):
    responses.add(responses.GET, config.EXPORT_URL, body=CSV)
    for _ in range(3):
        responses.add(responses.GET, config.METADATA_URL, status=500)
        responses.add(responses.GET, config.COUNT_URL, status=500)
    r = archive.run(LocalStore(tmp_path / "b"), tmp_path / "m", tmp_path / "w",
                    now="2026-12-07T07:00:00Z", **NOSLEEP)
    m = json.loads(r.manifest_path.read_bytes())
    assert r.status == "stored" and "metadata" not in m["store"]["objects"]
    assert m["city"]["row_count"] is None and "metadata_error" in m["city"]
    assert "city row count unavailable" in r.alerts and "city metadata unavailable" in r.alerts


@responses.activate
def test_failed_export_stores_nothing(tmp_path):
    for _ in range(3):
        responses.add(responses.GET, config.EXPORT_URL, status=503)
    with pytest.raises(fetch.FetchError):
        archive.run(LocalStore(tmp_path / "b"), tmp_path / "m", tmp_path / "w",
                    now="2026-12-07T07:00:00Z", **NOSLEEP)
    assert not (tmp_path / "b").exists() and not (tmp_path / "m").exists()
