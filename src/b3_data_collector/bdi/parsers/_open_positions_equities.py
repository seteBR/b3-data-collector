# src/b3_data_collector/bdi/parsers/_open_positions_equities.py

"""
Parser for OpenPositionsEquities ("Posições em aberto", Derivativos).

Declares the report's schema; parsing and every check live in
``_common.read_bdi_table``. One row per instrument and day, key
``ticker_symbol``. Column origins, which columns each segment fills, how
B3 writes zero and "not applicable", the two columns missing from B3's
glossary and the coverage of the archive are documented in
``docs/bdi/open_positions_equities.md``.

Zero and null are different here: ``-`` (not applicable to the segment)
is null; an empty field in the three parts of an option position
(covered, blocked, uncovered) is B3's zero and is read as ``0``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

import pandas as pd

from ._common import ColumnKind, ColumnSpec, ReportSchema, read_bdi_table
from ._registry import register_parser

_TEXT             : Final[ColumnKind] = ColumnKind.TEXT
_THOUSANDS        : Final[ColumnKind] = ColumnKind.INTEGER_THOUSANDS
_SIGNED_THOUSANDS : Final[ColumnKind] = ColumnKind.SIGNED_INTEGER_THOUSANDS
_PRICE            : Final[ColumnKind] = ColumnKind.DECIMAL_THOUSANDS

SCHEMA: Final[ReportSchema] = ReportSchema(
    report     = "OpenPositionsEquities",
    footer     = None,
    unique_key = ("ticker_symbol",),
    columns    = (
        ColumnSpec("Instrumento financeiro", "ticker_symbol", _TEXT),
        ColumnSpec("Código ISIN", "isin_code", _TEXT),
        ColumnSpec("Ativo", "asset_code", _TEXT),
        ColumnSpec("Código de expiração", "expiration_code", _TEXT),
        ColumnSpec("Segmento", "segment", _TEXT),
        ColumnSpec("Contratos em aberto", "open_interest", _THOUSANDS),
        ColumnSpec("Variação de contratos em aberto", "open_interest_change", _SIGNED_THOUSANDS),
        # An identifier, not a quantity: kept as text.
        ColumnSpec("Identificador da distribuição", "distribution_id", _TEXT),
        # covered + blocked + uncovered = total on every archived option row
        # when empty counts as zero: B3 writes zero as an empty field here.
        ColumnSpec("Quantidade coberta", "covered_quantity", _THOUSANDS, empty_as_zero=True),
        ColumnSpec(
            "Total de posições bloqueadas", "blocked_quantity", _THOUSANDS, empty_as_zero=True
        ),
        ColumnSpec("Quantidade descoberta", "uncovered_quantity", _THOUSANDS,
                   empty_as_zero=True),
        ColumnSpec("Total de posições", "total_quantity", _THOUSANDS),
        ColumnSpec("Quantidade de tomadores", "borrower_count", _THOUSANDS),
        ColumnSpec("Quantidade de doadores", "lender_count", _THOUSANDS),
        ColumnSpec("Quantidade atual", "current_quantity", _THOUSANDS),
        # Not in B3's glossary; names translate the header literally.
        ColumnSpec("Contratos travados", "locked_contracts", _THOUSANDS),
        ColumnSpec(
            "Contratos baixados por transferência", "contracts_written_off_by_transfer",
            _THOUSANDS,
        ),
        ColumnSpec("Preço a termo", "forward_price", _PRICE),
    ),
)


@register_parser("OpenPositionsEquities")
def read_open_positions_equities(source: str | Path | bytes) -> pd.DataFrame:
    """
    Parse an "OpenPositionsEquities" (Posições em aberto) BDI report.

    Open positions at the end of the session in listed derivatives:
    futures and options open interest (FINANCIAL, AGRIBUSINESS), equity
    option positions with their coverage (EQUITY CALL, EQUITY PUT) and
    equity forwards with the average forward price (EQUITY FORWARD).
    ``read_bdi_report`` adds ``report_date`` from the S3 key, the session
    the positions refer to.

    Parameters
    ----------
    source : str | Path | bytes
        Path to a downloaded CSV, or its raw bytes.

    Returns
    -------
    pd.DataFrame
        The 18 columns of ``SCHEMA``: identifiers as ``string``, counts
        ``Int64``, ``forward_price`` ``Float64``. Empty with the same
        columns on a day without data.

    Raises
    ------
    BDIFormatError
        If the file does not match ``SCHEMA``, including a repeated
        ``ticker_symbol``.
    """
    return read_bdi_table(source, SCHEMA)
