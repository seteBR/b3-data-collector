# DIover history — yearly archive since 1986

B3's full history of the **DI over** report, one file per calendar year from 1986-03-06,
archived apart from the daily files. Columns, units, precision, the relation between the
daily factor, the Selic and the official DI, and the point-in-time rule are those of the
daily report, described in [`di_over.md`](di_over.md); this page covers only what the yearly
files add or do differently.

- Collected by hand with `python -m b3_data_collector.bdi.run_yearly` (see the README).
  Content checks, keys, manifest and version rules: `bdi/_yearly_content.py` and
  `bdi/_yearly_archive.py`.
- Read with `read_di_over_history(years)`; the raw file and its provenance with
  `fetch_di_over_history_file(year, dest)` and `read_di_over_history_manifest(year)`
  (see *Reading*). Parser: `bdi/parsers/_di_over_history.py`.
- Divergences from the national calendar, one row per date:
  [`../known_data_issues/di_over_yearly_calendar.csv`](../known_data_issues/di_over_yearly_calendar.csv).

References:

- B3, *Glossário Boletim Diário do Mercado — Taxas DI Over* (v2, March 2026: history of 40
  years, queries of up to 12 months).
- B3, *CE 008/2026-VPC*: from 2026-03-31 the DI over history covers 1986-03-06 onwards.
- B3, *CE 008/2025-VTEC*: the CETIP site of historical fixed-income series, where the yearly
  DI files used to be, was shut down on 2025-12-15; the history moved to the Daily
  Bulletin.
- Lei 7.320/1985 (holidays commemorated on Mondays), amended by Lei 7.466/1986 and Lei
  7.765/1989, revoked by Lei 8.087/1990 (see *Calendar*).

## Source request

The same BDI export endpoint as the daily collection, one POST per calendar year:

```json
{"Name": "DIover", "Date": "YYYY-01-01", "FinalDate": "YYYY-12-31", "ClientId": "", "Filters": {}}
```

Both dates are inclusive (a request ending on 1987-01-02 returns the row of 1987-01-02).
B3 accepts up to 12 months per request. The answer of the export endpoint is byte for byte
the file of the CSV button on the B3 site for the same range (checked for 1986).

## Archive

```text
b3/bdi/yearly/renda_fixa/DIover/DIover-YYYY.csv             bytes as sent by B3
b3/bdi/yearly/renda_fixa/DIover/DIover-YYYY.manifest.json   provenance and checks
```

The prefix is a sibling of the daily `b3/bdi/reports/`, so the daily inventory never
lists these files. The bucket is versioned; a year is never rewritten in place.

**Manifest** (`manifest_version` 1), one per CSV:

| Field | Content |
|---|---|
| `report`, `section`, `year` | `DIover`, `renda_fixa`, the calendar year |
| `source` | `url`, `method` (`POST`) and the exact `body` sent |
| `downloaded_at` | UTC time of the download |
| `file` | `key`, S3 `version_id` of the CSV, `sha256`, `size_bytes`, `layout` |
| `content` | `rows`, `first_date`, `last_date`, `year_closed` (downloaded after 31 December, B3 time zone), `weekdays_without_row` |
| `previous_version` | `version_id` and `sha256` of the version this one replaced, or `null` |
| `revised_dates` | dates whose row changed or disappeared in a new version (only with `--allow-revisions`) |

**Current year.** The year being collected is archived up to its last published day and
downloaded again later with `--new-version`; a new version is accepted only if it adds rows
without changing any archived one. Rows of a year can therefore come from different
downloads; `downloaded_at` of each version says when.

## Source file

- UTF-8 with BOM, `;`-separated, LF line endings, no quoting, no footer, no final newline.
- Header, then one row per day: `Data referência;Número de operações;Volume financeiro;Média;Fator diário;Taxa selic`.
  The first column, `dd/mm/yyyy`, is the day the row refers to; the daily file does not
  have it (see [`di_over.md`](di_over.md), *Dates*). The other five columns are the daily
  file's, in the same order.
- Three starts of file, all with the same header and rows; which one B3 sends is not
  documented. In the 41 years requested on 2026-12-13 it followed the weekday of
  1 January:

| Layout (`file.layout`) | Before the header | Years |
|---|---|---|
| `no-preamble` | nothing (header right after the BOM) | 1986 and the years whose 1 January is a Saturday or Sunday: 1989, 1994, 1995, 2000, 2005, 2006, 2011, 2012, 2017, 2022, 2023 |
| `preamble-glossary-page` | the daily file's 6-line preamble, but with the glossary link to a B3 web page | the other years from 1987 to 2025 |
| `preamble-glossary-pdf` | the daily file's 6-line preamble byte for byte, glossary link to the PDF | 2026 |

Any other start is rejected before upload, so a layout change on B3's side stops the
download instead of reaching the archive.

## Coverage

10,186 rows, 1986-03-06 to 2026-12-11, downloaded on 2026-12-13. Every CSV was checked
against its manifest after the upload (SHA-256 recomputed from the stored bytes, size,
version, rows, first and last date).

| Year | Rows | First | Last | Layout | Bytes | SHA-256 (first 12) |
|---|---:|---|---|---|---:|---|
| 1986 | 205 | 1986-03-06 | 1986-12-30 | no-preamble | 6,327 | `76758ae59611` |
| 1987 | 243 | 1987-01-02 | 1987-12-31 | preamble-glossary-page | 8,549 | `44a4ead2f1fe` |
| 1988 | 249 | 1988-01-04 | 1988-12-30 | preamble-glossary-page | 8,868 | `c88ce1c3f9da` |
| 1989 | 243 | 1989-01-02 | 1989-12-29 | no-preamble | 7,569 | `4d30de17b6c6` |
| 1990 | 243 | 1990-01-02 | 1990-12-28 | preamble-glossary-page | 8,418 | `33673bbc473a` |
| 1991 | 249 | 1991-01-02 | 1991-12-30 | preamble-glossary-page | 8,774 | `65d8d5621de9` |
| 1992 | 247 | 1992-01-02 | 1992-12-30 | preamble-glossary-page | 8,439 | `f6c44f6bc6aa` |
| 1993 | 246 | 1993-01-04 | 1993-12-30 | preamble-glossary-page | 8,460 | `7aefa0bcc8a4` |
| 1994 | 247 | 1994-01-03 | 1994-12-30 | no-preamble | 8,153 | `fdc0708bf36d` |
| 1995 | 248 | 1995-01-02 | 1995-12-29 | no-preamble | 8,812 | `dafd8804ca5b` |
| 1996 | 250 | 1996-01-02 | 1996-12-30 | preamble-glossary-page | 9,662 | `c6739a9b37c8` |
| 1997 | 250 | 1997-01-02 | 1997-12-30 | preamble-glossary-page | 9,613 | `2963a32616a2` |
| 1998 | 249 | 1998-01-02 | 1998-12-31 | preamble-glossary-page | 12,078 | `18b9d91ceaf8` |
| 1999 | 250 | 1999-01-04 | 1999-12-31 | preamble-glossary-page | 12,139 | `9448b6cb2b5d` |
| 2000 | 250 | 2000-01-03 | 2000-12-29 | no-preamble | 11,333 | `ee6c0b526fcb` |
| 2001 | 250 | 2001-01-02 | 2001-12-31 | preamble-glossary-page | 12,017 | `40ebc67f223d` |
| 2002 | 253 | 2002-01-02 | 2002-12-31 | preamble-glossary-page | 12,045 | `c33001e123cf` |
| 2003 | 253 | 2003-01-02 | 2003-12-31 | preamble-glossary-page | 12,116 | `f434471623ca` |
| 2004 | 252 | 2004-01-02 | 2004-12-31 | preamble-glossary-page | 12,172 | `1c573970c47d` |
| 2005 | 251 | 2005-01-03 | 2005-12-30 | no-preamble | 11,416 | `e4f994c84115` |
| 2006 | 249 | 2006-01-02 | 2006-12-29 | no-preamble | 11,259 | `0e625a48e341` |
| 2007 | 250 | 2007-01-02 | 2007-12-31 | preamble-glossary-page | 11,944 | `aeec494391bd` |
| 2008 | 254 | 2008-01-02 | 2008-12-31 | preamble-glossary-page | 12,135 | `fc77cf7de0eb` |
| 2009 | 250 | 2009-01-02 | 2009-12-31 | preamble-glossary-page | 11,611 | `ea110056b7d6` |
| 2010 | 251 | 2010-01-04 | 2010-12-31 | preamble-glossary-page | 11,813 | `539004524f7e` |
| 2011 | 251 | 2011-01-03 | 2011-12-30 | no-preamble | 11,342 | `26d2c1f56f7b` |
| 2012 | 251 | 2012-01-02 | 2012-12-31 | no-preamble | 10,884 | `1a2b5b9ef833` |
| 2013 | 253 | 2013-01-02 | 2013-12-31 | preamble-glossary-page | 11,990 | `70dba76414d0` |
| 2014 | 253 | 2014-01-02 | 2014-12-31 | preamble-glossary-page | 12,394 | `843a251e9c87` |
| 2015 | 250 | 2015-01-02 | 2015-12-31 | preamble-glossary-page | 12,464 | `d72059d49ed0` |
| 2016 | 251 | 2016-01-04 | 2016-12-30 | preamble-glossary-page | 12,478 | `aa0ef4e997aa` |
| 2017 | 249 | 2017-01-02 | 2017-12-29 | no-preamble | 11,494 | `03b3aa920f73` |
| 2018 | 250 | 2018-01-02 | 2018-12-31 | preamble-glossary-page | 11,627 | `982aad9246e9` |
| 2019 | 253 | 2019-01-02 | 2019-12-31 | preamble-glossary-page | 11,453 | `729782e189dc` |
| 2020 | 251 | 2020-01-02 | 2020-12-31 | preamble-glossary-page | 11,696 | `f3ce61161e15` |
| 2021 | 251 | 2021-01-04 | 2021-12-31 | preamble-glossary-page | 11,807 | `1cdcdea1716a` |
| 2022 | 251 | 2022-01-03 | 2022-12-30 | no-preamble | 11,817 | `b4239ff766dd` |
| 2023 | 249 | 2023-01-02 | 2023-12-29 | no-preamble | 11,772 | `ab3aef891095` |
| 2024 | 253 | 2024-01-02 | 2024-12-31 | preamble-glossary-page | 12,325 | `0f307564eb45` |
| 2025 | 252 | 2025-01-02 | 2025-12-31 | preamble-glossary-page | 12,220 | `c82a3fd2b69c` |
| 2026 | 236 | 2026-01-02 | 2026-12-11 | preamble-glossary-pdf | 10,760 | `7ea612106560` |

## Reading

```python
from b3_data_collector.reader import (
    read_di_over_history, fetch_di_over_history_file, read_di_over_history_manifest,
)

history = read_di_over_history((1986, 2025))       # a year, a list, or an inclusive range
manifest = read_di_over_history_manifest(1998)     # DIOverHistoryManifest
fetched = fetch_di_over_history_file(1998, "cache/DIover-1998.csv")
assert fetched.sha256 == manifest.sha256
```

**Same frame as the daily report.** `read_di_over_history` returns `report_date`
(`datetime64[ns]`, from `Data referência`) and the five columns of
`read_bdi_report("DIover", ...)` with the same names, order and dtypes — the parser reuses
the daily schema's column declarations — so the two concatenate without conversion. A test
compares both readers' output and the values of the days they share; a change in either
parser that breaks the concatenation fails there first.

**What the parser checks**, on top of the strict layout of `read_bdi_table` (any of the
three starts of file, exact header, six fields per row, values that convert):

- at least one data row; `Nenhum resultado` is an error, not an empty year;
- every date unique, strictly increasing and inside the year requested: a 1995 row in the
  1994 file raises `BDIFormatError`.

**`0` as "not reported"**, only up to the last day B3 used it that way (constants in the
parser, measured on the whole history):

| Column | `0` becomes `<NA>` up to | A `0` after that day |
|---|---|---|
| `operation_count` | 1994-06-30 (`OPERATIONS_NOT_REPORTED_UNTIL`) | stays `0`: a day with no operation is possible (1 to 21 a day in 2026) |
| `selic_rate` | 1994-06-30 (`SELIC_NOT_REPORTED_UNTIL`) | `BDIFormatError`: corrupted data |
| `daily_factor` | 1997-12-30 (`FACTOR_NOT_REPORTED_UNTIL`) | `BDIFormatError`: corrupted data |

`-` becomes `<NA>` as in the daily parser (4 volumes in December 2025). **No value is
converted**: rates before 1998 come out as published (see *Values over time*).

**Integrity.** For each year the reader takes the manifest, then the CSV, and compares the
CSV's SHA-256 with the manifest's. A mismatch — a new version written during the read —
raises `S3ObjectChangedError`; read again. A year not archived is skipped with a warning,
as `read_bdi_report` does with dates. Reading needs only `s3:GetObject`: the current object
is read, never a given `version_id`; to reproduce a read, keep the file
(`fetch_di_over_history_file`) and its `sha256` and `version_id`.

**`DIOverHistoryManifest`** (frozen): `year`, `s3_key`, `source_url`, `downloaded_at`
(UTC, timezone-aware), `sha256`, `size_bytes`, `version_id`, `layout`, `rows`,
`first_date`, `last_date`, `year_closed`. A manifest of another `manifest_version`,
report or year, or with a missing or mistyped field, raises `ManifestFormatError`.

## Values over time

The columns keep the same names over 40 years, but not the same meaning. Everything below
was measured on the 41 archived files; nothing was converted.

| Column | Until | From | What changes |
|---|---|---|---|
| `Número de operações` | 1994-06-30: `0` on every row | 1994-07-04 | **`0` means "not reported"**, not zero operations: the same rows have volume. From 1994-07-04: 1,105 operations that day, 203 to 1,299 a day until 1997, then falling to 1–21 a day in 2026. |
| `Taxa selic` | 1994-06-30: `0` on every row | 1994-07-04 | `0` means "not reported". From 1994-07-04 to 1997-12-30 in the same convention as `Média` of that period (see below), not % p.a. |
| `Fator diário` | 1997-12-30: `0` on every row | 1998-01-02 | `0` means "not reported". **Before 1998 there is no factor in the file.** Deriving one from `Média` or `Taxa selic` would need a convention for those years that nobody has confirmed; that is the consumer's decision, not this package's. |
| `Média` | 1997-12-30 | 1998-01-02 | **Not % p.a. before 1998** (see below). % p.a., 252 business days, from 1998-01-02. |
| `Volume financeiro` | — | — | Nominal, in the currency of each period, no unit stated (see below). |

**Unit and convention by period** (parsed names; "inferred" means read from the numbers,
not confirmed with B3):

| Column | 1986-03-06 to 1994-06-30 | 1994-07-04 to 1997-12-30 | from 1998-01-02 |
|---|---|---|---|
| `operation_count` | not reported (`<NA>`) | operations in the day | operations in the day |
| `financial_volume` | nominal, cruzado to cruzeiro real, unit not stated | nominal, real, unit not stated | nominal, real, unit not stated |
| `average_rate` | % per period, not % p.a.; inferred monthly *over* (daily rate × 30); Fridays about ⅓ of other days in 1986–1988 | % per period, not % p.a.; inferred monthly *over* | % p.a., 252 business days |
| `daily_factor` | not reported (`<NA>`) | not reported (`<NA>`) | DI daily factor, 8 decimals |
| `selic_rate` | not reported (`<NA>`) | same convention as `average_rate` of the period, not % p.a. | % p.a., 252 business days |

The only `-` in the history are 4 values of `Volume financeiro`, 2025-12-08 to 2025-12-11,
the days around the CETIP migration. No other column has a missing value; the old ones are
`0`.

**`Média` before 1998 is not an annual rate.** On 1997-12-30 it reads `3,93`; on the next
business day, 1998-01-02, `38,11`, with factor `1,00128209` — exactly
`(1 + 38.11/100) ** (1/252)`. `3.93 / 30 = 0.131%` a day against `0.128%` a day for 38.11%
p.a.: the old figure is consistent with a monthly *over* rate (daily rate × 30), the usual
quote of that time. This is an inference from the numbers, not confirmed with B3's
methodology. In 1986–1988 the Friday values are about one third of the other days (ratio
0.33; 0.81 in 1989; about 1 from 1990), a convention not explained by the file. **Do not
read `Média` or `Taxa selic` before 1998 as % p.a.**, and do not compute factors from them
without checking the convention of each period.

**The factor and the average rate, 1998–2026.**

- From 1998-01-02 to 2025-12-31, on all 7,030 rows,
  `Fator diário == round((1 + Média/100) ** (1/252), 8)` (tolerance `5e-9`). The factor
  follows `Média`, also on the days `Média` differs from `Taxa selic` (for instance
  2018-03: `Média` 6.64, Selic 6.65, factor of 6.64).
- `Média` and `Taxa selic` are equal on every row from 2018-10-01 to 2025-12-31 (last
  difference on 2018-09-28), when the number of operations had fallen to 4–11 a day. This
  matches B3's rule that the DI equals the Selic when there are fewer than 100 eligible
  operations; the archive does not show from which date the rule applied.
- In 2026 the factor follows `Taxa selic` on the 3 days `Média` differs (2026-10-09, 10-20,
  11-19: `Média` 13.66, Selic and factor 13.65), as in the daily file. So the rule
  "factor = f(`Média`)" of 1998–2025 does not hold in 2026; **use `Fator diário` as
  published**, never recompute it from `Média`.

**`Volume financeiro` — not comparable across periods.** Values are nominal in the
currency of the day: cruzado (to 1989-01-15), cruzado novo, cruzeiro (from 1990-03-16),
cruzeiro real (from 1993-08-01), real (from 1994-07-01). B3 did not convert them, and the
level does not follow the conversion factors consistently: 1,294,144.8 on 1989-01-13 and
620.4 on 1989-01-18 (÷1000 at the cruzado novo), but no break at the cruzeiro real
(445,987.9 on 1993-07-30, 404,643 on 1993-08-02), and 21,740.2 on 1994-06-30 against
3,018,300 on 1994-07-04. The written format changes too: up to one decimal until 1994-06,
integers from 1994-07-04 to 2012-07-12, up to two decimals from 2012-07-13 to 2025-12-05,
`-` from 2025-12-08 to 12-11, integers again from 2025-12-12. The unit is not stated (the
daily file has the same open question).

## Calendar

Compared with the national calendar (fixed holidays, Carnival Monday and Tuesday, Good
Friday, Corpus Christi, and 20 November from 2024):

- **2000 to 2026: exact.** Every weekday without a row is a national holiday, and every
  national holiday on a weekday has no row.
- **1986 to 1999: 67 divergences**, listed in
  [`di_over_yearly_calendar.csv`](../known_data_issues/di_over_yearly_calendar.csv) with
  `kind` and `likely_cause`:

| Cause | Dates |
|---|---:|
| Holiday commemorated on the Monday of its week (Lei 7.320/1985, in force until 1990-10-30): the Monday has no row, the holiday itself has one | 21 (11 Mondays, 10 holidays) |
| Holy Thursday, every year until 1999 | 14 |
| Christmas Eve, 1990–1997 | 6 |
| Ash Wednesday, 1992–1994 | 3 |
| Bank holidays of the economic plans: Collor I (1990-03-14 to 16); likely Verão (1989-01-16/17) and Collor II (1991-02-01), not confirmed | 6 |
| Election days (1990-10-03, 1994-10-03, 1996-10-03) | 3 |
| First days of the series (1986-03-07, 11, 13) | 3 |
| Not identified | 11 |

The Lei 7.320/1985 rows are one pair per holiday (Tiradentes, Corpus Christi until
1989-05, 12 October, 2 November): no row on the Monday, a normal row on the holiday. In
1989 Finados has neither a row on its Monday (10-30) nor on the day (11-02). The
11 unidentified dates are 1987-03-25 to 04-01 (6 business days), 1988-05-13,
1989-06-12, 1989-10-03, 1993-11-24 and 1994-07-01 (the day the real was introduced).
Nothing in the file says why a day is missing; **for a business-day calendar before 2000, use the rows of this file, not
a computed calendar.**

## Dates: reference day and download day

`Data referência` is the day the DI refers to, as in the daily report (checked there
against the Central Bank's SGS 12). The point-in-time rule of [`di_over.md`](di_over.md)
holds: **the DI of D is known only after the close of D.**

A yearly file is a **retrospective snapshot**: every row was downloaded on
`downloaded_at` (2026-12-13 for the backfill), years or decades after the day it refers
to. It says nothing about when each value was first published, nor whether B3 revised it
since. For a point-in-time reconstruction, treat each row as available after the close of
its own day — the rule above — and keep `downloaded_at` and `version_id` as provenance,
not as availability times.

## Relation to the daily archive

The daily archive (`b3/bdi/reports/renda_fixa/DIover/`) starts on 2026-06-29; the yearly
file of 2026 covers 2026-01-02 to 2026-12-11, so the two overlap from 2026-06-29. The
yearly row of a day carries the same five fields, as text, as the single row of the daily
file of that day: `Data referência` D in the yearly file and `report_date` D of the daily
archive mean the same day.

**Day-by-day check, 2026-12-14** (yearly 2026 file downloaded 2026-12-13, against every
daily file archived from 2026-06-29, both through the package readers):

| | Days |
|---|---:|
| Yearly rows from 2026-06-29 (to 2026-12-11) | 116 |
| Daily files with a row (2026-06-29 to 2026-12-11) | 116 |
| In both | 116 |
| Only in the yearly file / only in the daily archive | 0 / 0 |
| Differing on `operation_count`, `financial_volume`, `average_rate`, `daily_factor`, `selic_rate` | 0, 0, 0, 0, 0 |

Every day agrees on all five values, `daily_factor` included, also on the three days where
`average_rate` is above `selic_rate` (2026-10-09, 10-20, 11-19). The tests keep one case of
it on three daily fixtures (2026-07-09, a São Paulo holiday with a row; 2026-11-19;
2026-11-27). Use the yearly files for the history before 2026-06-29 and the daily files
after; where both exist they agree.

## How this was produced

- Backfill on 2026-12-13 (`run_yearly 1986-2026`, collector at `dea5208`): 41 years
  archived, none rejected.
- Check of every CSV against its manifest from S3 and export of the 41 files: one-off
  scripts, not part of the package.
- Values and calendar measured on the exported bytes. National calendar computed (Easter
  by the Gregorian algorithm); Lei 7.320/1985 applied as amended (1 May kept on its day
  from 1986-04-23, Corpus Christi from 1989-05-11).
