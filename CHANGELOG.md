# Changelog

All notable changes to `b3-data-collector` are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/) (while below 1.0, a minor version may change
the public API).

Releases are git tags (`vX.Y.Z`). A published tag is never moved or recreated: a fix
after publication gets a new patch version.

## [Unreleased]

### Added

- Parser for `OpenPositionsEquities` (Posições em aberto, Derivativos): one row per
  instrument and day, key `ticker_symbol` (unique in every archived file, checked by the
  parser), 18 columns covering futures and options open interest, equity option positions
  and equity forwards. `-` (not applicable to the segment) is null; an empty field in the
  three parts of an option position is B3's zero and reads as `0` (they add up to the total
  on every archived row). Contract, segments, the two columns missing from B3's glossary
  and the coverage of the archive in
  [`docs/bdi/open_positions_equities.md`](docs/bdi/open_positions_equities.md). Scan of
  the 143 archived files: 48 with data, zero `BDIFormatError`.
- `ColumnKind.SIGNED_INTEGER_THOUSANDS` (`-3.000`) and `ColumnKind.DECIMAL_THOUSANDS`
  (`3.691.326,2300`, no sign, comma mandatory).
- `ColumnSpec.empty_as_zero` (default `False`, count kinds only): read an empty field as
  `0` where the report writes zero that way; `-` stays null.
- `ReportSchema.unique_key`: columns identifying a row within the file; a repeated key
  fails the day.
- `docs/known_data_issues/bdi_missing_files.csv`: BDI business days with no file at all,
  with the cause.
- Parser for `INDEXES` (Evolução dos índices, Renda Variável): one row per index and day,
  key `index_name`, with `index_label`, the points of the day, constituent counts, low and
  high of the year (points and the `DD MMM` day, without year) and eight closing
  variations in percentage points. **The points are rounded by B3 to whole numbers: not a
  source for returns or for an official index series.** Contract, index names, observed
  behaviour of each variation, dates and data quality in
  [`docs/bdi/indexes.md`](docs/bdi/indexes.md). Scan of the 148 archived files on
  2026-12-14: 86 with data, 62 empty, zero `BDIFormatError`, repeated lines removed in 2.
- `bdi/parsers/_blocks.read_bdi_blocks`: strict reader for key/value block reports, driven
  by a `BlockReportSchema` (strict on structure, free on block names). It repairs one B3
  export defect only in its exact form (every line of a sub-block written twice, the copy
  prefixed with `;`), and `read_bdi_report_file` logs a warning with the report, the date
  and the repaired sub-blocks; it takes an optional `trade_date` for that message.
- `ColumnKind.PERCENT` (`-0,12%` → `-0.12`, the `%` mandatory), and
  `_common.convert_value` / `column_dtype` for readers that convert values one at a time.

### Fixed (documentation)

- `docs/known_data_issues/bdi_no_result_weekdays.csv` listed 14 `INDEXES` files with data
  as "Nenhum resultado" placeholders (`daily_run`): 2026-07-10, 08-25, 09-01, 09-02,
  09-03, 09-04, 09-08, 09-10, 09-21, 09-22, 09-30, 10-01, 10-02, 11-26. The 0.4.1 scan
  flagged any file of up to 16 KB with a `Nenhum resultado` line, and `INDEXES` always
  has one for an empty block. All 1,427 rows were checked again on the archived bytes with
  the rule of PR #20; only these 14 were wrong. The 14 rows are removed (1,427 → 1,413;
  `daily_run` 208 → 194) and `known_data_issues.md` is corrected, including
  `RepurchaseDealings`, which the text gave as 12 rows and the CSV has as 14.

### Known issues

- `INDEXES`: since 2026-11-16, and still open, `advances`, `declines` and `unchanged` are
  not reliable in any row; B3 publishes impossible counts (negative, or above the total) in
  about half of the sub-blocks, and the possible-looking ones of the same days are wrong
  too. Read as published, with sign. Points, variations and `total` are not affected.
  See [`docs/known_data_issues.md`](docs/known_data_issues.md).
- `OpenPositionsEquities`: data on only 48 of 116 business days in the archive,
  continuous only from 2026-11-23. 62 weekdays are "Nenhum resultado" (27 of them in the
  short layout, on days with a session) and 6 have no file (4 answered "Nenhum resultado"
  to a manual recharge, 2 hit the 60-second read timeout every time). Listed in
  `bdi_no_result_weekdays.csv` and the new `bdi_missing_files.csv`.

## [0.5.0] - 2026-12-14

DI over: the daily report gets a parser, and its whole history since 1986 is archived one
file per calendar year and read into the same frame, so the two concatenate as they are.
The daily run archives the multi-section reports again (`INDEXES`, `PreviaQuadrimestral`).

Scan of everything archived, with the code of this release, on 2026-12-14:

| Source | Files | With rows | Empty days | Rows | Errors |
|---|---:|---:|---:|---:|---:|
| `DIover` (daily) | 148 | 116 | 32 | 116 | 0 |
| `DIover` history (yearly) | 41 | 41 | — | 10,186 | 0 |
| `ConsolidatedTradesDerivatives` | 149 | 91 | 58 | 709,014 | 0 |
| `InstrumentsDerivatives` | 149 | 91 | 58 | 874,082 | 0 |
| `InstrumentsEquities` | 147 | 88 | 59 | 8,829,520 | 0 |
| `BTBLoanBalance` | 152 | 0 | 14 | 0 | 138 (see Known issues) |

### Fixed

- The daily run stopped archiving multi-section reports on 2026-12-03 (PR #9).
  `INDEXES` and `PreviaQuadrimestral` always have at least one empty section, written as
  `Nenhum resultado`, even on days with data; PR #9 treated any file with that line as
  B3's "no result" placeholder and archived nothing. The last archived date of both is
  2026-12-02. A file is now a placeholder only when it has the marker and no data row
  (`bdi._client.is_no_result`: no two adjacent `;`-separated lines). Checked on every
  archived file of `INDEXES` (141), `PreviaQuadrimestral` (142) and `DIover` (148): the
  rule tells data from placeholders on all of them, and the single-section placeholders
  (full, short, CRLF, with footer) are still not archived.

### Added

- Yearly archive of BDI reports, starting with `DIover`:
  `python -m b3_data_collector.bdi.run_yearly 1986-2025`. One request per calendar year
  (`Date` 1 January, `FinalDate` 31 December, both inclusive); B3 answers with one row
  per day and a `Data referência` column the daily file lacks. Stored apart from the
  daily archive, under `b3/bdi/yearly/{section}/{api_name}/{api_name}-{YYYY}.csv`, with
  a `.manifest.json` next to each file: request body, download time (UTC), SHA-256, size,
  S3 version, layout, rows, first and last date, whether the year was closed, the
  weekdays without a row, the previous version and any revised dates.
- Content checks before any upload: UTF-8 with BOM, LF, one of the three known layouts
  (no preamble, or the daily file's 6-line preamble with either of two glossary links;
  which one B3 sends is not documented), exact header, 6 fields per row, dates in the
  year, on weekdays and strictly increasing, plain numeric values or `-`, first and last
  date near the year's bounds (the series starts on 1986-03-06; the current year runs
  to today), and at least 90% of the weekdays covered. Rejected bytes are kept in
  `data/bdi_yearly_rejected/`, never uploaded.
- Version rules: a year already archived is skipped; `--new-version` writes new bytes
  as a new S3 version of the same key, only when the bucket has versioning enabled and
  only if no archived row changed or disappeared (`--allow-revisions` overrides, and
  the manifest lists the revised dates).
- Reader for the DIover history: `read_di_over_history(years)` (a year, a list or an
  inclusive range) returns `report_date` (`datetime64[ns]`) and the five columns of
  `read_bdi_report("DIover", ...)` with the same names, order and dtypes, so the two
  concatenate as they are (checked on 2026-12-14: the 116 days from 2026-06-29 in both
  sources agree on all five values); each year's CSV is checked against its manifest's SHA-256
  (`S3ObjectChangedError` on a mismatch); a year not archived is skipped with a warning.
  `fetch_di_over_history_file(year, dest)` returns a `FetchedFile`;
  `read_di_over_history_manifest(year)` returns a frozen `DIOverHistoryManifest`;
  `ManifestFormatError` for a manifest of another version, report or year.
- Parser `bdi/parsers/_di_over_history.read_di_over_history_file(source, year)`, outside
  the `api_name` registry: dates unique, increasing and inside the year; `0` becomes
  `<NA>` where B3 used it for "not reported" — `operation_count` and `selic_rate` up to
  1994-06-30, `daily_factor` up to 1997-12-30 (named constants); a later `0` Selic or
  factor raises `BDIFormatError`, a later `0` operation count stays `0`. No value is
  converted.
- `ReportSchema.preamble_required` (default `True`, unchanged behaviour for every daily
  parser): `False` lets a file with data open on the header, as some yearly DIover files
  do.
- `docs/bdi/di_over_history.md`: the DIover history archived on 2026-12-13 (1986-03-06 to
  2026-12-11, 10,186 rows): the three layouts, the manifest, `0` as "not reported"
  (operations and Selic until 1994-06-30, factor until 1997-12-30), `Média` not an annual
  rate before 1998, the factor against `Média` and the Selic from 1998, the volume across
  currencies and formats, the calendar, and reference day versus download day.
- `docs/known_data_issues/di_over_yearly_calendar.csv`: the 67 dates, all before 2000,
  where the DIover history differs from the national calendar, with the likely cause
  (holidays moved to Mondays by Lei 7.320/1985, Holy Thursday, Christmas Eve, plan bank
  holidays, elections; 11 not identified). From 2000 to 2026 the match is exact.
- `fetch_report_csv(..., final_date=...)`: keyword-only end of the requested range;
  without it the request is still for one day. `build_export_payload` builds the request
  body, so the manifest records exactly what was sent.
- Parser for `DIover` (DI over, Renda Fixa): `operation_count` (`Int64`),
  `financial_volume`, `average_rate`, `daily_factor`, `selic_rate` (`Float64`), one row
  per file. `report_date` is the day the rate refers to (checked against the Central
  Bank's CDI series 12); the value is known only after that day's close. Contract,
  publication times and the relation between `daily_factor`, the Selic and the official
  DI in [`docs/bdi/di_over.md`](docs/bdi/di_over.md). Scan of the 148 archived files on
  2026-12-13: 116 with a row, 19 full and 13 short empty-day files, zero
  `BDIFormatError`.
- `ReportSchema.max_rows`: the most data rows a valid file may hold (default `None`, no
  limit). `DIover` sets 1, so a file with more rows fails instead of labelling them all
  with the same `report_date`.

### Known issues

- **`BTBLoanBalance`: the parser fails on the archived files.** It predates the strict
  `read_bdi_table` and was never migrated. Of the 152 archived files, 138 raise an error
  (`ArrowInvalid` on thousands separators such as `1.130` in an integer column, or
  `ValueError` when the full empty-day layout's `Nenhum resultado` is read as a date) and
  the 14 short empty-day files parse to an empty frame, which is right. No file with data
  was read without an error. The parser stays registered; it is not used by any consumer
  and its migration is in the backlog, with no date.

## [0.4.1] - 2026-12-13

### Fixed

- BDI files in the short empty-day layout (the header and `Nenhum resultado`, nothing else)
  raised `BDIFormatError` in 0.4.0; they now parse to an empty DataFrame with the report's
  columns and dtypes. Accepted only when the whole file is exactly that; any other file
  that opens on the header fails. Found by scanning every archived file of the three
  parsed reports on 2026-12-13:

  | Report | Files | With rows | Empty, full layout | Empty, short layout | Only `Nenhum resultado` | `BDIFormatError` |
  |---|---:|---:|---:|---:|---:|---:|
  | `InstrumentsDerivatives` | 149 | 91 | 45 | 13 | 0 | 0 |
  | `InstrumentsEquities` | 147 | 88 | 46 | 13 | 0 | 0 |
  | `ConsolidatedTradesDerivatives` | 149 | 91 | 45 | 13 | 0 | 0 |

  The 39 short files are Sundays between 2026-08-16 and 2026-11-29, written before the
  daily run stopped requesting weekends (0.3.0). The empty-day layouts are documented in
  each `docs/bdi/` contract.

### Known issues

These are problems in the stored data, not in the code; details, evidence and one CSV
row per report and date in [`docs/known_data_issues.md`](docs/known_data_issues.md).

- **An empty BDI file does not prove there was no session.** 1,427 BDI files across 49
  reports say "Nenhum resultado" on weekdays that are not national holidays:
  - 1,218 in 45 reports were written on 2026-12-02/03, 30 to 157 days after their date,
    by a manual recharge that stored B3's "no result" for dates B3 no longer served. For
    the three parsed reports: 25 days each in `InstrumentsDerivatives` and
    `ConsolidatedTradesDerivatives`, 26 in `InstrumentsEquities`;
  - `InstrumentsEquities` 2026-08-26 is listed apart as likely recharge, to confirm;
  - 208 in 28 reports were written by the daily run 0 to 23 days after their date, before
    0.3.0 stopped archiving "Nenhum resultado".
- **Ticks**: no file comes from an empty response, but 10 days have fewer than a quarter
  of the feed's median trades, with gaps at the start or in the middle of the session (none
  ends early), so no bar of those days is reliable: RV 2026-08-19, 08-25, 09-22, 09-29,
  10-09, 10-27 (312 trades), 10-29 (4 trades), 11-05; DERIV 2026-09-29, 10-09. RV has no
  file for 6 weekdays and DERIV for 7.

## [0.4.0] - 2026-12-07

The instrument registry parsers are strict and the derivatives consolidated trades have a
parser. The 0.3.0 warning about the BDI parsers no longer applies: parsed
`InstrumentsDerivatives`, `InstrumentsEquities` and `ConsolidatedTradesDerivatives` are
ready for use.

### Upgrading from 0.3.0

Compared on the same files (2026-11-27 trading day and 2026-11-20 holiday), with the
same pandas (3.1.2), through `read_bdi_report_file`:

- **`InstrumentsDerivatives`**: 0.3.0 could not read a real trading day (`TypeError:
  cannot safely cast non-equivalent float64 to int64`, on the day counts written with a
  thousands separator), so there is no 0.3.0 baseline. In 0.4.0: text columns `string`;
  dates `datetime64[us]`; `base_code`, `maturity_date_target` (now a number of points,
  not a date), `asset_quotation_quantity`, `allocation_lot_size`,
  `opening_future_position_day` and the three day counts `Int64`; `contract_multiplier`
  and `exercise_price` `Float64`; the two indicators `boolean`. See
  `docs/bdi/instruments_derivatives.md`.
- **`InstrumentsEquities`** (70,836 rows in both versions):
  - the 17 text columns: `str` → `string` (missing values are `pd.NA`, not `NaN`);
  - `exercise_price`: `float64` → `Float64`;
  - dates: already `datetime64[us]` in 0.3.0, but only because pandas inferred it; now
    declared, with `9999-12-31` kept as a real date;
  - `Int64` and `boolean` columns: unchanged.
- **Dates**: registry dates are `datetime64[us]` because `datetime64[ns]` cannot hold
  `9999-12-31`; converting them to `[ns]` overflows. `report_date` stays
  `datetime64[ns]`.
- **Days without trading** (weekends, holidays): 0.3.0 returned one bogus row whose
  `ticker_symbol` was `Nenhum resultado`; 0.4.0 returns an empty DataFrame with the
  report's columns and dtypes.
- **Invalid days stop the read**: `read_bdi_report` raises `BDIFormatError` (report, date,
  column, line, value) when a date's file does not match the declared layout, including
  a header that changed or a value that does not convert. In 0.3.0 such values became
  null or shifted columns silently. A date with no file is still only a warning.
- **`BTBLoanBalance`**: parser unchanged.

### Added

- Parser for `ConsolidatedTradesDerivatives` (negócios consolidados do pregão): open, min,
  max, average and close, settlement and previous settlement, settlement rate, reference
  price, last bid and ask, trade and contract counts, financial volume, per instrument.
  Contract and units per contract type (rate contracts: prices in rate, settlement in PU)
  in `docs/bdi/consolidated_trades_derivatives.md`.
- `BDIFormatError(ValueError)`, exported from `b3_data_collector.reader` and
  `b3_data_collector.bdi.parsers`, carrying report, date, column, line and value.
- Strict, schema-driven BDI reader `bdi/parsers/_common.read_bdi_table` with
  `ReportSchema` / `ColumnSpec` / `ColumnKind`. `ReportSchema.footer` may be `None`
  (reports that end at the last row, with or without a final newline) and
  `ReportSchema.no_result_line` declares the empty-day marker per report.
- Contract docs in `docs/bdi/` for the three parsed reports: B3 header, glossary field
  and type of every column.
- Reduced real B3 fixtures under `tests/fixtures/bdi/`, kept byte-exact by
  `.gitattributes` (`-text`).

### Changed

- `InstrumentsDerivatives` and `InstrumentsEquities` are parsed by `read_bdi_table`: the
  B3 header is compared column by column (names and order), the footer is mandatory,
  every row must have the exact field count, only `-` and empty become null (`-0,015` is
  a negative number), and a value that does not convert raises `BDIFormatError` instead
  of becoming null (`errors="coerce"` is gone).
- Decimal columns are nullable `Float64` in every parsed report.
- `read_bdi_report` stops with `BDIFormatError` (date filled in) when a date's file fails
  the checks; only a missing file is still a warning.
- A header with no rows after it fails; B3 marks empty days with `Nenhum resultado`.

### Fixed

- `InstrumentsDerivatives` failed on any real file: the three day-count columns use `.` as a
  thousands separator (`1.114`) for long-dated contracts, which the parser read as a
  decimal. They are now a declared "integer with thousands" type.
- `InstrumentsDerivatives.maturity_date_target` was parsed as a date and always came out
  null; it is a number of points (`100000`) and is now an integer.
- Weekend and holiday files (`Nenhum resultado`) no longer produce a bogus row.

### Not added

- No parser for `DerivativesMtM`. The settlement price comes in
  `ConsolidatedTradesDerivatives`; `DerivativesMtM` only carries the mark-to-market of a
  handful of SCS series (4 rows on 2026-11-27: maturity, days, market rate, discount
  factor, market value) and no futures settlement.

## [0.3.0] - 2026-12-04

First tagged release.

> **BDI parsers are not ready for production use in this release.** The instrument
> registry parsers (`InstrumentsDerivatives`, `InstrumentsEquities`) still skip header
> lines blindly and turn invalid dates into nulls without warning. Pin `v0.4.0` or later
> for anything built from parsed BDI reports. Fetching raw BDI files with
> `fetch_bdi_report_file` is fine.

### Added

- `scripts/s3_inventory.py`: per BDI report and tick feed, the first and last archived
  date, file count, missing weekdays and size, from S3 listings only (`--csv`,
  `--list-missing`).
- Public reader API, exported from `b3_data_collector.reader`:
  - `fetch_tick_by_tick_file` and `fetch_bdi_report_file` write one date's object to a
    given path (atomic replace) and return a `FetchedFile` with the S3 key, S3 version
    id, SHA-256 and size;
  - `read_tick_by_tick_metadata` reads a ticks Parquet's provenance from its footer
    only, as a `TicksProvenance`;
  - `S3ObjectChangedError`, raised when an object is overwritten in the middle of the
    footer read.
- `read_bdi_report` adds a leading `report_date` column: the requested date, taken from
  the S3 key, as time-zone-naive `datetime64[ns]`.
- `CHANGELOG.md`.

### Changed

- The BDI daily run requests the last 5 business days up to yesterday instead of only
  yesterday. Dates already in S3 are skipped, so late publications and missed runs are
  collected by a later run, and weekends are never requested.
- A BDI response whose data section is the `Nenhum resultado` line is treated as
  unavailable and no longer archived. Such files archived before this release stay in
  S3.
- README: credentials are documented by variable name only, with why the `.env` file is
  not found when the collector is installed as a dependency, and how to install pinned
  to a tag.

### Permissions

- Reading needs only `s3:GetObject`. No reader function asks S3 for a specific object
  version, so `s3:GetObjectVersion` is not required.
- Only a missing object is reported as `FileNotFoundError`; credential, permission and
  network errors are raised as they are.
