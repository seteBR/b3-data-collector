# src/b3_data_collector/bdi/parsers/_consolidated_trades_derivatives.py

"""
Parser for ConsolidatedTradesDerivatives ("Negócios consolidados do pregão",
Derivativos).

Declares the report's schema; parsing and every check live in
``_common.read_bdi_table``. Column origins, units per contract type and
observed values are documented in
``docs/bdi/consolidated_trades_derivatives.md``.

The collector converts no units: rate-quoted contracts (DI1, DAP, DDI…)
carry open/min/max/close in rate and the settlement price in PU, exactly
as B3 publishes them.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

import pandas as pd

from ._common import ColumnKind, ColumnSpec, ReportSchema, read_bdi_table
from ._registry import register_parser

_TEXT      : Final[ColumnKind] = ColumnKind.TEXT
_DECIMAL   : Final[ColumnKind] = ColumnKind.DECIMAL
_THOUSANDS : Final[ColumnKind] = ColumnKind.INTEGER_THOUSANDS

SCHEMA: Final[ReportSchema] = ReportSchema(
    report  = "ConsolidatedTradesDerivatives",
    # This export has no footer: it ends at the last data row.
    footer  = None,
    columns = (
        ColumnSpec("Instrumento financeiro", "ticker_symbol", _TEXT),
        ColumnSpec("Código ISIN", "isin_code", _TEXT),
        ColumnSpec("Segmento", "segment", _TEXT),
        ColumnSpec("Preço de abertura", "open_price", _DECIMAL),
        ColumnSpec("Preço mínimo", "min_price", _DECIMAL),
        ColumnSpec("Preço máximo", "max_price", _DECIMAL),
        ColumnSpec("Preço médio", "average_price", _DECIMAL),
        ColumnSpec("Preço de fechamento", "close_price", _DECIMAL),
        ColumnSpec("Oscilação", "oscillation_pct", _DECIMAL),
        ColumnSpec("Ajuste", "settlement_price", _DECIMAL),
        ColumnSpec("Ajuste de referência", "settlement_rate", _DECIMAL),
        ColumnSpec("Ajuste do dia anterior", "previous_settlement_price", _DECIMAL),
        ColumnSpec("Preço de referência", "reference_price", _DECIMAL),
        ColumnSpec("Variação", "settlement_change", _DECIMAL),
        ColumnSpec("Valor do ajuste por contrato (R$)", "settlement_value_per_contract", _DECIMAL),
        ColumnSpec("Última oferta de compra", "last_bid_price", _DECIMAL),
        ColumnSpec("Última oferta de venda", "last_ask_price", _DECIMAL),
        # Counts are the only columns with a thousands separator ("7.737.557").
        ColumnSpec("Quantidade de negócios", "trade_count", _THOUSANDS),
        ColumnSpec("Quantidade de contratos", "contract_count", _THOUSANDS),
        ColumnSpec("Volume financeiro", "financial_volume", _DECIMAL),
    ),
)


@register_parser("ConsolidatedTradesDerivatives")
def read_consolidated_trades_derivatives(source: str | Path | bytes) -> pd.DataFrame:
    """
    Parse a "ConsolidatedTradesDerivatives" (Negócios consolidados) BDI report.

    The day's official summary per listed derivative: open, min, max,
    average and close, settlement (ajuste) and previous settlement, last
    bid and ask, trade and contract counts and financial volume. One row
    per instrument, every row and column kept. The file has no date
    column; ``read_bdi_report`` adds ``report_date`` from the S3 key.

    Parameters
    ----------
    source : str | Path | bytes
        Path to a downloaded CSV, or its raw bytes.

    Returns
    -------
    pd.DataFrame
        The 20 columns of ``SCHEMA``: prices ``Float64``, counts ``Int64``.
        Units depend on the contract; see
        ``docs/bdi/consolidated_trades_derivatives.md``. Empty, with the
        same columns, for a "Nenhum resultado" day.

    Raises
    ------
    BDIFormatError
        If the file does not match ``SCHEMA``.
    """
    return read_bdi_table(source, SCHEMA)
