"""The tools a downloaded agent runs itself (`templates/_shared/tools`, rendered into every
package as `app/zltools/`) are copies of Zerolag's own. These tests keep them identical
(the drift test) and run Zerolag's own safety fixtures against the copies.

The drift test compares, per vendored module, the AST of every function and class and of
every other module-level statement against `services/zerolag/zerolag/tools/<same>.py`,
ignoring only the module docstring. Imports are compared too, in order, after normalising
Zerolag's absolute ones to the copy's relative ones (`zerolag.tools.<m>` -> `.<m>`,
`zerolag.tools.web` -> `.web_safe`, `zerolag.config` -> `.config`). The expected names are
listed here, so a function added on either side fails until it is copied and listed.
"""

import ast
import importlib.util
import os
import shutil
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SHARED = ROOT / "templates" / "_shared"
VENDORED = SHARED / "tools"
ZEROLAG_TOOLS = ROOT / "services" / "zerolag" / "zerolag" / "tools"
ZEROLAG_TESTS = ROOT / "services" / "zerolag" / "tests"

# vendored file -> Zerolag original
SOURCES = {
    "public_fetch.py": "public_fetch.py",
    "calc.py": "calc.py",
    "clock.py": "clock.py",
    "web_safe.py": "web.py",
    "extract_pool.py": "extract_pool.py",
    "extract_worker.py": "extract_worker.py",
    "search.py": "search.py",
    "registry.py": "registry.py",
    "knowledge_local.py": "knowledge_local.py",
    "skills_local.py": "skills_local.py",
}
# Package-only files (no Zerolag original): the package marker and the Settings shim.
LOCAL = {"__init__.py", "config.py"}

EXPECTED: dict[str, set[str]] = {
    "public_fetch.py": {
        "NotPublic", "FetchFailed", "UnsupportedType", "FetchResult", "_charset",
        "_embedded_v4", "_addr_is_public", "is_public_ip", "system_resolver",
        "default_client_factory", "_check_client", "_ip_literal", "_check_url", "_resolve",
        "_type_matches", "_decoder", "_read_capped", "_one_hop", "public_get",
        "_try_addresses",
    },
    "calc.py": {
        "CalcError", "_bad", "_check", "_sqrt", "_round", "_minmax", "_binop", "_eval",
        "evaluate",
    },
    "clock.py": {"ClockError", "_zone", "datetime_now"},
    "web_safe.py": {
        "_get", "_strip_tags", "_safe_unescape", "_trafilatura_extract", "_decode", "_cap",
        "_StillCompressed", "_looks_compressed", "_extract_page", "_fail", "read_page",
        "fetch_json",
    },
    "extract_pool.py": {
        "_WorkerDied", "_Slot", "_read_frame", "ExtractPool", "_close_transport",
        "_terminate", "get_pool", "shutdown",
    },
    "extract_worker.py": {"_limit_memory", "_cpu_budget", "_write", "_read", "main"},
    "search.py": {
        "SearchProvider", "_client", "_settings", "_text", "_clean", "_json",
        "SearxngProvider", "TavilyProvider", "_try", "search_with_fallback", "_web_search",
    },
    "registry.py": {
        "ToolInputError", "ToolResult", "ToolContext", "ToolDef", "register",
        "validate_input", "_calculator", "_datetime_now",
    },
    "knowledge_local.py": {
        "_Index", "_tokens", "_load", "_index", "_bm25", "_similarities", "_cosine",
        "cosine_floor", "_fuse",
        "default_embedder", "search_snapshot", "pack_snapshot", "snapshot_dir",
        "_knowledge_search",
    },
    "skills_local.py": {"specs", "section", "load", "_dir", "_block", "_listed", "_find", "use", "file"},
}  # fmt: skip

_DEFS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _body(path: Path) -> list[ast.stmt]:
    """The module's statements, without imports and the docstring."""
    tree = ast.parse(path.read_text())
    out = []
    for i, node in enumerate(tree.body):
        if isinstance(node, ast.Import | ast.ImportFrom):
            continue
        if i == 0 and isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            continue  # the module docstring
        out.append(node)
    return out


# Zerolag module -> the vendored module it becomes (relative to the package).
_RENAMED = {"web": "web_safe"}


def _relative(node: ast.ImportFrom) -> ast.ImportFrom:
    """A Zerolag `from zerolag.tools[.m] import …` / `from zerolag.config import …` as the
    copy writes it (`from .[m] import …`); any other import unchanged."""
    module = node.module or ""
    if node.level == 0 and (module == "zerolag.tools" or module.startswith("zerolag.tools.")):
        rest = module.removeprefix("zerolag.tools").lstrip(".")
        return ast.ImportFrom(module=_RENAMED.get(rest, rest) or None, names=node.names, level=1)
    if node.level == 0 and module == "zerolag.config":
        return ast.ImportFrom(module="config", names=node.names, level=1)
    return node


def imports(path: Path) -> list[str]:
    """The module-level imports, in order, normalised to the copy's relative form."""
    out = []
    for node in ast.parse(path.read_text()).body:
        if isinstance(node, ast.ImportFrom):
            out.append(ast.dump(_relative(node)))
        elif isinstance(node, ast.Import):
            out.append(ast.dump(node))
    return out


def definitions(path: Path) -> dict[str, str]:
    return {n.name: ast.dump(n) for n in _body(path) if isinstance(n, _DEFS)}


def module_statements(path: Path) -> list[str]:
    return [ast.dump(n) for n in _body(path) if not isinstance(n, _DEFS)]


def drift(vendored: Path, original: Path, expected: set[str]) -> list[str]:
    """What differs between a vendored copy and its original: [] when they match."""
    mine, theirs = definitions(vendored), definitions(original)
    problems = []
    for side, defs in (("the copy", mine), ("Zerolag", theirs)):
        for name in sorted(set(defs) - expected):
            problems.append(f"{name} is in {side} but not in the expected list")
        for name in sorted(expected - set(defs)):
            problems.append(f"{name} is missing from {side}")
    for name in sorted(set(mine) & set(theirs)):
        if mine[name] != theirs[name]:
            problems.append(f"{name} differs from Zerolag's")
    if module_statements(vendored) != module_statements(original):
        problems.append("module-level statements (constants, registrations) differ")
    if imports(vendored) != imports(original):
        problems.append("imports differ")
    return problems


@pytest.mark.parametrize("name", sorted(SOURCES))
def test_vendored_module_matches_zerolag(name: str) -> None:
    assert drift(VENDORED / name, ZEROLAG_TOOLS / SOURCES[name], EXPECTED[name]) == []


def test_vendored_file_list_is_complete() -> None:
    files = {p.name for p in VENDORED.iterdir() if p.is_file()}
    assert files == set(SOURCES) | LOCAL
    assert set(EXPECTED) == set(SOURCES)
    # Every Zerolag tool module is vendored, except the server-only ones.
    server_only = {"__init__.py", "models.py", "routes.py"}
    originals = {p.name for p in ZEROLAG_TOOLS.glob("*.py")} - server_only
    assert originals == set(SOURCES.values())


def test_vendored_copies_have_no_zerolag_imports() -> None:
    for path in VENDORED.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                assert not any(a.name.split(".")[0] == "zerolag" for a in node.names), path
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                assert (node.module or "").split(".")[0] != "zerolag", path


def test_the_package_registers_every_tool() -> None:
    tree = ast.parse((VENDORED / "__init__.py").read_text())
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
    assert {"search", "web_safe", "knowledge_local"} <= imported


# ---- the drift test itself catches drift ----


def test_drift_catches_a_changed_function_body(tmp_path: Path) -> None:
    copy = tmp_path / "public_fetch.py"
    text = (VENDORED / "public_fetch.py").read_text()
    assert "        or ip.is_loopback\n" in text
    copy.write_text(text.replace("        or ip.is_loopback\n", "", 1))
    problems = drift(copy, ZEROLAG_TOOLS / "public_fetch.py", EXPECTED["public_fetch.py"])
    assert problems == ["_addr_is_public differs from Zerolag's"]


def test_drift_catches_a_changed_constant(tmp_path: Path) -> None:
    copy = tmp_path / "web_safe.py"
    text = (VENDORED / "web_safe.py").read_text()
    copy.write_text(text.replace("EXTRACT_HTML_BYTES = 1024 * 1024", "EXTRACT_HTML_BYTES = 9", 1))
    problems = drift(copy, ZEROLAG_TOOLS / "web.py", EXPECTED["web_safe.py"])
    assert problems == ["module-level statements (constants, registrations) differ"]


def test_drift_catches_a_function_added_on_either_side(tmp_path: Path) -> None:
    extra = "\n\ndef _new_helper():\n    return 1\n"
    copy = tmp_path / "calc.py"
    copy.write_text((VENDORED / "calc.py").read_text() + extra)
    original = ZEROLAG_TOOLS / "calc.py"
    assert drift(copy, original, EXPECTED["calc.py"]) == [
        "_new_helper is in the copy but not in the expected list"
    ]
    zerolag_copy = tmp_path / "zerolag_calc.py"
    zerolag_copy.write_text(original.read_text() + extra)
    assert drift(VENDORED / "calc.py", zerolag_copy, EXPECTED["calc.py"]) == [
        "_new_helper is in Zerolag but not in the expected list"
    ]


def _without_docstring(text: str) -> str:
    return text[text.index('"""', 3) + 3 :]


def test_the_module_docstring_is_ignored(tmp_path: Path) -> None:
    copy = tmp_path / "clock.py"
    copy.write_text(
        '"""Another docstring."""' + _without_docstring((VENDORED / "clock.py").read_text())
    )
    assert drift(copy, ZEROLAG_TOOLS / "clock.py", EXPECTED["clock.py"]) == []


def test_normalised_imports_match() -> None:
    assert imports(ZEROLAG_TOOLS / "web.py") == imports(VENDORED / "web_safe.py")
    assert "from .config import Settings" in (VENDORED / "search.py").read_text()


def test_drift_catches_a_changed_import(tmp_path: Path) -> None:
    copy = tmp_path / "web_safe.py"
    text = (VENDORED / "web_safe.py").read_text()
    old = "from .public_fetch import (\n    BAD_ENCODING,\n"
    assert old in text
    # Same names, but from somewhere else: the bodies still match, the imports don't.
    copy.write_text(
        text.replace(old, "from .elsewhere import BAD_ENCODING\nfrom .public_fetch import (\n", 1)
    )
    assert drift(copy, ZEROLAG_TOOLS / "web.py", EXPECTED["web_safe.py"]) == ["imports differ"]


def test_drift_catches_a_stray_import(tmp_path: Path) -> None:
    copy = tmp_path / "clock.py"
    text = (VENDORED / "clock.py").read_text()
    rest = _without_docstring(text)
    copy.write_text(text[: len(text) - len(rest)] + "\nimport os  # noqa: F401\n" + rest)
    assert drift(copy, ZEROLAG_TOOLS / "clock.py", EXPECTED["clock.py"]) == ["imports differ"]


# ---- Zerolag's own public_get fixtures, against the vendored copy ----


def _load(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _vendored_package(dest: Path) -> str:
    """Copy the vendored tools to `dest/zltools_<n>` and import it; returns the name."""
    name = f"zltools_{uuid.uuid4().hex[:8]}"
    shutil.copytree(VENDORED, dest / name, ignore=shutil.ignore_patterns("__pycache__"))
    return name


ZL_FETCH_TESTS = _load(ZEROLAG_TESTS / "test_tools_public_fetch.py", "zerolag_fetch_fixtures")


def _params(test: Any) -> list[Any]:
    """The values a Zerolag test is parametrized with, read from its own marker."""
    (mark,) = [m for m in test.pytestmark if m.name == "parametrize"]
    return list(mark.args[1])


@pytest.fixture(scope="module")
def zltools(tmp_path_factory: pytest.TempPathFactory) -> Any:
    base = tmp_path_factory.mktemp("vendored")
    name = _vendored_package(base)
    sys.path.insert(0, str(base))
    try:
        yield importlib.import_module(f"{name}.public_fetch")
    finally:
        sys.path.remove(str(base))


@pytest.mark.parametrize("ip", ZL_FETCH_TESTS.PRIVATE)
async def test_vendored_public_get_refuses_zerolags_private_dns_answers(zltools, ip):
    resolver = ZL_FETCH_TESTS.fake_resolver({"evil.example": [ip]})
    factory = ZL_FETCH_TESTS.mock_factory(ZL_FETCH_TESTS.html_ok)
    with pytest.raises(zltools.NotPublic) as e:
        await zltools.public_get(
            "https://evil.example/", resolver=resolver, client_factory=factory,
            max_bytes=1_000_000, timeout_s=5, accept=("text/html",),
        )  # fmt: skip
    assert str(e.value) == zltools.NOT_PUBLIC
    assert factory.seen == []
    assert zltools.is_public_ip(ip) is False


@pytest.mark.parametrize("ip", _params(ZL_FETCH_TESTS.test_private_ip_literals_are_refused))
async def test_vendored_public_get_refuses_zerolags_private_literals(zltools, ip):
    factory = ZL_FETCH_TESTS.mock_factory(ZL_FETCH_TESTS.html_ok)
    with pytest.raises(zltools.NotPublic):
        await zltools.public_get(
            f"http://{ip}/", resolver=ZL_FETCH_TESTS.fake_resolver({}), client_factory=factory,
            max_bytes=1_000_000, timeout_s=5, accept=("text/html",),
        )  # fmt: skip
    assert factory.seen == []


@pytest.mark.parametrize("url", _params(ZL_FETCH_TESTS.test_hostname_scheme_and_port_rules))
async def test_vendored_public_get_refuses_zerolags_host_scheme_and_port_rules(zltools, url):
    public = ZL_FETCH_TESTS.PUBLIC_V4
    resolver = ZL_FETCH_TESTS.fake_resolver(
        {"localhost": [public], "api": [public], "x.internal": [public]}
    )
    factory = ZL_FETCH_TESTS.mock_factory(ZL_FETCH_TESTS.html_ok)
    with pytest.raises(zltools.NotPublic):
        await zltools.public_get(
            url, resolver=resolver, client_factory=factory,
            max_bytes=1_000_000, timeout_s=5, accept=("text/html",),
        )  # fmt: skip
    assert factory.seen == [] and resolver.calls == []


# ---- Zerolag's bomb and attribute memory tests, against the vendored copy ----

ZL_MEMORY = _load(ZEROLAG_TESTS / "test_tools_web_memory.py", "zerolag_memory_fixtures")


def _vendored_child(package_parent: Path, name: str) -> str:
    """Zerolag's memory-test child script, importing the vendored copy instead."""
    child = ZL_MEMORY.CHILD
    for old, new in (
        ("from zerolag.tools.registry import ToolContext", f"from {name}.registry import ToolContext"),
        ("from zerolag.tools import web\n", f"from {name} import web_safe as web\n"),
        ("from zerolag.tools import extract_pool", f"from {name} import extract_pool"),
    ):  # fmt: skip
        assert old in child, old
        child = child.replace(old, new)
    assert "zerolag." not in child
    return f"import sys; sys.path.insert(0, {str(package_parent)!r})\n" + child


def _run_child(script: str, mode: str, limit_mb: float) -> str:
    """Run the child in its own process under an RSS watchdog (it and its workers) and a
    wall-clock limit, as Zerolag's own memory tests do."""
    env = {k: v for k, v in os.environ.items() if not k.endswith("_PROXY")}
    child = subprocess.Popen(
        [sys.executable, "-c", script, mode],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=env,
    )
    start = time.monotonic()
    try:
        while child.poll() is None:
            if ZL_MEMORY._rss_mb(child.pid) > limit_mb:
                child.kill()
                pytest.fail(f"{mode}: child RSS passed {limit_mb} MB")
            if time.monotonic() - start > ZL_MEMORY.WALL_LIMIT_S:
                child.kill()
                pytest.fail(f"{mode}: child ran longer than {ZL_MEMORY.WALL_LIMIT_S} s")
            time.sleep(0.05)
    finally:
        if child.poll() is None:
            child.kill()
    output = child.stdout.read()
    assert child.returncode == 0, output
    return next(ln for ln in output.splitlines() if ln.startswith("RESULT"))


@pytest.fixture(scope="module")
def child_script(tmp_path_factory: pytest.TempPathFactory) -> str:
    base = tmp_path_factory.mktemp("vendored_memory")
    return _vendored_child(base, _vendored_package(base))


@pytest.mark.parametrize(
    "mode", ["double-labelled-gzip", "gzip-as-identity", "zlib-as-identity", "zstd-magic"]
)
def test_vendored_read_page_refuses_compression_bombs_with_bounded_memory(child_script, mode):
    line = _run_child(child_script, mode, ZL_MEMORY.RSS_LIMIT_MB)
    assert line.startswith(f"RESULT False {ZL_MEMORY.BAD}"), line


@pytest.mark.parametrize("mode", ["million-attrs", "million-attr-pairs", "unclosed-tags"])
def test_vendored_read_page_keeps_attribute_heavy_pages_small(child_script, mode):
    line = _run_child(child_script, mode, 150)
    assert line.startswith("RESULT True None"), line


# ---- the downloaded package ----

REPO_COMPOSE = yaml.safe_load((ROOT / "docker-compose.yml").read_text())


@pytest.mark.parametrize("template", ["chat", "io"])
def test_rendered_package_has_the_tools_and_a_compose_file(template: str) -> None:
    from zerolag.builder.prd import PrdView
    from zerolag.generate import templates

    conftest = _load(ROOT / "templates" / "conftest.py", "templates_conftest_vendored")
    prd = PrdView.model_validate({**conftest.PRD, "template": template, "tools": ["web_search"]})
    files = templates.render(prd, {})
    for path in VENDORED.glob("*.py"):
        assert files[f"app/zltools/{path.name}"] == path.read_text(), path.name
    assert files["searxng/settings.yml"] == (ROOT / "deploy/searxng/settings.yml").read_text()
    compose = yaml.safe_load(files["docker-compose.yml"])
    agent, searxng = compose["services"]["agent"], compose["services"]["searxng"]
    assert agent["build"] == "."
    assert "searxng" in agent["depends_on"]
    want = REPO_COMPOSE["services"]["searxng"]
    assert searxng["image"] == want["image"]
    assert searxng["entrypoint"] == want["entrypoint"]
    assert searxng["environment"] == want["environment"]
    assert searxng["volumes"] == ["./searxng/settings.yml:/etc/searxng/settings.yml:ro"]
    assert searxng["healthcheck"] == want["healthcheck"]
    assert "ports" not in searxng  # internal only, as on Zerolag
    assert agent["ports"] == ["127.0.0.1:8000:8000"]  # this machine only, by default
    for doc in (files[".env.example"], files["README.md"]):
        for var in ("ZEROLAG_TOOLS_URL", "SEARCH_PROVIDER", "SEARXNG_URL", "TAVILY_API_KEY"):
            assert var in doc, var


def _lock_version(name: str) -> str:
    text = (ROOT / "uv.lock").read_text()
    block = text.split(f'\nname = "{name}"\n', 1)[1]
    return block.split('version = "', 1)[1].split('"', 1)[0]


def _dependencies(template: str, knowledge: bool) -> list[str]:
    import tomllib

    import jinja2

    text = (ROOT / "templates" / template / "skeleton/pyproject.toml.j2").read_text()
    rendered = jinja2.Template(text, undefined=jinja2.StrictUndefined, keep_trailing_newline=True)
    return tomllib.loads(rendered.render(knowledge=knowledge))["project"]["dependencies"]


@pytest.mark.parametrize("template", ["chat", "io"])
def test_package_pins_the_tools_dependencies_to_the_lockfile(template: str) -> None:
    deps = _dependencies(template, knowledge=False)
    for name in ("httpx", "httpcore", "trafilatura", "lxml"):
        assert f"{name}=={_lock_version(name)}" in deps, name
    names = {d.split("[")[0].split(">")[0].split("=")[0].split("<")[0] for d in deps}
    assert "jsonschema" in names
    assert not names & {"numpy", "fastembed"}


@pytest.mark.parametrize("template", ["chat", "io", "task"])
def test_knowledge_packages_pin_numpy_and_fastembed_to_the_lockfile(template: str) -> None:
    plain, deps = _dependencies(template, False), _dependencies(template, True)
    assert deps[: len(plain)] == plain
    assert deps[len(plain) :] == [f"{n}=={_lock_version(n)}" for n in ("numpy", "fastembed")]


def test_the_settings_shim_has_exactly_what_the_vendored_search_reads() -> None:
    """search.py reads `settings.<x>` / `_settings(ctx).<x>`; config.Settings is the
    package's stand-in for Zerolag's Settings, plus `search_provider` (read by app/tools.py)."""
    import dataclasses

    tree = ast.parse((VENDORED / "search.py").read_text())
    read = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Attribute):
            continue
        base = node.value
        if (
            isinstance(base, ast.Name)
            and base.id == "settings"
            or (
                isinstance(base, ast.Call)
                and isinstance(base.func, ast.Name)
                and base.func.id == "_settings"
            )
        ):
            read.add(node.attr)
    assert read == {"searxng_url", "tavily_api_key", "tavily_cost_usd"}
    config = _load(VENDORED / "config.py", "zltools_config_shim")
    fields = {f.name for f in dataclasses.fields(config.Settings)}
    assert fields == read | {"search_provider"}
    shim = config.Settings()
    assert shim.tavily_api_key.get_secret_value() == ""
    assert "tvly" not in repr(config.Settings(tavily_api_key=config.Secret("tvly-x")))


def test_vendored_searxng_settings_match_zerolags() -> None:
    assert (SHARED / "searxng" / "settings.yml").read_text() == (
        ROOT / "deploy/searxng/settings.yml"
    ).read_text()
