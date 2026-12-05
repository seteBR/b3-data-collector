# tests/trade_information/test_trade_information.py

"""TradeInformationConsolidated: two-step B3 download, archive, daily runner. Network mocked, archive in tmp_path."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest
import requests

from b3_data_collector import common
from b3_data_collector.common import StageStatus
from b3_data_collector.trade_information import _client, pipeline, run_daily
from b3_data_collector.trade_information._client import fetch_trade_information

DAY = date(2026, 12, 4)
STEP1 = _client._REQUEST_URL
STEP2 = _client._DOWNLOAD_URL
GOOD = (
    "Status do Arquivo: Final\n"
    f"{_client._HEADER}\n"
    "2026-12-04;PETR4;BRPETRACNPR6;CASH;1;2;1,5;2;0,1;;;;10;100;150,0\n"
).encode()


@pytest.fixture(autouse=True)
def _no_step_pause(monkeypatch):
    monkeypatch.setattr(_client, "_STEP_PAUSE_SECONDS", 0)


def _b3(requests_mock, *, step1_status=200, token="tok", body=GOOD):
    requests_mock.get(STEP1, status_code=step1_status, json={"token": token} if step1_status == 200 else {})
    requests_mock.get(STEP2, content=body)


# --- client ---

class TestFetch:
    def test_two_step_download_returns_the_file(self, requests_mock):
        _b3(requests_mock)
        assert fetch_trade_information(DAY) == GOOD
        first, second = requests_mock.request_history
        assert first.qs == {"filename": ["tradeinformationconsolidated"], "date": ["2026-12-04"]}
        assert second.qs == {"token": ["tok"]}

    def test_step1_400_is_unavailable(self, requests_mock):
        _b3(requests_mock, step1_status=400)
        assert fetch_trade_information(DAY) is None

    def test_empty_body_is_unavailable(self, requests_mock):
        _b3(requests_mock, body=b"")
        assert fetch_trade_information(DAY) is None

    def test_non_final_status_raises(self, requests_mock):
        _b3(requests_mock, body=GOOD.replace(b"Final", b"Parcial"))
        with pytest.raises(ValueError, match="Final"):
            fetch_trade_information(DAY)

    def test_wrong_header_raises(self, requests_mock):
        _b3(requests_mock, body=b"Status do Arquivo: Final\nsomething;else\n1;2\n")
        with pytest.raises(ValueError, match="header"):
            fetch_trade_information(DAY)

    def test_no_data_rows_raises(self, requests_mock):
        _b3(requests_mock, body=f"Status do Arquivo: Final\n{_client._HEADER}\n".encode())
        with pytest.raises(ValueError, match="data"):
            fetch_trade_information(DAY)

    def test_truncated_data_row_raises(self, requests_mock):
        """A body cut off mid-row must never be archived (Codex review 2026-12-05)."""
        _b3(requests_mock, body=GOOD + b"2026-12-04;VALE3;BRVALEACNOR0;CASH;1;2\n")
        with pytest.raises(ValueError, match="row"):
            fetch_trade_information(DAY)

    def test_truncated_last_field_raises(self, requests_mock):
        """Cut inside the final field ('150,0' -> '15') keeps the field count; the missing newline gives it away."""
        _b3(requests_mock, body=GOOD[:-4])
        with pytest.raises(ValueError, match="newline"):
            fetch_trade_information(DAY)

    def test_pauses_between_token_and_download(self, requests_mock, monkeypatch):
        events = []
        requests_mock.get(STEP1, json={"token": "tok"})
        requests_mock.get(STEP2, content=GOOD)
        real_get = _client.requests.get
        monkeypatch.setattr(_client.requests, "get", lambda *a, **k: events.append("get") or real_get(*a, **k))
        monkeypatch.setattr(_client.time, "sleep", lambda s: events.append(f"sleep {s}"))

        fetch_trade_information(DAY)

        assert events == ["get", "sleep 0", "get"]

    def test_server_error_raises(self, requests_mock):
        _b3(requests_mock, step1_status=500)
        with pytest.raises(requests.HTTPError):
            fetch_trade_information(DAY)


# --- pipeline (folder archive) ---

@pytest.fixture
def archive(tmp_path, monkeypatch):
    root = tmp_path / "archive"
    root.mkdir()
    monkeypatch.setattr(common, "settings", replace(common.settings, B3_STORAGE_DIR=str(root)))
    monkeypatch.setattr(pipeline, "_PAUSE_SECONDS", 0)
    return root


def _archived(root) -> list[str]:
    return sorted(p.name for p in (root / "b3/trade_information_consolidated").rglob("*.csv"))


class TestPipeline:
    def test_archives_raw_file_under_year_key(self, requests_mock, archive):
        _b3(requests_mock)
        result = pipeline.run_trade_information([DAY])

        assert result.statuses == {DAY: StageStatus.SUCCESS}
        path = archive / "b3/trade_information_consolidated/year=2026/2026-12-04.csv"
        assert path.read_bytes() == GOOD

    def test_archived_day_is_skipped_without_calling_b3(self, requests_mock, archive):
        _b3(requests_mock)
        pipeline.run_trade_information([DAY])
        calls = requests_mock.call_count

        result = pipeline.run_trade_information([DAY])

        assert result.statuses == {DAY: StageStatus.SKIPPED}
        assert requests_mock.call_count == calls

    def test_unavailable_day_is_not_a_failure_and_nothing_archived(self, requests_mock, archive):
        _b3(requests_mock, step1_status=400)
        result = pipeline.run_trade_information([DAY])

        assert result.statuses == {DAY: StageStatus.UNAVAILABLE}
        assert result.failed_dates == []
        assert _archived(archive) == []

    def test_bad_file_is_failed_and_never_archived(self, requests_mock, archive):
        _b3(requests_mock, body=GOOD.replace(b"Final", b"Parcial"))
        result = pipeline.run_trade_information([DAY])

        assert result.failed_dates == [DAY]
        assert _archived(archive) == []

    def test_one_failure_does_not_stop_other_days(self, requests_mock, archive):
        other = date(2026, 12, 3)
        requests_mock.get(STEP1, [{"status_code": 500}, {"json": {"token": "tok"}}])
        requests_mock.get(STEP2, content=GOOD)

        result = pipeline.run_trade_information([other, DAY])

        assert result.statuses == {other: StageStatus.FAILED, DAY: StageStatus.SUCCESS}


# --- daily runner ---

@pytest.fixture
def runner(monkeypatch):
    monkeypatch.setattr(run_daily, "_configure_logging", lambda: None)
    monkeypatch.setattr(run_daily, "today_b3", lambda: date(2026, 12, 3))
    monkeypatch.setattr(run_daily, "archive_reachable", lambda: True)
    monkeypatch.setattr("sys.argv", ["run_daily"])
    calls = []

    def use(result):
        monkeypatch.setattr(run_daily, "run_trade_information", lambda dates: calls.append(dates) or result)
        return calls

    return use


def _exit(module) -> int:
    with pytest.raises(SystemExit) as info:
        module.main()
    return info.value.code


class TestRunDaily:
    def test_processes_21_day_weekday_window(self, runner):
        calls = runner(pipeline.TradeInformationResult({}))
        assert _exit(run_daily) == 0
        assert calls[0][0] == date(2026, 11, 12) and calls[0][-1] == date(2026, 12, 2)
        assert all(d.weekday() < 5 for d in calls[0])

    def test_unavailable_only_exits_0(self, runner):
        runner(pipeline.TradeInformationResult({DAY: StageStatus.UNAVAILABLE}))
        assert _exit(run_daily) == 0

    def test_failure_exits_1(self, runner):
        runner(pipeline.TradeInformationResult({DAY: StageStatus.FAILED}))
        assert _exit(run_daily) == 1

    def test_dead_archive_exits_1_without_fetching(self, runner, monkeypatch):
        calls = runner(pipeline.TradeInformationResult({}))
        monkeypatch.setattr(run_daily, "archive_reachable", lambda: False)
        assert _exit(run_daily) == 1
        assert calls == []

    def test_empty_range_exits_0_without_fetching(self, runner, monkeypatch):
        calls = runner(pipeline.TradeInformationResult({}))
        monkeypatch.setattr("sys.argv", ["run_daily", "--since", "2026-12-03"])
        assert _exit(run_daily) == 0
        assert calls == []

    def test_backfill_range_from_argv(self, runner, monkeypatch):
        calls = runner(pipeline.TradeInformationResult({}))
        monkeypatch.setattr("sys.argv", ["run_daily", "--since", "2025-06-10"])
        assert _exit(run_daily) == 0
        assert calls[0][0] == date(2025, 6, 10) and calls[0][-1] == date(2026, 12, 2)
