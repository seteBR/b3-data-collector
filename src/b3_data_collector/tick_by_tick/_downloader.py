# src\b3_data_collector\tick_by_tick\_downloader.py

"""
B3 raw tick-data downloader — Stage 1.

Responsible for:
    1. Fetching the daily ZIP from the B3 distribution endpoint for the
       requested feed type and persisting it to the feed-specific local
       downloads directory.
    2. Uploading the ZIP to S3 as an immutable historical archive
       (only when ``upload_to_s3=True``).

Does not parse, transform, or validate the ZIP contents — that
responsibility belongs to the extraction stage (_extractor.py).

Feed-specific configuration (URL, filename template, S3 prefix, local
directory key) is resolved entirely through ``FeedType.config`` —
this module contains no hardcoded per-feed constants.
"""

from __future__ import annotations

import logging
import re
from datetime import date
from pathlib import Path
from typing import Final

import requests

from ..common import StageStatus, upload_file_to_s3
from ..config import settings
from ..paths import PATHS_B3
from ._feed import FeedConfig, FeedType

logger = logging.getLogger(__name__)

# B3's one answer, e.g. "attachment; size=39141132; filename=22-12-2026_NEGOCIOSAVISTA_RV.zip".
# Anything else (extra parameters, quoting, another order) is not trusted.
_B3_DISPOSITION: Final = re.compile(
    r"\s*attachment\s*;\s*size\s*=\s*([1-9][0-9]{0,15})\s*;\s*filename\s*=\s*([^\s;\"*]+)\s*",
    re.IGNORECASE,
)

# --- Module constants ---

_VALID_CONTENT_TYPES : Final[tuple[str, ...]] = ("zip", "octet-stream")
_CHUNK_SIZE          : Final[int]             = 8_192


# --- Internal helpers ---

def _build_s3_key_zip(cfg: FeedConfig, trade_date: date) -> str:
    """
    Build the S3 key of the archived daily ZIP.

    Parameters
    ----------
    cfg : FeedConfig
        Feed configuration, from ``FeedType.config``.
    trade_date : date
        Trading date the ZIP refers to.

    Returns
    -------
    str
        Full S3 key, e.g. ``"b3/bdi/tick_by_tick_rv/20260626_NEGOCIOSAVISTA.zip"``.
    """
    return cfg.s3_prefix + cfg.zip_name_template.format(date=trade_date)


# --- Public API ---

def b3_remote_size(trade_date: date, feed: FeedType, timeout: int = 30) -> int | None:
    """
    Size in bytes of the ZIP B3 serves today for ``trade_date``, from a HEAD request.

    B3 answers with ``content-disposition: attachment; size=N; filename=...``.
    The size is only trusted when the response is a 200 (redirects are not
    followed), it has exactly one positive integer ``size=``, and its
    ``filename=`` is the one B3 uses for that date and feed
    (``DD-MM-YYYY_NEGOCIOSAVISTA_RV.zip`` / ``..._DRV.zip``, which differs
    from our archive name for RV).

    Parameters
    ----------
    trade_date : date
        Trading date.
    feed : FeedType
        Feed selector.
    timeout : int, optional
        Request timeout in seconds. Default is 30.

    Returns
    -------
    int | None
        The size, or ``None`` when B3's answer can't be trusted ("unknown").
    """
    cfg = feed.config
    url = cfg.url_template.format(date=f"{trade_date:%Y-%m-%d}")
    expected_name = cfg.txt_prefix_template.format(date=trade_date) + ".zip"
    try:
        response = requests.head(url, timeout=timeout, allow_redirects=False)
    except requests.RequestException as exc:
        logger.info("[%s] HEAD %s unknown: %s", cfg.label, trade_date, exc)
        return None
    if response.status_code != 200:
        logger.info("[%s] HEAD %s unknown: HTTP %s", cfg.label, trade_date, response.status_code)
        return None
    match = _B3_DISPOSITION.fullmatch(response.headers.get("content-disposition", ""))
    if match is None or match.group(2) != expected_name:
        logger.info(
            "[%s] HEAD %s unknown: content-disposition %r",
            cfg.label, trade_date, response.headers.get("content-disposition"),
        )
        return None
    return int(match.group(1))


def download_zip(
    trade_date   : date,
    feed         : FeedType,
    upload_to_s3 : bool = True,
    timeout      : int  = 30,
) -> tuple[Path | None, StageStatus, StageStatus]:
    """
    Download the daily B3 ZIP for a given trading date and feed type.

    If the file already exists locally it is not re-downloaded. The S3
    upload is attempted only when ``upload_to_s3=True`` and the file is
    present (whether freshly downloaded or already cached).

    Parameters
    ----------
    trade_date : date
        Trading day to download.
    feed : FeedType
        Feed selector (``FeedType.RV`` or ``FeedType.DERIV``).
    upload_to_s3 : bool, optional
        If ``True``, upload the ZIP to S3 after a successful download.
        Default is ``True``.
    timeout : int, optional
        HTTP request timeout in seconds. Default is ``30``.

    Returns
    -------
    tuple[Path | None, StageStatus, StageStatus]
        ``(local_path, download_status, s3_status)``

        - ``local_path`` is ``None`` when the file is unavailable on B3.
        - ``s3_status`` is ``StageStatus.SKIPPED`` when ``upload_to_s3``
          is ``False`` or when the download itself did not succeed.
    """
    cfg       = feed.config
    url       = cfg.url_template.format(date=f"{trade_date:%Y-%m-%d}")
    filename  = cfg.zip_name_template.format(date=trade_date)
    save_path = PATHS_B3[cfg.paths_key_downloads] / filename

    s3_status = StageStatus.SKIPPED

    # --- Already on disk ---
    if save_path.exists():
        logger.info("[%s] Already downloaded: %s", cfg.label, save_path.name)
        if upload_to_s3:
            s3_status = upload_file_to_s3(
                local_path = save_path,
                bucket     = settings.AWS_S3_BUCKET_B3,
                key        = _build_s3_key_zip(cfg, trade_date),
            )
        return save_path, StageStatus.SKIPPED, s3_status

    # --- HTTP download ---
    logger.info("[%s] Downloading B3 trades for %s", cfg.label, trade_date)

    try:
        with requests.get(url, stream=True, timeout=timeout) as response:
            if response.status_code == 404:
                logger.warning(
                    "[%s] No file available for %s (holiday or weekend).",
                    cfg.label, trade_date,
                )
                return None, StageStatus.UNAVAILABLE, StageStatus.SKIPPED

            response.raise_for_status()

            content_type = response.headers.get("Content-Type", "").lower()
            if not any(valid in content_type for valid in _VALID_CONTENT_TYPES):
                raise ValueError(
                    f"[{cfg.label}] Unexpected Content-Type '{content_type}' "
                    f"for {trade_date}. Expected ZIP or octet-stream."
                )

            save_path.parent.mkdir(parents=True, exist_ok=True)

            # Write to a side file and rename only when complete: a download
            # cut off halfway must never look like a cached ZIP to a later run.
            part_path = save_path.with_name(save_path.name + ".part")
            try:
                with part_path.open("wb") as file_handle:
                    for chunk in response.iter_content(chunk_size=_CHUNK_SIZE):
                        if chunk:
                            file_handle.write(chunk)
                part_path.replace(save_path)
            finally:
                part_path.unlink(missing_ok=True)

    except requests.RequestException as exc:
        logger.error(
            "[%s] Network error downloading ZIP for %s: %s", cfg.label, trade_date, exc
        )
        return None, StageStatus.FAILED, StageStatus.SKIPPED

    except ValueError as exc:
        logger.error("%s", exc)
        return None, StageStatus.FAILED, StageStatus.SKIPPED

    logger.info("[%s] Download complete: %s", cfg.label, save_path.name)

    # --- S3 upload ---
    if upload_to_s3:
        s3_status = upload_file_to_s3(
            local_path = save_path,
            bucket     = settings.AWS_S3_BUCKET_B3,
            key        = _build_s3_key_zip(cfg, trade_date),
        )

    return save_path, StageStatus.SUCCESS, s3_status