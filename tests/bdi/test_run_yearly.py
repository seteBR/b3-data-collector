# tests/bdi/test_run_yearly.py

"""
Unit tests for bdi/run_yearly.py — argument parsing, and the loop over
years with archive_year replaced, so neither B3 nor S3 is touched.
"""

from __future__ import annotations

import pytest

from b3_data_collector.bdi import run_yearly
from b3_data_collector.bdi._yearly_archive import YearlyArchiveResult
from b3_data_collector.bdi._yearly_content import YearlyFileRejectedError
from b3_data_collector.common import StageStatus
from b3_data_collector.config import Settings


class TestParseYears:
    @pytest.mark.parametrize(
        ("tokens", "expected"),
        [
            (["2026"], [2026]),
            (["1986-1988"], [1986, 1987, 1988]),
            (["2026", "1986-1987", "1987"], [1986, 1987, 2026]),
        ],
    )
    def test_years_and_ranges(self, tokens, expected):
        assert run_yearly.parse_years(tokens) == expected

    @pytest.mark.parametrize("token", ["1986-", "abc", "1986-1985", "1986..1990"])
    def test_invalid(self, token):
        with pytest.raises(ValueError):
            run_yearly.parse_years([token])


class TestMain:
    @pytest.fixture
    def calls(self, monkeypatch, tmp_path):
        recorded: list[tuple[int, bool, bool]] = []

        def fake_archive(report, year, *, new_version, allow_revisions, **_):
            recorded.append((year, new_version, allow_revisions))
            if year == 1990:
                raise YearlyFileRejectedError(report.api_name, year, "unknown layout")
            status = StageStatus.SKIPPED if year == 1987 else StageStatus.SUCCESS
            return YearlyArchiveResult(year, status, f"key-{year}", "detail")

        monkeypatch.setattr(run_yearly, "archive_year", fake_archive)
        monkeypatch.setattr(run_yearly, "build_s3_client", lambda: object())
        monkeypatch.setattr(run_yearly, "settings", Settings(AWS_S3_BUCKET_B3="test-bucket"))
        monkeypatch.setattr(run_yearly, "LOGS_DIR", tmp_path)
        monkeypatch.setattr(run_yearly, "_configure_logging", lambda: None)
        return recorded

    def test_all_years_ok(self, calls):
        assert run_yearly.main(["1986-1987", "--pause", "0"]) == 0
        assert calls == [(1986, False, False), (1987, False, False)]

    def test_a_failed_year_does_not_stop_the_others(self, calls):
        assert run_yearly.main(["1989-1991", "--pause", "0"]) == 1
        assert [year for year, _, _ in calls] == [1989, 1990, 1991]

    def test_flags_reach_archive_year(self, calls):
        run_yearly.main(["2026", "--new-version", "--allow-revisions"])

        assert calls == [(2026, True, True)]

    def test_allow_revisions_alone_is_an_error(self, calls):
        with pytest.raises(SystemExit) as info:
            run_yearly.main(["2026", "--allow-revisions"])

        assert info.value.code == 2
        assert calls == []

    def test_bad_year_token_is_an_error(self, calls):
        with pytest.raises(SystemExit):
            run_yearly.main(["1990-1980"])
