"""The ground-truth world of corpus 1 and the helpers that derive facts from it."""

from __future__ import annotations

import re
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import yaml

PKG_DIR = Path(__file__).resolve().parent
WORLD_PATH = PKG_DIR / "world.yaml"
# services/knowledge/evals/corpus1
CORPUS_DIR = Path(__file__).resolve().parents[3] / "evals" / "corpus1"
DOCS_SUBDIR = "documents"
TRUTH_SUBDIR = "_truth"
SEP = " › "

NO_ANSWER = "That isn't in the knowledge I have."


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def fnum(v: float | Decimal) -> str:
    """Format a number without a trailing .0 (82.5 -> '82.5', 98.0 -> '98')."""
    return f"{Decimal(str(v)).normalize():f}"


def lakh(v: float | Decimal) -> str:
    return f"INR {fnum(v)} lakh"


def indian_group(n: int) -> str:
    s = str(abs(n))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join([*parts, tail])
    return ("-" if n < 0 else "") + s


def rupees(lakh_value: Decimal) -> int:
    return int(lakh_value * 100000)


def human_date(iso: str) -> str:
    d = datetime.strptime(iso, "%Y-%m-%d")
    return f"{d.day} {d.strftime('%B %Y')}"


def price_per_sqft(price_lakh: float, area: int) -> int:
    return round(Decimal(str(price_lakh)) * 100000 / area)


def email_for(name: str) -> str:
    parts = re.sub(r"[^a-z ]", "", name.lower()).split()
    return f"{parts[0]}.{parts[-1]}@corvane.example"


class World:
    def __init__(self, data: dict[str, Any]):
        self.d = data
        self.projects: dict[str, dict[str, Any]] = data["projects"]
        self.as_of = date.fromisoformat(data["as_of"])

    # names and files
    def label(self, key: str) -> str:
        p = self.projects[key]
        return f"{p['name']} {p['city']}"

    def title(self, key: str) -> str:
        p = self.projects[key]
        return f"{p['name']}, {p['city']}"

    def brochure_file(self, key: str) -> str:
        return f"brochure_{slug(self.label(key))}.pdf"

    def entity(self, key: str) -> dict[str, Any]:
        return self.d["entities"][self.projects[key]["entity"]]

    @property
    def flyer_file(self) -> str:
        return "brochure_lakeside_villas_launch_flyer.pdf"

    @property
    def amendment_file(self) -> str:
        return "price_revision_notice_prn_2026_07.pdf"

    # prices
    def unit(self, key: str, utype: str) -> dict[str, Any]:
        return next(u for u in self.projects[key]["units"] if u["type"] == utype)

    def change(self, key: str, utype: str) -> dict[str, Any] | None:
        for c in self.d["amendment"]["changes"]:
            if c["project"] == key and c["type"] == utype:
                return c
        return None

    def effective_iso(self, key: str) -> str:
        return self.d["amendment"]["effective"][key]

    def price_now(self, key: str, utype: str) -> float:
        """The price in force on as_of: the amended price once its effective date has passed."""
        ch = self.change(key, utype)
        if ch and date.fromisoformat(self.effective_iso(key)) <= self.as_of:
            return ch["new_price"]
        return self.unit(key, utype)["price"]

    def is_amended(self, key: str, utype: str) -> bool:
        return self.change(key, utype) is not None

    @property
    def disputed_project(self) -> str:
        return self.d["contradiction"]["project"]

    def disputed_keys(self) -> set[str]:
        return {f["key"] for f in self.d["contradiction"]["fields"]}


def load_world(path: Path = WORLD_PATH) -> World:
    return World(yaml.safe_load(path.read_text(encoding="utf-8")))
