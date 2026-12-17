# src/b3_data_collector/bdi/parsers/_blocks.py

"""
Strict reader for BDI exports made of key/value blocks, one block per item.

Some BDI reports are not a table. ``INDEXES`` lists one block per index;
each block has a fixed sequence of sub-blocks, and each sub-block is a
header ``<label>;<unit>`` followed by ``<key>;<value>`` lines::

    <description>            (absent in the short layout)
    <blank>
    IBOVESPA                 <- block name
    <blank>
    Comportamento no Dia     <- sub-block title
    <blank>
    IBOVESPA;Pontos          <- sub-block header: label and unit
    Abertura;176.813         <- key;value, keys fixed and in order
    ...
    <blank>
    Comportamento das Ações
    ...

``read_bdi_blocks`` turns that into one row per block, driven by a
``BlockReportSchema``, and checks all of it:

- the structure is fixed: sub-block titles and their order, the unit of
  each header, the keys and their order, the blank lines between parts.
  Anything else fails the day with ``BDIFormatError``;
- block names are free: an item that appears or disappears adds or drops a
  row, it does not fail the day. A name repeated in one file fails;
- a sub-block with no data is the line ``Nenhum resultado`` in place of
  the header and rows. A block whose sub-blocks are all empty gives no row
  (some items are empty every day); a block with some sub-blocks empty and
  others filled fails, since it was never observed;
- the label of a block's headers must be the same in all its sub-blocks;
- a file with no row at all is an empty day: an empty DataFrame with every
  column. The short layout (no description) is accepted only for such a
  day, as the short layout of table reports;
- one B3 export defect is repaired, only in its exact form: in some
  sub-blocks every line comes twice, the copy prefixed with ``;``, and the
  last line is joined to its copy (``k;v;k;v``). When every copy equals
  its original, the copies are dropped and the sub-block names are stored
  in ``DataFrame.attrs[REPAIRED_SUB_BLOCKS_ATTR]`` for the caller to log.
  Any other line starting with ``;`` fails.

What does not belong here: which sub-blocks and keys a report has and the
types of their values (each report module declares its schema), and any
check of the values against each other.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final, NoReturn

import pandas as pd

from ._common import (
    FIELD_SEPARATOR,
    NO_RESULT_LINE,
    NULL_MARKERS,
    REPAIRED_SUB_BLOCKS_ATTR,
    BDIFormatError,
    ColumnSpec,
    column_dtype,
    convert_value,
)

# Month abbreviations B3 writes in day-of-year fields ("02 JAN", "09 OUT").
PORTUGUESE_MONTHS: Final[dict[str, int]] = {
    "JAN": 1, "FEV": 2, "MAR": 3, "ABR": 4, "MAI": 5, "JUN": 6,
    "JUL": 7, "AGO": 8, "SET": 9, "OUT": 10, "NOV": 11, "DEZ": 12,
}

_VALUE_ON_DAY_PATTERN : Final[re.Pattern[str]] = re.compile(
    r"(?P<value>\d+) - (?P<day>\d{2}) (?P<month>[A-Z]{3})"
)
# A leap year, so that "29 FEV" is accepted: the year is not in the file.
_ANY_LEAP_YEAR        : Final[int] = 2024


# --- Schema ---

@dataclass(frozen=True, slots=True)
class ValueOnDaySpec:
    """
    A key whose value is an integer and the day it happened, without year.

    ``"160538 - 02 JAN"`` becomes ``160538`` (``Int64``) in ``value_name``
    and ``"02 JAN"`` (``string``) in ``day_name``. The day is checked
    (month abbreviation in Portuguese, day valid for that month, 29 FEV
    allowed) but not turned into a date, because the file has no year.
    ``"-"`` makes both columns null.

    Parameters
    ----------
    source_name : str
        Key as B3 writes it (Portuguese).
    value_name : str
        Canonical name of the integer column.
    day_name : str
        Canonical name of the day column.
    """

    source_name : str
    value_name  : str
    day_name    : str


@dataclass(frozen=True, slots=True)
class SubBlockSpec:
    """
    One sub-block of every block.

    Parameters
    ----------
    title : str
        Title line (``"Comportamento no Dia"``).
    unit : str
        Second field of the header (``"Pontos"``); the first is the label.
    rows : tuple[ColumnSpec | ValueOnDaySpec, ...]
        Keys in file order, with the column each one becomes.
    """

    title : str
    unit  : str
    rows  : tuple[ColumnSpec | ValueOnDaySpec, ...]


@dataclass(frozen=True, slots=True)
class BlockReportSchema:
    """
    Declared layout of a block report.

    Parameters
    ----------
    report : str
        Report ``api_name``.
    description : str
        Exact first line of the full layout (BOM removed).
    name_column : str
        Column for the block name, the key of a row within a day.
    label_column : str
        Column for the label of the block's headers.
    sub_blocks : tuple[SubBlockSpec, ...]
        Sub-blocks of every block, in file order.
    """

    report       : str
    description  : str
    name_column  : str
    label_column : str
    sub_blocks   : tuple[SubBlockSpec, ...]

    @property
    def columns(self) -> tuple[str, ...]:
        """Output column names, in order."""
        names: list[str] = [self.name_column, self.label_column]
        for sub_block in self.sub_blocks:
            for row in sub_block.rows:
                if isinstance(row, ValueOnDaySpec):
                    names += [row.value_name, row.day_name]
                else:
                    names.append(row.name)
        return tuple(names)


# --- Reader ---

def read_bdi_blocks(source: str | Path | bytes, schema: BlockReportSchema) -> pd.DataFrame:
    """
    Parse a block report into one row per block.

    Parameters
    ----------
    source : str | Path | bytes
        Path to a downloaded CSV, or its raw bytes.
    schema : BlockReportSchema
        Declared layout of the report.

    Returns
    -------
    pd.DataFrame
        One row per non-empty block, in file order, with
        ``schema.columns``; empty with the same columns and dtypes for an
        empty day. ``attrs[REPAIRED_SUB_BLOCKS_ATTR]`` lists the
        ``"<block>/<sub-block>"`` whose repeated lines were removed, when
        there are any.

    Raises
    ------
    BDIFormatError
        If the file does not match ``schema``.
    """
    raw = source if isinstance(source, bytes) else Path(source).read_bytes()
    lines = raw.decode("utf-8-sig").split("\n")
    if lines and lines[-1] == "":
        lines.pop()

    reader = _BlockFileReader(lines, schema)
    records = reader.read()

    frame = _build_frame(records, schema)
    if reader.repaired:
        frame.attrs[REPAIRED_SUB_BLOCKS_ATTR] = tuple(reader.repaired)
    return frame


# A converted row: column name -> value, plus the line of each value for errors.
_Record = dict[str, object]


class _BlockFileReader:
    """Walks the lines of one file, keeping the position for error messages."""

    def __init__(self, lines: Sequence[str], schema: BlockReportSchema) -> None:
        self.lines    : Sequence[str] = lines
        self.schema   : BlockReportSchema = schema
        self.position : int = 0
        self.repaired : list[str] = []

    # --- Structure ---

    def read(self) -> list[_Record]:
        has_description = self._at(0) == self.schema.description
        if has_description:
            self.position = 1
            self._expect_blank()
        elif self._at(2) != self.schema.sub_blocks[0].title:
            self._fail(
                "first line is neither the report description nor a block name",
                line=1, value=self._at(0),
            )

        records: list[_Record] = []
        names: set[str] = set()
        while self.position < len(self.lines):
            name_line = self.position + 1
            name = self._take()
            if not name or FIELD_SEPARATOR in name or name == NO_RESULT_LINE:
                self._fail("expected a block name", line=name_line, value=name)
            if name in names:
                self._fail("block name repeated in the file", line=name_line, value=name)
            names.add(name)
            self._expect_blank()
            record = self._read_block(name, name_line)
            if record is not None:
                records.append(record)

        if records and not has_description:
            self._fail("file without the report description has data rows", line=1)
        return records

    def _read_block(self, name: str, name_line: int) -> _Record | None:
        record: _Record = {self.schema.name_column: name}
        label: str | None = None
        empty_count = 0
        for index, sub_block in enumerate(self.schema.sub_blocks):
            title_line = self.position + 1
            title = self._take()
            if title != sub_block.title:
                self._fail(
                    f"expected sub-block title {sub_block.title!r}", line=title_line, value=title
                )
            self._expect_blank()
            if self._at(self.position) == NO_RESULT_LINE:
                self.position += 1
                empty_count += 1
            else:
                label = self._read_sub_block(name, sub_block, label, record)
            if index < len(self.schema.sub_blocks) - 1 or self.position < len(self.lines):
                self._expect_blank()

        if empty_count == len(self.schema.sub_blocks):
            return None
        if empty_count:
            self._fail(
                f"block has {empty_count} empty and "
                f"{len(self.schema.sub_blocks) - empty_count} filled sub-blocks",
                line=name_line, value=name,
            )
        record[self.schema.label_column] = label
        return record

    def _read_sub_block(
        self,
        name      : str,
        sub_block : SubBlockSpec,
        label     : str | None,
        record    : _Record,
    ) -> str:
        start = self.position
        end = start
        while end < len(self.lines) and self.lines[end] != "":
            end += 1
        numbered = [(start + offset + 1, line) for offset, line in enumerate(self.lines[start:end])]
        self.position = end
        if not numbered:
            self._fail(f"expected the header of {sub_block.title!r}", line=start + 1)

        if len(numbered) > 1 and numbered[1][1] == FIELD_SEPARATOR + numbered[0][1]:
            numbered = self._drop_repeated_lines(numbered)
            self.repaired.append(f"{name}/{sub_block.title}")

        header_line, header = numbered[0]
        fields = header.split(FIELD_SEPARATOR)
        if len(fields) != 2 or fields[1] != sub_block.unit or not fields[0]:
            self._fail(
                f"expected sub-block header '<label>;{sub_block.unit}'",
                line=header_line, value=header,
            )
        if label is not None and fields[0] != label:
            self._fail(
                f"header label differs from the block's other headers ({label!r})",
                line=header_line, value=header,
            )

        rows = numbered[1:]
        keys = [line.split(FIELD_SEPARATOR, 1)[0] for _, line in rows]
        expected = [spec.source_name for spec in sub_block.rows]
        if keys != expected:
            self._fail(
                f"keys of {sub_block.title!r} differ from {expected}",
                line=rows[0][0] if rows else header_line,
                value=FIELD_SEPARATOR.join(keys),
            )
        for (line_number, line), spec in zip(rows, sub_block.rows, strict=True):
            parts = line.split(FIELD_SEPARATOR)
            if len(parts) != 2:
                self._fail("expected exactly one value after the key", line=line_number,
                           value=line)
            self._store(record, spec, parts[1], line_number)
        return fields[0]

    def _drop_repeated_lines(
        self, numbered: list[tuple[int, str]]
    ) -> list[tuple[int, str]]:
        # Exact shape: originals and ';'-prefixed copies alternate, and the
        # last original is joined to its copy on one line.
        *pairs, (last_number, last) = numbered
        kept: list[tuple[int, str]] = []
        if len(pairs) % 2:
            self._fail("repeated lines are not in pairs", line=numbered[0][0])
        for (number, original), (copy_number, copy) in zip(pairs[::2], pairs[1::2], strict=True):
            if copy != FIELD_SEPARATOR + original:
                self._fail("repeated line differs from its original", line=copy_number,
                           value=copy)
            kept.append((number, original))
        fields = last.split(FIELD_SEPARATOR)
        half = len(fields) // 2
        if len(fields) % 2 or fields[:half] != fields[half:]:
            self._fail("last line is not joined to an identical copy", line=last_number,
                       value=last)
        kept.append((last_number, FIELD_SEPARATOR.join(fields[:half])))
        return kept

    # --- Values ---

    def _store(
        self,
        record : _Record,
        spec   : ColumnSpec | ValueOnDaySpec,
        value  : str,
        line   : int,
    ) -> None:
        if isinstance(spec, ColumnSpec):
            record[spec.name] = convert_value(value, spec, line, self.schema.report)
            return
        if value in NULL_MARKERS:
            record[spec.value_name] = None
            record[spec.day_name] = None
            return
        match = _VALUE_ON_DAY_PATTERN.fullmatch(value)
        month = PORTUGUESE_MONTHS.get(match["month"]) if match else None
        if (
            match is None
            or month is None
            or not 1 <= int(match["day"]) <= calendar.monthrange(_ANY_LEAP_YEAR, month)[1]
        ):
            self._fail("value is not '<integer> - DD MMM'", line=line, value=value,
                       column=spec.value_name)
        record[spec.value_name] = int(match["value"])
        record[spec.day_name] = f"{match['day']} {match['month']}"

    # --- Helpers ---

    def _at(self, index: int) -> str | None:
        return self.lines[index] if index < len(self.lines) else None

    def _take(self) -> str:
        line = self._at(self.position)
        if line is None:
            self._fail("file ends in the middle of a block", line=self.position)
        self.position += 1
        return line

    def _expect_blank(self) -> None:
        line = self._at(self.position)
        if line is None:
            self._fail("file ends in the middle of a block", line=self.position)
        if line != "":
            self._fail("expected a blank line", line=self.position + 1, value=line)
        self.position += 1

    def _fail(
        self,
        reason : str,
        *,
        line   : int | None = None,
        value  : str | None = None,
        column : str | None = None,
    ) -> NoReturn:
        raise BDIFormatError(self.schema.report, reason, line=line, value=value, column=column)


def _build_frame(records: list[_Record], schema: BlockReportSchema) -> pd.DataFrame:
    dtypes: dict[str, str] = {
        schema.name_column: "string",
        schema.label_column: "string",
    }
    for sub_block in schema.sub_blocks:
        for spec in sub_block.rows:
            if isinstance(spec, ValueOnDaySpec):
                dtypes[spec.value_name] = "Int64"
                dtypes[spec.day_name] = "string"
            else:
                dtypes[spec.name] = column_dtype(spec.kind)
    return pd.DataFrame(
        {
            column: pd.Series([record.get(column) for record in records], dtype=dtype)
            for column, dtype in dtypes.items()
        }
    )
