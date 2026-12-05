# b3_data_collector/index_history/_client.py

"""
Fetch one year of daily values for one B3 index and validate it strictly.

Same request as rb3's ``stock_indexes_statistics_download``: the parameters
are base64-encoded JSON in the path. The response has ``results``: 31 rows
(day of month), each with ``rateValue1..12`` (one per month). rb3 turns
TLS verification off for this host; we keep it on, since the chain verified
fine from the laptop and the Dell7K on 2026-12-05.
"""

from __future__ import annotations

import base64
import json
import re
from typing import Final

import requests

_BASE    : Final[str] = "https://sistemaswebb3-listados.b3.com.br/indexStatisticsProxy/IndexCall/GetPortfolioDay"
_TIMEOUT : Final[int] = 60
_MONTHS  : Final[tuple[str, ...]] = tuple(f"rateValue{m}" for m in range(1, 13))
# Values arrive as en-us formatted text, e.g. "2,407.87", or null (probed 2026-12-05).
_NUMBER  : Final[re.Pattern[str]] = re.compile(r"-?\d{1,3}(,\d{3})*(\.\d+)?")


def url(index: str, year: int) -> str:
    params = json.dumps({"language": "en-us", "index": index, "year": year}, separators=(",", ":"))
    return f"{_BASE}/{base64.b64encode(params.encode()).decode()}"


def fetch(index: str, year: int) -> bytes | None:
    """
    Return the raw JSON for ``index``/``year``, or ``None`` when B3 has no data
    for that year (``results`` null, e.g. before the index existed, or every
    value null).

    Raises
    ------
    requests.RequestException
        HTTP or network errors.
    ValueError
        Not JSON, not 31 rows with days exactly 1..31, a month column missing,
        or a value that is neither null nor en-us number text.
    """
    response = requests.get(url(index, year), timeout=_TIMEOUT)
    response.raise_for_status()
    content = response.content

    try:
        rows = json.loads(content)["results"]
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError(f"{index} {year}: not the expected JSON: {exc}") from exc
    if rows is None:
        return None
    if not isinstance(rows, list) or len(rows) != 31 or not all(isinstance(r, dict) for r in rows):
        raise ValueError(f"{index} {year}: results is not a list of 31 objects")
    if sorted(r.get("day") for r in rows if type(r.get("day")) is int) != list(range(1, 32)):  # bool is not a day
        raise ValueError(f"{index} {year}: days are not exactly 1..31")

    values = []
    for r in rows:
        for month in _MONTHS:
            if month not in r:
                raise ValueError(f"{index} {year}: day {r['day']} lacks {month}")
            v = r[month]
            if v is not None and not (isinstance(v, str) and _NUMBER.fullmatch(v)):
                raise ValueError(f"{index} {year}: day {r['day']} {month} is {v!r}")
            values.append(v)
    if all(v is None for v in values):
        return None
    return content
