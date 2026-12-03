"""Extract RFQ lines from PDFs: line-item tables first, text lines as fallback."""
from __future__ import annotations

from pathlib import Path

import pdfplumber

from .extract_text import detect_customer, parse_text
from .schema import RFQ, Line
from .tables import is_header, map_header, rows_to_lines


def extract_pdf(path: str | Path) -> RFQ:
    path = Path(path)
    lines: list[Line] = []
    non_items: list[str] = []
    texts: list[str] = []

    with pdfplumber.open(path) as pdf:
        for page in pdf.pages:
            texts.append(page.extract_text() or "")
            for table in page.extract_tables():
                # The header may not be the first row (title rows inside the table).
                h = next((i for i, row in enumerate(table) if is_header(row)), None)
                if h is None:
                    continue
                tl, tn = rows_to_lines(table[h + 1 :], map_header(table[h]))
                for ln in tl:  # renumber across tables/pages
                    lines.append(ln.model_copy(update={"line": len(lines) + 1}))
                non_items += tn

    text = "\n".join(texts)
    if not lines:
        return parse_text(text, path.stem, email=False)

    customer_id, customer_name = detect_customer(text)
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
        print(extract_pdf(p).model_dump_json(indent=2))
