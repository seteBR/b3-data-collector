# src/b3_data_collector/bdi/parsers/_indexes.py

"""
Parser for INDEXES ("Evolução dos índices", Renda Variável).

Declares the report's block schema; parsing and every check live in
``_blocks.read_bdi_blocks``. One row per index and day. Column origins,
units, the rounding of the points, the observed behaviour of each
variation and the day the row refers to are documented in
``docs/bdi/indexes.md``.

The points are whole numbers rounded by B3: this report is not a source
for index returns or for an official index series.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

import pandas as pd

from ._blocks import BlockReportSchema, SubBlockSpec, ValueOnDaySpec, read_bdi_blocks
from ._common import ColumnKind, ColumnSpec
from ._registry import register_parser

_INTEGER   : Final[ColumnKind] = ColumnKind.INTEGER
_PERCENT   : Final[ColumnKind] = ColumnKind.PERCENT
_THOUSANDS : Final[ColumnKind] = ColumnKind.INTEGER_THOUSANDS

SCHEMA: Final[BlockReportSchema] = BlockReportSchema(
    report       = "INDEXES",
    # Ends with a space, as B3 writes it.
    description  = (
        "Mostra a trajetória e mudanças nos principais índices do mercado ao longo do tempo. "
    ),
    name_column  = "index_name",
    label_column = "index_label",
    sub_blocks   = (
        SubBlockSpec(
            title = "Comportamento no Dia",
            unit  = "Pontos",
            rows  = (
                # Whole points with "." as thousands separator ("176.813").
                ColumnSpec("Abertura", "open_points", _THOUSANDS),
                ColumnSpec("Mínimo", "min_points", _THOUSANDS),
                ColumnSpec("Máximo", "max_points", _THOUSANDS),
                ColumnSpec("Fechamento", "close_points", _THOUSANDS),
                # "aritimética": B3's spelling.
                ColumnSpec("Média aritimética", "average_points", _THOUSANDS),
                ColumnSpec("Média ponderada", "weighted_average_points", _THOUSANDS),
            ),
        ),
        SubBlockSpec(
            title = "Comportamento das Ações",
            unit  = "Ações",
            rows  = (
                # Signed: since 2026-11-16 B3 publishes impossible counts (negative,
                # or above the total) in these three; kept as published, see the doc.
                ColumnSpec("Altas", "advances", _INTEGER),
                ColumnSpec("Baixas", "declines", _INTEGER),
                ColumnSpec("Estáveis", "unchanged", _INTEGER),
                ColumnSpec("Sem negociações", "no_trades", _THOUSANDS),
                ColumnSpec("Total", "total", _THOUSANDS),
                # Points without separator and the day, no year ("160538 - 02 JAN").
                ValueOnDaySpec("Mínimo no ano", "year_low_points", "year_low_on"),
                ValueOnDaySpec("Máximo no ano", "year_high_points", "year_high_on"),
            ),
        ),
        SubBlockSpec(
            title = "Evolução dos Fechamentos",
            unit  = "(%)",
            rows  = (
                ColumnSpec("Do dia", "change_day_pct", _PERCENT),
                ColumnSpec("Ontem", "change_previous_day_pct", _PERCENT),
                ColumnSpec("Na semana", "change_week_to_date_pct", _PERCENT),
                ColumnSpec("Em uma semana", "change_one_week_pct", _PERCENT),
                ColumnSpec("No mês", "change_month_to_date_pct", _PERCENT),
                ColumnSpec("Em um mês", "change_one_month_pct", _PERCENT),
                ColumnSpec("No ano", "change_year_to_date_pct", _PERCENT),
                ColumnSpec("Em um ano", "change_one_year_pct", _PERCENT),
            ),
        ),
    ),
)


@register_parser("INDEXES")
def read_indexes(source: str | Path | bytes) -> pd.DataFrame:
    """
    Parse an "INDEXES" (Evolução dos índices) BDI report.

    One row per index with data that day: points of the day, advances and
    declines of its constituents, low and high of the year, and closing
    variations. Indexes whose blocks are all empty (IBOVESPA BR+ on every
    archived day) give no row. ``read_bdi_report`` adds ``report_date``
    from the S3 key, the session the values refer to.

    Parameters
    ----------
    source : str | Path | bytes
        Path to a downloaded CSV, or its raw bytes.

    Returns
    -------
    pd.DataFrame
        The columns of ``SCHEMA.columns``: names and day-of-year texts as
        ``string``, points and counts ``Int64``, variations ``Float64`` in
        percentage points. Empty with the same columns on a day without
        data.

    Raises
    ------
    BDIFormatError
        If the file does not match ``SCHEMA``.
    """
    return read_bdi_blocks(source, SCHEMA)
