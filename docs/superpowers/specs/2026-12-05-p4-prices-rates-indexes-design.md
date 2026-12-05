# P4: BVBG-086 price file, reference rates, index history (design, short)

**Status:** P4 of the source list Felipe approved on 2026-12-05 ("yes" to starting P4).

## Why
- Cheap, free daily context next to the tick and P1 data:
  - official prices with **open interest** per contract (BVBG-086);
  - the DI and other reference-rate curves;
  - **decades of daily index levels** (the IBOV history `b3lab-win-research` asked for).
- Paid history is too expensive; B3 serves these for free.

## What B3 actually does (probed 2026-12-05)
| Source | Request | Depth found | Size |
|---|---|---|---|
| BVBG-086 price report | `GET https://www.b3.com.br/pesquisapregao/download?filelist=PR{yymmdd}.zip` | 2018-06-01 OK, 2017-06-01 not | outer zip 3–10 MB, holding one inner `PRyymmdd.zip` |
| Reference rates | `GET .../pesquisapregao/download?filelist=TS{yymmdd}.ex_` | 2000-12-01 OK | 20–320 KB, zip holding one `TSyymmdd.ex_` |
| Index history | `GET https://sistemaswebb3-listados.b3.com.br/indexStatisticsProxy/IndexCall/GetPortfolioDay/{b64}`, where `b64` = base64 of `{"language":"en-us","index":"IBOV","year":YYYY}` | IBOV 1970 OK | ~9 KB JSON per year |

- **Pesquisa por pregão** (PR and TS) on a day with no file: HTTP 200 with a **22-byte empty zip**.
- **Index JSON:** keys `min`, `max`, `results`. `results` has 31 rows (day of month), each with `rateValue1..12` (one column
  per month). One request gives a whole year. rb3 calls it with TLS verification off, but the chain **verified fine**
  from the laptop and the Dell7K on 2026-12-05, so we keep verification on.

## Design

### A. `pesquisa_pregao/`: one small package for both daily files (PR, TS)
- A table of file types: `{"PR": key prefix "b3/bvbg086/", "TS": key prefix "b3/reference_rates/"}`.
- File name pattern `{TYPE}{yymmdd}` (PR adds `.zip`, TS adds `.ex_`).
- `_client.fetch(type, date) -> bytes | None`:
  - `None` (UNAVAILABLE) when the body is an empty zip (no entries).
  - Raises, so the date is FAILED and nothing is archived, when any of these holds (Codex note 1):
    - the body is not a valid zip, or `testzip()` reports a bad member;
    - the zip does not hold exactly one member named as expected (`PRyymmdd.zip` / `TSyymmdd.ex_`) with size > 0;
    - **PR only:** the inner `PRyymmdd.zip` is itself not a valid, non-empty zip with clean `testzip()`;
    - HTTP or network errors.
  - So a truncated, corrupt or unexpected download is never archived. TS's inner `.ex_` is stored as is; it is only
    required to be non-empty, since no reader exists yet.
- Archive key: `{prefix}year=YYYY/{TYPE}{yymmdd}{ext}`. The outer zip is stored exactly as served, never overwritten,
  and archived days are skipped without calling B3. A 1 s pause between requests.
- `run_daily.py --type PR|TS [--since YYYY-MM-DD]`:
  - same 21-day weekday window and archive-down guard as the other runners;
  - exit 1 on real failures;
  - `--since` for the one-time backfills.

### B. `index_history/`: yearly JSON per index
- Indices: a short constant list, starting with `IBOV, IBXX, IBXL, SMLL, IDIV, IFIX`. Extending it is a one-line change.
- `fetch(index, year) -> bytes | None` (Codex note 2):
  - Raises (FAILED) unless the body is JSON with a `results` list of exactly 31 objects. Each must have an integer
    `day`, and the 31 `day` values must be exactly 1–31, each once (Codex re-review note). Each object must also
    have all of `rateValue1..12`. Each value is null or en-us number **text** such as `"2,407.87"`, which is the real
    format probed live; a raw JSON number fails loudly as a format change. `day` must be a real integer, not a bool.
  - Returns `None` (UNAVAILABLE) when `results` is null, which is B3's answer for a year before the index existed
    (IFIX 2009, IBOV 1960, probed live), or when the shape is valid but every `rateValue` is null.
- Two kinds of archive key, both **write-once**:
  - **Final years:** `b3/index_history/{INDEX}/year=YYYY.json`. Year Y is final only when fetched **on or after
    Feb 1 of Y+1**, which gives B3 a month to complete late publications (Codex note 3). Fetched once when missing.
  - **Provisional years** (the current year, plus the previous year during January):
    `b3/index_history/{INDEX}/current/{YYYY}-asof-{YYYY-MM-DD}.json`. One snapshot per run day, skipped if it already
    exists. Nothing is ever overwritten; the newest snapshot is the current state. Each is ~9 KB.
- `run.py [--since-year YYYY]` (Codex note 4):
  - **Daily (no flag):** fetch only the provisional years (snapshots) and finalize the previous year once on or after
    Feb 1. In February–December that is one request for the previous year's final file, if it isn't archived yet. No scanning of old years, so pre-inception years are never requested again.
  - **Backfill (`--since-year 1968`, once at install):** additionally fetch every missing final year from that year
    on. Empty years are UNAVAILABLE and not archived. A FAILED year makes the backfill exit 1 and is retried by
    re-running it.
  - Archive-down guard; exit 1 on real failures.

### Deploy
- Three new units, each `.service` + `.timer`, same shape as the others (user `b3collect`, `Persistent=true`):
  - `b3-collector-pr` and `b3-collector-ts`: 10:00 + 18:00;
  - `b3-collector-idx`: daily at 19:00.
- **Backfills first, timers after** (single writer), in one install script:
  - PR from 2018-01-01: about 2,000 requests and ~15 GB raw on tank, which has about 2 TB free;
  - TS from 2000-01-01: about 6,500 requests, ~1 GB;
  - index history from 1968: about 60 requests per index.
- Dates B3 doesn't have are UNAVAILABLE, so `--since` dates before B3's real start are harmless.

## Approaches considered
1. **One package for both pesquisa-por-pregão files, plus a separate index package (chosen):** PR and TS share the
   protocol and validation; the index JSON is different.
2. Three separate packages: rejected, because PR and TS would duplicate the same code.
3. Overwrite one current-year index file daily: rejected. A bad response would replace good data; write-once dated
   snapshots avoid that at a trivial size cost.

## Anti-goals
- Never archive an invalid zip or invalid JSON.
- Never overwrite.
- Never hammer B3: requests are sequential with a 1 s pause.
- TLS verification stays on everywhere.

## Left to the builder
- The exact list of extra indices.
- Logging wording.
- No parsers yet. Archive first; readers come later.
