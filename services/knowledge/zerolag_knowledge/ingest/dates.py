"""Dates a passage says it takes effect on. A small regex set (no date library): only full dates
(day, month and year, or ISO) count, and only next to a cue such as "effective", "w.e.f." or
"issued", so a deadline or a launch month in a brochure is not mistaken for a revision date."""

import re
from datetime import date

_MONTHS = {
    m: i
    for i, names in enumerate(
        [
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ],
        start=1,
    )
    for m in names
}
_MON = "|".join(sorted(_MONTHS, key=len, reverse=True))

_DATE = re.compile(
    rf"""(?:
      (?P<iy>\d{{4}})-(?P<im>\d{{2}})-(?P<id>\d{{2}})
    | (?P<d1>\d{{1,2}})(?:st|nd|rd|th)?[\s-]+(?P<m1>{_MON})\.?,?[\s-]+(?P<y1>\d{{4}})
    | (?P<m2>{_MON})\.?\s+(?P<d2>\d{{1,2}})(?:st|nd|rd|th)?,?\s+(?P<y2>\d{{4}})
    | (?P<d3>\d{{1,2}})[./-](?P<m3>\d{{1,2}})[./-](?P<y3>\d{{4}})  # day first
    )""",
    re.IGNORECASE | re.VERBOSE,
)

# A cue within this many characters before a date makes it an effective date.
_CUE = re.compile(
    r"effective(?:\s+(?:from|date|on|as\s+of))?|w\.?e\.?f\.?|with\s+effect\s+from|"
    r"revised\s+(?:on|w\.?e\.?f\.?)|revision\s+date|issued(?:\s+on)?|updated\s+on|valid\s+from",
    re.IGNORECASE,
)
_CUE_WINDOW = 45
# A cue anywhere in the passage (a table column "Effective from") lets every full date in it count.
_COLUMN_CUE = re.compile(
    r"effective\s+(?:from|date)|w\.?e\.?f\.?|with\s+effect\s+from", re.IGNORECASE
)


# Words just before a date that make it a period boundary, not a date something takes effect on:
# "effective for fiscal years beginning after December 15, 2026".
_NOT_EFFECTIVE = re.compile(
    r"\b(after|beginning|before|until|through|ending|prior\s+to|fiscal\s+years?|"
    r"for\s+periods?|annual\s+periods?)\b",
    re.IGNORECASE,
)


def _to_date(m: re.Match) -> date | None:
    try:
        if m["iy"]:
            return date(int(m["iy"]), int(m["im"]), int(m["id"]))
        if m["d1"]:
            return date(int(m["y1"]), _MONTHS[m["m1"].lower()], int(m["d1"]))
        if m["d3"]:
            return date(int(m["y3"]), int(m["m3"]), int(m["d3"]))
        return date(int(m["y2"]), _MONTHS[m["m2"].lower()], int(m["d2"]))
    except ValueError:
        return None


def find_dates(text: str) -> list[date]:
    """Every effective date in the text, in order of appearance."""
    anywhere = bool(_COLUMN_CUE.search(text))
    out: list[date] = []
    for m in _DATE.finditer(text):
        d = _to_date(m)
        if d is None or not 1990 <= d.year <= 2100:
            continue
        before = text[max(0, m.start() - _CUE_WINDOW) : m.start()]
        if _NOT_EFFECTIVE.search(before):
            continue
        if anywhere or _CUE.search(before):
            out.append(d)
    return out


def effective_date(text: str) -> date | None:
    """The latest effective date the text states, or None."""
    found = find_dates(text)
    return max(found) if found else None


MAX_DATED_CHUNKS = 2


def cap_dated(dates: list[date | None]) -> list[date | None]:
    """A document that states effective dates in more than MAX_DATED_CHUNKS chunks (a filing's
    boilerplate about future standards) gets none: its dates say nothing about the document."""
    return dates if sum(d is not None for d in dates) <= MAX_DATED_CHUNKS else [None] * len(dates)


def document_date(chunk_dates: list[date | None]) -> date | None:
    """The document's own date: the latest effective date, when only a couple of chunks state
    one (an issue date, a revision notice). A filing with dates scattered through it, such as
    accounting standards that take effect in future years, has none, so its passages are not
    tagged with a date that says nothing about the document."""
    found = [d for d in chunk_dates if d is not None]
    return max(found) if found and len(found) <= MAX_DATED_CHUNKS else None
