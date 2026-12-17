# DIover — parsed contract

The BDI report **DI over** under *Renda Fixa → Indicadores e Informativos* (`api_name`
`DIover`): B3's daily statistics of overnight interbank deposits (*Depósito Interfinanceiro*,
DI) — number of operations, financial volume, average rate, the DI daily factor and the
Selic rate. One row per file.

Parser: `b3_data_collector.bdi.parsers._di_over` (`SCHEMA`), built on
`_common.read_bdi_table`. Read it with `read_bdi_report("DIover", dates)` or, for a file
already on disk, `read_bdi_report_file(path, "DIover")`.

References:

- B3, *Glossário Boletim Diário do Mercado — Taxas DI Over*, 15/12/2025 (v2, March 2026:
  history extended to 40 years, yearly queries).
- B3, *Taxa DI — critério de apuração* (DI rate methodology) and *Metodologia de cálculo
  acumulado* (8-decimal daily factor, 2-decimal rate).
- B3, *CE 008/2026-VPC*: from 2026-03-31 the DI over table moved from Renda Variável to
  Renda Fixa and its history covers 1986-03-06 onwards.

**The BDI CSV is not exactly the glossary's file.** The glossary lists six columns, the
first being *Data referência* (the day the operations took place); no daily file has
it. The five other columns match, in order. The yearly export, a whole year in one
request, does have it: see [`di_over_history.md`](di_over_history.md) for the history
since 1986.

## Source file

- UTF-8 with BOM, `;`-separated, LF line endings, no quoting.
- Lines 1–6, the preamble: description (ends with a space), `Glossário;<url>`,
  `Acesse a calculadora do DI em `, `Calculadora de Renda Fixa;<url>`,
  `Esta tabela apresenta a série histórica de dados dos últimos 40 anos.`, blank.
  Two preamble lines contain `;`; the parser finds the header by its exact text, not by
  position.
- Line 7: header (Portuguese). Line 8: the single data row.
- **No footer** and no final newline; the parser accepts the end of file with or without
  it.
- **No date column**: `read_bdi_report` adds `report_date` from the S3 key (see *Dates*).

## What the parser guarantees

- The header must be exactly the 5 names below, in order (BOM removed).
- **At most one data row** (`SCHEMA.max_rows = 1`). The file carries no date, so a second
  row would be labelled with the same `report_date` without notice; it fails the day
  instead, naming the line of the first extra row.
- Every data line has exactly 5 fields.
- After the header, a single `Nenhum resultado` line returns an empty DataFrame with the
  5 columns and their dtypes (see *Empty days*). A header with nothing after it fails.
- Only `-` alone and the empty string become null; anything else that does not convert
  raises `BDIFormatError` with report, date (through `read_bdi_report`), column, line and
  value.

## Columns

| # | Column | B3 header | Glossary | Type | Unit | Observed (116 files) |
|---|---|---|---|---|---|---|
| — | `report_date` | — | 1 Data referência (not in the CSV) | date `[ns]` | — | Added by `read_bdi_report` from the S3 key. |
| 1 | `operation_count` | Número de operações | 2 | integer with thousands → `Int64` | operations | 1 to 21, no separator. The kind also accepts `1.234`. |
| 2 | `financial_volume` | Volume financeiro | 3 | decimal → `Float64` | **not stated by B3** | 2,255,965 to 3,223,718, integers without separator. Kept as published. |
| 3 | `average_rate` | Média | 4 | decimal → `Float64` | % p.a., 252 business days | `13.65`, `13.66`, `13.9`, `14.15`. Average of the day's operations; **not** the official DI (see below). |
| 4 | `daily_factor` | Fator diário | 5 | decimal → `Float64` | factor | `1.00050788`, `1.0005166`, `1.00052531`. |
| 5 | `selic_rate` | Taxa selic | 6 | decimal → `Float64` | % p.a., 252 business days | Selic rate of `report_date`. |

**Precision.** B3 computes the daily factor with 8 decimals and omits trailing zeros when
it writes rates and factors: `1,0005166` is `1,00051660` and `13,9` is `13,90`. No digit
is missing. `Float64` holds 8 decimals of a number near 1 exactly enough
(`round((1 + 13.90/100) ** (1/252), 8) == 1.0005166`); compare with a tolerance below
`1e-9`, not for equality of the text.

**Volume unit — open question.** The glossary describes the field as the total volume of
the day and gives no unit. In R$ thousand, the observed values are about R$ 2.3 to 3.2
billion a day, R$ 120 to 200 million per operation, which is plausible in the interbank
market; this was not confirmed with B3. The collector converts nothing.

## Dates: what the row refers to and when it is known

Two different dates matter for a point-in-time use of this data.

**`report_date` is the day the DI refers to.** The row in the file of date D is the DI
of D, not of D−1. Checked against the Central Bank's daily CDI series (SGS 12, the daily
rate in %, equal to `(daily_factor − 1) × 100`) on the two rate changes in the archive:

| Change | First archived file with the new factor | First SGS 12 date with the new value |
|---|---|---|
| `1.00052531` → `1.0005166` (14.15 → 13.90) | 2026-08-06 | 2026-08-06 (`0.051660`) |
| `1.0005166` → `1.00050788` (13.90 → 13.65) | 2026-09-17 | 2026-09-17 (`0.050788`) |

The glossary's "data from the previous day (D−1)" describes when the file is published
relative to the day it covers, not the date the row represents.

**The value is known only after the close of D.** B3 computes the DI of D from that day's
operations and that day's Selic, and the glossary says the file is published at the
close. **The DI of D must not be used at any moment before the close of D** — for
instance, to accrue or value anything intraday on D. This rule comes from how the DI is
computed, not from the archive: the archive cannot show the publication hour.

What the archive shows (S3 write time of the current version of each file, São Paulo
time, UTC−3; the collector runs once a day, the morning after, so these are upper bounds
of when the value was available, not publication times):

| Files with a row | Written on | São Paulo time |
|---|---|---|
| 73 | D+1 | 07:02 – 14:02 (07h: 2, 09h: 16, 10h: 16, 11h: 8, 12h: 18, 13h: 12, 14h: 1) |
| 18 | D+2 to D+23 | catch-up runs: 15 dates between 2026-06-29 and 07-31, plus 10-16, 10-20 and 11-13 |
| 25 | 2026-12-02/03, 30 to 157 days later | the manual recharge; unlike most reports, B3 still served these dates and every file has a row |

No file was written on D itself, so nothing in the archive contradicts the rule above,
and nothing confirms the hour B3 publishes: the earliest writes on D+1 (07:02 for
2026-11-23, 07:53 for 2026-12-02) only say the value existed by then. The catalog's SLA
for this report, from the B3 site, is 08:00 Brazil time. The times are those of the
current version (the listing used has no access to older versions); `raw/` is never
rewritten, so the current version is the first write.

## The daily factor, the Selic and the official DI

B3's methodology: when a day has fewer than 100 eligible operations, or less than
R$ 30 billion in eligible volume, the official DI equals that day's *Taxa Selic Over*.

What the 116 archived days show, and only that:

- Every day had between 1 and 21 operations, so **on all 116 days the official DI was the
  Selic** by that rule.
- `daily_factor` equals the factor of `selic_rate` (252-day compounding, 8 decimals) on
  all 116 days, so on these days **factor = Selic = official DI**.
- `average_rate` differs from `selic_rate` on 3 days — 2026-10-09, 2026-10-20 and
  2026-11-19: average `13.66`, Selic and factor at `13.65`. On those days the factor did
  not follow the average.

**Not verified:** which rate the factor follows on a day when the official DI differs
from the Selic (100 operations and R$ 30 billion or more). No archived day is like that.

**For consumers (ibexQuant P14):** use `daily_factor` for the DI, and check it against the
Central Bank's SGS series 12. Do not use `average_rate` as the DI: on the 3 days above it
would be wrong. When accumulating factors, B3 truncates each partial product at 16
decimals.

## Empty days

B3 marks a day without data with the line `Nenhum resultado`. Two layouts are accepted, and
both parse to an empty DataFrame with every column and dtype; any other combination fails
with `BDIFormatError`.

| Layout | Whole file | Files | First – last date |
|---|---|---:|---|
| Full | the 6-line preamble, `<header>\nNenhum resultado` | 19 | 2026-08-15 – 2026-11-28 |
| Short | `<header>\nNenhum resultado` exactly | 13 | 2026-08-16 – 2026-11-29, all Sundays |

Counts from the scan of all 148 archived files on 2026-12-13, which also found 116 files
with a row (2026-06-29 – 2026-12-11) and zero `BDIFormatError`. The full layout appears on
12 Saturdays, 3 Sundays and the national holidays 2026-09-07, 10-12, 11-02 and 11-20.

**The calendar is national.** Every national business day from 2026-06-29 to 2026-12-11
has a row, and no weekend or national holiday has one. 2026-07-09 is a São Paulo state
holiday, not a national one, and **has a row**, because the DI is
computed for national business days. The files that are missing in that range are all
weekends. Unlike other reports, DIover has no "Nenhum resultado" file on a weekday that
is not a national holiday (see [`known_data_issues.md`](../known_data_issues.md)).

Fixtures (whole real files): `DIover-2026-11-27.csv` (regular day),
`DIover-2026-11-19-average-above-selic.csv`, `DIover-2026-07-09-sao-paulo-holiday.csv`,
`DIover-2026-11-20-no-result.csv`, `DIover-2026-11-22-no-result-short.csv`.
