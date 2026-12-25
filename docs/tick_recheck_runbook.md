# Tick recheck: what it does and what to do when it fails

`tick_by_tick/run_daily.py` runs the recheck after the daily pipeline, when the archive is
reachable (`tick_by_tick/recheck.py`; design in
`docs/superpowers/specs/2026-12-24-tick-republish-recheck-design.md`).

## What it does

1. **Finishes pending replacements** (`recheck/pending/<feed>/<YYYY-MM-DD>/`). A folder with
   `intent.json` is rolled forward: ticks first, ZIP last, then the marker, then the folder
   is removed. A folder without `intent.json` is deleted. This needs only the archive, not B3,
   and works for any date.
2. **Re-checks every weekday of the last 27 days** (`RECHECK_DAYS`, ending yesterday), for both
   feeds, for every date whose ZIP and ticks are both archived:
   - the **verified marker** (`recheck/verified/<feed>/<YYYY-MM-DD>.json`) must match both
     objects' size and modification time; if not, the pair is checked in full (footer vs the
     actual ZIP sha, feed, date, TXT name and row counts), before asking B3 anything;
   - a **HEAD** to B3 gives its current size; same size or no usable answer: nothing to do;
   - a different size: B3's file is downloaded and built in `data/recheck_work/` (the normal
     local cache isn't used), checked, and compared by data rows. Fewer rows: **refused**.
     Otherwise the old pair is copied to `superseded/<YYYYMMDDTHHMMSS>/<original key>`, the
     candidate staged in the pending folder with `intent.json`, and published as in step 1.
3. Logs one line, e.g. `recheck: pending finished 0, checked 38, unchanged 37, unknown 0,
   replaced 1 (rv 2026-12-23), refused 0 (), failed 0 ()`.

**The run exits 1** when any date was refused or failed. `superseded/` is never pruned.

## Known limits

- A republish with the same byte size isn't seen. B3 serving the archived bytes again under a
  different size is logged and counted as unchanged.
- A date that keeps returning "unknown" ages out of the window unchecked.
- Day 28 isn't checked (one day of margin).
- The gap alert is unchanged: it checks that ticks exist, not that they're complete.
  Canonical keys are never missing during a replacement, so it can't false-alarm.
- `--overwrite` runs that upload, and the missing-artifact fallback, can still pair a ZIP
  with ticks from another file. They aren't changed; the verified markers detect it on the
  next run and fail closed. Prefer the archive backfill for rebuilding ticks.
- Orphan backups from a crash before `intent.json` stay in `superseded/`.

## A refused date

B3's current file has fewer rows than the archive. The archive is untouched. Look at the
log line with both row counts; if B3 keeps serving the smaller file, nothing needs doing
(the date leaves the window after 27 days). The run keeps exiting 1 until then.

## A pair that fails closed

The log names both objects' sha256 and the ticks file's row counts (footer, footer source,
Parquet). It doesn't count the ZIP's TXT itself. The recheck never guesses. A human:

1. Copies both canonical objects to `superseded/<YYYYMMDDTHHMMSS>-manual/…` first, so
   nothing is lost.
2. Finds the authoritative ZIP: the one with the most data rows among the canonical ZIP,
   the ZIPs under `superseded/` for that date, and the ticks footers' `source_zip_sha256` /
   `source_txt_row_count` (a footer can name a fuller ZIP that only survives under
   `superseded/`).
3. Puts that ZIP at the canonical key if it isn't there, then rebuilds the ticks for that
   one date with the archive backfill's `--force`.
4. Deletes the date's verified marker. The next run re-checks it.

Do not run the backfill before steps 1–2: it rebuilds from whatever ZIP is canonical and
overwrites the ticks without comparing rows.

## A pending replacement that keeps failing

Phase 1 fails a date (and changes nothing) when a canonical object is neither the old nor
the candidate version, when a staged candidate or backup is missing or doesn't match
`intent.json`, when `intent.json` itself doesn't match its folder or isn't a JSON object, when
the folder listing shows an `intent.json` that a read can't find, or when the final pair (staged
or canonical halves) doesn't pass the ticks/ZIP check with the shas and rows the intent declares.
A folder without `intent.json` is removed only if the canonical pair still verifies. That means something
outside the recheck touched those keys. Compare the shas in `intent.json` with the objects,
then either restore the backups listed there, or finish the publication by hand, and remove
the pending folder (`intent.json` last).
