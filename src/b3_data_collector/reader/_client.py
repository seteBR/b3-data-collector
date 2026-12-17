# src/b3_data_collector/reader/_client.py

"""
S3 fetch helpers for the reader subpackage.

Builds the exact same partition keys used at upload time by the BDI
uploader (``bdi/_uploader.py``) and the tick-by-tick partitioner
(``tick_by_tick/_partitioner.py``) — reusing those key-building functions
directly rather than re-deriving the partition scheme here, which would
duplicate it a third time.

Three ways of getting an object:

- whole object into memory (``fetch_*_bytes``), via
  ``common.download_bytes_from_s3``;
- whole object streamed to a local file (``fetch_*_file``), replacing the
  destination atomically and hashing the bytes as they are written;
- only the Parquet footer of a ticks file (``fetch_tick_by_tick_schema``),
  through two ranged GETs.

Only a missing object becomes ``FileNotFoundError``. Credential,
permission and network errors propagate unchanged, so a caller never
mistakes an access problem for a trading date with no data.

Every request is a plain ``GetObject`` on the current object, so reading
needs only ``s3:GetObject``; nothing here asks for a specific version
(which would also require ``s3:GetObjectVersion``).
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Final, TypeVar

import pyarrow as pa
import pyarrow.parquet as pq
from botocore.client import BaseClient
from botocore.exceptions import ClientError

from ..bdi._catalog import CATALOG_BY_NAME
from ..bdi._uploader import _build_s3_key
from ..bdi._yearly_archive import (
    MANIFEST_SCHEMA_VERSION,
    build_manifest_key,
    build_yearly_key,
)
from ..bdi._yearly_content import DI_OVER_YEARLY
from ..common import build_s3_client, download_bytes_from_s3
from ..config import settings
from ..tick_by_tick import FeedType
from ..tick_by_tick._partitioner import _build_s3_key_ticks
from ._errors import ManifestFormatError, S3ObjectChangedError
from ._models import DIOverHistoryManifest, FetchedFile

_MISSING_OBJECT_CODES : Final[frozenset[str]] = frozenset({"404", "NoSuchKey"})
_PRECONDITION_FAILED  : Final[str] = "PreconditionFailed"
_DOWNLOAD_CHUNK_BYTES : Final[int] = 1024 * 1024
_T = TypeVar("_T")

# A Parquet file ends with a 4-byte little-endian footer length followed by
# the 4-byte magic "PAR1".
_PARQUET_MAGIC         : Final[bytes] = b"PAR1"
_PARQUET_TRAILER_BYTES : Final[int] = 8


# --- S3 keys ---

def bdi_report_key(api_name: str, trade_date: date) -> str:
    """
    Return the S3 key of a BDI report CSV.

    Parameters
    ----------
    api_name : str
        BDI API name of the report. Must be a known catalog entry.
    trade_date : date
        Trading date.

    Returns
    -------
    str

    Raises
    ------
    KeyError
        If ``api_name`` is not a known report in the catalog.
    """
    try:
        report = CATALOG_BY_NAME[api_name]
    except KeyError:
        raise KeyError(
            f"Unknown BDI report '{api_name}'. See "
            "b3_data_collector.bdi._catalog.CATALOG for valid api_name values."
        ) from None
    return _build_s3_key(report.section, api_name, trade_date)


def tick_by_tick_key(feed: FeedType, trade_date: date) -> str:
    """
    Return the S3 key of a processed ticks Parquet.

    Parameters
    ----------
    feed : FeedType
        Feed selector.
    trade_date : date
        Trading date.

    Returns
    -------
    str
    """
    return _build_s3_key_ticks(feed.config.s3_prefix_ticks, trade_date)


# --- Whole object into memory ---

def fetch_bdi_report_bytes(api_name: str, trade_date: date) -> bytes:
    """
    Download a single BDI report CSV from S3.

    Parameters
    ----------
    api_name : str
        BDI API name of the report (e.g. ``"BTBLoanBalance"``). Must be
        a known entry in ``b3_data_collector.bdi._catalog.CATALOG``.
    trade_date : date
        Trading date to fetch.

    Returns
    -------
    bytes
        Raw CSV bytes, exactly as uploaded by the BDI pipeline.

    Raises
    ------
    KeyError
        If ``api_name`` is not a known report in the catalog.
    FileNotFoundError
        If no object exists in S3 for this report and date (not yet
        collected, or unavailable from B3 on that date).
    """
    key = bdi_report_key(api_name, trade_date)
    return download_bytes_from_s3(bucket=settings.AWS_S3_BUCKET_B3, key=key)


def fetch_tick_by_tick_bytes(feed: FeedType, trade_date: date) -> bytes:
    """
    Download a single processed ticks Parquet from S3.

    Parameters
    ----------
    feed : FeedType
        Feed selector (``FeedType.RV`` or ``FeedType.DERIV``).
    trade_date : date
        Trading date to fetch.

    Returns
    -------
    bytes
        Raw Parquet bytes, exactly as uploaded by the partitioner.

    Raises
    ------
    FileNotFoundError
        If no object exists in S3 for this feed and date.
    """
    key = tick_by_tick_key(feed, trade_date)
    return download_bytes_from_s3(bucket=settings.AWS_S3_BUCKET_B3, key=key)


# --- Whole object to a local file ---

def download_to_file(key: str, dest: Path) -> FetchedFile:
    """
    Stream an S3 object to ``dest``, replacing it atomically.

    The bytes go to a temporary file in ``dest``'s own directory and are
    moved over ``dest`` with ``os.replace`` only once complete, so ``dest``
    is never left half-written. The temporary file is kept on the same
    volume on purpose: on Windows the replace is only atomic within one
    volume. On any error the temporary file is removed and ``dest`` is
    left as it was.

    Parameters
    ----------
    key : str
        Object key in the B3 bucket.
    dest : Path
        Full path of the local file to write. Missing parent directories
        are created.

    Returns
    -------
    FetchedFile

    Raises
    ------
    FileNotFoundError
        If ``key`` does not exist in the bucket. Nothing is written.
    botocore.exceptions.ClientError
        For any other S3 error (credentials, permissions, ...).
    """
    response = _get_object(build_s3_client(), key)

    dest.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary_name = tempfile.mkstemp(
        dir=dest.parent, prefix=f".{dest.name}.", suffix=".part"
    )
    temporary_path = Path(temporary_name)
    digest = hashlib.sha256()
    size_bytes = 0

    try:
        with os.fdopen(handle, "wb") as file:
            for chunk in response["Body"].iter_chunks(_DOWNLOAD_CHUNK_BYTES):
                file.write(chunk)
                digest.update(chunk)
                size_bytes += len(chunk)
        os.replace(temporary_path, dest)
    except BaseException:
        temporary_path.unlink(missing_ok=True)
        raise

    return FetchedFile(
        path       = dest,
        s3_key     = key,
        sha256     = digest.hexdigest(),
        size_bytes = size_bytes,
        version_id = response.get("VersionId"),
    )


# --- Parquet footer only ---

def fetch_tick_by_tick_schema(feed: FeedType, trade_date: date) -> pa.Schema:
    """
    Read the schema of a ticks Parquet, footer metadata included.

    Uses two ranged GETs instead of downloading the file: the last
    8 bytes give the footer length, then the footer itself. The second
    GET is conditional on the ETag returned by the first (``IfMatch``),
    so both reads are guaranteed to come from the same object. With
    multipart uploads the ETag is not the file's MD5, but it still
    changes whenever the object is overwritten, which is all that
    matters here.

    Parameters
    ----------
    feed : FeedType
        Feed selector.
    trade_date : date
        Trading date.

    Returns
    -------
    pa.Schema
        Arrow schema with the file's key-value metadata.

    Raises
    ------
    FileNotFoundError
        If no object exists in S3 for this feed and date.
    ValueError
        If the object does not end like a Parquet file.
    S3ObjectChangedError
        If the object was overwritten between the two GETs. Not retried
        here; the caller may simply call again.
    botocore.exceptions.ClientError
        For any other S3 error.
    """
    key = tick_by_tick_key(feed, trade_date)
    client = build_s3_client()

    trailer_response = _get_object(client, key, Range=f"bytes=-{_PARQUET_TRAILER_BYTES}")
    trailer = trailer_response["Body"].read()
    if len(trailer) != _PARQUET_TRAILER_BYTES or not trailer.endswith(_PARQUET_MAGIC):
        raise ValueError(f"s3://{settings.AWS_S3_BUCKET_B3}/{key} is not a Parquet file.")

    footer_length = int.from_bytes(trailer[:4], "little")
    footer_range = f"bytes=-{footer_length + _PARQUET_TRAILER_BYTES}"

    try:
        tail = _get_object(
            client, key, Range=footer_range, IfMatch=trailer_response["ETag"]
        )["Body"].read()
    except ClientError as exc:
        if exc.response["Error"]["Code"] != _PRECONDITION_FAILED:
            raise
        raise S3ObjectChangedError(
            f"s3://{settings.AWS_S3_BUCKET_B3}/{key} changed while its footer was "
            "being read; read it again."
        ) from exc

    # The leading magic turns the tail into a minimal well-formed Parquet
    # buffer; pyarrow reads only the footer and never seeks into the
    # missing column data.
    return pq.read_schema(io.BytesIO(_PARQUET_MAGIC + tail))


# --- DIover history (one file per calendar year) ---

def di_over_history_key(year: int) -> str:
    """
    Return the S3 key of a yearly DIover CSV.

    Parameters
    ----------
    year : int
        Calendar year.

    Returns
    -------
    str
        ``b3/bdi/yearly/renda_fixa/DIover/DIover-{YYYY}.csv``, built by the
        collector's own key function.
    """
    return build_yearly_key(DI_OVER_YEARLY, year)


def fetch_di_over_history_bytes(year: int) -> bytes:
    """
    Download one yearly DIover CSV from S3.

    Parameters
    ----------
    year : int
        Calendar year.

    Returns
    -------
    bytes
        Raw CSV bytes, exactly as archived.

    Raises
    ------
    FileNotFoundError
        If the year is not archived.
    """
    return download_bytes_from_s3(bucket=settings.AWS_S3_BUCKET_B3, key=di_over_history_key(year))


def fetch_di_over_history_manifest(year: int) -> DIOverHistoryManifest:
    """
    Download and read the manifest of one yearly DIover CSV.

    Parameters
    ----------
    year : int
        Calendar year.

    Returns
    -------
    DIOverHistoryManifest

    Raises
    ------
    FileNotFoundError
        If the year has no manifest in S3.
    ManifestFormatError
        If the manifest is of another version, report or year, or lacks a
        field.
    """
    key = build_manifest_key(DI_OVER_YEARLY, year)
    raw = download_bytes_from_s3(bucket=settings.AWS_S3_BUCKET_B3, key=key)
    return parse_di_over_history_manifest(raw, year)


def parse_di_over_history_manifest(raw: bytes, year: int) -> DIOverHistoryManifest:
    """
    Read the JSON of a yearly DIover manifest into its typed form.

    Parameters
    ----------
    raw : bytes
        Manifest bytes, as written by the collector.
    year : int
        Year the caller asked for; the manifest must be of that year.

    Returns
    -------
    DIOverHistoryManifest

    Raises
    ------
    ManifestFormatError
        If the JSON is invalid, of another ``manifest_version``, report or
        year, or a field is missing or of the wrong type.
    """
    try:
        document = json.loads(raw)
        version = document["manifest_version"]
        if version != MANIFEST_SCHEMA_VERSION:
            raise ManifestFormatError(
                f"manifest_version {version!r} not supported (expected "
                f"{MANIFEST_SCHEMA_VERSION}); update b3-data-collector"
            )
        if (document["report"], document["year"]) != (DI_OVER_YEARLY.api_name, year):
            raise ManifestFormatError(
                f"manifest is of {document['report']} {document['year']}, "
                f"expected {DI_OVER_YEARLY.api_name} {year}"
            )
        file, content = document["file"], document["content"]
        manifest = DIOverHistoryManifest(
            year          = year,
            s3_key        = _typed(file["key"], str),
            source_url    = _typed(document["source"]["url"], str),
            downloaded_at = datetime.fromisoformat(
                _typed(document["downloaded_at"], str).replace("Z", "+00:00")
            ),
            sha256        = _typed(file["sha256"], str),
            size_bytes    = _typed(file["size_bytes"], int),
            version_id    = file["version_id"] and _typed(file["version_id"], str),
            layout        = _typed(file["layout"], str),
            rows          = _typed(content["rows"], int),
            first_date    = date.fromisoformat(_typed(content["first_date"], str)),
            last_date     = date.fromisoformat(_typed(content["last_date"], str)),
            year_closed   = _typed(content["year_closed"], bool),
        )
    except ManifestFormatError:
        raise
    except (ValueError, KeyError, TypeError) as exc:
        raise ManifestFormatError(f"invalid manifest for DIover {year}: {exc!r}") from exc
    return manifest


# --- Helpers ---

def _typed(value: object, expected: type[_T]) -> _T:
    # bool is an int subclass; a count must not be accepted as True/False or vice versa.
    if not isinstance(value, expected) or (expected is int and isinstance(value, bool)):
        raise TypeError(f"expected {expected.__name__}, got {value!r}")
    return value


def _get_object(client: BaseClient, key: str, **options: str) -> dict:
    bucket = settings.AWS_S3_BUCKET_B3
    try:
        return client.get_object(Bucket=bucket, Key=key, **options)
    except ClientError as exc:
        if exc.response["Error"]["Code"] in _MISSING_OBJECT_CODES:
            raise FileNotFoundError(f"S3 object not found: s3://{bucket}/{key}") from exc
        raise
