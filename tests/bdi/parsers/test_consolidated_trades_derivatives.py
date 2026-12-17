# tests/bdi/parsers/test_consolidated_trades_derivatives.py

"""
Unit tests for bdi/parsers/_consolidated_trades_derivatives.py against
real B3 bytes: a reduced extract of the 2026-11-27 export (13 instruments,
the original preamble and header, ending with the file's real last line
and no final newline, as B3 sends it) and the full 2026-11-20 holiday file
(header, then "Nenhum resultado", no footer).
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from b3_data_collector.bdi.parsers import BDIFormatError, read_bdi_report_file
from b3_data_collector.bdi.parsers._common import ColumnKind
from b3_data_collector.bdi.parsers._consolidated_trades_derivatives import (
    SCHEMA,
    read_consolidated_trades_derivatives,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "bdi"
EXTRACT = FIXTURES / "ConsolidatedTradesDerivatives-2026-11-27-extract.csv"
NO_RESULT = FIXTURES / "ConsolidatedTradesDerivatives-2026-11-20-no-result.csv"
NO_RESULT_SHORT = FIXTURES / "ConsolidatedTradesDerivatives-2026-11-22-no-result-short.csv"

_DTYPES = {
    ColumnKind.TEXT: "string",
    ColumnKind.INTEGER_THOUSANDS: "Int64",
    ColumnKind.DECIMAL: "Float64",
}


@pytest.fixture(scope="module")
def df() -> pd.DataFrame:
    return read_consolidated_trades_derivatives(EXTRACT.read_bytes()).set_index("ticker_symbol")


class TestLayout:
    def test_all_rows_and_declared_columns(self, df):
        assert len(df) == 13
        assert ["ticker_symbol", *df.columns] == [spec.name for spec in SCHEMA.columns]

    def test_dtypes_follow_the_schema(self, df):
        expected = {spec.name: _DTYPES[spec.kind] for spec in SCHEMA.columns[1:]}

        assert df.dtypes.astype(str).to_dict() == expected

    def test_fixture_is_the_real_end_of_file(self):
        raw = EXTRACT.read_bytes()

        assert raw.startswith(b"\xef\xbb\xbf")
        assert not raw.endswith(b"\n")
        assert raw.rsplit(b"\n", 1)[1].startswith(b"DAPJ27;")

    def test_last_row_is_read_without_final_newline(self, df):
        assert df.index[-1] == "DAPJ27"

    def test_last_row_is_read_with_final_newline(self):
        frame = read_consolidated_trades_derivatives(EXTRACT.read_bytes() + b"\n")

        assert len(frame) == 13
        assert frame["ticker_symbol"].iloc[-1] == "DAPJ27"

    def test_reads_from_path_and_through_the_registry(self):
        assert len(read_consolidated_trades_derivatives(EXTRACT)) == 13
        frame = read_bdi_report_file(EXTRACT.read_bytes(), "ConsolidatedTradesDerivatives")
        assert len(frame) == 13


class TestNoResult:
    def test_short_sunday_file_is_an_empty_frame_with_the_schema(self):
        raw = NO_RESULT_SHORT.read_bytes()
        assert raw.decode("utf-8-sig").split("\n")[1:] == ["Nenhum resultado"]

        empty = read_consolidated_trades_derivatives(raw)

        assert empty.empty
        assert list(empty.columns) == [spec.name for spec in SCHEMA.columns]

    def test_holiday_file_is_an_empty_frame_with_the_schema(self):
        raw = NO_RESULT.read_bytes()
        assert raw.rstrip().endswith(b"Nenhum resultado")

        empty = read_consolidated_trades_derivatives(raw)

        assert empty.empty
        assert list(empty.columns) == [spec.name for spec in SCHEMA.columns]

    def test_no_result_after_rows_fails(self):
        content = EXTRACT.read_bytes() + b"\nNenhum resultado"

        with pytest.raises(BDIFormatError, match="1 fields, expected 20"):
            read_consolidated_trades_derivatives(content)


class TestValues:
    def test_mini_index_future_in_points(self, df):
        win = df.loc["WINZ26"]

        assert win[["open_price", "min_price", "max_price", "close_price"]].tolist() == [
            184000, 177050, 185655, 177600,
        ]
        assert win["settlement_price"] == 177800
        assert win["previous_settlement_price"] == 178728
        assert win["settlement_change"] == -928
        assert win["settlement_value_per_contract"] == pytest.approx(-185.6)
        assert pd.isna(win["settlement_rate"])
        assert win["trade_count"] == 7737557
        assert win["contract_count"] == 22652961
        assert win["financial_volume"] == 819016092781

    def test_rate_contract_prices_in_rate_and_settlement_in_pu(self, df):
        di = df.loc["DI1F27"]

        assert di["close_price"] == pytest.approx(13.672)
        assert di["settlement_price"] == pytest.approx(98787.22)
        assert di["settlement_rate"] == pytest.approx(13.669)
        assert di["financial_volume"] == pytest.approx(123516950035.9)

    def test_rate_only_settlement(self, df):
        frc = df.loc["FRCF28"]

        assert pd.isna(frc["settlement_price"])
        assert frc["settlement_rate"] == pytest.approx(6.24)

    def test_dash_alone_is_null_and_negative_prices_are_numbers(self, df):
        spread = df.loc["DIIN27F28"]

        assert spread["open_price"] == pytest.approx(-0.065)
        assert spread["max_price"] == pytest.approx(-0.01)
        assert pd.isna(spread["settlement_price"])
        assert df.loc["DDIZ26", "open_price"] == pytest.approx(-14.005)

    def test_settlement_change_is_settlement_minus_previous(self, df):
        futures = df[df["settlement_price"].notna()]

        difference = futures["settlement_price"] - futures["previous_settlement_price"]
        assert (difference - futures["settlement_change"]).abs().max() < 1e-6

    def test_option_without_trades_has_only_reference_price(self, df):
        option = df.loc["BGIX26C035000"]

        assert option["reference_price"] == pytest.approx(46.78)
        assert option.drop(["isin_code", "segment", "reference_price"]).isna().all()

    def test_option_with_trades(self, df):
        option = df.loc["DOLG27P005400"]

        assert option["trade_count"] == 3
        assert option["contract_count"] == 3000
        assert pd.isna(option["settlement_price"])

    def test_rate_contract_without_trades_has_settlement(self, df):
        dap = df.loc["DAPJ27"]

        assert pd.isna(dap["trade_count"])
        assert dap["settlement_price"] == pytest.approx(98888.07)
        assert dap["settlement_value_per_contract"] == pytest.approx(-108.2876087)

    def test_agribusiness_future(self, df):
        coffee = df.loc["ICFZ26"]

        assert coffee["segment"] == "AGRIBUSINESS"
        assert coffee["settlement_price"] == pytest.approx(334.2)
        assert coffee["last_bid_price"] == pytest.approx(301.05)
        assert coffee["last_ask_price"] == pytest.approx(338)
