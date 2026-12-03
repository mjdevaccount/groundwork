"""The xlsx decoder the workbook adapters share (openpyxl, read-only mode).

One sheet becomes rows of plain values, so an adapter's `transform` stays pure and the contract
kit replays recorded grids. A body that is not a zip, or a zip that would inflate past the
caller's cap, is refused before openpyxl opens it. Library checked: openpyxl, the standard xlsx
reader; read-only mode streams rows instead of building the whole workbook.

A read-only sheet trusts the `<dimension>` the file declares. A writer that declares `A1` for a
sheet of thousands of rows makes openpyxl stop after ONE row, silently; the decoder resets the
dimension first, so every row in the file is read whatever the header claims.
"""

from __future__ import annotations

import datetime as dt
import io
import zipfile
from collections.abc import Callable
from typing import Any

from market_ports.adapters._util import dec, require_extra

__all__ = ["MAX_INFLATED", "plain", "workbook_grid"]

#: The default cap on a workbook's inflated size.
MAX_INFLATED = 64 * 1024 * 1024


def plain(value: Any) -> Any:
    """A cell as a plain value: a float becomes an exact `Decimal`, a date or datetime ISO text."""
    if isinstance(value, float):
        return dec(value)
    if isinstance(value, dt.datetime | dt.date):
        return value.isoformat()
    return value


def workbook_grid(
    content: bytes,
    *,
    extra: str,
    sheet: str | None = None,
    max_inflated: int = MAX_INFLATED,
    keep: Callable[[list[Any]], bool] | None = None,
) -> list[list[Any]]:
    """One sheet of an xlsx as rows of plain values (`plain`).

    Trailing empty cells and rows are dropped; an empty row inside the sheet stays as `[]`.

    Args:
        content: the workbook body.
        extra: the market-ports extra that installs openpyxl, named in the `ImportError`.
        sheet: the sheet's name; None is the first sheet.
        max_inflated: the most bytes the zip's members may inflate to, summed.
        keep: a row filter applied while reading (a row it rejects is never held), or None.

    Raises:
        ValueError: not an xlsx (zip) body, it would inflate past `max_inflated`, or it has no
            sheet named `sheet`.
        ImportError: the extra is not installed.
    """
    if not content.startswith(b"PK"):
        raise ValueError("not an xlsx body")
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        if sum(i.file_size for i in z.infolist()) > max_inflated:
            raise ValueError(f"xlsx inflates past {max_inflated} bytes")
    openpyxl = require_extra("openpyxl", extra)
    wb = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    try:
        if sheet is None:
            ws = wb.worksheets[0]
        elif sheet in wb.sheetnames:
            ws = wb[sheet]
        else:
            raise ValueError(f"no sheet {sheet!r} (sheets: {', '.join(wb.sheetnames)})")
        reset = getattr(ws, "reset_dimensions", None)
        if callable(reset):
            reset()  # read every row, not the declared dimension (module docstring)
        grid: list[list[Any]] = []
        for row in ws.iter_rows(values_only=True):
            cells = [plain(v) for v in row]
            while cells and cells[-1] is None:
                cells.pop()
            if keep is None or keep(cells):
                grid.append(cells)
    finally:
        wb.close()
    while grid and not grid[-1]:
        grid.pop()
    return grid
