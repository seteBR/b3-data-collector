# src/b3_data_collector/bdi/parsers/_instruments_derivatives.py

"""
Parser for InstrumentsDerivatives ("Cadastro de instrumentos", Derivativos).

Declares the report's schema; parsing and every check live in
``_common.read_bdi_table``. Column origins, types and observed codes are
documented in ``docs/bdi/instruments_derivatives.md``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

import pandas as pd

from ._common import TABLE_FOOTER, ColumnKind, ColumnSpec, ReportSchema, read_bdi_table
from ._registry import register_parser

_TEXT      : Final[ColumnKind] = ColumnKind.TEXT
_DATE      : Final[ColumnKind] = ColumnKind.DATE
_INTEGER   : Final[ColumnKind] = ColumnKind.INTEGER
_THOUSANDS : Final[ColumnKind] = ColumnKind.INTEGER_THOUSANDS
_DECIMAL   : Final[ColumnKind] = ColumnKind.DECIMAL
_BOOLEAN   : Final[ColumnKind] = ColumnKind.BOOLEAN

SCHEMA: Final[ReportSchema] = ReportSchema(
    report  = "InstrumentsDerivatives",
    footer  = TABLE_FOOTER,
    columns = (
        ColumnSpec("Instrumento financeiro",          "ticker_symbol",                 _TEXT),
        ColumnSpec("Ativo",                           "asset_code",                    _TEXT),
        ColumnSpec("Descrição do ativo",              "asset_description",             _TEXT),
        ColumnSpec("Segmento",                        "segment",                       _TEXT),
        ColumnSpec("Mercado",                         "market",                        _TEXT),
        ColumnSpec("Categoria",                       "category",                      _TEXT),
        ColumnSpec("Data de expiração",               "expiration_date",               _DATE),
        ColumnSpec("Código de expiração",             "expiration_code",               _TEXT),
        ColumnSpec("Data início negócio",             "trading_start_date",            _DATE),
        ColumnSpec("Data fim negócio",                "trading_end_date",              _DATE),
        ColumnSpec("Código-base",                     "base_code",                     _INTEGER),
        ColumnSpec("Critério de conversão",           "conversion_criteria",           _TEXT),
        # Despite B3's header ("Data de..."), this is a number of points at
        # maturity (e.g. 100000), not a date. Name kept for compatibility.
        ColumnSpec("Data de maturidade alvo",         "maturity_date_target",          _INTEGER),
        ColumnSpec("Indicador de conversão",          "required_conversion_indicator", _BOOLEAN),
        ColumnSpec("Código ISIN",                     "isin_code",                     _TEXT),
        ColumnSpec("Código CFI",                      "cfi_code",                      _TEXT),
        ColumnSpec("Data início aviso de entrega",    "delivery_notice_start_date",    _DATE),
        ColumnSpec("Data fim aviso de entrega",       "delivery_notice_end_date",      _DATE),
        ColumnSpec("Tipo de opção",                   "option_type",                   _TEXT),
        ColumnSpec("Multiplicador do contrato",       "contract_multiplier",           _DECIMAL),
        ColumnSpec("Quantidade de ativos",            "asset_quotation_quantity",      _INTEGER),
        ColumnSpec("Tamanho de lote de alocação",     "allocation_lot_size",           _INTEGER),
        ColumnSpec("Moeda negociada",                 "trading_currency",              _TEXT),
        ColumnSpec("Tipo de entrega",                 "delivery_type",                 _TEXT),
        # The three day counts are the only columns where B3 writes a
        # thousands separator ("1.114" for long-dated rate contracts).
        ColumnSpec("Dias de saque",                   "withdrawal_days",               _THOUSANDS),
        ColumnSpec("Dias úteis",                      "working_days",                  _THOUSANDS),
        ColumnSpec("Dias corridos",                   "calendar_days",                 _THOUSANDS),
        ColumnSpec("Preço base valor estratégia",     "rollover_base_price",           _TEXT),
        ColumnSpec("Dias para posição futura",        "opening_future_position_day",   _INTEGER),
        ColumnSpec("Código tipo estratégia 1",        "side_type_code_1",              _TEXT),
        ColumnSpec("Símbolo subjacente 1",            "underlying_ticker_symbol_1",    _TEXT),
        ColumnSpec("Código tipo estratégia 2",        "side_type_code_2",              _TEXT),
        ColumnSpec("Símbolo subjacente 2",            "underlying_ticker_symbol_2",    _TEXT),
        ColumnSpec("Preço de exercício",              "exercise_price",                _DECIMAL),
        ColumnSpec("Estilo de opção",                 "option_style",                  _TEXT),
        ColumnSpec("Tipo de valor",                   "value_type",                    _TEXT),
        ColumnSpec("Indicador de prêmio antecipado",  "premium_upfront_indicator",     _BOOLEAN),
        ColumnSpec("Data limite posições em aberto",  "opening_position_limit_date",   _DATE),
    ),
)


@register_parser("InstrumentsDerivatives")
def read_instruments_derivatives(source: str | Path | bytes) -> pd.DataFrame:
    """
    Parse an "InstrumentsDerivatives" (Cadastro de instrumentos) BDI report.

    A daily snapshot of every listed derivative: futures, options on
    futures and on spot, and strategies (rollovers, spreads). One row per
    instrument, every row and column kept.

    Parameters
    ----------
    source : str | Path | bytes
        Path to a downloaded CSV, or its raw bytes.

    Returns
    -------
    pd.DataFrame
        The 38 columns of ``SCHEMA``. Dates are ``datetime64[us]`` with
        ``31/12/9999`` kept as a real date; see
        ``docs/bdi/instruments_derivatives.md``. Empty, with the same
        columns, for a "Nenhum resultado" day.

    Raises
    ------
    BDIFormatError
        If the file does not match ``SCHEMA``.
    """
    return read_bdi_table(source, SCHEMA)
