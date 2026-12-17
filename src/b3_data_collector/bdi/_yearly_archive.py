# src/b3_data_collector/bdi/_yearly_archive.py

"""
Yearly archive of BDI reports in S3: keys, manifest and version rules.

One call to ``archive_year`` downloads one calendar year of a report,
checks it (``_yearly_content``), and writes the CSV, byte for byte as B3
sent it, and a JSON manifest next to it.

Key format
----------
b3/bdi/yearly/{section}/{api_name}/{api_name}-{YYYY}.csv
b3/bdi/yearly/{section}/{api_name}/{api_name}-{YYYY}.manifest.json

The prefix is a sibling of the daily ``b3/bdi/reports/``, so listings of the
daily archive (``scripts/s3_inventory.py``) never see these files.

Version rules
-------------
- A year already archived, with its manifest, is skipped without a
  download, unless ``new_version`` is set.
- With ``new_version``, bytes equal to the archived ones are skipped; new
  bytes are written as a new S3 version of the same key (the bucket must
  have versioning enabled, or the call refuses), never in place of the old.
- A new version may only add rows. A row that changed or disappeared
  refuses the call, unless ``allow_revisions`` is set; the manifest then
  lists the revised dates.
- Rejected bytes are never uploaded; they are kept in a local folder for
  inspection.

Manifest (``manifest_version`` 1)
---------------------------------
``report``, ``section``, ``year``; ``source`` (URL, method, request body);
``downloaded_at`` (UTC); ``file`` (key, S3 version id, SHA-256, size,
layout); ``content`` (rows, first and last date, ``year_closed``, weekdays
without a row); ``previous_version`` (version id and SHA-256 of the version
replaced, or null); ``revised_dates``.

Not here: the content checks (``_yearly_content``), the command line
(``run_yearly``), and reading the archive back (the reader).
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Final

from botocore.client import BaseClient
from botocore.exceptions import ClientError

from ..common import B3_TIMEZONE, StageStatus
from ._client import _BDI_EXPORT_URL, build_export_payload, fetch_report_csv
from ._yearly_content import (
    YearlyFileRejectedError,
    YearlyFileSummary,
    YearlyReport,
    read_data_rows,
    validate_yearly_file,
)

logger = logging.getLogger(__name__)

# --- Module constants ---

S3_YEARLY_PREFIX        : Final[str] = "b3/bdi/yearly/"
MANIFEST_SCHEMA_VERSION : Final[int] = 1

_CSV_CONTENT_TYPE      : Final[str] = "text/csv"
_MANIFEST_CONTENT_TYPE : Final[str] = "application/json"
_MAX_REVISIONS_SHOWN   : Final[int] = 10

FetchYear = Callable[..., bytes | None]


# --- Errors and results ---

class YearlyArchiveError(RuntimeError):
    """The archive refused to write a year (the S3 state does not allow it)."""


class YearlyRevisionError(YearlyArchiveError):
    """
    A new version changes or drops rows of the archived one.

    Parameters
    ----------
    message : str
        Description with the first differences.
    revised_dates : tuple[str, ...]
        Every date (ISO) whose row changed or disappeared.
    """

    def __init__(self, message: str, revised_dates: tuple[str, ...]) -> None:
        self.revised_dates : tuple[str, ...] = revised_dates
        super().__init__(message)


@dataclass(frozen=True)
class YearlyArchiveResult:
    """
    Outcome of ``archive_year`` for one year.

    Parameters
    ----------
    year : int
        Year processed.
    status : StageStatus
        ``SUCCESS`` when something was written, ``SKIPPED`` otherwise.
    key : str
        S3 key of the CSV.
    detail : str
        One line for the log: what was written or why nothing was.
    version_id : str | None
        S3 version of the CSV written, or ``None`` when nothing was written.
    sha256 : str | None
        SHA-256 of the bytes downloaded, or ``None`` when nothing was.
    """

    year       : int
    status     : StageStatus
    key        : str
    detail     : str
    version_id : str | None = None
    sha256     : str | None = None


@dataclass(frozen=True)
class _ArchivedVersion:
    version_id : str | None
    sha256     : str
    content    : bytes


# --- Keys ---

def build_yearly_key(report: YearlyReport, year: int) -> str:
    """
    Return the S3 key of a yearly CSV.

    Parameters
    ----------
    report : YearlyReport
        Report archived.
    year : int
        Calendar year.

    Returns
    -------
    str
        ``b3/bdi/yearly/{section}/{api_name}/{api_name}-{YYYY}.csv``.
    """
    return f"{_yearly_stem(report, year)}.csv"


def build_manifest_key(report: YearlyReport, year: int) -> str:
    """
    Return the S3 key of a yearly manifest.

    Parameters
    ----------
    report : YearlyReport
        Report archived.
    year : int
        Calendar year.

    Returns
    -------
    str
        The CSV key with ``.manifest.json`` in place of ``.csv``.
    """
    return f"{_yearly_stem(report, year)}.manifest.json"


# --- Public API ---

def archive_year(
    report          : YearlyReport,
    year            : int,
    *,
    client          : BaseClient,
    bucket          : str,
    rejected_dir    : Path,
    new_version     : bool = False,
    allow_revisions : bool = False,
    now             : datetime | None = None,
    fetch           : FetchYear = fetch_report_csv,
) -> YearlyArchiveResult:
    """
    Download, check and archive one calendar year of a report.

    Parameters
    ----------
    report : YearlyReport
        Report to archive.
    year : int
        Calendar year, from the series' first year to the current one.
    client : BaseClient
        S3 client.
    bucket : str
        Target bucket.
    rejected_dir : Path
        Local folder where rejected bytes are written for inspection.
    new_version : bool, optional
        Download again a year already archived and, if the bytes differ,
        write them as a new S3 version. Default ``False``.
    allow_revisions : bool, optional
        Accept a new version that changes or drops archived rows. Only
        meaningful with ``new_version``. Default ``False``.
    now : datetime | None, optional
        Time of the download, timezone-aware; ``None`` uses the clock.
        Injected by tests.
    fetch : FetchYear, optional
        Function with the signature of ``fetch_report_csv``. Injected by
        tests.

    Returns
    -------
    YearlyArchiveResult
        ``SUCCESS`` with the version written, or ``SKIPPED`` with the reason.

    Raises
    ------
    ValueError
        If ``year`` is before the series or after the current year, or
        ``allow_revisions`` is set without ``new_version``.
    YearlyFileRejectedError
        If B3 sent no data or bytes that fail the content checks. Nothing
        is uploaded; the bytes, if any, are in ``rejected_dir``.
    YearlyRevisionError
        If a new version changes archived rows and ``allow_revisions`` is
        not set.
    YearlyArchiveError
        If a new version is due and the bucket has no versioning enabled, or
        an archived file without manifest differs from what B3 now sends and
        ``new_version`` is not set.
    requests.RequestException
        For network errors talking to B3.
    botocore.exceptions.ClientError
        For S3 errors.
    """
    now   = now or datetime.now(timezone.utc)
    today = now.astimezone(B3_TIMEZONE).date()
    _check_arguments(report, year, today, new_version, allow_revisions)

    csv_key      = build_yearly_key(report, year)
    manifest_key = build_manifest_key(report, year)
    archived     = _read_archived(client, bucket, csv_key)
    has_manifest = _object_exists(client, bucket, manifest_key)

    if archived is not None and has_manifest and not new_version:
        return YearlyArchiveResult(year, StageStatus.SKIPPED, csv_key,
                                   "already archived; --new-version downloads it again")

    first_day, last_day = date(year, 1, 1), date(year, 12, 31)
    content = fetch(report.api_name, first_day, final_date=last_day)
    if content is None:
        raise YearlyFileRejectedError(
            report.api_name, year, "B3 returned no data (404, empty body or 'Nenhum resultado')"
        )

    try:
        summary = validate_yearly_file(content, report, year, today)
    except YearlyFileRejectedError as exc:
        saved = _save_rejected(rejected_dir, report, year, now, content)
        raise YearlyFileRejectedError(
            report.api_name, year, f"{exc.reason} (bytes kept in {saved})"
        ) from exc

    sha256 = hashlib.sha256(content).hexdigest()
    previous: _ArchivedVersion | None = None
    revised_dates: tuple[str, ...] = ()

    if archived is not None:
        if archived.sha256 == sha256:
            if has_manifest:
                return YearlyArchiveResult(year, StageStatus.SKIPPED, csv_key,
                                           "unchanged since the archived version", sha256=sha256)
            # The CSV went up but its manifest did not: describe that version.
            _put_manifest(client, bucket, manifest_key, _manifest(
                report, year, csv_key, archived.version_id, sha256, content, summary,
                now, previous=None, revised_dates=()))
            return YearlyArchiveResult(year, StageStatus.SUCCESS, csv_key,
                                       "manifest restored for the archived version",
                                       archived.version_id, sha256)
        if not new_version:
            raise YearlyArchiveError(
                f"{report.api_name} {year}: the archived file has no manifest and B3 now "
                "sends different bytes; nothing was written. Use --new-version to archive "
                "them as a new version."
            )
        revised_dates = _revised_dates(archived.content, content, report, year)
        if revised_dates and not allow_revisions:
            raise YearlyRevisionError(
                _revision_message(report, year, archived.content, content, revised_dates),
                revised_dates,
            )
        _require_versioning(client, bucket)
        previous = archived

    response = client.put_object(
        Bucket      = bucket,
        Key         = csv_key,
        Body        = content,
        ContentType = _CSV_CONTENT_TYPE,
        Metadata    = {"sha256": sha256},
    )
    version_id = response.get("VersionId")
    _put_manifest(client, bucket, manifest_key, _manifest(
        report, year, csv_key, version_id, sha256, content, summary, now,
        previous=previous, revised_dates=revised_dates))

    detail = (f"{summary.rows} rows, {summary.first_date} to {summary.last_date}, "
              f"layout {summary.layout}")
    if previous is not None:
        detail += f"; new version (previous {previous.version_id})"
    if revised_dates:
        detail += f"; {len(revised_dates)} revised rows"
    logger.info("Archived s3://%s/%s: %s", bucket, csv_key, detail)
    return YearlyArchiveResult(year, StageStatus.SUCCESS, csv_key, detail, version_id, sha256)


# --- Internal helpers ---

def _yearly_stem(report: YearlyReport, year: int) -> str:
    return f"{S3_YEARLY_PREFIX}{report.section}/{report.api_name}/{report.api_name}-{year}"


def _check_arguments(
    report          : YearlyReport,
    year            : int,
    today           : date,
    new_version     : bool,
    allow_revisions : bool,
) -> None:
    if not report.series_start.year <= year <= today.year:
        raise ValueError(
            f"{report.api_name}: year {year} is outside {report.series_start.year} to "
            f"{today.year}"
        )
    if allow_revisions and not new_version:
        raise ValueError("allow_revisions only applies together with new_version")


def _object_exists(client: BaseClient, bucket: str, key: str) -> bool:
    try:
        client.head_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in ("404", "NoSuchKey"):
            raise
        return False
    return True


def _read_archived(client: BaseClient, bucket: str, key: str) -> _ArchivedVersion | None:
    try:
        response = client.get_object(Bucket=bucket, Key=key)
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in ("404", "NoSuchKey"):
            raise
        return None
    content = response["Body"].read()
    return _ArchivedVersion(
        version_id = response.get("VersionId"),
        sha256     = hashlib.sha256(content).hexdigest(),
        content    = content,
    )


def _require_versioning(client: BaseClient, bucket: str) -> None:
    status = client.get_bucket_versioning(Bucket=bucket).get("Status")
    if status != "Enabled":
        raise YearlyArchiveError(
            f"bucket {bucket!r} has versioning {status or 'never enabled'}; a new version "
            "would replace the archived file, so nothing was written"
        )


def _revised_dates(
    archived : bytes,
    content  : bytes,
    report   : YearlyReport,
    year     : int,
) -> tuple[str, ...]:
    old_rows = read_data_rows(archived, report, year)
    new_rows = read_data_rows(content, report, year)
    return tuple(day for day, line in old_rows.items() if new_rows.get(day) != line)


def _revision_message(
    report        : YearlyReport,
    year          : int,
    archived      : bytes,
    content       : bytes,
    revised_dates : tuple[str, ...],
) -> str:
    old_rows = read_data_rows(archived, report, year)
    new_rows = read_data_rows(content, report, year)
    shown = [
        f"  {day}: archived {old_rows[day]!r} -> new {new_rows.get(day, '(missing)')!r}"
        for day in revised_dates[:_MAX_REVISIONS_SHOWN]
    ]
    more = len(revised_dates) - len(shown)
    return "\n".join([
        f"{report.api_name} {year}: the new download changes {len(revised_dates)} archived "
        "rows; nothing was written. Use --allow-revisions to archive it anyway.",
        *shown,
        *([f"  ... and {more} more"] if more else []),
    ])


def _save_rejected(
    rejected_dir : Path,
    report       : YearlyReport,
    year         : int,
    now          : datetime,
    content      : bytes,
) -> Path:
    rejected_dir.mkdir(parents=True, exist_ok=True)
    stamp = now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path  = rejected_dir / f"{report.api_name}-{year}-{stamp}.csv"
    path.write_bytes(content)
    return path


def _manifest(
    report        : YearlyReport,
    year          : int,
    csv_key       : str,
    version_id    : str | None,
    sha256        : str,
    content       : bytes,
    summary       : YearlyFileSummary,
    now           : datetime,
    *,
    previous      : _ArchivedVersion | None,
    revised_dates : tuple[str, ...],
) -> dict[str, object]:
    return {
        "manifest_version" : MANIFEST_SCHEMA_VERSION,
        "report"           : report.api_name,
        "section"          : report.section,
        "year"             : year,
        "source"           : {
            "url"    : _BDI_EXPORT_URL,
            "method" : "POST",
            "body"   : build_export_payload(report.api_name, date(year, 1, 1),
                                           date(year, 12, 31)),
        },
        "downloaded_at"    : now.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
        "file"             : {
            "key"        : csv_key,
            "version_id" : version_id,
            "sha256"     : sha256,
            "size_bytes" : len(content),
            "layout"     : summary.layout,
        },
        "content"          : {
            "rows"                 : summary.rows,
            "first_date"           : summary.first_date.isoformat(),
            "last_date"            : summary.last_date.isoformat(),
            # Closed when downloaded after the year ended, in B3's time zone.
            "year_closed"          : now.astimezone(B3_TIMEZONE).date() > date(year, 12, 31),
            "weekdays_without_row" : [day.isoformat() for day in summary.weekdays_without_row],
        },
        "previous_version" : None if previous is None else {
            "version_id" : previous.version_id,
            "sha256"     : previous.sha256,
        },
        "revised_dates"    : list(revised_dates),
    }


def _put_manifest(
    client   : BaseClient,
    bucket   : str,
    key      : str,
    manifest : dict[str, object],
) -> None:
    client.put_object(
        Bucket      = bucket,
        Key         = key,
        Body        = (json.dumps(manifest, indent=2, ensure_ascii=False) + "\n").encode("utf-8"),
        ContentType = _MANIFEST_CONTENT_TYPE,
    )
