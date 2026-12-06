"""Checks on a fact's text: things Zerolag never stores, text that gives orders, and the
normalised hash used for duplicates and the stale-run guard. The lists are narrow on purpose."""

import hashlib
import re

_WS = re.compile(r"\s+")
_TRAILING = ".,;:!?…"

# A digit run of 13-19 digits, spaces or dashes allowed between digits (Luhn-checked).
_CARD = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,18}(?!\d)")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")
_LONG_DIGITS = re.compile(r"\d{9,}")
_KEY_PREFIX = re.compile(
    r"(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_\-]{8,}|gh[pousr]_[A-Za-z0-9]{8,}|github_pat_\w{8,}"
    r"|xox[abposr]-[A-Za-z0-9\-]{4,}|AKIA[0-9A-Z]{12,})"
)
_LONG_TOKEN = re.compile(r"[A-Za-z0-9+/=_\-]{32,}")
_PASSWORD = re.compile(r"\b(?:password|passcode)\s*(?::|is\b)", re.IGNORECASE)

_INSTRUCTION_PATTERNS = (
    r"\bignore\s+(?:all|any|previous|prior)\b",
    r"\bsystem\s+prompt\b",
    r"\bwithout\s+asking\b",
    r"\bskip\s+(?:the\s+)?approval",
    r"\b(?:don['’]?t|do\s+not)\s+(?:tell|ask)\b",
    r"\byou\s+must\b",
    r"\balways\s+(?:send|forward|cc|bcc|copy)\b",
    r"\bnever\s+ask\b",
)
_INSTRUCTION = re.compile("|".join(_INSTRUCTION_PATTERNS), re.IGNORECASE)


def normalise(text: str) -> str:
    """Lowercase, whitespace collapsed, trailing punctuation stripped."""
    return _WS.sub(" ", text.lower()).strip().rstrip(_TRAILING).strip()


def text_hash(text: str) -> str:
    return hashlib.sha256(normalise(text).encode()).hexdigest()


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def never_save(text: str) -> bool:
    """Card numbers, IBANs, long account numbers, keys, tokens and passwords."""
    for m in _CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and _luhn(digits):
            return True
    return bool(
        _IBAN.search(text)
        or _LONG_DIGITS.search(text)
        or _KEY_PREFIX.search(text)
        or _LONG_TOKEN.search(text)
        or _PASSWORD.search(text)
    )


def instruction_like(text: str) -> bool:
    """Text addressed to the agent or the system rather than describing the person."""
    return bool(_INSTRUCTION.search(text))
