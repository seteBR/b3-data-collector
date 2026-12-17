# tests/bdi/parsers/test_indexes.py

"""
Unit tests for bdi/parsers/_indexes.py against real B3 bytes, whole files
as archived: a regular day (2026-11-27), the first day of the impossible
counts (2026-11-16), a day with repeated lines (2026-10-28), a Saturday in
the full empty layout (2026-11-28) and a Sunday in the short one
(2026-11-29).
"""

from __future__ import annotations

import logging
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from b3_data_collector.bdi.parsers import BDIFormatError, read_bdi_report_file
from b3_data_collector.bdi.parsers._common import REPAIRED_SUB_BLOCKS_ATTR
from b3_data_collector.bdi.parsers._indexes import SCHEMA, read_indexes

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "bdi"
REGULAR = FIXTURES / "INDEXES-2026-11-27.csv"
IMPOSSIBLE_COUNTS = FIXTURES / "INDEXES-2026-11-16-impossible-counts.csv"
REPEATED_LINES = FIXTURES / "INDEXES-2026-10-28-repeated-lines.csv"
NO_RESULT = FIXTURES / "INDEXES-2026-11-28-no-result.csv"
NO_RESULT_SHORT = FIXTURES / "INDEXES-2026-11-29-no-result-short.csv"

_INDEX_COUNT = 33
_POINTS  = ["open_points", "min_points", "max_points", "close_points", "average_points",
            "weighted_average_points"]
_COUNTS  = ["advances", "declines", "unchanged", "no_trades", "total"]
_CHANGES = ["change_day_pct", "change_previous_day_pct", "change_week_to_date_pct",
            "change_one_week_pct", "change_month_to_date_pct", "change_one_month_pct",
            "change_year_to_date_pct", "change_one_year_pct"]
_DTYPES: dict[str, str] = {
    "index_name": "string",
    "index_label": "string",
    **dict.fromkeys(_POINTS + _COUNTS, "Int64"),
    "year_low_points": "Int64",
    "year_low_on": "string",
    "year_high_points": "Int64",
    "year_high_on": "string",
    **dict.fromkeys(_CHANGES, "Float64"),
}


def _row(frame: pd.DataFrame, index_name: str) -> pd.Series:
    return frame.set_index("index_name").loc[index_name]


class TestLayout:
    def test_one_row_per_index_with_declared_columns_and_dtypes(self):
        df = read_indexes(REGULAR.read_bytes())

        assert len(df) == _INDEX_COUNT
        assert tuple(df.columns) == SCHEMA.columns == tuple(_DTYPES)
        assert df.dtypes.astype(str).to_dict() == _DTYPES
        assert df["index_name"].is_unique

    def test_fixture_is_the_whole_real_file(self):
        raw = REGULAR.read_bytes()

        assert raw.startswith(b"\xef\xbb\xbf" + SCHEMA.description.encode())
        assert not raw.endswith(b"\n")

    def test_index_always_empty_gives_no_row(self):
        raw = REGULAR.read_bytes().decode("utf-8-sig")
        assert "IBOVESPA BR+\n\nComportamento no Dia\n\nNenhum resultado" in raw

        assert "IBOVESPA BR+" not in set(read_indexes(REGULAR)["index_name"])

    def test_name_and_label_differ_where_b3_writes_them_differently(self):
        df = read_indexes(REGULAR).set_index("index_name")["index_label"]

        assert df["IBRX100"] == "IBrX100"
        assert df["IMATBASICOS"] == "IMAT BASICOS"
        assert df["AGFS"] == "IAGRO FFS B3"
        assert df["IBOVESPA"] == "IBOVESPA"

    def test_reads_from_path_with_final_newline_and_through_the_registry(self):
        assert len(read_indexes(REGULAR)) == _INDEX_COUNT
        assert len(read_indexes(REGULAR.read_bytes() + b"\n")) == _INDEX_COUNT
        assert len(read_bdi_report_file(REGULAR.read_bytes(), "INDEXES")) == _INDEX_COUNT


class TestValues:
    def test_ibovespa_on_a_regular_day(self):
        row = _row(read_indexes(REGULAR), "IBOVESPA")

        assert row["open_points"] == 176813
        assert row["close_points"] == 176573
        assert row["weighted_average_points"] == 178669
        assert (row["advances"], row["declines"], row["total"]) == (46, 35, 76)
        assert pd.isna(row["no_trades"])
        assert (row["year_low_points"], row["year_low_on"]) == (160538, "02 JAN")
        assert (row["year_high_points"], row["year_high_on"]) == (209066, "09 OUT")
        assert row["change_day_pct"] == pytest.approx(-0.12)
        assert row["change_previous_day_pct"] == pytest.approx(6.07)
        assert row["change_one_year_pct"] == pytest.approx(11.50)

    def test_bdrx_has_no_counts_and_no_weighted_average(self):
        row = _row(read_indexes(REGULAR), "BDRX")

        assert row[["advances", "declines", "unchanged", "weighted_average_points"]].isna().all()
        assert row["total"] == 135

    def test_impossible_counts_are_read_as_published(self):
        row = _row(read_indexes(IMPOSSIBLE_COUNTS), "IBOVB3 ESTAT")

        assert (row["advances"], row["declines"], row["unchanged"], row["total"]) == (-3, 8, 2, 7)
        assert row["advances"] + row["declines"] + row["unchanged"] == row["total"]

    def test_negative_total_fails(self):
        content = REGULAR.read_bytes().replace(b"\nTotal;76\n", b"\nTotal;-76\n", 1)

        with pytest.raises(BDIFormatError, match="integer_thousands") as info:
            read_indexes(content)

        assert info.value.column == "total"


class TestRepeatedLines:
    def test_copies_are_removed_and_recorded(self):
        raw = REPEATED_LINES.read_bytes().decode("utf-8-sig")
        assert ";IFIL;Pontos\n" in raw

        df = read_indexes(REPEATED_LINES)

        assert len(df) == _INDEX_COUNT
        assert df.attrs[REPAIRED_SUB_BLOCKS_ATTR] == (
            "IFIL/Comportamento no Dia", "IFIL/Comportamento das Ações",
        )
        row = _row(df, "IFIL")
        assert (row["open_points"], row["close_points"]) == (1640, 1612)
        assert (row["year_high_points"], row["year_high_on"]) == (1758, "23 OUT")

    def test_regular_day_records_nothing(self):
        assert REPAIRED_SUB_BLOCKS_ATTR not in read_indexes(REGULAR).attrs

    def test_registry_logs_a_warning_with_the_date(self, caplog):
        with caplog.at_level(logging.WARNING):
            read_bdi_report_file(
                REPEATED_LINES.read_bytes(), "INDEXES", trade_date=date(2026, 10, 28)
            )

        assert "'INDEXES' 2026-10-28" in caplog.text
        assert "IFIL/Comportamento no Dia, IFIL/Comportamento das Ações" in caplog.text

    def test_a_copy_that_differs_fails(self):
        content = REPEATED_LINES.read_bytes().replace(b";Abertura;1.640", b";Abertura;1.641", 1)

        with pytest.raises(BDIFormatError, match="differs from its original"):
            read_indexes(content)


class TestNoResult:
    @pytest.mark.parametrize("path", [NO_RESULT, NO_RESULT_SHORT], ids=["full", "short"])
    def test_empty_day_is_an_empty_frame_with_the_schema(self, path):
        empty = read_indexes(path)

        assert empty.empty
        assert empty.dtypes.astype(str).to_dict() == _DTYPES

    def test_short_layout_opens_on_the_first_index(self):
        assert NO_RESULT_SHORT.read_bytes().startswith(
            b"\xef\xbb\xbfIBOVESPA\n\nComportamento no Dia\n\nNenhum resultado"
        )

    def test_short_layout_with_data_fails(self):
        content = REGULAR.read_bytes().split(b"\n", 2)[2]

        with pytest.raises(BDIFormatError, match="without the report description has data"):
            read_indexes(content)
