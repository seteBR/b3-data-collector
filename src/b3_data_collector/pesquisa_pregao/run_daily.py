# b3_data_collector/pesquisa_pregao/run_daily.py

"""
Daily entrypoint for the "pesquisa por pregão" files: ``--type PR`` (BVBG-086
price report) or ``--type TS`` (reference rates).

Default: every weekday from ``today - 21 days`` to yesterday (archived days are
skipped). One-time backfill: ``--since YYYY-MM-DD``. Exit 1 if any date FAILED;
re-run the same range to retry.
"""

from __future__ import annotations

import argparse
import logging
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
from b3_data_collector.pesquisa_pregao._client import FILE_TYPES
from b3_data_collector.pesquisa_pregao.pipeline import run_files

LOOKBACK_DAYS: Final[int] = 21  # same window as the other runners


def _configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s")


def main() -> None:
    _configure_logging()
    logger = logging.getLogger(__name__)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--type", required=True, choices=sorted(FILE_TYPES))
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
    logger.info("%s: %d weekdays, %s → %s", args.type, len(dates), dates[0], dates[-1])

    result = run_files(args.type, dates)

    if result.failed_dates:
        logger.error("%s failed dates (re-run the same range to retry): %s",
                     args.type, ", ".join(str(d) for d in result.failed_dates))
        sys.exit(1)
    logger.info("Completed successfully.")
    sys.exit(0)


if __name__ == "__main__":
    main()
