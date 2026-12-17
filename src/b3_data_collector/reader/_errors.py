# src/b3_data_collector/reader/_errors.py

"""
Exceptions raised by the public reader API.

Only reader-specific conditions live here. A missing object is reported
as the built-in ``FileNotFoundError``, and S3 access or network errors
propagate as botocore raises them.
"""

from __future__ import annotations


class S3ObjectChangedError(RuntimeError):
    """
    An S3 object was overwritten between two reads that must agree.

    Raised when a read made of several requests (such as the two ranged
    GETs of a Parquet footer) finds that the object changed after the
    first request. The data itself is fine; the read should simply be
    repeated. The reader does not retry on its own: that is the caller's
    decision.
    """


class ManifestFormatError(ValueError):
    """
    A yearly manifest is not one this reader understands.

    Raised for an unknown ``manifest_version``, a manifest of another
    report or year than the one requested, or a missing or mistyped field.
    The archive is not touched; the reader needs an update.
    """
