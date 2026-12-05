# b3_data_collector/tick_by_tick/gap_check.py

"""
Daily tick gap alert (design: docs/superpowers/specs/2026-12-05-tick-gap-alert-design.md).

A weekday 7-27 days old is a gap when B3 traded that day — its
TradeInformationConsolidated file is archived — but an RV or DERIV ticks
file is missing. B3 drops tick files after 28 days, so the alert gives the
days left. Exit 1 (and one alert) on gaps or archive errors.
"""

from __future__ import annotations

import logging
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Final

_SRC_DIR: Final[Path] = Path(__file__).resolve().parents[2]
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from b3_data_collector.common import (
    archive_reachable,
    build_s3_client,
    s3_object_exists,
    send_alert,
    today_b3,
)
from b3_data_collector.config import settings
from b3_data_collector.tick_by_tick._feed import FeedType
from b3_data_collector.trade_information.pipeline import archive_key as trading_day_key

OLDEST_DAYS : Final[int] = 27  # B3 serves a tick day for 28 days
NEWEST_DAYS : Final[int] = 7   # a week of look-back retries first
B3_KEEPS    : Final[int] = 28

logger = logging.getLogger(__name__)


def _configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s")


def find_tick_gaps(today: date) -> list[tuple[date, list[str]]]:
    client, bucket = build_s3_client(), settings.AWS_S3_BUCKET_B3
    gaps = []
    for age in range(OLDEST_DAYS, NEWEST_DAYS - 1, -1):
        d = today - timedelta(days=age)
        if d.weekday() >= 5 or not s3_object_exists(client, bucket, trading_day_key(d)):
            continue  # weekend, holiday, or no proof B3 traded (accepted blind spot)
        missing = [
            feed.name for feed in (FeedType.RV, FeedType.DERIV)
            if not s3_object_exists(client, bucket, f"{feed.config.s3_prefix_ticks}year={d:%Y}/{d}.parquet")
        ]
        if missing:
            gaps.append((d, missing))
    return gaps


def main() -> None:
    _configure_logging()
    today = today_b3()

    if not archive_reachable():
        send_alert("b3-collector (Dell7K): tick gap check — archive unreachable.")
        sys.exit(1)
    try:
        gaps = find_tick_gaps(today)
    except Exception as exc:
        send_alert(f"b3-collector (Dell7K): tick gap check — archive check failed: {exc}")
        sys.exit(1)

    if not gaps:
        logger.info("No tick gaps between %s and %s.",
                    today - timedelta(days=OLDEST_DAYS), today - timedelta(days=NEWEST_DAYS))
        sys.exit(0)

    lines = []
    for d, feeds in gaps:
        left = (d + timedelta(days=B3_KEEPS) - today).days
        lines.append(f"{d} {'+'.join(feeds)} ({left} day{'s' if left != 1 else ''} left)")
    text = ("b3-collector (Dell7K): tick days still missing after a week of retries — "
            "B3 deletes them at 28 days:\n" + "\n".join(lines))
    logger.error(text)
    send_alert(text)
    sys.exit(1)


if __name__ == "__main__":
    main()
