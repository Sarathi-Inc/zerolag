import importlib
import importlib.util
import sys
import uuid
from pathlib import Path

import httpx2
import pytest

SKELETON = Path(__file__).resolve().parents[1] / "skeleton"
CONFTEST = Path(__file__).resolve().parents[2] / "conftest.py"


def _load(name: str, path: Path, **kw):
    spec = importlib.util.spec_from_file_location(name, path, **kw)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_c = _load("templates_conftest_retry", CONFTEST)
_pkg = f"agent_{uuid.uuid4().hex}"
_init = SKELETON / "app" / "__init__.py"
_load(_pkg, _init, submodule_search_locations=[str(_init.parent)])
model_mod = importlib.import_module(f"{_pkg}.model")
retry = importlib.import_module(f"{_pkg}.retry")
ModelError, Model, Usage = model_mod.ModelError, model_mod.Model, model_mod.Usage


def make(replies, max_retries=0):
    fake = _c.FakeModel(replies=list(replies))
    http = httpx2.AsyncClient(transport=httpx2.MockTransport(fake.handler))
    return fake, Model("m", "k", "http://gw.test", http, max_retries=max_retries)


async def call(model):
    return await model.complete("sys", [{"role": "user", "content": "hi"}])


@pytest.mark.parametrize(
    ("status", "expected"),
    [(429, True), (500, True), (503, True), (400, False), (401, False), (403, False)],
)
async def test_retryable_statuses(status, expected):
    _, model = make([(status, "nope", {})])
    with pytest.raises(ModelError) as e:
        await call(model)
    assert e.value.status_code == status
    assert e.value.retryable is expected


async def test_retries_then_succeeds():
    fake, model = make([(529, "overloaded", {}), (529, "overloaded", {}), "done"])
    sleeps: list[float] = []

    async def sleep(s: float) -> None:
        sleeps.append(s)

    blocks, _, _ = await retry.with_model_retries(lambda: call(model), sleep=sleep)
    assert blocks[0]["text"] == "done"
    assert len(fake.requests) == 3
    assert 1.6 <= sleeps[0] <= 2.4
    assert 3.2 <= sleeps[1] <= 4.8
    assert len(sleeps) == 2


async def test_never_retries_400():
    fake, model = make([(400, "bad", {}), "never"])

    async def sleep(s: float) -> None:
        raise AssertionError("slept")

    with pytest.raises(ModelError):
        await retry.with_model_retries(lambda: call(model), sleep=sleep)
    assert len(fake.requests) == 1


async def test_never_retries_cap_refusal():
    sentence = "Your daily limit is used up."
    fake, model = make([(429, sentence, {"x-should-retry": "false"}), "never"])

    async def sleep(s: float) -> None:
        raise AssertionError("slept")

    with pytest.raises(ModelError) as e:
        await retry.with_model_retries(lambda: call(model), sleep=sleep)
    assert len(fake.requests) == 1
    assert e.value.retryable is False
    assert sentence in str(e.value)


async def test_gives_up_after_five_attempts():
    fake, model = make([(503, "down", {})] * 6)

    async def sleep(s: float) -> None:
        pass

    with pytest.raises(ModelError):
        await retry.with_model_retries(lambda: call(model), sleep=sleep)
    assert len(fake.requests) == 5


async def test_connection_errors_are_retryable_without_status():
    def boom(request):
        raise httpx2.ConnectError("no route", request=request)

    http = httpx2.AsyncClient(transport=httpx2.MockTransport(boom))
    model = Model("m", "k", "http://gw.test", http, max_retries=0)
    with pytest.raises(ModelError) as e:
        await call(model)
    assert e.value.retryable is True
    assert e.value.status_code is None


def test_no_text_is_not_retryable():
    with pytest.raises(ModelError) as e:
        model_mod.text_of([], "end_turn")
    assert e.value.retryable is False
    assert e.value.status_code is None


async def test_cost_from_header():
    _, model = make(
        [{"text": "ok", "stop_reason": "end_turn", "headers": {"x-zerolag-cost-usd": "0.0123"}}]
    )
    _, usage, _ = await call(model)
    assert usage.cost_usd == 0.0123
    assert usage.cost_known


async def test_cost_from_prices():
    usage = Usage(1000, 100)
    prices = {"input_per_mtok": 3, "output_per_mtok": 15}
    assert retry.cost_of(usage, prices) == pytest.approx(0.0045)
    assert retry.cost_of(usage, None) == 0.0
    assert retry.cost_of(Usage(1, 1, cost_usd=0.5), prices) == 0.5


def test_usage_add_treats_none_as_unknown():
    total = Usage(1, 1, cost_usd=0.5) + Usage(1, 1, cost_known=False)
    assert total.cost_usd == 0.5
    assert total.cost_known is False
    both = Usage(1, 1, cost_usd=0.5) + Usage(1, 1, cost_usd=0.25)
    assert both.cost_usd == 0.75
    assert both.cost_known is True
