# tests/bdi/parsers/test_blocks.py

"""
Unit tests for bdi/parsers/_blocks.py on small synthetic files with the
shape of INDEXES: what the reader accepts and every way it fails.
"""

from __future__ import annotations

import pytest

from b3_data_collector.bdi.parsers._blocks import (
    BlockReportSchema,
    SubBlockSpec,
    ValueOnDaySpec,
    read_bdi_blocks,
)
from b3_data_collector.bdi.parsers._common import (
    REPAIRED_SUB_BLOCKS_ATTR,
    BDIFormatError,
    ColumnKind,
    ColumnSpec,
)

DESCRIPTION = "Mostra os índices. "

SCHEMA = BlockReportSchema(
    report       = "TEST",
    description  = DESCRIPTION,
    name_column  = "name",
    label_column = "label",
    sub_blocks   = (
        SubBlockSpec("Pontos do Dia", "Pontos", (
            ColumnSpec("Abertura", "open", ColumnKind.INTEGER_THOUSANDS),
            ColumnSpec("Fechamento", "close", ColumnKind.INTEGER_THOUSANDS),
        )),
        SubBlockSpec("Variações", "(%)", (
            ColumnSpec("Do dia", "change", ColumnKind.PERCENT),
            ValueOnDaySpec("Máximo no ano", "high", "high_on"),
        )),
    ),
)

EMPTY_BLOCK = "Pontos do Dia\n\nNenhum resultado\n\nVariações\n\nNenhum resultado"


def _block(name: str, label: str | None = None, *, close: str = "1.200",
           high: str = "1300 - 09 OUT") -> str:
    label = label or name
    return (
        f"{name}\n\nPontos do Dia\n\n{label};Pontos\nAbertura;1.100\nFechamento;{close}\n\n"
        f"Variações\n\n{label};(%)\nDo dia;-0,12%\nMáximo no ano;{high}"
    )


def _file(*blocks: str, description: bool = True) -> bytes:
    body = "\n\n".join(blocks)
    text = f"{DESCRIPTION}\n\n{body}" if description else body
    return ("﻿" + text).encode("utf-8")


class TestAccepted:
    def test_one_row_per_block_with_typed_values(self):
        df = read_bdi_blocks(_file(_block("IBOV"), _block("IBRX100", "IBrX100")), SCHEMA)

        assert df.to_dict("records") == [
            {"name": "IBOV", "label": "IBOV", "open": 1100, "close": 1200, "change": -0.12,
             "high": 1300, "high_on": "09 OUT"},
            {"name": "IBRX100", "label": "IBrX100", "open": 1100, "close": 1200,
             "change": -0.12, "high": 1300, "high_on": "09 OUT"},
        ]
        assert df.dtypes.astype(str).tolist() == [
            "string", "string", "Int64", "Int64", "Float64", "Int64", "string",
        ]

    def test_block_with_every_sub_block_empty_gives_no_row(self):
        df = read_bdi_blocks(_file(_block("IBOV"), f"IBOV BR+\n\n{EMPTY_BLOCK}"), SCHEMA)

        assert df["name"].tolist() == ["IBOV"]

    def test_new_block_name_is_a_new_row(self):
        df = read_bdi_blocks(_file(_block("IBOV"), _block("NEWIDX")), SCHEMA)

        assert df["name"].tolist() == ["IBOV", "NEWIDX"]

    @pytest.mark.parametrize("description", [True, False], ids=["full", "short"])
    def test_empty_day_is_an_empty_frame(self, description):
        df = read_bdi_blocks(_file(f"IBOV\n\n{EMPTY_BLOCK}", description=description), SCHEMA)

        assert df.empty
        assert tuple(df.columns) == SCHEMA.columns

    def test_dash_is_null_in_both_value_on_day_columns(self):
        df = read_bdi_blocks(_file(_block("IBOV", high="-", close="-")), SCHEMA)

        assert df[["close", "high", "high_on"]].isna().all(axis=None)

    def test_29_february_is_accepted(self):
        df = read_bdi_blocks(_file(_block("IBOV", high="1300 - 29 FEV")), SCHEMA)

        assert df["high_on"].iloc[0] == "29 FEV"

    def test_repeated_lines_in_the_exact_shape_are_removed(self):
        repeated = (
            "IBOV\n\nPontos do Dia\n\nIBOV;Pontos\n;IBOV;Pontos\nAbertura;1.100\n"
            ";Abertura;1.100\nFechamento;1.200;Fechamento;1.200\n\n"
            "Variações\n\nIBOV;(%)\nDo dia;-0,12%\nMáximo no ano;1300 - 09 OUT"
        )

        df = read_bdi_blocks(_file(repeated), SCHEMA)

        assert df[["open", "close"]].iloc[0].tolist() == [1100, 1200]
        assert df.attrs[REPAIRED_SUB_BLOCKS_ATTR] == ("IBOV/Pontos do Dia",)


class TestRejected:
    @pytest.mark.parametrize(
        ("old", "new", "message"),
        [
            ("Variações\n", "Variacoes\n", "expected sub-block title"),
            ("IBOV;(%)", "IBOV;%", "expected sub-block header"),
            ("Fechamento;", "Fecho;", "keys of 'Pontos do Dia' differ"),
            ("Fechamento;1.200", "Fechamento;1.200\nMédia;1.150", "keys of 'Pontos do Dia'"),
            ("Fechamento;1.200", "Fechamento;1.200;x", "exactly one value after the key"),
            ("Do dia;-0,12%", "Do dia;-0,12", "not a valid percent"),
            ("1300 - 09 OUT", "1300 - 09 OCT", "not '<integer> - DD MMM'"),
            ("1300 - 09 OUT", "1300 - 31 FEV", "not '<integer> - DD MMM'"),
            ("1300 - 09 OUT", "1.300 - 09 OUT", "not '<integer> - DD MMM'"),
            ("Pontos do Dia\n\n", "Pontos do Dia\n", "expected a blank line"),
            ("IBOV;(%)", "OTHER;(%)", "header label differs"),
            ("Abertura;1.100\n", "Abertura;1.100\n;Abertura;1.100\n", "keys of 'Pontos do Dia'"),
        ],
        ids=["title", "unit", "key", "extra-key", "extra-field", "percent-sign", "month",
             "day-of-month", "day-value-separator", "blank-line", "label", "stray-copy"],
    )
    def test_structure_and_value_errors(self, old, new, message):
        content = _file(_block("IBOV")).replace(old.encode(), new.encode(), 1)

        with pytest.raises(BDIFormatError, match=message):
            read_bdi_blocks(content, SCHEMA)

    def test_partly_empty_block_fails(self):
        partly = (
            "IBOV\n\nPontos do Dia\n\nNenhum resultado\n\n"
            "Variações\n\nIBOV;(%)\nDo dia;-0,12%\nMáximo no ano;1300 - 09 OUT"
        )

        with pytest.raises(BDIFormatError, match="1 empty and 1 filled"):
            read_bdi_blocks(_file(partly), SCHEMA)

    def test_repeated_block_name_fails(self):
        with pytest.raises(BDIFormatError, match="block name repeated") as info:
            read_bdi_blocks(_file(_block("IBOV"), _block("IBOV")), SCHEMA)

        assert info.value.value == "IBOV"

    def test_truncated_file_fails(self):
        content = _file(_block("IBOV")).rsplit("\n\nVariações".encode(), 1)[0]

        with pytest.raises(BDIFormatError, match="file ends in the middle of a block"):
            read_bdi_blocks(content, SCHEMA)

    def test_changed_description_fails(self):
        content = _file(_block("IBOV")).replace(DESCRIPTION.encode(), b"Outra descricao.")

        with pytest.raises(BDIFormatError, match="neither the report description"):
            read_bdi_blocks(content, SCHEMA)

    def test_short_layout_with_data_fails(self):
        with pytest.raises(BDIFormatError, match="without the report description has data"):
            read_bdi_blocks(_file(_block("IBOV"), description=False), SCHEMA)

    def test_repeated_lines_out_of_shape_fail(self):
        joined_differently = (
            "IBOV\n\nPontos do Dia\n\nIBOV;Pontos\n;IBOV;Pontos\nAbertura;1.100\n"
            ";Abertura;1.100\nFechamento;1.200;Fechamento;1.201\n\n"
            "Variações\n\nIBOV;(%)\nDo dia;-0,12%\nMáximo no ano;1300 - 09 OUT"
        )

        with pytest.raises(BDIFormatError, match="not joined to an identical copy"):
            read_bdi_blocks(_file(joined_differently), SCHEMA)
