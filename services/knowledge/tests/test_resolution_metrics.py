from graph_helpers import ex, m, make_doc, world

from zerolag_knowledge.evals.resolution import format_resolution, resolution_metrics, truth_names
from zerolag_knowledge.graph import store_extraction
from zerolag_knowledge.models import Entity


def test_truth_names_cover_projects_units_orgs_and_people():
    t = truth_names(world())
    assert t["Project"]["skyline heights pune"] == "project:skyline_pune"
    assert t["UnitType"]["skyline heights pune 2 bhk"] == "unit:skyline_pune:2 bhk"
    assert t["Organisation"]["corvane southern estates"] == "org:southern"
    assert t["Person"]["vikram nair"] == "person:vikram nair"


async def test_metrics_see_wrong_merges_splits_and_near_name_pairs(gsession):
    s = gsession
    for name in ("one", "two"):
        _, (c,) = await make_doc(s, name=name)
        await store_extraction(
            s, "a1", c, ex([m("Organisation", "Corvane Southern Estates Pvt Ltd")])
        )
    # a wrong merge made by hand: the Pune project also carries the Mumbai name
    s.add(
        Entity(
            id="w" * 32,
            account_id="a1",
            type="Project",
            name="Skyline Heights Pune",
            norm_name="skyline heights pune",
            aliases=["skyline heights mumbai"],
        )
    )
    await s.commit()
    r = await resolution_metrics(s, "a1")
    # the two company nodes came from documents with no shared context, but unique_name merged
    assert r["splits"] == {}
    assert r["matched_entities"] == 2 and r["merge_precision"] == 0.5
    assert r["wrong_merges"][0]["truth"] == ["project:skyline_mumbai", "project:skyline_pune"]
    pair = r["near_name_pairs"]["project:skyline_pune / project:skyline_mumbai"]
    assert pair == {"found": True, "separate": False}
    assert "MERGED" in format_resolution(r)


async def test_metrics_count_a_split(gsession):
    s = gsession
    for i in range(2):
        s.add(
            Entity(
                id=str(i) * 32,
                account_id="a1",
                type="Organisation",
                name="Corvane Coastal Realty LLP",
                norm_name="corvane coastal realty",
                aliases=[],
            )
        )
    await s.commit()
    r = await resolution_metrics(s, "a1")
    assert r["splits"] == {"org:coastal": 2} and r["split_rate"] == 1.0
