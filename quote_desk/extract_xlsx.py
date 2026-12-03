"""Extract RFQ lines from spreadsheets (openpyxl, read-only, cached values)."""
from __future__ import annotations

from pathlib import Path

import openpyxl

from .extract_text import detect_customer
from .schema import RFQ, Line
from .tables import cell_text, is_header, map_header, rows_to_lines

HEADER_SCAN_ROWS = 15


def extract_xlsx(path: str | Path) -> RFQ:
    path = Path(path)
    lines: list[Line] = []
    non_items: list[str] = []
    all_text: list[str] = []

    wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            rows = [tuple(r) for r in ws.iter_rows(values_only=True)]
            all_text += [cell_text(c) for r in rows for c in r if cell_text(c)]

            h = next((i for i, r in enumerate(rows[:HEADER_SCAN_ROWS]) if is_header(r)), None)
            if h is None:
                continue
            data = []
            for r in rows[h + 1 :]:
                if not any(cell_text(c) for c in r):
                    break  # first empty row ends the table
                data.append(r)

            sl, sn = rows_to_lines(data, map_header(rows[h]))
            for ln in sl:  # renumber across sheets
                lines.append(ln.model_copy(update={"line": len(lines) + 1}))
            non_items += sn
    finally:
        wb.close()

    customer_id, customer_name = detect_customer("\n".join(all_text))
    return RFQ(
        rfq_id=path.stem,
        customer_id=customer_id,
        customer_name=customer_name,
        lines=lines,
        non_item_rows=non_items,
    )


if __name__ == "__main__":
    import sys

    for p in sys.argv[1:]:
        print(extract_xlsx(p).model_dump_json(indent=2))
