# InstrumentsEquities — parsed contract

The BDI report **Cadastro de instrumentos** under *Renda variável* (`api_name`
`InstrumentsEquities`): a daily snapshot of every listed cash-equity instrument and equity
derivative — shares, units, BDRs, funds, ETFs, receipts, rights, warrants, indices,
options on equities and indices, option-exercise books, forwards, block-trade and odd-lot
books. One row per instrument.

Parser: `b3_data_collector.bdi.parsers._instruments_equities` (`SCHEMA`), built on
`_common.read_bdi_table`. Read it with `read_bdi_report("InstrumentsEquities", dates)` or,
for a file already on disk, `read_bdi_report_file(path, "InstrumentsEquities")`.

Reference: B3, *Glossário InstrumentsConsolidatedFile* ("Cadastro de Instrumentos –
Listados"), v5, 02/02/2024. The BDI export carries 30 of its 52 fields. Observed values
below come from the 2026-11-27 file (70,836 instruments).

## Source file

Same layout as [InstrumentsDerivatives](instruments_derivatives.md#source-file): UTF-8 with
BOM, `;`-separated, LF, no quoting, a three-line preamble, the header, the rows and the
footer `Informamos que a tabela acima não será publicada no Boletim Completo na versão em
PDF`; weekends and holidays carry the single data line `Nenhum resultado`.

## What the parser guarantees

The same checks as [InstrumentsDerivatives](instruments_derivatives.md#what-the-parser-guarantees),
with 30 columns: exact header, mandatory footer, exact field count, `Nenhum resultado` →
empty typed DataFrame, only `-` and empty → null, any other unconvertible value →
`BDIFormatError` (report, date, column, line, value). Every row and column is returned.

## Types

As in [InstrumentsDerivatives](instruments_derivatives.md#types); this report has no
column with a thousands separator.

**Dates are `datetime64[us]`, not `[ns]`.** `31/12/9999` is common here (open-ended
trading, no corporate-action date) and is kept as a real date; `datetime64[ns]` ends in
2262, so converting these columns to `[ns]` overflows. `report_date`, added by the reader,
is `datetime64[ns]`. Compare against `PERPETUAL_EXPIRY`. Null means "not applicable";
`9999-12-31` means "no fixed date".

Text is kept exactly as sent: B3 pads some fields internally (`PN      N2`,
`FII ZION    CI`) and a few institution names end with a space. A ticker or asset named
`TRUE` (the FII TRUE11) stays text.

## Columns

| # | Column | B3 header | Glossary field | Type | Notes |
|---|---|---|---|---|---|
| — | `report_date` | — | — | date `[ns]` | Added by `read_bdi_report`: the requested date (S3 key), not read from the file. |
| 1 | `ticker_symbol` | Instrumento financeiro | 2 TckrSymb | text | Unique per file. |
| 2 | `asset_code` | Ativo | 3 Asst | text | For options, the underlying ticker (`PETR4`). |
| 3 | `asset_description` | Descrição do ativo | 4 AsstDesc | text | |
| 4 | `segment` | Segmento | 5 SgmtNm | text | `EQUITY CALL`, `EQUITY PUT`, `CASH`, `Equity Block Trading Lot`, `EQUITY FORWARD`, `EQUITY-CASH`, `ODD LOT`, `FORWARD`, `ETF PRIMARY MARKET`. |
| 5 | `market` | Mercado | 6 MktNm | text | `EQUITY-DERIVATE`, `EQUITY-CASH`, `OPTION EXERCISE (CALL)`, `OPTIONS EXERCISE (PUT)`, `FIXED INCOME`. |
| 6 | `category` | Categoria | 7 SctyCtgyNm | text | `OPTION ON EQUITIES`, `BDR`, `SHARES`, `OPTION ON INDEX`, `FUNDS`, `COMMON EQUITIES FORWARD`, `RECEIPTS`, `ETF FOREIGN INDEX`, `ETF EQUITIES`, `UNIT`, `WARRANT`, `INDEX`, `RIGHTS`. |
| 7 | `expiration_date` | Data de expiração | 8 XprtnDt | date | Null for non-expiring instruments. |
| 8 | `trading_start_date` | Data início negócio | 10 TradgStartDt | date | `9999-12-31` and null both occur. |
| 9 | `trading_end_date` | Data fim negócio | 11 TradgEndDt | date | `9999-12-31` for open-ended trading. |
| 10 | `isin_code` | Código ISIN | 16 ISIN | text | Not unique (books of the same share). |
| 11 | `cfi_code` | Código CFI | 17 CFICd | text | |
| 12 | `option_type` | Tipo de opção | 20 OptnTp | text | `Call`, `Put`. |
| 13 | `allocation_lot_size` | Tamanho de lote de alocação | 23 AllcnRndLot | integer | `100`, `1`, `10`. |
| 14 | `trading_currency` | Moeda negociada | 24 TradgCcy | text | `BRL`. |
| 15 | `delivery_type` | Tipo de entrega | 25 DlvryTpNm | text | `FINANCIAL` (options). |
| 16 | `exercise_price` | Preço de exercício | 36 ExrcPric | decimal | Options only, comma decimal (`43,94`). |
| 17 | `option_style` | Estilo de opção | 37 OptnStyle | text | `EURO`, `AMER`. |
| 18 | `premium_upfront_indicator` | Indicador de prêmio antecipado | 39 PrmUpfrntInd | boolean | Options only. |
| 19 | `distribution_id` | Identificador da distribuição | 41 DstrbtnId | integer | Asset version; with ISIN, identifies custody instruments. Empty for indices. |
| 20 | `price_factor` | Fator de preço | 42 PricFctr | integer | Shares behind the price: `1`, `10`, `100`, `1000`. |
| 21 | `days_to_settlement` | Dias para liquidação | 43 DaysToSttlm | integer | `1`, `2`; empty for option-exercise books. |
| 22 | `series_type` | Tipo de série | 44 SrsTpNm | text | `SEM CORRECAO`, `OPCOES EM PONTOS DE INDICES`. |
| 23 | `protection_flag` | Indicador de proteção | 45 PrtcnFlg | boolean | Option protected against corporate events. |
| 24 | `automatic_exercise_indicator` | Exercício automático | 46 AutomtcExrcInd | boolean | |
| 25 | `specification_code` | Código de especificação | 47 SpcfctnCd | text | `ON`, `PN`, `CI`, `DRN`…, padded as sent. |
| 26 | `corporation_name` | Nome da instituição | 48 CrpnNm | text | |
| 27 | `corporate_action_start_date` | Data início de evento corporativo | 49 CorpActnStartDt | date | Mostly `9999-12-31`. |
| 28 | `custody_treatment_type` | Tipo de tratamento de custódia | 50 CtdyTrtmntTpNm | text | `FUNGIBLE`, `NON FUNGIBLE`. |
| 29 | `market_capitalisation` | Capital social | 51 MktCptlstn | integer | Share capital, as sent. |
| 30 | `corporate_governance_level` | Nível de governança corporativa | 52 CorpGovnLvlNm | text | `NOVO MERCADO`, `NIVEL 2`, `NIVEL 1`, `MERCADO DE BALCÃO`, `BOVESPA MAIS`, `M2`. |

## Empty days

B3 marks a day without data with the line `Nenhum resultado`. Two layouts are accepted, and
both parse to an empty DataFrame with every column and dtype; any other combination fails
with `BDIFormatError`.

| Layout | Whole file | Files | First – last date |
|---|---|---:|---|
| Full | `description\nGlossário;<url>\n\n<header>\nNenhum resultado\nInformamos que a tabela acima não será publicada…` | 46 | 2026-07-01 – 2026-11-28 |
| Short | `<header>\nNenhum resultado` exactly (BOM and edge whitespace ignored; a `\r\n` in the middle, a footer, a partial preamble or any other line fails) | 13 | 2026-08-16 – 2026-11-29, all Sundays |

Counts from the scan of all 147 archived files on 2026-12-13, which also found
88 files with rows (2026-06-29 – 2026-12-11), no file that is only
`Nenhum resultado` and zero `BDIFormatError`. The short layout comes from Sundays requested
before the daily run stopped asking for weekends; 0.4.0 rejected it.

**An empty file is not proof that there was no session.** It means B3 answered "no
result" when the file was collected. 25 weekday files of this report (plus 2026-08-26,
below) fall on
weekdays that are not national holidays and were written to S3 on 2026-12-02/03, 30 to
157 days after their date, by a manual recharge that stored B3's "no result" for dates it
no longer served: 2026-07-01, 07-02, 07-03, 07-06, 07-07, 07-22, 07-27, 07-28, 07-29, 07-30, 08-03, 08-04, 08-05, 08-06, 08-07, 08-10, 08-11, 08-12, 08-13, 08-20, 08-24, 08-28, 09-14, 09-16, 09-18. For most of these dates the tick-by-tick archive has a normal
day. See [`../known_data_issues.md`](../known_data_issues.md) and its CSV for every report.

**2026-08-26, likely recharge, to confirm.** This report also has an empty file for 2026-08-26, written on 2026-12-03, while `InstrumentsDerivatives` and `ConsolidatedTradesDerivatives` have data for that day collected at the time and the RV ticks have a normal day (3,694,239 trades). Probably the ~16 MB file was not collected that day and the recharge stored the placeholder; listed apart until confirmed.


## Changes to this contract

A change in B3's layout makes parsing fail; the schema and this document are then updated
together, with a new fixture from the new layout.
