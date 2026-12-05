# tests/pesquisa_pregao/test_pesquisa_pregao.py

"""BVBG-086 price report (PR) and reference rates (TS): zip validation, archive, runner. Network mocked."""

from __future__ import annotations

import io
import zipfile
from dataclasses import replace
from datetime import date

import pytest

from b3_data_collector import common
from b3_data_collector.common import StageStatus
from b3_data_collector.pesquisa_pregao import _client, pipeline, run_daily
from b3_data_collector.pesquisa_pregao._client import fetch

DAY = date(2026, 12, 4)
URL = _client._URL


def _zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


INNER_PR = _zip({"BVBG.086.01_BV000328202612040328000001.xml": b"<xml/>"})
GOOD_PR = _zip({"PR261204.zip": INNER_PR})
GOOD_TS = _zip({"TS261204.ex_": b"MZ...rates"})
EMPTY = _zip({})


def _b3(requests_mock, body: bytes):
    requests_mock.get(URL, content=body)


@pytest.fixture(autouse=True)
def _no_pause(monkeypatch):
    monkeypatch.setattr(pipeline, "_PAUSE_SECONDS", 0)


class TestFetch:
    def test_pr_returns_outer_zip_and_requests_the_right_name(self, requests_mock):
        _b3(requests_mock, GOOD_PR)
        assert fetch("PR", DAY) == GOOD_PR
        assert requests_mock.last_request.qs == {"filelist": ["pr261204.zip"]}

    def test_ts_returns_zip(self, requests_mock):
        _b3(requests_mock, GOOD_TS)
        assert fetch("TS", DAY) == GOOD_TS
        assert requests_mock.last_request.qs == {"filelist": ["ts261204.ex_"]}

    def test_empty_zip_is_unavailable(self, requests_mock):
        _b3(requests_mock, EMPTY)
        assert fetch("PR", DAY) is None

    @pytest.mark.parametrize("body, why", [
        (b"<html>error</html>", "not a zip"),
        (GOOD_PR[:-10], "truncated"),
        (_zip({"OTHER.zip": INNER_PR}), "wrong member name"),
        (_zip({"PR261204.zip": INNER_PR, "extra.txt": b"x"}), "extra member"),
        (_zip({"PR261204.zip": b""}), "empty member"),
        (_zip({"PR261204.zip": b"not a zip"}), "inner not a zip"),
        (_zip({"PR261204.zip": _zip({})}), "inner empty zip"),
    ])
    def test_invalid_pr_raises(self, requests_mock, body, why):
        _b3(requests_mock, body)
        with pytest.raises(ValueError):
            fetch("PR", DAY)

    def test_outer_crc_corruption_raises(self, requests_mock):
        """Complete file, one flipped byte inside the stored inner zip: outer CRC check must catch it."""
        corrupt = GOOD_PR.replace(b"<xml/>", b"<xmX/>")
        assert len(corrupt) == len(GOOD_PR) and corrupt != GOOD_PR
        _b3(requests_mock, corrupt)
        with pytest.raises(ValueError, match="corrupt"):
            fetch("PR", DAY)

    def test_inner_crc_corruption_raises(self, requests_mock):
        """Valid outer zip around a corrupted inner zip: the inner CRC check must catch it."""
        bad_inner = INNER_PR.replace(b"<xml/>", b"<xmX/>")
        _b3(requests_mock, _zip({"PR261204.zip": bad_inner}))
        with pytest.raises(ValueError, match="corrupt"):
            fetch("PR", DAY)

    def test_ts_inner_only_needs_to_be_non_empty(self, requests_mock):
        _b3(requests_mock, _zip({"TS261204.ex_": b""}))
        with pytest.raises(ValueError):
            fetch("TS", DAY)


@pytest.fixture
def archive(tmp_path, monkeypatch):
    root = tmp_path / "archive"
    root.mkdir()
    monkeypatch.setattr(common, "settings", replace(common.settings, B3_STORAGE_DIR=str(root)))
    return root


class TestPipeline:
    def test_archives_as_served_under_year_key(self, requests_mock, archive):
        _b3(requests_mock, GOOD_PR)
        result = pipeline.run_files("PR", [DAY])
        assert result.statuses == {DAY: StageStatus.SUCCESS}
        assert (archive / "b3/bvbg086/year=2026/PR261204.zip").read_bytes() == GOOD_PR

    def test_ts_key(self, requests_mock, archive):
        _b3(requests_mock, GOOD_TS)
        pipeline.run_files("TS", [DAY])
        assert (archive / "b3/reference_rates/year=2026/TS261204.ex_").read_bytes() == GOOD_TS

    def test_archived_day_skipped_without_b3(self, requests_mock, archive):
        _b3(requests_mock, GOOD_PR)
        pipeline.run_files("PR", [DAY])
        calls = requests_mock.call_count
        assert pipeline.run_files("PR", [DAY]).statuses == {DAY: StageStatus.SKIPPED}
        assert requests_mock.call_count == calls

    @pytest.mark.parametrize("body", [b"garbage", GOOD_PR.replace(b"<xml/>", b"<xmX/>")])
    def test_invalid_file_failed_and_not_archived(self, requests_mock, archive, body):
        _b3(requests_mock, body)
        result = pipeline.run_files("PR", [DAY])
        assert result.failed_dates == [DAY]
        assert not list(archive.rglob("*.zip"))

    def test_unavailable_not_failed(self, requests_mock, archive):
        _b3(requests_mock, EMPTY)
        result = pipeline.run_files("PR", [DAY])
        assert result.statuses == {DAY: StageStatus.UNAVAILABLE} and result.failed_dates == []


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.setattr(run_daily, "_configure_logging", lambda: None)
    monkeypatch.setattr(run_daily, "today_b3", lambda: date(2026, 12, 3))
    monkeypatch.setattr(run_daily, "archive_reachable", lambda: True)
    calls = []

    def use(result, argv=("run_daily", "--type", "PR")):
        monkeypatch.setattr("sys.argv", list(argv))
        monkeypatch.setattr(run_daily, "run_files", lambda t, dates: calls.append((t, dates)) or result)
        return calls

    return use


def _exit() -> int:
    with pytest.raises(SystemExit) as info:
        run_daily.main()
    return info.value.code


class TestRunDaily:
    def test_21_day_window(self, runner):
        calls = runner(pipeline.FileResult({}))
        assert _exit() == 0
        t, dates = calls[0]
        assert t == "PR" and dates[0] == date(2026, 11, 12) and dates[-1] == date(2026, 12, 2)

    def test_since_backfill_for_ts(self, runner):
        calls = runner(pipeline.FileResult({}), ("run_daily", "--type", "TS", "--since", "2000-01-03"))
        assert _exit() == 0
        assert calls[0][0] == "TS" and calls[0][1][0] == date(2000, 1, 3)

    def test_failure_exits_1(self, runner):
        runner(pipeline.FileResult({DAY: StageStatus.FAILED}))
        assert _exit() == 1

    def test_dead_archive_exits_1_without_fetching(self, runner, monkeypatch):
        calls = runner(pipeline.FileResult({}))
        monkeypatch.setattr(run_daily, "archive_reachable", lambda: False)
        assert _exit() == 1 and calls == []

    def test_unknown_type_rejected(self, runner):
        runner(pipeline.FileResult({}), ("run_daily", "--type", "XX"))
        assert _exit() == 2
