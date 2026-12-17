# src/b3_data_collector/bdi/run_yearly.py

"""
Command line for the yearly archive of BDI reports (run by hand).

Usage
-----
    python -m b3_data_collector.bdi.run_yearly 1986-2025
    python -m b3_data_collector.bdi.run_yearly 2026
    python -m b3_data_collector.bdi.run_yearly 2026 --new-version
    python -m b3_data_collector.bdi.run_yearly 2026 --new-version --allow-revisions

Years are single years (``2026``), inclusive ranges (``1986-2025``) or both,
separated by spaces. Each year is one request to B3, with a pause between
them. A year that fails does not stop the others; the exit code is 1 when
any year failed, so the terminal shows it.

Rejected bytes go to ``data/bdi_yearly_rejected/``; the log goes to the
terminal and to ``logs/b3_bdi_yearly.log``. Version rules and the manifest
are described in ``_yearly_archive``.

Not scheduled: the daily archive keeps coming from ``run_daily``.
"""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import sys
import time
from collections.abc import Sequence
from typing import Final

import requests
from botocore.exceptions import BotoCoreError, ClientError

from b3_data_collector.bdi._yearly_archive import (
    YearlyArchiveError,
    archive_year,
)
from b3_data_collector.bdi._yearly_content import (
    YEARLY_REPORTS,
    YearlyFileRejectedError,
)
from b3_data_collector.common import StageStatus, build_s3_client, require_s3_bucket
from b3_data_collector.config import settings
from b3_data_collector.paths import DATA_DIR, LOGS_DIR

# --- Module constants ---

DEFAULT_REPORT        : Final[str]   = "DIover"
DEFAULT_PAUSE_SECONDS : Final[float] = 2.0
REJECTED_DIR_NAME     : Final[str]   = "bdi_yearly_rejected"
LOG_FILE_NAME         : Final[str]   = "b3_bdi_yearly.log"

logger = logging.getLogger(__name__)


# --- Public API ---

def parse_years(tokens: Sequence[str]) -> list[int]:
    """
    Expand year arguments into a sorted list without repetitions.

    Parameters
    ----------
    tokens : Sequence[str]
        Each a year (``"2026"``) or an inclusive range (``"1986-2025"``).

    Returns
    -------
    list[int]
        Years in increasing order.

    Raises
    ------
    ValueError
        If a token is not a year or a range, or a range is reversed.
    """
    years: set[int] = set()
    for token in tokens:
        first, separator, last = token.partition("-")
        if not first.isdigit() or (separator and not last.isdigit()):
            raise ValueError(f"not a year or a range of years: {token!r}")
        start, end = int(first), int(last) if separator else int(first)
        if start > end:
            raise ValueError(f"reversed range: {token!r}")
        years.update(range(start, end + 1))
    return sorted(years)


def main(argv: Sequence[str] | None = None) -> int:
    """
    Archive the requested years and report each one.

    Parameters
    ----------
    argv : Sequence[str] | None, optional
        Arguments without the program name; ``None`` reads ``sys.argv``.

    Returns
    -------
    int
        ``0`` when every year was archived or skipped, ``1`` otherwise.
    """
    parser = _build_parser()
    args   = parser.parse_args(argv)
    if args.allow_revisions and not args.new_version:
        parser.error("--allow-revisions requires --new-version")
    try:
        years = parse_years(args.years)
    except ValueError as exc:
        parser.error(str(exc))

    _configure_logging()
    report = YEARLY_REPORTS[args.report]
    bucket = require_s3_bucket(settings.AWS_S3_BUCKET_B3)
    client = build_s3_client()
    logger.info("Yearly archive of %s: %d year(s), %d to %d",
                report.api_name, len(years), years[0], years[-1])

    failed: list[int] = []
    for position, year in enumerate(years):
        if position:
            time.sleep(args.pause)
        try:
            result = archive_year(
                report, year,
                client          = client,
                bucket          = bucket,
                rejected_dir    = DATA_DIR / REJECTED_DIR_NAME,
                new_version     = args.new_version,
                allow_revisions = args.allow_revisions,
            )
        except (YearlyFileRejectedError, YearlyArchiveError, ValueError,
                requests.RequestException, BotoCoreError, ClientError) as exc:
            logger.error("%d FAILED: %s", year, exc)
            failed.append(year)
            continue
        label = "ARCHIVED" if result.status is StageStatus.SUCCESS else "SKIPPED"
        logger.info("%d %s: %s", year, label, result.detail)

    if failed:
        logger.error("Failed years: %s", ", ".join(map(str, failed)))
        return 1
    logger.info("Done: every year archived or already archived.")
    return 0


# --- Internal helpers ---

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog        = "python -m b3_data_collector.bdi.run_yearly",
        description = "Archive whole calendar years of a BDI report in S3.",
    )
    parser.add_argument("years", nargs="+", help="years or ranges, e.g. 1986-2025 2026")
    parser.add_argument("--report", choices=sorted(YEARLY_REPORTS), default=DEFAULT_REPORT,
                        help=f"BDI report (default {DEFAULT_REPORT})")
    parser.add_argument("--new-version", action="store_true",
                        help="download archived years again; new bytes become a new version")
    parser.add_argument("--allow-revisions", action="store_true",
                        help="with --new-version, accept rows that changed or disappeared")
    parser.add_argument("--pause", type=float, default=DEFAULT_PAUSE_SECONDS,
                        help=f"seconds between requests (default {DEFAULT_PAUSE_SECONDS:g})")
    return parser


def _configure_logging() -> None:
    formatter = logging.Formatter(
        fmt     = "%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
        datefmt = "%Y-%m-%d %H:%M:%S",
    )
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    file_handler = logging.handlers.RotatingFileHandler(
        filename    = LOGS_DIR / LOG_FILE_NAME,
        maxBytes    = 10 * 1024 * 1024,
        backupCount = 30,
        encoding    = "utf-8",
    )
    file_handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.addHandler(stream_handler)
    root_logger.addHandler(file_handler)


if __name__ == "__main__":
    sys.exit(main())
