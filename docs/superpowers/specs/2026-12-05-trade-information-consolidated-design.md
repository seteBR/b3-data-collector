# TradeInformationConsolidated: daily archive + one-time backfill (design, short)

**Status:** Felipe approved the source list (P1–P4, from rb3) on 2026-12-05. This is P1. It is time-sensitive: the
oldest available day rolls off every trading day.

## Why
- B3 publishes a free daily summary for every listed instrument in every segment: min, max, average and last price,
  oscillation, adjustment price and rate, reference price, number of trades, contracts traded, and financial volume.
- It is the cheapest broad daily history we can build ourselves, since paid history is too expensive.
- B3 keeps only a rolling window, so anything not archived is lost.

## What B3 actually does (probed 2026-12-05, a few manual requests)
- **Step 1:** `GET https://arquivos.b3.com.br/api/download/requestname?fileName=TradeInformationConsolidated&date=YYYY-MM-DD`
  returns JSON `{"token": ...}`.
- **Step 2:** `GET https://arquivos.b3.com.br/api/download/?token=<token>` returns the file. This is the same two-step
  call as rb3's `trade_information_download`.
- **File:** ';'-separated text, about 5–7 MB and 70–107k rows per day.
  - Line 1 is `Status do Arquivo: Final`.
  - Line 2 is the header `RptDt;TckrSymb;ISIN;SgmtNm;MinPric;MaxPric;TradAvrgPric;LastPric;OscnPctg;AdjstdQt;AdjstdQtTax;RefPric;TradQty;FinInstrmQty;NtlFinVol`.
  - Numbers use a decimal comma.
- **Window:** the oldest day served on 2026-12-05 was **2025-06-10**. 2025-06-09 and older return step 2 = 200 with an
  **empty body**. That is about 360 sessions; the oldest day drops off every trading day.
- **Weekend, holiday (2026-11-20) or a day not yet published (today):** step 1 = **HTTP 400**.

## Design
- **New package** `src/b3_data_collector/trade_information/`, small and mirroring BDI's shape:
  - `_client.fetch_trade_information(trade_date) -> bytes | None`. Runs the two steps.
    - Returns `None` (UNAVAILABLE) on a step-1 400 or an empty step-2 body.
    - Raises on any other HTTP or network error.
    - Raises `ValueError` if line 1 is not `Status do Arquivo: Final`. A partial file is never archived; a later run
      retries it.
    - Also raises `ValueError` if line 2 is not the expected header or there is no data line 3. This catches a
      truncated or garbled body (Codex note 2). A download cut off mid-body raises from `requests`, so the date is
      FAILED and nothing is archived.
  - Archive key `b3/trade_information_consolidated/year=YYYY/YYYY-MM-DD.csv`. The raw bytes are stored unchanged, like
    BDI. The upload goes through the existing `upload_bytes_to_s3`, so `B3_STORAGE_DIR` (the folder backend) works
    as-is.
  - `pipeline.run_trade_information(dates) -> result with per-date status`:
    - skip dates already archived (`s3_object_exists`) without calling B3;
    - pause ~1 s between B3 requests (polite throttle);
    - a FAILED date doesn't stop the others.
  - `run_daily.py`:
    - same window as the other runners: weekdays `today-21 → yesterday`;
    - same `archive_reachable()` guard as BDI (exit 1 without fetching if the archive is down);
    - exit 1 only on real failures, not UNAVAILABLE.
- **Backfill:** a one-off run of the same pipeline over `2025-06-10 → today-1`, about 360 days, ~2.3 GB, ~360×2
  requests at ~1 s apart, so under an hour. It uses the same `systemd-run` pattern as the tick backfill. No separate
  code path.
  - The wrapper exits non-zero if any date is FAILED and prints those dates. Recovery is simply re-running the same
    range, since archived dates are skipped. This matters because days older than 21 are outside the daily retry
    window (Codex note 3).
  - **Single writer:** the daily timer is enabled only after the backfill ends. `upload_bytes_to_s3` checks and then
    writes, so two concurrent runs could both write the same key (Codex note 1).
- **Deploy:** a new `b3-collector-tic.service` + `.timer` on the Dell7K, same shape as ticks/bdi (10:00 + 18:00,
  `Persistent=true`, user `b3collect`).
- **No parser yet.** Archive first; a reader can come later (`;`, decimal comma, skip line 1).

## Approaches considered
1. **Separate small package + own runner and timer (chosen):** failures stay separate from BDI and ticks, and it is
   easy to disable alone.
2. Add it as a BDI "report": rejected. A different endpoint and protocol (two steps, status line) would complicate
   the BDI client.
3. Fold it into the BDI runner: rejected. One unit would mix two failure sources.

## Anti-goals
- Never archive a non-Final file.
- Never overwrite an archived day.
- Never hammer B3: requests are sequential with a pause.

## Left to the builder
Logging wording; the exact result model, which can reuse `StageStatus`.
