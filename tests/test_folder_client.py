# tests/test_folder_client.py

"""
Unit tests for _folder_client.py — the S3 client subset on a local folder.

The call sites only know boto3's API and its ``ClientError`` codes, so
these tests pin both: the payloads that come back, and the error codes
raised for a missing object, a missing root, and any other I/O failure.
"""

from __future__ import annotations

import errno
import io
import os

import pytest
from botocore.exceptions import ClientError

from b3_data_collector import _folder_client
from b3_data_collector._folder_client import TMP_PREFIX, FolderClient

BUCKET = "ignored"


@pytest.fixture
def root(tmp_path):
    path = tmp_path / "archive"
    path.mkdir()
    return path


@pytest.fixture
def client(root):
    return FolderClient(root)


def _code(exc_info) -> str:
    return exc_info.value.response["Error"]["Code"]


def _put(client: FolderClient, key: str, data: bytes) -> None:
    client.upload_fileobj(Fileobj=io.BytesIO(data), Bucket=BUCKET, Key=key)


def _list(client: FolderClient, prefix: str) -> list[dict]:
    paginator = client.get_paginator("list_objects_v2")
    return list(paginator.paginate(Bucket=BUCKET, Prefix=prefix))


def _keys(client: FolderClient, prefix: str) -> list[str]:
    return [item["Key"] for page in _list(client, prefix) for item in page.get("Contents", [])]


# --- Round trips ---

def test_upload_fileobj_then_get_object_round_trip(client, root):
    client.upload_fileobj(
        Fileobj   = io.BytesIO(b"abc"),
        Bucket    = BUCKET,
        Key       = "b3/x/2026-06-30.csv",
        ExtraArgs = {"ContentType": "text/csv"},
    )
    body = client.get_object(Bucket=BUCKET, Key="b3/x/2026-06-30.csv")["Body"]
    assert body.read() == b"abc"
    assert (root / "b3/x/2026-06-30.csv").read_bytes() == b"abc"


def test_upload_file_and_download_file(client, tmp_path):
    source = tmp_path / "source.zip"
    source.write_bytes(b"zip-bytes")
    client.upload_file(Filename=str(source), Bucket=BUCKET, Key="b3/a/source.zip")

    target = tmp_path / "out" / "copy.zip"
    target.parent.mkdir()
    client.download_file(Bucket=BUCKET, Key="b3/a/source.zip", Filename=str(target))
    assert target.read_bytes() == b"zip-bytes"


def test_head_object_existing_returns(client):
    _put(client, "b3/x.csv", b"abc")
    assert client.head_object(Bucket=BUCKET, Key="b3/x.csv") == {}


# --- Missing objects ---

def test_head_object_missing_raises_404(client):
    with pytest.raises(ClientError) as exc_info:
        client.head_object(Bucket=BUCKET, Key="b3/none.csv")
    assert _code(exc_info) == "404"


def test_get_object_missing_raises_nosuchkey(client):
    with pytest.raises(ClientError) as exc_info:
        client.get_object(Bucket=BUCKET, Key="b3/none.csv")
    assert _code(exc_info) == "NoSuchKey"


def test_download_file_missing_raises_nosuchkey(client, tmp_path):
    with pytest.raises(ClientError) as exc_info:
        client.download_file(Bucket=BUCKET, Key="b3/none.csv", Filename=str(tmp_path / "x"))
    assert _code(exc_info) == "NoSuchKey"


# --- Ranged GET ---

def test_get_object_suffix_range(client):
    _put(client, "b3/f.parquet", b"0123456789")
    body = client.get_object(Bucket=BUCKET, Key="b3/f.parquet", Range="bytes=-4")["Body"]
    assert body.read() == b"6789"


def test_get_object_suffix_range_larger_than_file(client):
    _put(client, "b3/f.parquet", b"0123456789")
    body = client.get_object(Bucket=BUCKET, Key="b3/f.parquet", Range="bytes=-100")["Body"]
    assert body.read() == b"0123456789"


def test_get_object_unsupported_range_raises_value_error(client):
    _put(client, "b3/f.parquet", b"0123456789")
    with pytest.raises(ValueError):
        client.get_object(Bucket=BUCKET, Key="b3/f.parquet", Range="bytes=0-3")


# --- Root and I/O failures ---

def test_missing_root_raises_internal_error_and_creates_nothing(tmp_path):
    absent = tmp_path / "absent"
    client = FolderClient(absent)
    source = tmp_path / "source.zip"
    source.write_bytes(b"x")

    calls = [
        lambda: client.head_object(Bucket=BUCKET, Key="b3/x"),
        lambda: client.upload_file(Filename=str(source), Bucket=BUCKET, Key="b3/x"),
        lambda: client.upload_fileobj(Fileobj=io.BytesIO(b"x"), Bucket=BUCKET, Key="b3/x"),
        lambda: client.get_object(Bucket=BUCKET, Key="b3/x"),
        lambda: client.download_file(Bucket=BUCKET, Key="b3/x", Filename=str(tmp_path / "d")),
        lambda: _list(client, ""),
    ]
    for call in calls:
        with pytest.raises(ClientError) as exc_info:
            call()
        assert _code(exc_info) == "InternalError"
    assert not absent.exists()


def test_other_oserror_maps_to_internal_error(client, root, monkeypatch):
    def _eio(*_args, **_kwargs):
        raise OSError(errno.EIO, "eio")

    monkeypatch.setattr(_folder_client.os, "replace", _eio)
    with pytest.raises(ClientError) as exc_info:
        _put(client, "b3/x/y.csv", b"abc")
    assert _code(exc_info) == "InternalError"
    assert not (root / "b3/x/y.csv").exists()
    assert not [p for p in (root / "b3/x").iterdir() if p.name.startswith(TMP_PREFIX)]


def test_temp_files_are_invisible(client, root):
    (root / "b3/x").mkdir(parents=True)
    (root / "b3/x" / (TMP_PREFIX + "abc")).write_bytes(b"partial")

    with pytest.raises(ClientError) as exc_info:
        client.head_object(Bucket=BUCKET, Key="b3/x/" + TMP_PREFIX + "abc")
    assert _code(exc_info) == "404"
    assert not [key for key in _keys(client, "b3/") if TMP_PREFIX in key]


# --- Listing ---

def test_paginate_lists_recursively_with_string_prefix(client):
    _put(client, "b3/a/1.zip", b"123")
    _put(client, "b3/a/sub/2.zip", b"x")
    _put(client, "b3/ab/3.zip", b"x")
    _put(client, "other/4.zip", b"x")

    assert _keys(client, "b3/a") == ["b3/a/1.zip", "b3/a/sub/2.zip", "b3/ab/3.zip"]
    assert _list(client, "b3/a")[0]["Contents"][0]["Size"] == 3
    assert _keys(client, "b3/a/") == ["b3/a/1.zip", "b3/a/sub/2.zip"]


def test_paginate_missing_prefix_returns_empty_page(client):
    assert _list(client, "nope/") == [{}]


def test_get_paginator_rejects_other_operations(client):
    with pytest.raises(ValueError):
        client.get_paginator("list_buckets")


# --- Key safety ---

@pytest.mark.parametrize("key", ["../x", "/etc/x"])
def test_key_escaping_root_is_rejected(client, root, key):
    with pytest.raises(ValueError):
        client.head_object(Bucket=BUCKET, Key=key)
    with pytest.raises(ValueError):
        _put(client, key, b"x")
    assert not (root.parent / "x").exists()


# --- Final-review fixes: root never recreated, every OSError mapped ---

def test_root_vanishing_after_check_is_not_recreated(client, root, monkeypatch):
    # The share unmounts between the root check and the write.
    monkeypatch.setattr(FolderClient, "_require_root", lambda self, operation: None)
    root.rmdir()

    with pytest.raises(ClientError) as exc_info:
        _put(client, "b3/x/y.csv", b"abc")
    assert _code(exc_info) == "InternalError"
    assert not root.exists()


@pytest.fixture
def stat_eio(root, monkeypatch):
    """Make os.stat fail with EIO for anything under the archive root."""
    real_stat = os.stat

    def _stat(path, *args, **kwargs):
        if str(path).startswith(str(root) + os.sep):  # below the root, not the root
            raise OSError(errno.EIO, "eio", str(path))
        return real_stat(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", _stat)


def test_stat_error_on_object_is_internal_error_not_missing(client, stat_eio):
    for call in (
        lambda: client.head_object(Bucket=BUCKET, Key="b3/x.csv"),
        lambda: client.get_object(Bucket=BUCKET, Key="b3/x.csv"),
        lambda: _list(client, "b3/"),
    ):
        with pytest.raises(ClientError) as exc_info:
            call()
        assert _code(exc_info) == "InternalError"


def test_unreadable_subdirectory_fails_listing(client, root):
    _put(client, "b3/w/a.csv", b"x")
    _put(client, "b3/w/locked/b.csv", b"x")
    (root / "b3/w/locked").chmod(0)
    try:
        with pytest.raises(ClientError) as exc_info:
            _list(client, "b3/")
        assert _code(exc_info) == "InternalError"
    finally:
        (root / "b3/w/locked").chmod(0o755)


def test_download_file_read_failure_leaves_no_truncated_file(client, tmp_path, monkeypatch):
    """An NFS read error mid-copy must not leave a partial local file (Codex review 2026-12-04)."""
    _put(client, "b3/x.zip", b"0123456789")
    target = tmp_path / "local" / "x.zip"
    target.parent.mkdir()

    def fail_after_partial_write(src, dst, *args, **kwargs):
        out = dst if hasattr(dst, "write") else open(dst, "wb")
        out.write(b"0123")
        out.flush()
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(_folder_client.shutil, "copyfile", fail_after_partial_write)
    monkeypatch.setattr(_folder_client.shutil, "copyfileobj", fail_after_partial_write)

    with pytest.raises(ClientError) as exc_info:
        client.download_file(Bucket="b", Key="b3/x.zip", Filename=str(target))

    assert _code(exc_info) == "InternalError"
    assert list(target.parent.iterdir()) == []
