# src/b3_data_collector/bdi/_yearly_content.py

"""
Content checks for yearly BDI exports, applied before anything is archived.

A yearly export is one POST to the BDI export endpoint with ``Date`` on
1 January and ``FinalDate`` on 31 December. For DIover, B3 then answers with
one row per day and a ``Data referência`` column, which the daily file does
not have.

Responsibilities
----------------
- Declare, per report, the header and the closed list of layouts B3 is
  known to send (``YearlyReport``). Any other layout is rejected, so a
  change on B3's side stops the download instead of being archived.
- Check the bytes of one year (``validate_yearly_file``) and summarise
  them for the manifest (``YearlyFileSummary``).
- Read the data rows of an already archived file (``read_data_rows``), so a
  new version can be compared with the previous one.

Not here: the network call (``_client``), S3 and the manifest
(``_yearly_archive``), and parsing values into a DataFrame (a parser, later).

Layouts observed on 2026-12-13 (whole years 1986 to 2026)
---------------------------------------------------------
B3 sends the same header and rows under three different starts, and which
one comes is not documented. In the 41 years requested, it followed the day
of the week of 1 January, but nothing guarantees it, so the code does not
rely on it:

- ``no-preamble``: the header right after the BOM (1 January on a weekend,
  and 1986).
- ``preamble-glossary-page``: the 6-line preamble of the daily file, with
  the glossary link pointing to a B3 web page (1987 to 2025, 1 January on a
  weekday).
- ``preamble-glossary-pdf``: the same preamble with the glossary link
  pointing to the PDF, byte for byte the preamble of the daily file (2026).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Final, NoReturn

# --- Module constants ---

UTF8_BOM: Final[bytes] = b"\xef\xbb\xbf"

# A year must start and end close to its bounds. The tolerances cover the
# national holidays at the turn of the year; a truncated answer fails.
FIRST_DATE_TOLERANCE_DAYS : Final[int]   = 10
LAST_DATE_TOLERANCE_DAYS  : Final[int]   = 10

# Rows over the weekdays between the first and last date. National holidays
# take about 4% of the weekdays; anything far below that is a hole in the
# answer, not the calendar. The exact comparison with the national calendar
# is a documented report, not a reason to refuse a year.
MIN_WEEKDAY_COVERAGE : Final[float] = 0.90

_SNIPPET_BYTES : Final[int] = 120
_DATE_FIELD    : Final[re.Pattern[str]] = re.compile(r"\d{2}/\d{2}/\d{4}")
# Plain digits with an optional decimal comma, or "-" for a missing value.
# No thousands separator has been seen; one appearing is a layout change.
_VALUE_FIELD   : Final[re.Pattern[str]] = re.compile(r"-|\d+(,\d+)?")
_NO_RESULT     : Final[str] = "Nenhum resultado"
_WEEKEND_START : Final[int] = 5


# --- Report declarations ---

@dataclass(frozen=True)
class KnownLayout:
    """
    One start of file B3 is known to send before the header.

    Parameters
    ----------
    name : str
        Short name recorded in the manifest.
    preamble : bytes
        Exact bytes between the BOM and the header; empty when the header
        comes right after the BOM.
    """

    name     : str
    preamble : bytes


@dataclass(frozen=True)
class YearlyReport:
    """
    A BDI report archived one calendar year per file.

    Parameters
    ----------
    api_name : str
        Report name in the BDI API.
    section : str
        Catalog section, used in the S3 key.
    header : bytes
        Exact header line, without BOM and line break.
    layouts : tuple[KnownLayout, ...]
        Every start of file accepted before ``header``.
    series_start : date
        First day of the series on B3; the first year starts there.
    """

    api_name     : str
    section      : str
    header       : bytes
    layouts      : tuple[KnownLayout, ...]
    series_start : date

    @property
    def field_count(self) -> int:
        """Number of fields in the header, and so in every data row."""
        return self.header.count(b";") + 1


def _di_over_preamble(glossary_url: str) -> bytes:
    lines = (
        'O DI Over, ou "Depósito Interfinanceiro Over", representa o custo do '
        "financiamento entre instituições financeiras e é uma referência importante "
        "para a taxa de juros de curto prazo no Brasil. Os detalhes sobre as regras "
        "utilizadas, bem como a definição de cada um dos campos, estão disponíveis no ",
        f"Glossário;{glossary_url}",
        "Acesse a calculadora do DI em ",
        "Calculadora de Renda Fixa;https://www.calculadorarendafixa.com.br/",
        "Esta tabela apresenta a série histórica de dados dos últimos 40 anos.",
        "",
    )
    return ("\n".join(lines) + "\n").encode("utf-8")


DI_OVER_YEARLY: Final[YearlyReport] = YearlyReport(
    api_name     = "DIover",
    section      = "renda_fixa",
    header       = (
        "Data referência;Número de operações;Volume financeiro;"
        "Média;Fator diário;Taxa selic"
    ).encode(),
    layouts      = (
        KnownLayout("no-preamble", b""),
        KnownLayout(
            "preamble-glossary-page",
            _di_over_preamble(
                "https://www.b3.com.br/pt_br/market-data-e-indices/servicos-de-dados/"
                "market-data/consultas/boletim-diario/"
                "dados-publicos-de-produtos-listados-e-de-balcao/glossario/"
            ),
        ),
        KnownLayout(
            "preamble-glossary-pdf",
            _di_over_preamble(
                "https://www.b3.com.br/data/files/6A/F7/3F/35/2654D9101BEEB2D9AC094EA8/"
                "Glossario_Taxas_DI_Over_balcao%204.pdf"
            ),
        ),
    ),
    series_start = date(1986, 3, 6),
)

YEARLY_REPORTS: Final[Mapping[str, YearlyReport]] = {
    DI_OVER_YEARLY.api_name: DI_OVER_YEARLY,
}


# --- Errors and results ---

class YearlyFileRejectedError(ValueError):
    """
    The bytes B3 sent for a year are not a file this module accepts.

    Parameters
    ----------
    api_name : str
        Report name.
    year : int
        Year requested.
    reason : str
        What failed, with line numbers or the first bytes where useful.
    """

    def __init__(self, api_name: str, year: int, reason: str) -> None:
        self.api_name : str = api_name
        self.year     : int = year
        self.reason   : str = reason
        super().__init__(f"{api_name} {year} rejected: {reason}")


@dataclass(frozen=True)
class YearlyFileSummary:
    """
    What the checks found in an accepted yearly file.

    Parameters
    ----------
    layout : str
        Name of the ``KnownLayout`` that matched.
    rows : int
        Number of data rows.
    first_date : date
        First ``Data referência``.
    last_date : date
        Last ``Data referência``.
    weekdays_without_row : tuple[date, ...]
        Weekdays between ``first_date`` and ``last_date`` with no row:
        national holidays, and anything else B3 lacks.
    rows_by_date : Mapping[date, str]
        Each data line, as text, by its date.
    """

    layout               : str
    rows                 : int
    first_date           : date
    last_date            : date
    weekdays_without_row : tuple[date, ...]
    rows_by_date         : Mapping[date, str]


# --- Public API ---

def validate_yearly_file(
    content : bytes,
    report  : YearlyReport,
    year    : int,
    today   : date,
) -> YearlyFileSummary:
    """
    Check the bytes of one year before they are archived.

    Checks, in order: BOM, UTF-8, LF line endings, a known layout followed
    by the exact header, at least one data row, the number of fields, the
    date of every row (format, year, weekday, strictly increasing), the form
    of every value, the first and last date, and the weekday coverage.

    Parameters
    ----------
    content : bytes
        Raw bytes as sent by B3.
    report : YearlyReport
        Report the bytes belong to.
    year : int
        Year requested.
    today : date
        Today in B3's time zone; sets how far the current year must reach.

    Returns
    -------
    YearlyFileSummary
        Layout, counts and dates of the accepted file.

    Raises
    ------
    YearlyFileRejectedError
        On the first check that fails.
    """
    layout, lines = _data_lines(content, report, year)
    rows_by_date: dict[date, str] = {}
    previous: date | None = None

    for line_number, line in lines:
        fields = line.split(";")
        if len(fields) != report.field_count:
            _reject(report, year, f"line {line_number}: {len(fields)} fields, "
                                  f"expected {report.field_count}: {line[:_SNIPPET_BYTES]!r}")
        row_date = _parse_row_date(fields[0], report, year, line_number)
        if previous is not None and row_date <= previous:
            _reject(report, year, f"line {line_number}: {row_date} does not come after "
                                  f"{previous}; dates must be strictly increasing")
        for field in fields[1:]:
            if not _VALUE_FIELD.fullmatch(field):
                _reject(report, year, f"line {line_number}: unexpected value {field!r}")
        rows_by_date[row_date] = line
        previous = row_date

    first_date, last_date = min(rows_by_date), max(rows_by_date)
    _check_bounds(report, year, today, first_date, last_date)

    weekdays = _weekdays(first_date, last_date)
    without_row = tuple(day for day in weekdays if day not in rows_by_date)
    if len(rows_by_date) < MIN_WEEKDAY_COVERAGE * len(weekdays):
        _reject(report, year, f"{len(rows_by_date)} rows for {len(weekdays)} weekdays "
                              f"between {first_date} and {last_date}; "
                              f"at least {MIN_WEEKDAY_COVERAGE:.0%} expected")

    return YearlyFileSummary(
        layout               = layout.name,
        rows                 = len(rows_by_date),
        first_date           = first_date,
        last_date            = last_date,
        weekdays_without_row = without_row,
        rows_by_date         = rows_by_date,
    )


def read_data_rows(content: bytes, report: YearlyReport, year: int) -> dict[str, str]:
    """
    Return the data lines of an archived yearly file by their date text.

    Used to compare a new version with the previous one; it assumes the
    file passed ``validate_yearly_file`` when it was archived and does not
    check it again.

    Parameters
    ----------
    content : bytes
        Bytes of an archived yearly file.
    report : YearlyReport
        Report the bytes belong to.
    year : int
        Year of the file, for the error message.

    Returns
    -------
    dict[str, str]
        Each data line keyed by its date in ISO format (``YYYY-MM-DD``).

    Raises
    ------
    YearlyFileRejectedError
        If the header cannot be found.
    """
    text   = content.decode("utf-8-sig")
    header = report.header.decode("utf-8")
    start  = text.find(header + "\n")
    if start < 0:
        _reject(report, year, "archived file has no header")
    body = text[start + len(header) + 1:]
    rows: dict[str, str] = {}
    for line in body.splitlines():
        day, month, row_year = line.split(";", 1)[0].split("/")
        rows[f"{row_year}-{month}-{day}"] = line
    return rows


# --- Internal helpers ---

def _reject(report: YearlyReport, year: int, reason: str) -> NoReturn:
    raise YearlyFileRejectedError(report.api_name, year, reason)


def _match_layout(content: bytes, report: YearlyReport, year: int) -> KnownLayout:
    body = content[len(UTF8_BOM):]
    for layout in report.layouts:
        if body.startswith(layout.preamble + report.header + b"\n"):
            return layout
    _reject(report, year, "unknown layout: the header, alone or after a known preamble, "
                          f"was not found; file starts with {content[:_SNIPPET_BYTES]!r}")


def _data_lines(
    content : bytes,
    report  : YearlyReport,
    year    : int,
) -> tuple[KnownLayout, list[tuple[int, str]]]:
    if not content:
        _reject(report, year, "empty response")
    if not content.startswith(UTF8_BOM):
        _reject(report, year, f"no UTF-8 BOM; file starts with {content[:_SNIPPET_BYTES]!r}")
    try:
        content.decode("utf-8")
    except UnicodeDecodeError as exc:
        _reject(report, year, f"not valid UTF-8 at byte {exc.start}")
    if b"\r" in content:
        _reject(report, year, "CR found; B3 sends LF line endings only")

    layout = _match_layout(content, report, year)
    start  = len(UTF8_BOM) + len(layout.preamble) + len(report.header) + 1
    body   = content[start:].decode("utf-8")
    # B3 ends at the last row without a newline; one trailing newline is tolerated.
    body   = body.removesuffix("\n")
    header_line = layout.preamble.count(b"\n") + 1

    if not body:
        _reject(report, year, "header without data rows")
    if body == _NO_RESULT:
        _reject(report, year, f"B3 answered {_NO_RESULT!r}: no data for the year")
    numbered = [(header_line + offset, line) for offset, line in enumerate(body.split("\n"), 1)]
    return layout, numbered


def _parse_row_date(text: str, report: YearlyReport, year: int, line_number: int) -> date:
    if not _DATE_FIELD.fullmatch(text):
        _reject(report, year, f"line {line_number}: date {text!r} is not dd/mm/yyyy")
    day, month, row_year = (int(part) for part in text.split("/"))
    try:
        row_date = date(row_year, month, day)
    except ValueError:
        _reject(report, year, f"line {line_number}: {text!r} is not a valid date")
    if row_date.year != year:
        _reject(report, year, f"line {line_number}: {text} is outside {year}")
    if row_date.weekday() >= _WEEKEND_START:
        _reject(report, year, f"line {line_number}: {text} is a weekend")
    return row_date


def _check_bounds(
    report     : YearlyReport,
    year       : int,
    today      : date,
    first_date : date,
    last_date  : date,
) -> None:
    if year == report.series_start.year:
        if first_date != report.series_start:
            _reject(report, year, f"first date {first_date}; the series starts on "
                                  f"{report.series_start}")
    elif first_date > date(year, 1, 1) + timedelta(days=FIRST_DATE_TOLERANCE_DAYS):
        _reject(report, year, f"first date {first_date} is too late for {year}")

    # The current year runs up to the latest published day, not to December.
    expected_end = min(date(year, 12, 31), today)
    if last_date < expected_end - timedelta(days=LAST_DATE_TOLERANCE_DAYS):
        _reject(report, year, f"last date {last_date} is too early; expected on or after "
                              f"{expected_end - timedelta(days=LAST_DATE_TOLERANCE_DAYS)}")


def _weekdays(first: date, last: date) -> list[date]:
    days = (first + timedelta(days=offset) for offset in range((last - first).days + 1))
    return [day for day in days if day.weekday() < _WEEKEND_START]
