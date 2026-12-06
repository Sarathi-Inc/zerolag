"""Checks on a fact's text: things Zerolag never stores, text that gives orders, and the
normalised hash used for duplicates and the stale-run guard. The lists are narrow on purpose."""

import hashlib
import re

_WS = re.compile(r"\s+")
_TRAILING = ".,;:!?…"

# A digit run, spaces or dashes allowed between digits (its windows are Luhn-checked).
_DIGIT_RUN = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,}(?!\d)")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")
# An IBAN written in groups or lower case: confirmed with the IBAN mod-97 check.
_IBAN_SPACED = re.compile(r"\b[A-Za-z]{2}\d{2}(?:[ -]?[A-Za-z0-9]){11,40}")
_LONG_DIGITS = re.compile(r"\d{9,}")
_KEY_PREFIX = re.compile(
    r"(?<![A-Za-z0-9])(?:sk-[A-Za-z0-9_\-]{8,}|gh[pousr]_[A-Za-z0-9]{8,}|github_pat_\w{8,}"
    r"|xox[abposr]-[A-Za-z0-9\-]{4,}|AKIA[0-9A-Z]{12,})"
)
# A 32+ character run counts as a token if it mixes letters and digits. A run with "/" is a
# URL path (not a secret) only when every part is lowercase path words (ruling R10); base64
# with "/" is judged whole. Hyphenated phrases have no digits.
_LONG_RUN = re.compile(r"[A-Za-z0-9+/=_\-]{32,}")
_PATH_PART = re.compile(r"[a-z0-9._-]+")
_LETTER = re.compile(r"[A-Za-z]")
_DIGIT = re.compile(r"\d")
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


def _card(text: str) -> bool:
    """Luhn-test every 13-19 digit window of a run that starts and ends on a group boundary, so
    a card is caught with a year before it or extra digits after it."""
    for m in _DIGIT_RUN.finditer(text):
        groups = re.split(r"[ -]", m.group())
        for i in range(len(groups)):
            digits = ""
            for group in groups[i:]:
                digits += group
                if len(digits) > 19:
                    break
                if len(digits) >= 13 and _luhn(digits):
                    return True
    return False


def _iban_valid(candidate: str) -> bool:
    moved = candidate[4:] + candidate[:4]
    number = "".join(str(int(ch, 36)) for ch in moved)
    return int(number) % 97 == 1


def _iban(text: str) -> bool:
    for m in _IBAN_SPACED.finditer(text):
        compact = re.sub(r"[ -]", "", m.group()).upper()
        # The match may run into the next words: try every IBAN length from its start.
        for size in range(15, min(34, len(compact)) + 1):
            if _iban_valid(compact[:size]):
                return True
    return False


def _long_token(text: str) -> bool:
    for m in _LONG_RUN.finditer(text):
        run = m.group()
        if "/" in run and all(_PATH_PART.fullmatch(part) for part in run.split("/")):
            continue
        if _LETTER.search(run) and _DIGIT.search(run):
            return True
    return False


def never_save(text: str) -> bool:
    """Card numbers, IBANs, long account numbers, keys, tokens and passwords."""
    if _card(text) or _iban(text):
        return True
    return bool(
        _IBAN.search(text)
        or _LONG_DIGITS.search(text)
        or _KEY_PREFIX.search(text)
        or _long_token(text)
        or _PASSWORD.search(text)
    )


def instruction_like(text: str) -> bool:
    """Text addressed to the agent or the system rather than describing the person."""
    return bool(_INSTRUCTION.search(text))
