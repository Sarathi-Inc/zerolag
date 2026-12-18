import pytest

from zerolag.connections.provider import ActionInfo
from zerolag.connections.risk import call_risk, classify


def a(name: str, hint: str | None = None) -> ActionInfo:
    return ActionInfo(name=name, description="", risk_hint=hint)


@pytest.mark.parametrize(
    "name,level",
    [
        ("GMAIL_SEND_EMAIL", "send"),
        ("GMAIL_MOVE_TO_TRASH", "delete"),
        ("SLACK_CHAT_POST_MESSAGE", "send"),
        ("GOOGLEDRIVE_UPLOAD_FILE", "write"),
        ("STRIPE_CREATE_PAYMENT_INTENT", "pay"),
    ],
)
def test_overrides(name, level):
    assert classify("x", a(name)) == level


def test_override_beats_hint_and_pattern():
    assert classify("gmail", a("GMAIL_SEND_EMAIL", "readOnlyHint")) == "send"
    # GOOGLEDRIVE_UPLOAD_FILE would match write anyway; GMAIL_FETCH_EMAILS is read via override
    assert classify("gmail", a("GMAIL_FETCH_EMAILS", "destructiveHint")) == "read"


def test_hint_and_pattern_stronger_wins():
    assert classify("x", a("FOO_DELETE_BAR", "readOnlyHint")) == "delete"
    assert classify("x", a("FOO_GET_BAR", "destructiveHint")) == "delete"
    assert classify("x", a("FOO_GET_BAR", "pay")) == "pay"


def test_unrecognised_hint_falls_through():
    assert classify("x", a("FOO_LIST_BAR", "weird")) == "read"


@pytest.mark.parametrize(
    "name,level",
    [
        ("APP_LIST_THINGS", "read"),
        ("APP_SEARCH_ITEMS", "read"),
        ("APP_FORWARD_MESSAGE", "send"),
        ("APP_INVITE_USER", "send"),
        ("APP_REMOVE_MEMBER", "delete"),
        ("APP_REFUND_ORDER", "pay"),
        ("APP_TRANSFER_FUNDS", "pay"),
        ("APP_UPDATE_RECORD", "write"),
    ],
)
def test_patterns(name, level):
    assert classify("x", a(name)) == level


@pytest.mark.parametrize(
    "name,level",
    [
        ("GMAIL_FETCH_AND_DELETE", "delete"),
        ("APP_GET_AND_SEND", "send"),
        ("APP_CREATE_AND_SEND", "send"),
        ("APP_LIST_AND_CREATE", "write"),
        ("APP_DELETE_AND_REFUND", "pay"),
        ("APP_SEND_AND_DELETE", "delete"),
    ],
)
def test_strongest_wins(name, level):
    assert classify("x", a(name)) == level


def test_word_boundaries():
    # ASSET must not match SET; ADDRESS must not match ADD.
    assert classify("x", a("APP_ASSET_ADDRESS")) == "write"
    assert classify("x", a("APP_ASSET_LISTING")) == "write"


def test_unknown_is_write():
    assert classify("x", a("APP_FROBNICATE")) == "write"
    assert classify("x", a("")) == "write"


def test_missing_config_is_safe(tmp_path):
    assert classify("x", a("GMAIL_SEND_EMAIL"), tmp_path / "nope.yaml") == "send"


def test_multi_tag_hint_and_name_veto():
    from zerolag.connections.provider import ActionInfo
    from zerolag.connections.risk import classify

    multi = ActionInfo(name="X_THING", description="", risk_hint="readOnlyHint,important")
    assert classify("x", multi) == "read"
    veto = ActionInfo(name="X_GET_AND_DELETE", description="", risk_hint="readOnlyHint")
    assert classify("x", veto) == "delete"


SQL = "SUPABASE_BETA_RUN_SQL_QUERY"


def test_call_risk_read_only_sql_is_read():
    assert call_risk("supabase", SQL, "delete", {"ref": "p", "query": "select 1"}) == "read"


@pytest.mark.parametrize(
    "args", [{"query": "delete from t"}, {}, {"query": None}, {"q": "select 1"}]
)
def test_call_risk_other_sql_keeps_the_actions_risk(args):
    assert call_risk("supabase", SQL, "delete", args) == "delete"


def test_call_risk_only_for_listed_sql_actions():
    assert call_risk("gmail", "GMAIL_SEND_EMAIL", "send", {"query": "select 1"}) == "send"


@pytest.mark.parametrize(
    "query,risk",
    [
        ("select 1", "read"),
        ("insert into leads (a) values (1)", "write"),
        ("insert into leads (a) values (1) on conflict (a) do update set a = 2", "write"),
        ("update leads set a = 1 where id = 1", "write"),
        ("update leads set a = 1", "delete"),
        ("drop table leads", "delete"),
    ],
)
def test_call_risk_sql_from_the_parse(query, risk):
    assert call_risk("supabase", SQL, "delete", {"ref": "p", "query": query}) == risk
