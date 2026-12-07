"""Integer money parsing for invoice text. No floats anywhere.

USDC has 6 decimals. Invoices print 2 decimals ("1,234.56"), so one printed
cent is 10_000 raw units. Every parser here returns ``None`` rather than a
guess when the text is not exactly in the expected shape.
"""

from __future__ import annotations

import re

from policy.clauses import USDC_SCALE

RAW_PER_CENT = USDC_SCALE // 100  # 10_000

_DIGITS = re.compile(r"^(\d{1,3}(?:,\d{3})*|\d+)\.(\d{2})$")


def parse_decimal_usdc(text: str) -> int | None:
    """'1,234.56' -> 1_234_560_000. Exactly two decimals; commas only as thousands separators."""
    m = _DIGITS.match(text.strip())
    if not m:
        return None
    whole = int(m.group(1).replace(",", ""))
    return whole * USDC_SCALE + int(m.group(2)) * RAW_PER_CENT


_UNITS = {
    w: i
    for i, w in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen "
        "fourteen fifteen sixteen seventeen eighteen nineteen".split()
    )
}
_TENS = {w: 10 * i for i, w in enumerate("_ _ twenty thirty forty fifty sixty seventy eighty ninety".split()) if w != "_"}
_SCALES = {"thousand": 1_000, "million": 1_000_000}

_WORDS_AMOUNT = re.compile(r"^(?P<words>[A-Za-z][A-Za-z \-]*?)\s+AND\s+(?P<cents>\d{2})/100$", re.IGNORECASE)


def words_to_int(words: str) -> int | None:
    """'FIVE THOUSAND FIVE HUNDRED THIRTY-THREE' -> 5533. None on any unknown token."""
    tokens = [t for t in re.split(r"[\s\-]+", words.strip().lower()) if t]
    if not tokens:
        return None
    total, current, seen_any = 0, 0, False
    for tok in tokens:
        if tok in _UNITS:
            current += _UNITS[tok]
        elif tok in _TENS:
            current += _TENS[tok]
        elif tok == "hundred":
            if current == 0:
                return None
            current *= 100
        elif tok in _SCALES:
            if current == 0:
                return None
            total += current * _SCALES[tok]
            current = 0
        else:
            return None
        seen_any = True
    return total + current if seen_any else None


def parse_words_usdc(text: str) -> int | None:
    """'TEN THOUSAND AND 00/100' -> 10_000_000_000 raw."""
    m = _WORDS_AMOUNT.match(text.strip())
    if not m:
        return None
    whole = words_to_int(m.group("words"))
    if whole is None:
        return None
    return whole * USDC_SCALE + int(m.group("cents")) * RAW_PER_CENT
