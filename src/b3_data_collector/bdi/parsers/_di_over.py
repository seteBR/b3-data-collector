# src/b3_data_collector/bdi/parsers/_di_over.py

"""
Parser for DIover ("DI over", Renda Fixa).

Declares the report's schema; parsing and every check live in
``_common.read_bdi_table``. Column origins, units, the date the row
refers to versus when it becomes known, and how ``average_rate`` relates
to the official DI rate are documented in ``docs/bdi/di_over.md``.

The file has no date column and holds a single day, so the schema allows
at most one data row: a file with more would label every row with the
same ``report_date``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

import pandas as pd

from ._common import ColumnKind, ColumnSpec, ReportSchema, read_bdi_table
from ._registry import register_parser

_DECIMAL   : Final[ColumnKind] = ColumnKind.DECIMAL
_THOUSANDS : Final[ColumnKind] = ColumnKind.INTEGER_THOUSANDS

SCHEMA: Final[ReportSchema] = ReportSchema(
    report   = "DIover",
    # This export has no footer: it ends at the data row, without a final newline.
    footer   = None,
    max_rows = 1,
    columns  = (
        # Observed 1 to 21 with no separator; the thousands kind still accepts "1.234".
        ColumnSpec("Número de operações", "operation_count", _THOUSANDS),
        # B3 states no unit; kept as published.
        ColumnSpec("Volume financeiro", "financial_volume", _DECIMAL),
        ColumnSpec("Média", "average_rate", _DECIMAL),
        ColumnSpec("Fator diário", "daily_factor", _DECIMAL),
        ColumnSpec("Taxa selic", "selic_rate", _DECIMAL),
    ),
)


@register_parser("DIover")
def read_di_over(source: str | Path | bytes) -> pd.DataFrame:
    """
    Parse a "DIover" (DI over) BDI report.

    The day's overnight interbank deposit statistics published by B3:
    number of operations, financial volume, average rate, the DI daily
    factor and the Selic rate. One row; the file has no date column and
    ``read_bdi_report`` adds ``report_date`` from the S3 key, which is the
    day the rate refers to (not the moment it becomes known; see the doc).

    Parameters
    ----------
    source : str | Path | bytes
        Path to a downloaded CSV, or its raw bytes.

    Returns
    -------
    pd.DataFrame
        The 5 columns of ``SCHEMA``: ``operation_count`` ``Int64``, the
        rest ``Float64``. Rates in % per year (252 business days). One
        row, or empty with the same columns for a "Nenhum resultado" day.

    Raises
    ------
    BDIFormatError
        If the file does not match ``SCHEMA``, including more than one
        data row.
    """
    return read_bdi_table(source, SCHEMA)
