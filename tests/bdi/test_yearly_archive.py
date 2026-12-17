# tests/bdi/test_yearly_archive.py

"""
Unit tests for bdi/_yearly_archive.py — S3 mocked via moto (bucket with
versioning, as in production, unless a test says otherwise), B3 replaced by
a fake fetch that returns real yearly files, rejected bytes in tmp_path.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from b3_data_collector.bdi._client import _BDI_EXPORT_URL
from b3_data_collector.bdi._yearly_archive import (
    YearlyArchiveError,
    YearlyRevisionError,
    archive_year,
    build_manifest_key,
    build_yearly_key,
)
from b3_data_collector.bdi._yearly_content import (
    DI_OVER_YEARLY,
    YearlyFileRejectedError,
)
from b3_data_collector.common import StageStatus

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "bdi"
YEAR_1987 = (FIXTURES / "DIover-yearly-1987.csv").read_bytes()
YEAR_2026 = (FIXTURES / "DIover-yearly-2026-partial.csv").read_bytes()

BUCKET = "test-bucket"
NOW = datetime(2026, 12, 13, 10, 0, tzinfo=timezone.utc)


class FakeFetch:
    """Stands in for fetch_report_csv; records each call."""

    def __init__(self, content: bytes | None) -> None:
        self.content: bytes | None = content
        self.calls: list[tuple[str, date, date]] = []

    def __call__(self, api_name: str, trade_date: date, *, final_date: date) -> bytes | None:
        self.calls.append((api_name, trade_date, final_date))
        return self.content


@pytest.fixture
def client():
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket=BUCKET)
        s3.put_bucket_versioning(Bucket=BUCKET, VersioningConfiguration={"Status": "Enabled"})
        yield s3


def _archive(client, year, content, tmp_path, **kwargs):
    fetch = FakeFetch(content)
    result = archive_year(
        DI_OVER_YEARLY, year,
        client=client, bucket=BUCKET, rejected_dir=tmp_path / "rejected",
        fetch=fetch, now=kwargs.pop("now", NOW), **kwargs,
    )
    return result, fetch


def _manifest(client, year):
    body = client.get_object(Bucket=BUCKET, Key=build_manifest_key(DI_OVER_YEARLY, year))["Body"]
    return json.loads(body.read())


def _versions(client, key):
    listing = client.list_object_versions(Bucket=BUCKET, Prefix=key)
    return [version for version in listing.get("Versions", []) if version["Key"] == key]


class TestKeys:
    def test_csv_and_manifest_keys(self):
        stem = "b3/bdi/yearly/renda_fixa/DIover/DIover-1987"

        assert build_yearly_key(DI_OVER_YEARLY, 1987) == f"{stem}.csv"
        assert build_manifest_key(DI_OVER_YEARLY, 1987) == f"{stem}.manifest.json"


class TestFirstArchive:
    def test_writes_bytes_unchanged_and_requests_the_calendar_year(self, client, tmp_path):
        result, fetch = _archive(client, 1987, YEAR_1987, tmp_path)

        stored = client.get_object(Bucket=BUCKET, Key=build_yearly_key(DI_OVER_YEARLY, 1987))
        assert result.status is StageStatus.SUCCESS
        assert stored["Body"].read() == YEAR_1987
        assert stored["Metadata"]["sha256"] == result.sha256
        assert fetch.calls == [("DIover", date(1987, 1, 1), date(1987, 12, 31))]

    def test_manifest(self, client, tmp_path):
        result, _ = _archive(client, 1987, YEAR_1987, tmp_path)

        manifest = _manifest(client, 1987)
        assert manifest["manifest_version"] == 1
        assert (manifest["report"], manifest["section"], manifest["year"]) == (
            "DIover", "renda_fixa", 1987)
        assert manifest["source"] == {
            "url": _BDI_EXPORT_URL,
            "method": "POST",
            "body": {"Name": "DIover", "Date": "1987-01-01", "FinalDate": "1987-12-31",
                     "ClientId": "", "Filters": {}},
        }
        assert manifest["downloaded_at"] == "2026-12-13T10:00:00Z"
        assert manifest["file"] == {
            "key": build_yearly_key(DI_OVER_YEARLY, 1987),
            "version_id": result.version_id,
            "sha256": result.sha256,
            "size_bytes": len(YEAR_1987),
            "layout": "preamble-glossary-page",
        }
        assert manifest["content"]["rows"] == 243
        assert manifest["content"]["first_date"] == "1987-01-02"
        assert manifest["content"]["last_date"] == "1987-12-31"
        assert manifest["content"]["year_closed"] is True
        assert "1987-09-07" in manifest["content"]["weekdays_without_row"]
        assert manifest["previous_version"] is None
        assert manifest["revised_dates"] == []

    def test_current_year_is_not_closed(self, client, tmp_path):
        _archive(client, 2026, YEAR_2026, tmp_path)

        assert _manifest(client, 2026)["content"]["year_closed"] is False

    def test_works_without_versioning(self, client, tmp_path):
        client.put_bucket_versioning(Bucket=BUCKET,
                                     VersioningConfiguration={"Status": "Suspended"})

        result, _ = _archive(client, 1987, YEAR_1987, tmp_path)

        assert result.status is StageStatus.SUCCESS


class TestRejection:
    def test_rejected_bytes_are_kept_locally_and_not_uploaded(self, client, tmp_path):
        html = b"<html>Erro</html>"

        with pytest.raises(YearlyFileRejectedError, match="bytes kept in"):
            _archive(client, 1987, html, tmp_path)

        saved = list((tmp_path / "rejected").iterdir())
        assert [path.name for path in saved] == ["DIover-1987-20261213T100000Z.csv"]
        assert saved[0].read_bytes() == html
        assert "Contents" not in client.list_objects_v2(Bucket=BUCKET)

    def test_no_data_from_b3(self, client, tmp_path):
        with pytest.raises(YearlyFileRejectedError, match="no data"):
            _archive(client, 1987, None, tmp_path)

    @pytest.mark.parametrize("year", [1985, 2027])
    def test_year_outside_the_series(self, client, tmp_path, year):
        with pytest.raises(ValueError, match="outside 1986 to 2026"):
            _archive(client, year, YEAR_1987, tmp_path)

    def test_allow_revisions_needs_new_version(self, client, tmp_path):
        with pytest.raises(ValueError, match="new_version"):
            _archive(client, 1987, YEAR_1987, tmp_path, allow_revisions=True)


class TestArchivedYear:
    def test_skipped_without_download(self, client, tmp_path):
        _archive(client, 1987, YEAR_1987, tmp_path)

        result, fetch = _archive(client, 1987, YEAR_1987, tmp_path)

        assert result.status is StageStatus.SKIPPED
        assert fetch.calls == []

    def test_new_version_with_same_bytes_is_skipped(self, client, tmp_path):
        _archive(client, 1987, YEAR_1987, tmp_path)

        result, fetch = _archive(client, 1987, YEAR_1987, tmp_path, new_version=True)

        assert result.status is StageStatus.SKIPPED
        assert "unchanged" in result.detail
        assert len(fetch.calls) == 1
        assert len(_versions(client, build_yearly_key(DI_OVER_YEARLY, 1987))) == 1

    def test_missing_manifest_is_restored(self, client, tmp_path):
        first, _ = _archive(client, 1987, YEAR_1987, tmp_path)
        client.delete_object(Bucket=BUCKET, Key=build_manifest_key(DI_OVER_YEARLY, 1987))

        result, _ = _archive(client, 1987, YEAR_1987, tmp_path)

        assert result.status is StageStatus.SUCCESS
        assert "manifest restored" in result.detail
        assert _manifest(client, 1987)["file"]["version_id"] == first.version_id


    def test_missing_manifest_and_new_bytes_need_new_version(self, client, tmp_path):
        _archive(client, 2026, YEAR_2026, tmp_path)
        client.delete_object(Bucket=BUCKET, Key=build_manifest_key(DI_OVER_YEARLY, 2026))
        newer = YEAR_2026 + b"\n14/12/2026;3;2900000;13,65;1,00050788;13,65"

        with pytest.raises(YearlyArchiveError, match="no manifest"):
            _archive(client, 2026, newer, tmp_path)

        assert len(_versions(client, build_yearly_key(DI_OVER_YEARLY, 2026))) == 1


class TestNewVersion:
    @staticmethod
    def _extended(extra_rows: bytes) -> bytes:
        return YEAR_2026 + extra_rows

    def test_added_rows_become_a_new_version(self, client, tmp_path):
        first, _ = _archive(client, 2026, YEAR_2026, tmp_path)
        newer = self._extended(b"\n14/12/2026;3;2900000;13,65;1,00050788;13,65")

        result, _ = _archive(client, 2026, newer, tmp_path, new_version=True)

        key = build_yearly_key(DI_OVER_YEARLY, 2026)
        assert result.status is StageStatus.SUCCESS
        assert result.version_id != first.version_id
        assert len(_versions(client, key)) == 2
        assert client.get_object(Bucket=BUCKET, Key=key)["Body"].read() == newer
        manifest = _manifest(client, 2026)
        assert manifest["previous_version"] == {"version_id": first.version_id,
                                                "sha256": first.sha256}
        assert manifest["content"]["rows"] == 237
        assert manifest["revised_dates"] == []

    def test_changed_row_is_refused(self, client, tmp_path):
        first, _ = _archive(client, 2026, YEAR_2026, tmp_path)
        revised = YEAR_2026.replace(b"11/12/2026;3;2903641;", b"11/12/2026;3;2903642;")

        with pytest.raises(YearlyRevisionError) as info:
            _archive(client, 2026, revised, tmp_path, new_version=True)

        assert info.value.revised_dates == ("2026-12-11",)
        assert "2903641" in str(info.value) and "2903642" in str(info.value)
        stored = client.get_object(Bucket=BUCKET, Key=build_yearly_key(DI_OVER_YEARLY, 2026))
        assert stored["VersionId"] == first.version_id

    def test_changed_row_accepted_with_allow_revisions(self, client, tmp_path):
        _archive(client, 2026, YEAR_2026, tmp_path)
        revised = YEAR_2026.replace(b"11/12/2026;3;2903641;", b"11/12/2026;3;2903642;")

        result, _ = _archive(client, 2026, revised, tmp_path,
                             new_version=True, allow_revisions=True)

        assert result.status is StageStatus.SUCCESS
        assert _manifest(client, 2026)["revised_dates"] == ["2026-12-11"]

    def test_different_preamble_alone_is_not_a_revision(self, client, tmp_path):
        _archive(client, 2026, YEAR_2026, tmp_path)
        page_url = DI_OVER_YEARLY.layouts[1].preamble
        pdf_url = DI_OVER_YEARLY.layouts[2].preamble
        newer = YEAR_2026.replace(pdf_url, page_url)

        result, _ = _archive(client, 2026, newer, tmp_path, new_version=True)

        assert result.status is StageStatus.SUCCESS
        assert _manifest(client, 2026)["file"]["layout"] == "preamble-glossary-page"

    def test_refused_without_versioning(self, client, tmp_path):
        _archive(client, 2026, YEAR_2026, tmp_path)
        client.put_bucket_versioning(Bucket=BUCKET,
                                     VersioningConfiguration={"Status": "Suspended"})
        newer = self._extended(b"\n14/12/2026;3;2900000;13,65;1,00050788;13,65")

        with pytest.raises(YearlyArchiveError, match="versioning Suspended"):
            _archive(client, 2026, newer, tmp_path, new_version=True)

        stored = client.get_object(Bucket=BUCKET, Key=build_yearly_key(DI_OVER_YEARLY, 2026))
        assert stored["Body"].read() == YEAR_2026
