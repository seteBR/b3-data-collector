# src\b3_data_collector\bdi\_client.py

"""
BDI API client — fetches report CSVs from arquivos.b3.com.br.

Responsible for making the POST request to the BDI export endpoint and
returning the raw CSV bytes. Does not touch the filesystem or S3 — that
responsibility belongs to the pipeline orchestrator.

The endpoint accepts a JSON body with the report name and date range,
and responds with the full CSV in a single response (no pagination needed
for the export endpoint, as opposed to the paginated table view used by
the B3 website UI).

Endpoint
--------
POST https://arquivos.b3.com.br/bdi/table/export/csv?lang=pt-BR
Body : {"Name": "<api_name>", "Date": "YYYY-MM-DD",
        "FinalDate": "YYYY-MM-DD", "ClientId": "", "Filters": {}}

``Date`` and ``FinalDate`` are both inclusive. The daily pipeline sends the
same day in both; the yearly command sends a whole calendar year, and B3
then answers with a different layout (see ``_yearly_content``).
"""

from __future__ import annotations

import logging
from datetime import date
from itertools import pairwise
from typing import Final

import requests

logger = logging.getLogger(__name__)

# --- Module constants ---

_BDI_EXPORT_URL: Final[str] = (
    "https://arquivos.b3.com.br/bdi/table/export/csv?lang=pt-BR"
)

_REQUEST_TIMEOUT   : Final[int] = 300  # seconds; big reports take ~55 s before the first byte (2026-12-04)
_MIN_CONTENT_BYTES : Final[int] = 10   # below this the response is empty/error

# Line B3 writes in place of the data rows when a report, or one section of
# a multi-section report, has nothing for the requested date (weekend,
# holiday, or not published yet). The rest of the file (description,
# glossary link, header) is still sent, so the size check above does not
# catch it.
_NO_RESULT_LINE  : Final[str] = "Nenhum resultado"
_FIELD_SEPARATOR : Final[str] = ";"


# --- Public API ---

def build_export_payload(api_name: str, first_date: date, final_date: date) -> dict[str, object]:
    """
    Build the JSON body of a BDI export request.

    Kept separate so the yearly manifest records exactly what was sent.

    Parameters
    ----------
    api_name : str
        Report identifier as used in the BDI API.
    first_date : date
        First day requested, inclusive.
    final_date : date
        Last day requested, inclusive.

    Returns
    -------
    dict[str, object]
        The request body.
    """
    return {
        "Name"      : api_name,
        "Date"      : f"{first_date:%Y-%m-%d}",
        "FinalDate" : f"{final_date:%Y-%m-%d}",
        "ClientId"  : "",
        "Filters"   : {},
    }


def fetch_report_csv(
    api_name   : str,
    trade_date : date,
    timeout    : int = _REQUEST_TIMEOUT,
    *,
    final_date : date | None = None,
) -> bytes | None:
    """
    Fetch the CSV export for a single BDI report and trading date or range.

    Parameters
    ----------
    api_name : str
        Report identifier as used in the BDI API (e.g. ``"DailyAverageStocks"``).
    trade_date : date
        Trading date to request; the first day of the range when
        ``final_date`` is given.
    timeout : int, optional
        HTTP request timeout in seconds. Default is ``300``.
    final_date : date | None, optional
        Last day of the range, inclusive. ``None`` (default) requests
        ``trade_date`` alone. Keyword-only, so existing calls keep their
        meaning.

    Returns
    -------
    bytes | None
        Raw CSV content as bytes, or ``None`` if the report is unavailable
        for the requested date: B3 returned 404, an empty body, or a
        placeholder with no data row (see ``is_no_result``).

    Raises
    ------
    requests.HTTPError
        For HTTP errors other than 404.
    requests.RequestException
        For network-level errors (timeout, connection refused, etc.).
    """
    final_date = final_date or trade_date
    payload    = build_export_payload(api_name, trade_date, final_date)

    logger.debug("Fetching BDI report '%s' for %s to %s", api_name, trade_date, final_date)

    response = requests.post(_BDI_EXPORT_URL, json=payload, timeout=timeout)

    if response.status_code == 404:
        logger.warning(
            "Report '%s' not available for %s (404).", api_name, trade_date
        )
        return None

    response.raise_for_status()

    content = response.content

    # An empty or near-empty response means the report has no data for this
    # date (holiday, weekend, or report simply not published yet).
    if len(content) < _MIN_CONTENT_BYTES:
        logger.warning(
            "Report '%s' returned empty content for %s.", api_name, trade_date
        )
        return None

    # Not archived: an archived placeholder would make the pipeline skip this
    # date for good, even after B3 publishes the real report.
    if is_no_result(content):
        logger.warning(
            "Report '%s' has no result for %s.", api_name, trade_date
        )
        return None

    logger.debug(
        "Report '%s' fetched for %s — %d bytes.", api_name, trade_date, len(content)
    )
    return content


def is_no_result(content: bytes) -> bool:
    """
    Tell whether a BDI export is B3's "no result" placeholder.

    A placeholder has at least one ``Nenhum resultado`` line and no data
    row. A data row is a ``;``-separated line right below another one: a
    header followed by its first row, or two rows. In a placeholder, every
    header is followed by the marker, and the ``;`` lines of the preamble
    (glossary and calculator links) are never adjacent.

    Multi-section reports (``INDEXES``, ``PreviaQuadrimestral``) write the
    marker in an empty section of a file that has data in the others; such
    a file is not a placeholder. Single-section reports are placeholders
    exactly as before: header, marker, optional footer, with or without the
    preamble.

    Parameters
    ----------
    content : bytes
        Raw export, UTF-8 with or without BOM, LF or CRLF.

    Returns
    -------
    bool
        ``True`` if the file holds no data row at all.
    """
    lines = [
        line.removesuffix("\r")
        for line in content.decode("utf-8-sig", errors="replace").split("\n")
    ]
    if not any(line.strip() == _NO_RESULT_LINE for line in lines):
        return False
    return not any(
        _FIELD_SEPARATOR in line and _FIELD_SEPARATOR in next_line
        for line, next_line in pairwise(lines)
    )
