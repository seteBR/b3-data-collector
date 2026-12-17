# tests/test_folder_backend.py

"""
Integration tests for the folder storage backend (``B3_STORAGE_DIR``).

These run the real call sites — the shared upload/download helpers,
retention, backfill, the reader and the inventory script — against a
``FolderClient`` on a temp directory, to prove they work unchanged.
"""

from __future__ import annotations

import sys
from dataclasses import replace
from datetime import date

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from b3_data_collector import common
from b3_data_collector._folder_client import FolderClient
from b3_data_collector.common import (
    StageStatus,
    download_bytes_from_s3,
    require_s3_bucket,
    upload_bytes_to_s3,
    upload_file_to_s3,
)
from b3_data_collector.config import Settings
from b3_data_collector.reader import _client as reader_client
from b3_data_collector.tick_by_tick import backfill
from b3_data_collector.tick_by_tick._feed import FeedType
from b3_data_collector.tick_by_tick._partitioner import _build_s3_key_ticks
from tests.scripts.test_s3_inventory import s3_inventory
from tests.tick_by_tick.test_retention import OLD_DATE, _prune, _write, _zip_name

TRADE_DATE = date(2026, 6, 30)


@pytest.fixture
def archive(tmp_path, monkeypatch):
    root = tmp_path / "archive"
    root.mkdir()
    monkeypatch.setattr(common, "settings", replace(common.settings, B3_STORAGE_DIR=str(root)))
    return root


def _archive_key(root, key: str, data: bytes = b"") -> None:
    path = root / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


# --- Backend selection ---

def test_suite_default_is_not_folder():
    assert not isinstance(common.build_s3_client(), FolderClient)


def test_build_client_selects_folder(archive):
    client = common.build_s3_client()
    assert isinstance(client, FolderClient)
    assert client.root == archive


def test_require_bucket_relaxed_with_folder(archive):
    assert require_s3_bucket("") == ""


def test_require_bucket_still_required_without_folder():
    with pytest.raises(ValueError):
        require_s3_bucket("")


# --- Shared upload/download helpers ---

def test_upload_then_download_round_trip(archive):
    assert upload_bytes_to_s3(b"abc", "", "b3/x.csv", "text/csv") == StageStatus.SUCCESS
    assert download_bytes_from_s3("", "b3/x.csv") == b"abc"


def test_upload_twice_skips(archive):
    upload_bytes_to_s3(b"abc", "", "b3/x.csv", "text/csv")
    status = upload_bytes_to_s3(b"zzz", "", "b3/x.csv", "text/csv", overwrite=False)
    assert status == StageStatus.SKIPPED
    assert (archive / "b3/x.csv").read_bytes() == b"abc"


def test_upload_fails_cleanly_when_root_missing(archive, tmp_path):
    local = tmp_path / "local.zip"
    local.write_bytes(b"zip")
    archive.rmdir()

    status = upload_file_to_s3(local, "", "b3/y.zip", overwrite=True)

    assert status == StageStatus.FAILED
    assert not archive.exists()
    assert local.exists()


def test_download_missing_raises_file_not_found(archive):
    with pytest.raises(FileNotFoundError):
        download_bytes_from_s3("", "b3/none.csv")


def test_reader_reads_ticks_from_folder(archive):
    key = _build_s3_key_ticks(FeedType.RV.config.s3_prefix_ticks, TRADE_DATE)
    _archive_key(archive, key, b"parquet-bytes")
    assert reader_client.fetch_tick_by_tick_bytes(FeedType.RV, TRADE_DATE) == b"parquet-bytes"


# --- Retention ---

def _archive_rv(root, trade_date: date) -> None:
    cfg = FeedType.RV.config
    _archive_key(root, cfg.s3_prefix + _zip_name(FeedType.RV, trade_date))
    _archive_key(root, _build_s3_key_ticks(cfg.s3_prefix_ticks, trade_date))


def test_retention_deletes_confirmed_and_keeps_unconfirmed(archive, patched_paths):
    unconfirmed_date = date(2026, 10, 23)
    old_zip   = _write(patched_paths["rv_downloads"], _zip_name(FeedType.RV, OLD_DATE))
    old_ticks = _write(patched_paths["rv_ticks"], f"{OLD_DATE}.parquet")
    kept_zip  = _write(patched_paths["rv_downloads"], _zip_name(FeedType.RV, unconfirmed_date))
    _archive_rv(archive, OLD_DATE)

    result = _prune()

    assert not old_zip.exists()
    assert not old_ticks.exists()
    assert kept_zip.exists()
    assert result.deleted == 2


def test_retention_keeps_files_when_root_missing(archive, patched_paths):
    old_zip   = _write(patched_paths["rv_downloads"], _zip_name(FeedType.RV, OLD_DATE))
    old_ticks = _write(patched_paths["rv_ticks"], f"{OLD_DATE}.parquet")
    archive.rmdir()  # the NAS share is not mounted

    result = _prune()

    assert old_zip.exists()
    assert old_ticks.exists()
    assert result.deleted == 0
    assert result.errors > 0


# --- Backfill ---

def test_backfill_lists_dates_and_reads_schema(archive, tmp_path):
    cfg = FeedType.RV.config
    _archive_key(archive, cfg.s3_prefix + _zip_name(FeedType.RV, TRADE_DATE))
    key = _build_s3_key_ticks(cfg.s3_prefix_ticks, TRADE_DATE)
    table = pa.table({"x": [1, 2, 3]}).replace_schema_metadata({b"k": b"v"})
    local = tmp_path / "t.parquet"
    pq.write_table(table, local)
    _archive_key(archive, key, local.read_bytes())

    client = common.build_s3_client()

    assert backfill.list_archived_dates(client, "", FeedType.RV) == [TRADE_DATE]
    assert backfill._read_remote_schema(client, "", key).metadata[b"k"] == b"v"
    assert backfill._read_remote_schema(client, "", key + ".missing") is None


# --- Inventory script ---

class _Reached(Exception):
    pass


def _inventory_main(monkeypatch, storage_dir: str) -> None:
    def _stop(*_args, **_kwargs):
        raise _Reached

    monkeypatch.setattr(sys, "argv", ["s3_inventory"])
    monkeypatch.setattr(
        s3_inventory, "settings", Settings(AWS_S3_BUCKET_B3="", B3_STORAGE_DIR=storage_dir)
    )
    monkeypatch.setattr(s3_inventory, "build_inventory", _stop)
    s3_inventory.main()


def test_inventory_guard_allows_empty_bucket_with_folder(archive, monkeypatch):
    with pytest.raises(_Reached):
        _inventory_main(monkeypatch, str(archive))


def test_inventory_guard_still_requires_bucket_without_folder(monkeypatch):
    with pytest.raises(SystemExit):
        _inventory_main(monkeypatch, "")


# --- Upstream 0.5 APIs on the folder backend (merge of upstream 1b3bd31) ---

def test_download_to_file_streams_from_folder(archive, tmp_path):
    _archive_key(archive, "b3/bdi/reports/x/Report/year=2026/2026-06-30.csv", b"a;b\n1;2\n")

    fetched = reader_client.download_to_file(
        "b3/bdi/reports/x/Report/year=2026/2026-06-30.csv", tmp_path / "out" / "r.csv"
    )

    assert fetched.path.read_bytes() == b"a;b\n1;2\n"
    assert fetched.size_bytes == 8
    assert fetched.sha256 == __import__("hashlib").sha256(b"a;b\n1;2\n").hexdigest()


def test_tick_schema_reads_footer_from_folder(archive):
    key = _build_s3_key_ticks(FeedType.DERIV.config.s3_prefix_ticks, TRADE_DATE)
    path = archive / key
    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.table({"price": [1.0, 2.0], "symbol": ["WINZ26", "WINZ26"]}), path)

    schema = reader_client.fetch_tick_by_tick_schema(FeedType.DERIV, TRADE_DATE)

    assert schema.names == ["price", "symbol"]


def test_if_match_fails_after_the_object_is_replaced(archive):
    from botocore.exceptions import ClientError

    client = FolderClient(archive)
    _archive_key(archive, "k/obj.bin", b"first")
    etag = client.get_object(Bucket="", Key="k/obj.bin", Range="bytes=-2")["ETag"]
    assert client.get_object(Bucket="", Key="k/obj.bin", IfMatch=etag)["Body"].read() == b"first"

    client.upload_fileobj(Fileobj=__import__("io").BytesIO(b"second!"), Bucket="", Key="k/obj.bin")

    with pytest.raises(ClientError) as info:
        client.get_object(Bucket="", Key="k/obj.bin", IfMatch=etag)
    assert info.value.response["Error"]["Code"] == "PreconditionFailed"


def test_yearly_archive_writes_to_folder_and_refuses_a_new_version(archive, tmp_path):
    from datetime import datetime, timezone
    from pathlib import Path

    from b3_data_collector.bdi._yearly_archive import (
        YearlyArchiveError,
        archive_year,
        build_manifest_key,
        build_yearly_key,
    )
    from b3_data_collector.bdi._yearly_content import DI_OVER_YEARLY

    fixtures = Path(__file__).parent / "fixtures" / "bdi"
    year_2026 = (fixtures / "DIover-yearly-2026-partial.csv").read_bytes()
    client = FolderClient(archive)
    csv_file = archive / build_yearly_key(DI_OVER_YEARLY, 2026)

    def run(content, **kwargs):
        return archive_year(
            DI_OVER_YEARLY, 2026, client=client, bucket="", rejected_dir=tmp_path / "rejected",
            fetch=lambda *a, **k: content, now=datetime(2026, 12, 13, 10, tzinfo=timezone.utc),
            **kwargs,
        )

    assert run(year_2026).status is StageStatus.SUCCESS
    assert csv_file.read_bytes() == year_2026
    assert (archive / build_manifest_key(DI_OVER_YEARLY, 2026)).exists()

    # A new version would replace the only copy: refused, file unchanged.
    newer = year_2026 + b"\n14/12/2026;3;2900000;13,65;1,00050788;13,65"
    with pytest.raises(YearlyArchiveError, match="versioning"):
        run(newer, new_version=True)
    assert csv_file.read_bytes() == year_2026
