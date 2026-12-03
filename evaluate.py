"""Score pipeline outputs against the answer key.

This is the ONLY file allowed to read answer_key/. The pipeline (quote_desk/,
run_pipeline.py) never imports it. Run run_pipeline.py first.

Usage: python evaluate.py [--outputs DIR] [--answer-key DIR] [--results FILE]
"""
from __future__ import annotations

import argparse
import csv
import json
from collections.abc import Iterable
from pathlib import Path

from rapidfuzz import fuzz

from quote_desk import config

ROOT = Path(__file__).resolve().parent
EVAL_RFQS = ("rfq_01_email", "rfq_02_clearwater", "rfq_03_tricounty")
SWEEP = (0.5, 0.6, 0.7, 0.8, 0.85, 0.9, 0.95)
MIN_ALIGN_SIMILARITY = 60  # as_written similarity needed to accept an alignment


# ---------------------------------------------------------------- loading

def _norm_part(v: object) -> str | None:
    s = "" if v is None else str(v).strip().upper()
    return s or None


def _norm_unit(v: object) -> str | None:
    s = "" if v is None else str(v).strip().upper()
    return s or None


def _norm_qty(v: object) -> float | None:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _flags(v: object) -> list[str]:
    if v is None:
        return []
    if isinstance(v, str):
        return [f.strip() for f in v.replace(",", ";").split(";") if f.strip()]
    return [str(f) for f in v]


def _expected_line(raw: dict, i: int) -> dict:
    """Normalize one answer-key line; tolerant to field naming."""
    part = raw.get("expected_part_number", raw.get("ridgeline_part_number"))
    line = raw.get("line")
    return {
        "line": int(line) if str(line or "").strip().isdigit() else i + 1,
        "as_written": str(raw.get("as_written") or ""),
        "quantity": _norm_qty(raw.get("quantity")),
        "unit": _norm_unit(raw.get("unit")),
        "part": _norm_part(part),
        "flags": _flags(raw.get("flags")),
    }


def load_answer_key(key_dir: Path) -> dict[str, list[dict]]:
    """Accept per-RFQ JSON files (<stem>.json), one JSON with many RFQs, or CSV rows."""
    found: dict[str, list[dict]] = {}

    def add(rfq_id: str, lines: Iterable[dict]) -> None:
        found[rfq_id] = [_expected_line(l, i) for i, l in enumerate(lines)]

    for path in sorted(key_dir.rglob("*")):
        if path.suffix.lower() == ".json":
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            items = data if isinstance(data, list) else [data]
            if isinstance(data, dict) and "lines" not in data:  # {"rfq_01_email": {...}, ...}
                items = [dict(v, rfq_id=v.get("rfq_id", k)) if isinstance(v, dict) else
                         {"rfq_id": k, "lines": v} for k, v in data.items()]
            for item in items:
                if isinstance(item, dict) and "lines" in item:
                    add(str(item.get("rfq_id") or path.stem), item["lines"])
        elif path.suffix.lower() == ".csv":
            with open(path, newline="", encoding="utf-8-sig") as f:
                rows = list(csv.DictReader(f))
            by_rfq: dict[str, list[dict]] = {}
            for r in rows:
                by_rfq.setdefault(r.get("rfq_id") or path.stem, []).append(r)
            for rfq_id, lines in by_rfq.items():
                add(rfq_id, lines)
    return found


def load_prediction(out_dir: Path, stem: str) -> list[dict]:
    data = json.loads((out_dir / f"{stem}.json").read_text(encoding="utf-8"))
    return [
        {
            "line": l["line"],
            "as_written": l.get("as_written") or "",
            "quantity": _norm_qty(l.get("quantity")),
            "unit": _norm_unit(l.get("unit")),
            "part": _norm_part(l.get("ridgeline_part_number")),
            "confidence": float(l.get("confidence") or 0.0),
            "flags": list(l.get("flags") or []),
            "needs_review": bool(l.get("needs_review")),
        }
        for l in data["lines"]
    ]


# ---------------------------------------------------------------- alignment

def align(expected: list[dict], predicted: list[dict]) -> list[tuple[dict, dict | None]]:
    """Pair each expected line with a predicted one: same line number if the text
    agrees, else the most similar unused predicted line by as_written."""
    by_line = {p["line"]: p for p in predicted}
    used: set[int] = set()
    pairs: list[tuple[dict, dict | None]] = []

    def sim(e: dict, p: dict) -> float:
        if not e["as_written"]:
            return 100.0  # nothing to compare: trust the line number
        return fuzz.token_set_ratio(e["as_written"].lower(), p["as_written"].lower())

    pending = []
    for e in expected:
        p = by_line.get(e["line"])
        if p is not None and p["line"] not in used and sim(e, p) >= MIN_ALIGN_SIMILARITY:
            used.add(p["line"])
            pairs.append((e, p))
        else:
            pending.append(e)
    for e in pending:
        best = max((p for p in predicted if p["line"] not in used), key=lambda p: sim(e, p), default=None)
        if best is not None and sim(e, best) >= MIN_ALIGN_SIMILARITY:
            used.add(best["line"])
            pairs.append((e, best))
        else:
            pairs.append((e, None))
    return pairs


# ---------------------------------------------------------------- metrics

def _ratio(num: int, den: int) -> float:
    return round(num / den, 4) if den else 0.0


def _needs_review(p: dict, threshold: float) -> bool:
    return p["confidence"] < threshold or bool(p["flags"])


def score(pairs: list[tuple[dict, dict | None]], predicted: list[dict], threshold: float) -> dict:
    expected_of = {id(p): e for e, p in pairs if p is not None}

    def correct(p: dict) -> bool:
        e = expected_of.get(id(p))
        return e is not None and p["part"] is not None and p["part"] == e["part"]

    n_expected = len(pairs)
    extraction_ok = sum(
        1 for e, p in pairs if p and p["quantity"] == e["quantity"] and p["unit"] == e["unit"]
    )
    with_part = [p for p in predicted if p["part"] is not None]
    n_correct = sum(correct(p) for p in with_part)
    expected_with_part = sum(1 for e, _ in pairs if e["part"] is not None)

    expected_flags = [(f, p) for e, p in pairs for f in e["flags"]]
    flags_hit = sum(1 for f, p in expected_flags if p and f in p["flags"])

    auto = [p for p in predicted if not _needs_review(p, threshold)]
    auto_with_part = [p for p in auto if p["part"] is not None]

    return {
        "expected_lines": n_expected,
        "predicted_lines": len(predicted),
        "aligned_lines": sum(1 for _, p in pairs if p),
        "expected_with_part": expected_with_part,
        "predicted_with_part": len(with_part),
        "correct_parts": n_correct,
        "extraction_accuracy": _ratio(extraction_ok, n_expected),
        "match_precision": _ratio(n_correct, len(with_part)),
        "match_recall": _ratio(n_correct, expected_with_part),
        "flag_accuracy": _ratio(flags_hit, len(expected_flags)),
        "expected_flags": len(expected_flags),
        "auto_approved": len(auto),
        "auto_approved_precision": _ratio(sum(correct(p) for p in auto_with_part), len(auto_with_part)),
        "auto_approved_errors": sum(1 for p in auto_with_part if not correct(p)),
        "review_rate": _ratio(len(predicted) - len(auto), len(predicted)),
    }


def mismatches(pairs: list[tuple[dict, dict | None]]) -> list[str]:
    out = []
    for e, p in pairs:
        if p is None:
            out.append(f"  line {e['line']}: not extracted ({e['as_written'][:50]!r})")
            continue
        probs = []
        if (p["quantity"], p["unit"]) != (e["quantity"], e["unit"]):
            probs.append(f"qty/unit {p['quantity']}/{p['unit']} vs {e['quantity']}/{e['unit']}")
        if p["part"] != e["part"]:
            probs.append(f"part {p['part']} vs {e['part']}")
        missing = [f for f in e["flags"] if f not in p["flags"]]
        if missing:
            probs.append(f"missing flags {missing}")
        if probs:
            review = "review" if p["needs_review"] else "AUTO"
            out.append(f"  line {e['line']} [{review}] {p['as_written'][:40]!r}: " + "; ".join(probs))
    return out


# ---------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--outputs", type=Path, default=ROOT / "outputs")
    ap.add_argument("--answer-key", type=Path, default=ROOT / "answer_key")
    ap.add_argument("--results", type=Path, default=ROOT / "evaluation" / "results.json")
    args = ap.parse_args()

    key = load_answer_key(args.answer_key)
    all_pairs: list[tuple[dict, dict | None]] = []
    all_pred: list[dict] = []
    per_rfq: dict[str, dict] = {}

    for stem in EVAL_RFQS:
        if stem not in key:
            print(f"WARNING: no answer key for {stem}; skipped")
            continue
        if not (args.outputs / f"{stem}.json").exists():
            print(f"WARNING: no output for {stem}; run run_pipeline.py first")
            continue
        pred = load_prediction(args.outputs, stem)
        pairs = align(key[stem], pred)
        all_pairs += pairs
        all_pred += pred
        per_rfq[stem] = score(pairs, pred, config.THRESHOLD)
        print(f"\n== {stem}")
        for k, v in per_rfq[stem].items():
            print(f"  {k:<24} {v}")
        print("  mismatches:" if mismatches(pairs) else "  mismatches: none")
        for m in mismatches(pairs):
            print("  " + m)

    if not per_rfq:
        raise SystemExit("nothing to evaluate")

    overall = score(all_pairs, all_pred, config.THRESHOLD)

    sweep = []
    for t in SWEEP:
        s = score(all_pairs, all_pred, t)
        sweep.append({"threshold": t, "review_rate": s["review_rate"],
                      "auto_approved": s["auto_approved"],
                      "auto_approved_precision": s["auto_approved_precision"],
                      "auto_approved_errors": s["auto_approved_errors"]})

    print(f"\n== overall (threshold {config.THRESHOLD})")
    for k, v in overall.items():
        print(f"  {k:<24} {v}")

    print("\n== threshold sweep (flagged lines always go to review)")
    print(f"  {'threshold':>9}  {'review_rate':>11}  {'auto':>4}  {'auto_precision':>14}  {'auto_errors':>11}")
    for s in sweep:
        mark = "  <- current" if s["threshold"] == config.THRESHOLD else ""
        print(f"  {s['threshold']:>9}  {s['review_rate']:>11.2%}  {s['auto_approved']:>4}  "
              f"{s['auto_approved_precision']:>14.2%}  {s['auto_approved_errors']:>11}{mark}")

    results = {
        "threshold": config.THRESHOLD,
        "extraction_accuracy": overall["extraction_accuracy"],
        "match_precision": overall["match_precision"],
        "match_recall": overall["match_recall"],
        "additional_metrics": {
            "evaluated_rfqs": list(per_rfq),
            "flag_accuracy": overall["flag_accuracy"],
            "auto_approved_precision": overall["auto_approved_precision"],
            "auto_approved_errors": overall["auto_approved_errors"],
            "review_rate": overall["review_rate"],
            "expected_lines": overall["expected_lines"],
            "predicted_lines": overall["predicted_lines"],
            "aligned_lines": overall["aligned_lines"],
            "expected_with_part": overall["expected_with_part"],
            "predicted_with_part": overall["predicted_with_part"],
            "correct_parts": overall["correct_parts"],
            "threshold_sweep": sweep,
            "per_rfq": per_rfq,
        },
    }
    args.results.parent.mkdir(parents=True, exist_ok=True)
    args.results.write_text(json.dumps(results, indent=2) + "\n", encoding="utf-8")
    print(f"\nWrote {args.results}")


if __name__ == "__main__":
    main()
