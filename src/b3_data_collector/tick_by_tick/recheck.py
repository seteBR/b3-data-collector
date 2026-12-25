# src/b3_data_collector/tick_by_tick/recheck.py

"""
Re-check archived tick days against B3's current file.

B3 sometimes republishes a day's tick ZIP, with more rows, after we archived
it. This module compares each archived day with B3's file, replaces the
archived ZIP + ticks pair when B3's file is fuller, never loses rows, and
finishes any interrupted replacement on a later run.

Archive layout it owns, beside ``b3/``:

- ``superseded/<YYYYMMDDTHHMMSS>/<original key>``: kept copies of replaced pairs.
- ``recheck/pending/<feed>/<YYYY-MM-DD>/``: ``candidate.zip``,
  ``candidate.parquet`` and ``intent.json`` of a replacement in progress;
  ``intent.json`` is written last and means "validated, ready to publish".
- ``recheck/verified/<feed>/<YYYY-MM-DD>.json``: the verified state of a pair.

See ``docs/superpowers/specs/2026-12-24-tick-republish-recheck-design.md``
and ``docs/tick_recheck_runbook.md``. One systemd unit writes these keys;
there is no locking.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import re
import shutil
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Final

import pyarrow.parquet as pq

from .. import common
from ..paths import DATA_DIR, PATHS_B3
from ._contract import TicksProvenance
from ._downloader import _build_s3_key_zip, b3_remote_size
from ._extractor import _find_txt_name
from ._feed import FeedType
from ._models import StageStatus
from ._partitioner import _build_s3_key_ticks

logger = logging.getLogger(__name__)

RECHECK_WORK: Final[Path] = DATA_DIR / "recheck_work"
# B3 serves 28 calendar days back; 27 keeps a day of margin. Weekdays only, ending yesterday.
RECHECK_DAYS: Final[int]  = 27
PENDING_ROOT: Final[str]  = "recheck/pending/"
VERIFIED_ROOT: Final[str] = "recheck/verified/"
_CHUNK: Final[int] = 1024 * 1024
_SHA: Final = re.compile(r"[0-9a-f]{64}")


class RecheckError(Exception):
    """A date can't be checked or replaced safely; the date counts as failed."""


# --- Keys ---

def zip_key(feed: FeedType, trade_date: date) -> str:
    return _build_s3_key_zip(feed.config, trade_date)


def ticks_key(feed: FeedType, trade_date: date) -> str:
    return _build_s3_key_ticks(feed.config.s3_prefix_ticks, trade_date)


def pending_prefix(feed: FeedType, trade_date: date) -> str:
    return f"{PENDING_ROOT}{feed.name.lower()}/{trade_date}/"


def verified_key(feed: FeedType, trade_date: date) -> str:
    return f"{VERIFIED_ROOT}{feed.name.lower()}/{trade_date}.json"


def superseded_key(ts: str, key: str) -> str:
    return f"superseded/{ts}/{key}"


# --- Object primitives ---

def _is_missing(exc: Exception) -> bool:
    code = getattr(exc, "response", {}).get("Error", {}).get("Code")
    return code in ("404", "NoSuchKey", "NotFound")


def _ok_response(response: Any) -> bool:
    """A put/delete response counts as success unless it reports a non-2xx status."""
    if not isinstance(response, dict):
        return False
    status = response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return status is None or 200 <= int(status) < 300


def object_sha256(client: Any, bucket: str, key: str) -> str:
    """SHA-256 of an archived object, streamed in 1 MiB chunks."""
    body = client.get_object(Bucket=bucket, Key=key)["Body"]
    digest = hashlib.sha256()
    for chunk in iter(lambda: body.read(_CHUNK), b""):
        digest.update(chunk)
    return digest.hexdigest()


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(_CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def object_stat(client: Any, bucket: str, key: str) -> tuple[int, str] | None:
    """``(ContentLength, LastModified ISO string)`` of an object, ``None`` if absent."""
    try:
        head = client.head_object(Bucket=bucket, Key=key)
    except Exception as exc:  # botocore ClientError, from either backend
        if _is_missing(exc):
            return None
        raise
    return int(head["ContentLength"]), head["LastModified"].isoformat()


def put_verified(
    client: Any, bucket: str, key: str, local: Path, *, must_not_exist: bool, sha: str
) -> str:
    """
    Write a local file to ``key`` only if it still has the validated ``sha``,
    and prove the write by re-hashing the object against that same ``sha``.

    Raises
    ------
    RecheckError
        If ``must_not_exist`` and the key exists, if the local file no longer
        has ``sha``, if the write raises or reports a failure, or if the object
        read back differs.
    """
    if must_not_exist and object_stat(client, bucket, key) is not None:
        raise RecheckError(f"Refusing to overwrite existing {key}")
    expected = sha
    if file_sha256(local) != expected:
        raise RecheckError(f"{local}: changed since it was checked; {key} not written")
    try:
        response = client.upload_file(Filename=str(local), Bucket=bucket, Key=key)
    except Exception as exc:
        raise RecheckError(f"Write of {key} failed: {exc}") from exc
    if response is not None:
        raise RecheckError(f"Write of {key} reported a failure: {response!r}")
    actual = object_sha256(client, bucket, key)
    if actual != expected:
        raise RecheckError(f"Write of {key} not verified: sha {actual} != {expected}")
    return expected


def put_json_verified(client: Any, bucket: str, key: str, payload: dict[str, Any]) -> None:
    """Write a small JSON object and prove it by reading it back."""
    data = json.dumps(payload, sort_keys=True).encode("utf-8")
    try:
        response = client.put_object(Bucket=bucket, Key=key, Body=data)
    except Exception as exc:
        raise RecheckError(f"Write of {key} failed: {exc}") from exc
    if not _ok_response(response):
        raise RecheckError(f"Write of {key} reported a failure: {response!r}")
    if object_sha256(client, bucket, key) != hashlib.sha256(data).hexdigest():
        raise RecheckError(f"Write of {key} not verified")


def read_json(client: Any, bucket: str, key: str) -> dict[str, Any] | None:
    """
    A small JSON object; ``None`` only when the key doesn't exist.

    Raises
    ------
    RecheckError
        If the object exists but isn't a JSON object (``null``, a list, bad JSON).
    """
    try:
        body = client.get_object(Bucket=bucket, Key=key)["Body"].read()
    except Exception as exc:
        if _is_missing(exc):
            return None
        raise
    try:
        value = json.loads(body)
    except ValueError as exc:
        raise RecheckError(f"{key} is not valid JSON") from exc
    if not isinstance(value, dict):
        raise RecheckError(f"{key} is not a JSON object")
    return value


def delete_verified(client: Any, bucket: str, key: str) -> None:
    try:
        response = client.delete_object(Bucket=bucket, Key=key)
    except Exception as exc:
        raise RecheckError(f"Delete of {key} failed: {exc}") from exc
    if not _ok_response(response):
        raise RecheckError(f"Delete of {key} reported a failure: {response!r}")


# --- Verified markers ---

def read_marker(client: Any, bucket: str, feed: FeedType, trade_date: date) -> dict[str, Any] | None:
    """The date's marker; a corrupt one counts as absent, so the pair gets a full check."""
    try:
        return read_json(client, bucket, verified_key(feed, trade_date))
    except RecheckError as exc:
        logger.warning("[%s] %s: %s; checking the pair in full", feed.config.label, trade_date, exc)
        return None


def write_marker(
    client: Any, bucket: str, feed: FeedType, trade_date: date, zip_sha: str, ticks_sha: str
) -> None:
    """Record the verified state of the canonical pair (shas + size + mtime)."""
    entries = {}
    for name, key, sha in (
        ("zip", zip_key(feed, trade_date), zip_sha),
        ("ticks", ticks_key(feed, trade_date), ticks_sha),
    ):
        stat = object_stat(client, bucket, key)
        if stat is None:
            raise RecheckError(f"Cannot write the marker: {key} is missing")
        entries[name] = {"sha256": sha, "size": stat[0], "last_modified": stat[1]}
    put_json_verified(client, bucket, verified_key(feed, trade_date), entries)


def marker_matches(
    marker: dict[str, Any] | None,
    zip_stat: tuple[int, str] | None,
    ticks_stat: tuple[int, str] | None,
) -> bool:
    """
    True when the marker is well formed and both objects still have the size
    and mtime it recorded. Anything malformed means "check the pair in full".
    """
    if not isinstance(marker, dict) or zip_stat is None or ticks_stat is None:
        return False
    if set(marker) != {"zip", "ticks"}:
        return False
    for name, stat in (("zip", zip_stat), ("ticks", ticks_stat)):
        entry = marker[name]
        if not isinstance(entry, dict) or set(entry) != {"sha256", "size", "last_modified"}:
            return False
        if not isinstance(entry["sha256"], str) or not _SHA.fullmatch(entry["sha256"]):
            return False
        if type(entry["size"]) is not int or not isinstance(entry["last_modified"], str):
            return False
        if (entry["size"], entry["last_modified"]) != stat:
            return False
    return True


# --- Checking a pair ---

@dataclass(frozen=True)
class Pair:
    """A ZIP and the ticks Parquet built from it, as local files, with their shas and rows."""

    zip_sha     : str
    ticks_sha   : str
    rows        : int
    zip_local   : Path
    ticks_local : Path


def check_pair(feed: FeedType, trade_date: date, zip_local: Path, ticks_local: Path) -> Pair:
    """
    Prove that a ticks Parquet was built from this ZIP, for this feed and date.

    Raises
    ------
    RecheckError
        Unless the footer names this feed, date, ZIP sha and the ZIP's single
        expected TXT member, and its row counts agree with each other and with
        the Parquet's physical rows (more than zero).
    """
    cfg = feed.config
    zip_sha, ticks_sha = file_sha256(zip_local), file_sha256(ticks_local)
    try:
        with zipfile.ZipFile(zip_local) as archive:
            member = _find_txt_name(
                archive, cfg.txt_prefix_template.format(date=trade_date), cfg.label, zip_local.name
            )
        parquet = pq.ParquetFile(ticks_local)
        footer = TicksProvenance.from_schema(parquet.schema_arrow)
        physical = parquet.metadata.num_rows
    except Exception as exc:
        raise RecheckError(
            f"[{cfg.label}] {trade_date}: unreadable pair (zip {zip_sha}, ticks {ticks_sha}): {exc}"
        ) from exc
    problems = []
    if footer.feed != feed.name:
        problems.append(f"footer feed {footer.feed}")
    if footer.trade_date != str(trade_date):
        problems.append(f"footer date {footer.trade_date}")
    if footer.source_txt_name != member:
        problems.append(f"footer TXT {footer.source_txt_name} != ZIP member {member}")
    if footer.source_zip_sha256 != zip_sha:
        problems.append(f"footer ZIP sha {footer.source_zip_sha256}")
    if not (footer.row_count == footer.source_txt_row_count == physical > 0):
        problems.append(
            f"rows: footer {footer.row_count}, source {footer.source_txt_row_count}, physical {physical}"
        )
    if problems:
        raise RecheckError(
            f"[{cfg.label}] {trade_date}: pair mismatch (zip {zip_sha}, ticks {ticks_sha}; "
            f"footer rows {footer.row_count}, footer source rows {footer.source_txt_row_count}, "
            f"parquet rows {physical}): " + "; ".join(problems)
        )
    return Pair(zip_sha, ticks_sha, physical, zip_local, ticks_local)


def verify_pair(client: Any, bucket: str, feed: FeedType, trade_date: date, workdir: Path) -> Pair:
    """Download the archived pair into ``workdir`` and check it (see ``check_pair``)."""
    base = workdir / "baseline" / feed.name.lower()
    zip_local = base / Path(zip_key(feed, trade_date)).name
    ticks_local = base / Path(ticks_key(feed, trade_date)).name
    base.mkdir(parents=True, exist_ok=True)
    try:
        client.download_file(Bucket=bucket, Key=zip_key(feed, trade_date), Filename=str(zip_local))
        client.download_file(Bucket=bucket, Key=ticks_key(feed, trade_date), Filename=str(ticks_local))
    except Exception as exc:
        raise RecheckError(f"[{feed.config.label}] {trade_date}: archived pair unreadable: {exc}") from exc
    return check_pair(feed, trade_date, zip_local, ticks_local)


# --- Building the candidate off to the side ---

@contextlib.contextmanager
def isolated_paths(feed: FeedType, workdir: Path) -> Iterator[None]:
    """
    Point the feed's three ``PATHS_B3`` entries at ``workdir`` for the duration.

    The stages read ``PATHS_B3`` at call time through the shared dict, so the
    normal 28-day local cache is never read, renamed or overwritten.
    """
    cfg = feed.config
    keys = {
        cfg.paths_key_downloads: workdir / "downloads",
        cfg.paths_key_raw: workdir / "raw",
        cfg.paths_key_ticks: workdir / "ticks",
    }
    previous = {key: PATHS_B3[key] for key in keys}
    try:
        for key, path in keys.items():
            path.mkdir(parents=True, exist_ok=True)
            PATHS_B3[key] = path
        yield
    finally:
        PATHS_B3.update(previous)


def build_candidate(feed: FeedType, trade_date: date, workdir: Path) -> Pair:
    """
    Download B3's current file and build its ticks locally, uploads off.

    Runs the normal stages (download, extract, partition), so every conversion
    check runs. Nothing in the archive is touched.

    Raises
    ------
    RecheckError
        If any stage fails or the result doesn't pass ``check_pair``.
    """
    from .pipeline import run_pipeline  # pipeline imports this package's modules

    cfg = feed.config
    base = workdir / "candidate" / feed.name.lower()
    if base.exists():
        shutil.rmtree(base)
    if base.exists():
        raise RecheckError(f"[{cfg.label}] {trade_date}: candidate folder {base} could not be emptied")
    with isolated_paths(feed, base):
        result = run_pipeline(trade_date, feed, upload_to_s3=False, overwrite=True)
    outcome = result.results[0] if result.results else None
    if outcome is not None and outcome.succeeded and outcome.download is not StageStatus.SUCCESS:
        raise RecheckError(
            f"[{cfg.label}] {trade_date}: candidate ZIP was not freshly downloaded ({outcome.download.name})"
        )
    if outcome is None or not outcome.succeeded:
        raise RecheckError(
            f"[{cfg.label}] {trade_date}: candidate build failed: "
            f"{outcome.error if outcome else 'no result'}"
        )
    zip_local = base / "downloads" / cfg.zip_name_template.format(date=trade_date)
    ticks_local = base / "ticks" / f"{trade_date}.parquet"
    return check_pair(feed, trade_date, zip_local, ticks_local)


# --- Durable staging and Phase 1 roll-forward ---

_PENDING_NAMES: Final[tuple[str, ...]] = ("candidate.zip", "candidate.parquet", "intent.json")
_PENDING_KEY: Final = re.compile(
    r"recheck/pending/(rv|deriv)/(\d{4}-\d{2}-\d{2})/(candidate\.zip|candidate\.parquet|intent\.json)"
)
_TS: Final = re.compile(r"\d{8}T\d{6}")
_INTENT_FIELDS: Final[frozenset[str]] = frozenset({
    "ts", "feed", "date", "zip_key", "ticks_key", "backup_zip_key", "backup_ticks_key",
    "old_zip_sha", "old_ticks_sha", "new_zip_sha", "new_ticks_sha", "old_rows", "new_rows",
})


def _pending_key(feed: FeedType, trade_date: date, name: str) -> str:
    return pending_prefix(feed, trade_date) + name


def _expected_keys(feed: FeedType, trade_date: date, ts: str) -> dict[str, str]:
    zkey, tkey = zip_key(feed, trade_date), ticks_key(feed, trade_date)
    return {
        "zip_key": zkey,
        "ticks_key": tkey,
        "backup_zip_key": superseded_key(ts, zkey),
        "backup_ticks_key": superseded_key(ts, tkey),
    }


def stage(
    client: Any, bucket: str, feed: FeedType, trade_date: date, old: Pair, new: Pair, ts: str
) -> None:
    """
    Write the backups and the candidate, each verified, then ``intent.json`` last.

    After this returns, any later run's ``finish_pending`` can publish the
    candidate without B3. A crash before ``intent.json`` leaves only unused copies.
    """
    if new.rows < old.rows:
        raise RecheckError(f"[{feed.config.label}] {trade_date}: candidate has fewer rows ({new.rows} < {old.rows})")
    keys = _expected_keys(feed, trade_date, ts)
    for key, local, sha in (
        (keys["backup_zip_key"], old.zip_local, old.zip_sha),
        (keys["backup_ticks_key"], old.ticks_local, old.ticks_sha),
        (_pending_key(feed, trade_date, "candidate.zip"), new.zip_local, new.zip_sha),
        (_pending_key(feed, trade_date, "candidate.parquet"), new.ticks_local, new.ticks_sha),
    ):
        put_verified(client, bucket, key, local, must_not_exist=True, sha=sha)
    intent_key = _pending_key(feed, trade_date, "intent.json")
    if object_stat(client, bucket, intent_key) is not None:
        raise RecheckError(f"Refusing to overwrite existing {intent_key}")
    put_json_verified(client, bucket, intent_key, {
        "ts": ts, "feed": feed.name, "date": str(trade_date), **keys,
        "old_zip_sha": old.zip_sha, "old_ticks_sha": old.ticks_sha,
        "new_zip_sha": new.zip_sha, "new_ticks_sha": new.ticks_sha,
        "old_rows": old.rows, "new_rows": new.rows,
    })


def load_intent(client: Any, bucket: str, feed: FeedType, trade_date: date) -> dict[str, Any] | None:
    """
    Read and validate a pending ``intent.json``; ``None`` if there is none.

    Nothing in an intent is trusted: its identity must be the pending folder's,
    and every key must equal the one recomputed from that identity and ``ts``.
    """
    intent = read_json(client, bucket, _pending_key(feed, trade_date, "intent.json"))
    if intent is None:
        return None
    where = f"intent {feed.name} {trade_date}"
    if not isinstance(intent, dict) or set(intent) != _INTENT_FIELDS:
        raise RecheckError(f"{where}: unexpected fields")
    if intent["feed"] != feed.name or intent["date"] != str(trade_date):
        raise RecheckError(f"{where}: names {intent['feed']} {intent['date']}")
    if not isinstance(intent["ts"], str) or not _TS.fullmatch(intent["ts"]):
        raise RecheckError(f"{where}: bad ts {intent['ts']!r}")
    for name, expected in _expected_keys(feed, trade_date, intent["ts"]).items():
        if intent[name] != expected:
            raise RecheckError(f"{where}: {name} {intent[name]!r} != {expected!r}")
    for name in ("old_zip_sha", "old_ticks_sha", "new_zip_sha", "new_ticks_sha"):
        if not isinstance(intent[name], str) or not _SHA.fullmatch(intent[name]):
            raise RecheckError(f"{where}: bad {name}")
    for name in ("old_rows", "new_rows"):
        if not isinstance(intent[name], int) or isinstance(intent[name], bool) or intent[name] <= 0:
            raise RecheckError(f"{where}: bad {name}")
    if intent["new_rows"] < intent["old_rows"]:
        raise RecheckError(f"{where}: new_rows {intent['new_rows']} < old_rows {intent['old_rows']}")
    return intent


def _sha_or_none(client: Any, bucket: str, key: str) -> str | None:
    try:
        return object_sha256(client, bucket, key)
    except Exception as exc:
        if _is_missing(exc):
            return None
        raise


def _classify(sha: str | None, old: str, new: str, what: str) -> str:
    # "new" first: when the candidate equals the old bytes, nothing is left to
    # publish, and the staged copy (maybe already deleted) is never needed.
    if sha == new:
        return "new"
    if sha == old:
        return "old"
    raise RecheckError(f"canonical {what} is foreign (sha {sha}; old {old}, candidate {new})")


def _cleanup(client: Any, bucket: str, feed: FeedType, trade_date: date) -> None:
    for name in _PENDING_NAMES:   # intent.json last
        delete_verified(client, bucket, _pending_key(feed, trade_date, name))


def _download(client: Any, bucket: str, key: str, local: Path) -> Path:
    local.parent.mkdir(parents=True, exist_ok=True)
    try:
        client.download_file(Bucket=bucket, Key=key, Filename=str(local))
    except Exception as exc:
        raise RecheckError(f"{key} unreadable: {exc}") from exc
    return local


def _canonical_verifies(client: Any, bucket: str, feed: FeedType, trade_date: date, workdir: Path) -> None:
    """Raise unless the canonical pair exists and matches its marker or passes ``verify_pair``."""
    zip_stat = object_stat(client, bucket, zip_key(feed, trade_date))
    ticks_stat = object_stat(client, bucket, ticks_key(feed, trade_date))
    if zip_stat is None or ticks_stat is None:
        raise RecheckError("canonical pair is incomplete")
    if not marker_matches(read_marker(client, bucket, feed, trade_date), zip_stat, ticks_stat):
        verify_pair(client, bucket, feed, trade_date, workdir)


def finish_pending(
    client: Any, bucket: str, feed: FeedType, trade_date: date, workdir: Path, *, intent_listed: bool
) -> str:
    """
    Phase 1 for one pending folder: roll it forward, or clean it up.

    ``intent_listed`` says whether the listing that found this folder showed
    an ``intent.json``; an intent seen there but not readable now fails the
    date without any write.

    Returns
    -------
    str
        ``"finished"`` (the candidate is canonical, marker written, folder
        removed) or ``"cleaned"`` (no ``intent.json`` and the canonical pair
        verifies: the folder is removed).

    Raises
    ------
    RecheckError
        For every case that must fail the date. No canonical object and no
        marker is written unless the final pair passed ``check_pair`` here,
        with the shas and rows the intent declares.
    """
    where = f"[{feed.config.label}] {trade_date}: pending replacement"
    try:
        intent = load_intent(client, bucket, feed, trade_date)
        if intent is None:
            if intent_listed:
                raise RecheckError(f"{where}: intent.json is listed but can't be read; nothing removed")
            # Positive evidence first: an orphan comes from a crash before the
            # intent, so the canonical pair must still be intact.
            _canonical_verifies(client, bucket, feed, trade_date, workdir / "canonical")
            _cleanup(client, bucket, feed, trade_date)
            return "cleaned"

        zkey, tkey = intent["zip_key"], intent["ticks_key"]
        zip_state = _classify(_sha_or_none(client, bucket, zkey),
                              intent["old_zip_sha"], intent["new_zip_sha"], "ZIP")
        ticks_state = _classify(_sha_or_none(client, bucket, tkey),
                                intent["old_ticks_sha"], intent["new_ticks_sha"], "ticks")

        # The final pair, from wherever each half is now (staged or canonical).
        local_dir = workdir / "pending" / feed.name.lower() / str(trade_date)
        final_zip = _download(
            client, bucket,
            _pending_key(feed, trade_date, "candidate.zip") if zip_state == "old" else zkey,
            local_dir / "final" / Path(zkey).name,
        )
        final_ticks = _download(
            client, bucket,
            _pending_key(feed, trade_date, "candidate.parquet") if ticks_state == "old" else tkey,
            local_dir / "final" / Path(tkey).name,
        )
        pair = check_pair(feed, trade_date, final_zip, final_ticks)
        if (pair.zip_sha, pair.ticks_sha, pair.rows) != (
            intent["new_zip_sha"], intent["new_ticks_sha"], intent["new_rows"]
        ):
            raise RecheckError(
                f"{where}: final pair (zip {pair.zip_sha}, ticks {pair.ticks_sha}, rows {pair.rows}) "
                "doesn't match the intent"
            )

        if (zip_state, ticks_state) != ("new", "new"):
            for key, sha in ((intent["backup_zip_key"], intent["old_zip_sha"]),
                             (intent["backup_ticks_key"], intent["old_ticks_sha"])):
                if _sha_or_none(client, bucket, key) != sha:
                    raise RecheckError(f"{where}: backup {key} missing or wrong")
            # Ticks first, ZIP last: the ZIP size is what the next recheck compares.
            if ticks_state == "old":
                put_verified(client, bucket, tkey, final_ticks, must_not_exist=False, sha=pair.ticks_sha)
            if zip_state == "old":
                put_verified(client, bucket, zkey, final_zip, must_not_exist=False, sha=pair.zip_sha)

        write_marker(client, bucket, feed, trade_date, pair.zip_sha, pair.ticks_sha)
        _cleanup(client, bucket, feed, trade_date)
        return "finished"
    except RecheckError:
        raise
    except Exception as exc:
        raise RecheckError(f"{where}: {exc}") from exc


def list_pending(client: Any, bucket: str) -> dict[tuple[FeedType, date], frozenset[str]]:
    """
    Pending folders and the known file names each one holds, from one listing.

    Only the three known names count; anything else is logged and ignored.
    """
    found: dict[tuple[FeedType, date], set[str]] = {}
    paginator = client.get_paginator("list_objects_v2")
    for page in paginator.paginate(Bucket=bucket, Prefix=PENDING_ROOT):
        for item in page.get("Contents", []):
            match = _PENDING_KEY.fullmatch(item["Key"])
            if match is None:
                logger.warning("Ignoring unexpected pending key %s", item["Key"])
                continue
            try:
                day = date.fromisoformat(match.group(2))
            except ValueError:
                logger.warning("Ignoring unexpected pending key %s", item["Key"])
                continue
            found.setdefault((FeedType[match.group(1).upper()], day), set()).add(match.group(3))
    return {
        item: frozenset(found[item]) for item in sorted(found, key=lambda item: (item[0].name, item[1]))
    }


# --- Phase 2 and the daily entry point ---

Item = tuple[str, date]


@dataclass
class RecheckResult:
    """What one recheck run did, per (feed, date)."""

    finished  : list[Item] = field(default_factory=list)
    checked   : list[Item] = field(default_factory=list)
    unchanged : list[Item] = field(default_factory=list)
    unknown   : list[Item] = field(default_factory=list)
    replaced  : list[Item] = field(default_factory=list)
    refused   : list[Item] = field(default_factory=list)
    failed    : list[Item] = field(default_factory=list)

    @staticmethod
    def _items(items: list[Item]) -> str:
        return ", ".join(f"{feed} {day}" for feed, day in items)

    def summary_line(self) -> str:
        return (
            f"recheck: pending finished {len(self.finished)}, checked {len(self.checked)}, "
            f"unchanged {len(self.unchanged)}, unknown {len(self.unknown)}, "
            f"replaced {len(self.replaced)} ({self._items(self.replaced)}), "
            f"refused {len(self.refused)} ({self._items(self.refused)}), "
            f"failed {len(self.failed)} ({self._items(self.failed)})"
        )

    def exit_failures(self) -> int:
        return len(self.refused) + len(self.failed)


def _recheck_date(
    client: Any, bucket: str, feed: FeedType, trade_date: date, workdir: Path, result: RecheckResult
) -> None:
    item = (feed.name.lower(), trade_date)
    zkey, tkey = zip_key(feed, trade_date), ticks_key(feed, trade_date)
    zip_stat, ticks_stat = object_stat(client, bucket, zkey), object_stat(client, bucket, tkey)
    if zip_stat is None or ticks_stat is None:
        return   # the normal pipeline handles missing dates
    result.checked.append(item)

    # The marker check needs only the archive, so it runs even with B3 down.
    baseline = None
    if not marker_matches(read_marker(client, bucket, feed, trade_date), zip_stat, ticks_stat):
        baseline = verify_pair(client, bucket, feed, trade_date, workdir)

    size = b3_remote_size(trade_date, feed)
    if size is None or size == zip_stat[0]:
        if baseline is not None:
            write_marker(client, bucket, feed, trade_date, baseline.zip_sha, baseline.ticks_sha)
        (result.unknown if size is None else result.unchanged).append(item)
        return

    old = baseline or verify_pair(client, bucket, feed, trade_date, workdir)
    new = build_candidate(feed, trade_date, workdir)
    if new.zip_sha == old.zip_sha:
        logger.info("[%s] %s: B3's size differed but its file is the archived one", feed.config.label, trade_date)
        if baseline is not None:
            write_marker(client, bucket, feed, trade_date, old.zip_sha, old.ticks_sha)
        result.unchanged.append(item)
        return
    if new.rows < old.rows:
        logger.warning(
            "[%s] %s: B3's file has fewer rows (%d) than the archive (%d); kept the archive",
            feed.config.label, trade_date, new.rows, old.rows,
        )
        result.refused.append(item)
        return
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    stage(client, bucket, feed, trade_date, old, new, ts)
    finish_pending(client, bucket, feed, trade_date, workdir, intent_listed=True)
    logger.info(
        "[%s] %s: replaced with B3's republished file, rows %d -> %d (old pair under superseded/%s/)",
        feed.config.label, trade_date, old.rows, new.rows, ts,
    )
    result.replaced.append(item)


def run_recheck(today: date, days: int = RECHECK_DAYS) -> RecheckResult:
    """
    Finish pending replacements, then re-check every weekday of the last ``days`` days.

    Every failure is per date: it is logged, counted, and the next date goes on.
    """
    result = RecheckResult()
    client = common.build_s3_client()
    bucket = common.settings.AWS_S3_BUCKET_B3
    shutil.rmtree(RECHECK_WORK, ignore_errors=True)
    try:
        try:
            pending = list_pending(client, bucket)
        except Exception:
            logger.exception("recheck: cannot list pending replacements; skipping the run")
            result.failed.append(("pending", today))
            return result

        for (feed, day), names in pending.items():
            workdir = RECHECK_WORK / f"{feed.name.lower()}-{day}"
            try:
                outcome = finish_pending(
                    client, bucket, feed, day, workdir, intent_listed="intent.json" in names
                )
                if outcome == "finished":
                    result.finished.append((feed.name.lower(), day))
            except Exception:
                logger.exception("[%s] %s: pending replacement not finished", feed.config.label, day)
                result.failed.append((feed.name.lower(), day))
            finally:
                shutil.rmtree(workdir, ignore_errors=True)

        skip = set(pending)
        dates = common.business_days_in_range(today - timedelta(days=days), today - timedelta(days=1))
        for feed in FeedType:
            for day in dates:
                if (feed, day) in skip:
                    continue
                workdir = RECHECK_WORK / f"{feed.name.lower()}-{day}"
                try:
                    _recheck_date(client, bucket, feed, day, workdir, result)
                except Exception:
                    logger.exception("[%s] %s: recheck failed", feed.config.label, day)
                    result.failed.append((feed.name.lower(), day))
                finally:
                    shutil.rmtree(workdir, ignore_errors=True)
        return result
    finally:
        shutil.rmtree(RECHECK_WORK, ignore_errors=True)
        logger.info(result.summary_line())
