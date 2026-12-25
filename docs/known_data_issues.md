# Known data issues in the archive

Found by scanning the whole S3 archive on 2026-12-13 (b3-data-collector 0.4.1), corrected
on 2026-12-14 (see *Corrections*). These are problems in the **stored data**, not in the
parsers: the parsers read every archived file correctly. One row per report (or feed) and date is published as CSV next to this file,
for consumers that build their own coverage lists:

| File | Rows | Content |
|---|---:|---|
| [`known_data_issues/bdi_no_result_weekdays.csv`](known_data_issues/bdi_no_result_weekdays.csv) | 1,413 | BDI files that say "Nenhum resultado" on a weekday that is not a national holiday |
| [`known_data_issues/bdi_missing_files.csv`](known_data_issues/bdi_missing_files.csv) | 6 | BDI business days with no file at all, with the cause (so far `OpenPositionsEquities`) |
| [`known_data_issues/ticks_low_volume.csv`](known_data_issues/ticks_low_volume.csv) | 10 (+2 reference days) | Ticks files with fewer than a quarter of the feed's median trades |
| [`known_data_issues/ticks_missing_days.csv`](known_data_issues/ticks_missing_days.csv) | 13 | Weekdays with no ticks file |
| [`known_data_issues/di_over_yearly_calendar.csv`](known_data_issues/di_over_yearly_calendar.csv) | 67 | Dates where the DIover history (1986–1999) differs from the national calendar |

**An empty BDI file means B3 answered "no result" when the file was collected. It does
not prove that there was no trading session.** Check the B3 trading calendar.

## BDI: "Nenhum resultado" on weekdays

1,413 files in 49 of the 63 catalog reports (holidays and weekends excluded). Their S3
write date (`LastModified`, UTC) splits them in two groups with no overlap:

| Origin (`origin` in the CSV) | Files | Reports | Written | Meaning |
|---|---:|---:|---|---|
| `recharge` | 1,218 | 45 | 2026-12-02/03, **30 to 157 days after the date** | Written by the manual recharge of 2026-12-03, run with the client from before PR #9, which archived any response over 10 bytes. B3 no longer served those dates and answered "Nenhum resultado"; that answer was stored. For 79 of the 85 dates involved, the tick-by-tick archive has millions of trades on the same day: there was a session. The other 6 (2026-08-20, 08-24, 08-28, 09-14, 09-16, 09-18) are the days without ticks below. |
| `recharge_to_confirm` | 1 | 1 | 2026-12-03 | `InstrumentsEquities` 2026-08-26, see below. |
| `daily_run` | 194 | 28 | 0 to 23 days after the date (143 of them the next day) | Written by the daily run before PR #9. Either the report had nothing that day or B3 had not published it yet; the file does not say which. Most are in the coffee reports (`CNLHarvestCoffeApprov` 49, `CNLValidLotsSettle` 42), `RepurchaseDealings` (14, every weekday from 2026-11-12: B3 stopped publishing it) and `SwapFlex` (11). |

Since PR #9 (0.3.0) the collector no longer archives "Nenhum resultado" and retries the
last five business days, so neither group grows. Nothing is deleted: `raw/` is immutable
and the bucket is versioned. Recovering the real data is stage R of the plan.

**`InstrumentsEquities` 2026-08-26, likely recharge, to confirm.** Written on 2026-12-03
(1,106 bytes), 99 days after the date. `InstrumentsDerivatives` and
`ConsolidatedTradesDerivatives` have data for 2026-08-26 collected at the time, and the
RV ticks have a normal day (3,694,239 trades), so there was a session. The likely cause is
that this ~16 MB file was not collected that day (the large reports had timeouts) and the
recharge stored the placeholder. Listed apart until someone confirms it.

### Per report

| Report | Recharge | Daily run | Total |
|---|---:|---:|---:|
| MarginScenarios | 83 | 5 | 88 |
| CNLHarvestCoffeApprov | 27 | 49 | 76 |
| CNLValidLotsSettle | 25 | 42 | 67 |
| OpenPositionsEquities | 61 | 1 | 62 |
| SwapFlex | 25 | 11 | 36 |
| InstrumentRegistration | 33 | 1 | 34 |
| FlexibleOptions | 26 | 5 | 31 |
| PreviaQuadrimestral | 26 | 5 | 31 |
| Custody | 25 | 5 | 30 |
| DailyAverageStocks | 25 | 5 | 30 |
| INDEXES | 25 | 5 | 30 |
| IbovespaStockBiggestHighs | 25 | 5 | 30 |
| IbovespaStockBiggestLow | 25 | 5 | 30 |
| StocksOperationSummary | 25 | 5 | 30 |
| ValidLotsSettle | 25 | 5 | 30 |
| ConsolidatedTradesEquities | 29 | 0 | 29 |
| HarvestCoffeApprov | 25 | 4 | 29 |
| Forward | 25 | 3 | 28 |
| COERegistration | 26 | 1 | 27 |
| OTCRegistrationCCP | 26 | 1 | 27 |
| OTCRegistrationWCCP | 26 | 1 | 27 |
| ProventionCreditVariable | 25 | 2 | 27 |
| BTBLendingOpenPosition | 26 | 0 | 26 |
| COEInventory | 26 | 0 | 26 |
| ConsolidatedTradesRVAfter | 26 | 0 | 26 |
| DerivativesOperation2 | 25 | 1 | 26 |
| InstrumentsEquities | 26 (1 to confirm) | 0 | 26 |
| OTCInventoryWCCP | 26 | 0 | 26 |
| OptionsPurshase | 25 | 1 | 26 |
| OptionsSelling | 25 | 1 | 26 |
| ConsolidatedTradesDerivatives | 25 | 0 | 25 |
| ConsolidatedTradesDerivativesAfter | 25 | 0 | 25 |
| DailyAverageDerivatives2 | 25 | 0 | 25 |
| DeadlineDepositSecurities | 25 | 0 | 25 |
| DerivativesMtM | 25 | 0 | 25 |
| EconomicIndicators | 25 | 0 | 25 |
| FugibleCustody | 25 | 0 | 25 |
| IOPV | 25 | 0 | 25 |
| InCash | 25 | 0 | 25 |
| InCashMarketBiggestHighs | 25 | 0 | 25 |
| InCashMarketBiggestLow | 25 | 0 | 25 |
| InstrumentsDerivatives | 25 | 0 | 25 |
| OTCInventoryCCP | 25 | 0 | 25 |
| SharesInvesVolum | 25 | 0 | 25 |
| RepurchaseDealings | 0 | 14 | 14 |
| DebenturesBusiness | 0 | 5 | 5 |
| HistoricalExchange | 0 | 4 | 4 |
| Stock | 0 | 2 | 2 |
| Trade | 1 | 0 | 1 |

## Ticks

No ticks Parquet comes from an empty response: every footer was read, and `row_count`
equals `source_txt_row_count` in all 259 files (RV 130, DERIV 129). The problems below
were already in the ZIP published by B3.

### Low-volume days

Files with fewer than a quarter of the feed's median trades (RV 3,688,079; DERIV
6,217,835). The first and last trade times tell a file cut during transfer (it would end
early) from one B3 published incomplete. **None ends early**: every file except 2026-10-29
has trades until 17:00–19:00, like a normal day. The holes are at the start or in the
middle of the session, and the number of symbols is far below normal.

| Feed | Date | Trades | Symbols | First – last regular trade | Pattern |
|---|---|---:|---:|---|---|
| RV | 2026-08-19 | 378,557 | 11,734 | 10:00 – 17:36 | `covers_session_sparse` |
| RV | 2026-08-25 | 174,332 | 7,893 | 10:01 – 18:21 | `covers_session_sparse` |
| RV | 2026-09-22 | 137,211 | 1,841 | 16:13 – 17:40 | `starts_late` |
| RV | 2026-09-29 | 161,625 | 861 | 13:56 – 19:21 | `starts_late` |
| RV | 2026-10-09 | 283,610 | 1,642 | 10:00 – 18:38 | `covers_session_sparse` |
| RV | 2026-10-27 | 312 | 35 | 10:00 – 18:04 | `near_empty` |
| RV | 2026-10-29 | 4 | 2 | 11:42 – 11:42 | `near_empty` |
| RV | 2026-11-05 | 316,769 | 5,472 | 10:00 – 19:06 | `covers_session_sparse` |
| DERIV | 2026-09-29 | 936,160 | 50 | 12:34 – 18:31 | `starts_late` |
| DERIV | 2026-10-09 | 1,412,061 | 30 | 13:45 – 18:31 | `starts_late` |
| *RV reference* | *2026-11-24* | *4,244,580* | *13,059* | *10:00 – 19:10* | — |
| *DERIV reference* | *2026-11-24* | *8,162,042* | *411* | *08:54 – 19:29* | — |

Patterns: `near_empty` under 1,000 trades; `starts_late` first regular trade more than one
hour after the reference day's; `covers_session_sparse` otherwise. The CSV also has the
trades per hour. For consumers: no bar of these days should be trusted, not even before a
given time, because the gaps are not at the end.

### Weekdays without a ticks file

RV: 2026-08-20, 08-24, 08-28, 09-14, 09-16, 09-18. DERIV: the same and 2026-08-11. They are
days the collector did not run; B3 keeps tick files only for about 20 sessions, so they
could not be downloaded later.

### B3 republishes tick ZIPs

B3 sometimes republishes a day's tick ZIP after we archived it, with more rows, at any
age within the 28 days it serves. A HEAD audit on 2026-12-24 found 16 archived ZIPs that
were partial first copies. They were replaced that day from B3's fuller files; the old
ZIPs and ticks are under `superseded-20261224/`, with a manifest
(`superseded-20261224/MANIFEST-20261224T163007.tsv`). Data rows, old → new:

| Date | RV | DERIV |
|---|---|---|
| 2026-11-26 | 5,096,901 → 5,275,086 | 8,121,471 → 8,442,746 |
| 2026-12-08 | 3,455,488 → 4,035,435 | 6,448,593 → 7,953,257 |
| 2026-12-09 | 1,598,165 → 4,293,505 | 5,141,492 → 7,375,731 |
| 2026-12-10 | 4,183,264 → 4,183,314 | 7,302,846 → 7,305,775 |
| 2026-12-11 | 2,081,652 → 3,535,220 | 4,982,360 → 6,002,047 |
| 2026-12-16 | 250,333 → 4,054,346 | 1,285,080 → 7,589,536 |
| 2026-12-17 | 3,571,607 → 3,772,779 | 6,266,959 → 6,268,041 |
| 2026-12-18 | 2,906,441 → 3,658,954 | 5,563,816 → 5,564,632 |

The first 2026-11-26 DERIV copy had no trades from 12:04 to 12:11; whether the fuller
file fills those minutes hasn't been re-checked minute by minute. Since then the daily recheck catches
republishes by itself (see [`tick_recheck_runbook.md`](tick_recheck_runbook.md)).

## DIover history: calendar before 2000

Added on 2026-12-13 with the yearly DIover archive. From 2000 to 2026 the history matches
the national calendar exactly. Before 2000, 57 weekdays have no row without being a
national holiday and 10 national holidays have a row; most are explained (holidays moved
to Mondays by Lei 7.320/1985, Holy Thursday, Christmas Eve, bank holidays of the economic
plans, elections) and 11 are not. These are not collection errors: the files are as B3
serves them. Details and the table of causes in
[`bdi/di_over_history.md`](bdi/di_over_history.md#calendar).

## OpenPositionsEquities: coverage

Data on only 48 of the 116 business days from 2026-06-29 to 2026-12-11; continuous only
from 2026-11-23 (details in [`bdi/open_positions_equities.md`](bdi/open_positions_equities.md)).

- **62 weekdays with "Nenhum resultado"**, in `bdi_no_result_weekdays.csv`: 61 from the
  recharge of 2026-12-03 and 2026-06-30, written at 12:17 on the day itself, before B3's
  21:00 availability time. 27 of the recharge files use the short layout (header and
  `Nenhum resultado` only) on weekdays with a session, from 2026-08-03 to 2026-11-03; the
  CSV's `note` says so. It is B3 answering "no result" for a day with trading.
- **6 weekdays with no file at all**, in `bdi_missing_files.csv`: 2026-11-04, 11-05, 11-09
  and 11-12 (B3 answered "Nenhum resultado" to a manual recharge on 2026-12-14) and
  2026-11-17 and 11-18 (every attempt, including recharges on 2026-12-14 and 12-15, hit the
  60-second read timeout). 2026-11-16, missing until then, was recovered on 2026-12-15.

The daily run's 60-second read timeout is the likely cause of most gaps of this report
(about 3 MB a day): of the files with data, only 17 were written the next day, the others
2 to 29 days later. Whether to raise it is a separate decision (stage R).

## INDEXES: impossible constituent counts since 2026-11-16 (open)

Since **2026-11-16, and still open** on the last archived day (2026-12-11), the
"Comportamento das Ações" sub-block of `INDEXES` has impossible counts: advances, declines
or unchanged below zero or above the index's total (`Altas;-52`, `Baixas;153` with
`Total;76` for IBOVESPA on 2026-11-18). The three still add up to the total.

**`advances`, `declines` and `unchanged` are not reliable in any row from 2026-11-16 on**,
not only where a value is impossible: when the sum still closes with some counts negative,
the positive ones of the same day are wrong too; it just does not show. The impossible
values are the evidence, not the size of the problem: 297 of the 561 sub-blocks with counts
from 2026-11-16 to 2026-12-11, against none of the 2,277 before. Until B3 fixes it, every new
day has the same problem; stage R's content check marks the first day with no impossible
count, and this entry is updated then.

Not affected: `total`, the points and the variations. The day's variation matches the ratio
of two consecutive closes on every pair checked, before and after 2026-11-16 (2,442
pairs). The parser reads the counts as published, with sign ([`bdi/indexes.md`](bdi/indexes.md)).

## Corrections

**2026-12-14 — 14 false rows removed from `bdi_no_result_weekdays.csv`** (1,427 → 1,413).
The 0.4.1 scan flagged any file of up to 16 KB with a line `Nenhum resultado`. `INDEXES`
always has that line, for the IBOVESPA BR+ block, even on days with data; its files with
data under 16,384 bytes were listed as `daily_run` placeholders. All 1,427 rows were checked
again on the archived bytes with the collector's placeholder rule of PR #20 (marker line
and no data row); only these 14 were wrong, all `INDEXES`, all `daily_run`:

2026-07-10, 08-25, 09-01, 09-02, 09-03, 09-04, 09-08, 09-10, 09-21, 09-22, 09-30, 10-01,
10-02, 11-26.

`INDEXES` keeps 30 rows: 25 `recharge` and 5 `daily_run` (2026-07-31, 11-12, 11-13, 11-19,
11-23), which are real placeholders. The text also said `RepurchaseDealings` (12); the CSV
has 14 and always had.

## How this was produced

- `scan_bdi_release` (parsers over every archived file of the three parsed reports):
  zero `BDIFormatError`.
- `scan_no_result_archive` (all 63 reports, no parser: files up to 16 KB checked for a line
  that is exactly `Nenhum resultado`; ticks footers via `read_tick_by_tick_metadata`).
  That rule was wrong for multi-section reports; every row was checked again on
  2026-12-14 with `verify_no_result_csv` (`bdi._client.is_no_result` on the archived
  bytes), see *Corrections*.
- `scan_indexes` (the `INDEXES` parser over its 148 archived files, 2026-12-14): zero
  `BDIFormatError`, and the counts of the section above.
- `scan_open_positions_equities` (the `OpenPositionsEquities` parser over its
  143 archived files, 2026-12-15): zero `BDIFormatError`, unique key, option
  quantities that add up.
- `ticks_low_volume_hours` (first/last trade and trades per hour of the low-volume days).

These scripts were run once for the 0.4.1 release and are not part of the package.
Holidays excluded: 2026-06-04, 09-07, 10-12, 11-02, 11-20 (national); the B3 calendar is
the reference for anything else.
