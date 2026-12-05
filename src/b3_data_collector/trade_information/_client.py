# b3_data_collector/trade_information/_client.py

"""
Two-step download of B3's TradeInformationConsolidated file.

Step 1 asks for a token for the date; step 2 downloads the file with it
(same protocol as rb3's ``trade_information_download``). Probed 2026-12-05:

- weekend, holiday or not yet published: step 1 answers HTTP 400;
- older than B3's ~360-session window: step 2 answers 200 with an empty body;
- otherwise a ';'-separated file whose first line is the publication status.
"""

from __future__ import annotations

import logging
import time
from datetime import date
from typing import Final

import requests

logger = logging.getLogger(__name__)

_REQUEST_URL  : Final[str] = "https://arquivos.b3.com.br/api/download/requestname"
_DOWNLOAD_URL : Final[str] = "https://arquivos.b3.com.br/api/download/"
_TIMEOUT      : Final[int] = 120
_STEP_PAUSE_SECONDS : Final[float] = 1.0  # polite throttle between the token and the download request
_STATUS_LINE  : Final[str] = "Status do Arquivo: Final"
_HEADER       : Final[str] = (
    "RptDt;TckrSymb;ISIN;SgmtNm;MinPric;MaxPric;TradAvrgPric;LastPric;OscnPctg;"
    "AdjstdQt;AdjstdQtTax;RefPric;TradQty;FinInstrmQty;NtlFinVol"
)


def fetch_trade_information(trade_date: date) -> bytes | None:
    """
    Return the raw file for ``trade_date``, or ``None`` when B3 has none.

    Raises
    ------
    requests.RequestException
        HTTP errors other than the step-1 400, and network errors.
    ValueError
        The file is not final, has an unexpected header, or has no data rows.
        Such a file must never be archived; a later run retries it.
    """
    step1 = requests.get(
        _REQUEST_URL,
        params  = {"fileName": "TradeInformationConsolidated", "date": f"{trade_date:%Y-%m-%d}"},
        timeout = _TIMEOUT,
    )
    if step1.status_code == 400:
        logger.info("TradeInformationConsolidated not available for %s (400).", trade_date)
        return None
    step1.raise_for_status()

    token = step1.json().get("token")
    if not token:
        raise ValueError(f"No download token for {trade_date}: {step1.text[:200]!r}")

    time.sleep(_STEP_PAUSE_SECONDS)
    step2 = requests.get(_DOWNLOAD_URL, params={"token": token}, timeout=_TIMEOUT)
    step2.raise_for_status()
    content = step2.content
    if not content:
        logger.info("TradeInformationConsolidated empty for %s (outside B3's window).", trade_date)
        return None

    # Real files end every record with "\n" (checked 2026-12-05); a missing
    # final newline means the body was cut off, even inside the last field.
    if not content.endswith(b"\n"):
        raise ValueError(f"File for {trade_date} does not end with a newline (truncated).")

    lines = content.decode("utf-8", errors="replace").splitlines()
    if lines[0].strip() != _STATUS_LINE:
        raise ValueError(f"File for {trade_date} is not {_STATUS_LINE!r}: {lines[0][:80]!r}")
    if len(lines) < 2 or lines[1].strip() != _HEADER:
        raise ValueError(f"Unexpected header for {trade_date}: {lines[1][:120] if len(lines) > 1 else ''!r}")
    rows = [line for line in lines[2:] if line.strip()]
    if not rows:
        raise ValueError(f"No data rows for {trade_date}.")
    # Every row must have the header's field count, so a body cut off
    # mid-row (or garbled) is never archived.
    fields = _HEADER.count(";")
    bad = next((i for i, row in enumerate(rows, start=3) if row.count(";") != fields), None)
    if bad is not None:
        raise ValueError(f"Malformed data row at line {bad} for {trade_date}.")
    return content
