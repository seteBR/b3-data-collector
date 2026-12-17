# OpenPositionsEquities — parsed contract

The BDI report **Posições em aberto** under *Derivativos* (`api_name`
`OpenPositionsEquities`): open positions at the end of the session in listed derivatives —
futures and options open interest, equity option positions with their coverage, and equity
forwards. One row per instrument and day, about 40 thousand rows a day.

Parser: `b3_data_collector.bdi.parsers._open_positions_equities` (`SCHEMA`), built on
`_common.read_bdi_table`. Read it with `read_bdi_report("OpenPositionsEquities", dates)` or,
for a file already on disk, `read_bdi_report_file(path, "OpenPositionsEquities")`.

References: B3, *Glossário — DerivativesOpenPosition* (Posições em Aberto em Derivativos,
listado), v1.1 of 05/10/2023, linked from the file's own preamble. It describes the file as
published daily after the session.

**The BDI CSV is not exactly the glossary's file.** The glossary's first field, *Data do
relatório* (report date), is not in the CSV; the CSV has two columns the glossary does not
describe (*Contratos travados*, *Contratos baixados por transferência*). The other 16
columns match, in order.

> **Coverage.** The archive has data on only 48 of the 116 business days from
> 2026-06-29 to 2026-12-11, and is continuous only from 2026-11-23. Every gap is listed in
> [`known_data_issues.md`](../known_data_issues.md) (see *Coverage* below).

## Source file

- UTF-8 with BOM, `;`-separated, LF line endings, no quoting, no footer, no final newline.
- Lines 1–3, the preamble: description (ends with a space), `Glossário;<url>`, blank.
- Line 4: header (Portuguese, 18 columns). Then the data rows.
- **No date column**: `read_bdi_report` adds `report_date` from the S3 key.

## What the parser guarantees

- The header must be exactly the 18 names below, in order (BOM removed).
- Every data line has exactly 18 fields.
- **`ticker_symbol` is unique in the file**; a repeated one fails the day, naming the line.
  Checked on the archive: unique within every day, across all segments, so the key is
  `ticker_symbol` alone.
- `-` is null in every column. An **empty field is zero** in `covered_quantity`,
  `blocked_quantity` and `uncovered_quantity` (below), and null elsewhere.
- Counts reject a sign, except `open_interest_change`; `forward_price` rejects a sign and
  requires the decimal comma. Any value that does not convert raises `BDIFormatError`
  (report, date through `read_bdi_report`, column, line, value).

## Columns

| # | Column | B3 header | Type | Notes |
|---|---|---|---|---|
| 1 | `ticker_symbol` | Instrumento financeiro | `string` | Key of the row within a day. |
| 2 | `isin_code` | Código ISIN | `string` | |
| 3 | `asset_code` | Ativo | `string` | Commodity or underlying (`WIN`, `DOL`, `PETR`). |
| 4 | `expiration_code` | Código de expiração | `string` | Futures and their options only. |
| 5 | `segment` | Segmento | `string` | FINANCIAL, AGRIBUSINESS, EQUITY CALL, EQUITY PUT, EQUITY FORWARD. |
| 6 | `open_interest` | Contratos em aberto | `Int64` | Contracts. |
| 7 | `open_interest_change` | Variação de contratos em aberto | `Int64`, signed | Contracts, against the previous business day. |
| 8 | `distribution_id` | Identificador da distribuição | `string` | An identifier, kept as text (`103`). Equity options only. |
| 9 | `covered_quantity` | Quantidade coberta | `Int64` | Shares. **Empty = 0.** |
| 10 | `blocked_quantity` | Total de posições bloqueadas | `Int64` | Shares (glossary: "posições travadas"). **Empty = 0.** |
| 11 | `uncovered_quantity` | Quantidade descoberta | `Int64` | Shares. **Empty = 0.** |
| 12 | `total_quantity` | Total de posições | `Int64` | Shares. |
| 13 | `borrower_count` | Quantidade de tomadores | `Int64` | Clients (glossary wording). |
| 14 | `lender_count` | Quantidade de doadores | `Int64` | Clients (glossary wording). |
| 15 | `current_quantity` | Quantidade atual | `Int64` | Shares linked to open forward contracts. |
| 16 | `locked_contracts` | Contratos travados | `Int64` | **Not in the glossary**; name translates the header. |
| 17 | `contracts_written_off_by_transfer` | Contratos baixados por transferência | `Int64` | **Not in the glossary**; name translates the header. |
| 18 | `forward_price` | Preço a termo | `Float64` | Average price of the open forward positions, 4 decimals (`3.808.252,8900`). |

### Which columns each segment fills

B3 writes `-` in the columns that do not apply to a segment, the same way on every archived
row:

| Segment | Filled (otherwise `-`) |
|---|---|
| FINANCIAL, AGRIBUSINESS (futures and their options) | `expiration_code`, `open_interest`, `open_interest_change`; AGRIBUSINESS also `locked_contracts` and `contracts_written_off_by_transfer` (often empty) |
| EQUITY CALL, EQUITY PUT (equity options) | `distribution_id`, the four quantities, `borrower_count`, `lender_count` |
| EQUITY FORWARD | `open_interest`, `current_quantity`, `forward_price` |

### `-` and empty are different

- `-` means **not applicable to the segment** and is null.
- An empty field in `covered_quantity`, `blocked_quantity` and `uncovered_quantity` is
  **B3's zero**: on every equity option row of the archive (1,900,422 rows),
  covered + blocked + uncovered = total when empty counts as zero. The parser reads it as
  `0` (`ColumnSpec.empty_as_zero`), so a consumer can tell "no position" (0) from "not
  applicable" (null).
- Empty fields elsewhere (`locked_contracts`, `contracts_written_off_by_transfer` in
  AGRIBUSINESS rows) have no such evidence and stay null.

## Dates: what the row refers to and when it is known

**`report_date` is the position at the end of the session of D.** Evidence:
`open_interest_change` equals `open_interest` of the file of D minus that of the previous
business day's file on every futures row where both exist (53,230 rows over 32 pairs of
consecutive days); Saturdays and Sundays are empty.

**Known only after the close of D.** The glossary says the file is published after the
session; the catalog's availability time is 21:00 of D. As for the other reports, S3 write
times are only upper bounds: of the 48 files with data, 17 were written on D+1
(07:08 – 14:06 São Paulo time); the others 2 to 29 days later, by the daily run retrying
or by manual recharges. One empty file was written on D itself before 21:00 (2026-06-30 at
12:17), i.e. before publication.

## Coverage

From 2026-06-29 to 2026-12-11 (116 business days):

| | Business days |
|---|---:|
| With data | 48 |
| "Nenhum resultado" on a weekday (in `bdi_no_result_weekdays.csv`) | 62 |
| No file at all (in `bdi_missing_files.csv`) | 6 |

- The 62 empty weekdays are 61 from the recharge of 2026-12-03, for dates B3 no longer
  served, and 2026-06-30, written before publication. **27 of them use the short layout**
  (header and `Nenhum resultado` only) on weekdays with a session, from 2026-08-03 to
  2026-11-03; it is B3 answering "no result" for a day that had trading, not a day without
  data.
- The 6 days without a file: 2026-11-04, 11-05, 11-09 and 11-12, for which B3 answered
  "Nenhum resultado" to a manual recharge on 2026-12-14; and 2026-11-17 and 11-18, where
  every attempt hit the 60-second read timeout.
- The series is continuous only from 2026-11-23.

## Empty days

Two layouts, both parsed to an empty DataFrame with every column and dtype (the generic
rules of `read_bdi_table`):

| Layout | Whole file | Files | Days |
|---|---|---:|---|
| Full | preamble, header, `Nenhum resultado` | 55 | 35 weekdays (above), 4 national holidays, 16 weekend days |
| Short | header, `Nenhum resultado` | 40 | 27 weekdays (above) and 13 Sundays (2026-08-16 – 2026-11-29) |

Scan of the 143 archived files on 2026-12-15: 48 with data (1,997,542 rows),
95 empty, zero `BDIFormatError`, `ticker_symbol` unique in every file, and the
option quantities add up on every row.

Fixtures: `OpenPositionsEquities-2026-12-11-extract.csv` (preamble, header and 12 original
lines, no byte changed: the five segments, empty and `-` in the same quantity column, a
negative change with thousands, AGRIBUSINESS locked contracts, forwards with price, WIN),
and three whole empty files: `-2026-06-30-no-result.csv` (full),
`-2026-08-03-no-result-short-weekday.csv` and `-2026-08-16-no-result-short.csv`.
