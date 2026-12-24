# Tick republish re-check: design

Date: 2026-12-24. Status: approved by Felipe 2026-12-24 (Codex APPROVE, round 5).

## Why

B3 sometimes republishes a day's tick ZIP after we archive it, at any age within the
28 days it serves. Today the daily run skips any date whose ZIP and ticks are already
in the archive, so a partial first copy stays in the archive for good.

A HEAD audit on 2026-12-24 compared each archived ZIP with B3's current file. 8 of the
24 dates still served had a smaller first copy, and every one had fewer rows:

| Date | Derivatives rows, ours → B3 | Equities rows, ours → B3 |
|---|---|---|
| 2026-12-16 | 1,285,080 → 7,589,536 | 250,333 → 4,054,346 |
| 2026-12-09 | 5,141,492 → 7,375,731 | 1,598,165 → 4,293,505 |
| 2026-12-11 | 4,982,360 → 6,002,047 | 2,081,652 → 3,535,220 |
| 2026-12-08 | 6,448,593 → 7,953,257 | 3,455,488 → 4,035,435 |
| 2026-11-26 | +321,275 | +178,185 |
| 2026-12-17, 12-18, 12-10 | +1,082, +816, +2,929 | +201,172, +752,513, +50 |

- **Age doesn't protect a file.** 2026-11-26 was first downloaded a week late, in the
  12-03 backfill, and still grew.
- **Byte size doesn't show fullness.** The derivatives ZIPs for 12-17 and 12-18 got
  smaller in bytes and gained rows (B3 compressed them again).
- **The gap alert can't see this.** It passed 12-08 and 12-09 while they were missing
  0.6 to 2.7 M rows.
- **Fixed by hand once.** On 2026-12-24 a one-off script replaced the 16 files from fuller
  copies saved that day (the last day B3 served 11-26). The old copies are in
  `archive/superseded-20261224/`, with a manifest. This design makes the collector do it by itself.

## Goals

- **Converge on B3's file:** the archive ends up with B3's latest version of every day,
  without manual work.
- **Never lose rows:** a new file is accepted only if it has at least as many rows as
  the archived one.
- **Never delete:** the copy being replaced is kept under a new name.
- **Cover B3's whole window**, not only the last 3 weeks.
- **Make it visible:** each run reports what was re-checked, replaced or refused.

## Non-goals

- **`trade_information_consolidated/`:** b3lab's #142 froze those files by path and
  sha256. This change must never touch, download over or open them. If they turn out
  to be republished too, that goes to b3lab-win-research first.
- **BDI reports.**
- **Days older than B3's window:** they can no longer be compared.

## Approaches

1. **Minimum-size threshold.** Treat a ZIP below N bytes as failed. *Rejected:* it
   catches only the near-empty files (12-23 equities, 12-16 equities). The 12-16
   derivatives file was 8.6 MB and the 12-09 equities file 16.8 MB, both badly partial.
2. **Re-check B3's size on every run (chosen).** For each archived date in the window,
   one HEAD request gives B3's current size (`content-disposition: …; size=N`). If it
   differs from the archived ZIP, download the new file, compare row counts, and
   replace it only if the rows don't drop. It's cheap (about 40 HEAD requests per run)
   and catches every case above. *Chosen,* in the shape of the 2026-12-24 one-off script
   (Codex APPROVE, run with 16/16 verified): build the new pair off to the side, keep the
   old pair, then overwrite. Codex's round 1 rejected moving the originals and re-running
   the stages; round 2 showed that two separate writes (ticks, then ZIP) can be left half
   done, so publication now goes through a durable pending record that any later run
   finishes, without needing B3 (Felipe chose full automation over "detect and save" on
   2026-12-24).
3. **Archive a day only once B3's size has held for a few days** (b3lab's suggestion).
   With approach 2 this comes for free: a day that's still changing is simply fetched
   again on the next run. This design adds no separate "settled" state, only a log line
   for days that changed in the run.

## Design

**Where it runs.** A new module `tick_by_tick/recheck.py`, called by `tick_by_tick/run_daily.py`
after the normal pipeline run and only when the archive is reachable. `_run_single_date`
and its Stage 0 don't change, so manual runs, `--overwrite` runs and the archive backfill
behave as today. One systemd unit (`b3-collector-ticks`) writes these keys; that is an
invariant, not something the code locks.

**Window.** A new `RECHECK_DAYS = 27` (weekdays, ending yesterday). B3 serves 28 days back;
27 keeps a day of margin. `LOOKBACK_DAYS = 21` (fetching *missing* dates) and the BDI window
don't change. *My call:* a separate constant, so the missing-day behaviour and its tests stay.

**Archive layout added** (both under the archive root, beside `b3/`):
- `superseded/<YYYYMMDDTHHMMSS>/<original key>`: kept copies of replaced pairs, as on 2026-12-24.
- `recheck/pending/<feed>/<YYYY-MM-DD>/`: `candidate.zip`, `candidate.parquet` and
  `intent.json` for a replacement in progress. `intent.json` is written last; its presence
  means "validated and ready to publish".

**Local work folder.** The candidate is built in `data/recheck_work/`, which the step empties
at its start and end. During the build the step temporarily points the tick entries of
`PATHS_B3` at that folder (the same mechanism the tests use), so the normal 28-day cache is
never read, renamed or overwritten, and a crash leaves nothing the daily pipeline could reuse.

**Phase 1 — finish pending replacements (every run, first).** For each
`recheck/pending/<feed>/<date>/`:
- No `intent.json`: an earlier run stopped before it was ready. Delete that folder's files.
- With `intent.json`: roll forward, whatever B3 says and however old the date is.
  1. **Preflight, before any write.** Hash both canonical objects and classify each as
     *old*, *candidate* or *foreign* (neither). Any foreign object: the date fails and
     nothing is written.
  2. **Both canonical = candidate:** only cleanup is left (a crash hit it). Delete whatever
     pending files remain, `intent.json` last. Missing candidate files are fine here.
  3. **Otherwise** every candidate file still needed must exist and match the intent's sha,
     and both backups must exist with the old sha. A missing or wrong-hash candidate, or a
     missing or wrong-hash backup, fails the date with nothing written (backups were
     verified before `intent.json` existed, so a bad one means outside interference; an
     existing backup is never overwritten).
  4. Write the canonical ticks if it is still old, verify it; then the canonical ZIP if it
     is still old, verify it. Then cleanup as in 2.

**Verified markers.** After a date's pair has been checked (step 3 below) or published, the
step writes `recheck/verified/<feed>/<YYYY-MM-DD>.json`: the ZIP's and the ticks' sha256,
`ContentLength` and `LastModified`. Every later run compares the two objects'
`ContentLength` and `LastModified` (one `head_object` each, cheap) with the marker. Any
difference, or no marker, means the pair changed outside the recheck (for example a manual
`--overwrite` run, or the missing-artifact fallback rebuilding ticks from a stale local
cache) and the date gets the full baseline check of step 3 even when B3's size is
unchanged. This marker check comes first, before the HEAD, and needs only the archive, so
it runs even when B3 is down. A pair that fails it is never "fixed" automatically: it fails
closed (exit 1, nothing written), and the log names both objects' sha256 and row counts.
Recovery follows the runbook below. *My call:* the
mismatched-pair cases come from crashes or manual runs, which are rare; guessing which
half is right would risk the rows the guard protects.

**Phase 2 — recheck, per date and feed, only when both the ZIP and the ticks are archived and
no pending folder exists for it:**
1. **Marker check** (above), archive only. If it requires a baseline check, do step 3 now,
   whatever B3 answers; a failing baseline fails the date even if the HEAD is unknown.
   Then **HEAD** the B3 URL (30 s timeout, redirects not followed). Accept only a 200 whose
   `content-disposition` has exactly one positive integer `size=` and the expected
   `filename=` (`DD-MM-YYYY_NEGOCIOSAVISTA_RV.zip` or `…_DRV.zip`, as B3 sends today).
   Anything else: "unknown", logged, skipped, not a failure (B3's 504s are common).
2. **Size equal** to the archived ZIP's `ContentLength` and the verified marker matches:
   skip. Size equal but the marker is missing or differs: run step 3 only, then write the
   marker (or fail closed).
3. **Check the baseline.** Download the archived ZIP and ticks to the work folder, hash
   both, and read the ticks footer. It must name this feed, date and B3 TXT name, have
   `source_zip_sha256` = the archived ZIP's actual sha, and `row_count` =
   `source_txt_row_count` = the Parquet's physical row count > 0. Any mismatch: the date
   counts as failed and nothing is written (fail closed; a human looks).
4. **Build the candidate** in the work folder: download (a real GET), extract, partition,
   with `overwrite=True` and `upload_to_s3=False`. That runs every conversion check, not
   just a line count.
5. **Validate the candidate:** the TXT member is the expected one for the date and feed;
   the ticks footer has `source_zip_sha256` = the candidate ZIP's sha and consistent
   positive counts.
6. **Compare rows** (candidate vs baseline `source_txt_row_count`):
   - **Fewer:** refused. Nothing is written; the date counts as failed (exit 1, Felipe's decision).
   - **Equal or more:** go on.
7. **Stage durably:** write the two backups to `superseded/<ts>/…`, then `candidate.zip`
   and `candidate.parquet` to the pending folder. Re-hash every one of those four by
   streaming it back. Then write `intent.json` (feed, date, the two canonical keys, the
   two backup keys, old and candidate sha256 for ZIP and ticks, rows old and new).
   A crash before `intent.json` leaves only unused copies: Phase 1 deletes the pending
   ones; backups already written stay in `superseded/` (harmless copies of old data).
8. **Publish** with exactly the Phase 1 roll-forward code. A crash at any point after
   step 7 is finished by the next run's Phase 1, without B3.

**Writes.** Every archive write goes through the boto3-style client and must report
success; it is then verified by re-hashing what was written. A write that raises or
returns a failure stops that date. Because each write is verified afterwards, a write that
committed but reported an error is simply found done by the next Phase 1. Canonical keys are
overwritten by calling the client's `upload_file`/`put_object` directly (which always
overwrite), never through the `upload_file_to_s3` helper, whose default skips existing keys. The ZIP is never written before the ticks write was verified.
Backups and pending files are only written when their key doesn't exist yet (single-writer
invariant).

**Durability boundary.** The guarantee covers an interrupted collector process (kill, crash,
reboot of the Dell7K, NAS unmount) with the archive's storage intact: a write that returned
and was verified by read-back is treated as done. The plan also makes `FolderClient._write`
fsync the containing directory after `os.replace`, so the rename itself is durable. Losing
writes inside the NAS's own storage (power loss on the TrueNAS) is outside this design; the
daily ZFS snapshots cover that.

**Storage calls needed.** `head_object` must return `ContentLength` and `LastModified`:
`FolderClient` returns `{}` today and a test pins that; the plan changes both. `FolderClient` also gets
`delete_object` (for the pending folder). Reads use `get_object`/`download_file`, writes
`put_object`/`upload_file`, all already in `FolderClient`. S3 uses the same calls.

**Only these keys.** Keys come from the tick key builders (`b3/bdi/tick_by_tick_{rv,deriv}/…`,
`b3/tick_by_tick/{rv,deriv}/ticks/…`), `superseded/…` copies of them, `recheck/pending/…` and `recheck/verified/…`.
The step lists only `recheck/pending/` and never reads, opens or writes anything else, in
particular never `b3/trade_information_consolidated/`; a test pins that.

**Summary and exit.** `recheck: pending finished P, checked N, unchanged U, unknown K,
replaced R (dates), refused F (dates), failed E (dates)`. Any refused or failed date makes
the run exit 1.

**Docs.** `docs/tick_by_tick_parquet_contract.md` calls the archived ZIP immutable. It gets
a paragraph: B3's later, fuller file can replace it; the replaced pair is kept under
`superseded/`; the ticks footer always names the ZIP it was built from.

**Known limits (documented, not handled):**
- A republish with the same byte size isn't seen.
- A date that keeps returning "unknown" ages out of the window unchecked.
- Day 28 isn't checked (one day of margin).
- The gap alert is unchanged: it checks that ticks exist, not that they're complete.
  Canonical keys are never missing during a replacement, so it can't false-alarm.
- `--overwrite` runs that upload, and the missing-artifact fallback, can still pair a ZIP
  with ticks from another file. They aren't changed; the verified markers detect the next
  run and fail closed. Prefer the archive backfill for rebuilding ticks.
- `superseded/` has no retention: each replacement keeps one old pair (a few GB a month at
  worst). Felipe's decision: keep everything.
- Orphan backups from a crash before `intent.json` stay in `superseded/`.

**Unchanged:** extract, partition, the ticks contract (apart from the paragraph above),
local retention, the gap alert, `_run_single_date`, and the BDI and TIC pipelines.

## Runbook: a pair that fails closed

The recheck never guesses. A human:
1. Copies both canonical objects to `superseded/<YYYYMMDDTHHMMSS>-manual/…` first, so nothing is lost.
2. Finds the authoritative ZIP: the one with the most data rows among the canonical ZIP,
   the ZIPs under `superseded/` for that date, and the ticks footers' `source_zip_sha256` /
   `source_txt_row_count` (a footer can name a fuller ZIP that only survives under `superseded/`).
3. Puts that ZIP at the canonical key if it isn't there, then rebuilds the ticks for that
   one date with the archive backfill's `--force`.
4. Deletes the date's verified marker. The next run re-checks it.
Do not run the backfill before steps 1–2: it rebuilds from whatever ZIP is canonical and
overwrites the ticks without comparing rows. The doc for this goes next to the contract doc.

## Tests (pytest, requests_mock, tmp_path; folder backend, plus moto for S3 where the repo already uses it)

The plan expands this into the full matrix. At least:
- Same size: skipped, no GET. HEAD 504 / no `size=` / two `size=` / wrong `filename=`: unknown,
  exit 0, when the marker matches.
- Changed or missing marker with a mismatched pair and HEAD 504: fails closed, exit 1.
- Bigger size, more rows: replaced; backups have the old sha; canonical pair = candidate.
- Smaller size, more rows (re-compressed): replaced. Equal rows: replaced. Fewer rows: refused,
  archive byte-identical, exit 1.
- A stale partial ZIP in the normal local cache: not read, not touched; a real GET happens.
- Baseline footer mismatch (wrong ZIP sha, wrong date or feed, counts disagree): failed, nothing written.
- Candidate fails conversion: nothing written, work folder emptied, date failed.
- Crash injected after each write of steps 7–8 (backups, candidate files, intent, ticks, ZIP):
  the next run's Phase 1 finishes it with B3 unreachable and with the date past day 27;
  a pending folder without `intent.json` is deleted.
- A canonical object with neither old nor candidate sha (incl. foreign ZIP with old ticks):
  that date fails, nothing written.
- Crash after deleting each candidate file during cleanup: the next Phase 1 finishes cleanup.
- Missing or corrupt candidate / backup with intent present: date fails, nothing written.
- Verified marker: an outside rewrite of either object (stale-cache fallback; replacement
  followed by `run_pipeline(overwrite=True, upload_to_s3=True)`) is caught on the next run
  with B3's size unchanged, and fails closed.
- `FolderClient._write` fsyncs the directory.
- A write that raises / reports failure: no later write for that date.
- `head_object` returns `ContentLength`; `delete_object` works on the folder backend.
- No key outside the tick keys, `superseded/` and `recheck/` is listed or touched.
- Runner: the existing look-back tests stub the recheck; new tests cover combined exit codes,
  the unreachable-archive case, 27-day window, `LOOKBACK_DAYS` still 21.

## Rollout

TDD, then Codex approval of the diff before commit, then Felipe pushes, then the Dell7K
deploy with sudo (as for 0.5.0). The first run after deploy re-checks all 27 days,
including 2026-12-23 equities (3,759 rows today).

## Decisions (Felipe, 2026-12-24)

1. Window: **27 days**.
2. A refused replacement (fewer rows) **fails the run** (exit 1).
3. **Fully automatic** replacement, with crash recovery (not "detect and save").
4. `superseded/` retention: **keep everything**; prune by hand if space gets tight.
