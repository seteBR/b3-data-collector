# b3_data_collector/pesquisa_pregao/pipeline.py

"""Archive PR/TS files for a list of dates: skip archived days, never overwrite, one request at a time."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import date
from typing import Final

from ..common import StageStatus, build_s3_client, s3_object_exists, upload_bytes_to_s3
from ..config import settings
from ._client import FILE_TYPES, fetch, file_name

logger = logging.getLogger(__name__)

_PAUSE_SECONDS: Final[float] = 1.0  # polite throttle between B3 requests


@dataclass
class FileResult:
    statuses: dict[date, StageStatus]

    @property
    def failed_dates(self) -> list[date]:
        return [d for d, s in self.statuses.items() if s is StageStatus.FAILED]


def archive_key(file_type: str, trade_date: date) -> str:
    return f"{FILE_TYPES[file_type].prefix}year={trade_date:%Y}/{file_name(file_type, trade_date)}"


def _archive_one(file_type: str, trade_date: date) -> StageStatus:
    key = archive_key(file_type, trade_date)
    try:
        if s3_object_exists(build_s3_client(), settings.AWS_S3_BUCKET_B3, key):
            return StageStatus.SKIPPED
        content = fetch(file_type, trade_date)
    except Exception as exc:  # network, HTTP, an invalid zip, or the archive check
        logger.error("%s %s failed: %s", file_type, trade_date, exc)
        return StageStatus.FAILED
    if content is None:
        return StageStatus.UNAVAILABLE
    return upload_bytes_to_s3(content, settings.AWS_S3_BUCKET_B3, key, "application/zip")


def run_files(file_type: str, dates: list[date]) -> FileResult:
    statuses: dict[date, StageStatus] = {}
    for i, trade_date in enumerate(dates):
        statuses[trade_date] = status = _archive_one(file_type, trade_date)
        logger.info("%s  %s  [%s]", trade_date, file_type, status.name)
        if status is not StageStatus.SKIPPED and i < len(dates) - 1:
            time.sleep(_PAUSE_SECONDS)
    return FileResult(statuses)
