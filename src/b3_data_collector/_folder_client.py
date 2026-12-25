# src/b3_data_collector/_folder_client.py

"""
The subset of the boto3 S3 client API used by this package, on a folder.

``common.build_s3_client()`` returns a ``FolderClient`` when
``B3_STORAGE_DIR`` is set, so every call site keeps talking to "S3" and
needs no change. Keys map to paths under the root; bucket names are
ignored.

Three rules keep the call sites' assumptions true:

- **Errors look like S3's.** A missing object raises ``ClientError``
  with code ``404`` (``head_object``) or ``NoSuchKey`` (reads); any other
  ``OSError`` — an NFS timeout, a permission error, a missing root —
  becomes ``ClientError`` code ``InternalError``. The call sites catch
  only botocore errors, so an ``OSError`` must never escape.
- **The root is never created.** On an NFS mount it must be a directory
  inside the export: if the share is not mounted the root is absent and
  every call fails, instead of writing to the local disk underneath the
  mountpoint (where retention would then delete the only local copy).
- **Writes are atomic.** Data goes to a temp file next to the target,
  is fsynced, then renamed into place, so an object that exists is always
  complete. Temp files are invisible to ``head_object`` and listings.
"""

from __future__ import annotations

import contextlib
import io
import os
import shutil
import uuid
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from stat import S_ISDIR, S_ISREG
from typing import Any, BinaryIO, Final

from botocore.exceptions import ClientError

TMP_PREFIX: Final[str] = ".b3tmp-"

_SUFFIX_RANGE_PREFIX: Final[str] = "bytes=-"


def _raise(exc: OSError) -> None:
    raise exc


def _client_error(code: str, message: str, operation: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message}}, operation)


def _etag(st: os.stat_result) -> str:
    # Writes replace the file (new inode, new mtime), so this changes with
    # every new version of an object, like S3's ETag; it costs no read.
    return f'"{st.st_ino:x}-{st.st_mtime_ns:x}-{st.st_size:x}"'


class _Body(io.BytesIO):
    """``BytesIO`` with the ``iter_chunks`` of botocore's ``StreamingBody``."""

    def iter_chunks(self, chunk_size: int = 1024) -> Iterator[bytes]:
        while chunk := self.read(chunk_size):
            yield chunk


class FolderClient:
    """
    S3 client stand-in that stores objects as files under ``root``.

    Parameters
    ----------
    root : str | Path
        Existing directory that holds the archive. Never created here.
    """

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    # --- Helpers ---

    def _path(self, key: str) -> Path:
        parts = PurePosixPath(key).parts
        if key.startswith("/") or ".." in parts or not parts:
            raise ValueError(f"Key escapes the storage root: {key!r}")
        return self.root.joinpath(*parts)

    def _require_root(self, operation: str) -> None:
        # os.stat, not Path.is_dir(): the latter turns EIO/ESTALE into False
        # on some Python versions, and into an escaping OSError on others.
        try:
            is_dir = S_ISDIR(os.stat(self.root).st_mode)
        except OSError as exc:
            raise _client_error("InternalError", str(exc), operation) from exc
        if not is_dir:
            raise _client_error(
                "InternalError", f"Storage root is not a directory: {self.root}", operation
            )

    @contextlib.contextmanager
    def _errors(self, operation: str, missing_code: str | None = None) -> Iterator[None]:
        """Turn ``OSError`` into the ``ClientError`` the call sites expect."""
        self._require_root(operation)
        try:
            yield
        except FileNotFoundError as exc:
            # A missing file is a missing object only while the root is still
            # there: a share that unmounted mid-call must not read as "absent".
            self._require_root(operation)
            code = missing_code or "InternalError"
            raise _client_error(code, str(exc), operation) from exc
        except OSError as exc:
            raise _client_error("InternalError", str(exc), operation) from exc

    def _object_stat(self, key: str) -> tuple[Path, os.stat_result]:
        path = self._path(key)
        # os.stat raises on I/O errors (→ InternalError); only a genuinely
        # absent file may become "not found". One stat, so callers never mix
        # the answers of two lookups.
        info = None if path.name.startswith(TMP_PREFIX) else os.stat(path)
        if info is None or not S_ISREG(info.st_mode):
            raise FileNotFoundError(f"No such object: {key}")
        return path, info

    def _object_file(self, key: str) -> Path:
        return self._object_stat(key)[0]

    def _write(self, key: str, source: BinaryIO) -> None:
        target = self._path(key)
        # One level at a time below the root, never mkdir(parents=True): if
        # the share unmounts after the root check, this fails instead of
        # recreating the root on the local disk under the mountpoint.
        directory = self.root
        for part in target.parent.relative_to(self.root).parts:
            directory = directory / part
            directory.mkdir(exist_ok=True)
        temp = target.parent / f"{TMP_PREFIX}{uuid.uuid4().hex}"
        try:
            with temp.open("wb") as handle:
                shutil.copyfileobj(source, handle)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, target)
        except BaseException:
            temp.unlink(missing_ok=True)
            raise
        # The rename is durable only once its directory entry is synced.
        directory_fd = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)

    # --- S3 client API subset ---

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        with self._errors("HeadObject", missing_code="404"):
            _path, info = self._object_stat(Key)
        return {
            "ContentLength": info.st_size,
            "LastModified": datetime.fromtimestamp(info.st_mtime, tz=timezone.utc),
        }

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:
        # Like S3: deleting a missing key succeeds. Temp files are not objects.
        with self._errors("DeleteObject"):
            path = self._path(Key)
            if not path.name.startswith(TMP_PREFIX):
                try:
                    path.unlink()
                except FileNotFoundError:
                    # Missing is success only while the root is there.
                    self._require_root("DeleteObject")
        return {}

    def upload_file(self, *, Filename: str, Bucket: str, Key: str) -> None:
        self._path(Key)
        with self._errors("PutObject"), open(Filename, "rb") as source:
            self._write(Key, source)

    def upload_fileobj(
        self,
        *,
        Fileobj   : BinaryIO,
        Bucket    : str,
        Key       : str,
        ExtraArgs : dict[str, Any] | None = None,
    ) -> None:
        self._path(Key)
        with self._errors("PutObject"):
            self._write(Key, Fileobj)

    def get_object(
        self,
        *,
        Bucket  : str,
        Key     : str,
        Range   : str | None = None,
        IfMatch : str | None = None,
    ) -> dict[str, Any]:
        length = None
        if Range is not None:
            if not Range.startswith(_SUFFIX_RANGE_PREFIX):
                raise ValueError(f"Only suffix ranges ('bytes=-N') are supported, got {Range!r}")
            length = int(Range[len(_SUFFIX_RANGE_PREFIX):])

        self._path(Key)
        with self._errors("GetObject", missing_code="NoSuchKey"):
            path = self._object_file(Key)
            with path.open("rb") as handle:
                # ETag and bytes come from the same open file, so they always
                # describe the same version even if the object is replaced.
                st = os.fstat(handle.fileno())
                etag = _etag(st)
                if IfMatch is not None and IfMatch != etag:
                    raise _client_error(
                        "PreconditionFailed", f"{Key} changed (ETag {etag} != {IfMatch})",
                        "GetObject",
                    )
                if length is not None:
                    # Like S3, a suffix longer than the object returns all of it.
                    handle.seek(max(st.st_size - length, 0))
                data = handle.read()
        return {"Body": _Body(data), "ETag": etag, "ContentLength": len(data)}

    def put_object(
        self,
        *,
        Bucket      : str,
        Key         : str,
        Body        : bytes | BinaryIO,
        ContentType : str | None = None,
        Metadata    : dict[str, str] | None = None,
    ) -> dict[str, Any]:
        # ContentType and Metadata have no place on a plain file and are
        # dropped. No "VersionId": a folder keeps no versions.
        self._path(Key)
        source = io.BytesIO(Body) if isinstance(Body, (bytes, bytearray)) else Body
        with self._errors("PutObject"):
            self._write(Key, source)
        return {}

    def get_bucket_versioning(self, *, Bucket: str) -> dict[str, Any]:
        # A folder has no versioning (S3 omits "Status" when it was never
        # enabled), so callers that need an older version kept refuse to
        # replace an object instead of losing it.
        return {}

    def download_file(self, *, Bucket: str, Key: str, Filename: str) -> None:
        self._path(Key)
        dest = Path(Filename)
        # Copy to a side file and rename when complete, so a read error on
        # the share never leaves a truncated local copy behind.
        part = dest.with_name(f"{dest.name}.{uuid.uuid4().hex}.part")
        with self._errors("GetObject", missing_code="NoSuchKey"):
            try:
                with self._object_file(Key).open("rb") as src, part.open("wb") as dst:
                    shutil.copyfileobj(src, dst)
                os.replace(part, dest)
            finally:
                part.unlink(missing_ok=True)

    def get_paginator(self, operation_name: str) -> _ListObjectsPaginator:
        if operation_name != "list_objects_v2":
            raise ValueError(f"Unsupported paginator: {operation_name!r}")
        return _ListObjectsPaginator(self)


class _ListObjectsPaginator:
    """``list_objects_v2`` over the folder, as one page sorted by key."""

    def __init__(self, client: FolderClient) -> None:
        self._client = client

    def paginate(self, *, Bucket: str, Prefix: str = "") -> Iterator[dict[str, Any]]:
        client = self._client
        with client._errors("ListObjectsV2"):
            # S3 prefixes are plain string prefixes: start the walk at the
            # deepest directory the prefix names, then filter on the key.
            start = client.root
            if "/" in Prefix:
                start = client._path(Prefix.rsplit("/", 1)[0])
            try:
                start_is_dir = S_ISDIR(os.stat(start).st_mode)
            except FileNotFoundError:
                # An empty listing only while the root is there.
                client._require_root("ListObjectsV2")
                start_is_dir = False
            contents = []
            if start_is_dir:
                # os.walk with a raising onerror: an unreadable directory
                # fails the listing instead of silently shortening it.
                for dirpath, _dirnames, filenames in os.walk(start, onerror=_raise):
                    for name in filenames:
                        path = Path(dirpath) / name
                        key = path.relative_to(client.root).as_posix()
                        if name.startswith(TMP_PREFIX) or not key.startswith(Prefix):
                            continue
                        info = os.stat(path)
                        if S_ISREG(info.st_mode):
                            contents.append({"Key": key, "Size": info.st_size})
        contents.sort(key=lambda item: item["Key"])
        yield {"Contents": contents} if contents else {}
