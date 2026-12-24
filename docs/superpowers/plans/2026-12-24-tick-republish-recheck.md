# Tick Republish Recheck Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Each daily ticks run re-checks archived B3 tick days against B3's current file, replaces a pair automatically when B3 republished a fuller file, never loses rows, and finishes any interrupted replacement on a later run.

**Architecture:** A new module `tick_by_tick/recheck.py`, called by `run_daily.main()` after the normal pipeline. Phase 1 rolls forward `recheck/pending/…` records. Phase 2 checks verified markers, HEADs B3, builds a candidate in an isolated local work folder, stages it durably with an `intent.json`, and publishes it through the Phase 1 code. `FolderClient` gains the calls this needs.

**Tech Stack:** Python 3.12, pyarrow, requests, boto3-style client (`FolderClient` / boto3), pytest, requests_mock, moto.

**Spec:** `docs/superpowers/specs/2026-12-24-tick-republish-recheck-design.md` (Codex APPROVE round 5; Felipe approved 2026-12-24).

## Global Constraints

- `RECHECK_DAYS = 27` (weekdays, ending yesterday); `LOOKBACK_DAYS` stays `21`; the BDI window doesn't change.
- A refused replacement (candidate rows < baseline rows) or any failed date: the run exits 1.
- `superseded/` is never pruned.
- Archive keys touched: the tick ZIP/ticks keys from the existing key builders, `superseded/<YYYYMMDDTHHMMSS>/<key>`, `recheck/pending/<feed>/<YYYY-MM-DD>/{candidate.zip,candidate.parquet,intent.json}`, `recheck/verified/<feed>/<YYYY-MM-DD>.json`. Nothing else is listed, read or written; never `b3/trade_information_consolidated/`.
- `<feed>` in keys is `rv` / `deriv` (lower-case `FeedType.name`).
- B3 HEAD: 30 s timeout, `allow_redirects=False`; accept only 200 with exactly one positive integer `size=` and `filename=` equal to `cfg.txt_prefix_template.format(date=d) + ".zip"`.
- Canonical writes call the client's `upload_file`/`put_object` directly, never `common.upload_file_to_s3`. Every write is verified by streaming the object back and comparing sha256. The ZIP is never written before the ticks write was verified. Backups/pending files are written only when the key is absent; existing backups are never overwritten.
- Single-writer invariant (one systemd unit); no locking code.
- **Write success:** `upload_file` succeeds only when it returns `None` without raising; any other return value is a reported failure. `put_object`/`delete_object` succeed when they return without raising and, if the response has `ResponseMetadata.HTTPStatusCode`, it is 2xx (`FolderClient` returns `{}`: success). A response with a non-2xx status is a reported failure. Any exception, or a failed read-back verification, stops that date: no later mutation for it in this run.
- **Markers are written only after the date's outcome is final:** after a verified baseline whose B3 size is equal or unknown, or after a publication. Never before a refusal or a candidate failure (those must leave the archive byte-identical).
- **Intent keys are never trusted:** before using an `intent.json`, recompute every key from its `feed`/`date` with the key builders and require exact equality; any mismatch fails the date before any object is read.
- **Tests never touch the real work folder:** a `recheck_work` fixture patches `recheck.RECHECK_WORK` to `tmp_path / "recheck_work"` for every test in `test_recheck.py` (autouse).
- **Test data:** synthetic ZIPs built with `tests/conftest.py::tick_line` + `write_tick_zip` (controllable date, row count, and compression level via a new `compresslevel` parameter), not the two 2026-06-30 sample ZIPs. B3 GET mocks return the ZIP bytes with `Content-Type: application/zip`.
- **Commits:** per the user's standing rule, Codex must approve the implementation diff before ANY commit. Tasks do not commit; the ledger records each task's green test run. Task 10 runs the Codex review and makes the commit(s).
- Test commands: `.venv/bin/pytest -q` (full suite), file-level runs as named per task.

## Review Focus

1. A HEAD that answers for a different file (another date's `filename=`, or the RV ZIP name `YYYYMMDD_NEGOCIOSAVISTA.zip` instead of B3's `DD-MM-YYYY_NEGOCIOSAVISTA_RV.zip`): must be "unknown", never a size comparison. Pinned in Task 2.
2. `PATHS_B3` left pointing at the work folder after an exception in the candidate build: retention and later pipeline calls would hit the wrong folder. Pinned in Task 5 (restore in `finally`, test with a raising build).
3. Phase 1 run when the NAS is unreachable or the root is missing: must not delete pending files or count anything as done. Pinned in Task 6 (`FolderClient` root-missing error → date failed, files intact).
4. A date with a pending folder that Phase 2 also sees as changed in the same run: Phase 2 must skip it. Pinned in Task 7.
5. The runner when the archive is unreachable: the recheck doesn't run at all, and the exit code is the pipeline's alone. Pinned in Task 8.

---

### Task 1: FolderClient: `ContentLength`/`LastModified`, `delete_object`, directory fsync

**Files:**
- Modify: `src/b3_data_collector/_folder_client.py` (`head_object`, `_write`, new `delete_object`)
- Test: `tests/test_folder_client.py` (update `test_head_object_existing_returns`, add tests)

**Interfaces:**
- Produces: `FolderClient.head_object(*, Bucket, Key) -> {"ContentLength": int, "LastModified": datetime}` (aware UTC, from `os.stat` `st_mtime`); `FolderClient.delete_object(*, Bucket, Key) -> {}` (missing key → `{}` like S3; root-missing → the existing `_errors` mapping).

- [ ] **Step 1: Write the failing tests**

```python
def test_head_object_returns_length_and_mtime(client, root):
    _put(client, "b3/x.csv", b"abc")
    head = client.head_object(Bucket=BUCKET, Key="b3/x.csv")
    assert head["ContentLength"] == 3
    assert head["LastModified"].utcoffset() == timedelta(0)
    assert head["LastModified"].timestamp() == pytest.approx(os.stat(root / "b3/x.csv").st_mtime, rel=0, abs=1e-6)

def test_delete_object_removes_file(client, root):
    _put(client, "b3/x.csv", b"abc")
    assert client.delete_object(Bucket=BUCKET, Key="b3/x.csv") == {}
    assert not (root / "b3/x.csv").exists()

def test_delete_object_missing_is_noop(client):
    assert client.delete_object(Bucket=BUCKET, Key="b3/none.csv") == {}

def test_write_fsyncs_directory_after_replace(client, monkeypatch):
    events = []
    real_fsync, real_replace = os.fsync, os.replace
    monkeypatch.setattr(_folder_client.os, "replace", lambda a, b: events.append("replace") or real_replace(a, b))
    monkeypatch.setattr(_folder_client.os, "fsync",
        lambda fd: events.append("dir" if stat.S_ISDIR(os.fstat(fd).st_mode) else "file") or real_fsync(fd))
    _put(client, "b3/x.csv", b"abc")
    assert events == ["file", "replace", "dir"]
```

Extend the existing missing-root test to call `delete_object` too (same error mapping).

Replace the body of `test_head_object_existing_returns` so it asserts `ContentLength == 3` instead of `== {}`.

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/pytest -q tests/test_folder_client.py`
Expected: FAIL — `KeyError: 'ContentLength'`, `AttributeError: … delete_object`, and the fsync test's `events` lacking `"dir"`. (The test module needs `import stat` and `from datetime import timedelta`.)

- [ ] **Step 3: Implement** `head_object` (stat the file found by `_object_file`), `delete_object` (inside `_errors("DeleteObject")`, `unlink(missing_ok=True)` on `_path(Key)`, refuse `TMP_PREFIX` names like `_object_file`), and in `_write` after `os.replace` open the directory with `os.open(target.parent, os.O_RDONLY)`, `os.fsync`, close.

- [ ] **Step 4: Run them to see them pass**

Run: `.venv/bin/pytest -q tests/test_folder_client.py tests/test_folder_backend.py`
Expected: PASS.

---

### Task 2: B3 HEAD: `b3_remote_size`

**Files:**
- Modify: `src/b3_data_collector/tick_by_tick/_downloader.py`
- Test: `tests/tick_by_tick/test_downloader.py`

**Interfaces:**
- Produces: `b3_remote_size(trade_date: date, feed: FeedType, timeout: int = 30) -> int | None` — `None` means "unknown".

- [ ] **Step 1: Write the failing tests** (class `TestRemoteSize`, `requests_mock.head(url, …)` with `url = feed.config.url_template.format(date=f"{d:%Y-%m-%d}")`)

| Test | Response | Expected |
|---|---|---|
| `test_size_parsed` | 200, `attachment; size=39141132; filename=22-12-2026_NEGOCIOSAVISTA_RV.zip` (RV, 2026-12-22) | `39141132` |
| `test_deriv_filename` | 200, `…; filename=22-12-2026_NEGOCIOSAVISTA_DRV.zip` (DERIV) | the size |
| `test_wrong_date_filename` | filename for 21-12-2026 | `None` |
| `test_our_rv_zip_name_rejected` | `filename=20261222_NEGOCIOSAVISTA.zip` | `None` |
| `test_no_size` / `test_two_sizes` / `test_zero_size` / `test_non_integer_size` | as named | `None` |
| `test_http_504` / `test_redirect_302` | status only | `None` |
| `test_timeout` | `exc=requests.exceptions.Timeout` | `None` |
| `test_no_redirect_followed` | 302 with `Location:` a second registered URL | the second URL is never requested |

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/pytest -q tests/tick_by_tick/test_downloader.py -k RemoteSize`
Expected: FAIL — `ImportError: cannot import name 'b3_remote_size'`.

- [ ] **Step 3: Implement** with `requests.head(url, timeout=timeout, allow_redirects=False)`; parse `content-disposition` by splitting on `;`, stripping, collecting `size=` and `filename=` parts; require exactly one of each; `size` must match `^[1-9][0-9]*$`. Catch `requests.RequestException` → `None`. Log at INFO why it's unknown.

- [ ] **Step 4: Run them to see them pass**

Run: `.venv/bin/pytest -q tests/tick_by_tick/test_downloader.py`
Expected: PASS.

---

### Task 3: Archive primitives in `recheck.py`

**Files:**
- Create: `src/b3_data_collector/tick_by_tick/recheck.py`
- Test: `tests/tick_by_tick/test_recheck.py` (fixture `archive`: a `FolderClient` on `tmp_path / "archive"` plus `monkeypatch` of `common.settings` with `B3_STORAGE_DIR`, as `tests/test_folder_backend.py::archive` does)

**Interfaces:**
- Produces (all take `client` = the result of `build_s3_client()` and `bucket = settings.AWS_S3_BUCKET_B3`):
  - `zip_key(feed, d) -> str` (calls `_downloader._build_s3_key_zip`), `ticks_key(feed, d) -> str` (calls `_partitioner._build_s3_key_ticks`), `pending_prefix(feed, d) -> str`, `verified_key(feed, d) -> str`, `superseded_key(ts: str, key: str) -> str`.
  - `object_sha256(client, bucket, key) -> str` — streams `get_object(...)["Body"]` in 1 MiB chunks.
  - `object_stat(client, bucket, key) -> tuple[int, str] | None` — `(ContentLength, LastModified.isoformat())`, `None` if missing.
  - `put_verified(client, bucket, key, local: Path, *, must_not_exist: bool) -> str` — refuses an existing key when `must_not_exist` (raises `RecheckError`); `upload_file`; re-hashes the object; raises `RecheckError` on mismatch; returns the sha.
  - `class RecheckError(Exception)`.
  - `RECHECK_WORK: Final[Path] = DATA_DIR / "recheck_work"` (`paths.DATA_DIR`), defined here so the autouse `recheck_work` fixture works from Task 3 on.
  - `read_marker(client, bucket, feed, d) -> dict | None`, `write_marker(client, bucket, feed, d, zip_sha, ticks_sha) -> None` (stores both shas and both `object_stat` values as `{"zip": {"sha256", "size", "last_modified"}, "ticks": {…}}`; JSON via `put_object`). `marker_matches(marker, zip_stat, ticks_stat) -> bool` compares `size` and `last_modified` strings, so JSON's list/tuple difference never matters.

- [ ] **Step 1: Write the failing tests** — `test_keys` (exact strings, e.g. `pending_prefix(FeedType.RV, date(2026,12,22)) == "recheck/pending/rv/2026-12-22/"`, `superseded_key("20261224T163007", "b3/x.zip") == "superseded/20261224T163007/b3/x.zip"`), `test_object_sha256_matches_hashlib`, `test_put_verified_refuses_existing`, `test_put_verified_detects_corruption` (monkeypatch `upload_file` to write other bytes → `RecheckError`), `test_marker_round_trip`, `test_marker_matches_after_json_round_trip`, `test_object_stat_missing_is_none`, `test_put_verified_raises_on_upload_error` (`upload_file` raises `ClientError` → `RecheckError`, nothing written after).

- [ ] **Step 2: Run them to see them fail**

Run: `.venv/bin/pytest -q tests/tick_by_tick/test_recheck.py`
Expected: FAIL — `ModuleNotFoundError: … recheck`.

- [ ] **Step 3: Implement** the functions above.

- [ ] **Step 4: Run them to see them pass** (same command). Expected: PASS.

---

### Task 4: Baseline verification

**Files:** Modify `recheck.py`; modify `tests/conftest.py` (`write_tick_zip` gains `compresslevel: int | None = None`; when given, the ZIP is opened with `compression=zipfile.ZIP_DEFLATED, compresslevel=compresslevel`, otherwise unchanged); test `tests/tick_by_tick/test_recheck.py`.

**Interfaces:**
- Consumes: Task 3 primitives; `TicksProvenance.from_schema` (`_contract.py`).
- Produces: `@dataclass(frozen=True) class Pair: zip_sha: str; ticks_sha: str; rows: int; zip_local: Path; ticks_local: Path` and `verify_pair(client, bucket, feed, d, workdir: Path) -> Pair` — downloads both canonical objects into `workdir`, hashes them, reads the ticks footer; raises `RecheckError(<message naming both shas and row counts>)` unless: footer `feed` = `feed.name`, `trade_date` = `str(d)`, `source_txt_name` equals the member resolved by `_extractor._find_txt_name(zipfile, cfg.txt_prefix_template.format(date=d), cfg.label, zip_name)` in the archived ZIP, `source_zip_sha256` = actual ZIP sha, `row_count` = `source_txt_row_count` = `ParquetFile.metadata.num_rows` > 0.

- [ ] **Step 1: Write the failing tests.** Build real pairs from synthetic ZIPs (`write_tick_zip` with `tick_line(reference_date=str(d), trade_date=str(d))` lines) then `run_pipeline(d, feed, upload_to_s3=True)` against the `archive` fixture with `patched_paths`. Tests: `test_verify_pair_ok` (returns rows = the number of lines written), `test_verify_pair_wrong_zip_sha` (overwrite the canonical ZIP with another synthetic ZIP for the same date), `test_verify_pair_wrong_date`, `test_verify_pair_counts_disagree` (rewrite the ticks with patched footer metadata), `test_verify_pair_wrong_feed`, `test_verify_pair_wrong_member` (footer names another TXT), `test_verify_pair_zero_rows`, `test_verify_pair_physical_rows_mismatch`, `test_verify_pair_message_names_shas_and_rows` (both shas and both row counts appear in `str(exc)`). Pairs are built from synthetic ZIPs: `write_tick_zip` into `patched_paths`, then `run_pipeline(d, feed, upload_to_s3=True)` against the `archive` fixture.

- [ ] **Step 2: Run to fail.** `.venv/bin/pytest -q tests/tick_by_tick/test_recheck.py -k verify_pair` → FAIL (`AttributeError: verify_pair`).
- [ ] **Step 3: Implement** `Pair` and `verify_pair`.
- [ ] **Step 4: Run to pass** (same command). Expected: PASS.

---

### Task 5: Candidate build in an isolated work folder

**Files:** Modify `recheck.py`; test `tests/tick_by_tick/test_recheck.py`.

**Interfaces:**
- Consumes: `run_pipeline` (`pipeline.py`), `PATHS_B3`, `FeedConfig.paths_key_*`.
- Produces: `isolated_paths(feed, workdir: Path)` context manager — sets the feed's three `PATHS_B3` entries to `workdir/"downloads"`, `workdir/"raw"`, `workdir/"ticks"` (created), restores the previous values in `finally`. `build_candidate(feed, d, workdir) -> Pair` — inside `isolated_paths`, `run_pipeline(d, feed, upload_to_s3=False, overwrite=True)`; requires the single `DateResult.succeeded`; checks the ZIP's TXT member name starts with the expected prefix (`_extractor._find_txt_name`); hashes the ZIP and ticks; reads the footer and applies the same checks as `verify_pair`; else `RecheckError`.

- [ ] **Step 1: Write the failing tests:** `test_isolated_paths_restores_on_error` (raise inside, assert `PATHS_B3` equals the before-snapshot), `test_build_candidate_ignores_stale_cache` (put a different ZIP in the normal `rv_downloads` cache via `patched_paths`; mock the B3 GET with the fuller fixture; assert `requests_mock.call_count == 1`, the result's `zip_sha` = the GET bytes' sha, and the cached file is byte-identical afterwards), `test_build_candidate_writes_nothing_to_archive` (archive file listing unchanged), `test_build_candidate_conversion_failure` (a ZIP whose rows fail conversion → `RecheckError`; `PATHS_B3` restored). `build_candidate` does not clean the work folder; `run_recheck` does (Task 7).

- [ ] **Step 2: Run to fail.** `.venv/bin/pytest -q tests/tick_by_tick/test_recheck.py -k "isolated or candidate"` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run to pass.** Expected: PASS.

---

### Task 6: Staging, intent and Phase 1 roll-forward

**Files:** Modify `recheck.py`; test `tests/tick_by_tick/test_recheck.py`.

**Interfaces:**
- Consumes: Tasks 3–5.
- Produces:
  - `stage(client, bucket, feed, d, old: Pair, new: Pair, ts: str) -> None` — `put_verified(..., must_not_exist=True)` in this order: backup ZIP, backup ticks (to `superseded_key(ts, …)`, from `old.*_local`), `candidate.zip`, `candidate.parquet`; then `intent.json` via `put_object` (fields: `ts`, `feed`, `date`, `zip_key`, `ticks_key`, `backup_zip_key`, `backup_ticks_key`, `old_zip_sha`, `old_ticks_sha`, `new_zip_sha`, `new_ticks_sha`, `old_rows`, `new_rows`), verified by reading it back.
  - `finish_pending(client, bucket, feed, d, workdir) -> Literal["finished", "cleaned"]` — the spec's Phase 1 (preflight classify old/candidate/foreign; cleanup-only branch; required candidates + backups checked; ticks then ZIP; verify; write marker; delete pending files with `intent.json` last). No `intent.json` → delete the folder's files, return `"cleaned"`. Raises `RecheckError` for every fail-the-date case.
  - `list_pending(client, bucket) -> list[tuple[FeedType, date]]` — paginates exactly `Prefix="recheck/pending/"`; a key that doesn't parse as `recheck/pending/<rv|deriv>/<YYYY-MM-DD>/<name>` with `<name>` one of `candidate.zip`, `candidate.parquet`, `intent.json` is logged and ignored (never deleted, never makes a date pending).
  - `load_intent(client, bucket, feed, d) -> dict | None` — reads and validates `intent.json`: `feed` and `date` must equal the pending folder's parsed identity (the arguments), `ts` must match `^\d{8}T\d{6}$`, and `zip_key`, `ticks_key`, `backup_zip_key`, `backup_ticks_key` must equal the keys recomputed from the arguments and `ts`; all shas 64 lowercase hex, rows positive ints. `RecheckError` on any mismatch, before any other object is read.

- [ ] **Step 1: Write the failing tests.** Helper `crash_after(n)` wraps the client's `upload_file`/`put_object`/`delete_object` so the n-th write completes and then raises `_Crash(BaseException)` (a test-only class, so no `except Exception` in the code under test can swallow it). Tests:
  - `test_stage_then_finish_replaces_pair` — canonical = candidate shas; backups = old shas; marker written; pending folder empty.
  - `test_crash_after_each_write_is_finished` — parametrize n over every write of `stage` + publish; after the crash, a fresh `finish_pending` run with B3 HTTP disabled (`requests_mock` with no routes, `real_http=False`) and `d` 40 days old ends with the new pair, or (crash before intent) with the old pair untouched and the pending folder deleted.
  - `test_crash_after_zip_publish_before_marker` and `test_marker_write_failed` — both canonical = candidate: the cleanup-only branch writes the marker first (if missing or stale), then deletes the pending files, `intent.json` last. Next run ends with the marker present and the pending folder empty. *(Plan ruling: the spec's cleanup-only branch says only "cleanup"; writing the marker there first is needed so a crash between the ZIP write and the marker can't leave the date without a marker for a run.)*
  - `test_crash_during_cleanup` — candidates deleted, `intent.json` left → `"finished"`, folder empty.
  - `test_foreign_canonical_zip_fails` (old ticks + foreign ZIP) — `RecheckError`, no object changed (compare a sha snapshot of the whole archive).
  - `test_missing_candidate_fails`, `test_corrupt_backup_fails` — `RecheckError`, nothing changed.
  - `test_crash_after_each_cleanup_delete` — parametrize over each pending file's delete.
  - `test_foreign_canonical_ticks_fails` (old ZIP + foreign ticks), and foreign ZIP with candidate ticks.
  - `test_corrupt_candidate_fails`, `test_missing_backup_fails`.
  - `test_partial_publish_ticks_done_parquet_missing` — canonical ticks = candidate, `candidate.parquet` gone, `candidate.zip` and backups valid → `"finished"`: ZIP published, marker written, pending empty.
  - `test_partial_publish_missing_candidate_zip` — ticks already candidate, `candidate.zip` deleted from pending → `RecheckError`, nothing changed.
  - `test_tampered_intent_rejected` — parametrize: `zip_key` → a `b3/trade_information_consolidated/…` key, another feed's key, another date's key; `feed`+`date`+all keys consistently changed to another feed/date (folder identity differs); malformed `ts`; a backup key with another `ts` → `RecheckError`, and the client wrapper records no `get_object`/`download_file`/`head_object` on any key except `intent.json`.
  - `test_write_error_stops_date` — parametrize the failing write and its mode (raises `ClientError`; the call writes the correct bytes and then reports failure — `upload_file` returns a non-`None` value, `put_object` returns `{"ResponseMetadata": {"HTTPStatusCode": 500}}`; read-back sha differs): canonical ticks publish → no ZIP write; `intent.json` write → no canonical write; marker `put_object` → pending files kept. Assert no mutation for that date after the failing call.
  - `test_root_missing_keeps_pending` — remove the archive root dir mid-way (monkeypatch `get_object` to raise the root-missing error) → `RecheckError`, pending files still there once the root is back.

- [ ] **Step 2: Run to fail.** `.venv/bin/pytest -q tests/tick_by_tick/test_recheck.py -k "stage or finish or crash or pending or foreign or missing or corrupt or root or tampered or write_error or partial or marker_write"` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run to pass.** Expected: PASS.

---

### Task 7: Phase 2 orchestration and summary

**Files:** Modify `recheck.py`; test `tests/tick_by_tick/test_recheck.py`.

**Interfaces:**
- Consumes: Tasks 2–6; `business_days_in_range` (`common.py`).
- Produces: `@dataclass class RecheckResult` with list fields `finished, checked, unchanged, unknown, replaced, refused, failed` (each `list[tuple[str, date]]` of feed name and date), `summary_line() -> str` exactly `recheck: pending finished P, checked N, unchanged U, unknown K, replaced R (…), refused F (…), failed E (…)` (the parentheses list `rv 2026-12-16` style items, empty `()` when none), and `exit_failures() -> int = len(refused) + len(failed)`.
  `run_recheck(today: date, days: int = RECHECK_DAYS) -> RecheckResult` — empties `RECHECK_WORK`; takes the pending set once from `list_pending` and runs Phase 1 over it (`"finished"` → `finished`; `"cleaned"` → logged only); every date in that initial set is skipped by Phase 2 for the whole run; then for each feed and each weekday in `(today - timedelta(days=days), today - timedelta(days=1))`: skip if ZIP or ticks missing or the date was in the initial pending set; `checked` counts every date that reaches the marker check; marker check first (archive only, before any HEAD), and when it calls for a baseline, `verify_pair` runs before the HEAD (fail → `failed`, nothing written); `b3_remote_size`; size equal + marker ok → `unchanged`; unknown + marker ok → `unknown`; baseline just verified and size equal or unknown → write the marker, then `unchanged`/`unknown`; size differs → `verify_pair`, `build_candidate`, rows guard (`refused`), `stage`, `finish_pending` → `replaced`. Every `RecheckError` or unexpected exception for a date → `failed` (logged with the exception) and the next date continues. Empties `RECHECK_WORK` at the end. `RECHECK_DAYS = 27`.

- [ ] **Step 1: Write the failing tests** (B3 HEAD/GET via `requests_mock`, real pairs as in Task 4):
  - `test_same_size_no_get` — `unchanged`; no GET in `requests_mock.request_history`.
  - `test_bigger_more_rows_replaced`, `test_equal_rows_replaced`.
  - `test_smaller_bytes_more_rows_replaced` — archived ZIP written with `compresslevel=0`, candidate with `compresslevel=9` and more rows; assert the candidate's bytes are fewer.
  - `test_fewer_rows_refused` — archive sha snapshot unchanged; `exit_failures() == 1`.
  - `test_unknown_head_marker_ok` — `unknown`, `exit_failures() == 0`.
  - `test_marker_changed_mismatch_head_504_fails` — replace canonical ticks with ticks built from another ZIP; HEAD 504 → `failed`, nothing written.
  - `test_replacement_then_overwrite_run_detected` — after a replacement, `run_pipeline(d, feed, overwrite=True, upload_to_s3=True)` with the stale ZIP in the cache; next `run_recheck` with HEAD = B3's size → `failed`.
  - `test_pending_date_not_rechecked_in_phase2` — also when Phase 1 cleaned it.
  - `test_restart_finishes_pending_outside_window_without_b3` — a staged intent for a date 40 days back; `run_recheck` with no B3 routes → `finished`, new pair canonical.
  - `test_missing_marker_mismatch_head_504_fails`; `test_zip_rewritten_detected`; `test_ticks_rewritten_detected`; `test_missing_artifact_fallback_detected` (delete the canonical ZIP, run the normal pipeline with a stale cache so it re-uploads it, then `run_recheck` → `failed`).
  - `test_missing_marker_valid_baseline_unchanged` and `…_unknown` — marker written, outcome `unchanged` / `unknown`.
  - `test_changed_marker_valid_baseline_unchanged` and `…_unknown` — `LastModified` touched on a valid pair; marker refreshed; outcome `unchanged` / `unknown`.
  - `test_matching_marker_no_baseline_download` — no `get_object`/`download_file` on the canonical ZIP/ticks.
  - Failing-baseline tests assert `requests_mock` saw no HEAD.
  - `test_refusal_with_missing_marker_writes_nothing`; `test_candidate_failure_with_missing_marker_writes_nothing`.
  - `test_missing_zip_skipped`, `test_missing_ticks_skipped`.
  - `test_work_folder_emptied` — after success, after a refusal, and after a candidate conversion failure.
  - `test_window_27_weekdays` — seed a pair for every weekday in the range; the dates HEADed are exactly `business_days_in_range(today-27, today-1)`.
  - `test_only_allowed_keys_touched` — wrap the client to record every `Key`/`Prefix`; all start with `b3/bdi/tick_by_tick_`, `b3/tick_by_tick/`, `superseded/` or `recheck/`, and every listing `Prefix` is exactly `recheck/pending/`; none contains `trade_information_consolidated`.
  - `test_summary_line_format` — exact string for one replaced and one refused date.
  - **S3 (moto):** `TestS3Backend` with `mock_aws()` and the existing fake-settings pattern (`tests/tick_by_tick/test_partitioner.py`): marker round trip, `list_pending`, stage → `finish_pending`, crash after the ticks publish then `run_recheck` finishes it, cleanup.

- [ ] **Step 2: Run to fail.** `.venv/bin/pytest -q tests/tick_by_tick/test_recheck.py` → FAIL on the new tests.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run to pass.** Expected: PASS.

---

### Task 8: Daily runner integration

**Files:** Modify `src/b3_data_collector/tick_by_tick/run_daily.py`; test `tests/test_run_daily_lookback.py`.

**Interfaces:**
- Consumes: `run_recheck`, `RecheckResult`.
- Produces: in `main()`, after the two `run_pipeline` calls and before `prune_local_files`: when `archive_reachable()` was true, `recheck = run_recheck(today)`, log `recheck.summary_line()`; exit 1 if pipeline failures or `recheck.exit_failures()`. Archive unreachable: no recheck call.

- [ ] **Step 1: Write the failing tests.** In the `ticks_runner` fixture add `monkeypatch.setattr(ticks_daily, "run_recheck", lambda today: RecheckResult())` so existing tests don't touch an archive. New tests: `test_recheck_failure_exits_1` (pipeline OK, recheck with one refused → exit 1), `test_recheck_ok_exits_0`, `test_unreachable_skips_recheck` (`archive_reachable` False → `run_recheck` not called), `test_lookback_still_21` (existing assertion kept).
- [ ] **Step 2: Run to fail.** `.venv/bin/pytest -q tests/test_run_daily_lookback.py` → FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run to pass.** Expected: PASS.

---

### Task 9: Docs

**Files:**
- Modify: `docs/tick_by_tick_parquet_contract.md` (the paragraph from the spec's "Docs" section).
- Create: `docs/tick_recheck_runbook.md` (the spec's "Runbook: a pair that fails closed", verbatim steps, plus where markers/pending/superseded live).
- Modify: `docs/known_data_issues.md` — add a new entry "B3 republishes tick ZIPs" (the 16 files replaced on 2026-12-24, old copies under `superseded-20261224/`, rows old→new from the manifest). Do not claim the 11-26 12:04–12:11 minute gap is gone: say it hasn't been re-checked minute by minute.
- The runbook doc also lists the spec's "Known limits" verbatim.
- Modify: `README.md:83` — "The raw ZIP is archived immutably as-is" becomes: archived as-is, and replaced only by B3's later, fuller file (old copy kept under `superseded/`; see the runbook). Plus one paragraph in the daily-run section: what the recheck does, the exit-1 cases, link to the runbook.

- [ ] **Step 1:** Write the doc changes.
- [ ] **Step 2:** Run the full suite: `.venv/bin/pytest -q`. Expected: all pass (docs-only task; checks nothing regressed).

---

### Task 10: Codex review, then commit

- [ ] **Step 1:** Run the full suite and keep the tail: `.venv/bin/pytest -q > <workspace>/suite.txt 2>&1; tail -3 <workspace>/suite.txt`. Expected: all pass.
- [ ] **Step 2:** Codex review of all intended changes — the brief lists every tracked diff (`git diff --stat`) and every untracked file (`git status --porcelain -uall`), and tells Codex to read the new files in full — of the uncommitted diff against the spec and this plan (`codex exec -C ~/b3-data-collector -s read-only -c model_reasoning_effort=high -o <verdict.md> - < <brief.md>`), brief listing the Review Focus items and the ledger's rulings. Fix every BLOCKER/HIGH with a failing test first; re-run the suite; re-review until `VERDICT: APPROVE`.
- [ ] **Step 3:** Commit on branch `tick-republish-recheck`:

```bash
git add src/b3_data_collector/_folder_client.py src/b3_data_collector/tick_by_tick/_downloader.py \
  src/b3_data_collector/tick_by_tick/recheck.py src/b3_data_collector/tick_by_tick/run_daily.py \
  tests/test_folder_client.py tests/tick_by_tick/test_downloader.py tests/tick_by_tick/test_recheck.py \
  tests/test_run_daily_lookback.py tests/conftest.py docs/ README.md
git status --porcelain -uall   # must show nothing left unstaged from the approved change
git commit -m "feat(ticks): recheck archived days against B3 republishes"
```

- [ ] **Step 4:** Report to Felipe: tests, Codex verdict, the push he runs, and the Dell7K deploy steps (same as 0.5.0: pull as b3collect, run the suite there).
