# Daily runs look back over a window — design (short)

**Status:** Felipe approved a 30-day look-back on 2026-12-03. Revised the same day to **21 days**, plus two guards,
after the review found holidays would count as failures and a probe of B3 (below) showed why 30 days can't work.
Felipe was told about the revision.

## Why
`tick_by_tick/run_daily.py` and `bdi/run_daily.py` only process *yesterday*. A day missed by both daily timer runs
(10:00 and 18:00, Dell7K or TrueNAS down, B3 read timeouts) is never retried. On 2026-12-03 the first real BDI run lost
3 of 62 reports to B3 timeouts, and a month of history had to be backfilled by hand. Goal: the collector keeps itself
complete with no manual runs.

## What B3 actually returns (probed 2026-12-03)
- **Ticks:**
  - a trading day inside B3's window: 200 `application/octet-stream` (the ZIP);
  - a holiday (2026-11-20) or a weekend: **404** → `UNAVAILABLE`;
  - a day older than B3's window (2026-11-04 and earlier): **200 with an empty body and no Content-Type** → the
    downloader raises → `FAILED`;
  - the window ran from 2026-11-05 to 2026-12-02, i.e. **exactly 28 calendar days** (20 trading days).
- **BDI:** has a long history (2026-10-01 still served). A holiday returns a short header-only CSV, which gets archived
  once and then skipped. That is the same as the old yesterday-only behaviour.
- The tick pipeline records a 404 as an error (`DateResult.succeeded` is `False`; pinned by upstream's
  `test_pipeline_stops_gracefully_on_download_404`). So "404 counts as OK" was **wrong** for ticks.

## Design
- Both runners process the date range `(today - LOOKBACK_DAYS, today - 1 day)`, with **`LOOKBACK_DAYS = 21`**.
  - The shared `resolve_dates` already expands a tuple into weekdays.
  - 21 days stays a week inside B3's 28-day window, so expired days (`FAILED`) are never requested.
  - Archived dates and reports are skipped by the existing archive check.
- **Ticks runner exit code:** a date whose only problem is an `UNAVAILABLE` download (a B3 404) is not a failure.
  - Implemented in the runner (`_real_failures`); the pipeline and upstream's test are unchanged.
  - Any other failure still exits 1.
- **Dead archive guard:** new `common.archive_reachable()` makes one HEAD for a key that never exists.
  - A 404 (or 403 from S3) means reachable. Any other error means unreachable.
  - On a dead NFS mount every archive call takes about 3 minutes (drill, 2026-12-03), so walking a 21-day window
    would take hours.
  - Ticks: if unreachable, process yesterday only. That is the drilled behaviour: download locally, uploads fail,
    and a later run uploads the local files.
  - BDI: if unreachable, exit 1 without fetching. BDI keeps no local copy, so every fetch would be thrown away.
- The exit code, retention, logging and `overwrite=False` are otherwise unchanged.

## Approaches considered
1. **Fixed window in `run_daily` (chosen):** small change, and the work is done by the skip logic that already exists.
2. Gap-filler that lists the archive and requests only missing days: same outcome, more code.
3. A separate weekly backfill timer: gaps last up to a week, and it adds more units.

Alternatives considered for the 404 problem:
- Change the pipeline so `UNAVAILABLE` is not an error: rejected, because it changes upstream behaviour and its test.
- Treat an empty 200 as `UNAVAILABLE` so a 30-day window works: rejected; more change for no gain, since 21 days
  already covers any outage up to 3 weeks.

## Trade-offs accepted
- A real trading day that B3 serves as 404 is now quiet. It still shows in the run's `Unavailable` counter.
- A day that fails for another reason stays loud: the unit exits 1 until a run within 21 days succeeds.
- An archive outage longer than 21 days leaves its oldest days local-only (local retention keeps them 28 days) until
  someone runs a manual `run_pipeline(dates=...)`.
- The ticks run summary still lists holidays under "Failed" even though the unit exits 0.
- BDI reports that B3 answers 404 or empty are never archived, so each run asks for them again for every weekday in
  the window.
- The initial month (2026-11-05 → 2026-12-01) is backfilled once by hand (`b3backfill.sh`), because it is older than
  21 days.

## Anti-goals
- Never re-fetch or overwrite archived data.
- Never walk the whole window against a dead archive.
