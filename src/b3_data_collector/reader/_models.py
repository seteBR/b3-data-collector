# src/b3_data_collector/reader/_models.py

"""
Value objects returned by the public reader API.

Holds only plain, immutable descriptions of what the reader produced. No
I/O happens here.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path


@dataclass(frozen=True, slots=True)
class FetchedFile:
    """
    A single S3 object written to a local file by a ``fetch_*_file`` call.

    Parameters
    ----------
    path : Path
        Local file the object was written to (the caller's ``dest``).
    s3_key : str
        Key of the object in the B3 bucket.
    sha256 : str
        Hex SHA-256 of the bytes written to ``path``, computed while
        writing.
    size_bytes : int
        Number of bytes written to ``path``.
    version_id : str | None
        S3 version of the object that was downloaded. With bucket
        versioning on, ``s3_key`` plus ``version_id`` identify the exact
        bytes; ``None`` when the bucket is not versioned.
    """

    path       : Path
    s3_key     : str
    sha256     : str
    size_bytes : int
    version_id : str | None


@dataclass(frozen=True, slots=True)
class DIOverHistoryManifest:
    """
    Provenance of one archived year of the DIover history.

    Built from the ``.manifest.json`` the collector writes next to each
    yearly CSV (``manifest_version`` 1). Only the fields a consumer needs
    to record provenance and check a download; the JSON has a few more
    (request body, weekdays without a row, previous version).

    Parameters
    ----------
    year : int
        Calendar year of the file.
    s3_key : str
        Key of the yearly CSV in the B3 bucket.
    source_url : str
        B3 endpoint the file was downloaded from.
    downloaded_at : datetime
        When the file was downloaded, timezone-aware (UTC).
    sha256 : str
        Hex SHA-256 of the CSV bytes.
    size_bytes : int
        Size of the CSV in bytes.
    version_id : str | None
        S3 version of the CSV this manifest describes; ``None`` when the
        bucket was not versioned.
    layout : str
        Start of file B3 sent (``no-preamble``, ``preamble-glossary-page``
        or ``preamble-glossary-pdf``).
    rows : int
        Number of data rows.
    first_date : date
        First ``Data referência`` in the file.
    last_date : date
        Last ``Data referência`` in the file.
    year_closed : bool
        Whether the file was downloaded after the year ended; ``False``
        for a current year still being published.
    """

    year          : int
    s3_key        : str
    source_url    : str
    downloaded_at : datetime
    sha256        : str
    size_bytes    : int
    version_id    : str | None
    layout        : str
    rows          : int
    first_date    : date
    last_date     : date
    year_closed   : bool
