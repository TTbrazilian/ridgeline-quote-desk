"""Extract RFQ lines from plain-text emails and forwarded chains.

Only parsing happens here: quantity/unit/customer. Part matching is the matcher's job.
"""
from __future__ import annotations

import re
from pathlib import Path

from .data import load
from .schema import RFQ, Line

# ---------------------------------------------------------------- units

UNIT_WORDS: dict[str, str] = {
    "ea": "EA", "each": "EA", "pc": "EA", "pcs": "EA", "piece": "EA", "pieces": "EA",
    "pail": "EA", "pails": "EA",
    "box": "BX", "boxes": "BX", "bx": "BX",
    "case": "CS", "cases": "CS", "cs": "CS",
    "pack": "PK", "packs": "PK", "pk": "PK", "pkg": "PK",
    "pair": "PR", "pairs": "PR", "pr": "PR",
}
_U = r"(?P<unit>" + "|".join(sorted(map(re.escape, UNIT_WORDS), key=len, reverse=True)) + r")\b"
_N = r"(?P<qty>\d{1,5})"

# Ordered most- to least-specific. Each runs on the line with bullets and
# trailing parentheticals removed. Leading bare numbers are capped at 3 digits
# so "6205 bearings" is not read as quantity 6205.
QTY_PATTERNS: list[re.Pattern[str]] = [
    re.compile(rf"\bqty\.?\s*:?\s*{_N}\b(?:\s+{_U})?", re.I),                  # "... qty 24"
    re.compile(rf"(?:^|[\s,\-–]){_N}\s+{_U}\s*$", re.I),                         # "X, 2 boxes" / "- 3 cases" / "X 12 EA"
    re.compile(rf"\s[x×]\s*{_N}(?:\s+{_U})?\s*$", re.I),                         # "X x 3", "X x4"
    re.compile(rf"^{_N}\s+{_U}(?=\s+\S)", re.I),                                     # "20 ea X"
    re.compile(rf"\s[-–]\s*{_N}\s*$"),                                           # "X - 300"
    re.compile(r"^(?P<qty>\d{1,3})\s+(?=[A-Za-z])"),                             # "10 X"
]

# ---------------------------------------------------------------- line classes

BULLET = re.compile(r"^\s*(?:[-*•·▪◦]|\d{1,3}[.)]|\(\d{1,3}\)|[a-z][.)])\s+")
HEADER = re.compile(r"^(?:from|to|cc|bcc|sent|date|subject|reply-to)\s*:", re.I)
FORWARD = re.compile(
    r"^\s*-{2,}\s*(?:forwarded|original)\s+message\s*-{2,}\s*$|^\s*begin forwarded message", re.I
)
GREETING = re.compile(r"^(?:hi|hello|hey|dear|good (?:morning|afternoon))\b[^.?!]{0,30},?\s*$", re.I)
SIGNOFF = re.compile(
    r"^(?:thanks|thank you|thx|regards|best|best regards|kind regards|cheers|sincerely)\b[ ,.!]*$", re.I
)
MOBILE_SIG = re.compile(r"^(?:sent from my|get outlook for)\b", re.I)
PART_TOKEN = re.compile(r"\b(?:RL\d{6}|[A-Z]{2,4}-[A-Z0-9-]{3,}|[A-Z]?\d{3,}[A-Z0-9-]*)\b")
CONTACT = re.compile(r"@|https?://|www\.|\b[A-Z]{2}\s+\d{5}(?:-\d{4})?\b")  # email, URL, "MO 65803"
PAREN_TAIL = re.compile(r"\s*\([^)]*\)\s*$")


def normalize_unit(raw: object) -> str | None:
    """Map a unit cell/word ("EA", "pail", "Boxes") to EA/BX/CS/PK/PR, else None."""
    if raw is None:
        return None
    return UNIT_WORDS.get(str(raw).strip().lower().rstrip("."))


def parse_qty_unit(text: str) -> tuple[int | None, str | None]:
    """Return (quantity, unit) from an item line; (None, unit-or-None) if no quantity."""
    core = PAREN_TAIL.sub("", BULLET.sub("", text)).strip()
    for pat in QTY_PATTERNS:
        m = pat.search(core)
        if m:
            u = m.groupdict().get("unit")
            return int(m["qty"]), UNIT_WORDS[u.lower()] if u else None
    # No quantity, but a unit word may still be stated ("a few boxes").
    m = re.search(rf"\b{_U}", core, re.I)
    return None, UNIT_WORDS[m["unit"].lower()] if m else None


def _strong_item(raw: str) -> bool:
    if BULLET.match(raw):
        return True
    return parse_qty_unit(raw)[0] is not None and len(raw.split()) <= 15


def _weak_item(raw: str) -> bool:
    """A short list-ish line sitting next to items ("o-rings 214 buna")."""
    s = raw.strip()
    return (
        len(s.split()) <= 8
        and not s.endswith((":", "?", "."))
        and not GREETING.match(s)
        and not CONTACT.search(s)
        and (
            bool(PART_TOKEN.search(s))
            or any(c.isdigit() for c in s)
            or parse_qty_unit(s)[1] is not None  # "nitrile gloves L - a few boxes"
            or len(s.split()) <= 4
        )
    )


# ---------------------------------------------------------------- body cleanup

def _body_lines(text: str, email: bool = True) -> list[str]:
    """Drop header blocks, forward markers, greetings and signatures.

    Blank lines are kept as "" so list blocks can be detected. With email=False
    (e.g. PDF text) there is no leading header block to skip.
    """
    out: list[str] = []
    in_header = email  # an email starts with a header block
    in_signature = False
    for raw in text.splitlines():
        s = raw.strip()
        if FORWARD.match(s):
            in_header, in_signature = True, False  # a new message starts
            continue
        if in_header:
            if not s:
                in_header = False
            continue  # header lines (and header continuation lines) are dropped
        if HEADER.match(s) and (not out or out[-1] == ""):
            in_header = True  # a quoted header block without a forward marker
            continue
        if in_signature:
            continue  # until the next forward marker (handled above)
        if MOBILE_SIG.match(s):
            in_signature = True
            continue
        if SIGNOFF.match(s):
            out.append(s)  # keep the sign-off itself as a non-item row
            in_signature = True
            continue
        if GREETING.match(s):
            continue
        out.append(s)
    return out


def _blocks(lines: list[str]) -> list[list[str]]:
    blocks, cur = [], []
    for s in lines:
        if s:
            cur.append(s)
        elif cur:
            blocks.append(cur)
            cur = []
    if cur:
        blocks.append(cur)
    return blocks


# ---------------------------------------------------------------- customer

def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def detect_customer(text: str) -> tuple[str | None, str | None]:
    """Match customers.csv names in the text: literal (case-insensitive) first, then
    a punctuation/space-free match, which also catches email domains
    (granitepeakmining.example -> Granite Peak Mining)."""
    customers = load().customers.values()
    low, compact = text.lower(), _norm(text)
    for c in customers:
        if c.name.lower() in low:
            return c.customer_id, c.name
    for c in customers:
        key = _norm(re.sub(r"\b(?:co|inc|llc|ltd|corp)\.?$", "", c.name, flags=re.I))
        if key and key in compact:
            return c.customer_id, c.name
    return None, None


# ---------------------------------------------------------------- entry point

def parse_text(text: str, rfq_id: str, email: bool = True) -> RFQ:
    """Parse free text into an RFQ. Shared by extract_text and the PDF fallback."""
    customer_id, customer_name = detect_customer(text)

    lines: list[Line] = []
    non_items: list[str] = []
    for block in _blocks(_body_lines(text, email=email)):
        strong = [_strong_item(s) for s in block]
        is_list = sum(strong) >= 2
        for s, is_strong in zip(block, strong):
            if not (is_strong or (is_list and _weak_item(s))):
                non_items.append(s)
                continue
            qty, unit = parse_qty_unit(s)
            lines.append(
                Line(
                    line=len(lines) + 1,
                    as_written=BULLET.sub("", s).strip(),
                    quantity=qty,
                    unit=unit,
                    flags=[] if qty is not None else ["unparsed_quantity"],
                    needs_review=qty is None,
                )
            )

    return RFQ(
        rfq_id=rfq_id,
        customer_id=customer_id,
        customer_name=customer_name,
        lines=lines,
        non_item_rows=non_items,
    )


def extract_text(path: str | Path) -> RFQ:
    path = Path(path)
    return parse_text(path.read_text(encoding="utf-8-sig"), path.stem)


if __name__ == "__main__":
    import sys

    for p in sys.argv[1:]:
        print(extract_text(p).model_dump_json(indent=2))
