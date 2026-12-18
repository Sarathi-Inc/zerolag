from zerolag.connections.scopes import (
    UNSCOPED,
    Option,
    Scope,
    blocked_reason,
    covered,
    options,
    recipients,
    rule_sentence,
)

SQL = "SUPABASE_BETA_RUN_SQL_QUERY"
SEND = "GMAIL_SEND_EMAIL"


def sql(q: str, ref: str | None = "p1") -> dict:
    return {"query": q} if ref is None else {"ref": ref, "query": q}


def test_recipients_are_normalised():
    args = {
        "recipient_email": "Alice <ALICE@Acme.com>",
        "cc": "b@acme.com, ",
        "bcc": [],
        "extra_recipients": ["c@acme.com", "alice@acme.com"],
    }
    assert recipients("gmail", SEND, args) == (
        "email",
        ["alice@acme.com", "b@acme.com", "c@acme.com"],
    )


def test_no_recipients_is_none():
    assert recipients("gmail", SEND, {"recipient_email": "  ", "cc": []}) is None
    assert recipients("notion", "NOTION_CREATE_NOTION_PAGE", {"x": 1}) is None


def test_an_invalid_address_never_matches_and_offers_nothing():
    args = {"recipient_email": "not-an-address"}
    assert options("gmail", SEND, "send", args) == []
    assert blocked_reason("gmail", SEND, "send", args) == UNSCOPED
    assert not covered([Scope("recipients", {"domain": "acme.com"})], "gmail", SEND, args)


def test_sql_options():
    ins = options("supabase", SQL, "write", sql("insert into leads (a) values (1)"))
    assert ins == [
        Option(
            "default",
            "Always allow inserts into leads",
            [Scope("sql", {"project": "p1", "statement": "insert", "table": "public.leads"})],
        )
    ]
    upd = options("supabase", SQL, "write", sql("update leads set a = 1 where id = 2"))
    assert upd[0].sentence == "Always allow updates to rows in leads"
    ups = options(
        "supabase",
        SQL,
        "write",
        sql("insert into leads (id) values (1) on conflict (id) do update set id = 2"),
    )
    assert ups[0].sentence == "Always allow inserts and updates to rows in leads"
    assert [s.data["statement"] for s in ups[0].scopes] == ["insert", "update"]
    assert options("supabase", SQL, "write", sql("insert into leads (a) values (1)", None)) == []
    assert options("supabase", SQL, "delete", sql("delete from leads where id = 1")) == []


def test_sql_blocked_reasons():
    assert blocked_reason("supabase", SQL, "delete", sql("delete from leads")) == "Deletes rows."
    assert blocked_reason("supabase", SQL, "write", sql("insert into leads (a) values (1)")) is None


def test_email_options():
    two = options("gmail", SEND, "send", {"recipient_email": "a@acme.com", "cc": ["b@acme.com"]})
    assert [(o.choice, o.sentence) for o in two] == [
        ("exact", "Always allow emails to a@acme.com, b@acme.com"),
        ("domain", "Always allow emails to anyone at acme.com"),
    ]
    assert len(two[0].scopes) == 2
    free = options("gmail", SEND, "send", {"recipient_email": "x@gmail.com"})
    assert [o.choice for o in free] == ["exact"]
    mixed = options("gmail", SEND, "send", {"recipient_email": "a@acme.com", "cc": ["b@other.io"]})
    assert [o.choice for o in mixed] == ["exact"]


def test_slack_and_calendar_options():
    slack = options("slack", "SLACK_SEND_MESSAGE", "send", {"channel": "#C1", "text": "hi"})
    assert [(o.choice, o.sentence) for o in slack] == [
        ("exact", "Always allow messages to channel c1")
    ]
    cal = options(
        "googlecalendar", "GOOGLECALENDAR_CREATE_EVENT", "send", {"attendees": ["a@acme.com"]}
    )
    assert cal[1].sentence == "Always allow events with anyone at acme.com"


def test_unscoped_sends_and_floor():
    quick = {"text": "lunch with bob@x.com"}
    assert options("googlecalendar", "GOOGLECALENDAR_QUICK_ADD", "send", quick) == []
    assert blocked_reason("googlecalendar", "GOOGLECALENDAR_QUICK_ADD", "send", quick) == UNSCOPED
    assert options("someapp", "SOMEAPP_SEND_THING", "send", {"to": "a@b.c"}) == []
    assert options("gmail", "GMAIL_MOVE_TO_TRASH", "delete", {}) == []
    assert options("stripe", "STRIPE_CREATE_REFUND", "pay", {}) == []


def test_draft_sends_follow_email_rules():
    assert options("gmail", "GMAIL_SEND_DRAFT", "send", {"draft_id": "d1"}) == []
    assert "email rules" in (blocked_reason("gmail", "GMAIL_SEND_DRAFT", "send", {}) or "")
    rule = [Scope("recipients", {"domain": "acme.com"})]
    args = {"draft_id": "d1"}
    assert covered(rule, "gmail", "GMAIL_SEND_DRAFT", args, found=["Al <al@acme.com>"])
    assert not covered(rule, "gmail", "GMAIL_SEND_DRAFT", args, found=["al@acme.com", "z@evil.com"])
    assert not covered(rule, "gmail", "GMAIL_SEND_DRAFT", args, found=[])
    assert not covered(rule, "gmail", "GMAIL_SEND_DRAFT", args)


def test_plain_write_gets_an_any_rule():
    opts = options("notion", "NOTION_CREATE_NOTION_PAGE", "write", {"title": "x"})
    assert opts == [Option("default", "Always allow notion: create notion page", [Scope("any")])]


def test_sql_matching():
    rule = Scope("sql", {"project": "p1", "statement": "insert", "table": "public.leads"})
    upd = Scope("sql", {"project": "p1", "statement": "update", "table": "public.leads"})
    q = "insert into leads (a) values (1)"
    assert covered([rule], "supabase", SQL, sql(q))
    assert covered([rule], "supabase", SQL, sql("insert into public.leads (a) values (1)"))
    assert not covered([rule], "supabase", SQL, sql(q, "p2"))
    assert not covered([rule], "supabase", SQL, sql(q, None))
    assert not covered([rule], "supabase", SQL, sql('insert into "Leads" (a) values (1)'))
    assert not covered([rule], "supabase", SQL, sql("update leads set a = 1 where id = 1"))
    assert not covered([rule, upd], "supabase", SQL, sql("delete from leads where id = 1"))
    ups = sql("insert into leads (id) values (1) on conflict (id) do update set id = 2")
    assert not covered([rule], "supabase", SQL, ups)
    assert covered([rule, upd], "supabase", SQL, ups)


def test_recipient_matching_needs_every_recipient():
    rules = [
        Scope("recipients", {"domain": "acme.com"}),
        Scope("recipients", {"exact": "x@gmail.com"}),
    ]
    ok = {"recipient_email": "a@acme.com", "cc": ["X@gmail.com"]}
    bad = {"recipient_email": "a@acme.com", "bcc": ["z@evil.com"]}
    assert covered(rules, "gmail", SEND, ok)
    assert not covered(rules, "gmail", SEND, bad)
    assert not covered(rules, "gmail", SEND, {"recipient_email": "a@sub.acme.com"})


def test_any_rule_covers_everything():
    assert covered([Scope("any")], "gmail", SEND, {"recipient_email": "z@evil.com"})


def test_rule_sentences():
    assert (
        rule_sentence(
            "supabase", SQL, Scope("sql", {"statement": "insert", "table": "public.leads"})
        )
        == "Inserts into leads"
    )
    assert (
        rule_sentence("gmail", SEND, Scope("recipients", {"domain": "acme.com"}))
        == "Emails to anyone at acme.com"
    )
    assert rule_sentence("gmail", SEND, Scope("any")) == "Gmail: send email to anyone"
    assert rule_sentence("gmail", "GMAIL_SEND_DRAFT", Scope("any")) == "Gmail: send draft to anyone"
    assert (
        rule_sentence("notion", "NOTION_CREATE_NOTION_PAGE", Scope("any"))
        == "Notion: create notion page"
    )


def test_one_value_never_hides_several_recipients():
    """Review 2026-12-18: separators, header injection and unreadable shapes never match."""
    dom = [Scope("recipients", {"domain": "corp.com"})]
    for v in ["evil@x.com;ok@corp.com", "evil@x.com\r\nBcc:a@corp.com", 'a"@corp.com']:
        assert not covered(dom, "gmail", SEND, {"recipient_email": v}), v
    att = {"attendees": ["a@corp.com", {"emailAddress": "evil@x.com"}, 5]}
    assert not covered(dom, "googlecalendar", "GOOGLECALENDAR_CREATE_EVENT", att)
    assert options("googlecalendar", "GOOGLECALENDAR_CREATE_EVENT", "send", att) == []
    semi = options("gmail", SEND, "send", {"recipient_email": "evil@x.com;ok@corp.com"})
    assert [o.choice for o in semi] == ["exact"]  # both shown, and no domain choice
    assert not covered(
        [Scope("recipients", {"channel": "c1"})],
        "slack",
        "SLACK_SEND_MESSAGE",
        {"channel": "c1 c2"},
    )
