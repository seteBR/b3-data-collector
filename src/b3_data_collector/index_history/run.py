# b3_data_collector/index_history/run.py

"""
Daily entrypoint for index history. Without flags: snapshot the provisional
years and finalize the previous year from Feb 1. ``--since-year YYYY``: also
backfill every missing final year back to YYYY (once, at install). Exit 1 if
anything FAILED; re-run to retry.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Final

_SRC_DIR: Final[Path] = Path(__file__).resolve().parents[2]
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from b3_data_collector.common import archive_reachable, today_b3
from b3_data_collector.index_history.pipeline import run_index_history


def _configure_logging() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout,
                        format="%(asctime)s  %(levelname)-8s  %(name)s — %(message)s")


def main() -> None:
    _configure_logging()
    logger = logging.getLogger(__name__)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since-year", type=int, help="also backfill final years back to this year")
    args = parser.parse_args(sys.argv[1:])

    if not archive_reachable():
        logger.error("Archive unreachable — nothing fetched; a later run fills the gap.")
        sys.exit(1)

    result = run_index_history(today_b3(), since_year=args.since_year)

    if result.failed:
        logger.error("Failed (re-run to retry): %s", ", ".join(f"{i} {label}" for i, label in result.failed))
        sys.exit(1)
    logger.info("Completed successfully.")
    sys.exit(0)


if __name__ == "__main__":
    main()
