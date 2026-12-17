# src/b3_data_collector/bdi/parsers/_instruments_equities.py

"""
Parser for InstrumentsEquities ("Cadastro de instrumentos", Renda variável).

Declares the report's schema; parsing and every check live in
``_common.read_bdi_table``. Column origins, types and observed codes are
documented in ``docs/bdi/instruments_equities.md``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

import pandas as pd

from ._common import TABLE_FOOTER, ColumnKind, ColumnSpec, ReportSchema, read_bdi_table
from ._registry import register_parser

_TEXT    : Final[ColumnKind] = ColumnKind.TEXT
_DATE    : Final[ColumnKind] = ColumnKind.DATE
_INTEGER : Final[ColumnKind] = ColumnKind.INTEGER
_DECIMAL : Final[ColumnKind] = ColumnKind.DECIMAL
_BOOLEAN : Final[ColumnKind] = ColumnKind.BOOLEAN

SCHEMA: Final[ReportSchema] = ReportSchema(
    report  = "InstrumentsEquities",
    footer  = TABLE_FOOTER,
    columns = (
        ColumnSpec("Instrumento financeiro",            "ticker_symbol",                _TEXT),
        ColumnSpec("Ativo",                             "asset_code",                   _TEXT),
        ColumnSpec("Descrição do ativo",                "asset_description",            _TEXT),
        ColumnSpec("Segmento",                          "segment",                      _TEXT),
        ColumnSpec("Mercado",                           "market",                       _TEXT),
        ColumnSpec("Categoria",                         "category",                     _TEXT),
        ColumnSpec("Data de expiração",                 "expiration_date",              _DATE),
        ColumnSpec("Data início negócio",               "trading_start_date",           _DATE),
        ColumnSpec("Data fim negócio",                  "trading_end_date",             _DATE),
        ColumnSpec("Código ISIN",                       "isin_code",                    _TEXT),
        ColumnSpec("Código CFI",                        "cfi_code",                     _TEXT),
        ColumnSpec("Tipo de opção",                     "option_type",                  _TEXT),
        ColumnSpec("Tamanho de lote de alocação",       "allocation_lot_size",          _INTEGER),
        ColumnSpec("Moeda negociada",                   "trading_currency",             _TEXT),
        ColumnSpec("Tipo de entrega",                   "delivery_type",                _TEXT),
        ColumnSpec("Preço de exercício",                "exercise_price",               _DECIMAL),
        ColumnSpec("Estilo de opção",                   "option_style",                 _TEXT),
        ColumnSpec("Indicador de prêmio antecipado",    "premium_upfront_indicator",    _BOOLEAN),
        ColumnSpec("Identificador da distribuição",     "distribution_id",              _INTEGER),
        ColumnSpec("Fator de preço",                    "price_factor",                 _INTEGER),
        ColumnSpec("Dias para liquidação",              "days_to_settlement",           _INTEGER),
        ColumnSpec("Tipo de série",                     "series_type",                  _TEXT),
        ColumnSpec("Indicador de proteção",             "protection_flag",              _BOOLEAN),
        ColumnSpec("Exercício automático",              "automatic_exercise_indicator", _BOOLEAN),
        ColumnSpec("Código de especificação",           "specification_code",           _TEXT),
        ColumnSpec("Nome da instituição",               "corporation_name",             _TEXT),
        ColumnSpec("Data início de evento corporativo", "corporate_action_start_date",  _DATE),
        ColumnSpec("Tipo de tratamento de custódia",    "custody_treatment_type",       _TEXT),
        ColumnSpec("Capital social",                    "market_capitalisation",        _INTEGER),
        ColumnSpec("Nível de governança corporativa",   "corporate_governance_level",   _TEXT),
    ),
)


@register_parser("InstrumentsEquities")
def read_instruments_equities(source: str | Path | bytes) -> pd.DataFrame:
    """
    Parse an "InstrumentsEquities" (Cadastro de instrumentos) BDI report.

    A daily snapshot of every listed cash-equity instrument and equity
    derivative: shares, units, BDRs, funds, receipts, options on equities
    and indices, forwards, block-trade and odd-lot books. One row per
    instrument, every row and column kept.

    Parameters
    ----------
    source : str | Path | bytes
        Path to a downloaded CSV, or its raw bytes.

    Returns
    -------
    pd.DataFrame
        The 30 columns of ``SCHEMA``. Dates are ``datetime64[us]`` with
        ``31/12/9999`` kept as a real date; see
        ``docs/bdi/instruments_equities.md``. Empty, with the same
        columns, for a "Nenhum resultado" day.

    Raises
    ------
    BDIFormatError
        If the file does not match ``SCHEMA``.
    """
    return read_bdi_table(source, SCHEMA)
