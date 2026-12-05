# b3_data_collector/pesquisa_pregao/_client.py

"""
Download one "pesquisa por pregão" file and validate it before it can be archived.

Probed 2026-12-05: a day without a file returns a 22-byte empty zip. A real
day returns a zip holding exactly one member, ``PRyymmdd.zip`` (itself a
zip) or ``TSyymmdd.ex_``.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from datetime import date
from typing import Final

import requests

_URL     : Final[str] = "https://www.b3.com.br/pesquisapregao/download"
_TIMEOUT : Final[int] = 120


@dataclass(frozen=True)
class FileType:
    ext: str
    prefix: str
    inner_is_zip: bool


FILE_TYPES: Final[dict[str, FileType]] = {
    "PR": FileType(ext=".zip", prefix="b3/bvbg086/", inner_is_zip=True),
    "TS": FileType(ext=".ex_", prefix="b3/reference_rates/", inner_is_zip=False),
}


def file_name(file_type: str, trade_date: date) -> str:
    return f"{file_type}{trade_date:%y%m%d}{FILE_TYPES[file_type].ext}"


def _valid_zip(data: bytes, what: str) -> zipfile.ZipFile:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
        bad = archive.testzip()
    except (zipfile.BadZipFile, EOFError, OSError) as exc:
        raise ValueError(f"{what} is not a valid zip: {exc}") from exc
    if bad is not None:
        raise ValueError(f"{what} has a corrupt member: {bad}")
    return archive


def fetch(file_type: str, trade_date: date) -> bytes | None:
    """
    Return the outer zip exactly as served, or ``None`` when B3 has no file for the day.

    Raises
    ------
    requests.RequestException
        HTTP or network errors.
    ValueError
        Not a valid zip, not exactly one member with the expected name and a
        non-empty body, or (PR) an inner zip that is invalid or empty.
    """
    name = file_name(file_type, trade_date)
    response = requests.get(_URL, params={"filelist": name}, timeout=_TIMEOUT)
    response.raise_for_status()
    content = response.content

    outer = _valid_zip(content, name)
    members = outer.infolist()
    if not members:
        return None
    if len(members) != 1 or members[0].filename != name or members[0].file_size == 0:
        raise ValueError(f"{name}: unexpected members {[(m.filename, m.file_size) for m in members]}")

    if FILE_TYPES[file_type].inner_is_zip:
        inner = _valid_zip(outer.read(name), f"inner {name}")
        if not inner.infolist():
            raise ValueError(f"inner {name} is an empty zip")
    return content
