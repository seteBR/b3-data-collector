# InstrumentsDerivatives — parsed contract

The BDI report **Cadastro de instrumentos** under *Derivativos → Derivativos de bolsa*
(`api_name` `InstrumentsDerivatives`): a daily snapshot of every listed derivative —
futures, options on futures, options on spot and strategies (rollovers, spreads, EDS,
FRA, forward points). One row per instrument.

Parser: `b3_data_collector.bdi.parsers._instruments_derivatives` (`SCHEMA`), built on
`_common.read_bdi_table`. Read it with `read_bdi_report("InstrumentsDerivatives", dates)`
or, for a file already on disk, `read_bdi_report_file(path, "InstrumentsDerivatives")`.

Reference: B3, *Glossário InstrumentsConsolidatedFile* ("Cadastro de Instrumentos –
Listados"), v5, 02/02/2024. The BDI export carries 38 of its 52 fields. Observed values
below come from the 2026-11-27 file (9,752 instruments).

## Source file

- UTF-8 with BOM, `;`-separated, LF line endings, no quoting.
- Line 1: description; line 2: `Glossário;<url>`; line 3: blank; line 4: header (Portuguese);
  then one line per instrument; last line: the footer
  `Informamos que a tabela acima não será publicada no Boletim Completo na versão em PDF`.
- Weekends and holidays: the same preamble, header and footer, with the single data line
  `Nenhum resultado`.

## What the parser guarantees

- The header must be exactly the 38 names below, in order (compared after removing the
  BOM). Any added, removed, renamed or reordered column fails the day.
- The footer line is mandatory; a file without it (e.g. truncated) fails.
- Every data line has exactly 38 fields.
- A data section made only of `Nenhum resultado` returns an empty DataFrame with all 38
  columns and their dtypes. `Nenhum resultado` among other lines fails.
- Only `-` and the empty string become null. Any other value that does not convert to its
  column's type raises `BDIFormatError` with the report, date (when read through
  `read_bdi_report`), column, file line and value. Nothing is coerced.
- Every row and every column is returned; filtering is the consumer's job.

`read_bdi_report` adds `report_date` as the first column (see below).

## Types

| Kind | Source text | dtype |
|---|---|---|
| text | as sent, spaces kept | `string` |
| date | `dd/mm/yyyy` | `datetime64[us]`, no time zone |
| integer | digits | `Int64` |
| integer with thousands | `1.114` or `999` | `Int64` |
| decimal | `0,00025` (comma); `-0,015` is negative, `-` alone is null | `Float64` (nullable) |
| boolean | `true` / `false` / `True` (case-insensitive) | `boolean` |

**Dates are `datetime64[us]`, not `[ns]`.** `31/12/9999` is a real value (no expiry; e.g.
`CSD2`, the dollar "casado") and `datetime64[ns]` ends in 2262. Converting these columns
to `[ns]` overflows on that date. `report_date`, added by the reader, is
`datetime64[ns]`. Compare against `b3_data_collector.bdi.parsers._common.PERPETUAL_EXPIRY`
rather than hardcoding the sentinel. A null date means "not applicable"; `9999-12-31`
means "no fixed date".

## Columns

Glossary numbers refer to the InstrumentsConsolidatedFile glossary.

| # | Column | B3 header | Glossary field | Type | Notes |
|---|---|---|---|---|---|
| — | `report_date` | — | — | date `[ns]` | Added by `read_bdi_report`: the requested date (S3 key), not read from the file. |
| 1 | `ticker_symbol` | Instrumento financeiro | 2 TckrSymb | text | Unique per file. |
| 2 | `asset_code` | Ativo | 3 Asst | text | Commodity code: `WIN`, `DOL`, `DI1`, `BGI`… |
| 3 | `asset_description` | Descrição do ativo | 4 AsstDesc | text | |
| 4 | `segment` | Segmento | 5 SgmtNm | text | `FINANCIAL`, `AGRIBUSINESS`. |
| 5 | `market` | Mercado | 6 MktNm | text | `FUTURE`, `OPTIONS ON FUTURE`, `OPTIONS ON SPOT`, `FORWARD`. |
| 6 | `category` | Categoria | 7 SctyCtgyNm | text | Mostly null. `ROLLOVER`, `STOCK FUTURE`, `EDS DV01`, `EDS PU NTR`, `FORWARD RATE AGREEMENT`, `FX SWAP`, `EDS DOL DDI`, `FORWARD POINTS`, and the code `61` (DIT, TAS DI1), kept as text. |
| 7 | `expiration_date` | Data de expiração | 8 XprtnDt | date | Never null; `9999-12-31` for no expiry. |
| 8 | `expiration_code` | Código de expiração | 9 XprtnCd | text | `MYY` (`Z26`) or `MYOA` for options and strategies (`Z6F7`). |
| 9 | `trading_start_date` | Data início negócio | 10 TradgStartDt | date | |
| 10 | `trading_end_date` | Data fim negócio | 11 TradgEndDt | date | `9999-12-31` for no expiry. |
| 11 | `base_code` | Código-base | 12 BaseCd | integer | Day-count basis, `252` or `360`; only rate-quoted contracts (DI1, DAP, DDI…). |
| 12 | `conversion_criteria` | Critério de conversão | 13 ConvsCritNm | text | `Exponential`, `Linear`. |
| 13 | `maturity_date_target` | Data de maturidade alvo | 14 MtrtyDtTrgtPt | integer | **Not a date** despite the header: points at maturity (`100000`, `50000`). Name kept for compatibility. |
| 14 | `required_conversion_indicator` | Indicador de conversão | 15 ReqrdConvsInd | boolean | Rate-to-price conversion required; null for price-quoted contracts. |
| 15 | `isin_code` | Código ISIN | 16 ISIN | text | |
| 16 | `cfi_code` | Código CFI | 17 CFICd | text | |
| 17 | `delivery_notice_start_date` | Data início aviso de entrega | 18 DlvryNtceStartDt | date | Physical-delivery contracts only. |
| 18 | `delivery_notice_end_date` | Data fim aviso de entrega | 19 DlvryNtceEndDt | date | Physical-delivery contracts only. |
| 19 | `option_type` | Tipo de opção | 20 OptnTp | text | `Call`, `Put`; null for non-options. |
| 20 | `contract_multiplier` | Multiplicador do contrato | 21 CtrctMltplr | decimal | e.g. `0,2` (WIN), `330` (BGI), `0,00025` (DAP). |
| 21 | `asset_quotation_quantity` | Quantidade de ativos | 22 AsstQtnQty | integer | `1`, `1000`, … |
| 22 | `allocation_lot_size` | Tamanho de lote de alocação | 23 AllcnRndLot | integer | `1`, `5`, `10`, `100`; empty for `CSD2`. |
| 23 | `trading_currency` | Moeda negociada | 24 TradgCcy | text | `BRL`, `USD`, `EUR`, … (15 currencies). |
| 24 | `delivery_type` | Tipo de entrega | 25 DlvryTpNm | text | `Financial`, `Physical Delivery`. |
| 25 | `withdrawal_days` | Dias de saque | 26 WdrwlDays | integer with thousands | **Only columns with a thousands separator**: `1.114` = 1114. Empty for instruments expiring on the report date. |
| 26 | `working_days` | Dias úteis | 27 WrkgDays | integer with thousands | Same as above. |
| 27 | `calendar_days` | Dias corridos | 28 ClnrDays | integer with thousands | Same as above. |
| 28 | `rollover_base_price` | Preço base valor estratégia | 29 RlvrBasePricNm | text | `Last Price` for rollovers. |
| 29 | `opening_future_position_day` | Dias para posição futura | 30 OpngFutrPosDay | integer | Forward points only; empty for `FRP0`. |
| 30 | `side_type_code_1` | Código tipo estratégia 1 | 31 SdTpCd1 | text | `BUYI`, `SELL`; strategies only. |
| 31 | `underlying_ticker_symbol_1` | Símbolo subjacente 1 | 32 UndrlygTckrSymb1 | text | Strategy leg 1. |
| 32 | `side_type_code_2` | Código tipo estratégia 2 | 33 SdTpCd2 | text | `BUYI`, `SELL`. |
| 33 | `underlying_ticker_symbol_2` | Símbolo subjacente 2 | 34 UndrlygTckrSymb2 | text | Strategy leg 2. |
| 34 | `exercise_price` | Preço de exercício | 36 ExrcPric | decimal | Options only. |
| 35 | `option_style` | Estilo de opção | 37 OptnStyle | text | `EURO`, `AMER`. |
| 36 | `value_type` | Tipo de valor | 38 ValTpNm | text | `Price`, `Rate`. |
| 37 | `premium_upfront_indicator` | Indicador de prêmio antecipado | 39 PrmUpfrntInd | boolean | B3 sends both `True` and `true`. |
| 38 | `opening_position_limit_date` | Data limite posições em aberto | 40 OpngPosLmtDt | date | Options only. |

Glossary field 35 (PureGoldWght) is not in this export.

## Empty days

B3 marks a day without data with the line `Nenhum resultado`. Two layouts are accepted, and
both parse to an empty DataFrame with every column and dtype; any other combination fails
with `BDIFormatError`.

| Layout | Whole file | Files | First – last date |
|---|---|---:|---|
| Full | `description\nGlossário;<url>\n\n<header>\nNenhum resultado\nInformamos que a tabela acima não será publicada…` | 45 | 2026-07-01 – 2026-11-28 |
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
