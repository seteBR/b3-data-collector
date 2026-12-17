# tests/bdi/parsers/test_instruments_equities.py

"""
Unit tests for bdi/parsers/_instruments_equities.py against real B3
bytes: a reduced extract of the 2026-11-27 export (15 instruments, the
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
from b3_data_collector.bdi.parsers._instruments_equities import (
    SCHEMA,
    read_instruments_equities,
)

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "bdi"
EXTRACT = FIXTURES / "InstrumentsEquities-2026-11-27-extract.csv"
NO_RESULT = FIXTURES / "InstrumentsEquities-2026-11-20-no-result.csv"
NO_RESULT_SHORT = FIXTURES / "InstrumentsEquities-2026-11-22-no-result-short.csv"

_DTYPES = {
    ColumnKind.TEXT: "string",
    ColumnKind.DATE: "datetime64[us]",
    ColumnKind.INTEGER: "Int64",
    ColumnKind.DECIMAL: "Float64",
    ColumnKind.BOOLEAN: "boolean",
}


@pytest.fixture(scope="module")
def df() -> pd.DataFrame:
    return read_instruments_equities(EXTRACT.read_bytes()).set_index("ticker_symbol")


class TestLayout:
    def test_all_rows_and_declared_columns(self, df):
        assert len(df) == 15
        assert ["ticker_symbol", *df.columns] == [spec.name for spec in SCHEMA.columns]

    def test_dtypes_follow_the_schema(self, df):
        expected = {spec.name: _DTYPES[spec.kind] for spec in SCHEMA.columns[1:]}

        assert df.dtypes.astype(str).to_dict() == expected

    def test_reads_from_path_and_through_the_registry(self):
        assert len(read_instruments_equities(EXTRACT)) == 15
        assert len(read_bdi_report_file(EXTRACT.read_bytes(), "InstrumentsEquities")) == 15

    def test_short_sunday_file_is_an_empty_frame_with_the_schema(self):
        raw = NO_RESULT_SHORT.read_bytes()
        assert raw.decode("utf-8-sig").split("\n")[1:] == ["Nenhum resultado"]

        empty = read_instruments_equities(raw)

        assert empty.empty
        assert list(empty.columns) == [spec.name for spec in SCHEMA.columns]

    def test_holiday_file_is_an_empty_frame_with_the_schema(self):
        empty = read_instruments_equities(NO_RESULT.read_bytes())

        assert empty.empty
        assert list(empty.columns) == [spec.name for spec in SCHEMA.columns]


class TestValues:
    def test_share(self, df):
        petr = df.loc["PETR4"]

        assert petr["category"] == "SHARES"
        assert petr["specification_code"] == "PN      N2"
        assert petr["distribution_id"] == 230
        assert petr["market_capitalisation"] == 5446501379
        assert petr["corporate_governance_level"] == "NIVEL 2"
        assert petr["trading_end_date"] == np.datetime64("9999-12-31", "us")
        assert pd.isna(petr["expiration_date"])

    def test_asset_named_true_stays_text(self, df):
        assert df.loc["TRUE11", "asset_code"] == "TRUE"

    def test_option_on_equity(self, df):
        option = df.loc["PETRA1"]

        assert option["option_type"] == "Call"
        assert option["option_style"] == "AMER"
        assert option["exercise_price"] == pytest.approx(43.94)
        assert option["series_type"] == "SEM CORRECAO"
        assert bool(option["premium_upfront_indicator"]) is True
        assert bool(option["protection_flag"]) is True
        assert bool(option["automatic_exercise_indicator"]) is False

    def test_unprotected_option(self, df):
        assert bool(df.loc["GOLDA232", "protection_flag"]) is False

    def test_dash_trading_start_date_is_null(self, df):
        assert pd.isna(df.loc["03BKETF11", "trading_start_date"])
        assert df.loc["03BKETF11", "expiration_date"] == pd.Timestamp("2050-08-15")

    def test_empty_fields_are_null(self, df):
        assert pd.isna(df.loc["IBXX11", "distribution_id"])
        assert pd.isna(df.loc["ABEVK138W4E", "days_to_settlement"])

    def test_corporate_action_date(self, df):
        assert df.loc["IAGR16", "corporate_action_start_date"] == pd.Timestamp("2022-09-01")

    def test_text_is_kept_exactly(self, df):
        assert df.loc["BBML3", "corporation_name"].endswith(" ")
