# src/b3_data_collector/bdi/parsers/__init__.py

"""
BDI report parsers — public surface of the ``parsers`` subpackage.

Importing this package imports every report module below, which
registers its parser via ``@register_parser`` as a side effect.

Adding support for a new report:

    1. Write ``_<report_name>.py`` declaring a ``SCHEMA``
       (``_common.ReportSchema``: B3 header text, canonical name and
       ``ColumnKind`` of every column, plus the footer line and, for a
       single-day file without a date column, ``max_rows``) and a
       ``read_<report_name>(source) -> pd.DataFrame`` function that calls
       ``_common.read_bdi_table(source, SCHEMA)``, decorated with
       ``@register_parser("<ApiName>")``.
    2. Add it to the import list below.
    3. Add a reduced real fixture under ``tests/fixtures/bdi/`` and a
       contract doc under ``docs/bdi/``.

Reports made of key/value blocks instead of a table (``INDEXES``) declare
a ``_blocks.BlockReportSchema`` and call ``_blocks.read_bdi_blocks``.

Parsers built on ``read_bdi_table`` or ``read_bdi_blocks`` raise
``BDIFormatError`` when a file does not match the declared layout.
"""

from __future__ import annotations

from . import (
    _btb_loan_balance,  # noqa: F401  (imported for @register_parser side effect)
    _consolidated_trades_derivatives,  # noqa: F401  (imported for @register_parser side effect)
    _di_over,  # noqa: F401  (imported for @register_parser side effect)
    _indexes,  # noqa: F401  (imported for @register_parser side effect)
    _instruments_derivatives,  # noqa: F401  (imported for @register_parser side effect)
    _instruments_equities,  # noqa: F401  (imported for @register_parser side effect)
    _open_positions_equities,  # noqa: F401  (imported for @register_parser side effect)
)
from ._common import BDIFormatError
from ._registry import read_bdi_report_file

__all__: list[str] = ["BDIFormatError", "read_bdi_report_file"]
