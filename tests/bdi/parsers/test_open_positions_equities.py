# tests/bdi/parsers/test_open_positions_equities.py

"""
Unit tests for bdi/parsers/_open_positions_equities.py against real B3
bytes. The data fixture is an extract of 2026-12-11: the preamble, the
header and whole original lines (no byte changed) chosen to cover the five
segments, empty and ``-`` in the same quantity column, a negative change
with thousands, AGRIBUSINESS locked contracts, forward prices and WIN. The
empty-day fixtures are whole files: the full layout (2026-06-30), the
short one on a weekday (2026-08-03) and on a Sunday (2026-08-16).
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from b3_data_collector.bdi.parsers import BDIFormatError, read_bdi_report_file
from b3_data_collector.bdi.parsers._open_positions_equities import (
    SCHEMA,
    read_open_positions_equities,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "bdi"
EXTRACT = FIXTURES / "OpenPositionsEquities-2026-12-11-extract.csv"
NO_RESULT = FIXTURES / "OpenPositionsEquities-2026-06-30-no-result.csv"
NO_RESULT_SHORT_WEEKDAY = FIXTURES / "OpenPositionsEquities-2026-08-03-no-result-short-weekday.csv"
NO_RESULT_SHORT_SUNDAY = FIXTURES / "OpenPositionsEquities-2026-08-16-no-result-short.csv"

_TEXT_COLUMNS = ["ticker_symbol", "isin_code", "asset_code", "expiration_code", "segment",
                 "distribution_id"]


def _row(ticker: str) -> pd.Series:
    return read_open_positions_equities(EXTRACT).set_index("ticker_symbol").loc[ticker]


class TestLayout:
    def test_columns_and_dtypes(self):
        df = read_open_positions_equities(EXTRACT.read_bytes())

        assert len(df) == 12
        assert list(df.columns) == [spec.name for spec in SCHEMA.columns]
        dtypes = df.dtypes.astype(str).to_dict()
        assert {dtypes[name] for name in _TEXT_COLUMNS} == {"string"}
        assert dtypes["forward_price"] == "Float64"
        assert {
            dtype for name, dtype in dtypes.items()
            if name not in _TEXT_COLUMNS and name != "forward_price"
        } == {"Int64"}

    def test_every_segment_is_in_the_extract(self):
        assert set(read_open_positions_equities(EXTRACT)["segment"]) == {
            "FINANCIAL", "AGRIBUSINESS", "EQUITY CALL", "EQUITY PUT", "EQUITY FORWARD",
        }

    def test_extract_lines_are_original(self):
        raw = EXTRACT.read_bytes()

        assert raw.startswith(b"\xef\xbb\xbfApresenta o volume e valor")
        assert not raw.endswith(b"\n")
        assert b"\r" not in raw

    def test_reads_through_the_registry(self):
        assert len(read_bdi_report_file(EXTRACT.read_bytes(), "OpenPositionsEquities")) == 12

    def test_repeated_ticker_fails(self):
        raw = EXTRACT.read_bytes()
        win_line = next(line for line in raw.split(b"\n") if line.startswith(b"WINZ26;"))

        with pytest.raises(BDIFormatError, match="repeated in the file") as info:
            read_open_positions_equities(raw + b"\n" + win_line)

        assert info.value.value == "WINZ26"
        assert info.value.line == 17


class TestEmptyAndDash:
    def test_empty_is_zero_and_dash_is_null_in_the_same_column(self):
        put = _row("KLBNO146")
        future = _row("WINZ26")

        assert put["covered_quantity"] == 0
        assert put["blocked_quantity"] == 0
        assert pd.isna(future["covered_quantity"])

    def test_option_parts_add_up_to_the_total(self):
        df = read_open_positions_equities(EXTRACT)
        options = df[df["segment"].isin(["EQUITY CALL", "EQUITY PUT"])]

        assert (
            options["covered_quantity"] + options["blocked_quantity"]
            + options["uncovered_quantity"] == options["total_quantity"]
        ).all()

    def test_empty_outside_the_three_parts_stays_null(self):
        row = _row("BGIF27")

        assert row["locked_contracts"] == 2
        assert pd.isna(row["contracts_written_off_by_transfer"])


class TestValues:
    def test_futures(self):
        win = _row("WINZ26")
        ind = _row("INDZ26")

        assert (win["open_interest"], win["open_interest_change"]) == (1477920, 10015)
        assert win["expiration_code"] == "Z26"
        assert (ind["open_interest"], ind["open_interest_change"]) == (207350, -1473)

    def test_equity_option(self):
        row = _row("SMALL11")

        assert row["distribution_id"] == "103"
        assert (row["covered_quantity"], row["blocked_quantity"], row["uncovered_quantity"],
                row["total_quantity"]) == (2693, 3950126, 3404963, 7357782)
        assert (row["borrower_count"], row["lender_count"]) == (1805, 89)
        assert pd.isna(row["open_interest"]) and pd.isna(row["expiration_code"])

    def test_equity_forward(self):
        row = _row("ABCB4T")

        assert (row["open_interest"], row["current_quantity"]) == (24, 126872)
        assert row["forward_price"] == pytest.approx(3808252.89)
        assert pd.isna(row["open_interest_change"])

    @pytest.mark.parametrize(
        ("old", "new", "column"),
        [
            (b";3.808.252,8900", b";-3.808.252,8900", "forward_price"),
            (b";3.808.252,8900", b";3.808.252", "forward_price"),
            (b";-1.473;", b";-14.73;", "open_interest_change"),
            (b";1.477.920;", b";-1.477.920;", "open_interest"),
        ],
        ids=["negative-price", "price-without-decimals", "bad-grouping", "negative-count"],
    )
    def test_invalid_values_fail(self, old, new, column):
        with pytest.raises(BDIFormatError) as info:
            read_open_positions_equities(EXTRACT.read_bytes().replace(old, new, 1))

        assert info.value.column == column


class TestNoResult:
    @pytest.mark.parametrize(
        "path", [NO_RESULT, NO_RESULT_SHORT_WEEKDAY, NO_RESULT_SHORT_SUNDAY],
        ids=["full", "short-weekday", "short-sunday"],
    )
    def test_empty_day_is_an_empty_frame_with_the_schema(self, path):
        empty = read_open_positions_equities(path)

        assert empty.empty
        assert list(empty.columns) == [spec.name for spec in SCHEMA.columns]

    def test_short_layout_is_header_and_marker_only(self):
        text = NO_RESULT_SHORT_WEEKDAY.read_bytes().decode("utf-8-sig")

        assert text.split("\n") == [SCHEMA.header_line, "Nenhum resultado"]
