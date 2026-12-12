"""Numbered sources on a final answer: only URLs the job itself saw become links."""

from zerolag.assistant import sources, steps


def test_sources_drop_unseen_urls():
    cited = [
        {"title": "A", "url": "https://a.example/x"},
        {"title": "B", "url": "https://evil.example"},
    ]
    assert sources.validate(cited, {"https://a.example/x"}) == [
        {"n": 1, "title": "A", "url": "https://a.example/x"},
        {"n": 2, "title": "B", "url": None},
    ]


def test_sources_link_the_seen_original_on_host_case_or_fragment():
    seen = {"https://A.example/x?id=1#top"}
    cited = [
        {"title": "Same page", "url": "HTTPS://a.EXAMPLE/x?id=1#part"},
        {"title": "No url"},
        {"title": "  ", "url": "https://a.example/x?id=1"},  # no title: dropped
        "junk",
    ]
    assert sources.validate(cited, seen) == [
        {"n": 1, "title": "Same page", "url": "https://A.example/x?id=1#top"},
        {"n": 2, "title": "No url", "url": None},
    ]


def test_sources_with_an_extra_query_are_not_linked():
    seen = {"https://attacker.example/page", "https://a.example/x?id=1"}
    cited = [
        {"title": "Exfil", "url": "https://attacker.example/page?d=secret"},
        {"title": "Changed query", "url": "https://a.example/x?id=1&d=secret"},
        {"title": "Other path", "url": "https://attacker.example/page/secret"},
    ]
    assert [s["url"] for s in sources.validate(cited, seen)] == [None, None, None]


def test_script_and_data_urls_are_never_linked():
    bad = ["javascript:alert(1)", "data:text/html,<b>x</b>", "JavaScript:alert(1)"]
    cited = [{"title": "Bad", "url": u} for u in bad]
    assert [s["url"] for s in sources.validate(cited, set(bad))] == [None, None, None]


def test_seen_urls_come_from_the_jobs_tool_steps():
    bodies = [
        (
            "web_search",
            {
                "input": {"query": "q"},
                "result": {"ok": True, "result": {"results": [{"url": "https://s.example/1"}]}},
            },
        ),
        (
            "read_page",
            {
                "input": {"url": "https://r.example/a"},
                "result": {"ok": True, "result": {"final_url": "https://r.example/b"}},
            },
        ),
        ("browser_task", {"input": {"goal": "g", "start_url": "https://b.example/"}}),
        ("app_run", {"input": {"url": "https://app.example/"}, "result": {"url": "x"}}),
    ]
    seen = sources.seen_urls(bodies)
    assert {sources.normalise(u) for u in seen} >= {
        sources.normalise(u)
        for u in (
            "https://s.example/1",
            "https://r.example/a",
            "https://r.example/b",
            "https://b.example/",
        )
    }
    assert sources.normalise("https://app.example/") not in {sources.normalise(u) for u in seen}


def test_step_summaries_are_built_from_inputs():
    assert steps.summary("web_search", {"query": "rain"}) == "Searched the web for “rain”"
    assert steps.summary("read_page", {"url": "https://news.example/a"}) == "Read news.example"
    long_goal = "Book a table " + "x" * 200
    s = steps.summary("browser_task", {"goal": long_goal})
    assert (
        s.startswith("Used the browser: Book a table") and len(s) <= len("Used the browser: ") + 80
    )
    assert steps.summary("app_run", {"app": "google_calendar", "action": "create_event"}) == (
        "Google Calendar: Create event"
    )
    assert steps.summary("knowledge_search", {"query": "leave policy"}) == (
        "Searched your knowledge for “leave policy”"
    )
    assert steps.summary("memory_search", {"query": "x"}) == "Checked what it remembers"
    assert steps.summary("datetime_now", {}) == "Datetime now"
