# b3_data_collector/tick_by_tick/run_daily.py

"""
Daily scheduled entrypoint for the B3 tick-data ingestion pipeline.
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

from b3_data_collector.common import archive_reachable, today_b3
from b3_data_collector.paths import LOGS_DIR
from b3_data_collector.tick_by_tick._feed import FeedType
from b3_data_collector.tick_by_tick._models import PipelineResult, StageStatus
from b3_data_collector.tick_by_tick._retention import prune_local_files
from b3_data_collector.tick_by_tick.pipeline import run_pipeline
from b3_data_collector.tick_by_tick.recheck import RecheckResult, run_recheck

# --- Configuration ---

UPLOAD_TO_S3         : Final[bool] = True
OVERWRITE            : Final[bool] = False
LOCAL_RETENTION_DAYS : Final[int]  = 28  # ~4 weeks: time to retry failed uploads locally
# B3 serves exactly 28 days back (then 200 with an empty body = failure);
# 21 leaves a week of margin. Archived dates are skipped.
LOOKBACK_DAYS        : Final[int]  = 21


def _real_failures(result: PipelineResult) -> int:
    """Failed dates, not counting B3 404s (holidays): those are not errors here."""
    return sum(1 for r in result.failed_dates if r.download is not StageStatus.UNAVAILABLE)


# --- Logging setup ---

def _configure_logging() -> None:
    log_file  = LOGS_DIR / "b3_pipeline.log"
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


# --- Entrypoint ---

def main() -> None:
    _configure_logging()

    logger = logging.getLogger(__name__)
    logger.info("=" * 60)
    logger.info("b3-data-collector — Tick-by-Tick Daily Pipeline starting")
    logger.info("=" * 60)

    # Every weekday of the look-back window, so a missed day is filled in by
    # a later run (already-archived dates are skipped). With the archive
    # down, only yesterday: each archive call can take minutes on a dead
    # NFS mount, and the local copy waits for a later run to upload it.
    today     = today_b3()
    yesterday = today - timedelta(days=1)
    reachable = archive_reachable()
    if reachable:
        dates = (today - timedelta(days=LOOKBACK_DAYS), yesterday)
        logger.info("Target dates: %s → %s", *dates)
    else:
        dates = yesterday
        logger.warning("Archive unreachable — target date %s only", dates)

    # --- RV feed ---
    logger.info("--- Feed: %s ---", FeedType.RV.config.label)
    result_rv = run_pipeline(
        dates        = dates,
        feed         = FeedType.RV,
        upload_to_s3 = UPLOAD_TO_S3,
        overwrite    = OVERWRITE,
    )

    # --- DERIV feed ---
    logger.info("--- Feed: %s ---", FeedType.DERIV.config.label)
    result_deriv = run_pipeline(
        dates        = dates,
        feed         = FeedType.DERIV,
        upload_to_s3 = UPLOAD_TO_S3,
        overwrite    = OVERWRITE,
    )

    # Re-check archived days against B3's current file (B3 republishes fuller
    # files later); only when the archive answers. See tick_by_tick/recheck.py.
    recheck = run_recheck(today) if reachable else RecheckResult()

    # Runs before the exit code is decided but never changes it: retention
    # is housekeeping, and upload failures are already reported above.
    for feed in FeedType:
        prune_local_files(feed, retention_days=LOCAL_RETENTION_DAYS)

    # Both summaries are already logged inside run_pipeline() (via
    # PipelineResult.summary). Exit non-zero if any feed had failures —
    # lets the scheduler flag failed runs at the OS level.
    failed_rv, failed_deriv = _real_failures(result_rv), _real_failures(result_deriv)
    failed_recheck = recheck.exit_failures()
    if failed_rv or failed_deriv or failed_recheck:
        logger.error(
            "Pipeline completed with failures — RV: %d  DERIV: %d  recheck: %d",
            failed_rv, failed_deriv, failed_recheck,
        )
        sys.exit(1)

    logger.info("Pipeline completed successfully.")
    sys.exit(0)


if __name__ == "__main__":
    main()