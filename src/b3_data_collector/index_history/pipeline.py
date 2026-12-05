# b3_data_collector/index_history/pipeline.py

"""
Archive index history, write-once.

- Final years: ``b3/index_history/{INDEX}/year=YYYY.json``. Year Y is final
  only when fetched on or after Feb 1 of Y+1.
- Provisional years (current year, plus the previous one in January):
  ``b3/index_history/{INDEX}/current/{YYYY}-asof-{YYYY-MM-DD}.json``, one
  snapshot per run day.

The daily run touches only the provisional years and finalizes the previous
year; only a backfill (``since_year``) scans older years.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import date
from typing import Final

from ..common import StageStatus, build_s3_client, s3_object_exists, upload_bytes_to_s3
from ..config import settings
from ._client import fetch

logger = logging.getLogger(__name__)

INDICES        : tuple[str, ...] = ("IBOV", "IBXX", "IBXL", "SMLL", "IDIV", "IFIX")
_PREFIX        : Final[str]      = "b3/index_history/"
_PAUSE_SECONDS : Final[float]    = 1.0


@dataclass
class IndexResult:
    statuses: dict[tuple[str, str], StageStatus]

    @property
    def failed(self) -> list[tuple[str, str]]:
        return [k for k, s in self.statuses.items() if s is StageStatus.FAILED]


def _final_key(index: str, year: int) -> str:
    return f"{_PREFIX}{index}/year={year}.json"


def _snapshot_key(index: str, year: int, today: date) -> str:
    return f"{_PREFIX}{index}/current/{year}-asof-{today}.json"


def _is_final(year: int, today: date) -> bool:
    return today >= date(year + 1, 2, 1)


def _jobs(today: date, since_year: int | None) -> list[tuple[int, str, str]]:
    """(year, label, key) for every request this run may make, newest first."""
    jobs = []
    for year in (today.year, today.year - 1):
        if _is_final(year, today):
            jobs.append((year, f"year={year}", None))
        else:
            jobs.append((year, f"{year}-asof-{today}", "snapshot"))
    if since_year is not None:
        jobs += [(y, f"year={y}", None) for y in range(today.year - 2, since_year - 1, -1)]
    return jobs


def _archive_one(index: str, year: int, key: str) -> StageStatus:
    try:
        if s3_object_exists(build_s3_client(), settings.AWS_S3_BUCKET_B3, key):
            return StageStatus.SKIPPED
        content = fetch(index, year)
    except Exception as exc:  # network, HTTP, malformed JSON, or the archive check
        logger.error("%s %s failed: %s", index, year, exc)
        return StageStatus.FAILED
    if content is None:
        return StageStatus.UNAVAILABLE
    return upload_bytes_to_s3(content, settings.AWS_S3_BUCKET_B3, key, "application/json")


def run_index_history(today: date, since_year: int | None = None) -> IndexResult:
    statuses: dict[tuple[str, str], StageStatus] = {}
    for index in INDICES:
        for year, label, kind in _jobs(today, since_year):
            key = _snapshot_key(index, year, today) if kind == "snapshot" else _final_key(index, year)
            statuses[(index, label)] = status = _archive_one(index, year, key)
            logger.info("%s %s  [%s]", index, label, status.name)
            if status is not StageStatus.SKIPPED:
                time.sleep(_PAUSE_SECONDS)
    return IndexResult(statuses)
