# tests/test_run_daily_lookback.py

"""Daily runners: 21-day look-back, holidays are not failures, dead archive falls back."""

from __future__ import annotations

from dataclasses import replace
from datetime import date

import pytest

from b3_data_collector import common
from b3_data_collector.bdi import run_daily as bdi_daily
from b3_data_collector.tick_by_tick import run_daily as ticks_daily
from b3_data_collector.tick_by_tick._models import (
    DateResult,
    PipelineResult,
    StageStatus,
)
from b3_data_collector.tick_by_tick.recheck import RecheckResult

TODAY     = date(2026, 12, 3)  # Thursday
YESTERDAY = date(2026, 12, 2)
WINDOW    = (date(2026, 11, 12), YESTERDAY)


class _BdiResult:
    failed = 0


def _exit_code(module) -> int:
    with pytest.raises(SystemExit) as exit_info:
        module.main()
    return exit_info.value.code


def _ticks_result(*date_results: DateResult) -> PipelineResult:
    return PipelineResult(results=list(date_results))


@pytest.fixture
def ticks_runner(monkeypatch):
    """Ticks runner with logging, retention and the clock stubbed; returns the list of pipeline calls."""
    monkeypatch.setattr(ticks_daily, "_configure_logging", lambda: None)
    monkeypatch.setattr(ticks_daily, "today_b3", lambda: TODAY)
    monkeypatch.setattr(ticks_daily, "prune_local_files", lambda *a, **k: None)
    monkeypatch.setattr(ticks_daily, "archive_reachable", lambda: True)
    # Existing runner tests never touch an archive: the recheck is stubbed.
    monkeypatch.setattr(ticks_daily, "run_recheck", lambda today: RecheckResult())
    calls: list[dict] = []

    def use(result: PipelineResult) -> list[dict]:
        monkeypatch.setattr(ticks_daily, "run_pipeline", lambda **kw: calls.append(kw) or result)
        return calls

    return use


@pytest.fixture
def bdi_runner(monkeypatch):
    monkeypatch.setattr(bdi_daily, "_configure_logging", lambda: None)
    monkeypatch.setattr(bdi_daily, "today_b3", lambda: TODAY)
    monkeypatch.setattr(bdi_daily, "archive_reachable", lambda: True)
    calls: list[dict] = []
    monkeypatch.setattr(bdi_daily, "run_bdi_pipeline", lambda **kw: calls.append(kw) or _BdiResult())
    return calls


# --- ticks ---

def test_ticks_runner_processes_21_day_window_for_both_feeds(ticks_runner):
    calls = ticks_runner(_ticks_result())
    assert _exit_code(ticks_daily) == 0
    assert [c["dates"] for c in calls] == [WINDOW, WINDOW]
    assert all(c["overwrite"] is False for c in calls)


def test_ticks_holiday_404_is_not_a_failure(ticks_runner):
    holiday = DateResult(
        trade_date=date(2026, 11, 20),
        download=StageStatus.UNAVAILABLE,
        error="No data available on B3 for 2026-11-20.",
    )
    ticks_runner(_ticks_result(holiday))
    assert _exit_code(ticks_daily) == 0


def test_ticks_real_failure_still_exits_1(ticks_runner):
    broken = DateResult(
        trade_date=date(2026, 11, 3),
        download=StageStatus.FAILED,
        error="Download failed for 2026-11-03.",
    )
    ticks_runner(_ticks_result(broken))
    assert _exit_code(ticks_daily) == 1


def test_ticks_dead_archive_falls_back_to_yesterday(ticks_runner, monkeypatch):
    calls = ticks_runner(_ticks_result())
    monkeypatch.setattr(ticks_daily, "archive_reachable", lambda: False)
    _exit_code(ticks_daily)
    assert [c["dates"] for c in calls] == [YESTERDAY, YESTERDAY]


def test_ticks_recheck_failure_exits_1(ticks_runner, monkeypatch):
    ticks_runner(_ticks_result())
    monkeypatch.setattr(
        ticks_daily, "run_recheck", lambda today: RecheckResult(refused=[("rv", date(2026, 11, 20))])
    )
    assert _exit_code(ticks_daily) == 1


def test_ticks_recheck_ok_exits_0_and_gets_today(ticks_runner, monkeypatch):
    ticks_runner(_ticks_result())
    seen = []
    monkeypatch.setattr(ticks_daily, "run_recheck", lambda today: seen.append(today) or RecheckResult())
    assert _exit_code(ticks_daily) == 0
    assert seen == [TODAY]


def test_ticks_unreachable_skips_recheck(ticks_runner, monkeypatch):
    ticks_runner(_ticks_result())
    monkeypatch.setattr(ticks_daily, "archive_reachable", lambda: False)
    monkeypatch.setattr(ticks_daily, "run_recheck", lambda today: pytest.fail("recheck must not run"))
    assert _exit_code(ticks_daily) == 0


def test_ticks_lookback_still_21_and_recheck_27():
    from b3_data_collector.tick_by_tick import recheck
    assert ticks_daily.LOOKBACK_DAYS == 21
    assert recheck.RECHECK_DAYS == 27


# --- BDI ---

def test_bdi_runner_processes_21_day_window(bdi_runner):
    assert _exit_code(bdi_daily) == 0
    # BDI asks for the weekdays only (upstream's last_business_days): the same
    # 21-day span, without the weekend placeholders.
    [dates] = [c["dates"] for c in bdi_runner]
    assert (dates[0], dates[-1]) == WINDOW
    assert len(dates) == 15 and all(d.weekday() < 5 for d in dates)
    assert bdi_runner[0].get("overwrite", False) is False


def test_bdi_dead_archive_exits_1_without_fetching(bdi_runner, monkeypatch):
    monkeypatch.setattr(bdi_daily, "archive_reachable", lambda: False)
    assert _exit_code(bdi_daily) == 1
    assert bdi_runner == []


# --- archive_reachable (folder backend) ---

def test_archive_reachable_true_for_existing_folder(monkeypatch, tmp_path):

    monkeypatch.setattr(common, "settings", replace(common.settings, B3_STORAGE_DIR=str(tmp_path)))
    assert common.archive_reachable() is True


def test_archive_reachable_false_for_missing_folder(monkeypatch, tmp_path):

    missing = tmp_path / "not-mounted"
    monkeypatch.setattr(common, "settings", replace(common.settings, B3_STORAGE_DIR=str(missing)))
    assert common.archive_reachable() is False
    assert not missing.exists()


# --- archive_reachable (S3 backend, stubbed client) ---

class _HeadRaises:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    def head_object(self, **_kwargs):
        raise self.exc


def test_archive_reachable_s3_403_counts_as_reachable(monkeypatch):
    from botocore.exceptions import ClientError
    denied = ClientError({"Error": {"Code": "403", "Message": "Forbidden"}}, "HeadObject")
    monkeypatch.setattr(common, "build_s3_client", lambda: _HeadRaises(denied))
    assert common.archive_reachable() is True


def test_archive_reachable_s3_network_error_is_unreachable(monkeypatch):
    from botocore.exceptions import EndpointConnectionError
    down = EndpointConnectionError(endpoint_url="https://s3.example")
    monkeypatch.setattr(common, "build_s3_client", lambda: _HeadRaises(down))
    assert common.archive_reachable() is False
