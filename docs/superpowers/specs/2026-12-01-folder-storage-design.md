# Folder storage backend (archive on TrueNAS) — design

Date: 2026-12-01 · Review: independent Claude review r2 APPROVE-WITH-NOTES (note applied; Codex unavailable, user exception until 2026-12-04) · Fork: `seteBR/b3-data-collector`, branch `feat/folder-storage` · Size: small change

## Why

Keep the archived B3 data next to b3lab and the b3judge on the Dell7K, instead of in AWS S3. The collected
history must be readable as plain files by those projects, with the TrueNAS as the durable archive.

## What we're building

The collector already works "local first": it downloads into `data/` on the host, keeps a 28-day window, deletes a
local file only after it is confirmed in storage, and leaves failed uploads on disk for a later retry. Only the
meaning of "storage" changes:

- A new optional setting `B3_STORAGE_DIR`. When it is set, every archive read and write goes to that folder instead
  of S3, using the **same keys as paths** (`<B3_STORAGE_DIR>/b3/tick_by_tick/rv/ticks/...`). When it is unset,
  behaviour is exactly as today (S3).
- On the Dell7K, `B3_STORAGE_DIR` points at a TrueNAS dataset mounted over NFS. b3lab and the judge read the full
  history from that mount.

## Goals / non-goals / anti-goals

- Goal: collector on the Dell7K archives to the TrueNAS; history readable as plain CSV/Parquet files.
- Goal: S3 keeps working unchanged (the change stays upstreamable to `gustavobjorgefo/b3-data-collector`).
- Non-goal: a general `StorageBackend` abstraction (README roadmap item); no MinIO or other server.
- Non-goal: a separate nightly sync script — the collector's own retry and retention already do this job.
- Anti-goal: a local file deleted by retention before a **complete** copy exists in the archive.
- Anti-goal: the collector hanging indefinitely when the NAS is down.

## Approaches considered

1. **Folder on a TrueNAS NFS mount (chosen).** Smallest moving parts; plain files; reuses the existing retry and
   retention logic.
2. Plain files on the Dell7K plus a nightly push to the TrueNAS. Rejected: duplicates the collector's retry logic,
   and the Dell7K disks are ~85–87 % full, so they can't hold a growing archive.
3. MinIO (on the TrueNAS or the Dell7K) + endpoint setting. Rejected: an extra server to run (the TrueNAS VM has
   3.8 GB RAM, ~640 MB free); MinIO's on-disk format isn't plain files, so b3lab would need the S3 API to read.

## Code design

All storage access goes through `build_s3_client()` (`common.py`) and the boto3 client it returns. The call sites
use a small subset of the client API: `head_object`, `upload_file`, `upload_fileobj`, `get_object` (including
`Range="bytes=-N"` in `backfill._read_remote_schema`), `download_file`, and
`get_paginator("list_objects_v2").paginate(Bucket, Prefix)` (`backfill._list_keys`, `scripts/s3_inventory.py`).

- New module `src/b3_data_collector/_folder_client.py`: a `FolderClient(root)` that implements exactly that subset
  on a directory. `Bucket` is ignored; `Key` maps to `root / key`. The only response fields used anywhere are
  `Body`, `Contents`, `Key`, `Size` and `Error.Code`, so only those are returned.
- **Errors look like S3's.** The call sites catch only `(BotoCoreError, ClientError)` (`common.py:275,326`,
  `_retention.py:219,285`, `tick_by_tick/pipeline.py:167`, `bdi/pipeline.py:86`), so FolderClient never lets an
  `OSError` escape:
  - missing object → `ClientError` code `404` from `head_object`, `NoSuchKey` from `get_object` and `download_file`;
  - any other `OSError` (NFS `EIO`/`ETIMEDOUT`, `EACCES`, missing root) → `ClientError` code `InternalError`.
    Uploads then return `FAILED` and the local file waits for the next run, as with an S3 outage.
- **The root is never created.** FolderClient creates directories *below* `root` only; if `root` is missing every
  call fails with `InternalError`. `B3_STORAGE_DIR` must point at a subdirectory *inside* the export (e.g.
  `/mnt/b3data/archive`), so an unmounted share has no root. Otherwise uploads would land on the Dell7K's local
  disk under the mountpoint, retention would delete the `data/` copy, and the files would vanish behind the mount.
- **Writes are atomic**: write to a temp file in the target directory, `fsync`, then `os.replace` to the final name.
  An object that "exists" is therefore always complete, which is what makes retention's delete-after-confirm safe.
- API details the call sites rely on: `upload_fileobj` accepts and ignores `ExtraArgs`; `get_object(Range="bytes=-N")`
  returns the whole file when N exceeds its size (S3 behaviour; `backfill.py:192,205`); the paginator lists
  recursively under the prefix (prefix is a string prefix, not only a directory), yields one page, hides temp files,
  and yields no `Contents` for a missing prefix directory.
- Paths that escape `root` (`..`, absolute keys) are rejected.
- `config.Settings` gains `B3_STORAGE_DIR: str` (default empty). `build_s3_client()` returns `FolderClient` when it
  is set. `require_s3_bucket` and the bucket guard in `scripts/s3_inventory.py:290-292` don't require a bucket name
  when `B3_STORAGE_DIR` is set (the only call-site change).
- No other call-site changes in `bdi/`, `tick_by_tick/`, `reader/` or `scripts/`. Log lines that say "S3" stay as
  they are (cosmetic; out of scope).

## Tests

- **Test isolation first.** `build_s3_client()` reads `common.settings`, bound at import, and no existing test
  patches it. On the Dell7K, whose `.env` sets `B3_STORAGE_DIR`, the moto suite would write fixture data over real
  archive keys. Add an autouse fixture in `tests/conftest.py` that patches `common.settings` to
  `Settings(B3_STORAGE_DIR="")` (keeping the other fields), so tests never touch the real archive.
- Unit tests for `FolderClient`: round trip, missing key → the same error codes the call sites check, any other
  `OSError` → `InternalError`, missing root → `InternalError` and nothing created, ranged GET (including N > size),
  recursive listing with prefix (temp files hidden, missing prefix → empty), path-escape rejection, atomic write
  leaves no partial file on error.
- Selection test: `build_s3_client()` returns `FolderClient` iff `B3_STORAGE_DIR` is set. It patches
  `common.settings` directly (`setenv` can't work: the dataclass defaults are read at import).
- At least one existing pipeline/reader integration test also run against a `FolderClient` (tmp dir) to prove the
  call sites work unchanged. The existing moto-based tests stay as they are.

## Deployment (Dell7K + TrueNAS)

- TrueNAS: new dataset `tank/b3data`, NFS export restricted to the Dell7K, owned by the collector's user.
  Periodic snapshot task like `tank/backups/b3judge` (daily, long retention) so the collector can't erase history.
- Dell7K: systemd automount of the export at e.g. `/mnt/b3data`, mounted **`soft,timeo=…,retrans=…`** so file
  I/O on an unreachable NAS returns `EIO`/`ETIMEDOUT` (→ `InternalError`, upload fails, the file waits locally)
  instead of blocking forever, as the default `hard` mount would; automount timeouts alone only cover
  mounting. Safe with atomic writes: a failed `fsync` stops the `os.replace`, so no partial final file. Collector installed in its own venv and service
  user; `B3_STORAGE_DIR=/mnt/b3data/archive` (a directory inside the export, never the mountpoint); the two `run_daily.py` entrypoints on systemd timers.
- Before enabling the timers: run one day by hand and measure the RV + DERIV size per day. `tank` is 88 % full;
  the user plans a disk upgrade and accepted using it meanwhile.
- If old data exists in the upstream author's S3 bucket, migrating it is out of scope (we have no access).

## Left to the builder

- Exact NFS path (ZeroTier vs the L2 anchor — use whatever path `b3judge-offhost` uses today), mount options,
  timer times (after B3 publishes; see the `run_daily.py` docstrings), service user name.
- Whether to keep the moto tests parameterised over both backends or add a few folder-only integration tests.

## Already decided by the user

- B3's no-automated-collection terms were flagged on 2026-12-01. The user went ahead with the storage work
  and did not object; running the collector is their call.
- Archive on the TrueNAS for now; disk upgrade planned.
