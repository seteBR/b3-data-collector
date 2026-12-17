# src/b3_data_collector/reader/__init__.py

"""
Read-access layer for data already collected to S3 by the BDI and
tick-by-tick pipelines.

Public API
----------
read_bdi_report
    Read one or more trading dates of a BDI report CSV from S3 into a
    single DataFrame, with a leading ``report_date`` column.
read_tick_by_tick
    Read one or more trading dates of processed tick-by-tick Parquet
    data from S3 into a single DataFrame.
fetch_bdi_report_file
    Write one date's BDI report CSV, unparsed, to a local path.
fetch_tick_by_tick_file
    Write one date's ticks Parquet to a local path.
read_tick_by_tick_metadata
    Read a ticks Parquet's footer provenance without downloading it.
read_di_over_history
    Read years of the DIover history (one archived file per calendar year
    since 1986) with the columns and dtypes of ``read_bdi_report("DIover")``.
fetch_di_over_history_file
    Write one year's DIover history CSV, unparsed, to a local path.
read_di_over_history_manifest
    Read one year's provenance (``DIOverHistoryManifest``).
DIOverHistoryManifest
    Typed manifest of an archived year: source, download time, SHA-256,
    S3 version, rows, first and last date.
ManifestFormatError
    Raised when a manifest is not one this version understands.
FetchedFile
    What a ``fetch_*_file`` call wrote: path, S3 key and version, SHA-256
    and size.
TicksProvenance
    Provenance fields stored in every ticks Parquet footer.
S3ObjectChangedError
    Raised when an object is overwritten in the middle of a multi-request
    read; the caller may retry.
BDIFormatError
    Raised when a BDI file does not match its report's declared layout;
    carries the report, date, column, line and value.

See ``api.py`` for full parameter documentation.

Examples
--------
>>> from b3_data_collector.reader import read_bdi_report
>>> df = read_bdi_report("BTBLoanBalance", dates=("2026-06-01", "2026-06-30"))

>>> from b3_data_collector.reader import fetch_tick_by_tick_file
>>> from b3_data_collector.tick_by_tick import FeedType
>>> fetched = fetch_tick_by_tick_file(FeedType.DERIV, "2026-06-30", "cache/2026-06-30.parquet")
"""

from __future__ import annotations

from ..bdi.parsers import BDIFormatError
from ..tick_by_tick._contract import TicksProvenance
from ._errors import ManifestFormatError, S3ObjectChangedError
from ._models import DIOverHistoryManifest, FetchedFile
from .api import (
    fetch_bdi_report_file,
    fetch_di_over_history_file,
    fetch_tick_by_tick_file,
    read_bdi_report,
    read_di_over_history,
    read_di_over_history_manifest,
    read_tick_by_tick,
    read_tick_by_tick_metadata,
)

__all__: list[str] = [
    "BDIFormatError",
    "DIOverHistoryManifest",
    "FetchedFile",
    "ManifestFormatError",
    "S3ObjectChangedError",
    "TicksProvenance",
    "fetch_bdi_report_file",
    "fetch_di_over_history_file",
    "fetch_tick_by_tick_file",
    "read_bdi_report",
    "read_di_over_history",
    "read_di_over_history_manifest",
    "read_tick_by_tick",
    "read_tick_by_tick_metadata",
]
