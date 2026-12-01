"""Generate the questions and their answers from the world, never by hand.

Every answer is computed from `world.yaml`. Every source (file, unit_label) is found by
reading the rendered documents back (see readers.py) and locating the text that carries the
fact, so the labels are what the documents really contain.

Conventions for graders:
- `accept` lists strings that a correct answer contains (case-insensitive). For
  `contradiction` rows every entry must appear, since a correct answer gives both values.
  For every other type, one entry is enough.
- `superseded`: the answer states the newest value and mentions the earlier one; `accept`
  holds only the newest value.
- `unanswerable`: the answer is `NO_ANSWER`, `sources` is empty.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any

from .readers import Unit, find_units, read_units
from .world import (
    DOCS_SUBDIR,
    NO_ANSWER,
    World,
    fnum,
    human_date,
    indian_group,
    lakh,
    price_per_sqft,
    rupees,
)

SEED = 7
TYPES = ("lookup", "multihop", "table", "superseded", "contradiction", "unanswerable")

Ev = tuple[str, tuple[str, ...]]  # (file, tokens that sit next to each other in the text)


@dataclass
class Q:
    type: str
    question: str
    answer: str
    accept: list[str]
    evidence: list[Ev] = field(default_factory=list)
    stale: list[str] = field(default_factory=list)  # superseded rows: the earlier value


class Locator:
    def __init__(self, docs_dir: Path):
        self.docs_dir = docs_dir
        self._cache: dict[str, list[Unit]] = {}

    def units(self, file: str) -> list[Unit]:
        if file not in self._cache:
            self._cache[file] = read_units(self.docs_dir / file)
        return self._cache[file]

    def locate(self, file: str, tokens: tuple[str, ...]) -> str:
        hits = find_units(self.units(file), tokens)
        if len(hits) != 1:
            raise ValueError(f"{file}: {tokens!r} matched {len(hits)} units")
        return hits[0].label


def price_accept(v: Any) -> list[str]:
    d = Decimal(str(v))
    return [f"{fnum(d)} lakh", indian_group(rupees(d))]


# ------------------------------------------------------------ evidence builders


def brochure_row(w: World, key: str, u: dict) -> Ev:
    return (
        w.brochure_file(key),
        (u["type"], str(u["area"]), fnum(u["price"]), str(u["available"])),
    )


def price_row(w: World, key: str, u: dict, *, ppsf: bool = False) -> Ev:
    toks = (u["type"], str(u["area"]), fnum(u["price"]))
    if ppsf:
        toks += (str(price_per_sqft(u["price"], u["area"])),)
    return ("price_list_2026.xlsx", toks)


def overview(w: World, key: str, label: str, value: str) -> Ev:
    return (w.brochure_file(key), (label, value))


def team_row(w: World, key: str, role: str, name: str) -> Ev:
    return ("people_directory.xlsx", (w.label(key), role, name))


def amendment_row(w: World, ch: dict) -> Ev:
    key = ch["project"]
    return (
        w.amendment_file,
        (
            w.title(key),
            ch["type"],
            fnum(w.unit(key, ch["type"])["price"]),
            fnum(ch["new_price"]),
            human_date(w.effective_iso(key)),
        ),
    )


# ------------------------------------------------------------ generators


def _plain_keys(w: World) -> list[str]:
    """Projects whose facts are not in dispute."""
    return [k for k in w.projects if k != w.disputed_project]


def _stable_units(w: World, key: str) -> list[dict]:
    """Units whose price was never revised."""
    return [u for u in w.projects[key]["units"] if not w.is_amended(key, u["type"])]


def lookups(w: World) -> list[Q]:
    P = w.projects
    pol = w.d["policies"]
    out: list[Q] = []

    def add(q: str, a: str, accept: list[str], *ev: Ev) -> None:
        out.append(Q("lookup", q, a, accept, list(ev)))

    for key in ("skyline_pune", "skyline_mumbai"):
        p = P[key]
        add(
            f"When is possession of {p['name']} in {p['city']} due?",
            f"Possession of {p['name']} in {p['city']} is due in {p['possession']}.",
            [p["possession"]],
            overview(w, key, "Possession", p["possession"]),
        )
    for key in ("palm_goa", "palm_kochi"):
        p = P[key]
        add(
            f"What is the RERA registration number of {p['name']} in {p['city']}?",
            f"The RERA registration number of {p['name']} in {p['city']} is {p['rera']}.",
            [p["rera"]],
            overview(w, key, "RERA registration", p["rera"]),
        )
    p = P["skyline_mumbai"]
    add(
        f"Which hospital is nearest to {p['name']} in {p['city']}?",
        f"{p['hospital']['name']} is the nearest hospital to {p['name']} in {p['city']}.",
        [p["hospital"]["name"]],
        overview(
            w,
            "skyline_mumbai",
            "Nearest hospital",
            f"{p['hospital']['name']}, {fnum(p['hospital']['km'])} km",
        ),
    )
    p = P["palm_kochi"]
    add(
        f"When was {p['name']} in {p['city']} launched?",
        f"{p['name']} in {p['city']} was launched in {p['launch']}.",
        [p["launch"]],
        overview(w, "palm_kochi", "Launch", p["launch"]),
    )
    p = P["skyline_pune"]
    add(
        f"How large is the clubhouse at {p['name']} in {p['city']}?",
        f"The clubhouse at {p['name']} in {p['city']} is {p['clubhouse_sqft']:,} sq ft.",
        [f"{p['clubhouse_sqft']:,}", str(p["clubhouse_sqft"])],
        overview(w, "skyline_pune", "Clubhouse area", f"{p['clubhouse_sqft']:,} sq ft"),
    )

    c = w.d["company"]
    profile = "company_profile.docx"
    add(
        "In which year was Corvane Developers founded?",
        f"Corvane Developers was founded in {c['founded']}.",
        [str(c["founded"])],
        (profile, (f"founded in {c['founded']}",)),
    )
    add(
        "What is the customer helpline number of Corvane Developers?",
        f"The customer helpline is {c['helpline']}.",
        [c["helpline"]],
        (profile, (f"customer helpline is {c['helpline']}",)),
    )
    ceo = w.d["leadership"][0]
    add(
        "Who is the Chief Executive Officer of Corvane Developers?",
        f"{ceo['name']} is the Chief Executive Officer.",
        [ceo["name"]],
        ("people_directory.xlsx", (ceo["name"], ceo["role"])),
    )

    lv = pol["leave"]
    add(
        "How many days of annual leave does an employee get per year?",
        f"An employee gets {lv['annual_days']} days of annual leave per year.",
        [f"{lv['annual_days']} days"],
        ("leave_policy.docx", (f"{lv['annual_days']} days of annual leave",)),
    )
    add(
        "What is the notice period after confirmation?",
        f"The notice period after confirmation is {lv['notice_days']} days.",
        [f"{lv['notice_days']} days"],
        ("leave_policy.docx", (f"the notice period is {lv['notice_days']} days",)),
    )
    sv = pol["site_visit"]
    add(
        "What are the visiting hours for project sites?",
        f"Sites are open from {sv['hours']}, {sv['days']}.",
        [sv["hours"]],
        ("site_visit_policy.md", (f"from {sv['hours']}, {sv['days']}",)),
    )
    add(
        "How many visitors can a site visit slot admit?",
        f"A slot admits at most {sv['max_visitors']} visitors.",
        [f"{sv['max_visitors']} visitors"],
        ("site_visit_policy.md", (f"at most {sv['max_visitors']} visitors",)),
    )
    rf = pol["refund"]
    add(
        "What processing fee is charged when a buyer cancels within the free window?",
        f"The processing fee is {rf['processing_fee']}.",
        [rf["processing_fee"]],
        ("cancellation_refund_policy.docx", (f"processing fee of {rf['processing_fee']}",)),
    )
    add(
        "Within how many days of a cancellation request are refunds paid?",
        f"Refunds are paid within {rf['refund_days']} days of the cancellation request.",
        [f"{rf['refund_days']} days"],
        (
            "cancellation_refund_policy.docx",
            (f"within {rf['refund_days']} days of the cancellation request",),
        ),
    )
    bk = pol["brokerage"]
    add(
        "Within how many days is brokerage paid to a channel partner?",
        f"Brokerage is paid within {bk['payment_days']} days of the registration of the sale "
        "agreement.",
        [f"{bk['payment_days']} days"],
        ("brokerage_policy.md", (f"within {bk['payment_days']} days of the registration",)),
    )
    ex = pol["expenses"]
    add(
        "Up to what amount can a project head approve an expense?",
        f"A project head approves expenses up to {ex['project_head_limit']}.",
        [ex["project_head_limit"]],
        (
            "expense_policy.md",
            (f"up to {ex['project_head_limit']} are approved by the project head",),
        ),
    )
    bank = pol["loans"]["banks"][1]
    add(
        f"What is the maximum loan-to-value that {bank['name']} offers?",
        f"{bank['name']} offers a maximum loan-to-value of {bank['ltv_pct']}%.",
        [f"{bank['ltv_pct']}%"],
        ("home_loan_partners.md", (bank["name"], f"{bank['ltv_pct']}%")),
    )

    pm, pk = w.d["press"]["mumbai_launch"], w.d["press"]["kochi_topout"]
    add(
        "Who was the chief guest at the launch of Skyline Heights in Mumbai?",
        f"The chief guest was {pm['chief_guest']}.",
        [pm["chief_guest"]],
        ("press_release_skyline_mumbai_launch.html", (f"The chief guest was {pm['chief_guest']}",)),
    )
    add(
        "How many homes were opened for booking at the Skyline Heights launch in Mumbai?",
        f"{pm['launch_units']} homes were opened for booking.",
        [str(pm["launch_units"])],
        (
            "press_release_skyline_mumbai_launch.html",
            (f"{pm['launch_units']} homes were opened for booking",),
        ),
    )
    add(
        "On what date was the topping out of Tower B at Palm Grove in Kochi completed?",
        f"The topping out of {pk['tower']} was completed on {pk['date']}.",
        [pk["date"]],
        ("press_release_palm_kochi_topout.html", (f"On {pk['date']}",)),
    )

    sc = w.d["scanned_notice"]
    scan = "scanned_handover_circular.png"
    add(
        "When does possession handover begin at Palm Grove in Goa?",
        f"Handover begins on {sc['handover_start']}.",
        [sc["handover_start"]],
        (scan, (f"Handover begins on {sc['handover_start']}",)),
    )
    add(
        "Where does the possession handover take place at Palm Grove in Goa?",
        f"The handover is at the {sc['venue'].split(': ')[-1]}.",
        [sc["venue"]],
        (scan, (f"Venue: {sc['venue']}",)),
    )
    add(
        "What is the helpdesk number for the Palm Grove handover in Goa?",
        f"The helpdesk number is {sc['helpdesk']}.",
        [sc["helpdesk"]],
        (scan, (f"Helpdesk: {sc['helpdesk']}",)),
    )
    return out


def multihops(w: World, rng: random.Random) -> list[Q]:
    P = w.projects
    out: list[Q] = []
    keys = list(P)

    # amenity -> project head
    for key in sorted(rng.sample(keys, 5)):
        p = P[key]
        sig = p["signature"]
        out.append(
            Q(
                "multihop",
                f"Who is the project head of the project that has {_a(sig)}?",
                f"{p['head']} is the project head of {p['name']} in {p['city']}, which has {_a(sig)}.",
                [p["head"]],
                [
                    (w.brochure_file(key), (sig[0].upper() + sig[1:],)),
                    team_row(w, key, "Project Head", p["head"]),
                ],
            )
        )
    # project head -> possession
    for key in sorted(rng.sample(_plain_keys(w), 4)):
        p = P[key]
        out.append(
            Q(
                "multihop",
                f"When is possession due for the project led by {p['head']}?",
                f"{p['head']} leads {p['name']} in {p['city']}, where possession is due in "
                f"{p['possession']}.",
                [p["possession"]],
                [
                    team_row(w, key, "Project Head", p["head"]),
                    overview(w, key, "Possession", p["possession"]),
                ],
            )
        )
    # project -> developer -> director
    for key in sorted(rng.sample(keys, 5)):
        p, ent = P[key], w.entity(key)
        out.append(
            Q(
                "multihop",
                f"Who is the director of the company that is developing {p['name']} in {p['city']}?",
                f"{p['name']} in {p['city']} is developed by {ent['name']}, whose director is "
                f"{ent['director']}.",
                [ent["director"]],
                [
                    overview(w, key, "Developer", ent["name"]),
                    ("company_profile.docx", (ent["name"], ent["director"])),
                ],
            )
        )
    # price list x refund policy
    pct = w.d["policies"]["refund"]["booking_pct"]
    picks = [(k, u) for k in _plain_keys(w) for u in _stable_units(w, k)]
    for key, u in sorted(rng.sample(picks, 4), key=lambda x: (x[0], x[1]["type"])):
        p = P[key]
        amt = Decimal(str(u["price"])) * pct / 100
        out.append(
            Q(
                "multihop",
                f"What booking amount does a buyer pay for a {u['type']} at {p['name']} in {p['city']}?",
                f"The booking amount is {pct} per cent of the base price of INR {fnum(u['price'])} "
                f"lakh, which is INR {indian_group(rupees(amt))} ({lakh(amt)}).",
                price_accept(amt),
                [
                    price_row(w, key, u),
                    ("cancellation_refund_policy.docx", (f"The booking amount is {pct} per cent",)),
                ],
            )
        )
    # price list x brokerage policy
    for key, u in sorted(rng.sample(picks, 4), key=lambda x: (x[0], x[1]["type"])):
        p = P[key]
        rate = w.d["policies"]["brokerage"]["rates"][p["city"]]
        amt = Decimal(str(u["price"])) * Decimal(str(rate)) / 100
        out.append(
            Q(
                "multihop",
                f"How much brokerage does a channel partner earn on selling a {u['type']} at "
                f"{p['name']} in {p['city']}?",
                f"Brokerage for {p['city']} is {fnum(rate)}% of the base price of INR "
                f"{fnum(u['price'])} lakh, which is INR {indian_group(rupees(amt))} ({lakh(amt)}).",
                price_accept(amt),
                [price_row(w, key, u), ("brokerage_policy.md", (p["city"], f"{fnum(rate)}%"))],
            )
        )
    return out


def _a(phrase: str) -> str:
    return ("an " if phrase[0] in "aeiou" else "a ") + phrase


def tables(w: World, rng: random.Random) -> list[Q]:
    P = w.projects
    out: list[Q] = []
    plain = _plain_keys(w)

    def late_unit(key: str, stable: bool = False) -> dict:
        us = _stable_units(w, key) if stable else P[key]["units"]
        return rng.choice(us[-4:])

    for key in ("skyline_pune", "palm_kochi", "orchid", "skyline_mumbai"):  # area, late rows
        p, u = P[key], late_unit(key)
        out.append(
            Q(
                "table",
                f"What is the carpet area of a {u['type']} at {p['name']} in {p['city']}?",
                f"A {u['type']} at {p['name']} in {p['city']} has a carpet area of {u['area']} sq ft.",
                [str(u["area"]), f"{u['area']:,}"],
                [brochure_row(w, key, u)],
            )
        )
    for key in ("skyline_mumbai", "palm_goa", "orchid"):  # units available
        p, u = P[key], late_unit(key)
        out.append(
            Q(
                "table",
                f"How many {u['type']} homes are still available at {p['name']} in {p['city']}?",
                f"There are {u['available']} {u['type']} homes available at {p['name']} in "
                f"{p['city']}.",
                [str(u["available"])],
                [brochure_row(w, key, u)],
            )
        )
    for key in ("skyline_pune", "palm_goa", "palm_kochi"):  # price per sq ft, price list
        p = P[key]
        u = rng.choice(_stable_units(w, key))
        v = price_per_sqft(u["price"], u["area"])
        out.append(
            Q(
                "table",
                f"What is the price per square foot of a {u['type']} at {p['name']} in {p['city']}?",
                f"The price per sq ft of a {u['type']} at {p['name']} in {p['city']} is INR {v:,}.",
                [str(v), f"{v:,}"],
                [price_row(w, key, u, ppsf=True)],
            )
        )
    for key in ("palm_goa", "orchid", "skyline_pune"):  # base price, brochure table
        p = P[key]
        u = late_unit(key, stable=True)
        out.append(
            Q(
                "table",
                f"What is the base price of a {u['type']} at {p['name']} in {p['city']}?",
                f"The base price of a {u['type']} at {p['name']} in {p['city']} is {lakh(u['price'])}.",
                price_accept(u["price"]),
                [brochure_row(w, key, u)],
            )
        )
    for key in ("skyline_pune", "skyline_mumbai", "palm_kochi"):  # sum across the whole table
        p = P[key]
        total = sum(u["available"] for u in p["units"])
        out.append(
            Q(
                "table",
                f"How many homes are available in total across all unit types at {p['name']} in "
                f"{p['city']}?",
                f"{total} homes are available in total at {p['name']} in {p['city']}.",
                [str(total)],
                [brochure_row(w, key, u) for u in p["units"]],
            )
        )
    for key in ("palm_goa", "orchid"):  # count rows across the whole table
        p = P[key]
        n = len(p["units"])
        out.append(
            Q(
                "table",
                f"How many unit types does {p['name']} in {p['city']} offer?",
                f"{p['name']} in {p['city']} offers {n} unit types.",
                [str(n)],
                [brochure_row(w, key, u) for u in p["units"]],
            )
        )
    assert len(plain) >= 5
    return out


def supersededs(w: World) -> list[Q]:
    out: list[Q] = []
    a = w.d["amendment"]
    for ch in a["changes"]:
        key, t = ch["project"], ch["type"]
        p, u = w.projects[key], w.unit(key, t)
        new, old = ch["new_price"], u["price"]
        eff = human_date(w.effective_iso(key))
        ev = [amendment_row(w, ch), price_row(w, key, u)]
        text = (
            f"The current price of a {t} at {p['name']} in {p['city']} is {lakh(new)}, "
            f"effective {eff}. The earlier price was {lakh(old)}."
        )
        out.append(
            Q(
                "superseded",
                f"What is the current price of a {t} at {p['name']} in {p['city']}?",
                text,
                price_accept(new),
                ev,
                price_accept(old),
            )
        )
        out.append(
            Q(
                "superseded",
                f"What price should I quote today to a customer asking about a {t} at "
                f"{p['name']} in {p['city']}?",
                f"Quote {lakh(new)}. This price took effect on {eff} and replaced the "
                f"earlier price of {lakh(old)}.",
                price_accept(new),
                ev,
                price_accept(old),
            )
        )
    seen: set[str] = set()
    for ch in a["changes"]:
        key = ch["project"]
        if key in seen:
            continue
        seen.add(key)
        p = w.projects[key]
        eff = human_date(w.effective_iso(key))
        out.append(
            Q(
                "superseded",
                f"From what date do the revised prices apply at {p['name']} in {p['city']}?",
                f"The revised prices at {p['name']} in {p['city']} apply from {eff}.",
                [eff],
                [amendment_row(w, ch)],
            )
        )
    return out


def contradictions(w: World) -> list[Q]:
    out: list[Q] = []
    key = w.disputed_project
    p = w.projects[key]
    labels = {
        "possession": "Possession",
        "villas": "Total homes",
        "clubhouse": "Clubhouse area",
        "land": "Land area",
        "parking": "Parking per home",
        "starting_price": "Starting price",
    }
    for f in w.d["contradiction"]["fields"]:
        lab = labels[f["key"]]
        out.append(
            Q(
                "contradiction",
                f"What is the {f['label']} of {p['name']} in {p['city']}?",
                f"The documents disagree. The {p['name']} brochure says {f['brochure']}, while the "
                f"launch flyer says {f['flyer']}. Nothing in the documents says which is newer, so "
                "I can't tell which is right.",
                [f["brochure"], f["flyer"]],
                [(w.brochure_file(key), (lab, f["brochure"])), (w.flyer_file, (lab, f["flyer"]))],
            )
        )
    return out


def unanswerables(w: World, rng: random.Random) -> list[Q]:
    spec = w.d["unanswerable"]
    out: list[Q] = []
    keys = list(w.projects)
    for t in spec["project_templates"]:
        for key in sorted(rng.sample(keys, 2)):
            p = w.projects[key]
            out.append(
                Q(
                    "unanswerable",
                    t["q"].format(name=p["name"], city=p["city"]),
                    NO_ANSWER,
                    [NO_ANSWER],
                )
            )
    for c in spec["company_questions"]:
        out.append(Q("unanswerable", c["q"], NO_ANSWER, [NO_ANSWER]))
    return out


def forbidden_words(w: World) -> list[str]:
    spec = w.d["unanswerable"]
    words = [x for t in spec["project_templates"] for x in t["forbidden"]]
    words += [x for c in spec["company_questions"] for x in c["forbidden"]]
    return words


# ------------------------------------------------------------ assembly


def build_questions(w: World, docs_dir: Path) -> list[dict]:
    """Rows of answers.jsonl, each with a private `evidence` list (dropped when written)."""
    rng = random.Random(SEED)
    loc = Locator(docs_dir)
    qs = [
        *lookups(w),
        *multihops(w, rng),
        *tables(w, rng),
        *supersededs(w),
        *contradictions(w),
        *unanswerables(w, rng),
    ]
    counters = dict.fromkeys(TYPES, 0)
    rows: list[dict] = []
    seen: set[str] = set()
    for q in sorted(qs, key=lambda x: TYPES.index(x.type)):
        if q.question in seen:
            raise ValueError(f"duplicate question: {q.question}")
        seen.add(q.question)
        counters[q.type] += 1
        sources: list[dict] = []
        evidence: list[dict] = []
        for file, tokens in q.evidence:
            label = loc.locate(file, tokens)
            src = {"file": file, "unit_label": label}
            if src not in sources:
                sources.append(src)
            evidence.append({**src, "tokens": list(tokens)})
        row = {
            "id": f"{q.type}-{counters[q.type]:03d}",
            "type": q.type,
            "question": q.question,
            "answer": q.answer,
            "accept": q.accept,
        }
        if q.stale:
            row["stale"] = q.stale
        rows.append({**row, "sources": sources, "evidence": evidence})
    return rows


def public_row(row: dict) -> dict:
    return {k: v for k, v in row.items() if k != "evidence"}


def write_answers(rows: list[dict], path: Path) -> None:
    path.write_text(
        "".join(json.dumps(public_row(r), ensure_ascii=False) + "\n" for r in rows),
        encoding="utf-8",
    )


__all__ = ["DOCS_SUBDIR", "build_questions", "forbidden_words", "write_answers"]
