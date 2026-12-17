# tests/bdi/parsers/test_common.py

"""
Unit tests for bdi/parsers/_common.py — the strict BDI table reader and
the shared helpers. Uses a small synthetic schema; the real report
layouts are covered by the per-report tests with B3 fixtures.
"""

from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pytest

from b3_data_collector.bdi.parsers._common import (
    PERPETUAL_EXPIRY,
    TABLE_FOOTER,
    BDIFormatError,
    ColumnKind,
    ColumnSpec,
    ReportSchema,
    column_dtype,
    convert_value,
    parse_percentage,
    read_bdi_table,
)

SCHEMA = ReportSchema(
    report  = "DummyReport",
    footer  = TABLE_FOOTER,
    columns = (
        ColumnSpec("Símbolo",    "symbol",    ColumnKind.TEXT),
        ColumnSpec("Data",       "day",       ColumnKind.DATE),
        ColumnSpec("Quantidade", "quantity",  ColumnKind.INTEGER),
        ColumnSpec("Dias",       "days",      ColumnKind.INTEGER_THOUSANDS),
        ColumnSpec("Preço",      "price",     ColumnKind.DECIMAL),
        ColumnSpec("Ativo",      "is_active", ColumnKind.BOOLEAN),
    ),
)

HEADER = "Símbolo;Data;Quantidade;Dias;Preço;Ativo"
PREAMBLE = "Descrição longa do relatório, como a B3 escreve \nGlossário;https://example.com\n\n"


def _file(*data_lines: str, preamble: str = PREAMBLE, header: str = HEADER,
          footer: str = TABLE_FOOTER) -> bytes:
    return (preamble + "\n".join([header, *data_lines, footer])).encode("utf-8-sig")


class TestHelpers:
    def test_perpetual_expiry_is_year_9999_december_31st(self):
        assert PERPETUAL_EXPIRY == date(9999, 12, 31)

    def test_parse_percentage_converts_comma_decimal_and_percent_sign(self):
        result = parse_percentage(pd.Series(["2,92%", "1,50"]))

        assert result.iloc[0] == pytest.approx(0.0292)
        assert result.iloc[1] == pytest.approx(0.0150)
        assert result.dtype == "float64"


class TestLayout:
    def test_parses_rows_with_declared_names_and_dtypes(self):
        df = read_bdi_table(_file("ABC;30/06/2026;10;1.114;0,25;true"), SCHEMA)

        assert list(df.columns) == ["symbol", "day", "quantity", "days", "price", "is_active"]
        assert df.dtypes.astype(str).tolist() == [
            "string", "datetime64[us]", "Int64", "Int64", "Float64", "boolean",
        ]
        row = df.iloc[0]
        assert row["symbol"] == "ABC"
        assert row["day"] == pd.Timestamp("2026-06-30")
        assert row["quantity"] == 10
        assert row["days"] == 1114
        assert row["price"] == pytest.approx(0.25)
        assert bool(row["is_active"]) is True

    def test_header_is_found_after_a_preamble_of_any_length(self):
        preamble = "Uma linha\nOutra linha \nMais uma\nGlossário;https://example.com\n\n"

        df = read_bdi_table(_file("ABC;-;-;-;-;-", preamble=preamble), SCHEMA)

        assert len(df) == 1

    def test_bom_is_not_part_of_the_first_column_name(self):
        content = _file("ABC;-;-;-;-;-")
        assert content.startswith(b"\xef\xbb\xbf")

        assert len(read_bdi_table(content, SCHEMA)) == 1
        assert len(read_bdi_table(TestShortNoResult.SHORT, SCHEMA)) == 0

    def test_file_opening_on_the_header_with_rows_fails(self):
        content = (HEADER + "\nABC;-;-;-;-;-\n" + TABLE_FOOTER).encode("utf-8-sig")

        with pytest.raises(BDIFormatError, match="starts with the header") as raised:
            read_bdi_table(content, SCHEMA)

        assert raised.value.line == 1

    def test_crlf_line_endings_are_accepted(self):
        content = _file("ABC;-;-;-;-;-").replace(b"\n", b"\r\n")

        assert len(read_bdi_table(content, SCHEMA)) == 1

    def test_reads_from_path(self, tmp_path):
        path = tmp_path / "report.csv"
        path.write_bytes(_file("ABC;-;-;-;-;-"))

        assert len(read_bdi_table(path, SCHEMA)) == 1

    def test_changed_header_fails_with_expected_and_found(self):
        content = _file("ABC;-;-;-;-;-", header="Símbolo;Data;Qtd;Dias;Preço;Ativo")

        with pytest.raises(BDIFormatError, match="header not found") as raised:
            read_bdi_table(content, SCHEMA)

        assert HEADER in str(raised.value)
        assert "Qtd" in str(raised.value)

    def test_extra_column_in_header_fails(self):
        content = _file("ABC;-;-;-;-;-;x", header=HEADER + ";Nova coluna")

        with pytest.raises(BDIFormatError, match="header not found"):
            read_bdi_table(content, SCHEMA)

    def test_missing_footer_fails(self):
        content = (PREAMBLE + HEADER + "\nABC;-;-;-;-;-\n").encode("utf-8-sig")

        with pytest.raises(BDIFormatError, match="truncated") as raised:
            read_bdi_table(content, SCHEMA)

        assert raised.value.value == "ABC;-;-;-;-;-"

    def test_trailing_blank_lines_after_footer_are_ignored(self):
        content = _file("ABC;-;-;-;-;-") + b"\n\n"

        assert len(read_bdi_table(content, SCHEMA)) == 1

    def test_row_with_wrong_field_count_fails_with_its_line(self):
        content = _file("ABC;-;-;-;-;-", "DEF;-;-;-;-")

        with pytest.raises(BDIFormatError, match="5 fields, expected 6") as raised:
            read_bdi_table(content, SCHEMA)

        # Preamble is 3 lines, header is line 4, so the second data row is line 6.
        assert raised.value.line == 6


class TestNoResult:
    def test_only_no_result_line_is_an_empty_typed_frame(self):
        df = read_bdi_table(_file("Nenhum resultado"), SCHEMA)

        assert df.empty
        assert list(df.columns) == ["symbol", "day", "quantity", "days", "price", "is_active"]
        assert df.dtypes.astype(str).tolist() == [
            "string", "datetime64[us]", "Int64", "Int64", "Float64", "boolean",
        ]

    def test_no_result_mixed_with_rows_fails(self):
        content = _file("ABC;-;-;-;-;-", "Nenhum resultado")

        with pytest.raises(BDIFormatError, match="1 fields, expected 6"):
            read_bdi_table(content, SCHEMA)

    def test_header_with_no_data_rows_fails(self):
        with pytest.raises(BDIFormatError, match="no data rows"):
            read_bdi_table(_file(), SCHEMA)

    def test_schema_without_no_result_line_treats_it_as_a_row(self):
        schema = ReportSchema(SCHEMA.report, SCHEMA.columns, TABLE_FOOTER, no_result_line=None)

        with pytest.raises(BDIFormatError, match="1 fields, expected 6"):
            read_bdi_table(_file("Nenhum resultado"), schema)


class TestWithoutFooter:
    SCHEMA_NO_FOOTER = ReportSchema(SCHEMA.report, SCHEMA.columns, footer=None)

    @staticmethod
    def _file(*data_lines: str) -> bytes:
        return (PREAMBLE + "\n".join([HEADER, *data_lines])).encode("utf-8-sig")

    def test_last_line_is_data(self):
        df = read_bdi_table(self._file("A;-;-;-;-;-", "B;-;-;-;-;-"), self.SCHEMA_NO_FOOTER)

        assert df["symbol"].tolist() == ["A", "B"]

    def test_final_newline_is_optional(self):
        content = self._file("A;-;-;-;-;-", "B;-;-;-;-;-")

        assert len(read_bdi_table(content + b"\n", self.SCHEMA_NO_FOOTER)) == 2

    def test_row_cut_in_the_middle_fails(self):
        with pytest.raises(BDIFormatError, match="3 fields, expected 6"):
            read_bdi_table(self._file("A;-;-;-;-;-", "B;-;-"), self.SCHEMA_NO_FOOTER)

    def test_no_result_day(self):
        df = read_bdi_table(self._file("Nenhum resultado"), self.SCHEMA_NO_FOOTER)

        assert df.empty
        assert len(df.columns) == 6

    def test_header_only_fails(self):
        with pytest.raises(BDIFormatError, match="no data rows"):
            read_bdi_table(self._file(), self.SCHEMA_NO_FOOTER)


class TestShortNoResult:
    """The short empty-day file: header and "Nenhum resultado", nothing else."""

    SHORT = (HEADER + "\nNenhum resultado").encode("utf-8-sig")

    def test_is_an_empty_typed_frame(self):
        df = read_bdi_table(self.SHORT, SCHEMA)

        assert df.empty
        assert df.dtypes.astype(str).tolist() == [
            "string", "datetime64[us]", "Int64", "Int64", "Float64", "boolean",
        ]

    def test_is_accepted_when_the_schema_has_no_footer(self):
        schema = ReportSchema(SCHEMA.report, SCHEMA.columns, footer=None)

        assert read_bdi_table(self.SHORT, schema).empty

    def test_edge_whitespace_and_final_newline_are_ignored(self):
        content = ("\n" + HEADER + "\nNenhum resultado\n  ").encode("utf-8-sig")

        assert read_bdi_table(content, SCHEMA).empty

    @pytest.mark.parametrize(
        "content",
        [
            HEADER + "\r\nNenhum resultado",
            HEADER + "\nNenhum resultado\n" + TABLE_FOOTER,
            "Glossário;https://example.com\n" + HEADER + "\nNenhum resultado",
            HEADER + "\n\nNenhum resultado",
            HEADER + "\nNenhum resultado\nABC;-;-;-;-;-",
            "Símbolo;Data;Qtd;Dias;Preço;Ativo\nNenhum resultado",
            "Nenhum resultado",
        ],
        ids=["crlf", "with-footer", "partial-preamble", "blank-line", "extra-row",
             "other-header", "marker-only"],
    )
    def test_any_other_combination_fails(self, content):
        with pytest.raises(BDIFormatError):
            read_bdi_table(content.encode("utf-8-sig"), SCHEMA)

    def test_schema_without_no_result_line_rejects_it(self):
        schema = ReportSchema(SCHEMA.report, SCHEMA.columns, TABLE_FOOTER, no_result_line=None)

        with pytest.raises(BDIFormatError):
            read_bdi_table(self.SHORT, schema)


class TestMaxRows:
    """``max_rows`` caps the data rows; the no-result layouts still give zero rows."""

    SCHEMA_ONE_ROW = ReportSchema(SCHEMA.report, SCHEMA.columns, TABLE_FOOTER, max_rows=1)
    ROW = "ABC;30/06/2026;10;1.114;0,25;true"

    def test_a_single_row_is_accepted(self):
        assert len(read_bdi_table(_file(self.ROW), self.SCHEMA_ONE_ROW)) == 1

    def test_more_rows_fail_naming_the_first_extra_line(self):
        with pytest.raises(BDIFormatError, match="2 data rows; the report allows at most 1") as info:
            read_bdi_table(_file(self.ROW, "DEF;-;-;-;-;-"), self.SCHEMA_ONE_ROW)

        assert info.value.line == 6
        assert info.value.value == "DEF;-;-;-;-;-"

    @pytest.mark.parametrize(
        "content",
        [_file("Nenhum resultado"), (HEADER + "\nNenhum resultado").encode("utf-8-sig")],
        ids=["full", "short"],
    )
    def test_no_result_layouts_are_still_empty(self, content):
        assert read_bdi_table(content, self.SCHEMA_ONE_ROW).empty

    def test_header_without_rows_still_fails(self):
        with pytest.raises(BDIFormatError, match="no data rows"):
            read_bdi_table(_file(), self.SCHEMA_ONE_ROW)

    def test_default_has_no_limit(self):
        assert SCHEMA.max_rows is None
        assert len(read_bdi_table(_file(*[self.ROW] * 3), SCHEMA)) == 3


class TestValues:
    def test_dash_and_empty_are_null_in_every_kind(self):
        df = read_bdi_table(_file("-;-;-;-;-;-", ";;;;;"), SCHEMA)

        assert df.isna().all().all()

    def test_text_is_kept_exactly(self):
        df = read_bdi_table(_file("PETR   PN      N2 ;-;-;-;-;-"), SCHEMA)

        assert df["symbol"].iloc[0] == "PETR   PN      N2 "

    def test_text_that_looks_like_a_boolean_stays_text(self):
        df = read_bdi_table(_file("TRUE;-;-;-;-;-"), SCHEMA)

        assert df["symbol"].iloc[0] == "TRUE"

    def test_perpetual_date_is_a_real_date(self):
        df = read_bdi_table(_file("ABC;31/12/9999;-;-;-;-"), SCHEMA)

        assert df["day"].iloc[0] == np.datetime64("9999-12-31", "us")

    def test_boolean_is_case_insensitive(self):
        df = read_bdi_table(_file("A;-;-;-;-;True", "B;-;-;-;-;false", "C;-;-;-;-;TRUE"), SCHEMA)

        assert df["is_active"].tolist() == [True, False, True]

    def test_dash_alone_is_null_but_negative_decimal_is_a_number(self):
        df = read_bdi_table(_file("A;-;-;-;-;-", "B;-;-;-;-0,015;-"), SCHEMA)

        assert pd.isna(df["price"].iloc[0])
        assert df["price"].iloc[1] == pytest.approx(-0.015)

    def test_thousands_with_several_groups(self):
        df = read_bdi_table(_file("ABC;-;-;22.652.961;-;-"), SCHEMA)

        assert df["days"].iloc[0] == 22652961

    def test_plain_digits_are_accepted_in_thousands_column(self):
        df = read_bdi_table(_file("ABC;-;-;999;-;-"), SCHEMA)

        assert df["days"].iloc[0] == 999

    @pytest.mark.parametrize(
        ("row", "column", "value"),
        [
            ("ABC;31/02/2026;-;-;-;-", "day", "31/02/2026"),
            ("ABC;2026-06-30;-;-;-;-", "day", "2026-06-30"),
            ("ABC;-;1.114;-;-;-", "quantity", "1.114"),
            ("ABC;-;1,5;-;-;-", "quantity", "1,5"),
            ("ABC;-;-;1,5;-;-", "days", "1,5"),
            ("ABC;-;-;11.14;-;-", "days", "11.14"),
            ("ABC;-;-;-1.000;-;-", "days", "-1.000"),
            ("ABC;-;-;-;1.5;-", "price", "1.5"),
            ("ABC;-;-;-;1.000,5;-", "price", "1.000,5"),
            ("ABC;-;-;-;-;yes", "is_active", "yes"),
        ],
    )
    def test_invalid_value_fails_with_column_line_and_value(self, row, column, value):
        with pytest.raises(BDIFormatError, match="not a valid") as raised:
            read_bdi_table(_file("OK;-;-;-;-;-", row), SCHEMA)

        error = raised.value
        assert error.report == "DummyReport"
        assert error.column == column
        assert error.value == value
        assert error.line == 6


class TestPercent:
    """``ColumnKind.PERCENT`` through ``convert_value``, as the block reader uses it."""

    SPEC = ColumnSpec("Do dia", "change_day_pct", ColumnKind.PERCENT)

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [("-0,12%", -0.12), ("0,00%", 0.0), ("16,62%", 16.62), ("1.234,5%", 1234.5)],
    )
    def test_percentage_points_as_published(self, raw, expected):
        assert convert_value(raw, self.SPEC, 7, "TEST") == pytest.approx(expected)

    def test_dash_is_null(self):
        assert convert_value("-", self.SPEC, 7, "TEST") is None

    @pytest.mark.parametrize("raw", ["-0,12", "12%", "-0.12%", "0,12 %", "%"])
    def test_anything_else_fails_with_line_and_value(self, raw):
        with pytest.raises(BDIFormatError, match="not a valid percent") as info:
            convert_value(raw, self.SPEC, 7, "TEST")

        assert (info.value.line, info.value.value, info.value.column) == (
            7, raw, "change_day_pct",
        )

    def test_dtype(self):
        assert column_dtype(ColumnKind.PERCENT) == "Float64"


class TestThousandsKinds:
    SIGNED = ColumnSpec("Variação", "change", ColumnKind.SIGNED_INTEGER_THOUSANDS)
    PRICE = ColumnSpec("Preço", "price", ColumnKind.DECIMAL_THOUSANDS)

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [("0", 0), ("-67", -67), ("1.992", 1992), ("-3.000", -3000), ("-2.364.400", -2364400)],
    )
    def test_signed_integer_thousands(self, raw, expected):
        assert convert_value(raw, self.SIGNED, 9, "TEST") == expected

    @pytest.mark.parametrize("raw", ["+3", "-14.73", "1.0000", "1,5", "--3", "3-"])
    def test_signed_integer_thousands_rejects(self, raw):
        with pytest.raises(BDIFormatError, match="signed_integer_thousands"):
            convert_value(raw, self.SIGNED, 9, "TEST")

    @pytest.mark.parametrize(
        ("raw", "expected"),
        [("371,2600", 371.26), ("718.225,1400", 718225.14), ("3.691.326,2300", 3691326.23)],
    )
    def test_decimal_thousands(self, raw, expected):
        assert convert_value(raw, self.PRICE, 9, "TEST") == pytest.approx(expected)

    @pytest.mark.parametrize("raw", ["-371,26", "371", "3.691.326", "37.1,26", "371.26"])
    def test_decimal_thousands_rejects(self, raw):
        with pytest.raises(BDIFormatError, match="decimal_thousands"):
            convert_value(raw, self.PRICE, 9, "TEST")

    def test_dtypes(self):
        assert column_dtype(ColumnKind.SIGNED_INTEGER_THOUSANDS) == "Int64"
        assert column_dtype(ColumnKind.DECIMAL_THOUSANDS) == "Float64"


class TestEmptyAsZero:
    SCHEMA = ReportSchema(
        report  = "TEST",
        footer  = None,
        columns = (
            ColumnSpec("Símbolo", "symbol", ColumnKind.TEXT),
            ColumnSpec("Coberta", "covered", ColumnKind.INTEGER_THOUSANDS, empty_as_zero=True),
            ColumnSpec("Outra", "other", ColumnKind.INTEGER_THOUSANDS),
        ),
    )

    def _read(self, *rows: str) -> pd.DataFrame:
        content = (PREAMBLE + "\n".join(["Símbolo;Coberta;Outra", *rows])).encode("utf-8-sig")
        return read_bdi_table(content, self.SCHEMA)

    def test_empty_is_zero_dash_is_null_only_where_declared(self):
        df = self._read("A;;", "B;-;-", "C;1.200;3")

        assert df["covered"].tolist()[0] == 0
        assert pd.isna(df["covered"].iloc[1])
        assert df["covered"].iloc[2] == 1200
        assert df["other"].isna().tolist() == [True, True, False]

    def test_convert_value_follows_the_same_rule(self):
        spec = self.SCHEMA.columns[1]

        assert convert_value("", spec, 1, "TEST") == 0
        assert convert_value("-", spec, 1, "TEST") is None

    @pytest.mark.parametrize("kind", [ColumnKind.TEXT, ColumnKind.DECIMAL, ColumnKind.DATE])
    def test_only_count_kinds_accept_it(self, kind):
        with pytest.raises(ValueError, match="only for count kinds"):
            ColumnSpec("X", "x", kind, empty_as_zero=True)


class TestUniqueKey:
    SCHEMA = ReportSchema(
        report     = "TEST",
        footer     = None,
        unique_key = ("symbol", "segment"),
        columns    = (
            ColumnSpec("Símbolo", "symbol", ColumnKind.TEXT),
            ColumnSpec("Segmento", "segment", ColumnKind.TEXT),
        ),
    )

    def _read(self, *rows: str) -> pd.DataFrame:
        content = (PREAMBLE + "\n".join(["Símbolo;Segmento", *rows])).encode("utf-8-sig")
        return read_bdi_table(content, self.SCHEMA)

    def test_distinct_keys_pass(self):
        assert len(self._read("A;X", "A;Y", "B;X")) == 3

    def test_repeated_key_fails_naming_the_second_line(self):
        with pytest.raises(BDIFormatError, match="repeated in the file") as info:
            self._read("A;X", "B;X", "A;X")

        assert (info.value.line, info.value.value) == (7, "A;X")

    def test_default_has_no_check(self):
        assert SCHEMA.unique_key == ()


class TestBDIFormatError:
    def test_is_a_value_error(self):
        assert issubclass(BDIFormatError, ValueError)

    def test_with_trade_date_keeps_details_and_adds_date_to_message(self):
        error = BDIFormatError("DummyReport", "value is not a valid date",
                               column="day", line=7, value="x")

        dated = error.with_trade_date(date(2026, 11, 27))

        assert dated.trade_date == date(2026, 11, 27)
        assert (dated.report, dated.column, dated.line, dated.value) == (
            "DummyReport", "day", 7, "x",
        )
        assert "date=2026-11-27" in str(dated)
        assert "column=day" in str(dated)
