# INDEXES — parsed contract

The BDI report **Evolução dos índices** under *Renda Variável* (`api_name` `INDEXES`): for
each B3 index, the points of the day, how many of its constituents rose or fell, its low
and high of the year, and the variation of its close over several periods. One row per
index and day.

Parser: `b3_data_collector.bdi.parsers._indexes` (`SCHEMA`), built on
`_blocks.read_bdi_blocks`. Read it with `read_bdi_report("INDEXES", dates)` or, for a file
already on disk, `read_bdi_report_file(path, "INDEXES")`.

> **Not a source for returns or for an official index series.** B3 rounds every point
> value in this report to a whole number (`176.573` is 176,573 points; the index has two
> decimals). Use it as a daily reference. The close with decimals, for returns or as the
> official series of an index, comes from B3's index publications (the index history
> files), not from this report.

## Source file

Not a table: key/value blocks, one per index.

- UTF-8 with BOM, `;`-separated, LF line endings, no quoting, no footer, no final newline
  (accepted with or without one).
- Line 1, the description, ending with a space:
  `Mostra a trajetória e mudanças nos principais índices do mercado ao longo do tempo. `;
  line 2 blank.
- Then 34 blocks, always in the same order. Each block: the index name, a blank line, and
  three sub-blocks separated by blank lines. Each sub-block: its title, a blank line, a
  header `<label>;<unit>` and one `<key>;<value>` line per key, or the line
  `Nenhum resultado` in place of header and keys.

```
IBOVESPA
                                    (blank)
Comportamento no Dia
                                    (blank)
IBOVESPA;Pontos
Abertura;176.813
...
```

| Sub-block | Unit in the header | Keys, in order |
|---|---|---|
| Comportamento no Dia | `Pontos` | Abertura, Mínimo, Máximo, Fechamento, Média aritimética (B3's spelling), Média ponderada |
| Comportamento das Ações | `Ações` | Altas, Baixas, Estáveis, Sem negociações, Total, Mínimo no ano, Máximo no ano |
| Evolução dos Fechamentos | `(%)` | Do dia, Ontem, Na semana, Em uma semana, No mês, Em um mês, No ano, Em um ano |

## What the parser guarantees

- **Strict structure:** the description, the sub-block titles and their order, the unit of
  each header, the keys and their order, and the blank lines. Anything else fails the day
  with `BDIFormatError` (report, line, value).
- **Free names:** an index that appears or disappears adds or drops a row; it does not fail
  the day. A name repeated in one file fails. The label (first field of the headers) must
  be the same in the three sub-blocks of a block.
- **Empty blocks:** a block whose three sub-blocks are `Nenhum resultado` gives no row
  (IBOVESPA BR+, on every archived day). A block with some sub-blocks empty and others
  filled fails; it was never observed.
- **Values:** converted by the type of their column; only `-` and the empty string become
  null. `total` and `no_trades` are counts without sign: a negative one fails the day.
- **Repeated lines** (see below) are removed only in their exact form, with a warning.

## Columns

`report_date` is added by `read_bdi_report` from the S3 key. The key of a row within a day
is `index_name`.

| Column | B3 key | Type | Unit | Notes |
|---|---|---|---|---|
| `index_name` | block name | `string` | — | Key of the row. |
| `index_label` | first field of the headers | `string` | — | Differs from the name for 3 indexes (table below). |
| `open_points` | Abertura | `Int64` | points | Whole points, `.` as thousands separator. |
| `min_points` | Mínimo | `Int64` | points | |
| `max_points` | Máximo | `Int64` | points | |
| `close_points` | Fechamento | `Int64` | points | |
| `average_points` | Média aritimética | `Int64` | points | |
| `weighted_average_points` | Média ponderada | `Int64` | points | Always null for BDRX. |
| `advances` | Altas | `Int64`, signed | constituents | **Not reliable from 2026-11-16** (below). Null for BDRX. |
| `declines` | Baixas | `Int64`, signed | constituents | Same. |
| `unchanged` | Estáveis | `Int64`, signed | constituents | Same. |
| `no_trades` | Sem negociações | `Int64` | constituents | Null in every archived row. |
| `total` | Total | `Int64` | constituents | |
| `year_low_points` | Mínimo no ano (value) | `Int64` | points | Written without separator: `160538 - 02 JAN`. |
| `year_low_on` | Mínimo no ano (day) | `string` | `DD MMM` | Day and Portuguese month, **no year** (below). |
| `year_high_points` | Máximo no ano (value) | `Int64` | points | |
| `year_high_on` | Máximo no ano (day) | `string` | `DD MMM` | |
| `change_day_pct` | Do dia | `Float64` | percentage points | `-0,12%` → `-0.12`. |
| `change_previous_day_pct` | Ontem | `Float64` | percentage points | Observed behaviour below. |
| `change_week_to_date_pct` | Na semana | `Float64` | percentage points | Observed behaviour below. |
| `change_one_week_pct` | Em uma semana | `Float64` | percentage points | |
| `change_month_to_date_pct` | No mês | `Float64` | percentage points | |
| `change_one_month_pct` | Em um mês | `Float64` | percentage points | |
| `change_year_to_date_pct` | No ano | `Float64` | percentage points | |
| `change_one_year_pct` | Em um ano | `Float64` | percentage points | |

**Thousands separator, not decimals.** `1.640` is 1,640 points. The low and high of the
year are written without separator at the same scale (`IFIL` closes at `1.612` with a high
of the year `1758`; `IBOVESPA` at `176.573` with `160538` and `209066`).

### Index names

The same 33 indexes have a row on every one of the 86 days with data, from 2026-06-29 to
2026-12-11; none appeared or disappeared in the archive. IBOVESPA BR+ is the 34th block and
is empty on every day.

| `index_name` | `index_label` | First day | Last day |
|---|---|---|---|
| IBOVESPA | IBOVESPA | 2026-06-29 | 2026-12-11 |
| IBRX50 | IBRX50 | 2026-06-29 | 2026-12-11 |
| IBRX100 | **IBrX100** | 2026-06-29 | 2026-12-11 |
| IFIX | IFIX | 2026-06-29 | 2026-12-11 |
| IDIVERSA B3 | IDIVERSA B3 | 2026-06-29 | 2026-12-11 |
| IBOV SD TR | IBOV SD TR | 2026-06-29 | 2026-12-11 |
| IBOV S HBETA | IBOV S HBETA | 2026-06-29 | 2026-12-11 |
| IBOV S LVOL | IBOV S LVOL | 2026-06-29 | 2026-12-11 |
| IBOVB3 PRIV | IBOVB3 PRIV | 2026-06-29 | 2026-12-11 |
| IBOVB3 ESTAT | IBOVB3 ESTAT | 2026-06-29 | 2026-12-11 |
| IBOVEQWEIGHT | IBOVEQWEIGHT | 2026-06-29 | 2026-12-11 |
| IBRASIL | IBRASIL | 2026-06-29 | 2026-12-11 |
| ICO2 | ICO2 | 2026-06-29 | 2026-12-11 |
| ISE | ISE | 2026-06-29 | 2026-12-11 |
| IEE | IEE | 2026-06-29 | 2026-12-11 |
| INDX | INDX | 2026-06-29 | 2026-12-11 |
| IMOBILIARIO | IMOBILIARIO | 2026-06-29 | 2026-12-11 |
| IMATBASICOS | **IMAT BASICOS** | 2026-06-29 | 2026-12-11 |
| ICONSUMO | ICONSUMO | 2026-06-29 | 2026-12-11 |
| IFINANCEIRO | IFINANCEIRO | 2026-06-29 | 2026-12-11 |
| UTILITIES | UTILITIES | 2026-06-29 | 2026-12-11 |
| IVBX2 | IVBX2 | 2026-06-29 | 2026-12-11 |
| IGC TRADE | IGC TRADE | 2026-06-29 | 2026-12-11 |
| ITAG | ITAG | 2026-06-29 | 2026-12-11 |
| IGC | IGC | 2026-06-29 | 2026-12-11 |
| IGNM | IGNM | 2026-06-29 | 2026-12-11 |
| MIDLARGE CAP | MIDLARGE CAP | 2026-06-29 | 2026-12-11 |
| SMALL CAP | SMALL CAP | 2026-06-29 | 2026-12-11 |
| IFIL | IFIL | 2026-06-29 | 2026-12-11 |
| BDRX | BDRX | 2026-06-29 | 2026-12-11 |
| I DIVIDENDOS | I DIVIDENDOS | 2026-06-29 | 2026-12-11 |
| AGFS | **IAGRO FFS B3** | 2026-06-29 | 2026-12-11 |
| IGPTW B3 | IGPTW B3 | 2026-06-29 | 2026-12-11 |

This table is how a consumer maps a row to an index of another source (`IBRX100` is the
IBrX 100, IBXX). It is not checked by the parser; the release scan lists any change.

### Low and high of the year: the day has no year

`year_low_on` and `year_high_on` keep B3's text (`02 JAN`, `09 OUT`), checked (Portuguese
month abbreviation, day valid for the month, `29 FEV` allowed) but not turned into a date.
The year is the calendar year of `report_date`. Check on the archive: on all 2,838 rows,
both days resolved with the year of `report_date` fall on or before `report_date`.

**Not tested at the turn of the year.** The archive starts on 2026-06-29, so no file covers
early January. Whether B3 resets the low and high on the first session of the year, and
what the day reads then, has not been observed.

### Observed behaviour of the variations

Described as seen in the 86 days with data, without an interpretation from B3:

- `change_day_pct` matches the ratio of two consecutive closes on every pair checked
  (2,442 pairs, within the rounding of the points).
- `change_previous_day_pct` ("Ontem") is the previous **calendar** day's `change_day_pct`
  when that day had a session (2,010 of 2,010 checked), and `0.00` otherwise: on every
  Monday and on the day after a national holiday (2026-09-08, 10-13, 11-03).
- `change_week_to_date_pct` ("Na semana") is `0.00` on every Friday, and on no other day.

## Data quality

**Impossible counts since 2026-11-16 (open).** From 2026-11-16 to the last archived day,
B3 publishes advances, declines or unchanged below zero or above the total, while the
three still add up to `total` (IBOVESPA 2026-11-18: `Altas;-52`, `Baixas;153`,
`Estáveis;-25`, `Total;76`). **`advances`, `declines` and `unchanged` are not reliable in
any row from 2026-11-16 on**, including the ones that look possible. 297 of the 561
sub-blocks from 2026-11-16 to 2026-12-11 have an impossible value, against none of the
2,277 before. The parser reads them as published, with sign; `total`, the points and the
variations are not affected. Fixture: `INDEXES-2026-11-16-impossible-counts.csv`
(IBOVB3 ESTAT: `Altas;-3`, `Baixas;8`, `Estáveis;2`, `Total;7`). Listed in
[`known_data_issues.md`](../known_data_issues.md) until B3 fixes it.

**`-` in the counts.** Before 2026-11-16, advances + declines + unchanged = total on every
row, counting `-` as zero: B3 writes `-` for a zero count. The parser turns `-` into null,
as everywhere in this project; a consumer that needs the zero can fill it, except for
BDRX, whose three counts are always `-` while its total is not.

**Repeated lines (2026-10-27 and 10-28).** In some sub-blocks B3 wrote every line twice,
the copy prefixed with `;`, and joined the last line to its copy:

```
IFIL;Pontos
;IFIL;Pontos
Abertura;1.640
;Abertura;1.640
...
Média ponderada;1.615;Média ponderada;1.615
```

The parser accepts only this exact form, with every copy equal to its original, drops the
copies and logs a warning with the report, the date and the sub-blocks:
2026-10-27 `IGNM/Comportamento das Ações`; 2026-10-28 `IFIL/Comportamento no Dia` and
`IFIL/Comportamento das Ações`. No other archived file has them. Any other line starting
with `;` fails. Fixture: `INDEXES-2026-10-28-repeated-lines.csv`.

## Dates: what the row refers to and when it is known

**`report_date` is the session the values refer to.** Evidence: Saturdays and Sundays are
empty; Monday's open is close to Friday's close (2026-07-13: 177,868 against 177,866); and
the close of the file of 2026-10-09 (209,066) is the value later published as
`Máximo no ano 209066 - 09 OUT`.

**The values are known only after the close of D.** The DI of D in `di_over.md` follows the
same rule; here it comes from what the values are (the close and the day's variations).
The archive gives only upper bounds of when the file was available: the daily run collects
the morning after. Of the 79 files with data written by the daily run, 63 were written on
D+1 between 07:57 and 14:05 São Paulo time and 16 from D+2 to D+23 (catch-up runs); the 7
days from 2026-12-03 to 12-11 were collected on 2026-12-14 after the fix of PR #20. No file
was written on D. The catalog's availability time for this report is 20:00 of D.

## Empty days

An empty day is the file with every sub-block `Nenhum resultado`, not a single marker line.
Both layouts parse to an empty DataFrame with every column and dtype.

| Layout | Whole file | Files | First – last date |
|---|---|---:|---|
| Full | description, blank, the 34 blocks all empty | 50 | 2026-07-01 – 2026-11-28 |
| Short | the 34 blocks all empty, no description | 12 | 2026-08-16 – 2026-11-29, all Sundays |

The short layout is accepted only when every block is empty: a file without the
description that has data fails.

Of the 62 empty files, 28 are weekends, 4 national holidays (2026-09-07, 10-12, 11-02,
11-20) and 30 weekdays: 25 written by the recharge of 2026-12-03, for dates B3 no longer
served, and 5 by the daily run (2026-07-31, 11-12, 11-13, 11-19, 11-23). All 30 are in
[`known_data_issues.md`](../known_data_issues.md). **An empty file does not prove there was
no session.**

Scan of the 148 archived files on 2026-12-14: 86 with data (2026-06-29 – 2026-12-11), 62
empty, zero `BDIFormatError`, repeated lines removed in 2 files.

Fixtures (whole real files): `INDEXES-2026-11-27.csv` (regular day),
`INDEXES-2026-11-16-impossible-counts.csv`, `INDEXES-2026-10-28-repeated-lines.csv`,
`INDEXES-2026-11-28-no-result.csv`, `INDEXES-2026-11-29-no-result-short.csv`.
