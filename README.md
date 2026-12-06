# Manifests

One JSON manifest per archive run, written by the `archive` workflow on `main`. Each manifest records the SHA-256 of that day's download and of the previous manifest, forming a hash chain. Check it with `python -m archiver chain --manifests-dir manifests` (see the README on `main`).
