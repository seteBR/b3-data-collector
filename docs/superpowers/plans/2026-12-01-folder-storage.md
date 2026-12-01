# Folder Storage Backend Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let the collector archive to (and read from) a local folder — a TrueNAS NFS mount on the Dell7K — instead of S3, selected by `B3_STORAGE_DIR`, with S3 unchanged when it is unset.

**Architecture:** A `FolderClient` duck-types the six boto3 S3 client calls the code already makes, on a directory. `build_s3_client()` returns it when `B3_STORAGE_DIR` is set, so no pipeline/reader/retention call site changes. Errors are mapped to `botocore` `ClientError` codes so the existing handlers keep working.

**Tech Stack:** Python ≥ 3.10, boto3/botocore, pytest + moto, ruff. TrueNAS SCALE 24.10 (`midclt`), systemd on the Dell7K (Arch).

**Spec:** `docs/superpowers/specs/2026-12-01-folder-storage-design.md`

## Global Constraints

- S3 behaviour is unchanged when `B3_STORAGE_DIR` is empty or unset.
- FolderClient never creates its root; it creates directories *below* root only. Missing root → every call raises `ClientError` code `InternalError`.
- FolderClient never lets an `OSError` escape: missing object → `404` (`head_object`) / `NoSuchKey` (`get_object`, `download_file`); any other `OSError` → `InternalError`.
- Writes are atomic: temp file in the target directory → `fsync` → `os.replace`.
- No call-site changes except `require_s3_bucket` (`common.py`) and the bucket guard in `scripts/s3_inventory.py:290-292`. Log text saying "S3" stays.
- Tests never touch a real archive, even on a host whose `.env` sets `B3_STORAGE_DIR`.
- Run tests with `.venv/bin/python -m pytest`; lint with `.venv/bin/ruff check src tests scripts`.
- **Commits:** Codex is unavailable until 2026-12-04 (user exception). Each task is committed only after an independent Claude reviewer approves its uncommitted diff. Implementers do not commit.

## Review Focus

1. NAS unmounted or root deleted mid-run → uploads return `FAILED`, retention keeps every local file and counts an error (Task 2, `test_retention_keeps_files_when_root_missing`).
2. A crashed write leaves a temp file → it never "exists" and never appears in listings (Task 1, `test_temp_files_are_invisible`).
3. Backfill reads a footer with `Range="bytes=-N"` where N > file size → whole file, like S3 (Task 1, `test_get_object_suffix_range_larger_than_file`).
4. A daily re-run uploads an already-archived key with `overwrite=False` → `SKIPPED`, file untouched (Task 2, `test_upload_twice_skips`).
5. The suite run on the Dell7K with `B3_STORAGE_DIR` set in `.env` → tests still get the S3/moto path (Task 2, `test_suite_default_is_not_folder`).

---

### Task 1: `FolderClient`

**Files:**
- Create: `src/b3_data_collector/_folder_client.py`
- Test: `tests/test_folder_client.py`

**Interfaces:**
- Produces:
  - `class FolderClient` with `__init__(self, root: str | Path) -> None` (stores `Path(root)`, touches nothing on disk).
  - `head_object(*, Bucket: str, Key: str) -> dict` — `{}` when present.
  - `upload_file(*, Filename: str, Bucket: str, Key: str) -> None`
  - `upload_fileobj(*, Fileobj: BinaryIO, Bucket: str, Key: str, ExtraArgs: dict | None = None) -> None` (ExtraArgs ignored)
  - `get_object(*, Bucket: str, Key: str, Range: str | None = None) -> dict` — `{"Body": io.BytesIO(data)}`. Only `None` or `"bytes=-N"` accepted; anything else → `ValueError`.
  - `download_file(*, Bucket: str, Key: str, Filename: str) -> None`
  - `get_paginator(operation_name: str)` — only `"list_objects_v2"` (else `ValueError`); its `.paginate(*, Bucket: str, Prefix: str = "")` yields exactly one page: `{"Contents": [{"Key": str, "Size": int}, ...]}` sorted by key, or `{}` when nothing matches.
  - Module constant `TMP_PREFIX = ".b3tmp-"`: temp file names start with it; they are skipped by listing and `head_object`.
  - `Bucket` is accepted and ignored everywhere.

- [ ] **Step 1: Write the failing tests** in `tests/test_folder_client.py` (fixture `root = tmp_path / "archive"; root.mkdir()`; helper `code(exc) = exc.value.response["Error"]["Code"]`):
  - `test_upload_fileobj_then_get_object_round_trip`: upload `b"abc"` to `"b3/x/2026-06-30.csv"` with `ExtraArgs={"ContentType": "text/csv"}`; `get_object(...)["Body"].read() == b"abc"`; file exists at `root/"b3/x/2026-06-30.csv"`.
  - `test_upload_file_and_download_file`: round trip via a local file; downloaded bytes equal source.
  - `test_head_object_missing_raises_404` → `ClientError`, code `"404"`.
  - `test_get_object_missing_raises_nosuchkey` and `test_download_file_missing_raises_nosuchkey` → code `"NoSuchKey"`.
  - `test_get_object_suffix_range`: 10-byte object, `Range="bytes=-4"` → last 4 bytes.
  - `test_get_object_suffix_range_larger_than_file`: `Range="bytes=-100"` on 10 bytes → all 10 bytes.
  - `test_get_object_unsupported_range_raises_value_error`: `Range="bytes=0-3"` → `ValueError`.
  - `test_missing_root_raises_internal_error_and_creates_nothing`: `FolderClient(tmp_path / "absent")`; each of the six calls → code `"InternalError"` (`upload_file` from a real local source file; the paginator consumed with `list(c.get_paginator("list_objects_v2").paginate(Bucket="", Prefix=""))`); `not (tmp_path / "absent").exists()` afterwards.
  - `test_other_oserror_maps_to_internal_error`: monkeypatch `os.replace` (as used by the module) to raise `OSError(errno.EIO, "eio")`; `upload_fileobj` → code `"InternalError"`; no file at the key and no `TMP_PREFIX` file left in the directory.
  - `test_temp_files_are_invisible`: create `root/"b3/x"/(TMP_PREFIX + "abc")`; `head_object` on that key → `"404"`; listing with `Prefix="b3/"` returns no key containing `TMP_PREFIX`.
  - `test_paginate_lists_recursively_with_string_prefix`: objects `b3/a/1.zip` (3 bytes), `b3/a/sub/2.zip`, `b3/ab/3.zip`, `other/4.zip`; `Prefix="b3/a"` → keys `["b3/a/1.zip", "b3/a/sub/2.zip", "b3/ab/3.zip"]`, `Size` of the first is 3; `Prefix="b3/a/"` excludes `b3/ab/3.zip`.
  - `test_paginate_missing_prefix_returns_empty_page`: `Prefix="nope/"` → pages `[{}]` (no `"Contents"`).
  - `test_key_escaping_root_is_rejected`: `head_object` and `upload_fileobj` with `Key="../x"` and `Key="/etc/x"` → `ValueError`; nothing written outside `root`.

- [ ] **Step 2: Run to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_folder_client.py -v`
Expected: FAIL / collection error — `b3_data_collector._folder_client` does not exist.

- [ ] **Step 3: Implement `FolderClient` in `src/b3_data_collector/_folder_client.py`**

Approach: one private `_path(key) -> Path` (reject absolute keys and any `..` part with `ValueError`) and one `_require_root()` that raises `InternalError` if `root` is not a directory, called first by every method. Wrap each method body so `OSError` → `ClientError({"Error": {"Code": ..., "Message": str(exc)}}, "<OperationName>")`, with `FileNotFoundError` *on the object path* → `404`/`NoSuchKey` and everything else → `InternalError`. Writes: `mkdir(parents=True, exist_ok=True)` on the target's parent (root already verified), write to `parent / (TMP_PREFIX + uuid4().hex)`, `flush` + `os.fsync`, `os.replace` to the final path, unlink the temp file on any error. Listing: walk from the deepest existing directory of the prefix (`root / Prefix.rsplit("/", 1)[0]` when the prefix contains `/`, else `root`), keep files whose relative POSIX key starts with `Prefix` and whose name does not start with `TMP_PREFIX`.

- [ ] **Step 4: Run to verify they pass**

Run: `.venv/bin/python -m pytest tests/test_folder_client.py -v && .venv/bin/ruff check src tests`
Expected: all PASS, ruff clean.

- [ ] **Step 5: Review, then commit**

Independent Claude reviewer approves the uncommitted diff, then:
```bash
git add src/b3_data_collector/_folder_client.py tests/test_folder_client.py
git commit -m "feat: FolderClient — S3 client subset on a local folder"
```

---

### Task 2: Select the folder backend and prove the call sites

**Files:**
- Modify: `src/b3_data_collector/config.py` (Settings field)
- Modify: `src/b3_data_collector/common.py:159-202` (`require_s3_bucket`, `build_s3_client`)
- Modify: `scripts/s3_inventory.py:290-292` (bucket guard)
- Modify: `tests/conftest.py` (autouse isolation fixture)
- Modify: `.env.example`, `README.md` (Setup section: one short paragraph)
- Test: `tests/test_folder_backend.py`

**Interfaces:**
- Consumes: `FolderClient(root)` from Task 1.
- Produces: `Settings.B3_STORAGE_DIR: str = os.getenv("B3_STORAGE_DIR", "")`; `build_s3_client()` returns `FolderClient(settings.B3_STORAGE_DIR)` when non-empty; `require_s3_bucket(bucket)` returns `bucket` unchanged (even empty) when `settings.B3_STORAGE_DIR` is set.

- [ ] **Step 1: Add the autouse isolation fixture** to `tests/conftest.py`: `_isolate_storage(monkeypatch)` sets `b3_data_collector.common.settings` to `dataclasses.replace(common.settings, B3_STORAGE_DIR="")`. (It must come first: from here on no test can reach a real archive.)

- [ ] **Step 2: Write the failing tests** in `tests/test_folder_backend.py`. Fixture `archive(tmp_path, monkeypatch)`: `root = tmp_path / "archive"; root.mkdir()`; patch `common.settings` to `replace(common.settings, B3_STORAGE_DIR=str(root))`; yield `root`.
  - `test_suite_default_is_not_folder`: without the fixture, `not isinstance(common.build_s3_client(), FolderClient)`.
  - `test_build_client_selects_folder` (with `archive`): `isinstance(common.build_s3_client(), FolderClient)`.
  - `test_require_bucket_relaxed_only_with_folder`: with `archive`, `require_s3_bucket("") == ""`; a separate test without it still raises `ValueError`.
  - `test_upload_then_download_round_trip` (with `archive`): `upload_bytes_to_s3(b"abc", "", "b3/x.csv", "text/csv") == StageStatus.SUCCESS`; `download_bytes_from_s3("", "b3/x.csv") == b"abc"`.
  - `test_upload_twice_skips` (with `archive`): upload `b"abc"` to `"b3/x.csv"`, then `upload_bytes_to_s3(b"zzz", "", "b3/x.csv", "text/csv", overwrite=False)` → `StageStatus.SKIPPED`; content still `b"abc"`.
  - `test_upload_fails_cleanly_when_root_missing`: `archive` then `rmdir` root; `upload_file_to_s3(local, "", "b3/y.zip", overwrite=True) == StageStatus.FAILED` (`overwrite=True` so the write path is reached, not just `head_object`); root still absent.
  - `test_reader_reads_ticks_from_folder` (with `archive`): write bytes at `_build_s3_key_ticks(FeedType.RV.config.s3_prefix_ticks, d)` under `archive`; `reader._client.fetch_tick_by_tick_bytes(FeedType.RV, d)` returns them.
  - `test_download_missing_raises_file_not_found`: `download_bytes_from_s3("", "b3/none.csv")` → `FileNotFoundError`.
  - `test_retention_deletes_confirmed_and_keeps_unconfirmed`: use the `patched_paths` fixture (`tests/conftest.py:102`) and import `TODAY, RETENTION_DAYS, OLD_DATE, _write, _zip_name, _prune` from `tests.tick_by_tick.test_retention`, but put the "archived" ZIP and ticks keys as files under `archive` instead of moto. Old confirmed files are deleted; an old file with no archived copy is kept.
  - `test_retention_keeps_files_when_root_missing`: same, root removed → no S3-backed local file deleted, `result.errors > 0`.
  - `test_backfill_lists_dates_and_reads_schema`: write a ZIP named per `FeedType.RV.config.zip_name_template` under `archive / cfg.s3_prefix` and a small Parquet (with schema metadata `{b"k": b"v"}`) at `_build_s3_key_ticks(cfg.s3_prefix_ticks, d)`; `client = common.build_s3_client()`; `backfill.list_archived_dates(client, "", FeedType.RV) == [d]`; `backfill._read_remote_schema(client, "", key).metadata[b"k"] == b"v"`; missing key → `None`.
  - `test_inventory_guard_allows_empty_bucket_with_folder`: `from tests.scripts.test_s3_inventory import s3_inventory` (the already-loaded module); `monkeypatch.setattr(sys, "argv", ["s3_inventory"])`; patch the module's `settings` to `Settings(AWS_S3_BUCKET_B3="", B3_STORAGE_DIR=str(archive))` and its `build_inventory` to a stub raising a test-local `_Reached`; `main()` raises `_Reached` (the guard let it through). With `B3_STORAGE_DIR=""` it raises `SystemExit` instead.

- [ ] **Step 3: Run to verify they fail**

Run: `.venv/bin/python -m pytest tests/test_folder_backend.py -v`
Expected: ERROR at setup — `TypeError` from `dataclasses.replace` (`Settings` has no `B3_STORAGE_DIR` yet; the autouse fixture hits it first, so the whole suite errors until Step 4).

- [ ] **Step 4: Implement**
  - `config.py`: add the `B3_STORAGE_DIR` field (+ one docstring parameter line: "Folder used instead of S3 when set; must already exist").
  - `common.py`: `build_s3_client()` returns `FolderClient(settings.B3_STORAGE_DIR)` when set; `require_s3_bucket` returns early when set. Import `FolderClient` at module top.
  - `scripts/s3_inventory.py`: guard becomes `if not bucket and not settings.B3_STORAGE_DIR:`.
  - `.env.example`: add `B3_STORAGE_DIR=` with a comment line: `# Optional: archive to this existing folder instead of S3 (e.g. /mnt/b3data/archive)`.
  - `README.md` Setup: a short paragraph — what `B3_STORAGE_DIR` does, that the folder must already exist, and that on NFS it must be a subdirectory of the export mounted `soft`.

- [ ] **Step 5: Run the whole suite**

Run: `.venv/bin/python -m pytest -q && .venv/bin/ruff check src tests scripts`
Expected: all PASS (existing 105+ tests unchanged), ruff clean. Then run it again with `B3_STORAGE_DIR=/nonexistent .venv/bin/python -m pytest -q` — same result (proves isolation).

- [ ] **Step 6: Review, then commit**

Independent Claude reviewer approves the uncommitted diff, then:
```bash
git add src/b3_data_collector/config.py src/b3_data_collector/common.py scripts/s3_inventory.py \
        tests/conftest.py tests/test_folder_backend.py .env.example README.md
git commit -m "feat: B3_STORAGE_DIR selects the folder backend instead of S3"
```

After Task 2: push `feat/folder-storage` to `origin` (the seteBR fork) and run `/fable-judge` on the branch before deploying.

---

### Task 3: Deploy on the TrueNAS and the Dell7K (with the user)

Ops task, no repo code. Needs the user: the Dell7K's `sudo` asks for a password, and it was unreachable over ZeroTier on 2026-12-01. Record what was done in `~/obsidian/infra/TrueNAS.md` and `~/obsidian/infra/Dell7K.md` (vault rule: update infra notes in the same task).

- [ ] **Step 1: Choose the Dell7K → TrueNAS path.** On the Dell7K, read the ssh config `b3judge-offhost` uses (b3judge repo `docs/deploy-2026-11.md`) and use the same TrueNAS address. Check: `ping -c3 <addr>` and `rpcinfo -t <addr> nfs 4` from the Dell7K succeed.

- [ ] **Step 2: TrueNAS dataset, user, share, snapshots** (via `ssh truenas` + `midclt`, like the b3judge setup):
  - user `b3collect` (unprivileged, no password, no shell login needed), dataset `tank/b3data` owned by it, mode 0750;
  - directory `/mnt/tank/b3data/archive` owned by `b3collect`;
  - NFS share `/mnt/tank/b3data`, hosts = the Dell7K address from Step 1 only, `mapall_user=b3collect`;
  - periodic snapshot task on `tank/b3data`: daily, 365 days, naming `b3data-%Y-%m-%d_%H-%M`.
  Check: `midclt call sharing.nfs.query` and `pool.snapshottask.query` show both; `zfs list` shows the dataset.

- [ ] **Step 3: Dell7K mount.** `/etc/fstab` line: `<addr>:/mnt/tank/b3data  /mnt/b3data  nfs4  soft,timeo=150,retrans=3,_netdev,noauto,x-systemd.automount,x-systemd.idle-timeout=600,x-systemd.mount-timeout=30  0 0`; `systemctl daemon-reload`. Check: `ls /mnt/b3data/archive` works as the service user; `mountpoint -q /mnt/b3data`.

- [ ] **Step 4: Install the collector.** Service user `b3collect` on the Dell7K; clone the fork to a disk with room for ~28 days of local ticks (decide after Step 5's measurement; root is ~87 % full, `/mnt/2ndDisk` ~85 %); venv + `pip install -e .`; `.env` containing only `B3_STORAGE_DIR=/mnt/b3data/archive`. Check: `.venv/bin/python -m pytest -q` passes on the Dell7K.

- [ ] **Step 5: One day by hand + measure.** As `b3collect`: `run_pipeline(dates=<last trading day>, feed=FeedType.RV)` and `FeedType.DERIV`, and `run_bdi_pipeline(dates=<same>)`. Check: files under `/mnt/b3data/archive/b3/...`; `read_tick_by_tick(FeedType.RV, dates=<day>)` returns rows; `du -sh` of the day's local `data/` and archive files → record the GB/day in the TrueNAS note and confirm with the user that `tank`'s free space is acceptable until the disk upgrade.

- [ ] **Step 6: Outage drill.** Block the NAS (e.g. `umount /mnt/b3data` with automount stopped, or a temporary firewall drop) and run the tick pipeline for one date. Check: run finishes (no hang) with upload `FAILED`; local files kept; after restoring, the next run uploads them.

- [ ] **Step 7: Timers.** systemd `b3-bdi.timer` / `b3-ticks.timer` (+ services running `python -m b3_data_collector.bdi.run_daily` / `...tick_by_tick.run_daily` as `b3collect`, `RequiresMountsFor=/mnt/b3data`), weekday evening times chosen from when Step 5 showed B3's files are available. Check: `systemctl list-timers` shows both; the first scheduled run's log has no `FAILED`.

- [ ] **Step 8: b3lab/judge access.** Confirm the user/group that b3lab and the judge run as can read `/mnt/b3data/archive` (read-only is enough). Update the two vault notes.
