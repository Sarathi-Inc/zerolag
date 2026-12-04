"""The loop and snapshot against a real local Chromium on a static fixture.

Runs only with ZEROLAG_BROWSER=1 (needs Playwright's Chromium installed locally). The page is
loaded with set_content, not `open`, because `open` refuses file: and local addresses.
"""

import os
from pathlib import Path

import pytest

from zerolag.browser.loop import Allow, LoopContext, PlaywrightPage, Wait, run_loop
from zerolag.browser.snapshot import snapshot

pytestmark = pytest.mark.skipif(
    os.environ.get("ZEROLAG_BROWSER") != "1", reason="set ZEROLAG_BROWSER=1"
)

FIXTURE = Path(__file__).parent / "fixtures" / "browser" / "shop.html"


@pytest.fixture
async def page():
    playwright = pytest.importorskip("playwright.async_api")
    async with playwright.async_playwright() as p:
        browser = await p.chromium.launch()
        try:
            pg = await browser.new_page()
            await pg.set_content(FIXTURE.read_text())
            yield pg
        finally:
            await browser.close()


async def test_real_page_snapshot_and_gated_buy(page):
    adapter = PlaywrightPage(page)
    snap = await snapshot(adapter)
    by_name = {e.name: e for e in snap.refs.values()}
    assert "Hidden" not in by_name
    assert by_name["Buy now"].in_form and by_name["Buy now"].type == "submit"
    assert by_name["Password"].type == "password" and "hunter2" not in snap.text
    assert by_name["Quantity"].value == "1"
    assert snap.login_wall
    assert "Price: $999" in snap.visible_text

    qty, color, buy = by_name["Quantity"].ref, by_name["Color"].ref, by_name["Buy now"].ref
    script = [
        ("act", {"ref": qty, "kind": "type", "text": "2"}),
        ("act", {"ref": color, "kind": "select", "text": "Silver"}),
        ("act", {"ref": buy, "kind": "click"}),
        ("done", {"answer": "ordered"}),
    ]
    gated = []

    async def model(*_):
        name, data = script.pop(0)
        return [{"type": "tool_use", "id": "t", "name": name, "input": data}]

    async def gate(ctx, action, element):
        if element.name == "Buy now":
            gated.append(await page.inner_text("#status"))  # nothing submitted yet
            await ctx.screenshot()
            return Wait("apr_real")
        return Allow()

    async def approve(_):
        return "approved"

    result = await run_loop(
        LoopContext(
            goal="Order 2 silver laptops",
            page=adapter,
            call_model=model,
            model="anthropic/claude-haiku-5-5",
            gate=gate,
            wait_for_decision=approve,
        )
    )
    assert result.status == "done"
    assert gated == [""]
    assert result.screenshot and result.screenshot[:2] == b"\xff\xd8"  # JPEG
    assert await page.inner_text("#status") == "Ordered 2"
    assert await page.eval_on_selector("#color", "e => e.value") == "Silver"
