# b3_data_collector/trade_information/run_daily.py

"""
Daily scheduled entrypoint for TradeInformationConsolidated.

Default: every weekday from ``today - 21 days`` to yesterday (archived days
are skipped). One-time backfill: ``--since YYYY-MM-DD`` (B3 serves ~360
sessions back). Exit code 1 if any date FAILED, which also flags a
backfill that needs re-running over the same range.
"""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import sys
from datetime import timedelta
from pathlib import Path
from typing import Final

_SRC_DIR: Final[Path] = Path(__file__).resolve().parents[2]
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from b3_data_collector.common import (
    archive_reachable,
    parse_date,
    resolve_dates,
    today_b3,
)
from b3_data_collector.paths import LOGS_DIR
from b3_data_collector.trade_information.pipeline import run_trade_information

LOOKBACK_DAYS: Final[int] = 21  # same window as the ticks and BDI runners


def _configure_logging() -> None:
    formatter = logging.Formatter(
        fmt     = "%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
        datefmt = "%Y-%m-%d %H:%M:%S",
    )
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    file_handler = logging.handlers.RotatingFileHandler(
        filename    = LOGS_DIR / "b3_trade_information.log",
        maxBytes    = 10 * 1024 * 1024,
        backupCount = 30,
        encoding    = "utf-8",
    )
    file_handler.setFormatter(formatter)
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    root_logger.addHandler(stream_handler)
    root_logger.addHandler(file_handler)


def main() -> None:
    _configure_logging()
    logger = logging.getLogger(__name__)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", help="backfill from this date (YYYY-MM-DD) instead of the 21-day window")
    args = parser.parse_args(sys.argv[1:])

    if not archive_reachable():
        logger.error("Archive unreachable — nothing fetched; a later run fills the gap.")
        sys.exit(1)

    today = today_b3()
    start = parse_date(args.since) if args.since else today - timedelta(days=LOOKBACK_DAYS)
    dates = resolve_dates((start, today - timedelta(days=1)))
    if not dates:
        logger.warning("No weekdays between %s and yesterday — nothing to do.", start)
        sys.exit(0)
    logger.info("TradeInformationConsolidated: %d weekdays, %s → %s", len(dates), dates[0], dates[-1])

    result = run_trade_information(dates)

    if result.failed_dates:
        logger.error("Failed dates (re-run the same range to retry): %s",
                     ", ".join(str(d) for d in result.failed_dates))
        sys.exit(1)
    logger.info("Completed successfully.")
    sys.exit(0)


if __name__ == "__main__":
    main()
