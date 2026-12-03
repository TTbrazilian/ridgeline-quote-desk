"""Run the Ridgeline Quote Desk pipeline over rfqs/ and write outputs/<stem>.json.

Usage: python run_pipeline.py [--rfqs DIR] [--out DIR]

Reads only rfqs/ and the reference CSVs; never answer_key/.
"""
from __future__ import annotations

import argparse
import json
import traceback
from collections.abc import Callable
from pathlib import Path

from quote_desk.extract_pdf import extract_pdf
from quote_desk.extract_text import extract_text
from quote_desk.extract_xlsx import extract_xlsx
from quote_desk.matching import match_rfq
from quote_desk.schema import RFQ, Line

ROOT = Path(__file__).resolve().parent


def stub_image(path: Path) -> RFQ:
    return RFQ(
        rfq_id=path.stem,
        lines=[
            Line(
                line=1,
                as_written="entire RFQ",
                quantity=None,
                unit=None,
                ridgeline_part_number=None,
                match_method=None,
                confidence=0.0,
                needs_review=True,
                flags=["stub"],
                note="photo source: needs OCR or a vision model",
            )
        ],
    )


EXTRACTORS: dict[str, Callable[[Path], RFQ]] = {
    ".txt": extract_text,
    ".pdf": extract_pdf,
    ".xlsx": extract_xlsx,
    ".png": stub_image,
    ".jpg": stub_image,
    ".jpeg": stub_image,
}


def _single_line_rfq(stem: str, flag: str, note: str) -> RFQ:
    return RFQ(
        rfq_id=stem,
        lines=[Line(line=1, as_written="entire RFQ", confidence=0.0, needs_review=True,
                    flags=[flag], note=note)],
    )


def process(path: Path) -> RFQ:
    """Extract + match one file. Never raises: failures become a flagged line."""
    extractor = EXTRACTORS[path.suffix.lower()]
    try:
        rfq = extractor(path)
    except Exception as exc:  # keep the batch going
        traceback.print_exc()
        return _single_line_rfq(path.stem, "extraction_failed", f"{type(exc).__name__}: {exc}")

    if extractor is stub_image:
        return rfq
    if not rfq.lines:  # outputs must have at least one line
        return rfq.model_copy(update={"lines": _single_line_rfq(
            path.stem, "no_items_found", "Extractor found no item lines").lines})

    try:
        return match_rfq(rfq)
    except Exception as exc:
        traceback.print_exc()
        failed = [
            l.model_copy(update={"needs_review": True, "flags": l.flags + ["matching_failed"],
                                 "note": f"{type(exc).__name__}: {exc}"})
            for l in rfq.lines
        ]
        return rfq.model_copy(update={"lines": failed})


def write_output(rfq: RFQ, out_dir: Path) -> Path:
    # Round-trip through validation: model_copy(update=...) skips validators.
    validated = RFQ.model_validate(rfq.model_dump())
    out = out_dir / f"{validated.rfq_id}.json"
    out.write_text(
        json.dumps(validated.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rfqs", type=Path, default=ROOT / "rfqs")
    ap.add_argument("--out", type=Path, default=ROOT / "outputs")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    rows: list[tuple[str, int, int, int]] = []
    for path in sorted(args.rfqs.iterdir()):
        if not path.is_file() or path.suffix.lower() not in EXTRACTORS:
            if path.is_file():
                print(f"skip {path.name}: unsupported extension")
            continue
        rfq = process(path)
        write_output(rfq, args.out)
        review = sum(l.needs_review for l in rfq.lines)
        rows.append((rfq.rfq_id, len(rfq.lines), len(rfq.lines) - review, review))

    w = max([len("rfq"), *(len(r[0]) for r in rows)])
    print(f"\n{'rfq':<{w}}  {'lines':>5}  {'auto-approved':>13}  {'needs_review':>12}")
    print(f"{'-' * w}  {'-' * 5}  {'-' * 13}  {'-' * 12}")
    for name, n, ok, rev in rows:
        print(f"{name:<{w}}  {n:>5}  {ok:>13}  {rev:>12}")
    tot = [sum(r[i] for r in rows) for i in (1, 2, 3)]
    print(f"{'-' * w}  {'-' * 5}  {'-' * 13}  {'-' * 12}")
    print(f"{'total':<{w}}  {tot[0]:>5}  {tot[1]:>13}  {tot[2]:>12}")
    print(f"\nWrote {len(rows)} files to {args.out}")


if __name__ == "__main__":
    main()
