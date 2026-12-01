"""Entity-resolution quality: the built account graph against corpus 1's ground truth.

Each true thing (a project, a unit type of a project, an organisation, a person) gets the
normalised names it is written with in the documents. A graph entity is matched to every true
thing one of its names (canonical name, aliases, mention names) equals, within the same type.

- merge precision: the share of matched entities that stand for exactly one true thing (an entity
  matching two is a wrong merge);
- split rate: the share of found true things spread over more than one entity;
- near-name pairs: the same-name projects in two cities must never share an entity.
"""

from collections import defaultdict
from pathlib import Path

import yaml
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from zerolag_knowledge.graph.resolve import normalise
from zerolag_knowledge.models import Entity, Mention

WORLD = Path(__file__).resolve().parent / "corpus1" / "world.yaml"
NEAR_NAME_PAIRS = (
    ("project:skyline_pune", "project:skyline_mumbai"),
    ("project:palm_goa", "project:palm_kochi"),
)


def truth_names(world: dict) -> dict[str, dict[str, str]]:
    """{entity type: {normalised name: true id}}."""
    out: dict[str, dict[str, str]] = defaultdict(dict)

    def add(type_: str, name: str | None, tid: str) -> None:
        if name:
            out[type_][normalise(name)] = tid

    add("Organisation", world["company"]["name"], "org:company")
    for key, e in world["entities"].items():
        add("Organisation", e["name"], f"org:{key}")
        add("Person", e.get("director"), f"person:{normalise(e['director'])}")
    for bank in world.get("policies", {}).get("loans", {}).get("banks", []):
        add("Organisation", bank["name"], f"org:{normalise(bank['name'])}")
    for person in world.get("leadership", []):
        add("Person", person["name"], f"person:{normalise(person['name'])}")
    for key, p in world["projects"].items():
        full = f"{p['name']} {p['city']}"
        add("Project", full, f"project:{key}")
        for role in ("head", "sales_manager"):
            if p.get(role):
                add("Person", p[role], f"person:{normalise(p[role])}")
        for u in p.get("units", []):
            add("UnitType", f"{full} {u['type']}", f"unit:{key}:{normalise(u['type'])}")
    for event in world.get("press", {}).values():
        for role in ("chief_guest", "guest"):
            if event.get(role):
                add("Person", event[role], f"person:{normalise(event[role])}")
    return out


async def resolution_metrics(
    session: AsyncSession, account_id: str, world_path: Path = WORLD
) -> dict:
    world = yaml.safe_load(world_path.read_text())
    truth = truth_names(world)
    entities = list(
        await session.scalars(
            select(Entity).where(
                Entity.account_id == account_id,
                Entity.is_value.is_(False),
                Entity.type.in_(list(truth)),
            )
        )
    )
    names: dict[str, set[str]] = {e.id: {e.norm_name, *(e.aliases or [])} for e in entities}
    rows = await session.execute(
        select(Mention.entity_id, Mention.name).where(Mention.account_id == account_id)
    )
    for eid, name in rows:
        if eid in names:
            names[eid].add(normalise(name))

    by_truth: dict[str, set[str]] = defaultdict(set)
    wrong: list[dict] = []
    matched = 0
    for e in entities:
        tids = {truth[e.type][n] for n in names[e.id] if n in truth[e.type]}
        if not tids:
            continue
        matched += 1
        for t in tids:
            by_truth[t].add(e.id)
        if len(tids) > 1:
            wrong.append({"entity": e.name, "type": e.type, "truth": sorted(tids)})
    total = len({t for table in truth.values() for t in table.values()})
    splits = {t: len(ids) for t, ids in sorted(by_truth.items()) if len(ids) > 1}
    pairs = {}
    for a, b in NEAR_NAME_PAIRS:
        found = bool(by_truth.get(a)) and bool(by_truth.get(b))
        pairs[f"{a} / {b}"] = {
            "found": found,
            "separate": found and not (by_truth[a] & by_truth[b]),
        }
    return {
        "matched_entities": matched,
        "merge_precision": round((matched - len(wrong)) / matched, 4) if matched else None,
        "wrong_merges": wrong,
        "truth_total": total,
        "truth_found": len(by_truth),
        "split_rate": round(len(splits) / len(by_truth), 4) if by_truth else None,
        "splits": splits,
        "near_name_pairs": pairs,
    }


def format_resolution(r: dict) -> str:
    pairs = ", ".join(
        f"{k.replace('project:', '')}: {'separate' if v['separate'] else 'MERGED' if v['found'] else 'not found'}"
        for k, v in r["near_name_pairs"].items()
    )
    worst = sorted(r["splits"].items(), key=lambda kv: -kv[1])[:5]
    return (
        f"resolution: merge precision {r['merge_precision']} ({len(r['wrong_merges'])} wrong merges "
        f"of {r['matched_entities']} matched entities); split rate {r['split_rate']} "
        f"({len(r['splits'])} of {r['truth_found']} found true things split; "
        f"{r['truth_found']}/{r['truth_total']} found); near-name pairs: {pairs}; "
        f"worst splits: {worst}"
    )
