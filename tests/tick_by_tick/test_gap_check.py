# tests/tick_by_tick/test_gap_check.py

"""Tick gap alert: P1 as trading calendar, 7-27 day window, Telegram delivery best-effort. Archive in tmp_path."""

from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta

import pytest

from b3_data_collector import common
from b3_data_collector.tick_by_tick import gap_check
from b3_data_collector.trade_information.pipeline import archive_key as tic_key

TODAY = date(2026, 12, 10)  # Thursday


@pytest.fixture
def archive(tmp_path, monkeypatch):
    root = tmp_path / "archive"
    root.mkdir()
    monkeypatch.setattr(common, "settings", replace(common.settings, B3_STORAGE_DIR=str(root)))
    return root


def _put(root, key: str) -> None:
    path = root / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")


def _session(root, d: date, *, rv=True, deriv=True) -> None:
    """Archive P1 for d (= B3 traded) and the requested tick files."""
    _put(root, tic_key(d))
    if rv:
        _put(root, f"b3/tick_by_tick/rv/ticks/year={d:%Y}/{d}.parquet")
    if deriv:
        _put(root, f"b3/tick_by_tick/deriv/ticks/year={d:%Y}/{d}.parquet")


def _weekdays(start: date, end: date) -> list[date]:
    return [start + timedelta(n) for n in range((end - start).days + 1) if (start + timedelta(n)).weekday() < 5]


# --- find_tick_gaps ---

class TestFindTickGaps:
    def test_complete_archive_has_no_gaps(self, archive):
        for d in _weekdays(TODAY - timedelta(27), TODAY - timedelta(7)):
            _session(archive, d)
        assert gap_check.find_tick_gaps(TODAY) == []

    def test_missing_tick_file_on_a_trading_day_is_a_gap(self, archive):
        for d in _weekdays(TODAY - timedelta(27), TODAY - timedelta(7)):
            _session(archive, d, deriv=(d != date(2026, 11, 25)))
        assert gap_check.find_tick_gaps(TODAY) == [(date(2026, 11, 25), ["DERIV"])]

    def test_holiday_without_p1_never_alerts(self, archive):
        for d in _weekdays(TODAY - timedelta(27), TODAY - timedelta(7)):
            if d != date(2026, 11, 20):  # holiday: B3 has neither P1 nor ticks
                _session(archive, d)
        assert gap_check.find_tick_gaps(TODAY) == []

    def test_window_bounds_are_7_and_27_days(self, archive):
        too_recent, too_old = TODAY - timedelta(6), TODAY - timedelta(28)
        first, last = TODAY - timedelta(27), TODAY - timedelta(7)
        for d in (too_recent, too_old, first, last):
            _session(archive, d, rv=False, deriv=False)
        gaps = [d for d, _ in gap_check.find_tick_gaps(TODAY)]
        assert first.weekday() < 5 and last.weekday() < 5
        assert gaps == [first, last]


# --- main ---

@pytest.fixture
def checker(monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(gap_check, "_configure_logging", lambda: None)
    monkeypatch.setattr(gap_check, "today_b3", lambda: TODAY)
    monkeypatch.setattr(gap_check, "archive_reachable", lambda: True)
    monkeypatch.setattr(gap_check, "send_alert", sent.append)
    return sent


def _exit() -> int:
    with pytest.raises(SystemExit) as info:
        gap_check.main()
    return info.value.code


class TestMain:
    def test_no_gaps_exits_0_silently(self, checker, monkeypatch):
        monkeypatch.setattr(gap_check, "find_tick_gaps", lambda today: [])
        assert _exit() == 0
        assert checker == []

    def test_gaps_send_one_alert_with_days_left_and_exit_1(self, checker, monkeypatch):
        monkeypatch.setattr(gap_check, "find_tick_gaps",
                            lambda today: [(date(2026, 11, 13), ["RV", "DERIV"]), (date(2026, 11, 25), ["DERIV"])])
        assert _exit() == 1
        assert len(checker) == 1
        assert "2026-11-13 RV+DERIV (1 day left)" in checker[0]
        assert "2026-11-25 DERIV (13 days left)" in checker[0]

    def test_archive_down_alerts_and_exits_1(self, checker, monkeypatch):
        monkeypatch.setattr(gap_check, "archive_reachable", lambda: False)
        assert _exit() == 1
        assert len(checker) == 1 and "unreachable" in checker[0]

    def test_scan_error_alerts_and_exits_1(self, checker, monkeypatch):
        def boom(today):
            raise OSError("EIO on NFS")
        monkeypatch.setattr(gap_check, "find_tick_gaps", boom)
        assert _exit() == 1
        assert len(checker) == 1 and "archive check failed" in checker[0] and "EIO" in checker[0]


# --- send_alert (common) ---

class TestSendAlert:
    def _set(self, monkeypatch, token="T0K", chat="42"):
        monkeypatch.setattr(common, "settings",
                            replace(common.settings, TELEGRAM_BOT_TOKEN=token, TELEGRAM_CHAT_ID=chat))

    def test_posts_to_telegram(self, monkeypatch, requests_mock):
        self._set(monkeypatch)
        m = requests_mock.post("https://api.telegram.org/botT0K/sendMessage", json={"ok": True})
        common.send_alert("hello")
        assert m.called and m.last_request.json() == {"chat_id": "42", "text": "hello"}

    def test_unset_token_skips_without_network(self, monkeypatch, requests_mock):
        self._set(monkeypatch, token="", chat="")
        common.send_alert("hello")
        assert requests_mock.call_count == 0

    def test_telegram_failure_never_raises_nor_logs_token(self, monkeypatch, requests_mock, caplog):
        self._set(monkeypatch)
        requests_mock.post("https://api.telegram.org/botT0K/sendMessage", status_code=500)
        common.send_alert("hello")  # must not raise
        assert "T0K" not in caplog.text

    def test_network_exception_with_token_in_url_never_raises_nor_logs_token(
        self, monkeypatch, requests_mock, caplog
    ):
        import requests
        self._set(monkeypatch)
        requests_mock.post(
            "https://api.telegram.org/botT0K/sendMessage",
            exc=requests.ConnectionError("Max retries exceeded with url: /botT0K/sendMessage"),
        )
        common.send_alert("hello")  # must not raise
        assert "T0K" not in caplog.text
