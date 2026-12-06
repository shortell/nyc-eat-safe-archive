# nyc-eat-safe-archive

A daily, tamper-evident archive of New York City's restaurant inspection dataset
([DOHMH New York City Restaurant Inspection Results](https://data.cityofnewyork.us/d/43nn-pn8j), `43nn-pn8j`).

The city's dataset is a rolling snapshot. Restaurants that close are removed with their history,
violations dismissed on appeal are removed, and scores change after appeal. Nothing records what was
published on a given day. This project downloads the full dataset every day and keeps the exact bytes in
storage that cannot be edited or deleted, with a public checksum record for every day.

## How it works

Once a day, a GitHub Actions workflow (`.github/workflows/archive.yml`):

1. Downloads the whole dataset as CSV from the city's SODA3 export
   (`/api/v3/views/43nn-pn8j/export.csv`), computing the SHA-256 of the bytes exactly as served.
2. Saves the city's dataset metadata (column list, last-updated time) and its reported row count.
3. Uploads the gzipped CSV and metadata to an S3 bucket with **Object Lock in compliance mode**:
   for 10 years nobody can overwrite or delete them, including the account owner and AWS's root user.
   Uploads use `If-None-Match: *`, so an existing file is never replaced, and a SHA-256 checksum that
   S3 verifies on arrival.
4. Writes a **manifest** (JSON) with checksums, sizes, row counts, response headers, S3 object
   version IDs and the SHA-256 of the previous day's manifest, and commits it to the public
   [`manifests`](../../tree/manifests) branch. Each manifest hashes the one before it, so a missing or
   altered day breaks the chain visibly.

The workflow signs in to AWS with GitHub's OIDC tokens; no AWS keys are stored anywhere. Its role can
only add new objects under `raw/`: it cannot read, delete or change the bucket. Manifests are pushed
with the workflow's built-in token.

Checks never block storage. If the row count disagrees with the city's count, the columns change, or the
file size jumps, the day is still archived, the manifest records the flag, and an alert is sent.

## Verifying the archive

Anyone can check the manifest chain without AWS access:

```sh
git clone -b manifests https://github.com/shortell/nyc-eat-safe-archive manifests-branch
pip install -r requirements.txt
python -m archiver chain --manifests-dir manifests-branch/manifests
```

With read access to the bucket, `verify` downloads each object, recomputes its SHA-256, compares it with
the manifest, and reads its Object Lock retention:

```sh
python -m archiver verify 2026-12-07 --manifests-dir manifests-branch/manifests --min-years 9.9
python -m archiver verify all --manifests-dir manifests-branch/manifests
```

Git commit dates can be set by whoever commits, so the authoritative times are the ones AWS sets on each
object: `LastModified` and the Object Lock `RetainUntilDate`.

## Layout

```
S3:  raw/date=YYYY-MM-DD/<run_id>/export.csv.gz      the CSV exactly as served, gzipped (no timestamp in the gzip header)
     raw/date=YYYY-MM-DD/<run_id>/metadata.json.gz   the city's dataset metadata
     raw/date=YYYY-MM-DD/<run_id>/manifest.json      identical to the manifest in git
git: manifests branch: manifests/YYYY/MM/<run_id>.json   (run_id like 2026-12-07T071702Z)
```

Decompressing `export.csv.gz` gives back the exact bytes the city served; their SHA-256 is
`export.raw_sha256` in the manifest.

Things to know when using the data:
- `RECORD DATE` is the extract date and is the same on every row, so it changes daily on every row.
  Ignore it when comparing days.
- There is no official row ID. Compare days on whole-row content, and match changed rows later by
  restaurant (`CAMIS`), inspection date, inspection type and violation code, flagging ambiguous matches.

## Code

| Path | Purpose |
|---|---|
| `archiver/fetch.py` | Streamed download with retries, SHA-256, deterministic gzip, CSV row count |
| `archiver/archive.py` | One run: download, store, manifest |
| `archiver/manifest.py` | Manifest format, hash chain, flags |
| `archiver/store.py` | Write-once S3 upload, and a local store for dry runs |
| `archiver/verify.py` | Re-hash stored objects and read their retention |
| `infra/account` | Terraform, applied once: GitHub OIDC provider, monthly budget alert |
| `infra/archive` | Terraform per environment: locked bucket and write-only role |

```sh
pip install -r requirements-dev.txt
python -m pytest -q
python -m archiver run --dry-run --out dry-run-out --manifests-dir dry-run-out/manifests   # real download, local storage
```

## Setting up

1. `infra/account`: copy `terraform.tfvars.example` to `terraform.tfvars`, then `terraform init` and
   `terraform apply`.
2. `infra/archive`, staging first (governance mode, 1-day retention, for trial runs):
   ```sh
   terraform init
   terraform workspace select -or-create staging
   terraform apply -var-file=staging.tfvars
   ```
   Then prod (compliance mode, 10 years; read the plan carefully, this cannot be undone):
   `terraform workspace select -or-create prod` and `terraform apply -var-file=prod.tfvars`.
3. In GitHub, set repository variables `AWS_ROLE_ARN` and `S3_BUCKET` from the outputs, and the secret
   `HC_PING_URL` (a [healthchecks.io](https://healthchecks.io) check with a 1-day period and a few hours'
   grace, which also catches days the workflow never started).
4. Terraform state is local and gitignored. Back up `terraform.tfstate.d/`.

## Runbook

- **A day failed.** Re-run the workflow from the Actions tab. A missed day can't be recovered later,
  because the city's data has moved on, so re-run it the same day if possible.
- **Columns changed.** The day is archived anyway. Check what changed in the manifest's `alerts`; update
  any downstream parsing, not this archive.
- **A run uploaded files but no manifest was committed** (for example, the push failed). The objects
  stay locked under their run id. Re-run with `force`; the new run gets its own run id. Record the
  orphaned run id in the next manifest's commit message if needed.
- **Endpoint changes.** The city moved bulk downloads to SODA3 in late 2026. If the export URL starts
  failing, update `EXPORT_URL` in `archiver/config.py`.

## Cost

About 32 MB a day gzipped (about 12 GB a year), stored in S3 Glacier Instant Retrieval: roughly $0.05 a
month after the first year and $0.50 a month after ten, about $30–45 in total over ten years including
occasional downloads. GitHub Actions is free for public repositories.
