"""Tests for BG-03 ``core.cost_estimate``: measured pre-flight figures with today's bound as cap."""

from __future__ import annotations

from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from core import cost_estimate as ce
from core.gold_pick import worst_case_cost
from core.llm_calls import LlmCall
from core.runs import Run, create_all

MODEL, PURPOSE = "m", "understand"
RATES: dict[str, Any] = {"rate_in": 2.0, "rate_out": 10.0, "max_tokens": 4096}
PROMPT = "é" * 5000  # 10000 bytes


@pytest.fixture
def engine():
    eng = sa.create_engine("sqlite://", poolclass=sa.pool.StaticPool)
    create_all(eng)
    with Session(eng) as session, session.begin():
        session.add(Run(id=1, stage="understand"))
    try:
        yield eng
    finally:
        eng.dispose()


def add(engine, n: int, **over: Any) -> None:
    values: dict[str, Any] = {
        "run_id": 1,
        "model": MODEL,
        "purpose": PURPOSE,
        "prompt_hash": "0" * 64,
        "tokens_in": 300,
        "tokens_out": 400,
        "prompt_bytes": 1000,
        **over,
    }
    with Session(engine) as session, session.begin():
        session.add_all([LlmCall(**values) for _ in range(n)])


def load(engine) -> ce.CostProfile:
    return ce.load_profile(engine, MODEL, PURPOSE)


def cost(profile: ce.CostProfile, prompt: str = PROMPT, **over: Any) -> float:
    return ce.estimate_cost(len(prompt.encode()), profile, **{**RATES, **over})


def test_no_rows_is_exactly_the_worst_case(engine) -> None:
    profile = load(engine)
    assert profile == ce.UNMEASURED
    assert cost(profile) == worst_case_cost(PROMPT, **RATES)
    assert profile.basis == "input worst case, output worst case"


def test_29_rows_fall_back_and_30_do_not(engine) -> None:
    assert ce.MIN_ROWS == 30
    add(engine, 29)
    assert load(engine) == ce.UNMEASURED
    add(engine, 1)
    profile = load(engine)
    assert profile.basis == "input measured (30 rows), output measured (30 rows)"
    expected_in = 10_000 * 0.3 * ce.SAFETY_MARGIN
    expected_out = 400 * ce.SAFETY_MARGIN
    assert cost(profile) == pytest.approx((expected_in * 2 + expected_out * 10) / 1e6, rel=1e-3)
    assert cost(profile) < worst_case_cost(PROMPT, **RATES)


@pytest.mark.parametrize(
    "over",
    [
        {"status": "error"},
        {"cache_hit": True},
        {"model": "other"},
        {"purpose": "understand_verify"},
        {"tokens_in": 0, "tokens_out": 0},  # a reply without usage counters measures nothing
    ],
    ids=["error", "cache_hit", "model", "purpose", "no_usage"],
)
def test_other_rows_do_not_count(engine, over: dict[str, Any]) -> None:
    add(engine, 29)
    add(engine, 40, **over)
    assert load(engine) == ce.UNMEASURED


def test_null_prompt_bytes_counts_for_the_output_part_only(engine) -> None:
    add(engine, 29)
    add(engine, 5, prompt_bytes=None)
    profile = load(engine)
    assert profile.basis == "input worst case, output measured (34 rows)"
    in_bound = worst_case_cost(PROMPT, rate_in=2.0, rate_out=0.0, max_tokens=0)
    assert cost(profile, rate_out=0.0) == in_bound


def test_upper_quantile_not_the_mean(engine) -> None:
    add(engine, 90, tokens_out=100)
    add(engine, 10, tokens_out=1000)
    assert load(engine).tokens_out == 1000


def test_estimate_never_exceeds_the_worst_case(engine) -> None:
    add(engine, 30, tokens_in=5000, tokens_out=100_000, prompt_bytes=10)
    profile = load(engine)
    assert profile.output_rows == 30
    for prompt in ("x", "xy", PROMPT):
        assert cost(profile, prompt) == worst_case_cost(prompt, **RATES)


def test_only_the_newest_rows_are_read(engine, monkeypatch) -> None:
    monkeypatch.setattr(ce, "MAX_ROWS", 40)
    add(engine, 60, tokens_out=4000)
    add(engine, 40, tokens_out=100)
    add(engine, 40, tokens_out=100, prompt_bytes=None)
    profile = load(engine)
    assert (profile.input_rows, profile.output_rows, profile.tokens_out) == (40, 40, 100)
