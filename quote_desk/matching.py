"""Match extracted RFQ lines to Ridgeline parts.

Order per line: previous-order reference -> Ridgeline part number -> cross-reference
-> "same as above" -> description (rapidfuzz). Prices are never read or emitted.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache

from rapidfuzz import fuzz

from . import config
from .data import Product, load
from .extract_text import BULLET, PAREN_TAIL, QTY_PATTERNS, UNIT_WORDS
from .schema import RFQ, Line

LINE_UNITS = {"EA", "BX", "CS", "PK", "PR"}
PACK_UNITS = {"BX", "CS", "PK"}

RL_NUMBER = re.compile(r"\bRL\d{6}\b", re.I)
PREVIOUS_ORDER = re.compile(
    r"\b(?:last|previous|prior) (?:order|time)\b|\bthe usual\b|\busual\b|\blike before\b|\bsame as before\b",
    re.I,
)
SAME_AS_ABOVE = re.compile(r"^\s*same(?: spec)? as (?:above|line (?P<ref>\d+))\b(?:\s*,?\s*but\s+(?P<size>.+))?", re.I)
INCH_SIZE = re.compile(r"\d+(?:-\d+/\d+|/\d+)?(?:\.\d+)?\s*(?:in\b|\")")


@dataclass
class Match:
    part: str | None = None
    method: str | None = None
    confidence: float = 0.0
    flags: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- normalization

_NUM_UNITS = r"(?:hp|rpm|in|ft|gal|gallon|oz|mil|micron|psi|v|wog|lb)"
_LETTER_SIZES = {"xs": "xs", "s": "s", "m": "m", "l": "l", "xl": "xl", "xxl": "xxl",
                 "small": "s", "medium": "m", "large": "l", "x-large": "xl"}
# Customer wording -> catalog wording (line side only; "4-bolt" flanges stay intact).
LINE_SYNONYMS = [(re.compile(r"\b(?:hex )?bolts?\b"), "hex cap screw")]


def normalize(text: str, is_product: bool = False) -> str:
    """Lowercase and canonicalize sizes/wording so line text and catalog text line up."""
    s = text.lower().replace("\u201d", '"').replace("\u2033", '"')
    s = re.sub(r'(\d)\s*"', r"\1 in", s)  # 2" -> 2 in
    s = re.sub(r"(\d)\s*#(?!\d)", r"\1 lb", s)  # 150# -> 150 lb (not "#40")
    s = re.sub(r"\b(\d+) (\d+/\d+)\b", r"\1-\2", s)  # 1 1/2 -> 1-1/2
    s = re.sub(r"\bgr\.?\s*(\d)\b", r"grade \1", s)  # gr5 -> grade 5
    s = re.sub(r"(\d)-([a-z]{2,})\b", r"\1 \2", s)  # 3-phase -> 3 phase (keeps 6204-2rs)
    # 3 hp -> 3hp, only for a standalone number ("a42 v-belt" is not 42 volts)
    s = re.sub(rf"(?<![a-z\d])[\d./-]*\d\s+{_NUM_UNITS}\b", lambda m: m[0].replace(" ", ""), s)
    if is_product:
        s = re.sub(r"\bsize (xs|s|m|l|xl|xxl)\b", r"size_\1", s)
    else:
        s = re.sub(
            r"(?<![\w-])(x-large|large|medium|small|xxl|xl|xs|s|m|l)\b(?!-)",
            lambda m: "size_" + _LETTER_SIZES[m[1]], s,
        )
        for pat, rep in LINE_SYNONYMS:
            s = pat.sub(rep, s)
    s = re.sub(r"(?<=[a-z])-(?=[a-z])", " ", s)  # food-grade -> food grade, v-belt -> v belt
    s = re.sub(r"[,;()]", " ", s)
    # light plural stemming: bearings -> bearing (not "brass", not "2rs")
    s = re.sub(r"\b([a-z]{3,}[^s\W])s\b", r"\1", s)
    return re.sub(r"\s+", " ", s).strip()


def strip_quantity(text: str) -> str:
    """Remove bullets, trailing parentheticals and the quantity/unit phrase."""
    core = PAREN_TAIL.sub("", BULLET.sub("", text)).strip()
    for pat in QTY_PATTERNS:
        m = pat.search(core)
        if m:
            core = (core[: m.start()] + " " + core[m.end() :]).strip(" ,-–")
            break
    words = [w for w in core.split() if w.lower().strip(".,") not in UNIT_WORDS]
    return " ".join(words)


_MIXED_NUMBER = re.compile(r"^\d+-\d+/\d+")  # 1-1/2: one size, never split


def size_tokens(norm: str) -> set[str]:
    """Tokens carrying a size/spec: anything with a digit, or a letter size.

    Inch marks are dropped so `2"`, "2 in" and "x 2" compare equal.
    """
    out: set[str] = set()
    for tok in norm.split():
        tok = tok.strip(".-")
        if tok.startswith("size_"):
            out.add(tok)
            continue
        if not any(c.isdigit() for c in tok):
            continue
        tok = re.sub(r"(?<=[\d/])in$", "", tok)
        out.add(tok)
        if not _MIXED_NUMBER.match(tok):
            for part in tok.split("-"):  # 6204-2rs -> 6204; as568-214 -> 214; 3/8-16 -> 3/8
                if len(part) >= 3 or "/" in part:
                    out.add(part)
    return out


@lru_cache(maxsize=1)
def _catalog() -> list[tuple[Product, str, set[str]]]:
    """Active (or not-replaced) products with normalized description + size tokens."""
    out = []
    for p in load().products.values():
        if p.status == "discontinued" and p.replaced_by:
            continue  # its replacement is in the catalog; never quote the old one
        n = normalize(p.description, is_product=True)
        out.append((p, n, size_tokens(n)))
    return out


@lru_cache(maxsize=1)
def _xref_index() -> dict[str, tuple]:
    idx: dict[str, tuple] = {}
    for refs in load().cross_refs.values():
        key = re.sub(r"[\s\-]", "", refs[0].competitor_part_number.upper())
        idx[key] = idx.get(key, ()) + refs
    return idx


# ---------------------------------------------------------------- matchers

def _resolve(part: str, m: Match, replaced_confidence: float) -> None:
    """Follow replaced_by for discontinued products."""
    p = load().products[part]
    if p.status == "discontinued" and p.replaced_by and p.replaced_by in load().products:
        m.part = p.replaced_by
        m.flags.append("discontinued_replaced")
        m.notes.append(f"{part} discontinued, replaced by {p.replaced_by}")
        m.confidence = replaced_confidence
    elif p.status == "discontinued":
        m.part = part
        m.flags.append("discontinued")
        m.notes.append(f"{part} is discontinued with no replacement")
    else:
        m.part = part


def match_ridgeline(text: str) -> Match | None:
    products = load().products
    for num in RL_NUMBER.findall(text):
        num = num.upper()
        if num in products:
            m = Match(method="ridgeline_part_number", confidence=0.99)
            _resolve(num, m, 0.85)
            return m
    return None


def match_cross_reference(text: str) -> Match | None:
    idx = _xref_index()
    toks = [t.strip(".,;:()") for t in text.split()]
    candidates = toks + [a + b for a, b in zip(toks, toks[1:])]  # "NF 220420"
    for tok in candidates:
        refs = idx.get(re.sub(r"[\s\-]", "", tok.upper()))
        if not refs:
            continue
        cpn = refs[0].competitor_part_number
        targets = sorted({r.ridgeline_part_number for r in refs})
        if len(targets) > 1:
            return Match(
                method="cross_reference", confidence=0.0, flags=["ambiguous_match"],
                notes=[f"{cpn} cross-references to several parts ({', '.join(targets)}); confirm which"],
            )
        ref = refs[0]
        if ref.ridgeline_part_number not in load().products:
            return Match(flags=["needs_human_review"],
                         notes=[f"{cpn} cross-references to unknown part {ref.ridgeline_part_number}"])
        m = Match(method="cross_reference", confidence=0.95)
        m.notes.append(f"{ref.competitor} {cpn} -> {ref.ridgeline_part_number}")
        _resolve(ref.ridgeline_part_number, m, 0.85)
        if ref.notes:
            m.flags.append("cross_reference_caveat")
            m.notes.append(f"cross-reference note: {ref.notes}")
        return m
    return None


def rank_descriptions(text: str, unit: str | None = None) -> list[tuple[float, Product]]:
    """Score every catalog product against the line text, best first.

    Scores are not capped here so ranking and the ambiguity gap see the full
    effect of size tokens; confidence caps at 1.0 later.
    """
    q = normalize(strip_quantity(text))
    q_sizes = size_tokens(q)
    scored = []
    for p, n, p_sizes in _catalog():
        score = fuzz.token_set_ratio(q, n)
        score += config.SIZE_TOKEN_BONUS * len(q_sizes & p_sizes)
        score -= config.SIZE_TOKEN_PENALTY * len(q_sizes - p_sizes)
        if unit and unit == p.unit:
            score += config.UNIT_MATCH_BONUS
        scored.append((score, p))
    scored.sort(key=lambda x: -x[0])
    return scored


def match_description(text: str, unit: str | None = None) -> Match:
    ranked = rank_descriptions(text, unit)
    (s1, p1), (s2, p2) = ranked[0], ranked[1]
    if s1 < config.MIN_DESCRIPTION_SCORE:
        return Match(
            flags=["not_carried"],
            notes=[f"No catalog item resembles this (best score {s1:.0f}: {p1.part_number})"],
        )
    m = Match(part=p1.part_number, method="description", confidence=min(s1, 100) / 100)
    if s1 - s2 < config.AMBIGUITY_GAP:
        m.confidence = max(0.0, m.confidence - config.AMBIGUITY_PENALTY)
        m.flags.append("ambiguous_match")
        m.notes.append(f"Close alternative {p2.part_number}: {p2.description}")
    return m


def match_same_as_above(line: Line, prev: list[Line]) -> Match | None:
    sm = SAME_AS_ABOVE.match(line.as_written) or (line.note and SAME_AS_ABOVE.match(line.note))
    if not sm:
        return None
    # "same spec as line 2" in a notes column points at an explicit line.
    ref_m = (line.note and re.search(r"\bline (\d+)\b", line.note, re.I)) or None
    ref_no = int(sm["ref"] or (ref_m[1] if ref_m else 0) or 0)
    base = next((l for l in prev if l.line == ref_no), None) if ref_no else (prev[-1] if prev else None)
    if base is None or base.ridgeline_part_number is None:
        return Match(flags=["needs_human_review"],
                     notes=["Refers to another line that has no matched product"])

    base_desc = load().products[base.ridgeline_part_number].description
    size_text = sm["size"] or SAME_AS_ABOVE.sub("", line.as_written)
    new = INCH_SIZE.search(size_text) or re.search(r'\d[\w/.-]*"?', size_text)
    if not new:
        return Match(flags=["needs_human_review"],
                     notes=[f"Same as line {base.line} but the change could not be read"])
    new_size = re.sub(r'\s*"$', " in", new[0].strip())
    old = INCH_SIZE.search(base_desc) if INCH_SIZE.search(new[0]) else re.search(r"\d[\w/.-]*", base_desc)
    if not old:
        return Match(flags=["needs_human_review"],
                     notes=[f"Could not find a size to swap in {base.ridgeline_part_number}"])
    swapped = base_desc[: old.start()] + new_size + base_desc[old.end() :]

    m = match_description(swapped, line.unit)
    m.method = "description" if m.part else None
    m.confidence = min(m.confidence, config.SAME_AS_ABOVE_CAP)
    m.notes.insert(0, f"Same as line {base.line} ({base.ridgeline_part_number}) with size {new_size}: "
                      f"matched on \"{swapped}\"")
    return m


def match_line(line: Line, prev: list[Line]) -> Match:
    text = line.as_written
    if PREVIOUS_ORDER.search(text):
        return Match(flags=["needs_human_review"], notes=["Refers to a previous order not available"])
    for fn in (match_ridgeline, match_cross_reference):
        m = fn(text)
        if m:
            return m
    m = match_same_as_above(line, prev)
    if m:
        return m
    m = match_description(text, line.unit)
    if m.part is None and re.search(r"\b[A-Z]{2,4}-\d{3,}", text):
        m.notes.append("Competitor part number not in cross-reference")
    return m


# ---------------------------------------------------------------- apply

def _apply_unit(line: Line, m: Match) -> str | None:
    if m.part is None:
        return line.unit
    pu = load().products[m.part].unit
    if line.unit is None:
        if pu not in LINE_UNITS:
            m.flags.append("unit_unmapped")
            m.notes.append(f"Catalog unit {pu} is outside EA/BX/CS/PK/PR")
            return None
        if pu in PACK_UNITS:
            m.flags.append("unit_from_catalog")
            m.notes.append(f"No unit written; catalog sells per {pu}, confirm quantity is in {pu}")
        return pu
    if line.unit != pu:
        m.flags.append("unit_mismatch")
        m.notes.append(f"Requested {line.unit}, catalog sells per {pu}")
    return line.unit


def match_rfq(rfq: RFQ) -> RFQ:
    out: list[Line] = []
    for line in rfq.lines:
        m = match_line(line, out)
        unit = _apply_unit(line, m)
        flags = list(dict.fromkeys(line.flags + m.flags))  # keep order, drop dups
        conf = round(m.confidence if m.part else 0.0, 2)
        notes = ([line.note] if line.note else []) + m.notes
        out.append(
            line.model_copy(
                update={
                    "ridgeline_part_number": m.part,
                    "match_method": m.method if m.part else None,
                    "confidence": conf,
                    "unit": unit,
                    "flags": flags,
                    "needs_review": conf < config.THRESHOLD or bool(flags),
                    "note": "; ".join(notes) or None,
                }
            )
        )
    return rfq.model_copy(update={"lines": out})
