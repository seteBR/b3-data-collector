# ConsolidatedTradesDerivatives — parsed contract

The BDI report **Negócios consolidados do pregão** under *Derivativos → Derivativos de
bolsa* (`api_name` `ConsolidatedTradesDerivatives`): the day's official summary per listed
derivative — open, min, max, average and close, settlement (*ajuste*) and previous
settlement, last bid and ask, trade and contract counts, financial volume. One row per
instrument that had trades, a settlement or a reference price that day.

Parser: `b3_data_collector.bdi.parsers._consolidated_trades_derivatives` (`SCHEMA`), built
on `_common.read_bdi_table`. Read it with
`read_bdi_report("ConsolidatedTradesDerivatives", dates)` or, for a file already on disk,
`read_bdi_report_file(path, "ConsolidatedTradesDerivatives")`.

Reference: B3, *Glossário TradeInformationConsolidated* (Negócios Consolidados do Pregão –
Listados), v3, 15/05/2023. **The BDI CSV is not that file**: the glossary describes 15
fields including the report date; the BDI export has 20 columns and no date. Columns that
exist in the glossary are mapped below; the others are documented from the files, marked
"BDI only". Observed values come from the 2026-11-27 file (7,797 instruments).

## Source file

- UTF-8 with BOM, `;`-separated, LF line endings, no quoting.
- Line 1: description; line 2: `Glossário;<url>`; line 3: blank; line 4: header (Portuguese);
  then one line per instrument.
- **No footer**: the file ends at the last data row, currently without a final newline.
  The parser accepts the end of file with or without that newline.
- **No date column**: `read_bdi_report` adds `report_date` from the S3 key.
- Weekends and holidays: the preamble and header, then the single line `Nenhum resultado`,
  no footer.

## What the parser guarantees

- The header must be exactly the 20 names below, in order (BOM removed). Any added,
  removed, renamed or reordered column fails the day.
- Every data line has exactly 20 fields; a line cut in the middle fails.
- After the header, a single `Nenhum resultado` line returns an empty DataFrame with all
  20 columns and their dtypes. `Nenhum resultado` together with other lines, or a header
  with nothing after it, fails.
- Only `-` alone and the empty string become null. `-0,015` is a negative number (spreads
  and rollovers trade at negative prices). Any other value that does not convert raises
  `BDIFormatError` with report, date (through `read_bdi_report`), column, line and value.
- Every row and column is returned; filtering is the consumer's job.

**Known limitation.** Without a footer, a file cut exactly at the end of a row looks
complete. Consumers that reconcile against another source (e.g. futures present in the
tick-by-tick data but missing here) catch it.

## Types

| Kind | Source text | dtype |
|---|---|---|
| text | as sent | `string` |
| decimal | `5564,5`, `-0,015`, `123516950035,9` (comma, no thousands separator) | `Float64` (nullable) |
| integer with thousands | `7.737.557`, `3` | `Int64` |

Prices and volumes are binary floats: compare them with a tolerance, not for exact
equality to the cent.

## Units by contract type

The collector converts nothing: each column carries the unit B3 publishes, which depends
on how the contract is quoted. The names do not say it, so check this table.

| Contract type | open / min / max / average / close / bids | `settlement_price`, `previous_settlement_price`, `settlement_change` | `settlement_rate` | Example (2026-11-27) |
|---|---|---|---|---|
| Price-quoted (WIN, IND, WDO, DOL, agro…) | points or price | same unit as the prices | **null** (never repeated) | `WINZ26`: close `177600`, settlement `177800`, previous `178728` |
| Rate-quoted (DI1, DDI, DAP, OC1…) | **rate** (% p.a.) | **PU** | settlement rate (% p.a.) | `DI1F27`: close `13.672` (rate), settlement `98787.22` (PU), settlement rate `13.669` |
| Rate-only settlement (FRC, TIE, SFR, EST, SCS) | rate | null | settlement rate | `FRCF28`: settlement rate `6.24`, no settlement price |
| Options | premium | null | null | `reference_price` carries the B3 reference premium |

`settlement_rate` was filled on 233 instruments on 2026-11-27, all of them rate-quoted
families (OC1, DI1, DDI, FRC, DAP, TIE, SFR, EST, SCS). On every price-quoted contract it
was null.

## Columns

| # | Column | B3 header | Glossary field | Type | Notes |
|---|---|---|---|---|---|
| — | `report_date` | — | (1 RptDt, not in the CSV) | date `[ns]` | Added by `read_bdi_report` from the S3 key. |
| 1 | `ticker_symbol` | Instrumento financeiro | 2 TckrSymb | text | Unique per file. |
| 2 | `isin_code` | Código ISIN | 3 ISIN | text | |
| 3 | `segment` | Segmento | 4 SgmtNm | text | `FINANCIAL`, `AGRIBUSINESS`. |
| 4 | `open_price` | Preço de abertura | BDI only | decimal | See units. |
| 5 | `min_price` | Preço mínimo | 5 MinPric | decimal | |
| 6 | `max_price` | Preço máximo | 6 MaxPric | decimal | |
| 7 | `average_price` | Preço médio | 7 TradAvrgPric | decimal | |
| 8 | `close_price` | Preço de fechamento | 8 LastPric | decimal | |
| 9 | `oscillation_pct` | Oscilação | 9 OscnPctg | decimal | As B3 sends it, in percentage points, **with no interpretation**: no single formula reproduced it on every row. |
| 10 | `settlement_price` | Ajuste | 10 AdjstdQt | decimal | The settlement price (*preço de ajuste*). Futures only; PU on rate contracts. |
| 11 | `settlement_rate` | Ajuste de referência | 11 AdjstdQtTax | decimal | Settlement as a rate; rate-quoted contracts only. |
| 12 | `previous_settlement_price` | Ajuste do dia anterior | BDI only | decimal | Same unit as `settlement_price`. |
| 13 | `reference_price` | Preço de referência | 12 RefPric | decimal | Filled for most instruments, including options without trades. |
| 14 | `settlement_change` | Variação | BDI only | decimal | `settlement_price − previous_settlement_price`: checked on all 625 instruments with a settlement on 2026-11-27, no exception. |
| 15 | `settlement_value_per_contract` | Valor do ajuste por contrato (R$) | BDI only | decimal | Settlement in R$ per contract (WINZ26: `−928 × 0.2 = −185.6`). |
| 16 | `last_bid_price` | Última oferta de compra | BDI only | decimal | |
| 17 | `last_ask_price` | Última oferta de venda | BDI only | decimal | |
| 18 | `trade_count` | Quantidade de negócios | 13 TradQty | integer with thousands | Null when there were no trades. |
| 19 | `contract_count` | Quantidade de contratos | 14 FinInstrmQty | integer with thousands | |
| 20 | `financial_volume` | Volume financeiro | 15 NtlFinVol | decimal | R$. |

## Empty days

B3 marks a day without data with the line `Nenhum resultado`. Two layouts are accepted, and
both parse to an empty DataFrame with every column and dtype; any other combination fails
with `BDIFormatError`.

| Layout | Whole file | Files | First – last date |
|---|---|---:|---|
| Full | `description\nGlossário;<url>\n\n<header>\nNenhum resultado` | 45 | 2026-07-01 – 2026-11-28 |
| Short | `<header>\nNenhum resultado` exactly (BOM and edge whitespace ignored; a `\r\n` in the middle, a footer, a partial preamble or any other line fails) | 13 | 2026-08-16 – 2026-11-29, all Sundays |

Counts from the scan of all 149 archived files on 2026-12-13, which also found
91 files with rows (2026-06-29 – 2026-12-11), no file that is only
`Nenhum resultado` and zero `BDIFormatError`. The short layout comes from Sundays requested
before the daily run stopped asking for weekends; 0.4.0 rejected it.

**An empty file is not proof that there was no session.** It means B3 answered "no
result" when the file was collected. 25 weekday files of this report fall on
weekdays that are not national holidays and were written to S3 on 2026-12-02/03, 30 to
157 days after their date, by a manual recharge that stored B3's "no result" for dates it
no longer served: 2026-07-01, 07-02, 07-03, 07-06, 07-07, 07-22, 07-27, 07-28, 07-29, 07-30, 08-03, 08-04, 08-05, 08-06, 08-07, 08-10, 08-11, 08-12, 08-13, 08-20, 08-24, 08-28, 09-14, 09-16, 09-18. For most of these dates the tick-by-tick archive has a normal
day. See [`../known_data_issues.md`](../known_data_issues.md) and its CSV for every report.


## Changes to this contract

A change in B3's layout makes parsing fail; the schema and this document are then updated
together, with a new fixture from the new layout.
