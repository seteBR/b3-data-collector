# tests/tick_by_tick/test_recheck.py

"""Unit tests for tick_by_tick/recheck.py — B3 republish recheck, on a temp folder archive."""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import boto3
import pyarrow.parquet as pq
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from b3_data_collector import common
from b3_data_collector._folder_client import FolderClient
from b3_data_collector.common import business_days_in_range
from b3_data_collector.config import Settings
from b3_data_collector.paths import PATHS_B3
from b3_data_collector.tick_by_tick import _downloader, _partitioner, pipeline, recheck
from b3_data_collector.tick_by_tick._contract import METADATA_KEY
from b3_data_collector.tick_by_tick._feed import FeedType
from b3_data_collector.tick_by_tick.pipeline import run_pipeline
from tests.conftest import tick_line, write_tick_zip

DAY = date(2026, 12, 22)


@pytest.fixture(autouse=True)
def recheck_work(tmp_path, monkeypatch):
    """The real data/recheck_work folder is never touched."""
    work = tmp_path / "recheck_work"
    monkeypatch.setattr(recheck, "RECHECK_WORK", work)
    return work


@pytest.fixture
def archive(tmp_path, monkeypatch):
    root = tmp_path / "archive"
    root.mkdir()
    monkeypatch.setattr(common, "settings", replace(common.settings, B3_STORAGE_DIR=str(root)))
    return root


@pytest.fixture
def client(archive):
    return common.build_s3_client()


BUCKET = "ignored"


def _put(client, key: str, data: bytes) -> None:
    client.put_object(Bucket=BUCKET, Key=key, Body=data)


# --- Keys ---

def test_keys():
    assert recheck.zip_key(FeedType.RV, DAY) == "b3/bdi/tick_by_tick_rv/20261222_NEGOCIOSAVISTA.zip"
    assert recheck.zip_key(FeedType.DERIV, DAY) == (
        "b3/bdi/tick_by_tick_deriv/22-12-2026_NEGOCIOSAVISTA_DRV.zip"
    )
    assert recheck.ticks_key(FeedType.RV, DAY) == "b3/tick_by_tick/rv/ticks/year=2026/2026-12-22.parquet"
    assert recheck.pending_prefix(FeedType.RV, DAY) == "recheck/pending/rv/2026-12-22/"
    assert recheck.verified_key(FeedType.DERIV, DAY) == "recheck/verified/deriv/2026-12-22.json"
    assert recheck.superseded_key("20261224T163007", "b3/x.zip") == "superseded/20261224T163007/b3/x.zip"


# --- Object primitives ---

def test_object_sha256_matches_hashlib(client):
    data = b"x" * (3 * 1024 * 1024 + 7)
    _put(client, "b3/x.bin", data)
    assert recheck.object_sha256(client, BUCKET, "b3/x.bin") == hashlib.sha256(data).hexdigest()


def test_object_stat_missing_is_none(client):
    assert recheck.object_stat(client, BUCKET, "b3/none.bin") is None


def test_object_stat_present(client):
    _put(client, "b3/x.bin", b"abc")
    size, last_modified = recheck.object_stat(client, BUCKET, "b3/x.bin")
    assert size == 3
    assert isinstance(last_modified, str) and last_modified


def test_put_verified_writes_and_returns_sha(client, tmp_path):
    local = tmp_path / "f.bin"
    local.write_bytes(b"hello")
    sha = recheck.put_verified(client, BUCKET, "b3/f.bin", local, must_not_exist=True, sha=recheck.file_sha256(local))
    assert sha == hashlib.sha256(b"hello").hexdigest()
    assert recheck.object_sha256(client, BUCKET, "b3/f.bin") == sha


def test_put_verified_refuses_existing(client, tmp_path):
    _put(client, "b3/f.bin", b"old")
    local = tmp_path / "f.bin"
    local.write_bytes(b"new")
    with pytest.raises(recheck.RecheckError):
        recheck.put_verified(client, BUCKET, "b3/f.bin", local, must_not_exist=True, sha=recheck.file_sha256(local))
    assert recheck.object_sha256(client, BUCKET, "b3/f.bin") == hashlib.sha256(b"old").hexdigest()


def test_put_verified_overwrites_when_allowed(client, tmp_path):
    _put(client, "b3/f.bin", b"old")
    local = tmp_path / "f.bin"
    local.write_bytes(b"new")
    recheck.put_verified(client, BUCKET, "b3/f.bin", local, must_not_exist=False, sha=recheck.file_sha256(local))
    assert recheck.object_sha256(client, BUCKET, "b3/f.bin") == hashlib.sha256(b"new").hexdigest()


def test_put_verified_detects_corruption(client, tmp_path, monkeypatch):
    local = tmp_path / "f.bin"
    local.write_bytes(b"good")

    def corrupt_upload(*, Filename, Bucket, Key):
        client.put_object(Bucket=Bucket, Key=Key, Body=b"bad")

    monkeypatch.setattr(client, "upload_file", corrupt_upload)
    with pytest.raises(recheck.RecheckError):
        recheck.put_verified(client, BUCKET, "b3/f.bin", local, must_not_exist=True, sha=recheck.file_sha256(local))


def test_put_verified_raises_on_upload_error(client, tmp_path, monkeypatch):
    local = tmp_path / "f.bin"
    local.write_bytes(b"good")

    def failing_upload(**_kwargs):
        raise ClientError({"Error": {"Code": "InternalError", "Message": "x"}}, "PutObject")

    monkeypatch.setattr(client, "upload_file", failing_upload)
    with pytest.raises(recheck.RecheckError):
        recheck.put_verified(client, BUCKET, "b3/f.bin", local, must_not_exist=True, sha=recheck.file_sha256(local))
    assert recheck.object_stat(client, BUCKET, "b3/f.bin") is None


def test_put_verified_rejects_reported_failure(client, tmp_path, monkeypatch):
    local = tmp_path / "f.bin"
    local.write_bytes(b"good")
    real = client.upload_file

    def reporting_upload(**kwargs):
        real(**kwargs)
        return {"ResponseMetadata": {"HTTPStatusCode": 500}}

    monkeypatch.setattr(client, "upload_file", reporting_upload)
    with pytest.raises(recheck.RecheckError):
        recheck.put_verified(client, BUCKET, "b3/f.bin", local, must_not_exist=True, sha=recheck.file_sha256(local))


# --- Verified markers ---

def test_marker_round_trip(client):
    _put(client, recheck.zip_key(FeedType.RV, DAY), b"zip")
    _put(client, recheck.ticks_key(FeedType.RV, DAY), b"ticks")
    recheck.write_marker(client, BUCKET, FeedType.RV, DAY, "a" * 64, "b" * 64)
    marker = recheck.read_marker(client, BUCKET, FeedType.RV, DAY)
    assert marker["zip"]["sha256"] == "a" * 64
    assert marker["ticks"]["sha256"] == "b" * 64
    assert marker["zip"]["size"] == 3


def test_marker_matches_after_json_round_trip(client):
    zkey, tkey = recheck.zip_key(FeedType.RV, DAY), recheck.ticks_key(FeedType.RV, DAY)
    _put(client, zkey, b"zip")
    _put(client, tkey, b"ticks")
    recheck.write_marker(client, BUCKET, FeedType.RV, DAY, "a" * 64, "b" * 64)
    marker = json.loads(json.dumps(recheck.read_marker(client, BUCKET, FeedType.RV, DAY)))
    zip_stat = recheck.object_stat(client, BUCKET, zkey)
    ticks_stat = recheck.object_stat(client, BUCKET, tkey)
    assert recheck.marker_matches(marker, zip_stat, ticks_stat)
    assert not recheck.marker_matches(marker, (zip_stat[0] + 1, zip_stat[1]), ticks_stat)
    assert not recheck.marker_matches(marker, zip_stat, (ticks_stat[0], "2000-01-01T00:00:00+00:00"))
    assert not recheck.marker_matches(None, zip_stat, ticks_stat)


def test_read_marker_missing_is_none(client):
    assert recheck.read_marker(client, BUCKET, FeedType.RV, DAY) is None


def test_client_is_folder_backend(client):
    assert isinstance(client, FolderClient)


# --- Real pairs, built through the normal pipeline ---




def tick_lines(day: date, n: int) -> list[str]:
    return [
        tick_line(reference_date=str(day), trade_date=str(day), trade_id=str(10 + i)) for i in range(n)
    ]


def archive_pair(patched_paths, feed: FeedType, day: date, n: int, compresslevel=None) -> None:
    """Write a synthetic ZIP with ``n`` rows into the local cache and archive it with its ticks."""
    write_tick_zip(patched_paths, feed, day, tick_lines(day, n), compresslevel=compresslevel)
    result = run_pipeline(day, feed, upload_to_s3=True)
    assert result.results[0].succeeded, result.results[0].error


def rewrite_ticks_footer(root, feed_type: FeedType, day: date, changes: dict) -> None:
    path = root / recheck.ticks_key(feed_type, day)
    table = pq.ParquetFile(path).read()
    meta = json.loads(table.schema.metadata[METADATA_KEY])
    meta.update(changes)
    table = table.replace_schema_metadata({**table.schema.metadata, METADATA_KEY: json.dumps(meta)})
    pq.write_table(table, path)


def test_verify_pair_ok(archive, client, patched_paths, tmp_path):
    archive_pair(patched_paths, FeedType.RV, DAY, 5)
    pair = recheck.verify_pair(client, BUCKET, FeedType.RV, DAY, tmp_path / "w")
    assert pair.rows == 5
    assert pair.zip_sha == hashlib.sha256((archive / recheck.zip_key(FeedType.RV, DAY)).read_bytes()).hexdigest()
    assert pair.ticks_sha == hashlib.sha256((archive / recheck.ticks_key(FeedType.RV, DAY)).read_bytes()).hexdigest()
    assert pair.zip_local.exists() and pair.ticks_local.exists()


def test_verify_pair_deriv_ok(archive, client, patched_paths, tmp_path):
    archive_pair(patched_paths, FeedType.DERIV, DAY, 3)
    assert recheck.verify_pair(client, BUCKET, FeedType.DERIV, DAY, tmp_path / "w").rows == 3


def test_verify_pair_wrong_zip_sha(archive, client, patched_paths, tmp_path):
    archive_pair(patched_paths, FeedType.RV, DAY, 5)
    other = write_tick_zip(patched_paths, FeedType.RV, DAY, tick_lines(DAY, 6))
    (archive / recheck.zip_key(FeedType.RV, DAY)).write_bytes(other.read_bytes())
    with pytest.raises(recheck.RecheckError):
        recheck.verify_pair(client, BUCKET, FeedType.RV, DAY, tmp_path / "w")


@pytest.mark.parametrize(
    "changes",
    [
        {"trade_date": "2026-12-21"},
        {"feed": "DERIV"},
        {"source_txt_name": "22-12-2026_NEGOCIOSAVISTA_RV_other.txt"},
        {"row_count": 4},
        {"source_txt_row_count": 4},
    ],
    ids=["wrong_date", "wrong_feed", "wrong_member", "row_count", "source_rows"],
)
def test_verify_pair_footer_mismatch(archive, client, patched_paths, tmp_path, changes):
    archive_pair(patched_paths, FeedType.RV, DAY, 5)
    rewrite_ticks_footer(archive, FeedType.RV, DAY, changes)
    with pytest.raises(recheck.RecheckError):
        recheck.verify_pair(client, BUCKET, FeedType.RV, DAY, tmp_path / "w")


def test_verify_pair_physical_rows_mismatch(archive, client, patched_paths, tmp_path):
    archive_pair(patched_paths, FeedType.RV, DAY, 5)
    path = archive / recheck.ticks_key(FeedType.RV, DAY)
    table = pq.ParquetFile(path).read()
    pq.write_table(table.slice(0, 4), path)   # footer still says 5
    with pytest.raises(recheck.RecheckError):
        recheck.verify_pair(client, BUCKET, FeedType.RV, DAY, tmp_path / "w")


def test_verify_pair_zero_rows(archive, client, patched_paths, tmp_path):
    archive_pair(patched_paths, FeedType.RV, DAY, 5)
    path = archive / recheck.ticks_key(FeedType.RV, DAY)
    table = pq.ParquetFile(path).read()
    pq.write_table(table.slice(0, 0), path)
    rewrite_ticks_footer(archive, FeedType.RV, DAY, {"row_count": 0, "source_txt_row_count": 0})
    with pytest.raises(recheck.RecheckError):
        recheck.verify_pair(client, BUCKET, FeedType.RV, DAY, tmp_path / "w")


def test_verify_pair_message_names_shas_and_rows(archive, client, patched_paths, tmp_path):
    archive_pair(patched_paths, FeedType.RV, DAY, 5)
    rewrite_ticks_footer(archive, FeedType.RV, DAY, {"source_zip_sha256": "f" * 64})
    zip_sha = hashlib.sha256((archive / recheck.zip_key(FeedType.RV, DAY)).read_bytes()).hexdigest()
    ticks_sha = hashlib.sha256((archive / recheck.ticks_key(FeedType.RV, DAY)).read_bytes()).hexdigest()
    with pytest.raises(recheck.RecheckError) as exc_info:
        recheck.verify_pair(client, BUCKET, FeedType.RV, DAY, tmp_path / "w")
    message = str(exc_info.value)
    assert f"zip {zip_sha}" in message and f"ticks {ticks_sha}" in message
    assert f"footer ZIP sha {'f' * 64}" in message
    assert "footer rows 5, footer source rows 5, parquet rows 5" in message


# --- Candidate build in an isolated work folder ---



def zip_bytes(tmp_path, feed: FeedType, day: date, n: int, compresslevel=None, lines=None) -> bytes:
    """Bytes of a synthetic B3 ZIP, built outside every PATHS_B3 folder."""
    folder = tmp_path / f"zipsrc-{feed.name}-{n}-{compresslevel}"
    folder.mkdir(exist_ok=True)
    fake_paths = {feed.config.paths_key_downloads: folder}
    path = write_tick_zip(fake_paths, feed, day, lines or tick_lines(day, n), compresslevel=compresslevel)
    return path.read_bytes()


def b3_get_url(feed: FeedType, day: date) -> str:
    return feed.config.url_template.format(date=f"{day:%Y-%m-%d}")


def mock_b3_get(requests_mock, feed: FeedType, day: date, data: bytes):
    return requests_mock.get(b3_get_url(feed, day), content=data, headers={"Content-Type": "application/zip"})


def archive_files(root) -> dict[str, str]:
    return {
        str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_isolated_paths_restores_on_error(tmp_path):
    before = dict(PATHS_B3)
    with pytest.raises(RuntimeError):
        with recheck.isolated_paths(FeedType.RV, tmp_path / "w"):
            assert PATHS_B3["rv_downloads"] == tmp_path / "w" / "downloads"
            assert PATHS_B3["deriv_downloads"] == before["deriv_downloads"]
            raise RuntimeError("boom")
    assert PATHS_B3 == before


def test_build_candidate_ignores_stale_cache(archive, patched_paths, requests_mock, tmp_path):
    stale = write_tick_zip(patched_paths, FeedType.RV, DAY, tick_lines(DAY, 2))
    stale_bytes = stale.read_bytes()
    fuller = zip_bytes(tmp_path, FeedType.RV, DAY, 7)
    get = mock_b3_get(requests_mock, FeedType.RV, DAY, fuller)

    pair = recheck.build_candidate(FeedType.RV, DAY, tmp_path / "w")

    assert get.call_count == 1
    assert pair.zip_sha == hashlib.sha256(fuller).hexdigest()
    assert pair.rows == 7
    assert stale.read_bytes() == stale_bytes


def test_build_candidate_writes_nothing_to_archive(archive, patched_paths, requests_mock, tmp_path):
    archive_pair(patched_paths, FeedType.RV, DAY, 3)
    before = archive_files(archive)
    mock_b3_get(requests_mock, FeedType.RV, DAY, zip_bytes(tmp_path, FeedType.RV, DAY, 6))
    recheck.build_candidate(FeedType.RV, DAY, tmp_path / "w")
    assert archive_files(archive) == before


def test_build_candidate_conversion_failure(archive, patched_paths, requests_mock, tmp_path):
    before = dict(PATHS_B3)
    bad = [tick_line(reference_date=str(DAY), trade_date=str(DAY), price="not-a-price")]
    mock_b3_get(requests_mock, FeedType.RV, DAY, zip_bytes(tmp_path, FeedType.RV, DAY, 1, lines=bad))
    with pytest.raises(recheck.RecheckError):
        recheck.build_candidate(FeedType.RV, DAY, tmp_path / "w")
    assert PATHS_B3 == before


# --- Staging, intent and Phase 1 roll-forward ---

TS = "20261224T120000"


class _Crash(BaseException):
    """Test-only: a process dying right after a write. No `except Exception` can swallow it."""


@pytest.fixture
def staged(archive, client, patched_paths, requests_mock, tmp_path):
    """An archived 3-row RV pair and a validated 6-row candidate, not yet staged."""
    archive_pair(patched_paths, FeedType.RV, DAY, 3)
    old = recheck.verify_pair(client, BUCKET, FeedType.RV, DAY, tmp_path / "w")
    mock_b3_get(requests_mock, FeedType.RV, DAY, zip_bytes(tmp_path, FeedType.RV, DAY, 6))
    new = recheck.build_candidate(FeedType.RV, DAY, tmp_path / "w")
    requests_mock.reset_mock()
    return old, new


def canonical_shas(client) -> tuple[str, str]:
    return (
        recheck.object_sha256(client, BUCKET, recheck.zip_key(FeedType.RV, DAY)),
        recheck.object_sha256(client, BUCKET, recheck.ticks_key(FeedType.RV, DAY)),
    )


def finish_listed(client, bucket, feed, day, workdir):
    """finish_pending as run_recheck calls it: told whether the listing showed an intent."""
    names = recheck.list_pending(client, bucket).get((feed, day), frozenset())
    return recheck.finish_pending(client, bucket, feed, day, workdir, intent_listed="intent.json" in names)


def pending_files(archive) -> list[str]:
    folder = archive / recheck.pending_prefix(FeedType.RV, DAY)
    return sorted(p.name for p in folder.glob("*")) if folder.exists() else []


def crash_after(client, n: int) -> None:
    """The n-th write completes, then the 'process' dies. Patches this client instance only."""
    count = {"writes": 0, "depth": 0}

    def wrap(name):
        real = getattr(client, name)

        def call(**kwargs):
            # boto3's upload_file calls put_object itself: count only the outer call.
            count["depth"] += 1
            try:
                response = real(**kwargs)
            finally:
                count["depth"] -= 1
            if count["depth"]:
                return response
            count["writes"] += 1
            if count["writes"] == n:
                raise _Crash(f"after write {n} ({name} {kwargs.get('Key')})")
            return response

        setattr(client, name, call)

    for name in ("upload_file", "put_object", "delete_object"):
        wrap(name)


def test_stage_then_finish_replaces_pair(archive, client, staged, tmp_path):
    old, new = staged
    recheck.stage(client, BUCKET, FeedType.RV, DAY, old, new, TS)
    assert pending_files(archive) == ["candidate.parquet", "candidate.zip", "intent.json"]
    assert finish_listed(client, BUCKET, FeedType.RV, DAY, tmp_path / "f") == "finished"
    assert canonical_shas(client) == (new.zip_sha, new.ticks_sha)
    zkey, tkey = recheck.zip_key(FeedType.RV, DAY), recheck.ticks_key(FeedType.RV, DAY)
    assert recheck.object_sha256(client, BUCKET, recheck.superseded_key(TS, zkey)) == old.zip_sha
    assert recheck.object_sha256(client, BUCKET, recheck.superseded_key(TS, tkey)) == old.ticks_sha
    marker = recheck.read_marker(client, BUCKET, FeedType.RV, DAY)
    assert (marker["zip"]["sha256"], marker["ticks"]["sha256"]) == (new.zip_sha, new.ticks_sha)
    assert pending_files(archive) == []


# Writes, in order: 4 staged files, intent; ticks, ZIP, marker; 3 cleanup deletes.
_WRITES = [
    "backup_zip", "backup_ticks", "candidate_zip", "candidate_parquet", "intent",
    "ticks_publish", "zip_publish", "marker", "delete_zip", "delete_parquet",
]


@pytest.mark.parametrize("n", range(1, len(_WRITES) + 1), ids=_WRITES)
def test_crash_after_each_write_is_finished(archive, client, staged, requests_mock, tmp_path, n):
    old, new = staged
    dying = common.build_s3_client()
    crash_after(dying, n)
    with pytest.raises(_Crash):
        recheck.stage(dying, BUCKET, FeedType.RV, DAY, old, new, TS)
        finish_listed(dying, BUCKET, FeedType.RV, DAY, tmp_path / "f1")
    fresh = client   # the next run gets a healthy client
    outcome = finish_listed(fresh, BUCKET, FeedType.RV, DAY, tmp_path / "f2")
    if n < _WRITES.index("intent") + 1:
        assert outcome == "cleaned"
        assert canonical_shas(fresh) == (old.zip_sha, old.ticks_sha)
    else:
        assert outcome == "finished"
        assert canonical_shas(fresh) == (new.zip_sha, new.ticks_sha)
        assert recheck.read_marker(fresh, BUCKET, FeedType.RV, DAY)["zip"]["sha256"] == new.zip_sha
    assert pending_files(archive) == []
    assert requests_mock.call_count == 0   # recovery never needs B3


def test_marker_write_failed_then_finished(archive, client, staged, monkeypatch, tmp_path):
    old, new = staged
    recheck.stage(client, BUCKET, FeedType.RV, DAY, old, new, TS)
    real_put = client.put_object

    def failing_put(**kwargs):
        if kwargs["Key"].startswith("recheck/verified/"):
            real_put(**kwargs)
            return {"ResponseMetadata": {"HTTPStatusCode": 500}}
        return real_put(**kwargs)

    failing = common.build_s3_client()
    failing.put_object = failing_put
    with pytest.raises(recheck.RecheckError):
        finish_listed(failing, BUCKET, FeedType.RV, DAY, tmp_path / "f1")
    assert "intent.json" in pending_files(archive)
    assert finish_listed(client, BUCKET, FeedType.RV, DAY, tmp_path / "f2") == "finished"
    assert recheck.read_marker(client, BUCKET, FeedType.RV, DAY) is not None
    assert pending_files(archive) == []


def _foreign_bytes(tmp_path) -> bytes:
    return zip_bytes(tmp_path, FeedType.RV, DAY, 9)


@pytest.mark.parametrize("state", ["foreign_zip_old_ticks", "old_zip_foreign_ticks", "foreign_zip_new_ticks"])
def test_foreign_canonical_fails(archive, client, staged, tmp_path, state):
    old, new = staged
    recheck.stage(client, BUCKET, FeedType.RV, DAY, old, new, TS)
    zpath = archive / recheck.zip_key(FeedType.RV, DAY)
    tpath = archive / recheck.ticks_key(FeedType.RV, DAY)
    if state == "foreign_zip_old_ticks":
        zpath.write_bytes(_foreign_bytes(tmp_path))
    elif state == "old_zip_foreign_ticks":
        tpath.write_bytes(b"not the ticks")
    else:
        tpath.write_bytes(new.ticks_local.read_bytes())
        zpath.write_bytes(_foreign_bytes(tmp_path))
    before = archive_files(archive)
    with pytest.raises(recheck.RecheckError):
        finish_listed(client, BUCKET, FeedType.RV, DAY, tmp_path / "f")
    assert archive_files(archive) == before


@pytest.mark.parametrize(
    "damage",
    ["missing_candidate_zip", "corrupt_candidate_zip", "missing_candidate_parquet",
     "missing_backup_zip", "corrupt_backup_ticks"],
)
def test_bad_staged_file_fails(archive, client, staged, tmp_path, damage):
    old, new = staged
    recheck.stage(client, BUCKET, FeedType.RV, DAY, old, new, TS)
    pending = archive / recheck.pending_prefix(FeedType.RV, DAY)
    backups = archive / "superseded" / TS
    target = {
        "missing_candidate_zip": pending / "candidate.zip",
        "corrupt_candidate_zip": pending / "candidate.zip",
        "missing_candidate_parquet": pending / "candidate.parquet",
        "missing_backup_zip": backups / recheck.zip_key(FeedType.RV, DAY),
        "corrupt_backup_ticks": backups / recheck.ticks_key(FeedType.RV, DAY),
    }[damage]
    if damage.startswith("missing"):
        target.unlink()
    else:
        target.write_bytes(b"corrupt")
    before = archive_files(archive)
    with pytest.raises(recheck.RecheckError):
        finish_listed(client, BUCKET, FeedType.RV, DAY, tmp_path / "f")
    assert archive_files(archive) == before


def test_partial_publish_ticks_done_parquet_missing(archive, client, staged, tmp_path):
    old, new = staged
    recheck.stage(client, BUCKET, FeedType.RV, DAY, old, new, TS)
    (archive / recheck.ticks_key(FeedType.RV, DAY)).write_bytes(new.ticks_local.read_bytes())
    (archive / recheck.pending_prefix(FeedType.RV, DAY) / "candidate.parquet").unlink()
    assert finish_listed(client, BUCKET, FeedType.RV, DAY, tmp_path / "f") == "finished"
    assert canonical_shas(client) == (new.zip_sha, new.ticks_sha)
    assert recheck.read_marker(client, BUCKET, FeedType.RV, DAY) is not None
    assert pending_files(archive) == []


def test_partial_publish_missing_candidate_zip(archive, client, staged, tmp_path):
    old, new = staged
    recheck.stage(client, BUCKET, FeedType.RV, DAY, old, new, TS)
    (archive / recheck.ticks_key(FeedType.RV, DAY)).write_bytes(new.ticks_local.read_bytes())
    (archive / recheck.pending_prefix(FeedType.RV, DAY) / "candidate.zip").unlink()
    before = archive_files(archive)
    with pytest.raises(recheck.RecheckError):
        finish_listed(client, BUCKET, FeedType.RV, DAY, tmp_path / "f")
    assert archive_files(archive) == before


class _Recorder:
    """Wraps a client and records every (method, Key/Prefix) it is asked for."""

    def __init__(self, inner):
        self.inner, self.calls = inner, []

    def __getattr__(self, name):
        real = getattr(self.inner, name)
        if not callable(real):
            return real

        def call(*args, **kwargs):
            self.calls.append((name, kwargs.get("Key") or kwargs.get("Prefix")))
            result = real(*args, **kwargs)
            if name == "get_paginator":
                return _RecordingPaginator(result, self.calls)
            return result

        return call


class _RecordingPaginator:
    def __init__(self, inner, calls):
        self.inner, self.calls = inner, calls

    def paginate(self, **kwargs):
        self.calls.append(("paginate", kwargs.get("Prefix")))
        return self.inner.paginate(**kwargs)


@pytest.mark.parametrize(
    "tamper",
    ["tic_key", "other_feed_key", "other_date_key", "consistent_other_identity", "bad_ts", "backup_other_ts"],
)
def test_tampered_intent_rejected(archive, client, staged, tmp_path, tamper):
    old, new = staged
    recheck.stage(client, BUCKET, FeedType.RV, DAY, old, new, TS)
    intent_path = archive / recheck.pending_prefix(FeedType.RV, DAY) / "intent.json"
    intent = json.loads(intent_path.read_text())
    other_day = date(2026, 12, 21)
    if tamper == "tic_key":
        intent["zip_key"] = "b3/trade_information_consolidated/2026/x.csv"
    elif tamper == "other_feed_key":
        intent["zip_key"] = recheck.zip_key(FeedType.DERIV, DAY)
    elif tamper == "other_date_key":
        intent["zip_key"] = recheck.zip_key(FeedType.RV, other_day)
    elif tamper == "consistent_other_identity":
        intent.update(
            feed="DERIV", date=str(other_day),
            zip_key=recheck.zip_key(FeedType.DERIV, other_day),
            ticks_key=recheck.ticks_key(FeedType.DERIV, other_day),
            backup_zip_key=recheck.superseded_key(TS, recheck.zip_key(FeedType.DERIV, other_day)),
            backup_ticks_key=recheck.superseded_key(TS, recheck.ticks_key(FeedType.DERIV, other_day)),
        )
    elif tamper == "bad_ts":
        intent["ts"] = "2026-12-24"
    else:
        intent["backup_zip_key"] = recheck.superseded_key("20991231T000000", recheck.zip_key(FeedType.RV, DAY))
    intent_path.write_text(json.dumps(intent))
    recorder = _Recorder(client)
    with pytest.raises(recheck.RecheckError):
        recheck.finish_pending(recorder, BUCKET, FeedType.RV, DAY, tmp_path / "f", intent_listed=True)
    touched = {key for _method, key in recorder.calls}
    assert touched <= {recheck.pending_prefix(FeedType.RV, DAY) + "intent.json"}


@pytest.mark.parametrize(
    "failing, mode",
    [
        ("ticks", "raise"), ("ticks", "report"), ("ticks", "readback"),
        ("intent", "raise"), ("intent", "report"), ("intent", "readback"),
        ("marker", "raise"), ("marker", "report"),
        ("delete", "raise"), ("delete", "report"),
    ],
)
def test_write_error_stops_date(archive, client, staged, monkeypatch, tmp_path, failing, mode):
    old, new = staged
    tkey = recheck.ticks_key(FeedType.RV, DAY)
    zkey = recheck.zip_key(FeedType.RV, DAY)
    real_upload, real_put, real_delete = client.upload_file, client.put_object, client.delete_object
    writes: list[str] = []
    deleting = {"on": False}

    def is_target(key):
        return {"ticks": key == tkey, "intent": key.endswith("intent.json"),
                "marker": key.startswith("recheck/verified/"),
                "delete": deleting["on"] and key.endswith("candidate.zip")}[failing]

    hits: list[int] = []

    def fail(key, write):
        writes.append(key)
        if not is_target(key):
            return write()
        hits.append(len(writes) - 1)
        if mode == "raise":
            raise ClientError({"Error": {"Code": "InternalError", "Message": "x"}}, "Put")
        if mode == "readback":
            write()
            (archive / key).write_bytes(b"garbage")
            return {} if key.endswith(".json") else None
        write()
        if failing == "delete" or key.endswith(".json"):
            return {"ResponseMetadata": {"HTTPStatusCode": 500}}
        return "reported-failure"

    def delete(**kw):
        deleting["on"] = True
        return fail(kw["Key"], lambda: real_delete(**kw))

    monkeypatch.setattr(client, "upload_file", lambda **kw: fail(kw["Key"], lambda: real_upload(**kw)))
    monkeypatch.setattr(client, "put_object", lambda **kw: fail(kw["Key"], lambda: real_put(**kw)))
    monkeypatch.setattr(client, "delete_object", delete)

    with pytest.raises(recheck.RecheckError):
        recheck.stage(client, BUCKET, FeedType.RV, DAY, old, new, TS)
        finish_listed(client, BUCKET, FeedType.RV, DAY, tmp_path / "f")
    target_index = hits[0]
    assert writes[target_index + 1:] == []        # nothing written after the failing call
    if failing == "ticks":
        assert zkey not in writes
    if failing == "intent":
        assert tkey not in writes and zkey not in writes
    if failing in ("marker", "delete"):
        assert "intent.json" in pending_files(archive)


def test_root_missing_keeps_pending(archive, client, staged, monkeypatch, tmp_path):
    old, new = staged
    recheck.stage(client, BUCKET, FeedType.RV, DAY, old, new, TS)

    def unreachable(**_kwargs):
        raise ClientError({"Error": {"Code": "InternalError", "Message": "root missing"}}, "GetObject")

    monkeypatch.setattr(client, "get_object", unreachable)
    monkeypatch.setattr(client, "download_file", unreachable)
    with pytest.raises(recheck.RecheckError):
        finish_listed(client, BUCKET, FeedType.RV, DAY, tmp_path / "f")
    assert pending_files(archive) == ["candidate.parquet", "candidate.zip", "intent.json"]


def test_no_intent_is_cleaned(archive, client, staged, tmp_path):
    old, new = staged
    recheck.stage(client, BUCKET, FeedType.RV, DAY, old, new, TS)
    (archive / recheck.pending_prefix(FeedType.RV, DAY) / "intent.json").unlink()
    assert finish_listed(client, BUCKET, FeedType.RV, DAY, tmp_path / "f") == "cleaned"
    assert canonical_shas(client) == (old.zip_sha, old.ticks_sha)
    assert pending_files(archive) == []


def test_list_pending_only_known_names(archive, client):
    _put(client, "recheck/pending/rv/2026-12-22/intent.json", b"{}")
    _put(client, "recheck/pending/deriv/2026-12-21/candidate.zip", b"z")
    _put(client, "recheck/pending/rv/2026-12-19/notes.txt", b"x")
    _put(client, "recheck/pending/xx/2026-12-18/intent.json", b"{}")
    _put(client, "recheck/pending/rv/not-a-date/intent.json", b"{}")
    assert recheck.list_pending(client, BUCKET) == {
        (FeedType.DERIV, date(2026, 12, 21)): frozenset({"candidate.zip"}),
        (FeedType.RV, date(2026, 12, 22)): frozenset({"intent.json"}),
    }
    assert (archive / "recheck/pending/rv/2026-12-19/notes.txt").exists()


# --- Phase 2 orchestration: run_recheck ---



TODAY = date(2026, 12, 24)   # DAY (12-22) is inside the 27-day window


def b3_name(feed: FeedType, day: date) -> str:
    return feed.config.txt_prefix_template.format(date=day) + ".zip"


def mock_head(requests_mock, feed: FeedType, day: date, size: int | None, status: int = 200):
    headers = {} if size is None else {
        "content-disposition": f"attachment; size={size}; filename={b3_name(feed, day)}"
    }
    return requests_mock.head(b3_get_url(feed, day), status_code=status, headers=headers)


def zip_size(archive, feed: FeedType = FeedType.RV, day: date = DAY) -> int:
    return (archive / recheck.zip_key(feed, day)).stat().st_size


def heads(requests_mock) -> list[str]:
    return [r.url for r in requests_mock.request_history if r.method == "HEAD"]


def gets(requests_mock) -> list[str]:
    return [r.url for r in requests_mock.request_history if r.method == "GET"]


def run(days: int = recheck.RECHECK_DAYS):
    return recheck.run_recheck(TODAY, days=days)


@pytest.fixture
def pair3(archive, patched_paths):
    """An archived 3-row RV pair for DAY with its verified marker."""
    archive_pair(patched_paths, FeedType.RV, DAY, 3)
    client = common.build_s3_client()
    pair = recheck.verify_pair(client, BUCKET, FeedType.RV, DAY, archive.parent / "seed")
    recheck.write_marker(client, BUCKET, FeedType.RV, DAY, pair.zip_sha, pair.ticks_sha)
    return pair


def test_same_size_no_get(archive, pair3, requests_mock):
    mock_head(requests_mock, FeedType.RV, DAY, zip_size(archive))
    result = run()
    assert result.unchanged == [("rv", DAY)]
    assert gets(requests_mock) == []
    assert result.exit_failures() == 0


def test_bigger_more_rows_replaced(archive, client, pair3, requests_mock, tmp_path):
    fuller = zip_bytes(tmp_path, FeedType.RV, DAY, 8)
    mock_head(requests_mock, FeedType.RV, DAY, len(fuller))
    mock_b3_get(requests_mock, FeedType.RV, DAY, fuller)
    result = run()
    assert result.replaced == [("rv", DAY)]
    assert canonical_shas(client)[0] == hashlib.sha256(fuller).hexdigest()
    assert recheck.verify_pair(client, BUCKET, FeedType.RV, DAY, tmp_path / "v").rows == 8
    assert result.exit_failures() == 0


def test_equal_rows_replaced(archive, client, pair3, requests_mock, tmp_path):
    same_rows = zip_bytes(tmp_path, FeedType.RV, DAY, 3, compresslevel=9)
    assert len(same_rows) != zip_size(archive)
    mock_head(requests_mock, FeedType.RV, DAY, len(same_rows))
    mock_b3_get(requests_mock, FeedType.RV, DAY, same_rows)
    assert run().replaced == [("rv", DAY)]


def test_smaller_bytes_more_rows_replaced(archive, client, patched_paths, requests_mock, tmp_path):
    archive_pair(patched_paths, FeedType.RV, DAY, 40, compresslevel=0)
    candidate = zip_bytes(tmp_path, FeedType.RV, DAY, 45, compresslevel=9)
    assert len(candidate) < zip_size(archive)
    mock_head(requests_mock, FeedType.RV, DAY, len(candidate))
    mock_b3_get(requests_mock, FeedType.RV, DAY, candidate)
    result = run()
    assert result.replaced == [("rv", DAY)]
    assert recheck.verify_pair(client, BUCKET, FeedType.RV, DAY, tmp_path / "v").rows == 45


def test_fewer_rows_refused(archive, pair3, requests_mock, tmp_path):
    before = archive_files(archive)
    smaller = zip_bytes(tmp_path, FeedType.RV, DAY, 2)
    mock_head(requests_mock, FeedType.RV, DAY, len(smaller) + 1)
    mock_b3_get(requests_mock, FeedType.RV, DAY, smaller)
    result = run()
    assert result.refused == [("rv", DAY)]
    assert archive_files(archive) == before
    assert result.exit_failures() == 1


def test_unknown_head_marker_ok(archive, pair3, requests_mock):
    mock_head(requests_mock, FeedType.RV, DAY, None, status=504)
    result = run()
    assert result.unknown == [("rv", DAY)]
    assert result.exit_failures() == 0


def _mismatch_ticks(archive, patched_paths, tmp_path) -> None:
    """Canonical ticks replaced by ticks built from another ZIP (the stale-cache case)."""
    other = tmp_path / "other"
    other_paths = {k: other / k for k in patched_paths}
    for path in other_paths.values():
        path.mkdir(parents=True)
    write_tick_zip(other_paths, FeedType.RV, DAY, tick_lines(DAY, 4))
    with recheck.isolated_paths(FeedType.RV, other / "iso"):
        from b3_data_collector.paths import PATHS_B3 as live
        (other / "iso" / "downloads" / FeedType.RV.config.zip_name_template.format(date=DAY)).write_bytes(
            (other_paths["rv_downloads"] / FeedType.RV.config.zip_name_template.format(date=DAY)).read_bytes()
        )
        assert run_pipeline(DAY, FeedType.RV, upload_to_s3=False, overwrite=True).results[0].succeeded
        built = live["rv_ticks"] / f"{DAY}.parquet"
        (archive / recheck.ticks_key(FeedType.RV, DAY)).write_bytes(built.read_bytes())


def test_marker_changed_mismatch_head_504_fails(archive, pair3, patched_paths, requests_mock, tmp_path):
    _mismatch_ticks(archive, patched_paths, tmp_path)
    mock_head(requests_mock, FeedType.RV, DAY, None, status=504)
    before = archive_files(archive)
    result = run()
    assert result.failed == [("rv", DAY)]
    assert archive_files(archive) == before
    assert heads(requests_mock) == []   # the baseline failed before any HEAD


def test_missing_marker_mismatch_head_504_fails(archive, patched_paths, requests_mock, tmp_path):
    archive_pair(patched_paths, FeedType.RV, DAY, 3)
    _mismatch_ticks(archive, patched_paths, tmp_path)
    mock_head(requests_mock, FeedType.RV, DAY, None, status=504)
    result = run()
    assert result.failed == [("rv", DAY)]
    assert heads(requests_mock) == []


def test_zip_rewritten_detected(archive, pair3, requests_mock, tmp_path):
    (archive / recheck.zip_key(FeedType.RV, DAY)).write_bytes(zip_bytes(tmp_path, FeedType.RV, DAY, 5))
    mock_head(requests_mock, FeedType.RV, DAY, zip_size(archive))
    assert run().failed == [("rv", DAY)]


def test_ticks_rewritten_detected(archive, pair3, patched_paths, requests_mock, tmp_path):
    _mismatch_ticks(archive, patched_paths, tmp_path)
    mock_head(requests_mock, FeedType.RV, DAY, zip_size(archive))
    assert run().failed == [("rv", DAY)]


def test_missing_artifact_fallback_detected(archive, client, patched_paths, requests_mock, tmp_path):
    """Archive has ZIP B, ticks gone; the normal pipeline re-uploads ticks from a stale cached ZIP A."""
    archive_pair(patched_paths, FeedType.RV, DAY, 3)            # local cache: ZIP A + ticks A
    fuller = zip_bytes(tmp_path, FeedType.RV, DAY, 8)
    (archive / recheck.zip_key(FeedType.RV, DAY)).write_bytes(fuller)  # archive ZIP B
    (archive / recheck.ticks_key(FeedType.RV, DAY)).unlink()
    run_pipeline(DAY, FeedType.RV, upload_to_s3=True)           # uploads ticks A next to ZIP B
    mock_head(requests_mock, FeedType.RV, DAY, len(fuller))     # B3 still serves B
    assert run().failed == [("rv", DAY)]


def test_replacement_then_overwrite_run_detected(archive, client, pair3, patched_paths, requests_mock, tmp_path):
    fuller = zip_bytes(tmp_path, FeedType.RV, DAY, 8)
    mock_head(requests_mock, FeedType.RV, DAY, len(fuller))
    mock_b3_get(requests_mock, FeedType.RV, DAY, fuller)
    assert run().replaced == [("rv", DAY)]
    # The normal local cache still has the old 3-row ZIP; an uploading overwrite run
    # rebuilds the ticks from it and uploads them next to the archived 8-row ZIP.
    assert run_pipeline(DAY, FeedType.RV, upload_to_s3=True, overwrite=True).results[0].succeeded
    assert run().failed == [("rv", DAY)]


@pytest.mark.parametrize("head_size", ["same", "unknown"])
def test_missing_marker_valid_baseline(archive, client, patched_paths, requests_mock, head_size):
    archive_pair(patched_paths, FeedType.RV, DAY, 3)
    if head_size == "same":
        mock_head(requests_mock, FeedType.RV, DAY, zip_size(archive))
    else:
        mock_head(requests_mock, FeedType.RV, DAY, None, status=504)
    result = run()
    assert (result.unchanged if head_size == "same" else result.unknown) == [("rv", DAY)]
    assert recheck.read_marker(client, BUCKET, FeedType.RV, DAY) is not None


@pytest.mark.parametrize("head_size", ["same", "unknown"])
def test_changed_marker_valid_baseline(archive, client, pair3, requests_mock, head_size):
    import os
    path = archive / recheck.ticks_key(FeedType.RV, DAY)
    os.utime(path, (path.stat().st_atime, path.stat().st_mtime + 60))
    old_marker = recheck.read_marker(client, BUCKET, FeedType.RV, DAY)
    if head_size == "same":
        mock_head(requests_mock, FeedType.RV, DAY, zip_size(archive))
    else:
        mock_head(requests_mock, FeedType.RV, DAY, None, status=504)
    result = run()
    assert (result.unchanged if head_size == "same" else result.unknown) == [("rv", DAY)]
    assert recheck.read_marker(client, BUCKET, FeedType.RV, DAY) != old_marker


def test_matching_marker_no_baseline_download(archive, pair3, requests_mock, monkeypatch):
    calls = []
    real_build = common.build_s3_client

    def recording_client():
        recorder = _Recorder(real_build())
        calls.append(recorder)
        return recorder

    monkeypatch.setattr(common, "build_s3_client", recording_client)
    mock_head(requests_mock, FeedType.RV, DAY, zip_size(archive))
    assert run().unchanged == [("rv", DAY)]
    canonical = {recheck.zip_key(FeedType.RV, DAY), recheck.ticks_key(FeedType.RV, DAY)}
    reads = [(m, k) for rec in calls for m, k in rec.calls if m in ("get_object", "download_file")]
    assert not [r for r in reads if r[1] in canonical]
    assert ("get_object", recheck.verified_key(FeedType.RV, DAY)) in reads


def test_refusal_with_missing_marker_writes_nothing(archive, patched_paths, requests_mock, tmp_path):
    archive_pair(patched_paths, FeedType.RV, DAY, 3)
    before = archive_files(archive)
    smaller = zip_bytes(tmp_path, FeedType.RV, DAY, 2)
    mock_head(requests_mock, FeedType.RV, DAY, len(smaller) + 7)
    mock_b3_get(requests_mock, FeedType.RV, DAY, smaller)
    result = run()
    assert result.refused == [("rv", DAY)]
    assert archive_files(archive) == before


def test_candidate_failure_with_missing_marker_writes_nothing(archive, patched_paths, requests_mock, tmp_path):
    archive_pair(patched_paths, FeedType.RV, DAY, 3)
    before = archive_files(archive)
    bad = zip_bytes(tmp_path, FeedType.RV, DAY, 1,
                    lines=[tick_line(reference_date=str(DAY), trade_date=str(DAY), price="x")])
    mock_head(requests_mock, FeedType.RV, DAY, len(bad) + 3)
    mock_b3_get(requests_mock, FeedType.RV, DAY, bad)
    result = run()
    assert result.failed == [("rv", DAY)]
    assert archive_files(archive) == before


@pytest.mark.parametrize("missing", ["zip", "ticks"])
def test_missing_object_skipped(archive, pair3, requests_mock, missing):
    key = recheck.zip_key(FeedType.RV, DAY) if missing == "zip" else recheck.ticks_key(FeedType.RV, DAY)
    (archive / key).unlink()
    result = run()
    assert result.checked == [] and result.failed == []
    assert heads(requests_mock) == []


def test_pending_date_not_rechecked_in_phase2(archive, client, staged, requests_mock, tmp_path):
    old, new = staged
    recheck.stage(client, BUCKET, FeedType.RV, DAY, old, new, TS)
    result = run()
    assert result.finished == [("rv", DAY)]
    assert heads(requests_mock) == []


def test_cleaned_pending_date_not_rechecked(archive, client, staged, requests_mock):
    old, new = staged
    recheck.stage(client, BUCKET, FeedType.RV, DAY, old, new, TS)
    (archive / recheck.pending_prefix(FeedType.RV, DAY) / "intent.json").unlink()
    result = run()
    assert result.finished == [] and result.checked == []
    assert heads(requests_mock) == []


def test_restart_finishes_pending_outside_window_without_b3(archive, client, patched_paths, requests_mock, tmp_path):
    old_day = TODAY - timedelta(days=40)
    while old_day.weekday() >= 5:
        old_day -= timedelta(days=1)
    archive_pair(patched_paths, FeedType.RV, old_day, 3)
    old = recheck.verify_pair(client, BUCKET, FeedType.RV, old_day, tmp_path / "w")
    mock_b3_get(requests_mock, FeedType.RV, old_day, zip_bytes(tmp_path, FeedType.RV, old_day, 6))
    new = recheck.build_candidate(FeedType.RV, old_day, tmp_path / "w")
    recheck.stage(client, BUCKET, FeedType.RV, old_day, old, new, TS)
    requests_mock.reset_mock()
    result = run()
    assert result.finished == [("rv", old_day)]
    assert recheck.object_sha256(client, BUCKET, recheck.zip_key(FeedType.RV, old_day)) == new.zip_sha
    assert requests_mock.call_count == 0


def test_window_is_weekdays_of_last_27_days(archive, patched_paths, requests_mock):
    expected = business_days_in_range(TODAY - timedelta(days=27), TODAY - timedelta(days=1))
    for day in expected:
        archive_pair(patched_paths, FeedType.RV, day, 2)
        mock_head(requests_mock, FeedType.RV, day, None, status=504)
    before = TODAY - timedelta(days=28)
    assert before.weekday() < 5
    archive_pair(patched_paths, FeedType.RV, before, 2)
    mock_head(requests_mock, FeedType.RV, before, None, status=504)
    run()
    assert sorted(heads(requests_mock)) == sorted(b3_get_url(FeedType.RV, d) for d in expected)


def test_only_allowed_keys_touched(archive, pair3, requests_mock, monkeypatch, tmp_path):
    calls = []
    real_build = common.build_s3_client

    def recording_client():
        recorder = _Recorder(real_build())
        calls.append(recorder)
        return recorder

    monkeypatch.setattr(common, "build_s3_client", recording_client)
    fuller = zip_bytes(tmp_path, FeedType.RV, DAY, 8)
    mock_head(requests_mock, FeedType.RV, DAY, len(fuller))
    mock_b3_get(requests_mock, FeedType.RV, DAY, fuller)
    assert run().replaced == [("rv", DAY)]
    assert any(m == "paginate" for rec in calls for m, _k in rec.calls)
    allowed = ("b3/bdi/tick_by_tick_", "b3/tick_by_tick/", "superseded/", "recheck/")
    for rec in calls:
        for method, key in rec.calls:
            if method == "get_paginator":
                continue
            if method == "paginate":
                assert key == "recheck/pending/", (method, key)
                continue
            assert key.startswith(allowed), (method, key)
            assert "trade_information_consolidated" not in key


def test_summary_line_format():
    result = recheck.RecheckResult(
        checked=[("rv", DAY), ("deriv", DAY)], replaced=[("rv", DAY)], refused=[("deriv", DAY)]
    )
    assert result.summary_line() == (
        "recheck: pending finished 0, checked 2, unchanged 0, unknown 0, "
        "replaced 1 (rv 2026-12-22), refused 1 (deriv 2026-12-22), failed 0 ()"
    )
    assert result.exit_failures() == 1


@pytest.mark.parametrize("outcome", ["replaced", "refused", "failed"])
def test_work_folder_emptied(archive, pair3, requests_mock, recheck_work, tmp_path, outcome):
    lines = None
    if outcome == "failed":
        lines = [tick_line(reference_date=str(DAY), trade_date=str(DAY), price="x")]
    rows = {"replaced": 8, "refused": 2, "failed": 1}[outcome]
    data = zip_bytes(tmp_path, FeedType.RV, DAY, rows, lines=lines)
    mock_head(requests_mock, FeedType.RV, DAY, len(data) + (0 if outcome == "replaced" else 1))
    mock_b3_get(requests_mock, FeedType.RV, DAY, data)
    result = run()
    assert getattr(result, outcome) == [("rv", DAY)]
    assert not recheck_work.exists()


# --- The same protocol on S3 (moto) ---



S3_BUCKET = "test-bucket"


@pytest.fixture
def s3(monkeypatch, patched_paths):
    # B3_STORAGE_DIR explicitly empty: Settings() would otherwise inherit it from the
    # environment or the repo's .env, and on the Dell7K that is the real archive.
    fake = Settings(
        AWS_ACCESS_KEY_ID="testing", AWS_SECRET_ACCESS_KEY="testing",
        AWS_S3_REGION="us-east-1", AWS_S3_BUCKET_B3=S3_BUCKET, B3_STORAGE_DIR="",
    )
    for module in (common, _downloader, _partitioner, pipeline):
        monkeypatch.setattr(module, "settings", fake)
    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=S3_BUCKET)
        client = common.build_s3_client()
        assert not isinstance(client, FolderClient)
        yield client


def s3_keys(client, prefix: str = "") -> list[str]:
    pages = client.get_paginator("list_objects_v2").paginate(Bucket=S3_BUCKET, Prefix=prefix)
    return sorted(item["Key"] for page in pages for item in page.get("Contents", []))


class TestS3Backend:
    def test_marker_round_trip(self, s3, patched_paths):
        archive_pair(patched_paths, FeedType.RV, DAY, 3)
        recheck.write_marker(s3, S3_BUCKET, FeedType.RV, DAY, "a" * 64, "b" * 64)
        marker = json.loads(json.dumps(recheck.read_marker(s3, S3_BUCKET, FeedType.RV, DAY)))
        assert recheck.marker_matches(
            marker,
            recheck.object_stat(s3, S3_BUCKET, recheck.zip_key(FeedType.RV, DAY)),
            recheck.object_stat(s3, S3_BUCKET, recheck.ticks_key(FeedType.RV, DAY)),
        )

    def test_stage_finish_and_list(self, s3, patched_paths, requests_mock, tmp_path):
        archive_pair(patched_paths, FeedType.RV, DAY, 3)
        old = recheck.verify_pair(s3, S3_BUCKET, FeedType.RV, DAY, tmp_path / "w")
        mock_b3_get(requests_mock, FeedType.RV, DAY, zip_bytes(tmp_path, FeedType.RV, DAY, 6))
        new = recheck.build_candidate(FeedType.RV, DAY, tmp_path / "w")
        recheck.stage(s3, S3_BUCKET, FeedType.RV, DAY, old, new, TS)
        assert recheck.list_pending(s3, S3_BUCKET) == {
            (FeedType.RV, DAY): frozenset({"candidate.zip", "candidate.parquet", "intent.json"})
        }
        assert finish_listed(s3, S3_BUCKET, FeedType.RV, DAY, tmp_path / "f") == "finished"
        assert recheck.object_sha256(s3, S3_BUCKET, recheck.zip_key(FeedType.RV, DAY)) == new.zip_sha
        assert recheck.object_sha256(
            s3, S3_BUCKET, recheck.superseded_key(TS, recheck.zip_key(FeedType.RV, DAY))
        ) == old.zip_sha
        assert s3_keys(s3, "recheck/pending/") == []

    def test_crash_after_ticks_publish_then_run_recheck(self, s3, patched_paths, requests_mock, tmp_path):
        archive_pair(patched_paths, FeedType.RV, DAY, 3)
        old = recheck.verify_pair(s3, S3_BUCKET, FeedType.RV, DAY, tmp_path / "w")
        mock_b3_get(requests_mock, FeedType.RV, DAY, zip_bytes(tmp_path, FeedType.RV, DAY, 6))
        new = recheck.build_candidate(FeedType.RV, DAY, tmp_path / "w")
        dying = common.build_s3_client()
        crash_after(dying, _WRITES.index("ticks_publish") + 1)
        with pytest.raises(_Crash):
            recheck.stage(dying, S3_BUCKET, FeedType.RV, DAY, old, new, TS)
            finish_listed(dying, S3_BUCKET, FeedType.RV, DAY, tmp_path / "f")
        requests_mock.reset_mock()
        assert s3_keys(s3, "recheck/pending/") == [
            "recheck/pending/rv/2026-12-22/" + name for name in ("candidate.parquet", "candidate.zip", "intent.json")
        ]
        result = recheck.run_recheck(TODAY)
        assert result.finished == [("rv", DAY)]
        assert recheck.object_sha256(s3, S3_BUCKET, recheck.zip_key(FeedType.RV, DAY)) == new.zip_sha
        assert s3_keys(s3, "recheck/pending/") == []
        assert result.exit_failures() == 0


# --- Review round 1: recovery edge cases ---

@pytest.fixture
def identical(archive, client, patched_paths, requests_mock, tmp_path):
    """B3's GET returned the archived ZIP's exact bytes: the candidate ZIP sha == the old one."""
    archive_pair(patched_paths, FeedType.RV, DAY, 3)
    old = recheck.verify_pair(client, BUCKET, FeedType.RV, DAY, tmp_path / "w")
    mock_b3_get(requests_mock, FeedType.RV, DAY, (archive / recheck.zip_key(FeedType.RV, DAY)).read_bytes())
    new = recheck.build_candidate(FeedType.RV, DAY, tmp_path / "w")
    assert new.zip_sha == old.zip_sha
    requests_mock.reset_mock()
    return old, new


@pytest.mark.parametrize("n", range(1, len(_WRITES) + 1))
def test_identical_candidate_zip_recovers(archive, client, identical, tmp_path, n):
    old, new = identical
    dying = common.build_s3_client()
    crash_after(dying, n)
    try:
        recheck.stage(dying, BUCKET, FeedType.RV, DAY, old, new, TS)
        finish_listed(dying, BUCKET, FeedType.RV, DAY, tmp_path / "f1")
    except _Crash:
        pass
    had_intent = "intent.json" in pending_files(archive)
    outcome = finish_listed(client, BUCKET, FeedType.RV, DAY, tmp_path / "f2")
    if had_intent:
        assert outcome == "finished"
        assert canonical_shas(client) == (old.zip_sha, new.ticks_sha)
    assert pending_files(archive) == []


def test_identical_candidate_not_staged(archive, client, pair3, requests_mock, tmp_path):
    original = (archive / recheck.zip_key(FeedType.RV, DAY)).read_bytes()
    mock_head(requests_mock, FeedType.RV, DAY, len(original) + 5)   # HEAD says changed
    mock_b3_get(requests_mock, FeedType.RV, DAY, original)          # GET returns the same bytes
    before = {k: v for k, v in archive_files(archive).items() if not k.startswith("recheck/verified/")}
    result = run()
    assert result.unchanged == [("rv", DAY)] and result.replaced == []
    after = {k: v for k, v in archive_files(archive).items() if not k.startswith("recheck/verified/")}
    assert after == before


@pytest.mark.parametrize("payload", [b"null", b"[]", b'"x"', b"{not json"])
def test_present_invalid_intent_fails_without_cleanup(archive, client, staged, tmp_path, payload):
    old, new = staged
    recheck.stage(client, BUCKET, FeedType.RV, DAY, old, new, TS)
    (archive / recheck.pending_prefix(FeedType.RV, DAY) / "intent.json").write_bytes(payload)
    with pytest.raises(recheck.RecheckError):
        finish_listed(client, BUCKET, FeedType.RV, DAY, tmp_path / "f")
    assert pending_files(archive) == ["candidate.parquet", "candidate.zip", "intent.json"]


@pytest.mark.parametrize("payload", [b"null", b"[]", b"{not json"])
def test_corrupt_marker_means_full_check(archive, client, pair3, requests_mock, payload):
    (archive / recheck.verified_key(FeedType.RV, DAY)).write_bytes(payload)
    mock_head(requests_mock, FeedType.RV, DAY, zip_size(archive))
    assert run().unchanged == [("rv", DAY)]
    assert recheck.read_marker(client, BUCKET, FeedType.RV, DAY)["zip"]["sha256"] == pair3.zip_sha


def test_listed_intent_unreadable_fails_closed(archive, client, staged, monkeypatch, tmp_path):
    """The mount flickers: the intent is listed, then reads as missing. Nothing is deleted."""
    old, new = staged
    recheck.stage(client, BUCKET, FeedType.RV, DAY, old, new, TS)
    real_get = client.get_object

    def flaky_get(**kwargs):
        if kwargs["Key"].endswith("intent.json"):
            raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "gone"}}, "GetObject")
        return real_get(**kwargs)

    monkeypatch.setattr(client, "get_object", flaky_get)
    with pytest.raises(recheck.RecheckError):
        finish_listed(client, BUCKET, FeedType.RV, DAY, tmp_path / "f")
    assert pending_files(archive) == ["candidate.parquet", "candidate.zip", "intent.json"]


def test_stage_rejects_fewer_rows(archive, client, staged):
    old, new = staged
    with pytest.raises(recheck.RecheckError):
        recheck.stage(client, BUCKET, FeedType.RV, DAY, old, replace(new, rows=old.rows - 1), TS)
    assert not (archive / "superseded").exists()
    assert pending_files(archive) == []


def test_intent_with_fewer_rows_rejected(archive, client, staged, tmp_path):
    old, new = staged
    recheck.stage(client, BUCKET, FeedType.RV, DAY, old, new, TS)
    path = archive / recheck.pending_prefix(FeedType.RV, DAY) / "intent.json"
    intent = json.loads(path.read_text())
    intent["new_rows"] = intent["old_rows"] - 1
    path.write_text(json.dumps(intent))
    before = archive_files(archive)
    with pytest.raises(recheck.RecheckError):
        finish_listed(client, BUCKET, FeedType.RV, DAY, tmp_path / "f")
    assert archive_files(archive) == before


def test_stale_candidate_in_workdir_is_not_reused(archive, patched_paths, requests_mock, monkeypatch, tmp_path):
    """Cleanup of the work folder failed: an earlier candidate ZIP is still there."""
    workdir = tmp_path / "w"
    stale_dir = workdir / "candidate" / "rv" / "downloads"
    stale_dir.mkdir(parents=True)
    stale = stale_dir / FeedType.RV.config.zip_name_template.format(date=DAY)
    stale.write_bytes(zip_bytes(tmp_path, FeedType.RV, DAY, 2))
    monkeypatch.setattr(recheck.shutil, "rmtree", lambda *a, **k: None)
    fuller = zip_bytes(tmp_path, FeedType.RV, DAY, 9)
    mock_b3_get(requests_mock, FeedType.RV, DAY, fuller)
    try:
        pair = recheck.build_candidate(FeedType.RV, DAY, workdir)
    except recheck.RecheckError:
        return   # refusing is fine
    assert pair.zip_sha == hashlib.sha256(fuller).hexdigest()   # or it really fetched B3's file


def test_candidate_build_requires_a_real_download(archive, patched_paths, requests_mock, monkeypatch, tmp_path):
    """A skipped download stage (an existing local ZIP) is not a fresh copy of B3's file."""
    from b3_data_collector.tick_by_tick import pipeline as pipeline_module
    from b3_data_collector.tick_by_tick._models import StageStatus

    real = pipeline_module.run_pipeline

    def skipped_download(*args, **kwargs):
        result = real(*args, **kwargs)
        result.results[0] = replace(result.results[0], download=StageStatus.SKIPPED)
        return result

    monkeypatch.setattr(pipeline_module, "run_pipeline", skipped_download)
    mock_b3_get(requests_mock, FeedType.RV, DAY, zip_bytes(tmp_path, FeedType.RV, DAY, 4))
    with pytest.raises(recheck.RecheckError):
        recheck.build_candidate(FeedType.RV, DAY, tmp_path / "w")


# --- Review round 2 ---

def _recording(monkeypatch):
    calls = []
    real_build = common.build_s3_client

    def recording_client():
        recorder = _Recorder(real_build())
        calls.append(recorder)
        return recorder

    monkeypatch.setattr(common, "build_s3_client", recording_client)
    return calls


def test_listed_intent_unreadable_in_run_changes_nothing(archive, client, staged, monkeypatch, requests_mock):
    """The listing shows intent.json, the read says NoSuchKey: fail the date, write nothing, skip Phase 2."""
    old, new = staged
    recheck.stage(client, BUCKET, FeedType.RV, DAY, old, new, TS)
    before = archive_files(archive)
    real_build = common.build_s3_client

    def flaky_client():
        inner = real_build()
        real_get = inner.get_object

        def get_object(**kwargs):
            if kwargs["Key"].endswith("intent.json"):
                raise ClientError({"Error": {"Code": "NoSuchKey", "Message": "gone"}}, "GetObject")
            return real_get(**kwargs)

        inner.get_object = get_object
        return inner

    monkeypatch.setattr(common, "build_s3_client", flaky_client)
    result = run()
    assert result.failed == [("rv", DAY)] and result.checked == []
    assert archive_files(archive) == before
    assert heads(requests_mock) == []


def test_orphan_cleanup_needs_a_valid_canonical_pair(archive, client, staged, tmp_path):
    """No intent, but the canonical pair doesn't verify: keep the staged files for a human."""
    old, new = staged
    recheck.stage(client, BUCKET, FeedType.RV, DAY, old, new, TS)
    (archive / recheck.pending_prefix(FeedType.RV, DAY) / "intent.json").unlink()
    rewrite_ticks_footer(archive, FeedType.RV, DAY, {"source_zip_sha256": "e" * 64})
    with pytest.raises(recheck.RecheckError):
        finish_listed(client, BUCKET, FeedType.RV, DAY, tmp_path / "f")
    assert pending_files(archive) == ["candidate.parquet", "candidate.zip"]


@pytest.mark.parametrize("case", ["orphan", "unreadable"])
def test_phase1_lists_only_the_pending_root(archive, client, staged, monkeypatch, requests_mock, case):
    old, new = staged
    recheck.stage(client, BUCKET, FeedType.RV, DAY, old, new, TS)
    intent = archive / recheck.pending_prefix(FeedType.RV, DAY) / "intent.json"
    if case == "orphan":
        intent.unlink()
    else:
        intent.write_bytes(b"null")
    calls = _recording(monkeypatch)
    run()
    listed = [key for rec in calls for method, key in rec.calls if method == "paginate"]
    assert listed and set(listed) == {"recheck/pending/"}


@pytest.mark.parametrize("tamper", ["ticks_unchanged", "zip_unchanged", "rows_overstated"])
def test_contradictory_intent_publishes_nothing(archive, client, staged, tmp_path, tamper):
    old, new = staged
    recheck.stage(client, BUCKET, FeedType.RV, DAY, old, new, TS)
    path = archive / recheck.pending_prefix(FeedType.RV, DAY) / "intent.json"
    intent = json.loads(path.read_text())
    if tamper == "ticks_unchanged":      # the 6-row ZIP would sit next to the 3-row ticks
        intent["new_ticks_sha"] = intent["old_ticks_sha"]
    elif tamper == "zip_unchanged":      # the 6-row ticks would sit next to the 3-row ZIP
        intent["new_zip_sha"] = intent["old_zip_sha"]
    else:
        intent["new_rows"] += 1
    path.write_text(json.dumps(intent))
    before = archive_files(archive)
    with pytest.raises(recheck.RecheckError):
        finish_listed(client, BUCKET, FeedType.RV, DAY, tmp_path / "f")
    assert archive_files(archive) == before


def test_real_zip_ticks_mismatch_message_has_both_counts(archive, client, patched_paths, tmp_path):
    archive_pair(patched_paths, FeedType.RV, DAY, 3)
    other = tmp_path / "other"
    other_paths = {k: other / k for k in patched_paths}
    for path in other_paths.values():
        path.mkdir(parents=True)
    write_tick_zip(other_paths, FeedType.RV, DAY, tick_lines(DAY, 4))
    (archive / recheck.zip_key(FeedType.RV, DAY)).write_bytes(
        (other_paths["rv_downloads"] / FeedType.RV.config.zip_name_template.format(date=DAY)).read_bytes()
    )
    with pytest.raises(recheck.RecheckError) as exc_info:
        recheck.verify_pair(client, BUCKET, FeedType.RV, DAY, tmp_path / "w")
    assert "footer rows 3, footer source rows 3, parquet rows 3" in str(exc_info.value)


@pytest.mark.parametrize(
    "bad",
    [
        {"zip": {"sha256": "a" * 64, "size": "SIZE", "last_modified": "LM"}},        # ticks missing
        {"zip": "ZIP", "ticks": "TICKS", "extra": 1},
        {"zip": {"size": "SIZE", "last_modified": "LM"}, "ticks": "TICKS"},          # no sha
        {"zip": {"sha256": "nothex", "size": "SIZE", "last_modified": "LM"}, "ticks": "TICKS"},
        {"zip": {"sha256": "a" * 64, "size": "FLOAT", "last_modified": "LM"}, "ticks": "TICKS"},
        {"zip": {"sha256": "a" * 64, "size": "BOOL", "last_modified": "LM"}, "ticks": "TICKS"},
        {"zip": {"sha256": "a" * 64, "size": "INF", "last_modified": "LM"}, "ticks": "TICKS"},
    ],
    ids=["missing_entry", "extra_key", "no_sha", "bad_sha", "float_size", "bool_size", "inf_size"],
)
def test_malformed_marker_never_matches(bad):
    zip_stat, ticks_stat = (10, "2026-12-22T10:00:00+00:00"), (1, "2026-12-22T10:00:01+00:00")
    good_ticks = {"sha256": "b" * 64, "size": ticks_stat[0], "last_modified": ticks_stat[1]}
    sizes = {"SIZE": zip_stat[0], "FLOAT": zip_stat[0] + 0.5 - 0.5 + 0.0, "BOOL": True, "INF": float("inf")}

    def fill(value):
        if value == "TICKS":
            return good_ticks
        if value == "ZIP":
            return {"sha256": "a" * 64, "size": zip_stat[0], "last_modified": zip_stat[1]}
        if isinstance(value, dict):
            return {k: (sizes.get(v, v) if k == "size" else zip_stat[1] if v == "LM" else v)
                    for k, v in value.items()}
        return value

    marker = {k: fill(v) for k, v in bad.items()}
    assert not recheck.marker_matches(marker, zip_stat, ticks_stat)
    valid = {"zip": fill("ZIP"), "ticks": good_ticks}
    assert recheck.marker_matches(valid, zip_stat, ticks_stat)


# --- Review round 3 ---

def test_local_change_after_validation_is_not_published(archive, client, staged, monkeypatch, tmp_path):
    """The local final ticks change between check_pair and the upload: nothing canonical is written."""
    old, new = staged
    recheck.stage(client, BUCKET, FeedType.RV, DAY, old, new, TS)
    workdir = tmp_path / "f"
    final_ticks = workdir / "pending" / "rv" / str(DAY) / "final" / Path(recheck.ticks_key(FeedType.RV, DAY)).name
    backup_ticks = recheck.superseded_key(TS, recheck.ticks_key(FeedType.RV, DAY))
    real_get = client.get_object

    def get_object(**kwargs):
        if kwargs["Key"] == backup_ticks and final_ticks.exists():
            final_ticks.write_bytes(old.ticks_local.read_bytes())   # back to the 3-row ticks
        return real_get(**kwargs)

    monkeypatch.setattr(client, "get_object", get_object)
    before = archive_files(archive)
    with pytest.raises(recheck.RecheckError):
        finish_listed(client, BUCKET, FeedType.RV, DAY, workdir)
    assert archive_files(archive) == before


def test_put_verified_refuses_a_local_file_that_changed(archive, client, tmp_path):
    local = tmp_path / "x.bin"
    local.write_bytes(b"after")
    with pytest.raises(recheck.RecheckError):
        recheck.put_verified(client, BUCKET, "recheck/x.bin", local, must_not_exist=True,
                             sha=hashlib.sha256(b"before").hexdigest())
    assert not (archive / "recheck/x.bin").exists()
