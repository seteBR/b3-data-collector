# tests/bdi/parsers/test_instruments_derivatives.py

"""
Unit tests for bdi/parsers/_instruments_derivatives.py against real B3
bytes: a reduced extract of the 2026-11-27 export (13 instruments, the
original preamble, header and footer) and the full 2026-11-20 holiday
file ("Nenhum resultado").
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from b3_data_collector.bdi.parsers import read_bdi_report_file
from b3_data_collector.bdi.parsers._common import ColumnKind
from b3_data_collector.bdi.parsers._instruments_derivatives import (
    SCHEMA,
    read_instruments_derivatives,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "bdi"
EXTRACT = FIXTURES / "InstrumentsDerivatives-2026-11-27-extract.csv"
NO_RESULT = FIXTURES / "InstrumentsDerivatives-2026-11-20-no-result.csv"
NO_RESULT_SHORT = FIXTURES / "InstrumentsDerivatives-2026-11-22-no-result-short.csv"

_DTYPES = {
    ColumnKind.TEXT: "string",
    ColumnKind.DATE: "datetime64[us]",
    ColumnKind.INTEGER: "Int64",
    ColumnKind.INTEGER_THOUSANDS: "Int64",
    ColumnKind.DECIMAL: "Float64",
    ColumnKind.BOOLEAN: "boolean",
}


@pytest.fixture(scope="module")
def df() -> pd.DataFrame:
    return read_instruments_derivatives(EXTRACT.read_bytes()).set_index("ticker_symbol")


class TestLayout:
    def test_all_rows_and_declared_columns(self, df):
        assert len(df) == 13
        assert ["ticker_symbol", *df.columns] == [spec.name for spec in SCHEMA.columns]

    def test_dtypes_follow_the_schema(self, df):
        expected = {spec.name: _DTYPES[spec.kind] for spec in SCHEMA.columns[1:]}

        assert df.dtypes.astype(str).to_dict() == expected

    def test_reads_from_path_and_through_the_registry(self):
        assert len(read_instruments_derivatives(EXTRACT)) == 13
        assert len(read_bdi_report_file(EXTRACT.read_bytes(), "InstrumentsDerivatives")) == 13

    def test_short_sunday_file_is_an_empty_frame_with_the_schema(self):
        raw = NO_RESULT_SHORT.read_bytes()
        assert raw.decode("utf-8-sig").split("\n")[1:] == ["Nenhum resultado"]

        empty = read_instruments_derivatives(raw)

        assert empty.empty
        assert list(empty.columns) == [spec.name for spec in SCHEMA.columns]

    def test_holiday_file_is_an_empty_frame_with_the_schema(self):
        empty = read_instruments_derivatives(NO_RESULT.read_bytes())

        assert empty.empty
        assert list(empty.columns) == [spec.name for spec in SCHEMA.columns]


class TestValues:
    def test_day_counts_with_thousands_separator(self, df):
        # Raw "1.114;1.105;1.630": the values that made the previous parser crash.
        assert df.loc["DAPK31", ["withdrawal_days", "working_days", "calendar_days"]].tolist() == [
            1114, 1105, 1630,
        ]

    def test_rate_contract_conversion_fields(self, df):
        dap = df.loc["DAPK31"]

        assert dap["base_code"] == 252
        assert dap["conversion_criteria"] == "Exponential"
        assert dap["maturity_date_target"] == 100000
        assert bool(dap["required_conversion_indicator"]) is True
        assert dap["contract_multiplier"] == pytest.approx(0.00025)
        assert dap["value_type"] == "Rate"

    def test_perpetual_expiry_is_kept_as_a_date(self, df):
        assert df.loc["CSD2", "expiration_date"] == np.datetime64("9999-12-31", "us")
        assert df.loc["CSD2", "trading_end_date"] == np.datetime64("9999-12-31", "us")

    def test_empty_fields_are_null(self, df):
        assert pd.isna(df.loc["CSD2", "allocation_lot_size"])
        assert pd.isna(df.loc["FRP0", "opening_future_position_day"])
        assert df.loc["BBC0027X26C059000", ["withdrawal_days", "working_days",
                                            "calendar_days"]].isna().all()

    def test_premium_upfront_accepts_both_spellings(self, df):
        raw = EXTRACT.read_text(encoding="utf-8-sig")
        assert ";True;" in raw and ";true;" in raw

        options = df[df["option_type"].notna()]
        assert options["premium_upfront_indicator"].all()
        assert pd.isna(df.loc["ABEVOF27", "premium_upfront_indicator"])

    def test_strategy_legs(self, df):
        rollover = df.loc["AF1Z26F27"]

        assert rollover["category"] == "ROLLOVER"
        assert rollover["rollover_base_price"] == "Last Price"
        assert [rollover["side_type_code_1"], rollover["side_type_code_2"]] == ["BUYI", "SELL"]
        assert [rollover["underlying_ticker_symbol_1"],
                rollover["underlying_ticker_symbol_2"]] == ["AFSF27", "AFSZ26"]
        assert pd.isna(df.loc["WINZ26", "side_type_code_1"])

    def test_mini_index_future(self, df):
        win = df.loc["WINZ26"]

        assert win["contract_multiplier"] == pytest.approx(0.2)
        assert win["expiration_date"] == pd.Timestamp("2026-12-16")
        assert win["expiration_code"] == "Z26"

    def test_physical_delivery_notice_dates(self, df):
        coffee = df.loc["CNLF27"]

        assert coffee["delivery_type"] == "Physical Delivery"
        assert coffee["delivery_notice_start_date"] == pd.Timestamp("2027-01-05")
        assert coffee["delivery_notice_end_date"] == pd.Timestamp("2027-01-21")

    def test_numeric_category_code_stays_text(self, df):
        assert df.loc["DITF27", "category"] == "61"
