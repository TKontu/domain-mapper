"""Tests for the per-run LLM spend cap (LB-01); fake inner LLMs, no network."""

from __future__ import annotations

import json
import math
import os
from collections.abc import Iterator, Mapping
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import adapters.llm as llm_module
from adapters.llm import (
    AnthropicLLM,
    BudgetedLLM,
    HttpResponse,
    LlmBudgetExceeded,
    LlmError,
    LlmResult,
    LlmSchemaError,
    OpenAICompatibleLLM,
    build_llm,
)
from core.config import Settings
from core.llm_calls import LlmCall
from core.runs import Run, create_all

PROMPT = "classify the neutral widget page"


class CostLLM:
    model = "fake-cost"

    def __init__(self, cost: float) -> None:
        self.cost = cost
        self.calls = 0

    def complete(
        self,
        prompt: str,
        *,
        purpose: str,
        run_id: int,
        json_schema: Mapping[str, object] | None = None,
    ) -> LlmResult:
        self.calls += 1
        return LlmResult(
            text="{}", parsed=None, tokens_in=1, tokens_out=1, cost=self.cost, cache_hit=False
        )


def call(llm: BudgetedLLM) -> LlmResult:
    return llm.complete(PROMPT, purpose="screen", run_id=1)


def test_refuses_once_spent_reaches_budget_without_calling_inner() -> None:
    inner = CostLLM(0.4)
    llm = BudgetedLLM(inner, 1.0)
    for _ in range(3):
        call(llm)
    assert inner.calls == 3
    assert llm.spent == pytest.approx(1.2)
    with pytest.raises(LlmBudgetExceeded) as info:
        call(llm)
    assert inner.calls == 3
    assert isinstance(info.value, LlmError)
    message = str(info.value)
    assert "1.2" in message and "1.0" in message
    assert PROMPT not in message and "widget" not in message


def test_zero_cost_calls_are_never_refused_even_at_zero_budget() -> None:
    inner = CostLLM(0.0)
    llm = BudgetedLLM(inner, 0.0)
    for _ in range(50):
        call(llm)
    assert inner.calls == 50


def test_model_is_the_inner_model() -> None:
    assert BudgetedLLM(CostLLM(0.0), 1.0).model == "fake-cost"


@pytest.mark.parametrize("budget", [-0.01, math.nan, math.inf])
def test_invalid_budget_is_rejected(budget: float) -> None:
    with pytest.raises(ValueError):
        BudgetedLLM(CostLLM(0.0), budget)


def test_build_llm_wraps_only_when_budget_given() -> None:
    engine = sa.create_engine("sqlite://")
    settings = Settings()
    plain = build_llm(settings, "local", db=engine)
    assert isinstance(plain, OpenAICompatibleLLM)
    budgeted = build_llm(settings, "local", db=engine, budget_usd=2.5)
    assert isinstance(budgeted, BudgetedLLM)
    assert budgeted.budget_usd == 2.5
    assert isinstance(budgeted.inner, OpenAICompatibleLLM)


class FakeTransport:
    """Records each request and returns queued responses in order."""

    def __init__(self, *responses: HttpResponse) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes,
        timeout: float,
    ) -> HttpResponse:
        self.calls.append({"url": url, "headers": dict(headers), "body": body, "timeout": timeout})
        if not self.responses:
            raise AssertionError("unexpected request")
        return self.responses.pop(0)


def openai_response(tokens_in: int, tokens_out: int) -> HttpResponse:
    payload = {
        "choices": [{"message": {"role": "assistant", "content": "{}"}}],
        "usage": {"prompt_tokens": tokens_in, "completion_tokens": tokens_out},
    }
    return HttpResponse(status=200, body=json.dumps(payload).encode("utf-8"))


def anthropic_response(tokens_in: int, tokens_out: int) -> HttpResponse:
    payload = {
        "content": [{"type": "text", "text": "{}"}],
        "usage": {"input_tokens": tokens_in, "output_tokens": tokens_out},
    }
    return HttpResponse(status=200, body=json.dumps(payload).encode("utf-8"))


@pytest.fixture()
def engine() -> Iterator[Engine]:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    create_all(engine)
    with Session(engine) as session, session.begin():
        session.add(Run(stage="screen"))
    yield engine
    engine.dispose()


def call_rows(engine: Engine) -> list[LlmCall]:
    with Session(engine) as session:
        return list(session.scalars(sa.select(LlmCall).order_by(LlmCall.id)).all())


def test_local_rates_reach_the_result_and_the_llm_call_row(engine: Engine) -> None:
    transport = FakeTransport(openai_response(1_000_000, 500_000))
    settings = Settings(
        cloud_spend_ledger=os.devnull, local_cost_per_mtok_in=2.0, local_cost_per_mtok_out=4.0
    )

    llm = build_llm(settings, "local", db=engine, transport=transport)
    result = llm.complete(PROMPT, purpose="screen", run_id=1)

    assert result.cost == pytest.approx(4.0)
    rows = call_rows(engine)
    assert len(rows) == 1
    assert rows[0].tokens_in == 1_000_000
    assert rows[0].tokens_out == 500_000
    assert rows[0].cost == pytest.approx(4.0)


def test_cloud_uses_its_own_rate_pair_not_the_local_one(engine: Engine) -> None:
    transport = FakeTransport(anthropic_response(1_000_000, 500_000))
    settings = Settings(
        cloud_api_key="test-key",
        cloud_spend_ledger=os.devnull,
        local_cost_per_mtok_in=9.0,
        local_cost_per_mtok_out=9.0,
        cloud_cost_per_mtok_in=3.0,
        cloud_cost_per_mtok_out=1.0,
    )

    llm = build_llm(settings, "cloud", db=engine, transport=transport)
    assert isinstance(llm, AnthropicLLM)
    result = llm.complete(PROMPT, purpose="screen", run_id=1)

    assert result.cost == pytest.approx(3.5)
    assert call_rows(engine)[0].cost == pytest.approx(3.5)


def test_budget_refuses_the_second_call_now_that_cost_is_known(engine: Engine) -> None:
    # 2M in / 1M out at 2.0/4.0 USD per million tokens is 8.0 USD for one call,
    # so a 5.0 USD budget is already spent when the second call is attempted.
    transport = FakeTransport(openai_response(2_000_000, 1_000_000))
    settings = Settings(
        cloud_spend_ledger=os.devnull, local_cost_per_mtok_in=2.0, local_cost_per_mtok_out=4.0
    )

    llm = build_llm(settings, "local", db=engine, transport=transport, budget_usd=5.0)
    assert isinstance(llm, BudgetedLLM)
    first = llm.complete(PROMPT, purpose="screen", run_id=1)
    assert first.cost == pytest.approx(8.0)
    assert llm.spent == pytest.approx(8.0)

    with pytest.raises(LlmBudgetExceeded):
        llm.complete(PROMPT, purpose="screen", run_id=1)

    assert len(transport.calls) == 1
    assert len(call_rows(engine)) == 1


def test_cloud_budget_refuses_the_second_call_per_run(engine: Engine) -> None:  # CO-03
    # 1M in / 1M out at 3.0/1.0 USD per million is 4.0 USD, over a 2.0 USD cloud run budget.
    transport = FakeTransport(anthropic_response(1_000_000, 1_000_000))
    settings = Settings(
        cloud_api_key="test-key",
        cloud_cost_per_mtok_in=3.0,
        cloud_cost_per_mtok_out=1.0,
        cloud_spend_ledger=os.devnull,
    )

    llm = build_llm(settings, "cloud", db=engine, transport=transport, budget_usd=2.0)
    assert isinstance(llm, BudgetedLLM)
    assert isinstance(llm.inner, AnthropicLLM)
    assert llm.complete(PROMPT, purpose="screen", run_id=1).cost == pytest.approx(4.0)

    with pytest.raises(LlmBudgetExceeded):
        llm.complete(PROMPT, purpose="screen", run_id=1)

    assert len(transport.calls) == 1
    assert len(call_rows(engine)) == 1


def test_concurrent_calls_sum_spent_exactly() -> None:  # LM-04
    import threading
    import time

    class SlowCost(CostLLM):
        def complete(self, prompt: str, **kwargs: Any) -> LlmResult:  # type: ignore[override]
            time.sleep(0.001)
            return super().complete(prompt, **kwargs)

    wrapper = BudgetedLLM(SlowCost(0.001), budget_usd=1000.0)
    threads = [
        threading.Thread(
            target=lambda: [wrapper.complete(PROMPT, purpose="screen", run_id=1) for _ in range(50)]
        )
        for _ in range(8)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert math.isclose(wrapper.spent, 400 * 0.001)
    assert hasattr(wrapper.spend, "_lock")


# --- LB-03: billed calls that raise count, and wrappers can share one counter ------------------

SCHEMA: dict[str, object] = {"type": "object", "properties": {"a": {"type": "integer"}}}
TOOL_USE = [{"type": "tool_use", "input": {"a": 1}}]
TEXT_ONLY = [{"type": "text", "text": "no tool"}]


def cloud_reply(stop_reason: str, content: object) -> HttpResponse:
    """A billed cloud reply: 0.4 USD at 1.0/1.0 USD per million tokens."""
    payload = {
        "stop_reason": stop_reason,
        "content": content,
        "usage": {"input_tokens": 200_000, "output_tokens": 200_000},
    }
    return HttpResponse(status=200, body=json.dumps(payload).encode("utf-8"))


def local_reply(choices: object) -> HttpResponse:
    """A billed local reply: 0.4 USD at 1.0/1.0 USD per million tokens."""
    payload = {
        "choices": choices,
        "usage": {"prompt_tokens": 200_000, "completion_tokens": 200_000},
    }
    return HttpResponse(status=200, body=json.dumps(payload).encode("utf-8"))


TRUNCATED = cloud_reply("max_tokens", TOOL_USE)
REFUSED = cloud_reply("refusal", [])
NO_TOOL = cloud_reply("end_turn", TEXT_ONLY)
GOOD = cloud_reply("tool_use", TOOL_USE)


class ScriptedTransport:
    """Plays replies in order (the last one repeats); an exception in the script is raised."""

    def __init__(self, *script: HttpResponse | Exception) -> None:
        self.script = list(script)
        self.calls = 0

    def __call__(
        self, url: str, *, headers: Mapping[str, str], body: bytes, timeout: float
    ) -> HttpResponse:
        step = self.script[min(self.calls, len(self.script) - 1)]
        self.calls += 1
        if isinstance(step, Exception):
            raise step
        return step


def budgeted(
    engine: Engine, backend: str, transport: ScriptedTransport, **kwargs: Any
) -> BudgetedLLM:
    settings = Settings(
        cloud_api_key="test-key",
        cloud_spend_ledger=os.devnull,
        cloud_cost_per_mtok_in=1.0,
        cloud_cost_per_mtok_out=1.0,
        local_cost_per_mtok_in=1.0,
        local_cost_per_mtok_out=1.0,
    )
    llm = build_llm(settings, backend, db=engine, transport=transport, budget_usd=1.0, **kwargs)
    assert isinstance(llm, BudgetedLLM)
    return llm


def ask(llm: BudgetedLLM) -> LlmResult:
    return llm.complete(PROMPT, purpose="understand", run_id=1, json_schema=SCHEMA)


def logged_cost(engine: Engine) -> float:
    return sum(row.cost for row in call_rows(engine))


@pytest.mark.parametrize(
    ("backend", "reply", "attempts", "completes"),
    [
        ("cloud", TRUNCATED, 1, 3),
        ("cloud", REFUSED, 1, 3),
        ("cloud", cloud_reply("end_turn", None), 1, 3),
        ("cloud", cloud_reply("end_turn", ["bad"]), 1, 3),
        ("cloud", cloud_reply("end_turn", [{"type": "tool_use", "input": "{"}]), 1, 3),
        ("cloud", NO_TOOL, 2, 2),
        ("local", local_reply([{"finish_reason": "length", "message": {"content": "{"}}]), 1, 3),
        ("local", local_reply([]), 1, 3),
        ("local", local_reply([{"message": {"content": "not json"}}]), 1, 3),
    ],
    ids=[
        "cloud-truncated",
        "cloud-refused",
        "cloud-no-content",
        "cloud-bad-block",
        "cloud-bad-tool-json",
        "cloud-no-tool-use-twice",
        "local-truncated",
        "local-no-choices",
        "local-bad-json",
    ],
)
def test_billed_calls_that_raise_reach_the_stop(
    engine: Engine, backend: str, reply: HttpResponse, attempts: int, completes: int
) -> None:
    transport = ScriptedTransport(reply)
    llm = budgeted(engine, backend, transport)
    for _ in range(completes):
        with pytest.raises(LlmError) as info:
            ask(llm)
        assert not isinstance(info.value, LlmBudgetExceeded)
        raised = info.value
    for _ in range(3):
        with pytest.raises(LlmBudgetExceeded):
            ask(llm)
    assert transport.calls == completes * attempts
    assert llm.spent == pytest.approx(logged_cost(engine))
    assert llm.spent == pytest.approx(0.4 * attempts * completes)
    assert raised.cost == pytest.approx(0.4 * attempts)


@pytest.mark.parametrize(
    ("second", "expected"),
    [
        (LlmError("transport failed: TimeoutError"), 0.4),
        (HttpResponse(status=400), 0.4),
        (REFUSED, 0.8),
        (TRUNCATED, 0.8),
    ],
    ids=["transport", "http-400", "refused", "truncated"],
)
def test_retry_that_fails_otherwise_counts_the_first_attempt(
    engine: Engine, second: HttpResponse | Exception, expected: float
) -> None:
    llm = budgeted(engine, "cloud", ScriptedTransport(NO_TOOL, second))
    with pytest.raises(LlmError) as info:
        ask(llm)
    if isinstance(second, Exception):
        assert info.value is second  # the same exception is re-raised
    assert llm.spent == pytest.approx(expected)
    assert llm.spent == pytest.approx(logged_cost(engine))


def test_successful_retry_is_counted_once(engine: Engine) -> None:
    llm = budgeted(engine, "cloud", ScriptedTransport(NO_TOOL, GOOD))
    assert ask(llm).cost == pytest.approx(0.8)
    assert llm.spent == pytest.approx(0.8)


@pytest.mark.parametrize("backend", ["cloud", "local"])
@pytest.mark.parametrize(
    "reply",
    [
        LlmError("transport failed: TimeoutError"),
        HttpResponse(status=400),
        HttpResponse(status=200, body=b"not json"),
        HttpResponse(status=200, body=b"{}"),
    ],
    ids=["transport", "http-400", "not-json", "no-usage"],
)
def test_error_without_usage_adds_nothing(
    engine: Engine, backend: str, reply: HttpResponse | Exception
) -> None:
    transport = ScriptedTransport(reply)
    llm = budgeted(engine, backend, transport)
    for _ in range(5):
        with pytest.raises(LlmError) as info:
            ask(llm)
        assert not isinstance(info.value, LlmBudgetExceeded)
    assert transport.calls == 5
    assert llm.spent == 0.0


def test_wrappers_with_one_counter_stop_together(engine: Engine) -> None:
    spend = llm_module.RunSpend()
    first_transport, second_transport = ScriptedTransport(GOOD), ScriptedTransport(TRUNCATED)
    first = budgeted(engine, "cloud", first_transport, spend=spend)
    second = budgeted(engine, "cloud", second_transport, spend=spend)
    ask(first)
    with pytest.raises(LlmSchemaError):
        ask(second)
    ask(first)
    for llm in (first, second):
        with pytest.raises(LlmBudgetExceeded):
            ask(llm)
        assert llm.spent == pytest.approx(1.2)
    assert (first_transport.calls, second_transport.calls) == (2, 1)


def test_wrappers_without_a_counter_stay_separate(engine: Engine) -> None:
    first = budgeted(engine, "cloud", ScriptedTransport(GOOD))
    second = budgeted(engine, "cloud", ScriptedTransport(GOOD))
    ask(first)
    assert first.spent == pytest.approx(0.4)
    assert second.spent == 0.0


def test_counter_without_a_budget_is_rejected(engine: Engine) -> None:
    with pytest.raises(ValueError, match="budget_usd"):
        build_llm(Settings(), "local", db=engine, spend=llm_module.RunSpend())


def test_shared_counter_sums_concurrent_raised_calls_exactly() -> None:
    import threading

    class Raising(CostLLM):
        def complete(self, prompt: str, **kwargs: Any) -> LlmResult:  # type: ignore[override]
            exc = LlmError("billed failure")
            exc.cost = self.cost
            raise exc

    spend = llm_module.RunSpend()
    wrappers = [BudgetedLLM(Raising(0.001), 1000.0, spend=spend) for _ in range(8)]

    def drive(llm: BudgetedLLM) -> None:
        for _ in range(50):
            with pytest.raises(LlmError):
                call(llm)

    threads = [threading.Thread(target=drive, args=(w,)) for w in wrappers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert math.isclose(spend.total, 400 * 0.001)
