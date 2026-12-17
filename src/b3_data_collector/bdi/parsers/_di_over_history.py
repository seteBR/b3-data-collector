# src/b3_data_collector/bdi/parsers/_di_over_history.py

"""
Parser for the yearly DIover export (the DI over history, one calendar year
per file).

Responsibilities
----------------
- Declare the yearly file's schema: ``Data referência`` first, then the
  five columns of the daily ``DIover`` schema, reused as they are, so both
  parsers stay in step.
- Return the same columns, names, order and dtypes as
  ``read_bdi_report("DIover", ...)``: ``report_date`` (``datetime64[ns]``)
  and the five daily columns. A history and a daily frame can be
  concatenated without any conversion.
- Check what ``read_bdi_table`` cannot know: the dates are unique,
  strictly increasing and inside the file's year.
- Turn B3's ``0`` into ``<NA>`` where it means "not reported", only up to
  the last date it carries that meaning; a ``0`` after that date fails.

Not here: the content checks made before archiving (``bdi._yearly_content``),
S3 (``reader``), and any conversion of values. Rates before 1998 follow
another convention and are returned as published; see
``docs/bdi/di_over_history.md``.

Not registered by ``api_name``: ``DIover`` is the daily report.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Final

import pandas as pd

from ._common import (
    BDIFormatError,
    ColumnKind,
    ColumnSpec,
    ReportSchema,
    read_bdi_table,
)
from ._di_over import SCHEMA as DAILY_SCHEMA

# --- Module constants ---

REPORT_NAME : Final[str] = "DIover (yearly)"
DATE_COLUMN : Final[str] = "report_date"

# Last day on which B3 writes 0 for "not reported" in each column (measured
# on the whole history, 1986 to 2026). Up to and including these days a 0
# becomes <NA>; see docs/bdi/di_over_history.md, "Values over time".
OPERATIONS_NOT_REPORTED_UNTIL : Final[date] = date(1994, 6, 30)
SELIC_NOT_REPORTED_UNTIL      : Final[date] = date(1994, 6, 30)
FACTOR_NOT_REPORTED_UNTIL     : Final[date] = date(1997, 12, 30)

# (column, last "not reported" day, whether a 0 after that day is valid).
# A day with no operation is possible today (1 to 21 a day in 2026); a
# Selic or a factor of 0 is not.
_ZERO_AS_NOT_REPORTED: Final[tuple[tuple[str, date, bool], ...]] = (
    ("operation_count", OPERATIONS_NOT_REPORTED_UNTIL, True),
    ("selic_rate", SELIC_NOT_REPORTED_UNTIL, False),
    ("daily_factor", FACTOR_NOT_REPORTED_UNTIL, False),
)

SCHEMA: Final[ReportSchema] = ReportSchema(
    report         = REPORT_NAME,
    # Ends at the last data row, like the daily file.
    footer         = None,
    # A yearly answer never says "Nenhum resultado"; the collector does not
    # archive one, so here it is a format error like any other text.
    no_result_line = None,
    # Some years open on the header, with no description (see the doc).
    preamble_required = False,
    columns        = (
        ColumnSpec("Data referência", DATE_COLUMN, ColumnKind.DATE),
        *DAILY_SCHEMA.columns,
    ),
)


# --- Public API ---

def read_di_over_history_file(source: str | Path | bytes, year: int) -> pd.DataFrame:
    """
    Parse one yearly DIover file.

    Parameters
    ----------
    source : str | Path | bytes
        Path to a downloaded yearly CSV, or its raw bytes. Any of the three
        known starts of file is accepted (the header is found by its text).
    year : int
        Calendar year of the file; every row must fall inside it.

    Returns
    -------
    pd.DataFrame
        ``report_date`` (``datetime64[ns]``, the day the DI refers to),
        ``operation_count`` (``Int64``), ``financial_volume``,
        ``average_rate``, ``daily_factor`` and ``selic_rate`` (``Float64``),
        one row per day in date order. ``<NA>`` where B3 wrote ``-``, and
        where it wrote ``0`` for "not reported" (operations and Selic up to
        1994-06-30, factor up to 1997-12-30).

    Raises
    ------
    BDIFormatError
        If the file does not match ``SCHEMA``, has no data row, has a
        repeated, out-of-order or out-of-year date, or a ``0`` Selic or
        factor after its last "not reported" day.
    """
    frame = read_bdi_table(source, SCHEMA)
    if frame.empty:
        raise BDIFormatError(REPORT_NAME, f"no data rows in the file of {year}")

    frame[DATE_COLUMN] = frame[DATE_COLUMN].astype("datetime64[ns]")
    _check_dates(frame[DATE_COLUMN], year)
    for column, last_not_reported, zero_valid_after in _ZERO_AS_NOT_REPORTED:
        _null_not_reported(frame, column, last_not_reported, zero_valid_after)
    return frame


# --- Internal helpers ---

def _check_dates(dates: pd.Series, year: int) -> None:
    outside = dates[dates.dt.year != year]
    if not outside.empty:
        raise BDIFormatError(
            REPORT_NAME, f"date outside {year}",
            trade_date=outside.iloc[0].date(), column=DATE_COLUMN,
        )
    not_after_previous = dates[dates.diff() <= pd.Timedelta(0)]
    if not not_after_previous.empty:
        raise BDIFormatError(
            REPORT_NAME, "dates must be unique and strictly increasing",
            trade_date=not_after_previous.iloc[0].date(), column=DATE_COLUMN,
        )


def _null_not_reported(
    frame             : pd.DataFrame,
    column            : str,
    last_not_reported : date,
    zero_valid_after  : bool,
) -> None:
    is_zero = frame[column].eq(0).fillna(False)
    in_period = frame[DATE_COLUMN] <= pd.Timestamp(last_not_reported)
    late_zero = is_zero & ~in_period
    if late_zero.any() and not zero_valid_after:
        first = frame.loc[late_zero, DATE_COLUMN].iloc[0].date()
        raise BDIFormatError(
            REPORT_NAME,
            f"0 after {last_not_reported}, the last day B3 used it for 'not reported'",
            trade_date=first, column=column, value="0",
        )
    frame.loc[is_zero & in_period, column] = pd.NA
