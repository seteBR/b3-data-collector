# b3_data_collector/trade_information/pipeline.py

"""Archive TradeInformationConsolidated for a list of dates: skip archived days, never overwrite, one at a time."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import date
from typing import Final

from ..common import StageStatus, build_s3_client, s3_object_exists, upload_bytes_to_s3
from ..config import settings
from ._client import fetch_trade_information

logger = logging.getLogger(__name__)

_KEY_PREFIX    : Final[str]   = "b3/trade_information_consolidated/"
_PAUSE_SECONDS : Final[float] = 1.0  # polite throttle between B3 requests


@dataclass
class TradeInformationResult:
    statuses: dict[date, StageStatus]

    @property
    def failed_dates(self) -> list[date]:
        return [d for d, s in self.statuses.items() if s is StageStatus.FAILED]


def archive_key(trade_date: date) -> str:
    return f"{_KEY_PREFIX}year={trade_date:%Y}/{trade_date}.csv"


def _archive_one(trade_date: date) -> StageStatus:
    key = archive_key(trade_date)
    try:
        if s3_object_exists(build_s3_client(), settings.AWS_S3_BUCKET_B3, key):
            return StageStatus.SKIPPED
        content = fetch_trade_information(trade_date)
    except Exception as exc:  # network, HTTP, a non-final file, or the archive check
        logger.error("TradeInformationConsolidated %s failed: %s", trade_date, exc)
        return StageStatus.FAILED

    if content is None:
        return StageStatus.UNAVAILABLE
    return upload_bytes_to_s3(content, settings.AWS_S3_BUCKET_B3, key, "text/csv")


def run_trade_information(dates: list[date]) -> TradeInformationResult:
    statuses: dict[date, StageStatus] = {}
    for i, trade_date in enumerate(dates):
        statuses[trade_date] = status = _archive_one(trade_date)
        logger.info("%s  TradeInformationConsolidated  [%s]", trade_date, status.name)
        if status is not StageStatus.SKIPPED and i < len(dates) - 1:
            time.sleep(_PAUSE_SECONDS)
    return TradeInformationResult(statuses)
