"""Indian registration-plate parsing, validation and OCR-error correction.

Supported formats
-----------------
* Standard:  ``SS DD XXX NNNN`` -> ``^[A-Z]{2}[0-9]{1,2}[A-Z]{1,3}[0-9]{4}$``
  (state code, district 1-2 digits, series 1-3 letters, 4-digit number)
* BH series: ``YY BH NNNN X(X)`` -> ``^[0-9]{2}BH[0-9]{4}[A-Z]{1,2}$``

OCR engines confuse look-alike glyphs.  Because each position of an Indian
plate is known to be either a letter or a digit, an ambiguous glyph can be
repaired by position (``0`` in a letter slot becomes ``O``; ``O`` in a digit
slot becomes ``0``).  The parser tries every legal layout for the observed
length, repairs each, and keeps the cheapest one that lands on a real state
code.  Extra characters before/after the plate (``IND`` strip, stray marks)
are dropped by searching sub-windows of the text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

STANDARD_RE = re.compile(r"^[A-Z]{2}[0-9]{1,2}[A-Z]{1,3}[0-9]{4}$")
BH_RE = re.compile(r"^[0-9]{2}BH[0-9]{4}[A-Z]{1,2}$")

# State / UT RTO prefixes (includes legacy OR/DD/DN/UA/CG variants seen on road).
STATE_CODES = frozenset(
    "AN AP AR AS BR CG CH DD DL DN GA GJ HP HR JH JK KA KL LA LD MH ML MN MP MZ "
    "NL OD OR PB PY RJ SK TN TG TS UK UP UA WB".split()
)

# glyph wrongly read as a digit -> the letter it most likely is
DIGIT_TO_LETTER = {"0": "O", "1": "I", "2": "Z", "5": "S", "6": "G", "8": "B", "4": "A", "7": "T"}
# glyph wrongly read as a letter -> the digit it most likely is
LETTER_TO_DIGIT = {
    "O": "0", "Q": "0", "D": "0", "I": "1", "L": "1", "J": "1", "Z": "2",
    "S": "5", "G": "6", "B": "8", "A": "4", "T": "7",
}

_DROP_COST = 1.25  # per character discarded; must exceed one repair (cost 1.0)
_BAD_STATE_COST = 2.0  # layout fits but state code is not a real RTO prefix


@dataclass(frozen=True)
class PlateParse:
    """Result of :func:`parse_plate`."""

    plate: str  # corrected plate ("" when invalid)
    valid: bool
    fmt: str  # "standard" | "bh" | ""
    corrections: int  # glyphs repaired by position
    dropped: int  # characters discarded from the raw text
    cost: float  # lower is better
    state_ok: bool = False

    @property
    def confidence_factor(self) -> float:
        """Multiplier (<=1) applied to OCR confidence for repaired reads."""
        return max(0.5, 0.96**self.corrections * 0.97**self.dropped)


INVALID = PlateParse("", False, "", 0, 0, float("inf"))


def normalize_text(raw: str | None) -> str:
    """Uppercase and keep only A-Z / 0-9."""
    if not raw:
        return ""
    return re.sub(r"[^A-Z0-9]", "", raw.upper())


def _fix(char: str, want_letter: bool) -> tuple[str, bool]:
    """Coerce ``char`` to the wanted class. Returns (char, was_changed)."""
    if want_letter:
        if char.isalpha():
            return char, False
        repl = DIGIT_TO_LETTER.get(char)
        return (repl, True) if repl else (char, False)
    if char.isdigit():
        return char, False
    repl = LETTER_TO_DIGIT.get(char)
    return (repl, True) if repl else (char, False)


def _try_layout(text: str, layout: str) -> tuple[str, int] | None:
    """Repair ``text`` to ``layout`` (string of 'L'/'D'). None if impossible."""
    if len(text) != len(layout):
        return None
    out: list[str] = []
    fixes = 0
    for ch, slot in zip(text, layout):
        fixed, changed = _fix(ch, slot == "L")
        if (slot == "L" and not fixed.isalpha()) or (slot == "D" and not fixed.isdigit()):
            return None
        out.append(fixed)
        fixes += int(changed)
    return "".join(out), fixes


def _layout_prior(district: int, series: int) -> float:
    """Small cost for rarer layouts so ambiguous reads resolve sensibly.

    3-letter series with a 1-digit district is the Delhi style (DL1CAB1234);
    a 3-letter series with a 2-digit district is very rare.
    """
    if series == 3:
        return 0.3 if district == 1 else 0.8
    return 0.0


def _standard_layouts(length: int) -> list[tuple[str, float]]:
    layouts = []
    for district in (1, 2):
        for series in (1, 2, 3):
            if 2 + district + series + 4 == length:
                layout = "L" * 2 + "D" * district + "L" * series + "D" * 4
                layouts.append((layout, _layout_prior(district, series)))
    return layouts


def _bh_layouts(length: int) -> list[tuple[str, float]]:
    return [("DD" + "LL" + "DDDD" + "L" * s, 0.0) for s in (1, 2) if 8 + s == length]


def _parse_window(text: str) -> PlateParse:
    best = INVALID
    candidates = [(l, "standard", p) for l, p in _standard_layouts(len(text))]
    candidates += [(l, "bh", p) for l, p in _bh_layouts(len(text))]
    for layout, fmt, prior in candidates:
        fixed = _try_layout(text, layout)
        if fixed is None:
            continue
        plate, fixes = fixed
        if fmt == "bh":
            # "BH" literal must match exactly (after repair of B/H lookalikes)
            if plate[2:4] != "BH":
                continue
            state_ok = True
        else:
            state_ok = plate[:2] in STATE_CODES
            district = plate[2 : 2 + layout.count("D") - 4]
            if int(district) == 0:  # RTO district numbers start at 1
                continue
        cost = float(fixes) + prior + (0.0 if state_ok else _BAD_STATE_COST)
        if cost < best.cost:
            best = PlateParse(plate, True, fmt, fixes, 0, cost, state_ok)
    return best


def parse_plate(raw: str | None, *, require_state: bool = True) -> PlateParse:
    """Parse raw OCR text into a validated, position-corrected Indian plate.

    Args:
        raw: OCR text, any case, may contain spaces/punctuation/extra glyphs.
        require_state: reject layouts whose first two letters are not a known
            RTO state code (strongly recommended; cuts false positives).
    """
    text = normalize_text(raw)
    if len(text) < 8:
        return INVALID
    best = INVALID
    n = len(text)
    for length in range(8, min(11, n) + 1):
        for start in range(0, n - length + 1):
            window = text[start : start + length]
            parsed = _parse_window(window)
            if not parsed.valid:
                continue
            dropped = n - length
            cost = parsed.cost + _DROP_COST * dropped
            if cost < best.cost:
                best = PlateParse(
                    parsed.plate, True, parsed.fmt, parsed.corrections, dropped, cost, parsed.state_ok
                )
    if not best.valid:
        return INVALID
    if require_state and not best.state_ok:
        return INVALID
    return best


def is_valid_indian_plate(plate: str) -> bool:
    """Strict regex check on an already-clean plate string."""
    return bool(STANDARD_RE.match(plate) or BH_RE.match(plate))


def format_plate(plate: str) -> str:
    """Human readable spacing, e.g. ``TN09AB1234`` -> ``TN 09 AB 1234``."""
    m = re.match(r"^([A-Z]{2})([0-9]{1,2})([A-Z]{1,3})([0-9]{4})$", plate)
    if m:
        return " ".join(m.groups())
    m = re.match(r"^([0-9]{2})(BH)([0-9]{4})([A-Z]{1,2})$", plate)
    if m:
        return " ".join(m.groups())
    return plate
