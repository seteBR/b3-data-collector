# src/b3_data_collector/bdi/parsers/_common.py

"""
Shared parsing helpers reused across individual report parsers.

The main piece is ``read_bdi_table``: a strict reader for the BDI CSV
export, driven by a ``ReportSchema`` declared in each report module. It
knows the layout BDI table exports share — a free-text preamble, the
column header, the data rows and, for some reports, a fixed footer line —
and checks all of it instead of skipping lines by position:

- the header must match the schema exactly (names and order), so a
  layout change makes the day fail instead of shifting columns;
- when the schema declares a footer it is mandatory, so a truncated file
  fails too. Reports without a footer end at the last data row, with or
  without a final newline; a file cut exactly at the end of a row cannot
  be detected there;
- every data row must have exactly one field per column;
- when the schema declares ``max_rows``, more data rows than that fail.
  Reports whose file has no date column and holds a single day use it, so
  extra rows are never labelled with the same date without notice;
- when the schema declares a no-result line, a data section made only of
  that line (weekends, holidays) is a valid, empty table; the line mixed
  with other rows fails. B3 also published a short variant, made of the
  header and that line only (no preamble, no footer); it is accepted only
  when the whole file is exactly that, and any other file that opens on
  the header fails;
- values are read as text and converted by the kind declared for their
  column. Only ``"-"`` and the empty string become null (``"-0,015"`` is a
  negative number), except that a column declared ``empty_as_zero`` reads
  the empty string as ``0`` (where the report is shown to write zero that
  way); any other value that does not convert raises ``BDIFormatError``
  naming the column, the file line and the value. Nothing is coerced
  silently;
- when the schema declares a ``unique_key``, two rows with the same key
  fail the day.

What does not belong here: which columns a report has and their types
(each report module declares its schema), and any filtering of rows or
columns (that is the consumer's job; parsers return everything).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Final

import numpy as np
import pandas as pd

# Sentinel expiry/end date BDI uses for instruments with no fixed maturity
# or closing date (e.g. common equities, ETFs still trading, the CSD dollar
# spread). Parsers keep it as a real date, never as null: "no expiry" and
# "not applicable" are different facts. Exposed as one canonical constant
# so downstream code can compare against it instead of hardcoding
# "9999-12-31".
PERPETUAL_EXPIRY: Final[date] = date(9999, 12, 31)

NULL_MARKERS    : Final[frozenset[str]] = frozenset({"-", ""})

# Last line of the instrument registry exports. Other reports (e.g. the
# consolidated trades) have no footer.
TABLE_FOOTER: Final[str] = (
    "Informamos que a tabela acima não será publicada no Boletim Completo na versão em PDF"
)
NO_RESULT_LINE  : Final[str] = "Nenhum resultado"
# ``DataFrame.attrs`` key a parser sets when it removed lines B3 repeated in
# the export (see ``_blocks``); ``read_bdi_report_file`` logs it as a warning.
REPAIRED_SUB_BLOCKS_ATTR : Final[str] = "bdi_repaired_sub_blocks"
FIELD_SEPARATOR : Final[str] = ";"
BDI_DATE_FORMAT : Final[str] = "%d/%m/%Y"

# datetime64[ns] ends in 2262 and cannot hold PERPETUAL_EXPIRY.
DATE_DTYPE : Final[str] = "datetime64[us]"

# Lines searched for the header. The preamble is a few lines of free text
# whose length B3 may change; the header is never far below it.
_HEADER_SEARCH_LINES : Final[int] = 20

_DATE_PATTERN               : Final[re.Pattern[str]] = re.compile(r"\d{2}/\d{2}/\d{4}")
_INTEGER_PATTERN            : Final[re.Pattern[str]] = re.compile(r"-?\d+")
_INTEGER_THOUSANDS_PATTERN  : Final[re.Pattern[str]] = re.compile(r"\d{1,3}(\.\d{3})+|\d+")
_DECIMAL_PATTERN            : Final[re.Pattern[str]] = re.compile(r"-?\d+(,\d+)?")
_SIGNED_INTEGER_THOUSANDS_PATTERN : Final[re.Pattern[str]] = re.compile(
    r"-?(\d{1,3}(\.\d{3})+|\d+)"
)
_DECIMAL_THOUSANDS_PATTERN  : Final[re.Pattern[str]] = re.compile(
    r"(\d{1,3}(\.\d{3})+|\d+),\d+"
)
_PERCENT_PATTERN            : Final[re.Pattern[str]] = re.compile(
    r"-?(\d{1,3}(\.\d{3})+|\d+),\d+%"
)
_BOOLEAN_VALUES             : Final[dict[str, bool]] = {"true": True, "false": False}


# --- Errors ---

class BDIFormatError(ValueError):
    """
    A BDI file does not match the layout declared for its report.

    Raised for a header that differs from the schema, a missing footer, a
    row with the wrong number of fields, or a value that does not convert
    to its column's kind. The whole day is rejected: nothing is coerced
    or skipped.

    Parameters
    ----------
    report : str
        Report ``api_name``.
    reason : str
        What is wrong.
    trade_date : date | None
        Date of the file, when known. The parser only sees bytes; readers
        that know the date fill it in with ``with_trade_date``.
    column : str | None
        Canonical column name, for value errors.
    line : int | None
        1-based line number in the file.
    value : str | None
        Offending raw value.
    """

    def __init__(
        self,
        report     : str,
        reason     : str,
        *,
        trade_date : date | None = None,
        column     : str | None = None,
        line       : int | None = None,
        value      : str | None = None,
    ) -> None:
        self.report     : str = report
        self.reason     : str = reason
        self.trade_date : date | None = trade_date
        self.column     : str | None = column
        self.line       : int | None = line
        self.value      : str | None = value
        super().__init__(self._message())

    def with_trade_date(self, trade_date: date) -> BDIFormatError:
        """
        Return a copy of this error with ``trade_date`` set.

        Parameters
        ----------
        trade_date : date
            Date of the file that failed.

        Returns
        -------
        BDIFormatError
        """
        return BDIFormatError(
            self.report,
            self.reason,
            trade_date = trade_date,
            column     = self.column,
            line       = self.line,
            value      = self.value,
        )

    def _message(self) -> str:
        where = [f"report={self.report}"]
        if self.trade_date is not None:
            where.append(f"date={self.trade_date:%Y-%m-%d}")
        if self.column is not None:
            where.append(f"column={self.column}")
        if self.line is not None:
            where.append(f"line={self.line}")
        if self.value is not None:
            where.append(f"value={self.value!r}")
        return f"{self.reason} ({', '.join(where)})"


# --- Schema ---

class ColumnKind(Enum):
    """
    How a BDI column's text is converted.

    Members
    -------
    TEXT
        ``string``, kept exactly as sent (internal and edge spaces too).
    DATE
        ``dd/mm/yyyy`` → ``datetime64[us]``, no time zone.
    INTEGER
        Optional sign and digits → ``Int64``.
    INTEGER_THOUSANDS
        Digits with ``"."`` as thousands separator (``"1.114"``) or plain
        digits → ``Int64``. No sign: these are counts. Declared only where
        B3 actually writes the separator; a plain ``INTEGER`` column with
        ``"1.114"`` fails.
    DECIMAL
        Optional ``-``, digits and ``","`` as decimal separator →
        ``Float64`` (nullable). ``"-"`` alone is null; ``"-0,015"`` is a
        number.
    BOOLEAN
        ``true`` / ``false``, case-insensitive (B3 also sends ``True``)
        → ``boolean``.
    SIGNED_INTEGER_THOUSANDS
        As ``INTEGER_THOUSANDS`` with an optional leading ``-``
        (``"-3.000"`` → ``-3000``) → ``Int64``. For day-over-day changes.
    DECIMAL_THOUSANDS
        Digits with ``"."`` as thousands separator in groups of 3, ``","``
        and decimals, no sign (``"3.691.326,2300"`` → ``3691326.23``) →
        ``Float64``. The comma is mandatory; a negative value fails.
    PERCENT
        Optional ``-``, digits (``"."`` as thousands separator allowed),
        ``","``, decimals and a final ``%`` → ``Float64`` in percentage
        points, as published: ``"-0,12%"`` → ``-0.12``. The ``%`` is
        mandatory, so a plain decimal in a percent column fails.
    """

    TEXT              = "text"
    DATE              = "date"
    INTEGER           = "integer"
    INTEGER_THOUSANDS = "integer_thousands"
    DECIMAL           = "decimal"
    BOOLEAN           = "boolean"
    PERCENT           = "percent"
    SIGNED_INTEGER_THOUSANDS = "signed_integer_thousands"
    DECIMAL_THOUSANDS        = "decimal_thousands"


# Kinds an empty field may be read as zero for (``ColumnSpec.empty_as_zero``).
_COUNT_KINDS: Final[frozenset[ColumnKind]] = frozenset({
    ColumnKind.INTEGER, ColumnKind.INTEGER_THOUSANDS, ColumnKind.SIGNED_INTEGER_THOUSANDS,
})


@dataclass(frozen=True, slots=True)
class ColumnSpec:
    """
    One column of a BDI report.

    Parameters
    ----------
    source_name : str
        Header text exactly as B3 writes it (Portuguese).
    name : str
        Canonical English name in the parsed DataFrame.
    kind : ColumnKind
        How values are converted.
    empty_as_zero : bool
        Read an empty field as ``0`` instead of null (default ``False``).
        Only for count kinds, and only where the report is shown to write
        zero as an empty field (``-`` still means null): the parts of a
        total that add up to it on every archived row when empty counts
        as zero. Decided on the raw text, since after conversion ``""``
        and ``"-"`` are the same null.

    Raises
    ------
    ValueError
        If ``empty_as_zero`` is set on a kind that is not a count.
    """

    source_name   : str
    name          : str
    kind          : ColumnKind
    empty_as_zero : bool = False

    def __post_init__(self) -> None:
        if self.empty_as_zero and self.kind not in _COUNT_KINDS:
            raise ValueError(
                f"empty_as_zero is only for count kinds, not {self.kind.value} ({self.name})"
            )


@dataclass(frozen=True, slots=True)
class ReportSchema:
    """
    Declared layout of one BDI report.

    Parameters
    ----------
    report : str
        Report ``api_name``, used in error messages.
    columns : tuple[ColumnSpec, ...]
        Every column, in file order.
    footer : str | None
        Exact text of the mandatory last line, or ``None`` for reports
        that end at the last data row.
    no_result_line : str | None
        Line B3 writes alone after the header on days without data
        (weekends, holidays); such a file parses to an empty table, both
        in the full layout and in the short one (header and this line
        only). ``None`` if the report has no such marker.
    max_rows : int | None
        Most data rows a valid file may hold, or ``None`` for no limit.
        A file with more fails. Zero rows is still accepted only through
        the no-result layouts.
    preamble_required : bool
        Whether a file with data must have B3's description before the
        header (default ``True``, true of every daily export). The yearly
        DIover export sometimes opens on the header, so its schema sets
        ``False``.
    unique_key : tuple[str, ...]
        Canonical names of the columns whose values identify a row within
        the file (default empty: no check). Two rows with the same key
        fail the day, naming the line of the second.
    """

    report         : str
    columns        : tuple[ColumnSpec, ...]
    footer         : str | None
    no_result_line : str | None = NO_RESULT_LINE
    max_rows          : int | None = None
    preamble_required : bool = True
    unique_key        : tuple[str, ...] = ()

    @property
    def header_line(self) -> str:
        """The header line exactly as it must appear in the file."""
        return FIELD_SEPARATOR.join(column.source_name for column in self.columns)

    @property
    def short_no_result_text(self) -> str | None:
        """
        Whole content of the short empty-day file, or ``None``.

        Header, a single LF and the no-result line, nothing else. Seen on
        Sundays archived before the collector stopped requesting weekends.
        """
        if self.no_result_line is None:
            return None
        return f"{self.header_line}\n{self.no_result_line}"


# --- Reader ---

def read_bdi_table(source: str | Path | bytes, schema: ReportSchema) -> pd.DataFrame:
    """
    Parse a BDI table export strictly against ``schema``.

    Parameters
    ----------
    source : str | Path | bytes
        Path to a downloaded CSV, or its raw bytes.
    schema : ReportSchema
        Declared layout of the report.

    Returns
    -------
    pd.DataFrame
        One column per ``schema.columns`` entry, named and typed as
        declared, in file order. Empty (zero rows, same columns and
        dtypes) when the data section is only ``schema.no_result_line``.

    Raises
    ------
    BDIFormatError
        If the file does not match the schema (see the module docstring).
    """
    raw = source if isinstance(source, bytes) else Path(source).read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise BDIFormatError(schema.report, f"file is not valid UTF-8: {exc}") from exc

    if schema.short_no_result_text is not None and text.strip() == schema.short_no_result_text:
        return _empty_frame(schema)

    lines = [line.removesuffix("\r") for line in text.split("\n")]
    header_index = _find_header(lines, schema)
    if header_index == 0 and schema.preamble_required:
        # Every daily B3 export with data starts with a description; a file
        # that opens on the header is only valid as the exact short
        # no-result file.
        raise BDIFormatError(
            schema.report,
            "file starts with the header but is not the short no-result file "
            "(header, LF, no-result line)",
            line=1,
        )
    end_index = _find_data_end(lines, schema)
    if end_index <= header_index:
        raise BDIFormatError(schema.report, "footer found before the header")

    first_data_index = header_index + 1
    data_lines = lines[first_data_index:end_index]

    if schema.no_result_line is not None and (
        [line.strip() for line in data_lines] == [schema.no_result_line]
    ):
        return _empty_frame(schema)
    if not data_lines:
        # B3 marks empty days explicitly; a header with nothing after it is
        # a broken file, not an empty day.
        raise BDIFormatError(schema.report, "no data rows after the header")
    if schema.max_rows is not None and len(data_lines) > schema.max_rows:
        raise BDIFormatError(
            schema.report,
            f"{len(data_lines)} data rows; the report allows at most {schema.max_rows}",
            line  = first_data_index + schema.max_rows + 1,
            value = data_lines[schema.max_rows][:120],
        )

    rows = _split_rows(data_lines, first_data_index, schema)
    columns = list(zip(*rows))
    first_data_line = first_data_index + 1

    frame = pd.DataFrame(
        {
            spec.name: _convert(values, spec, first_data_line, schema.report)
            for spec, values in zip(schema.columns, columns)
        }
    )
    if schema.unique_key:
        repeated = frame.duplicated(list(schema.unique_key))
        if repeated.any():
            row = int(repeated.to_numpy().argmax())
            raise BDIFormatError(
                schema.report,
                f"key {schema.unique_key} repeated in the file",
                line  = first_data_line + row,
                value = FIELD_SEPARATOR.join(
                    str(frame.at[row, name]) for name in schema.unique_key
                ),
            )
    return frame


def _find_header(lines: Sequence[str], schema: ReportSchema) -> int:
    expected = schema.header_line
    for index, line in enumerate(lines[:_HEADER_SEARCH_LINES]):
        if line == expected:
            return index

    candidate = next(
        (line for line in lines[:_HEADER_SEARCH_LINES] if line.count(FIELD_SEPARATOR) > 1),
        None,
    )
    raise BDIFormatError(
        schema.report,
        f"header not found in the first {_HEADER_SEARCH_LINES} lines. "
        f"Expected {expected!r}; closest line found {candidate!r}",
    )


def _find_data_end(lines: Sequence[str], schema: ReportSchema) -> int:
    """Index one past the last data line: the footer, or the last non-blank line."""
    for index in range(len(lines) - 1, -1, -1):
        if not lines[index].strip():
            continue
        if schema.footer is None:
            return index + 1
        if lines[index] == schema.footer:
            return index
        raise BDIFormatError(
            schema.report,
            f"last line is not the expected footer {schema.footer!r}; "
            "the file may be truncated",
            line  = index + 1,
            value = lines[index][:120],
        )
    raise BDIFormatError(schema.report, "file is empty")


def _split_rows(
    data_lines       : Sequence[str],
    first_data_index : int,
    schema           : ReportSchema,
) -> list[list[str]]:
    expected_fields = len(schema.columns)
    rows: list[list[str]] = []
    for offset, line in enumerate(data_lines):
        fields = line.split(FIELD_SEPARATOR)
        if len(fields) != expected_fields:
            raise BDIFormatError(
                schema.report,
                f"row has {len(fields)} fields, expected {expected_fields}",
                line  = first_data_index + offset + 1,
                value = line[:120],
            )
        rows.append(fields)
    return rows


def _empty_frame(schema: ReportSchema) -> pd.DataFrame:
    return pd.DataFrame(
        {spec.name: _convert((), spec, 0, schema.report) for spec in schema.columns}
    )


# --- Value conversion ---

def _convert(
    values          : Sequence[str],
    spec            : ColumnSpec,
    first_data_line : int,
    report          : str,
) -> pd.Series:
    if spec.kind is ColumnKind.TEXT:
        return pd.Series(
            [None if value in NULL_MARKERS else value for value in values], dtype="string"
        )

    converter, dtype = _CONVERTERS[spec.kind]
    # Few distinct values per column: convert each once, then map.
    converted: dict[str, object] = {"": 0} if spec.empty_as_zero else {}
    for value in set(values) - NULL_MARKERS:
        result = converter(value)
        if result is None:
            row = values.index(value)
            raise BDIFormatError(
                report,
                f"value is not a valid {spec.kind.value}",
                column = spec.name,
                line   = first_data_line + row,
                value  = value,
            )
        converted[value] = result

    mapped = [converted.get(value) for value in values]
    if spec.kind is ColumnKind.DATE:
        return pd.Series(
            np.array([np.datetime64("NaT", "us") if day is None else day for day in mapped],
                     dtype=DATE_DTYPE)
        )
    return pd.Series(mapped, dtype=dtype)


def _to_date(value: str) -> np.datetime64 | None:
    if not _DATE_PATTERN.fullmatch(value):
        return None
    try:
        return np.datetime64(datetime.strptime(value, BDI_DATE_FORMAT).date(), "us")
    except ValueError:
        return None


def _to_integer(value: str) -> int | None:
    return int(value) if _INTEGER_PATTERN.fullmatch(value) else None


def _to_integer_thousands(value: str) -> int | None:
    if not _INTEGER_THOUSANDS_PATTERN.fullmatch(value):
        return None
    return int(value.replace(".", ""))


def _to_signed_integer_thousands(value: str) -> int | None:
    if not _SIGNED_INTEGER_THOUSANDS_PATTERN.fullmatch(value):
        return None
    return int(value.replace(".", ""))


def _to_decimal_thousands(value: str) -> float | None:
    if not _DECIMAL_THOUSANDS_PATTERN.fullmatch(value):
        return None
    return float(value.replace(".", "").replace(",", "."))


def _to_decimal(value: str) -> float | None:
    if not _DECIMAL_PATTERN.fullmatch(value):
        return None
    return float(value.replace(",", "."))


def _to_boolean(value: str) -> bool | None:
    return _BOOLEAN_VALUES.get(value.lower())


def _to_percent(value: str) -> float | None:
    if not _PERCENT_PATTERN.fullmatch(value):
        return None
    return float(value[:-1].replace(".", "").replace(",", "."))


_CONVERTERS: Final[dict[ColumnKind, tuple[Callable[[str], object | None], str]]] = {
    ColumnKind.DATE              : (_to_date, DATE_DTYPE),
    ColumnKind.INTEGER           : (_to_integer, "Int64"),
    ColumnKind.INTEGER_THOUSANDS : (_to_integer_thousands, "Int64"),
    ColumnKind.DECIMAL           : (_to_decimal, "Float64"),
    ColumnKind.BOOLEAN           : (_to_boolean, "boolean"),
    ColumnKind.PERCENT           : (_to_percent, "Float64"),
    ColumnKind.SIGNED_INTEGER_THOUSANDS : (_to_signed_integer_thousands, "Int64"),
    ColumnKind.DECIMAL_THOUSANDS        : (_to_decimal_thousands, "Float64"),
}


def convert_value(
    value  : str,
    spec   : ColumnSpec,
    line   : int,
    report : str,
) -> object | None:
    """
    Convert one raw value by its column's kind, for readers of other layouts.

    ``read_bdi_table`` converts whole columns; readers whose values are
    scattered over the file (one per line, as in the block layout) convert
    them one at a time with the same rules and the same errors.

    Parameters
    ----------
    value : str
        Raw text.
    spec : ColumnSpec
        Column the value belongs to.
    line : int
        1-based file line of the value, for the error.
    report : str
        Report ``api_name``, for the error.

    Returns
    -------
    object | None
        The converted value, or ``None`` for a null marker.

    Raises
    ------
    BDIFormatError
        If the value does not convert to the column's kind.
    """
    if value == "" and spec.empty_as_zero:
        return 0
    if value in NULL_MARKERS:
        return None
    if spec.kind is ColumnKind.TEXT:
        return value
    converter, _ = _CONVERTERS[spec.kind]
    result = converter(value)
    if result is None:
        raise BDIFormatError(
            report,
            f"value is not a valid {spec.kind.value}",
            column = spec.name,
            line   = line,
            value  = value,
        )
    return result


def column_dtype(kind: ColumnKind) -> str:
    """
    Return the pandas dtype a column of ``kind`` is built with.

    Parameters
    ----------
    kind : ColumnKind

    Returns
    -------
    str
    """
    return "string" if kind is ColumnKind.TEXT else _CONVERTERS[kind][1]


# --- Percentages (BTBLoanBalance) ---

def parse_percentage(series: pd.Series) -> pd.Series:
    """
    Convert a '2,92%'-style string column to float.

    Parameters
    ----------
    series : pd.Series
        Column of percentage strings using comma as decimal separator
        (e.g. ``"2,92"`` or ``"2,92%"``).

    Returns
    -------
    pd.Series
        Float64 column, e.g. ``2,92`` -> ``0.0292``.
    """
    return (
        series.astype(str)
        .str.replace("%", "", regex=False)
        .str.replace(",", ".", regex=False)
        .astype("float64")
        / 100
    )
