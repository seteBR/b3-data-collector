# scripts/s3_inventory.py

"""
Inventory of what is archived in S3, per BDI report and per tick feed.

For every report in the BDI catalog and for both tick-by-tick feeds (raw
ZIP archive and processed ticks Parquet), lists the S3 prefix and reports
the first and last archived date, the number of files, the business days
missing between those two dates, and the total size. Only object listings
are used; no file is downloaded.

Every catalog report gets a row, including those with no file at all: a
report that never downloads is exactly what this inventory is meant to
expose.

Missing days are counted against Monday-Friday only, as in
``common.business_days_in_range``. B3 holidays therefore show up as
missing; ``--list-missing`` prints the dates so they can be told apart
from real gaps.

Usage
-----
    python scripts/s3_inventory.py
    python scripts/s3_inventory.py --csv data/s3_inventory.csv
    python scripts/s3_inventory.py --list-missing OpenPositionsEquities

Not part of the installable package — an operational developer tool.
"""

from __future__ import annotations

import argparse
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Final

import pandas as pd
from botocore.client import BaseClient

from b3_data_collector.bdi._catalog import CATALOG
from b3_data_collector.bdi._uploader import _S3_KEY_PREFIX
from b3_data_collector.common import build_s3_client, business_days_in_range
from b3_data_collector.config import settings
from b3_data_collector.tick_by_tick import FeedType
from b3_data_collector.tick_by_tick._retention import (
    _parse_trade_date,
    _template_to_strptime,
)

TICK_SECTION: Final[str] = "tick_by_tick"
BDI_NAME_FORMAT: Final[str] = "%Y-%m-%d.csv"
TICKS_NAME_FORMAT: Final[str] = "%Y-%m-%d.parquet"
BYTES_PER_MB: Final[int] = 1024 * 1024


# --- Data model ---

@dataclass(frozen=True)
class InventorySource:
    """
    One S3 prefix to inventory.

    Parameters
    ----------
    section : str
        Catalog section (e.g. ``"derivativos"``) or ``"tick_by_tick"``.
    name : str
        Report ``api_name``, or ``"<feed>_zip"`` / ``"<feed>_ticks"``.
    prefix : str
        S3 prefix holding the source's files.
    name_format : str
        ``strptime`` format every file name must match exactly.
    """

    section     : str
    name        : str
    prefix      : str
    name_format : str


@dataclass(frozen=True)
class InventoryRow:
    """
    What is archived in S3 for one source.

    Parameters
    ----------
    section : str
        Same as ``InventorySource.section``.
    name : str
        Same as ``InventorySource.name``.
    dates : tuple[date, ...]
        Archived trading dates, sorted and unique.
    total_bytes : int
        Total size of the recognized files.
    ignored_keys : int
        Keys under the prefix whose name does not match ``name_format``.
    """

    section      : str
    name         : str
    dates        : tuple[date, ...]
    total_bytes  : int
    ignored_keys : int

    @property
    def first_date(self) -> date | None:
        """Earliest archived date, or ``None`` if nothing is archived."""
        return self.dates[0] if self.dates else None

    @property
    def last_date(self) -> date | None:
        """Latest archived date, or ``None`` if nothing is archived."""
        return self.dates[-1] if self.dates else None

    @property
    def missing_dates(self) -> tuple[date, ...]:
        """Weekdays between the first and last date that have no file."""
        if not self.dates:
            return ()
        present = set(self.dates)
        return tuple(
            day
            for day in business_days_in_range(self.dates[0], self.dates[-1])
            if day not in present
        )


# --- Inventory ---

def build_sources() -> list[InventorySource]:
    """
    Return every S3 prefix to inventory, in catalog order, ticks last.

    Returns
    -------
    list[InventorySource]
    """
    sources = [
        InventorySource(
            section     = report.section,
            name        = report.api_name,
            prefix      = f"{_S3_KEY_PREFIX}{report.section}/{report.api_name}/",
            name_format = BDI_NAME_FORMAT,
        )
        for report in CATALOG
    ]
    for feed in FeedType:
        cfg = feed.config
        feed_name = feed.name.lower()
        sources.append(InventorySource(
            section     = TICK_SECTION,
            name        = f"{feed_name}_zip",
            prefix      = cfg.s3_prefix,
            name_format = _template_to_strptime(cfg.zip_name_template),
        ))
        sources.append(InventorySource(
            section     = TICK_SECTION,
            name        = f"{feed_name}_ticks",
            prefix      = cfg.s3_prefix_ticks,
            name_format = TICKS_NAME_FORMAT,
        ))
    return sources


def _list_objects(client: BaseClient, bucket: str, prefix: str) -> Iterator[tuple[str, int]]:
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
        for item in page.get("Contents", []):
            yield item["Key"], item["Size"]


def inventory_source(client: BaseClient, bucket: str, source: InventorySource) -> InventoryRow:
    """
    List one source's prefix and summarize what is archived there.

    Parameters
    ----------
    client : BaseClient
        S3 client.
    bucket : str
        Bucket holding the B3 data.
    source : InventorySource
        Prefix to inventory.

    Returns
    -------
    InventoryRow
    """
    dates: set[date] = set()
    total_bytes = 0
    ignored_keys = 0

    for key, size in _list_objects(client, bucket, source.prefix):
        trade_date = _parse_trade_date(key.rsplit("/", 1)[-1], source.name_format)
        if trade_date is None:
            ignored_keys += 1
            continue
        dates.add(trade_date)
        total_bytes += size

    return InventoryRow(
        section      = source.section,
        name         = source.name,
        dates        = tuple(sorted(dates)),
        total_bytes  = total_bytes,
        ignored_keys = ignored_keys,
    )


def build_inventory(
    client  : BaseClient,
    bucket  : str,
    sources : list[InventorySource],
) -> list[InventoryRow]:
    """
    Inventory every source, keeping the order of ``sources``.

    Parameters
    ----------
    client : BaseClient
        S3 client.
    bucket : str
        Bucket holding the B3 data.
    sources : list[InventorySource]
        Prefixes to inventory, as returned by ``build_sources``.

    Returns
    -------
    list[InventoryRow]
    """
    return [inventory_source(client, bucket, source) for source in sources]


def inventory_to_frame(rows: list[InventoryRow]) -> pd.DataFrame:
    """
    Turn inventory rows into a table, one row per source.

    Parameters
    ----------
    rows : list[InventoryRow]

    Returns
    -------
    pd.DataFrame
        Columns ``section``, ``name``, ``first_date``, ``last_date``,
        ``files``, ``missing_business_days``, ``total_mb`` and
        ``ignored_keys``. Dates are ``None`` for sources with no file.
    """
    return pd.DataFrame(
        {
            "section"               : row.section,
            "name"                  : row.name,
            "first_date"            : row.first_date,
            "last_date"             : row.last_date,
            "files"                 : len(row.dates),
            "missing_business_days" : len(row.missing_dates),
            "total_mb"              : round(row.total_bytes / BYTES_PER_MB, 2),
            "ignored_keys"          : row.ignored_keys,
        }
        for row in rows
    )


# --- CLI ---

def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Inventory BDI reports and tick-by-tick files archived in S3.",
    )
    parser.add_argument(
        "--csv",
        type=Path,
        help="Also write the inventory table to this CSV path.",
    )
    parser.add_argument(
        "--list-missing",
        metavar="NAME",
        help="Print the missing weekdays of one source (api_name or e.g. 'deriv_ticks').",
    )
    return parser.parse_args()


def main() -> None:
    """Run the inventory and print it; see the module docstring for usage."""
    args = _parse_args()

    bucket = settings.AWS_S3_BUCKET_B3
    if not bucket and not settings.B3_STORAGE_DIR:
        raise SystemExit("AWS_S3_BUCKET_B3 is not set (environment or .env).")

    sources = build_sources()
    if args.list_missing is not None:
        sources = [source for source in sources if source.name == args.list_missing]
        if not sources:
            raise SystemExit(f"Unknown source '{args.list_missing}'.")

    rows = build_inventory(build_s3_client(), bucket, sources)
    table = inventory_to_frame(rows)

    with pd.option_context("display.max_rows", None, "display.width", 200):
        print(table.to_string(index=False))

    if args.csv is not None:
        args.csv.parent.mkdir(parents=True, exist_ok=True)
        table.to_csv(args.csv, index=False)
        print(f"\nWritten to {args.csv}")

    if args.list_missing is not None:
        missing = rows[0].missing_dates
        print(f"\nMissing weekdays for {args.list_missing}: {len(missing)}")
        for day in missing:
            print(f"  {day:%Y-%m-%d} ({day:%a})")


if __name__ == "__main__":
    main()
