# tests/bdi/parsers/test_di_over.py

"""
Unit tests for bdi/parsers/_di_over.py against real B3 bytes, whole files
as archived: a regular day (2026-11-27), a day whose average rate differs
from the Selic rate the daily factor follows (2026-11-19), the São Paulo
state holiday with a row because the DI is national (2026-07-09), the
national holiday in the full empty layout (2026-11-20) and the short
Sunday file (2026-11-22). Every file ends without a final newline.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from b3_data_collector.bdi.parsers import BDIFormatError, read_bdi_report_file
from b3_data_collector.bdi.parsers._di_over import SCHEMA, read_di_over

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "bdi"
REGULAR = FIXTURES / "DIover-2026-11-27.csv"
AVERAGE_ABOVE_SELIC = FIXTURES / "DIover-2026-11-19-average-above-selic.csv"
SAO_PAULO_HOLIDAY = FIXTURES / "DIover-2026-07-09-sao-paulo-holiday.csv"
NO_RESULT = FIXTURES / "DIover-2026-11-20-no-result.csv"
NO_RESULT_SHORT = FIXTURES / "DIover-2026-11-22-no-result-short.csv"

_COLUMNS = ["operation_count", "financial_volume", "average_rate", "daily_factor", "selic_rate"]
_DTYPES = ["Int64", "Float64", "Float64", "Float64", "Float64"]


def _daily_factor(annual_rate_pct: float) -> float:
    """B3's daily factor for an annual rate: 252-day compounding, 8 decimals."""
    return round((1 + annual_rate_pct / 100) ** (1 / 252), 8)


class TestLayout:
    def test_one_row_with_declared_names_and_dtypes(self):
        df = read_di_over(REGULAR.read_bytes())

        assert len(df) == 1
        assert list(df.columns) == _COLUMNS == [spec.name for spec in SCHEMA.columns]
        assert df.dtypes.astype(str).tolist() == _DTYPES

    def test_fixture_is_the_whole_real_file(self):
        raw = REGULAR.read_bytes()
        lines = raw.decode("utf-8-sig").split("\n")

        assert raw.startswith(b"\xef\xbb\xbf")
        assert not raw.endswith(b"\n")
        assert len(lines) == 8
        assert lines[6] == SCHEMA.header_line
        assert "Data referência" not in lines[6]

    def test_reads_from_path_with_final_newline_and_through_the_registry(self):
        assert len(read_di_over(REGULAR)) == 1
        assert len(read_di_over(REGULAR.read_bytes() + b"\n")) == 1
        assert len(read_bdi_report_file(REGULAR.read_bytes(), "DIover")) == 1

    def test_a_second_row_fails(self):
        raw = REGULAR.read_bytes()
        second_row = raw.rsplit(b"\n", 1)[1]

        with pytest.raises(BDIFormatError, match="at most 1") as info:
            read_di_over(raw + b"\n" + second_row)

        assert info.value.line == 9


class TestNoResult:
    def test_holiday_file_is_an_empty_frame_with_the_schema(self):
        raw = NO_RESULT.read_bytes()
        assert raw.endswith(b"\nNenhum resultado")

        empty = read_di_over(raw)

        assert empty.empty
        assert empty.dtypes.astype(str).tolist() == _DTYPES

    def test_short_sunday_file_is_an_empty_frame_with_the_schema(self):
        raw = NO_RESULT_SHORT.read_bytes()
        assert raw.decode("utf-8-sig").split("\n") == [SCHEMA.header_line, "Nenhum resultado"]

        empty = read_di_over(raw)

        assert empty.empty
        assert list(empty.columns) == _COLUMNS


class TestValues:
    def test_regular_day(self):
        row = read_di_over(REGULAR).iloc[0]

        assert row["operation_count"] == 4
        assert row["financial_volume"] == 2395459
        assert row["average_rate"] == pytest.approx(13.65)
        assert row["daily_factor"] == pytest.approx(1.00050788, abs=1e-12)
        assert row["selic_rate"] == pytest.approx(13.65)

    def test_factor_follows_selic_when_the_average_differs(self):
        row = read_di_over(AVERAGE_ABOVE_SELIC).iloc[0]

        assert row["average_rate"] == pytest.approx(13.66)
        assert row["selic_rate"] == pytest.approx(13.65)
        assert row["daily_factor"] == pytest.approx(_daily_factor(13.65), abs=1e-12)
        assert row["daily_factor"] != pytest.approx(_daily_factor(13.66), abs=1e-12)

    def test_trailing_zeros_omitted_by_b3_lose_no_precision(self):
        raw = SAO_PAULO_HOLIDAY.read_bytes()
        assert raw.endswith(b";14,15;1,00052531;14,15")

        row = read_di_over(raw).iloc[0]
        assert row["daily_factor"] == pytest.approx(_daily_factor(14.15), abs=1e-12)
        content = raw.replace(b"1,00052531", b"1,0005166").replace(b"14,15", b"13,9")
        assert read_di_over(content)["daily_factor"].iloc[0] == pytest.approx(
            _daily_factor(13.90), abs=1e-12
        )

    def test_sao_paulo_state_holiday_has_a_row(self):
        df = read_di_over(SAO_PAULO_HOLIDAY)

        assert len(df) == 1
        assert df["operation_count"].iloc[0] == 2
        assert df["selic_rate"].iloc[0] == pytest.approx(14.15)

    def test_dash_is_null(self):
        raw = REGULAR.read_bytes()
        content = raw.rsplit(b"\n", 1)[0] + b"\n-;-;-;-;-"

        assert read_di_over(content).isna().all().all()

    def test_volume_is_kept_as_published(self):
        df = pd.concat([read_di_over(REGULAR), read_di_over(AVERAGE_ABOVE_SELIC)])

        assert df["financial_volume"].tolist() == [2395459, 3006469]
