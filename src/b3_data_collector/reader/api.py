# src/b3_data_collector/reader/api.py

"""
Public reader API — turns S3-collected data into pandas DataFrames.

BDI reports are parsed via the registry in ``bdi/parsers/`` (one
parser per report, since layouts vary); tick-by-tick data is read
directly, since both feeds share a single canonical schema and require
no per-report parsing.

Besides the DataFrame readers, the module exposes the raw files: the
``fetch_*_file`` functions write one date's object to a caller-chosen
path and report its S3 version and SHA-256, and
``read_tick_by_tick_metadata`` reads a ticks file's provenance without
downloading it. Caching decisions (whether to fetch again) belong to the
caller.

Date input contract
--------------------
Identical to the collector pipelines, resolved via ``common.resolve_dates``:

- Single date  : ``"2026-06-30"`` or ``date(2026, 6, 30)``
- Explicit list: ``["2026-06-29", "2026-06-30"]``
- Date range   : ``("2026-06-01", "2026-06-30")`` — expanded to business days

For the DataFrame readers, dates with no corresponding object in S3 are
skipped with a warning rather than raising — a partial result across a
wide range is more useful than an all-or-nothing failure. A file that
exists but fails its parser's layout checks is different: it raises
``BDIFormatError`` and stops the read. The single-date
``fetch_*_file`` and ``read_tick_by_tick_metadata`` raise
``FileNotFoundError`` instead, and only for a missing object: credential,
permission and network errors propagate unchanged.

DIover history
--------------
``read_di_over_history`` reads the yearly DIover archive (one file per
calendar year since 1986) into the same columns and dtypes as
``read_bdi_report("DIover", ...)``, so the two concatenate as they are.
Years, not dates: a single year, a list, or an inclusive ``(first, last)``
range. Each year's CSV is checked against its manifest's SHA-256.
``fetch_di_over_history_file`` and ``read_di_over_history_manifest`` give
the raw file and its typed provenance. See ``docs/bdi/di_over_history.md``.
"""

from __future__ import annotations

import hashlib
import io
import logging
from datetime import date
from pathlib import Path
from typing import Final

import pandas as pd

from ..bdi.parsers import BDIFormatError, read_bdi_report_file
from ..bdi.parsers._di_over_history import read_di_over_history_file
from ..common import parse_date, resolve_dates
from ..tick_by_tick import FeedType
from ..tick_by_tick._contract import ContractViolationError, TicksProvenance
from ._client import (
    bdi_report_key,
    di_over_history_key,
    download_to_file,
    fetch_bdi_report_bytes,
    fetch_di_over_history_bytes,
    fetch_di_over_history_manifest,
    fetch_tick_by_tick_bytes,
    fetch_tick_by_tick_schema,
    tick_by_tick_key,
)
from ._errors import S3ObjectChangedError
from ._models import DIOverHistoryManifest, FetchedFile

logger = logging.getLogger(__name__)

DateInput = str | date | list[str | date] | tuple[str | date, str | date]
YearInput = int | list[int] | tuple[int, int]

REPORT_DATE_COLUMN: Final[str] = "report_date"


# --- Public API ---

def read_bdi_report(api_name: str, dates: DateInput) -> pd.DataFrame:
    """
    Read one or more trading dates of a BDI report already collected to S3.

    Parameters
    ----------
    api_name : str
        BDI API name of the report (e.g. ``"BTBLoanBalance"``), as defined
        in ``b3_data_collector.bdi._catalog``. A parser must be registered
        for this report in ``b3_data_collector.bdi.parsers``.
    dates : str | date | list[str | date] | tuple[str | date, str | date]
        Trading dates to read:

        - Single date  : ``"2026-06-30"`` or ``date(2026, 6, 30)``
        - Explicit list: ``["2026-06-29", "2026-06-30"]``
        - Date range   : ``("2026-06-01", "2026-06-30")``

    Returns
    -------
    pd.DataFrame
        Concatenated rows across all requested dates, in date order, with
        a leading ``report_date`` column (``datetime64[ns]``, no time
        zone). ``report_date`` is the requested date, the one in the S3
        key, not a date read from the file's content. Empty if none of
        the requested dates has data in S3.

    Raises
    ------
    KeyError
        If ``api_name`` is not a known report in the catalog.
    NotImplementedError
        If no parser is registered yet for ``api_name``.
    BDIFormatError
        If a date's file does not match the report's declared layout. The
        whole read stops, with the date in the error; only a date with no
        file at all is skipped with a warning.
    """
    frames: list[pd.DataFrame] = []

    for trade_date in resolve_dates(dates):
        try:
            content = fetch_bdi_report_bytes(api_name=api_name, trade_date=trade_date)
        except FileNotFoundError:
            logger.warning(
                "No '%s' report in S3 for %s — skipping.", api_name, trade_date
            )
            continue

        try:
            frame = read_bdi_report_file(
                content, report_name=api_name, trade_date=trade_date
            )
        except BDIFormatError as exc:
            # A day that fails the layout checks stops the read: a warning
            # here would leave a silent hole in a daily snapshot.
            raise exc.with_trade_date(trade_date) from exc
        # The parser only sees bytes; without this column, rows from
        # several dates of a daily snapshot could not be told apart.
        frame.insert(
            0,
            REPORT_DATE_COLUMN,
            pd.Series(pd.Timestamp(trade_date), index=frame.index, dtype="datetime64[ns]"),
        )
        frames.append(frame)

    if not frames:
        return pd.DataFrame()

    return pd.concat(frames, ignore_index=True)


def read_tick_by_tick(feed: FeedType, dates: DateInput) -> pd.DataFrame:
    """
    Read one or more trading dates of processed tick-by-tick data from S3.

    Parameters
    ----------
    feed : FeedType
        Feed selector (``FeedType.RV`` or ``FeedType.DERIV``).
    dates : str | date | list[str | date] | tuple[str | date, str | date]
        Trading dates to read (same contract as ``read_bdi_report``).

    Returns
    -------
    pd.DataFrame
        Concatenated ticks across all requested dates, in date order.
        Empty if none of the requested dates has data in S3.
    """
    frames: list[pd.DataFrame] = []

    for trade_date in resolve_dates(dates):
        try:
            content = fetch_tick_by_tick_bytes(feed=feed, trade_date=trade_date)
        except FileNotFoundError:
            logger.warning(
                "[%s] No ticks Parquet in S3 for %s — skipping.",
                feed.config.label, trade_date,
            )
            continue

        frames.append(pd.read_parquet(io.BytesIO(content)))

    if not frames:
        return pd.DataFrame()

    return pd.concat(frames, ignore_index=True)

def fetch_tick_by_tick_file(
    feed       : FeedType,
    trade_date : str | date,
    dest       : str | Path,
) -> FetchedFile:
    """
    Download one date's processed ticks Parquet from S3 to ``dest``.

    Always downloads, replacing ``dest`` atomically if it exists.

    Parameters
    ----------
    feed : FeedType
        Feed selector (``FeedType.RV`` or ``FeedType.DERIV``).
    trade_date : str | date
        Trading date, ``date`` or ``"YYYY-MM-DD"``.
    dest : str | Path
        Full path of the local file to write. Missing parent directories
        are created.

    Returns
    -------
    FetchedFile
        Path written, S3 key and version, SHA-256 and size of the bytes.

    Raises
    ------
    FileNotFoundError
        If no ticks Parquet exists in S3 for this feed and date.
    botocore.exceptions.ClientError
        For any other S3 error (credentials, permissions, ...).
    """
    key = tick_by_tick_key(feed, parse_date(trade_date))
    return download_to_file(key, Path(dest))


def fetch_bdi_report_file(
    api_name   : str,
    trade_date : str | date,
    dest       : str | Path,
) -> FetchedFile:
    """
    Download one date's BDI report CSV from S3 to ``dest``, unparsed.

    Always downloads, replacing ``dest`` atomically if it exists. Works
    for every catalog report, with or without a registered parser.

    Parameters
    ----------
    api_name : str
        BDI API name of the report (e.g. ``"InstrumentsDerivatives"``).
    trade_date : str | date
        Trading date, ``date`` or ``"YYYY-MM-DD"``.
    dest : str | Path
        Full path of the local file to write. Missing parent directories
        are created.

    Returns
    -------
    FetchedFile
        Path written, S3 key and version, SHA-256 and size of the bytes.

    Raises
    ------
    KeyError
        If ``api_name`` is not a known report in the catalog.
    FileNotFoundError
        If no object exists in S3 for this report and date.
    botocore.exceptions.ClientError
        For any other S3 error (credentials, permissions, ...).
    """
    key = bdi_report_key(api_name, parse_date(trade_date))
    return download_to_file(key, Path(dest))


def read_tick_by_tick_metadata(feed: FeedType, trade_date: str | date) -> TicksProvenance:
    """
    Read the provenance in a ticks Parquet footer, without the data.

    Parameters
    ----------
    feed : FeedType
        Feed selector (``FeedType.RV`` or ``FeedType.DERIV``).
    trade_date : str | date
        Trading date, ``date`` or ``"YYYY-MM-DD"``.

    Returns
    -------
    TicksProvenance
        The footer fields described in
        ``docs/tick_by_tick_parquet_contract.md``.

    Raises
    ------
    FileNotFoundError
        If no ticks Parquet exists in S3 for this feed and date.
    ValueError
        If the object is not a Parquet file, or its footer has no (or
        malformed) provenance, i.e. it predates the tick contract.
    S3ObjectChangedError
        If the file was overwritten while its footer was being read. Not
        retried here; calling again reads the new file.
    botocore.exceptions.ClientError
        For any other S3 error (credentials, permissions, ...).
    """
    parsed_date = parse_date(trade_date)
    schema = fetch_tick_by_tick_schema(feed, parsed_date)
    try:
        return TicksProvenance.from_schema(schema)
    except ContractViolationError as exc:
        raise ContractViolationError(
            f"[{feed.config.label}] Ticks Parquet for {parsed_date} has no valid "
            f"provenance in its footer ({exc}). Rebuild it with the backfill."
        ) from exc


# --- DIover history ---

def read_di_over_history(years: YearInput) -> pd.DataFrame:
    """
    Read one or more archived years of the DIover history.

    Parameters
    ----------
    years : int | list[int] | tuple[int, int]
        A year (``1998``), a list of years (``[1998, 2025]``) or an
        inclusive range (``(1986, 2025)``).

    Returns
    -------
    pd.DataFrame
        One row per day, in date order: ``report_date``
        (``datetime64[ns]``, the day the DI refers to), then the columns and
        dtypes of ``read_bdi_report("DIover", ...)``. ``<NA>`` where B3
        wrote ``-``, and where it wrote ``0`` for "not reported"
        (operations and Selic up to 1994-06-30, factor up to 1997-12-30).
        Values are as published: rates before 1998 are not % p.a. Empty if
        none of the years is archived.

    Raises
    ------
    ValueError
        If ``years`` is not a year, a list of years or a ``(first, last)``
        pair with ``first <= last``.
    S3ObjectChangedError
        If a year's CSV does not match the SHA-256 of its manifest, as when
        a new version is written during the read; read again.
    ManifestFormatError
        If a manifest is not one this version understands.
    BDIFormatError
        If a year's file does not match the yearly layout; the read stops.
    """
    frames: list[pd.DataFrame] = []

    for year in _resolve_years(years):
        try:
            manifest = fetch_di_over_history_manifest(year)
            content = fetch_di_over_history_bytes(year)
        except FileNotFoundError:
            logger.warning("No DIover history in S3 for %d — skipping.", year)
            continue

        # Manifest first, then the CSV: a version written in between leaves
        # them out of step, which the hash shows.
        sha256 = hashlib.sha256(content).hexdigest()
        if sha256 != manifest.sha256:
            raise S3ObjectChangedError(
                f"DIover {year}: the CSV read ({sha256[:12]}) is not the one its manifest "
                f"describes ({manifest.sha256[:12]}); it changed during the read, read again"
            )
        frames.append(read_di_over_history_file(content, year))

    if not frames:
        return pd.DataFrame()

    return pd.concat(frames, ignore_index=True)


def fetch_di_over_history_file(year: int, dest: str | Path) -> FetchedFile:
    """
    Download one archived year of the DIover history to ``dest``, unparsed.

    Always downloads, replacing ``dest`` atomically if it exists.

    Parameters
    ----------
    year : int
        Calendar year.
    dest : str | Path
        Full path of the local file to write. Missing parent directories
        are created.

    Returns
    -------
    FetchedFile
        Path written, S3 key and version, SHA-256 and size of the bytes.
        Compare ``sha256`` with ``read_di_over_history_manifest(year)``.

    Raises
    ------
    FileNotFoundError
        If the year is not archived.
    botocore.exceptions.ClientError
        For any other S3 error (credentials, permissions, ...).
    """
    return download_to_file(di_over_history_key(year), Path(dest))


def read_di_over_history_manifest(year: int) -> DIOverHistoryManifest:
    """
    Read the provenance of one archived year of the DIover history.

    Parameters
    ----------
    year : int
        Calendar year.

    Returns
    -------
    DIOverHistoryManifest
        Year, S3 key, source URL, download time, SHA-256, size, S3 version,
        layout, rows, first and last date, and whether the year was closed.

    Raises
    ------
    FileNotFoundError
        If the year has no manifest in S3.
    ManifestFormatError
        If the manifest is of another version, report or year.
    """
    return fetch_di_over_history_manifest(year)


def _resolve_years(years: YearInput) -> list[int]:
    if isinstance(years, bool):
        raise ValueError(f"not a year: {years!r}")
    if isinstance(years, int):
        return [years]
    if isinstance(years, tuple):
        if len(years) != 2 or not all(_is_year(year) for year in years) or years[0] > years[1]:
            raise ValueError(f"expected an inclusive (first, last) range of years, got {years!r}")
        return list(range(years[0], years[1] + 1))
    if isinstance(years, list) and years and all(_is_year(year) for year in years):
        return sorted(set(years))
    raise ValueError(f"expected a year, a list of years or a (first, last) range, got {years!r}")


def _is_year(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)
