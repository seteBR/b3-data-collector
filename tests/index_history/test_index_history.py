# tests/index_history/test_index_history.py

"""Yearly index history JSON: strict validation, final vs provisional keys, daily vs backfill. Network mocked."""

from __future__ import annotations

import base64
import json
from dataclasses import replace
from datetime import date

import pytest

from b3_data_collector import common
from b3_data_collector.common import StageStatus
from b3_data_collector.index_history import _client, pipeline, run
from b3_data_collector.index_history._client import fetch


def _rows(value="2,407.87", days=range(1, 32)):  # real format: en-us text or null (probed 2026-12-05)
    return [{"day": d, **{f"rateValue{m}": value for m in range(1, 13)}} for d in days]


def _body(rows) -> bytes:
    return json.dumps({"min": rows[0], "max": rows[0], "results": rows}).encode()


GOOD = _body(_rows())


def _url(index: str, year: int) -> str:
    p = base64.b64encode(json.dumps({"language": "en-us", "index": index, "year": year},
                                    separators=(",", ":")).encode()).decode()
    return f"{_client._BASE}/{p}"


@pytest.fixture(autouse=True)
def _no_pause(monkeypatch):
    monkeypatch.setattr(pipeline, "_PAUSE_SECONDS", 0)


class TestFetch:
    def test_valid_year_returns_body_and_uses_rb3_encoding(self, requests_mock):
        requests_mock.get(_url("IBOV", 1998), content=GOOD)
        assert fetch("IBOV", 1998) == GOOD
        assert requests_mock.last_request.verify is True  # TLS stays verified (unlike rb3)

    def test_results_null_is_unavailable(self, requests_mock):
        """A year before the index existed: B3 answers results=null (IFIX 2009, IBOV 1960)."""
        requests_mock.get(_url("IFIX", 2009), content=json.dumps({"min": None, "max": None, "results": None}).encode())
        assert fetch("IFIX", 2009) is None

    def test_all_null_is_unavailable(self, requests_mock):
        requests_mock.get(_url("IBOV", 1960), content=_body(_rows(value=None)))
        assert fetch("IBOV", 1960) is None

    @pytest.mark.parametrize("body", [
        b"not json",
        json.dumps({"results": "oops"}).encode(),
        json.dumps({"min": None}).encode(),                          # no results key
        _body(_rows()[:30]),                                         # 30 rows
        _body(_rows(days=[1] * 31)),                                 # duplicate days
        _body([{**r, "day": True} if r["day"] == 1 else r for r in _rows()]),  # bool is not a day
        _body([{k: v for k, v in r.items() if k != "rateValue7"} for r in _rows()]),  # missing a month
        _body(_rows(value="n/a")),                                   # value not a number
        _body(_rows(value=2407.87)),                                 # raw float: format changed, fail loudly
    ])
    def test_malformed_raises(self, requests_mock, body):
        requests_mock.get(_url("IBOV", 1998), content=body)
        with pytest.raises(ValueError):
            fetch("IBOV", 1998)


@pytest.fixture
def archive(tmp_path, monkeypatch):
    root = tmp_path / "archive"
    root.mkdir()
    monkeypatch.setattr(common, "settings", replace(common.settings, B3_STORAGE_DIR=str(root)))
    monkeypatch.setattr(pipeline, "INDICES", ("IBOV",))
    return root


def _files(root) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*.json"))


class TestPipeline:
    def test_daily_in_december_snapshots_current_year_and_finalizes_previous(self, requests_mock, archive):
        requests_mock.get(_url("IBOV", 2026), content=GOOD)
        requests_mock.get(_url("IBOV", 2025), content=GOOD)
        pipeline.run_index_history(today=date(2026, 12, 5))
        assert _files(archive) == [
            "b3/index_history/IBOV/current/2026-asof-2026-12-05.json",
            "b3/index_history/IBOV/year=2025.json",
        ]

    def test_daily_in_january_snapshots_previous_year_too(self, requests_mock, archive):
        requests_mock.get(_url("IBOV", 2027), content=GOOD)
        requests_mock.get(_url("IBOV", 2026), content=GOOD)
        pipeline.run_index_history(today=date(2027, 1, 20))
        assert _files(archive) == [
            "b3/index_history/IBOV/current/2026-asof-2027-01-20.json",
            "b3/index_history/IBOV/current/2027-asof-2027-01-20.json",
        ]

    def test_previous_year_finalized_from_feb_1(self, requests_mock, archive):
        requests_mock.get(_url("IBOV", 2027), content=GOOD)
        requests_mock.get(_url("IBOV", 2026), content=GOOD)
        pipeline.run_index_history(today=date(2027, 2, 1))
        assert "b3/index_history/IBOV/year=2026.json" in _files(archive)

    def test_snapshot_and_final_are_write_once(self, requests_mock, archive):
        requests_mock.get(_url("IBOV", 2027), content=GOOD)
        requests_mock.get(_url("IBOV", 2026), content=GOOD)
        pipeline.run_index_history(today=date(2027, 2, 1))
        calls = requests_mock.call_count
        result = pipeline.run_index_history(today=date(2027, 2, 1))
        assert set(result.statuses.values()) == {StageStatus.SKIPPED}
        assert requests_mock.call_count == calls

    def test_daily_never_scans_older_than_previous_year(self, requests_mock, archive):
        requests_mock.get(_url("IBOV", 2026), content=GOOD)
        requests_mock.get(_url("IBOV", 2025), content=GOOD)
        pipeline.run_index_history(today=date(2026, 12, 5))
        assert [h.url for h in requests_mock.request_history] == [_url("IBOV", 2026), _url("IBOV", 2025)]

    def test_backfill_archives_final_years_and_skips_empty_ones(self, requests_mock, archive):
        requests_mock.get(_url("IBOV", 2026), content=GOOD)
        requests_mock.get(_url("IBOV", 2025), content=GOOD)
        requests_mock.get(_url("IBOV", 2024), content=_body(_rows(value=None)))  # before inception
        result = pipeline.run_index_history(today=date(2026, 12, 5), since_year=2024)
        assert "b3/index_history/IBOV/year=2025.json" in _files(archive)
        assert not any("2024" in f for f in _files(archive))
        assert result.statuses[("IBOV", "year=2024")] is StageStatus.UNAVAILABLE

    def test_malformed_year_is_failed_not_archived(self, requests_mock, archive):
        requests_mock.get(_url("IBOV", 2026), content=b"garbage")
        requests_mock.get(_url("IBOV", 2025), content=b"garbage")
        result = pipeline.run_index_history(today=date(2026, 12, 5))
        assert result.failed and _files(archive) == []


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.setattr(run, "_configure_logging", lambda: None)
    monkeypatch.setattr(run, "today_b3", lambda: date(2026, 12, 5))
    monkeypatch.setattr(run, "archive_reachable", lambda: True)
    calls = []

    def use(result, argv=("run",)):
        monkeypatch.setattr("sys.argv", list(argv))
        monkeypatch.setattr(run, "run_index_history", lambda today, since_year=None: calls.append(since_year) or result)
        return calls

    return use


def _exit() -> int:
    with pytest.raises(SystemExit) as info:
        run.main()
    return info.value.code


class TestRun:
    def test_daily_has_no_since_year(self, runner):
        calls = runner(pipeline.IndexResult({}))
        assert _exit() == 0 and calls == [None]

    def test_backfill_flag(self, runner):
        calls = runner(pipeline.IndexResult({}), ("run", "--since-year", "1968"))
        assert _exit() == 0 and calls == [1968]

    def test_failure_exits_1(self, runner):
        runner(pipeline.IndexResult({("IBOV", "year=2025"): StageStatus.FAILED}))
        assert _exit() == 1

    def test_dead_archive_exits_1(self, runner, monkeypatch):
        calls = runner(pipeline.IndexResult({}))
        monkeypatch.setattr(run, "archive_reachable", lambda: False)
        assert _exit() == 1 and calls == []
