# tests/bdi/parsers/test_di_over_history.py

"""
Unit tests for bdi/parsers/_di_over_history.py against real yearly files:
1986 (no preamble, series start), 1987 (glossary page preamble), 1994
(operations and Selic start on 1994-07-04), 1998 (first year with a
factor), 2025 ("-" volumes in December) and 2026 up to 2026-12-11 (glossary
PDF preamble, the year that overlaps the daily DIover archive). Errors are
built by changing those bytes in one place.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from b3_data_collector.bdi.parsers import BDIFormatError, read_bdi_report_file
from b3_data_collector.bdi.parsers._di_over_history import (
    FACTOR_NOT_REPORTED_UNTIL,
    OPERATIONS_NOT_REPORTED_UNTIL,
    SELIC_NOT_REPORTED_UNTIL,
    read_di_over_history_file,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "bdi"


def _yearly(year: int) -> bytes:
    name = "DIover-yearly-2026-partial.csv" if year == 2026 else f"DIover-yearly-{year}.csv"
    return (FIXTURES / name).read_bytes()


def _row(frame: pd.DataFrame, day: str) -> pd.Series:
    return frame.loc[frame["report_date"] == pd.Timestamp(day)].iloc[0]


class TestRealFiles:
    @pytest.mark.parametrize(
        ("year", "rows", "first", "last"),
        [
            (1986, 205, "1986-03-06", "1986-12-30"),
            (1987, 243, "1987-01-02", "1987-12-31"),
            (1994, 247, "1994-01-03", "1994-12-30"),
            (1998, 249, "1998-01-02", "1998-12-31"),
            (2025, 252, "2025-01-02", "2025-12-31"),
            (2026, 236, "2026-01-02", "2026-12-11"),
        ],
    )
    def test_rows_and_dates(self, year, rows, first, last):
        frame = read_di_over_history_file(_yearly(year), year)

        assert len(frame) == rows
        assert frame["report_date"].iloc[0] == pd.Timestamp(first)
        assert frame["report_date"].iloc[-1] == pd.Timestamp(last)
        assert frame["report_date"].is_monotonic_increasing

    def test_columns_and_dtypes(self):
        frame = read_di_over_history_file(_yearly(2026), 2026)

        assert list(frame.columns) == [
            "report_date", "operation_count", "financial_volume",
            "average_rate", "daily_factor", "selic_rate",
        ]
        assert str(frame["report_date"].dtype) == "datetime64[ns]"
        assert str(frame["operation_count"].dtype) == "Int64"
        assert all(str(frame[column].dtype) == "Float64" for column in frame.columns[2:])

    def test_values_as_published(self):
        frame = read_di_over_history_file(_yearly(1998), 1998)

        row = _row(frame, "1998-01-02")
        assert row["operation_count"] == 223
        assert row["financial_volume"] == 2059968
        assert row["average_rate"] == 38.11
        assert row["daily_factor"] == 1.00128209
        assert row["selic_rate"] == 35.76

    def test_dash_volume_is_null(self):
        frame = read_di_over_history_file(_yearly(2025), 2025)

        december = frame[frame["report_date"].between("2025-12-08", "2025-12-11")]
        assert december["financial_volume"].isna().all()
        assert frame["financial_volume"].isna().sum() == 4


class TestNotReported:
    def test_cutoffs(self):
        assert OPERATIONS_NOT_REPORTED_UNTIL.isoformat() == "1994-06-30"
        assert SELIC_NOT_REPORTED_UNTIL.isoformat() == "1994-06-30"
        assert FACTOR_NOT_REPORTED_UNTIL.isoformat() == "1997-12-30"

    def test_1986_has_no_operations_selic_or_factor(self):
        frame = read_di_over_history_file(_yearly(1986), 1986)

        for column in ("operation_count", "selic_rate", "daily_factor"):
            assert frame[column].isna().all()
        assert frame["average_rate"].notna().all()

    def test_1994_switches_on_1994_07_04(self):
        frame = read_di_over_history_file(_yearly(1994), 1994)

        before, after = _row(frame, "1994-06-30"), _row(frame, "1994-07-04")
        assert pd.isna(before["operation_count"]) and pd.isna(before["selic_rate"])
        assert after["operation_count"] == 1105
        assert after["selic_rate"] == 11.89
        assert frame["daily_factor"].isna().all()

    def test_factor_from_1998(self):
        frame = read_di_over_history_file(_yearly(1998), 1998)

        assert frame["daily_factor"].notna().all()

    def test_zero_operations_after_cutoff_stays_zero(self):
        content = _yearly(2025).replace(b"21/08/2025;1;", b"21/08/2025;0;")

        frame = read_di_over_history_file(content, 2025)

        assert _row(frame, "2025-08-21")["operation_count"] == 0

    def test_zero_selic_after_cutoff_fails(self):
        content = _yearly(2025).replace(b"1,00055131;14,9\n31/07", b"1,00055131;0\n31/07")

        with pytest.raises(BDIFormatError) as info:
            read_di_over_history_file(content, 2025)

        assert info.value.column == "selic_rate"
        assert info.value.trade_date.isoformat() == "2025-07-30"

    def test_zero_factor_after_cutoff_fails(self):
        content = _yearly(1998).replace(b"38,11;1,00128209;", b"38,11;0;")

        with pytest.raises(BDIFormatError) as info:
            read_di_over_history_file(content, 1998)

        assert info.value.column == "daily_factor"
        assert info.value.trade_date.isoformat() == "1998-01-02"


class TestDates:
    def test_date_outside_the_year(self):
        with pytest.raises(BDIFormatError, match="outside 1995") as info:
            read_di_over_history_file(_yearly(1994), 1995)

        assert info.value.trade_date.isoformat() == "1994-01-03"

    def test_row_of_another_year_inside_the_file(self):
        content = _yearly(1994).replace(b"30/12/1994;", b"02/01/1995;")

        with pytest.raises(BDIFormatError, match="outside 1994") as info:
            read_di_over_history_file(content, 1994)

        assert info.value.trade_date.isoformat() == "1995-01-02"

    def test_repeated_date(self):
        content = _yearly(2026).replace(b"05/01/2026;", b"02/01/2026;")

        with pytest.raises(BDIFormatError, match="strictly increasing"):
            read_di_over_history_file(content, 2026)

    def test_dates_out_of_order(self):
        content = _yearly(2026).replace(b"05/01/2026;", b"01/01/2026;")

        with pytest.raises(BDIFormatError, match="strictly increasing"):
            read_di_over_history_file(content, 2026)


class TestLayout:
    def test_no_result_is_an_error(self):
        content = _yearly(1986)
        header_end = content.index(b"\n") + 1

        with pytest.raises(BDIFormatError):
            read_di_over_history_file(content[:header_end] + b"Nenhum resultado", 1986)

    def test_daily_file_is_rejected(self):
        with pytest.raises(BDIFormatError, match="header not found"):
            read_di_over_history_file((FIXTURES / "DIover-2026-11-27.csv").read_bytes(), 2026)

    def test_daily_parser_still_requires_the_preamble(self):
        content = (FIXTURES / "DIover-2026-11-27.csv").read_bytes()
        without_preamble = b"\xef\xbb\xbf" + content[content.index("Número".encode()):]

        with pytest.raises(BDIFormatError, match="starts with the header"):
            read_bdi_report_file(without_preamble, "DIover")


class TestOverlapWithDaily:
    """The yearly row of day D is the daily file of D: same five values."""

    @pytest.mark.parametrize(
        "fixture",
        [
            "DIover-2026-07-09-sao-paulo-holiday.csv",
            "DIover-2026-11-19-average-above-selic.csv",
            "DIover-2026-11-27.csv",
        ],
    )
    def test_same_values_as_the_daily_file(self, fixture):
        day = fixture[len("DIover-"):len("DIover-") + 10]
        daily = read_bdi_report_file((FIXTURES / fixture).read_bytes(), "DIover").iloc[0]
        yearly = _row(read_di_over_history_file(_yearly(2026), 2026), day)

        assert yearly.drop("report_date").to_dict() == daily.to_dict()
