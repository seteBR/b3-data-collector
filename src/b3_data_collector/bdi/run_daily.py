# b3_data_collector/bdi/run_daily.py

"""
Daily scheduled entrypoint for the BDI reports ingestion pipeline.
...
"""

from __future__ import annotations

import logging
import logging.handlers
import sys
from datetime import timedelta
from pathlib import Path
from typing import Final

_SRC_DIR: Final[Path] = Path(__file__).resolve().parents[2]
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from b3_data_collector.bdi.pipeline import run_bdi_pipeline
from b3_data_collector.common import archive_reachable, today_b3
from b3_data_collector.paths import LOGS_DIR

LOOKBACK_DAYS: Final[int] = 21  # same window as the ticks runner; archived reports are skipped


def _configure_logging() -> None:
    log_file  = LOGS_DIR / "b3_bdi_pipeline.log"
    formatter = logging.Formatter(
        fmt     = "%(asctime)s  %(levelname)-8s  %(name)s — %(message)s",
        datefmt = "%Y-%m-%d %H:%M:%S",
    )
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)

    file_handler = logging.handlers.RotatingFileHandler(
        filename    = log_file,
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

    logger.info("=" * 60)
    logger.info("b3-data-collector — BDI Reports Pipeline starting")
    logger.info("=" * 60)

    # Every weekday of the look-back window, so a missed day or report is
    # filled in by a later run (archived reports are skipped).
    # BDI keeps no local copy, so with the archive down every fetch would be
    # thrown away (and each archive call can take minutes on a dead NFS mount).
    if not archive_reachable():
        logger.error("Archive unreachable — nothing fetched; a later run fills the gap.")
        sys.exit(1)

    today = today_b3()
    dates = (today - timedelta(days=LOOKBACK_DAYS), today - timedelta(days=1))
    logger.info("Target dates: %s → %s", *dates)

    result = run_bdi_pipeline(dates=dates)

    if result.failed > 0:
        logger.error("Pipeline completed with %d failure(s).", result.failed)
        sys.exit(1)

    logger.info("Pipeline completed successfully.")
    sys.exit(0)


if __name__ == "__main__":
    main()