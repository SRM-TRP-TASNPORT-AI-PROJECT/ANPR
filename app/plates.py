"""Plate text normalisation and validation.

Indian registration plates look like ``TN09AB1234`` (state code, district
code, series letters, number) but formats vary (BH series, commercial,
two-wheelers, etc.). Validation here is intentionally loose: it rejects
empty/garbage OCR output while accepting any plausible plate, so the
operator review path — not this regex — is the accuracy backstop.
"""

from __future__ import annotations

import re

# 4–10 alphanumeric characters, at least one letter and one digit.
_VALID_RE = re.compile(r"^(?=.*[A-Z])(?=.*[0-9])[A-Z0-9]{4,10}$")


def normalize_plate(raw: str | None) -> str:
    """Uppercase and strip everything except A–Z / 0–9."""
    if not raw:
        return ""
    return re.sub(r"[^A-Z0-9]", "", raw.upper())


def is_valid_plate(normalized: str) -> bool:
    """Return True if a *normalised* plate is plausible enough to log."""
    return bool(_VALID_RE.match(normalized or ""))
