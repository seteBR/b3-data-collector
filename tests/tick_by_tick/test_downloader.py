# tests/tick_by_tick/test_downloader.py

"""Unit tests for tick_by_tick/_downloader.py — network mocked, filesystem isolated."""

from __future__ import annotations

from datetime import date as _date

import boto3
import pytest
import requests
from moto import mock_aws

from b3_data_collector.common import StageStatus
from b3_data_collector.config import Settings
from b3_data_collector.tick_by_tick import _downloader
from b3_data_collector.tick_by_tick._feed import FeedType


@pytest.fixture
def rv_downloads_dir(tmp_path, monkeypatch):
    """
    Redirect the RV downloads path to an isolated temp directory for the
    duration of one test. monkeypatch.setitem restores the original entry
    automatically afterwards — the real data/ folder is never touched.
    """
    monkeypatch.setitem(_downloader.PATHS_B3, "rv_downloads", tmp_path)
    return tmp_path


@pytest.fixture
def fake_settings() -> Settings:
    return Settings(
        AWS_ACCESS_KEY_ID="testing",
        AWS_SECRET_ACCESS_KEY="testing",
        AWS_S3_REGION="us-east-1",
        AWS_S3_BUCKET_B3="test-bucket",
    )


@pytest.fixture
def s3_bucket(fake_settings, monkeypatch):
    monkeypatch.setattr(_downloader, "settings", fake_settings)
    with mock_aws():
        client = boto3.client("s3", region_name=fake_settings.AWS_S3_REGION)
        client.create_bucket(Bucket=fake_settings.AWS_S3_BUCKET_B3)
        yield client


class TestDownloadZip:
    def test_successful_download_without_s3(
        self, requests_mock, rv_downloads_dir, sample_trade_date
    ):
        cfg = FeedType.RV.config
        url = cfg.url_template.format(date=f"{sample_trade_date:%Y-%m-%d}")
        requests_mock.get(
            url,
            content=b"fake zip bytes",
            headers={"Content-Type": "application/zip"},
        )

        path, dl_status, s3_status = _downloader.download_zip(
            trade_date=sample_trade_date,
            feed=FeedType.RV,
            upload_to_s3=False,
        )

        assert dl_status is StageStatus.SUCCESS
        assert s3_status is StageStatus.SKIPPED
        assert path is not None and path.exists()
        assert path.read_bytes() == b"fake zip bytes"

    def test_skips_download_when_file_already_exists(
        self, requests_mock, rv_downloads_dir, sample_trade_date
    ):
        cfg = FeedType.RV.config
        filename = cfg.zip_name_template.format(date=sample_trade_date)
        existing_file = rv_downloads_dir / filename
        existing_file.write_bytes(b"already here")

        path, dl_status, _s3_status = _downloader.download_zip(
            trade_date=sample_trade_date,
            feed=FeedType.RV,
            upload_to_s3=False,
        )

        assert dl_status is StageStatus.SKIPPED
        assert path == existing_file

    def test_404_returns_unavailable(
        self, requests_mock, rv_downloads_dir, sample_trade_date
    ):
        cfg = FeedType.RV.config
        url = cfg.url_template.format(date=f"{sample_trade_date:%Y-%m-%d}")
        requests_mock.get(url, status_code=404)

        path, dl_status, _s3_status = _downloader.download_zip(
            trade_date=sample_trade_date,
            feed=FeedType.RV,
            upload_to_s3=False,
        )

        assert dl_status is StageStatus.UNAVAILABLE
        assert path is None

    def test_network_error_returns_failed(
        self, requests_mock, rv_downloads_dir, sample_trade_date
    ):
        cfg = FeedType.RV.config
        url = cfg.url_template.format(date=f"{sample_trade_date:%Y-%m-%d}")
        requests_mock.get(url, exc=requests.exceptions.ConnectionError)

        path, dl_status, _s3_status = _downloader.download_zip(
            trade_date=sample_trade_date,
            feed=FeedType.RV,
            upload_to_s3=False,
        )

        assert dl_status is StageStatus.FAILED
        assert path is None

    def test_unexpected_content_type_returns_failed(
        self, requests_mock, rv_downloads_dir, sample_trade_date
    ):
        cfg = FeedType.RV.config
        url = cfg.url_template.format(date=f"{sample_trade_date:%Y-%m-%d}")
        requests_mock.get(
            url,
            content=b"<html>not a zip</html>",
            headers={"Content-Type": "text/html"},
        )

        path, dl_status, _s3_status = _downloader.download_zip(
            trade_date=sample_trade_date,
            feed=FeedType.RV,
            upload_to_s3=False,
        )

        assert dl_status is StageStatus.FAILED
        assert path is None


class TestDownloadZipWithS3Upload:
    def test_download_and_upload_success(
        self, requests_mock, rv_downloads_dir, s3_bucket, sample_trade_date
    ):
        cfg = FeedType.RV.config
        url = cfg.url_template.format(date=f"{sample_trade_date:%Y-%m-%d}")
        requests_mock.get(
            url,
            content=b"fake zip bytes",
            headers={"Content-Type": "application/zip"},
        )

        _path, dl_status, s3_status = _downloader.download_zip(
            trade_date=sample_trade_date,
            feed=FeedType.RV,
            upload_to_s3=True,
        )

        assert dl_status is StageStatus.SUCCESS
        assert s3_status is StageStatus.SUCCESS

        filename = cfg.zip_name_template.format(date=sample_trade_date)
        s3_key = cfg.s3_prefix + filename
        obj = s3_bucket.get_object(Bucket="test-bucket", Key=s3_key)
        assert obj["Body"].read() == b"fake zip bytes"

    def test_skips_s3_upload_when_object_already_exists(
        self, requests_mock, rv_downloads_dir, s3_bucket, sample_trade_date
    ):
        cfg = FeedType.RV.config
        url = cfg.url_template.format(date=f"{sample_trade_date:%Y-%m-%d}")
        requests_mock.get(
            url,
            content=b"fake zip bytes",
            headers={"Content-Type": "application/zip"},
        )

        filename = cfg.zip_name_template.format(date=sample_trade_date)
        s3_key = cfg.s3_prefix + filename
        s3_bucket.put_object(Bucket="test-bucket", Key=s3_key, Body=b"already uploaded")

        _, _, s3_status = _downloader.download_zip(
            trade_date=sample_trade_date,
            feed=FeedType.RV,
            upload_to_s3=True,
        )

        assert s3_status is StageStatus.SKIPPED

class _BrokenBody:
    """File-like HTTP body that yields one chunk, then the connection drops."""

    def __init__(self) -> None:
        self._sent = False

    def read(self, *_args, **_kwargs) -> bytes:
        if not self._sent:
            self._sent = True
            return b"PK\x03\x04 first part of the zip"
        raise requests.exceptions.ConnectionError("connection reset mid-download")


class TestInterruptedDownload:
    """A download cut off halfway must never be mistaken for a cached ZIP (Codex review 2026-12-04)."""

    def test_interrupted_download_leaves_no_file(
        self, requests_mock, rv_downloads_dir, sample_trade_date
    ):
        url = FeedType.RV.config.url_template.format(date=f"{sample_trade_date:%Y-%m-%d}")
        requests_mock.get(url, body=_BrokenBody(), headers={"Content-Type": "application/zip"})

        path, dl_status, _ = _downloader.download_zip(
            trade_date=sample_trade_date, feed=FeedType.RV, upload_to_s3=False
        )

        assert dl_status is StageStatus.FAILED
        assert path is None
        assert list(rv_downloads_dir.iterdir()) == []

    def test_next_run_downloads_again_after_interruption(
        self, requests_mock, rv_downloads_dir, sample_trade_date
    ):
        url = FeedType.RV.config.url_template.format(date=f"{sample_trade_date:%Y-%m-%d}")
        requests_mock.get(url, body=_BrokenBody(), headers={"Content-Type": "application/zip"})
        _downloader.download_zip(trade_date=sample_trade_date, feed=FeedType.RV, upload_to_s3=False)

        requests_mock.get(url, content=b"complete zip", headers={"Content-Type": "application/zip"})
        path, dl_status, _ = _downloader.download_zip(
            trade_date=sample_trade_date, feed=FeedType.RV, upload_to_s3=False
        )

        assert dl_status is StageStatus.SUCCESS
        assert path.read_bytes() == b"complete zip"


# --- b3_remote_size: the HEAD that tells whether B3 republished a day ---


_DAY = _date(2026, 12, 22)


def _head_url(feed: FeedType, day: _date = _DAY) -> str:
    return feed.config.url_template.format(date=f"{day:%Y-%m-%d}")


def _disposition(size: str = "39141132", filename: str = "22-12-2026_NEGOCIOSAVISTA_RV.zip") -> dict:
    return {"content-disposition": f"attachment; size={size}; filename={filename}"}


class TestRemoteSize:
    def test_size_parsed(self, requests_mock):
        requests_mock.head(_head_url(FeedType.RV), headers=_disposition())
        assert _downloader.b3_remote_size(_DAY, FeedType.RV) == 39141132

    def test_deriv_filename(self, requests_mock):
        requests_mock.head(
            _head_url(FeedType.DERIV),
            headers=_disposition("45374128", "22-12-2026_NEGOCIOSAVISTA_DRV.zip"),
        )
        assert _downloader.b3_remote_size(_DAY, FeedType.DERIV) == 45374128

    def test_wrong_date_filename(self, requests_mock):
        requests_mock.head(
            _head_url(FeedType.RV), headers=_disposition(filename="21-12-2026_NEGOCIOSAVISTA_RV.zip")
        )
        assert _downloader.b3_remote_size(_DAY, FeedType.RV) is None

    def test_wrong_feed_filename(self, requests_mock):
        requests_mock.head(
            _head_url(FeedType.RV), headers=_disposition(filename="22-12-2026_NEGOCIOSAVISTA_DRV.zip")
        )
        assert _downloader.b3_remote_size(_DAY, FeedType.RV) is None

    def test_our_rv_zip_name_rejected(self, requests_mock):
        requests_mock.head(
            _head_url(FeedType.RV), headers=_disposition(filename="20261222_NEGOCIOSAVISTA.zip")
        )
        assert _downloader.b3_remote_size(_DAY, FeedType.RV) is None

    @pytest.mark.parametrize(
        "disposition",
        [
            "attachment; filename=22-12-2026_NEGOCIOSAVISTA_RV.zip",
            "attachment; size=1; size=2; filename=22-12-2026_NEGOCIOSAVISTA_RV.zip",
            "attachment; size=0; filename=22-12-2026_NEGOCIOSAVISTA_RV.zip",
            "attachment; size=12a; filename=22-12-2026_NEGOCIOSAVISTA_RV.zip",
            "attachment; size=-5; filename=22-12-2026_NEGOCIOSAVISTA_RV.zip",
            "attachment; size=10",
            "attachment; size=10; filename=22-12-2026_NEGOCIOSAVISTA_RV.zip; Filename=other.zip",
            "attachment; size=10; filename=22-12-2026_NEGOCIOSAVISTA_RV.zip; SIZE=456",
            "attachment; size =10; size= 11; filename=22-12-2026_NEGOCIOSAVISTA_RV.zip",
            "attachment; size=1; filename=22-12-2026_NEGOCIOSAVISTA_RV.zip; filename*=UTF-8''other.zip",
            'attachment; comment="one; size=12; filename=22-12-2026_NEGOCIOSAVISTA_RV.zip; three"',
            "attachment; size=" + "9" * 4301 + "; filename=22-12-2026_NEGOCIOSAVISTA_RV.zip",
            "inline; size=10; filename=22-12-2026_NEGOCIOSAVISTA_RV.zip",
        ],
        ids=["no_size", "two_sizes", "zero_size", "non_integer", "negative", "no_filename",
             "second_filename_case", "second_size_case", "spaced_duplicates",
             "extended_filename", "quoted_comment", "huge_size", "inline_type"],
    )
    def test_bad_disposition_is_unknown(self, requests_mock, disposition):
        requests_mock.head(_head_url(FeedType.RV), headers={"content-disposition": disposition})
        assert _downloader.b3_remote_size(_DAY, FeedType.RV) is None

    def test_no_disposition_header(self, requests_mock):
        requests_mock.head(_head_url(FeedType.RV))
        assert _downloader.b3_remote_size(_DAY, FeedType.RV) is None

    @pytest.mark.parametrize("status", [404, 499, 504])
    def test_http_error_is_unknown(self, requests_mock, status):
        requests_mock.head(_head_url(FeedType.RV), status_code=status, headers=_disposition())
        assert _downloader.b3_remote_size(_DAY, FeedType.RV) is None

    def test_timeout_is_unknown(self, requests_mock):
        requests_mock.head(_head_url(FeedType.RV), exc=requests.exceptions.Timeout)
        assert _downloader.b3_remote_size(_DAY, FeedType.RV) is None

    def test_no_redirect_followed(self, requests_mock):
        other = "https://example.invalid/elsewhere"
        requests_mock.head(_head_url(FeedType.RV), status_code=302, headers={"Location": other})
        target = requests_mock.head(other, headers=_disposition())
        assert _downloader.b3_remote_size(_DAY, FeedType.RV) is None
        assert not target.called


    def test_spaced_and_cased_parameters_accepted(self, requests_mock):
        requests_mock.head(
            _head_url(FeedType.RV),
            headers={"content-disposition": "attachment; Size = 42 ; FILENAME= 22-12-2026_NEGOCIOSAVISTA_RV.zip"},
        )
        assert _downloader.b3_remote_size(_DAY, FeedType.RV) == 42


    # Copied verbatim from B3's answers on 2026-12-24 for the 2026-12-22 files.
    @pytest.mark.parametrize(
        "feed, header, size",
        [
            (FeedType.RV, "attachment; size=39141132; filename=22-12-2026_NEGOCIOSAVISTA_RV.zip", 39141132),
            (FeedType.DERIV, "attachment; size=45374128; filename=22-12-2026_NEGOCIOSAVISTA_DRV.zip", 45374128),
        ],
    )
    def test_real_b3_headers(self, requests_mock, feed, header, size):
        requests_mock.head(_head_url(feed), headers={"content-disposition": header})
        assert _downloader.b3_remote_size(_DAY, feed) == size
