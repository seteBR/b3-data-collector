# tests/reader/test_di_over_history.py

"""
Unit tests for the DIover history readers in reader/api.py, against a moto
bucket filled by the collector's own archive_year with real yearly files,
and the daily DIover fixtures uploaded under their daily keys.

Includes the contract test the ibexQuant concatenation depends on: the
history and read_bdi_report("DIover") return the same column names, order
and dtypes, and agree on the days both cover.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timezone
from pathlib import Path

import boto3
import pandas as pd
import pytest
from moto import mock_aws

from b3_data_collector.bdi._catalog import CATALOG_BY_NAME
from b3_data_collector.bdi._uploader import _build_s3_key
from b3_data_collector.bdi._yearly_archive import archive_year, build_manifest_key
from b3_data_collector.bdi._yearly_content import DI_OVER_YEARLY
from b3_data_collector.config import Settings
from b3_data_collector.reader import (
    DIOverHistoryManifest,
    ManifestFormatError,
    S3ObjectChangedError,
    _client,
    fetch_di_over_history_file,
    read_bdi_report,
    read_di_over_history,
    read_di_over_history_manifest,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "bdi"
BUCKET = "test-bucket"
DOWNLOADED_AT = datetime(2026, 12, 13, 10, 23, 52, tzinfo=timezone.utc)
YEARLY_FILES = {
    1986: "DIover-yearly-1986.csv",
    1987: "DIover-yearly-1987.csv",
    2026: "DIover-yearly-2026-partial.csv",
}
DAILY_FILES = {
    date(2026, 7, 9): "DIover-2026-07-09-sao-paulo-holiday.csv",
    date(2026, 11, 19): "DIover-2026-11-19-average-above-selic.csv",
    date(2026, 11, 27): "DIover-2026-11-27.csv",
}


@pytest.fixture
def s3(monkeypatch):
    monkeypatch.setattr(_client, "settings", Settings(
        AWS_ACCESS_KEY_ID="testing", AWS_SECRET_ACCESS_KEY="testing",
        AWS_S3_REGION="us-east-1", AWS_S3_BUCKET_B3=BUCKET,
    ))
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        client.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        for year, name in YEARLY_FILES.items():
            content = (FIXTURES / name).read_bytes()
            archive_year(
                DI_OVER_YEARLY, year, client=client, bucket=BUCKET,
                rejected_dir=Path("unused"), now=DOWNLOADED_AT,
                fetch=lambda *_, content=content, **__: content,
            )
        section = CATALOG_BY_NAME["DIover"].section
        for day, name in DAILY_FILES.items():
            client.put_object(Bucket=BUCKET, Key=_build_s3_key(section, "DIover", day),
                              Body=(FIXTURES / name).read_bytes())
        yield client


class TestReadDiOverHistory:
    def test_range_of_years(self, s3):
        frame = read_di_over_history((1986, 1987))

        assert len(frame) == 205 + 243
        assert frame["report_date"].is_monotonic_increasing
        assert frame["report_date"].dt.year.unique().tolist() == [1986, 1987]

    def test_list_is_read_in_year_order(self, s3):
        frame = read_di_over_history([2026, 1986, 2026])

        assert frame["report_date"].dt.year.unique().tolist() == [1986, 2026]

    def test_missing_year_is_skipped(self, s3, caplog):
        frame = read_di_over_history((1986, 1988))

        assert frame["report_date"].dt.year.unique().tolist() == [1986, 1987]
        assert "No DIover history in S3 for 1988" in caplog.text

    def test_nothing_archived_is_empty(self, s3):
        assert read_di_over_history(1990).empty

    def test_csv_not_matching_its_manifest(self, s3):
        content = (FIXTURES / YEARLY_FILES[1987]).read_bytes() + b"\n"
        s3.put_object(Bucket=BUCKET, Key=_client.di_over_history_key(1987), Body=content)

        with pytest.raises(S3ObjectChangedError, match="DIover 1987"):
            read_di_over_history(1987)

    @pytest.mark.parametrize("years", [True, (1987,), (1988, 1987), [], ["1987"], "1987"])
    def test_invalid_years(self, s3, years):
        with pytest.raises(ValueError):
            read_di_over_history(years)


class TestContractWithDailyDIover:
    def test_same_columns_order_and_dtypes(self, s3):
        history = read_di_over_history(2026)
        daily = read_bdi_report("DIover", list(DAILY_FILES))

        assert list(history.columns) == list(daily.columns)
        assert history.dtypes.to_dict() == daily.dtypes.to_dict()

    def test_concat_keeps_dtypes(self, s3):
        history = read_di_over_history(1986)
        daily = read_bdi_report("DIover", list(DAILY_FILES))

        combined = pd.concat([history, daily], ignore_index=True)

        assert combined.dtypes.to_dict() == daily.dtypes.to_dict()

    def test_overlapping_days_agree(self, s3):
        history = read_di_over_history(2026).set_index("report_date")
        daily = read_bdi_report("DIover", list(DAILY_FILES)).set_index("report_date")

        pd.testing.assert_frame_equal(history.loc[daily.index], daily)


class TestManifest:
    def test_typed_fields(self, s3):
        manifest = read_di_over_history_manifest(1987)
        stored = s3.get_object(Bucket=BUCKET, Key=_client.di_over_history_key(1987))

        assert isinstance(manifest, DIOverHistoryManifest)
        assert manifest.year == 1987
        assert manifest.s3_key == "b3/bdi/yearly/renda_fixa/DIover/DIover-1987.csv"
        assert manifest.source_url.startswith("https://arquivos.b3.com.br/bdi/table/export/csv")
        assert manifest.downloaded_at == DOWNLOADED_AT
        assert manifest.sha256 == hashlib.sha256(stored["Body"].read()).hexdigest()
        assert manifest.version_id == stored["VersionId"]
        assert manifest.size_bytes == 8549
        assert manifest.layout == "preamble-glossary-page"
        assert (manifest.rows, manifest.first_date, manifest.last_date) == (
            243, date(1987, 1, 2), date(1987, 12, 31))
        assert manifest.year_closed is True

    def test_frozen(self, s3):
        manifest = read_di_over_history_manifest(1987)

        with pytest.raises(AttributeError):
            manifest.rows = 0

    def test_missing(self, s3):
        with pytest.raises(FileNotFoundError):
            read_di_over_history_manifest(1990)

    @pytest.mark.parametrize(
        ("change", "message"),
        [
            (lambda m: m.update(manifest_version=2), "manifest_version 2 not supported"),
            (lambda m: m.update(year=1988), "expected DIover 1987"),
            (lambda m: m["content"].pop("rows"), "invalid manifest"),
            (lambda m: m["content"].update(rows=True), "invalid manifest"),
            (lambda m: m["content"].update(first_date="02/01/1987"), "invalid manifest"),
        ],
    )
    def test_unsupported_manifest(self, s3, change, message):
        key = build_manifest_key(DI_OVER_YEARLY, 1987)
        document = json.loads(s3.get_object(Bucket=BUCKET, Key=key)["Body"].read())
        change(document)
        s3.put_object(Bucket=BUCKET, Key=key, Body=json.dumps(document).encode())

        with pytest.raises(ManifestFormatError, match=message):
            read_di_over_history_manifest(1987)


class TestFetchFile:
    def test_writes_the_archived_bytes(self, s3, tmp_path):
        fetched = fetch_di_over_history_file(1987, tmp_path / "cache" / "DIover-1987.csv")

        assert fetched.path.read_bytes() == (FIXTURES / YEARLY_FILES[1987]).read_bytes()
        assert fetched.sha256 == read_di_over_history_manifest(1987).sha256
        assert fetched.version_id == read_di_over_history_manifest(1987).version_id

    def test_missing(self, s3, tmp_path):
        with pytest.raises(FileNotFoundError):
            fetch_di_over_history_file(1990, tmp_path / "x.csv")
