# tests/bdi/test_yearly_content.py

"""
Unit tests for bdi/_yearly_content.py against real B3 bytes: the yearly
DIover export of 1986 (no preamble, the series starts on 1986-03-06), 1987
(preamble with the glossary page link) and 2026 up to 2026-12-11 (preamble
with the glossary PDF link, the current year). Rejections are built by
changing those bytes in one place.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from b3_data_collector.bdi._yearly_content import (
    DI_OVER_YEARLY,
    UTF8_BOM,
    YearlyFileRejectedError,
    read_data_rows,
    validate_yearly_file,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "bdi"
YEAR_1986 = FIXTURES / "DIover-yearly-1986.csv"
YEAR_1987 = FIXTURES / "DIover-yearly-1987.csv"
YEAR_2026 = FIXTURES / "DIover-yearly-2026-partial.csv"
DAILY = FIXTURES / "DIover-2026-11-27.csv"

TODAY = date(2026, 12, 13)


def _validate(content: bytes, year: int, today: date = TODAY):
    return validate_yearly_file(content, DI_OVER_YEARLY, year, today)


def _rejection(content: bytes, year: int, today: date = TODAY) -> str:
    with pytest.raises(YearlyFileRejectedError) as info:
        _validate(content, year, today)
    assert info.value.year == year
    return info.value.reason


class TestRealFiles:
    @pytest.mark.parametrize(
        ("path", "year", "layout", "rows", "first", "last", "without_row"),
        [
            (YEAR_1986, 1986, "no-preamble", 205, date(1986, 3, 6), date(1986, 12, 30), 9),
            (YEAR_1987, 1987, "preamble-glossary-page", 243, date(1987, 1, 2),
             date(1987, 12, 31), 17),
            (YEAR_2026, 2026, "preamble-glossary-pdf", 236, date(2026, 1, 2),
             date(2026, 12, 11), 10),
        ],
    )
    def test_accepted_with_summary(self, path, year, layout, rows, first, last, without_row):
        summary = _validate(path.read_bytes(), year)

        assert summary.layout == layout
        assert summary.rows == rows == len(summary.rows_by_date)
        assert (summary.first_date, summary.last_date) == (first, last)
        assert len(summary.weekdays_without_row) == without_row

    def test_weekdays_without_row_are_holidays_and_gaps(self):
        summary = _validate(YEAR_2026.read_bytes(), 2026)

        assert date(2026, 4, 21) in summary.weekdays_without_row  # Tiradentes
        assert date(2026, 7, 9) not in summary.weekdays_without_row  # São Paulo only

    def test_pdf_preamble_is_the_daily_files_preamble(self):
        daily = DAILY.read_bytes()
        daily_preamble = daily[len(UTF8_BOM):daily.index("Número".encode())]
        layouts = {layout.name: layout.preamble for layout in DI_OVER_YEARLY.layouts}

        assert layouts["preamble-glossary-pdf"] == daily_preamble

    def test_rows_match_the_daily_archive(self):
        summary = _validate(YEAR_2026.read_bytes(), 2026)
        daily_row = DAILY.read_bytes().decode("utf-8").rsplit("\n", 1)[-1]

        assert summary.rows_by_date[date(2026, 11, 27)] == f"27/11/2026;{daily_row}"

    def test_one_final_newline_is_tolerated(self):
        assert _validate(YEAR_1987.read_bytes() + b"\n", 1987).rows == 243


class TestRejections:
    def test_empty(self):
        assert "empty" in _rejection(b"", 1987)

    def test_html_page(self):
        reason = _rejection(b"<!DOCTYPE html><html><body>Erro</body></html>", 1987)

        assert "no UTF-8 BOM" in reason and "<!DOCTYPE" in reason

    def test_invalid_utf8(self):
        content = YEAR_1987.read_bytes().replace("Média".encode(), b"M\xe9dia")

        assert "not valid UTF-8" in _rejection(content, 1987)

    def test_crlf(self):
        content = YEAR_1987.read_bytes().replace(b"\n", b"\r\n")

        assert "CR found" in _rejection(content, 1987)

    def test_unknown_preamble(self):
        content = YEAR_1987.read_bytes().replace(b"glossario/", b"glossario-novo/")

        assert "unknown layout" in _rejection(content, 1987)

    def test_daily_header_without_date_column(self):
        content = YEAR_1986.read_bytes().replace("Data referência;".encode(), b"", 1)

        assert "unknown layout" in _rejection(content, 1986)

    def test_header_without_rows(self):
        content = YEAR_1986.read_bytes()
        header_end = content.index(b"\n") + 1

        assert "without data rows" in _rejection(content[:header_end], 1986)

    def test_no_result(self):
        content = YEAR_1986.read_bytes()
        header_end = content.index(b"\n") + 1

        assert "Nenhum resultado" in _rejection(content[:header_end] + b"Nenhum resultado", 1986)

    def test_wrong_field_count(self):
        content = YEAR_1987.read_bytes().replace(b"02/01/1987;0;", b"02/01/1987;", 1)

        assert "line 8: 5 fields" in _rejection(content, 1987)

    def test_date_outside_the_year(self):
        assert "outside 1988" in _rejection(YEAR_1987.read_bytes(), 1988)

    def test_badly_formed_date(self):
        content = YEAR_1987.read_bytes().replace(b"05/01/1987", b"5/1/1987", 1)

        assert "not dd/mm/yyyy" in _rejection(content, 1987)

    def test_weekend_date(self):
        content = YEAR_1987.read_bytes().replace(b"02/01/1987", b"03/01/1987", 1)

        assert "weekend" in _rejection(content, 1987)

    def test_dates_not_increasing(self):
        content = YEAR_1987.read_bytes().replace(b"06/01/1987", b"02/01/1987", 1)

        assert "strictly increasing" in _rejection(content, 1987)

    def test_value_with_thousands_separator(self):
        content = YEAR_1987.read_bytes().replace(b";45615,1;", b";45.615,1;", 1)

        assert "unexpected value '45.615,1'" in _rejection(content, 1987)

    def test_first_year_must_start_on_the_series_start(self):
        content = YEAR_1986.read_bytes().replace(b"06/03/1986;0;35;24,52;0;0\n", b"", 1)

        assert "series starts on 1986-03-06" in _rejection(content, 1986)

    def test_closed_year_cut_short(self):
        content = YEAR_1987.read_bytes()
        cut = content.index(b"\n01/12/1987")

        assert "last date 1987-11-30 is too early" in _rejection(content[:cut], 1987)

    def test_current_year_far_behind_today(self):
        reason = _rejection(YEAR_2026.read_bytes(), 2026, today=date(2026, 12, 31))

        assert "last date 2026-12-11 is too early" in reason

    def test_hole_in_the_year(self):
        content = YEAR_1987.read_bytes()
        start = content.index(b"\n01/06/1987")
        end = content.index(b"\n01/09/1987")

        assert "at least 90%" in _rejection(content[:start] + content[end:], 1987)


class TestReadDataRows:
    def test_keys_are_iso_dates(self):
        rows = read_data_rows(YEAR_1987.read_bytes(), DI_OVER_YEARLY, 1987)

        assert len(rows) == 243
        assert rows["1987-12-31"] == "31/12/1987;0;51173,2;60,08;0;0"

    def test_missing_header_raises(self):
        with pytest.raises(YearlyFileRejectedError, match="no header"):
            read_data_rows(UTF8_BOM + b"nothing", DI_OVER_YEARLY, 1987)
