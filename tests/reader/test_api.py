# tests/reader/test_api.py

"""
Unit tests for reader/api.py — orchestration across dates, mocked via moto.

Confirms multi-date concatenation, per-date graceful skipping when an
object is missing from S3 (logged, not raised), the empty-result case
when nothing was found at all, the ``report_date`` column, the
single-date ``fetch_*_file`` functions (atomic write, SHA-256, S3
version, error mapping) and the footer-only provenance read.
"""

from __future__ import annotations

import hashlib
import io
import logging
from datetime import date
from pathlib import Path

import boto3
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from b3_data_collector import __version__
from b3_data_collector.bdi._catalog import CATALOG_BY_NAME
from b3_data_collector.bdi._uploader import _build_s3_key
from b3_data_collector.config import Settings
from b3_data_collector.reader import BDIFormatError, S3ObjectChangedError, _client, api
from b3_data_collector.tick_by_tick._contract import TicksProvenance, with_provenance
from b3_data_collector.tick_by_tick._feed import FeedType
from b3_data_collector.tick_by_tick._partitioner import _build_s3_key_ticks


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
    monkeypatch.setattr(_client, "settings", fake_settings)
    with mock_aws():
        client = boto3.client("s3", region_name=fake_settings.AWS_S3_REGION)
        client.create_bucket(Bucket=fake_settings.AWS_S3_BUCKET_B3)
        yield client


# Minimal BTBLoanBalance-shaped CSV, same layout used in tests/bdi/parsers/test_btb_loan_balance.py
_SAMPLE_BTB_CSV = (
    "Descriptive paragraph line, discarded\n"
    "Glossary link, discarded\n"
    "\n"
    "Merged group labels, discarded\n"
    "Real column headers, discarded\n"
    "{date};12345;BRXYZW00001;Example Company SA;BOVESPA;10;1000;50000,00;"
    "1,50;2,00;2,50;2,92;3,10;3,50\n"
)


def _btb_csv_bytes(trade_date: date) -> bytes:
    return _SAMPLE_BTB_CSV.format(date=trade_date.strftime("%d/%m/%Y")).encode("utf-8-sig")


class TestReadBdiReport:
    def test_single_date(self, s3_bucket, sample_trade_date):
        report = CATALOG_BY_NAME["BTBLoanBalance"]
        key = _build_s3_key(report.section, "BTBLoanBalance", sample_trade_date)
        s3_bucket.put_object(
            Bucket="test-bucket", Key=key, Body=_btb_csv_bytes(sample_trade_date)
        )

        df = api.read_bdi_report("BTBLoanBalance", dates=sample_trade_date)

        assert len(df) == 1
        assert df["trade_date"].iloc[0] == pd.Timestamp(sample_trade_date)

    def test_concatenates_multiple_dates(self, s3_bucket):
        report = CATALOG_BY_NAME["BTBLoanBalance"]
        dates = [date(2026, 6, 29), date(2026, 6, 30)]
        for trade_date in dates:
            key = _build_s3_key(report.section, "BTBLoanBalance", trade_date)
            s3_bucket.put_object(
                Bucket="test-bucket", Key=key, Body=_btb_csv_bytes(trade_date)
            )

        df = api.read_bdi_report("BTBLoanBalance", dates=dates)

        assert len(df) == 2
        assert set(df["trade_date"]) == {pd.Timestamp(d) for d in dates}

    def test_missing_date_is_skipped_with_warning(self, s3_bucket, caplog):
        report = CATALOG_BY_NAME["BTBLoanBalance"]
        present_date = date(2026, 6, 30)
        missing_date = date(2026, 6, 29)
        key = _build_s3_key(report.section, "BTBLoanBalance", present_date)
        s3_bucket.put_object(
            Bucket="test-bucket", Key=key, Body=_btb_csv_bytes(present_date)
        )

        df = api.read_bdi_report(
            "BTBLoanBalance", dates=[missing_date, present_date]
        )

        assert len(df) == 1
        assert f"No 'BTBLoanBalance' report in S3 for {missing_date}" in caplog.text

    def test_all_dates_missing_returns_empty_dataframe(self, s3_bucket, sample_trade_date):
        df = api.read_bdi_report("BTBLoanBalance", dates=sample_trade_date)

        assert df.empty

    def test_unknown_report_propagates_key_error(self, s3_bucket, sample_trade_date):
        with pytest.raises(KeyError, match="Unknown BDI report"):
            api.read_bdi_report("NotARealReport", dates=sample_trade_date)

    def test_report_date_is_first_column_and_comes_from_the_key(self, s3_bucket):
        report = CATALOG_BY_NAME["BTBLoanBalance"]
        key_date = date(2026, 6, 30)
        content_date = date(2026, 6, 29)
        key = _build_s3_key(report.section, "BTBLoanBalance", key_date)
        s3_bucket.put_object(Bucket="test-bucket", Key=key, Body=_btb_csv_bytes(content_date))

        df = api.read_bdi_report("BTBLoanBalance", dates=key_date)

        assert df.columns[0] == "report_date"
        assert df["report_date"].dtype == "datetime64[ns]"
        assert df["report_date"].iloc[0] == pd.Timestamp(key_date)
        assert df["trade_date"].iloc[0] == pd.Timestamp(content_date)


_BDI_FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "bdi"


class TestReadBdiReportLayoutChecks:
    @staticmethod
    def _put(s3_bucket, trade_date: date, content: bytes) -> None:
        report = CATALOG_BY_NAME["InstrumentsDerivatives"]
        key = _build_s3_key(report.section, "InstrumentsDerivatives", trade_date)
        s3_bucket.put_object(Bucket="test-bucket", Key=key, Body=content)

    def test_no_result_day_adds_no_rows(self, s3_bucket):
        extract = (_BDI_FIXTURES / "InstrumentsDerivatives-2026-11-27-extract.csv").read_bytes()
        holiday = (_BDI_FIXTURES / "InstrumentsDerivatives-2026-11-20-no-result.csv").read_bytes()
        self._put(s3_bucket, date(2026, 11, 20), holiday)
        self._put(s3_bucket, date(2026, 11, 27), extract)

        df = api.read_bdi_report(
            "InstrumentsDerivatives", dates=[date(2026, 11, 20), date(2026, 11, 27)]
        )

        assert len(df) == 13
        assert set(df["report_date"]) == {pd.Timestamp("2026-11-27")}
        assert "Nenhum resultado" not in set(df["ticker_symbol"])

    def test_consolidated_trades_without_footer_and_holiday(self, s3_bucket):
        report = CATALOG_BY_NAME["ConsolidatedTradesDerivatives"]
        for trade_date, name in (
            (date(2026, 11, 20), "ConsolidatedTradesDerivatives-2026-11-20-no-result.csv"),
            (date(2026, 11, 27), "ConsolidatedTradesDerivatives-2026-11-27-extract.csv"),
        ):
            key = _build_s3_key(report.section, "ConsolidatedTradesDerivatives", trade_date)
            s3_bucket.put_object(
                Bucket="test-bucket", Key=key, Body=(_BDI_FIXTURES / name).read_bytes()
            )

        df = api.read_bdi_report(
            "ConsolidatedTradesDerivatives", dates=[date(2026, 11, 20), date(2026, 11, 27)]
        )

        assert len(df) == 13
        assert df.columns[0] == "report_date"
        assert set(df["report_date"]) == {pd.Timestamp("2026-11-27")}

    def test_short_sunday_file_reads_as_an_empty_day(self, s3_bucket):
        extract = (_BDI_FIXTURES / "InstrumentsDerivatives-2026-11-27-extract.csv").read_bytes()
        sunday = (
            _BDI_FIXTURES / "InstrumentsDerivatives-2026-11-22-no-result-short.csv"
        ).read_bytes()
        self._put(s3_bucket, date(2026, 11, 22), sunday)
        self._put(s3_bucket, date(2026, 11, 27), extract)

        df = api.read_bdi_report(
            "InstrumentsDerivatives", dates=[date(2026, 11, 22), date(2026, 11, 27)]
        )

        assert len(df) == 13
        assert set(df["report_date"]) == {pd.Timestamp("2026-11-27")}

    def test_di_over_row_is_labelled_with_its_s3_date(self, s3_bucket):
        report = CATALOG_BY_NAME["DIover"]
        for trade_date, name in (
            (date(2026, 11, 19), "DIover-2026-11-19-average-above-selic.csv"),
            (date(2026, 11, 20), "DIover-2026-11-20-no-result.csv"),
            (date(2026, 11, 22), "DIover-2026-11-22-no-result-short.csv"),
            (date(2026, 11, 27), "DIover-2026-11-27.csv"),
        ):
            key = _build_s3_key(report.section, "DIover", trade_date)
            s3_bucket.put_object(
                Bucket="test-bucket", Key=key, Body=(_BDI_FIXTURES / name).read_bytes()
            )

        df = api.read_bdi_report(
            "DIover",
            dates=[date(2026, 11, 19), date(2026, 11, 20), date(2026, 11, 22), date(2026, 11, 27)],
        )

        assert df["report_date"].tolist() == [
            pd.Timestamp("2026-11-19"), pd.Timestamp("2026-11-27"),
        ]
        assert df["average_rate"].tolist() == pytest.approx([13.66, 13.65])

    def test_indexes_rows_are_labelled_and_repairs_are_logged_with_the_date(
        self, s3_bucket, caplog
    ):
        report = CATALOG_BY_NAME["INDEXES"]
        for trade_date, name in (
            (date(2026, 10, 28), "INDEXES-2026-10-28-repeated-lines.csv"),
            (date(2026, 11, 28), "INDEXES-2026-11-28-no-result.csv"),
        ):
            key = _build_s3_key(report.section, "INDEXES", trade_date)
            s3_bucket.put_object(
                Bucket="test-bucket", Key=key, Body=(_BDI_FIXTURES / name).read_bytes()
            )

        with caplog.at_level(logging.WARNING):
            df = api.read_bdi_report("INDEXES", dates=[date(2026, 10, 28), date(2026, 11, 28)])

        assert len(df) == 33
        assert set(df["report_date"]) == {pd.Timestamp("2026-10-28")}
        assert "'INDEXES' 2026-10-28: B3 repeated the lines of 2 sub-block(s)" in caplog.text

    def test_day_failing_layout_checks_stops_the_read_with_its_date(self, s3_bucket, caplog):
        extract = (_BDI_FIXTURES / "InstrumentsDerivatives-2026-11-27-extract.csv").read_bytes()
        broken = extract.replace("Dias úteis".encode(), b"Dias uteis")
        self._put(s3_bucket, date(2026, 11, 26), broken)
        self._put(s3_bucket, date(2026, 11, 27), extract)

        with pytest.raises(BDIFormatError, match="header not found") as raised:
            api.read_bdi_report(
                "InstrumentsDerivatives", dates=[date(2026, 11, 25), date(2026, 11, 26)]
            )

        assert raised.value.trade_date == date(2026, 11, 26)
        assert raised.value.report == "InstrumentsDerivatives"
        # The missing 25th is still only a warning.
        assert "No 'InstrumentsDerivatives' report in S3 for 2026-11-25" in caplog.text


class TestReadTickByTick:
    def _parquet_bytes(self, trade_date: date) -> bytes:
        df = pd.DataFrame({"symbol": ["PETR4"], "trade_date": [trade_date]})
        buffer = io.BytesIO()
        df.to_parquet(buffer, index=False)
        return buffer.getvalue()

    def test_single_date(self, s3_bucket, sample_trade_date):
        cfg = FeedType.RV.config
        key = _build_s3_key_ticks(cfg.s3_prefix_ticks, sample_trade_date)
        s3_bucket.put_object(
            Bucket="test-bucket", Key=key, Body=self._parquet_bytes(sample_trade_date)
        )

        df = api.read_tick_by_tick(FeedType.RV, dates=sample_trade_date)

        assert len(df) == 1
        assert df["symbol"].iloc[0] == "PETR4"

    def test_concatenates_multiple_dates(self, s3_bucket):
        cfg = FeedType.RV.config
        dates = [date(2026, 6, 29), date(2026, 6, 30)]
        for trade_date in dates:
            key = _build_s3_key_ticks(cfg.s3_prefix_ticks, trade_date)
            s3_bucket.put_object(
                Bucket="test-bucket", Key=key, Body=self._parquet_bytes(trade_date)
            )

        df = api.read_tick_by_tick(FeedType.RV, dates=dates)

        assert len(df) == 2

    def test_missing_date_is_skipped_with_warning(self, s3_bucket, caplog):
        cfg = FeedType.RV.config
        present_date = date(2026, 6, 30)
        missing_date = date(2026, 6, 29)
        key = _build_s3_key_ticks(cfg.s3_prefix_ticks, present_date)
        s3_bucket.put_object(
            Bucket="test-bucket", Key=key, Body=self._parquet_bytes(present_date)
        )

        df = api.read_tick_by_tick(FeedType.RV, dates=[missing_date, present_date])

        assert len(df) == 1
        assert f"No ticks Parquet in S3 for {missing_date}" in caplog.text

    def test_all_dates_missing_returns_empty_dataframe(self, s3_bucket, sample_trade_date):
        df = api.read_tick_by_tick(FeedType.RV, dates=sample_trade_date)

        assert df.empty

# --- Single-date files ---

_TICKS_KEY_DATE = date(2026, 6, 30)


def _ticks_key(trade_date: date = _TICKS_KEY_DATE) -> str:
    return _build_s3_key_ticks(FeedType.DERIV.config.s3_prefix_ticks, trade_date)


def _client_error(code: str) -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": code}}, "GetObject")


class _FailingClient:
    def __init__(self, error: Exception) -> None:
        self.error: Exception = error

    def get_object(self, **_: str) -> dict:
        raise self.error


class _BrokenBody:
    """Yields one chunk, then fails as a dropped connection would."""

    def iter_chunks(self, _: int):
        yield b"partial"
        raise ConnectionError("connection dropped")


class _BrokenBodyClient:
    def get_object(self, **_: str) -> dict:
        return {"Body": _BrokenBody()}


class TestFetchTickByTickFile:
    def test_writes_file_and_reports_hash_size_and_key(self, s3_bucket, tmp_path):
        content = b"parquet-bytes" * 1000
        s3_bucket.put_object(Bucket="test-bucket", Key=_ticks_key(), Body=content)
        dest = tmp_path / "cache" / "deriv" / "2026-06-30.parquet"

        fetched = api.fetch_tick_by_tick_file(FeedType.DERIV, "2026-06-30", dest)

        assert dest.read_bytes() == content
        assert fetched.path == dest
        assert fetched.s3_key == _ticks_key()
        assert fetched.sha256 == hashlib.sha256(content).hexdigest()
        assert fetched.size_bytes == len(content)
        assert fetched.version_id is None
        assert list(dest.parent.iterdir()) == [dest]

    def test_version_id_when_bucket_is_versioned(self, s3_bucket, tmp_path):
        s3_bucket.put_bucket_versioning(
            Bucket="test-bucket", VersioningConfiguration={"Status": "Enabled"}
        )
        put = s3_bucket.put_object(Bucket="test-bucket", Key=_ticks_key(), Body=b"v1")

        fetched = api.fetch_tick_by_tick_file(
            FeedType.DERIV, _TICKS_KEY_DATE, tmp_path / "t.parquet"
        )

        assert fetched.version_id == put["VersionId"]

    def test_existing_dest_is_overwritten(self, s3_bucket, tmp_path):
        s3_bucket.put_object(Bucket="test-bucket", Key=_ticks_key(), Body=b"new")
        dest = tmp_path / "t.parquet"
        dest.write_bytes(b"old content")

        api.fetch_tick_by_tick_file(FeedType.DERIV, _TICKS_KEY_DATE, dest)

        assert dest.read_bytes() == b"new"

    def test_missing_object_raises_file_not_found_and_writes_nothing(
        self, s3_bucket, tmp_path
    ):
        dest = tmp_path / "cache" / "t.parquet"

        with pytest.raises(FileNotFoundError, match="S3 object not found"):
            api.fetch_tick_by_tick_file(FeedType.DERIV, _TICKS_KEY_DATE, dest)

        assert not dest.parent.exists()

    def test_access_error_is_not_turned_into_file_not_found(self, monkeypatch, tmp_path):
        monkeypatch.setattr(
            _client, "build_s3_client", lambda: _FailingClient(_client_error("AccessDenied"))
        )

        with pytest.raises(ClientError) as raised:
            api.fetch_tick_by_tick_file(FeedType.DERIV, _TICKS_KEY_DATE, tmp_path / "t.parquet")

        assert not isinstance(raised.value, FileNotFoundError)
        assert raised.value.response["Error"]["Code"] == "AccessDenied"

    def test_failed_download_keeps_old_dest_and_removes_temporary(
        self, monkeypatch, tmp_path
    ):
        monkeypatch.setattr(_client, "build_s3_client", _BrokenBodyClient)
        dest = tmp_path / "t.parquet"
        dest.write_bytes(b"previous good file")

        with pytest.raises(ConnectionError):
            api.fetch_tick_by_tick_file(FeedType.DERIV, _TICKS_KEY_DATE, dest)

        assert dest.read_bytes() == b"previous good file"
        assert list(tmp_path.iterdir()) == [dest]


class TestFetchBdiReportFile:
    def test_report_without_parser_is_fetched_unparsed(self, s3_bucket, tmp_path):
        report = CATALOG_BY_NAME["DIover"]
        key = _build_s3_key(report.section, "DIover", _TICKS_KEY_DATE)
        content = "Número de operações;Taxa selic\n10;14,90\n".encode("utf-8-sig")
        s3_bucket.put_object(Bucket="test-bucket", Key=key, Body=content)
        dest = tmp_path / "DIover" / "2026-06-30.csv"

        fetched = api.fetch_bdi_report_file("DIover", "2026-06-30", dest)

        assert dest.read_bytes() == content
        assert fetched.s3_key == key
        assert fetched.sha256 == hashlib.sha256(content).hexdigest()

    def test_unknown_report_raises_key_error(self, s3_bucket, tmp_path):
        with pytest.raises(KeyError, match="Unknown BDI report"):
            api.fetch_bdi_report_file("NotARealReport", _TICKS_KEY_DATE, tmp_path / "x.csv")

    def test_missing_object_raises_file_not_found(self, s3_bucket, tmp_path):
        with pytest.raises(FileNotFoundError):
            api.fetch_bdi_report_file("DIover", _TICKS_KEY_DATE, tmp_path / "x.csv")


class TestReadTickByTickMetadata:
    @staticmethod
    def _provenance() -> TicksProvenance:
        return TicksProvenance(
            feed                 = "DERIV",
            trade_date           = "2026-06-30",
            source_zip_name      = "20260630_NEGOCIOSBMF.zip",
            source_zip_sha256    = "ab" * 32,
            source_txt_name      = "NEGOCIOSBMF.txt",
            source_txt_row_count = 50_000,
            schema_version       = 1,
            row_count            = 50_000,
            timestamp_null_count = 0,
            timezone             = "America/Sao_Paulo",
            collector_version    = __version__,
            collector_commit     = "abc1234",
            created_at_utc       = "2026-07-01T03:00:00+00:00",
        )

    @staticmethod
    def _parquet(table: pa.Table) -> bytes:
        buffer = io.BytesIO()
        pq.write_table(table, buffer)
        return buffer.getvalue()

    def test_reads_provenance_from_footer(self, s3_bucket):
        provenance = self._provenance()
        table = with_provenance(pa.table({"price": list(range(50_000))}), provenance)
        s3_bucket.put_object(Bucket="test-bucket", Key=_ticks_key(), Body=self._parquet(table))

        result = api.read_tick_by_tick_metadata(FeedType.DERIV, "2026-06-30")

        assert result == provenance

    def _put_ticks_with_provenance(self, s3_bucket) -> None:
        table = with_provenance(pa.table({"price": list(range(50_000))}), self._provenance())
        s3_bucket.put_object(Bucket="test-bucket", Key=_ticks_key(), Body=self._parquet(table))

    def test_second_get_carries_first_etag_and_no_version(self, s3_bucket, monkeypatch):
        s3_bucket.put_bucket_versioning(
            Bucket="test-bucket", VersioningConfiguration={"Status": "Enabled"}
        )
        self._put_ticks_with_provenance(s3_bucket)
        calls: list[dict] = []
        responses: list[dict] = []

        class _RecordingClient:
            def get_object(self, **options: str) -> dict:
                calls.append(options)
                response = s3_bucket.get_object(**options)
                responses.append(response)
                return response

        monkeypatch.setattr(_client, "build_s3_client", _RecordingClient)

        api.read_tick_by_tick_metadata(FeedType.DERIV, _TICKS_KEY_DATE)

        assert len(calls) == 2
        assert calls[0]["Range"] == "bytes=-8"
        assert calls[1]["Range"].startswith("bytes=-")
        assert calls[1]["IfMatch"] == responses[0]["ETag"]
        # Asking for a version would need s3:GetObjectVersion.
        assert all("VersionId" not in call for call in calls)

    def test_object_overwritten_between_gets_raises_object_changed(
        self, s3_bucket, monkeypatch
    ):
        self._put_ticks_with_provenance(s3_bucket)
        replacement = self._parquet(pa.table({"price": [1]}))
        calls: list[dict] = []

        class _OverwritingClient:
            # Another writer replaces the object right after the first GET.
            def get_object(self, **options: str) -> dict:
                response = s3_bucket.get_object(**options)
                if not calls:
                    s3_bucket.put_object(Bucket="test-bucket", Key=_ticks_key(), Body=replacement)
                calls.append(options)
                return response

        monkeypatch.setattr(_client, "build_s3_client", _OverwritingClient)

        with pytest.raises(S3ObjectChangedError, match="changed while its footer"):
            api.read_tick_by_tick_metadata(FeedType.DERIV, _TICKS_KEY_DATE)

    def test_object_changed_is_not_file_not_found(self):
        assert not issubclass(S3ObjectChangedError, FileNotFoundError)

    def test_footer_without_provenance_raises_value_error(self, s3_bucket):
        table = pa.table({"price": [1, 2, 3]})
        s3_bucket.put_object(Bucket="test-bucket", Key=_ticks_key(), Body=self._parquet(table))

        with pytest.raises(ValueError, match="no valid provenance"):
            api.read_tick_by_tick_metadata(FeedType.DERIV, _TICKS_KEY_DATE)

    def test_non_parquet_object_raises_value_error(self, s3_bucket):
        s3_bucket.put_object(Bucket="test-bucket", Key=_ticks_key(), Body=b"not a parquet file")

        with pytest.raises(ValueError, match="is not a Parquet file"):
            api.read_tick_by_tick_metadata(FeedType.DERIV, _TICKS_KEY_DATE)

    def test_missing_object_raises_file_not_found(self, s3_bucket):
        with pytest.raises(FileNotFoundError):
            api.read_tick_by_tick_metadata(FeedType.DERIV, _TICKS_KEY_DATE)


def test_public_names_are_exported():
    from b3_data_collector import reader

    assert reader.FetchedFile is api.FetchedFile
    assert reader.TicksProvenance is TicksProvenance
    assert reader.S3ObjectChangedError is S3ObjectChangedError
    assert reader.BDIFormatError is BDIFormatError
    for name in (
        "fetch_bdi_report_file",
        "fetch_tick_by_tick_file",
        "read_tick_by_tick_metadata",
    ):
        assert name in reader.__all__
