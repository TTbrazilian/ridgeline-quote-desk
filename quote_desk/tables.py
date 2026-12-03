"""Shared logic for tabular RFQs (PDF tables, spreadsheets)."""
from __future__ import annotations

from collections.abc import Iterable, Sequence

from .extract_text import normalize_unit
from .schema import Line

# Checked in this order: "Item Description" is a description, "Item #" is a part.
COLUMN_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("description", ("desc",)),
    ("quantity", ("qty", "quantity")),
    ("unit", ("uom", "unit")),
    ("note", ("note", "comment", "remark")),
    ("part", ("part", "item", "sku", "catalog", "cat #", "p/n")),
]


def cell_text(v: object) -> str:
    return "" if v is None else str(v).strip()


def map_header(row: Sequence[object]) -> dict[str, int]:
    """Map column role -> index from a header row (case-insensitive keywords)."""
    cols: dict[str, int] = {}
    for i, v in enumerate(row):
        h = cell_text(v).lower()
        if not h:
            continue
        for role, keys in COLUMN_KEYWORDS:
            if role not in cols and any(k in h for k in keys):
                cols[role] = i
                break
    return cols


def is_header(row: Sequence[object]) -> bool:
    """A line-item header names a quantity plus a part or description column."""
    cols = map_header(row)
    return "quantity" in cols and ("part" in cols or "description" in cols)


def _qty(v: object) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, float):
        return int(v) if v.is_integer() else None
    s = cell_text(v).replace(",", "")
    return int(s) if s.isdigit() else None


def rows_to_lines(rows: Iterable[Sequence[object]], cols: dict[str, int]) -> tuple[list[Line], list[str]]:
    """Turn data rows into Lines; rows with neither quantity nor part become non-item rows."""
    def get(row: Sequence[object], role: str) -> object:
        i = cols.get(role)
        return row[i] if i is not None and i < len(row) else None

    lines: list[Line] = []
    non_items: list[str] = []
    for row in rows:
        part, desc = cell_text(get(row, "part")), cell_text(get(row, "description"))
        raw_qty, raw_unit = get(row, "quantity"), get(row, "unit")
        qty = _qty(raw_qty)
        if qty is None and not part:
            text = " ".join(cell_text(c) for c in row if cell_text(c))
            if text:
                non_items.append(text)
            continue

        unit = normalize_unit(raw_unit)
        flags: list[str] = []
        if qty is None:
            flags.append("unparsed_quantity")
        if cell_text(raw_unit) and unit is None:
            flags.append("unknown_unit")
        lines.append(
            Line(
                line=len(lines) + 1,
                as_written=" ".join(x for x in (part, desc) if x),
                quantity=qty,
                unit=unit,
                flags=flags,
                needs_review=bool(flags),
                note=cell_text(get(row, "note")) or None,
            )
        )
    return lines, non_items
