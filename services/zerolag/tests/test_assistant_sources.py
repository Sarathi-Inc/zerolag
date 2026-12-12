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


def test_sources_match_on_scheme_host_and_path_only():
    seen = {"https://A.example/x/#top"}
    cited = [
        {"title": "Same page", "url": "https://a.example/x#part"},
        {"title": "No url"},
        {"title": "  ", "url": "https://a.example/x"},  # no title: dropped
        {"title": "Not http", "url": "javascript:alert(1)"},
        "junk",
    ]
    assert sources.validate(cited, seen) == [
        {"n": 1, "title": "Same page", "url": "https://a.example/x#part"},
        {"n": 2, "title": "No url", "url": None},
        {"n": 3, "title": "Not http", "url": None},
    ]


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
