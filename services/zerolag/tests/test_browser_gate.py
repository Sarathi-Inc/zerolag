"""The commit gate's classification table (pure: no database)."""

import pytest

from zerolag.browser.gate import MASK, classify, open_item, step_item, url_commit
from zerolag.browser.loop import Action, LoopContext
from zerolag.browser.snapshot import Element, Snapshot


def btn(name, **kw) -> Element:
    return Element(ref=kw.pop("ref", 1), role=kw.pop("role", "button"), name=name, **kw)


def click(ref=1) -> Action:
    return Action(kind="click", ref=ref)


# Every commit word, clicked on a plain button outside any form.
COMMIT_WORDS = [
    ("Buy now", "pay"),
    ("Purchase", "pay"),
    ("Place order", "pay"),
    ("Pay $10", "pay"),
    ("Checkout", "pay"),
    ("Check out", "pay"),
    ("Transfer funds", "pay"),
    ("Delete account", "delete"),
    ("Remove item", "delete"),
    ("Cancel subscription", "delete"),
    ("Send", "send"),
    ("Post comment", "send"),
    ("Publish", "send"),
    ("Submit", "write"),
    ("Confirm", "write"),
    ("Book a table", "write"),
    ("Reserve", "write"),
    ("Sign up", "write"),
    ("Sign-up", "write"),
    ("Apply now", "write"),
    ("BUY NOW", "pay"),  # case-insensitive
    ("Buy and send", "pay"),  # the highest risk wins
]


@pytest.mark.parametrize(("name", "risk"), COMMIT_WORDS)
def test_every_commit_word_is_gated(name, risk):
    assert classify(click(), btn(name, type="button")) == risk


@pytest.mark.parametrize(("name", "risk"), COMMIT_WORDS[:6])
def test_commit_words_on_links_too(name, risk):
    assert classify(click(), btn(name, role="link", tag="a")) == risk


@pytest.mark.parametrize(
    "name",
    ["Next", "Bookmarks", "Ordered list", "Sender info", "Cancel", "Search", "Postcode", "Home"],
)
def test_non_commit_clicks_are_allowed(name):
    assert classify(click(), btn(name, type="button")) is None


def test_submit_input_is_gated_whatever_its_name():
    assert classify(click(), btn("Go", tag="input", type="submit")) == "write"
    assert classify(click(), btn("Go", tag="input", type="image")) == "write"
    assert classify(click(), btn("Buy", tag="input", type="submit", in_form=True)) == "pay"


def test_a_button_inside_a_form_is_a_submission():
    assert classify(click(), btn("Next", in_form=True)) == "write"
    # a link inside a form isn't a submission (unless its name commits)
    assert classify(click(), btn("Help", role="link", in_form=True)) is None


def test_enter_in_a_form_field_is_gated():  # Review Focus 2
    field = Element(ref=2, role="textbox", name="Card number", type="text", in_form=True)
    assert classify(Action(kind="press", ref=2, text="Enter"), field) == "write"
    assert classify(Action(kind="press", ref=2, text=""), field) == "write"  # default key
    assert classify(Action(kind="press", ref=2, text="NumpadEnter"), field) == "write"
    assert classify(Action(kind="press", ref=2, text="Control+Enter"), field) == "write"


def test_enter_in_a_search_box_outside_a_form_is_allowed():
    search = Element(ref=2, role="searchbox", name="Search", type="search", in_form=False)
    assert classify(Action(kind="press", ref=2, text="Enter"), search) is None


def test_other_keys_and_typing_are_allowed_even_in_a_form():
    field = Element(ref=2, role="textbox", name="Name", type="text", in_form=True)
    assert classify(Action(kind="press", ref=2, text="Tab"), field) is None
    assert classify(Action(kind="type", ref=2, text="Submit order now"), field) is None


def test_select_inside_a_form_is_gated_and_outside_is_not():
    sel = Element(ref=3, role="combobox", name="Size", in_form=True)
    assert classify(Action(kind="select", ref=3, text="Large"), sel) == "write"
    loose = Element(ref=3, role="combobox", name="Order size", in_form=False)
    assert classify(Action(kind="select", ref=3, text="Large"), loose) is None
    item = step_item(_ctx(), Action(kind="select", ref=3, text="Large"), sel, "write", None)
    assert item.label == "select “Size” on shop.example.com" and item.args["text"] == "Large"


@pytest.mark.parametrize("key", ["Enter", "Space"])
def test_enter_or_space_on_a_submit_or_form_button_is_gated(key):
    press = Action(kind="press", ref=1, text=key)
    assert classify(press, btn("Go", tag="input", type="submit")) == "write"
    assert classify(press, btn("Go", tag="input", type="image")) == "write"
    assert classify(press, btn("Next", in_form=True)) == "write"
    assert classify(press, btn("Pay", in_form=True)) == "pay"
    assert classify(press, btn("Next")) is None  # a plain button outside a form
    assert classify(Action(kind="press", ref=1, text="Tab"), btn("Next", in_form=True)) is None


def test_commit_words_match_the_full_name_not_the_shown_one():
    long = "Details " * 40 + "Buy now"
    el = Element(ref=1, role="link", name=long[:119] + "…", full_name=long)
    assert "Buy" not in el.name
    assert classify(click(), el) == "pay"


def test_enter_or_space_on_a_commit_named_element_is_gated():
    buy = btn("Buy now", role="link")
    assert classify(Action(kind="press", ref=1, text="Enter"), buy) == "pay"
    assert classify(Action(kind="press", ref=1, text="Space"), buy) == "pay"
    assert classify(Action(kind="press", ref=1, text="Tab"), buy) is None


def _ctx(url="shop.example.com/cart/checkout") -> LoopContext:
    ctx = LoopContext(
        goal="g",
        page=None,  # type: ignore[arg-type]
        call_model=None,  # type: ignore[arg-type]
        model="m",
        gate=None,  # type: ignore[arg-type]
        wait_for_decision=None,  # type: ignore[arg-type]
    )
    ctx.snapshot = Snapshot(text="", url=url)
    return ctx


def test_step_item_label_and_args():
    item = step_item(_ctx(), click(4), btn("Buy now", ref=4, type="submit"), "pay", b"jpg")
    assert item.app == "browser" and item.action == "browser_commit" and item.risk == "pay"
    assert item.label == "click “Buy now” on shop.example.com"
    assert item.args == {
        "host": "shop.example.com",
        "path": "/cart/checkout",
        "element": "button “Buy now”",
        "kind": "click",
    }
    assert item.screenshot == b"jpg"

    field = Element(ref=2, role="textbox", name="Card", type="text", in_form=True)
    sub = step_item(_ctx(), Action(kind="press", ref=2, text="Enter"), field, "write", None)
    assert sub.label == "submit “Card” on shop.example.com"
    assert sub.args["kind"] == "press" and sub.args["text"] == "Enter"

    link = btn("Buy", role="link")
    pressed = step_item(_ctx(), Action(kind="press", ref=1, text="Space"), link, "pay", None)
    assert pressed.label == "press “Buy” on shop.example.com"


def test_password_field_text_is_masked():
    pw = Element(ref=2, role="textbox", name="Password", type="password", in_form=True)
    item = step_item(_ctx(), Action(kind="press", ref=2, text="Enter"), pw, "write", None)
    assert item.args["text"] == MASK


# --- opening an address while a login is in use ---------------------------------------------

URLS = [
    ("https://mail.example.com/unsubscribe?u=1", "delete"),
    ("https://shop.example.com/cart/checkout", "pay"),
    ("https://shop.example.com/check-out", "pay"),
    ("https://shop.example.com/pay", "pay"),
    ("https://shop.example.com/buy/123", "pay"),
    ("https://shop.example.com/x?action=order", "pay"),
    ("https://bank.example.com/transfer", "pay"),
    ("https://app.example.com/api/deleteItem", "delete"),
    ("https://app.example.com/items/9/remove", "delete"),
    ("https://app.example.com/plan/cancel", "delete"),
    ("https://app.example.com/messages/send", "send"),
    ("https://app.example.com/post/1/publish", "send"),
    ("https://app.example.com/confirm?token=x", "write"),
    ("https://app.example.com/invite/accept", "write"),
    ("https://app.example.com/requests/1/approve", "write"),
    ("https://app.example.com/logout", "write"),
    ("https://app.example.com/sign-out", "write"),
    ("https://app.example.com/a?next=%2Fdelete", "delete"),  # encoded query
    ("https://app.example.com/a?next=%252Fsend", "send"),  # encoded twice
]


@pytest.mark.parametrize(("url", "risk"), URLS)
def test_committing_addresses(url, risk):
    found = url_commit(url)
    assert found is not None and found[0] == risk


@pytest.mark.parametrize(
    "url",
    [
        "https://shop.example.com/",
        "https://shop.example.com/account/orders",
        "https://shop.example.com/search?q=laptop",
        "https://shop.example.com/sender-info",
        "https://paypal.example.com/",  # the host is not checked, only path and query
        "https://shop.example.com/display",
    ],
)
def test_reading_addresses_are_not_committing(url):
    assert url_commit(url) is None


def test_open_item_label_and_args_have_host_and_path_only():
    item = open_item("https://mail.example.com/unsubscribe?u=SECRET", "delete", "unsubscribe", b"j")
    assert item.label == "Open mail.example.com/unsubscribe"
    assert item.args == {
        "host": "mail.example.com",
        "path": "/unsubscribe",
        "kind": "open",
        "word": "unsubscribe",
    }
    assert item.action == "browser_commit" and item.risk == "delete" and item.screenshot == b"j"


def test_unsubscribe_and_logout_clicks_are_gated():
    from zerolag.browser.gate import _COMMIT

    def risk(name):
        return next((r for pat, r in _COMMIT if pat.search(name)), None)

    assert risk("Unsubscribe") == "delete"
    assert risk("Log out") == "write"
    assert risk("Sign out") == "write"
    assert risk("Approve request") == "write"
    assert risk("Next") is None


def test_browser_approval_summary_leads_with_the_goal():
    from zerolag.browser.gate import _summary

    s = _summary("Order a  small pizza\nfor Zerolag Test", "click “Submit order” on httpbin.org")
    assert s == "Order a small pizza for Zerolag Test — click “Submit order” on httpbin.org"
    assert _summary("", "click “Buy”").startswith("Browser job: ")
    assert len(_summary("x" * 500, "y")) < 220
