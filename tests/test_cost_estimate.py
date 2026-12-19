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


def test_output_part_counts_only_rows_of_the_same_reasoning_setting(engine) -> None:
    # JUDGECUT-781: calls with limited reasoning are shorter, so they must not lower the figure
    # of a run without the limit; the input does not depend on the setting.
    add(engine, 30, reasoning="low", tokens_out=100)
    assert load(engine).basis == "input measured (30 rows), output worst case"
    assert ce.load_profile(engine, MODEL, PURPOSE, reasoning="low").tokens_out == 100
    add(engine, 30, tokens_out=3000)
    assert load(engine).tokens_out == 3000
    assert ce.load_profile(engine, MODEL, PURPOSE, reasoning="low").tokens_out == 100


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


class _Untouched:
    """An engine stand-in: any use fails the test, so validation must come first."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"engine touched: {name}")


BAD_TEXT = ["", "  ", "a\nb", "a\rb", None, 5, b"m"]
BAD_COUNT = [-1, True, False, 1.0, "1", None]
BAD_RATE = [-0.1, float("nan"), float("inf"), float("-inf"), True, "1", None, 10**400]


@pytest.mark.parametrize("bad", BAD_TEXT)
def test_load_profile_rejects_bad_model_and_purpose(bad) -> None:
    with pytest.raises(ValueError, match="model"):
        ce.load_profile(_Untouched(), bad, PURPOSE)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="purpose"):
        ce.load_profile(_Untouched(), MODEL, bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", BAD_COUNT)
def test_estimate_cost_rejects_bad_counts(bad) -> None:
    with pytest.raises(ValueError, match="prompt_bytes"):
        ce.estimate_cost(bad, ce.UNMEASURED, **RATES)
    with pytest.raises(ValueError, match="max_tokens"):
        ce.estimate_cost(1, ce.UNMEASURED, **{**RATES, "max_tokens": bad})


@pytest.mark.parametrize("bad", BAD_RATE)
def test_estimate_cost_rejects_bad_rates(bad) -> None:
    with pytest.raises(ValueError, match="rate_in"):
        ce.estimate_cost(1, ce.UNMEASURED, **{**RATES, "rate_in": bad})
    with pytest.raises(ValueError, match="rate_out"):
        ce.estimate_cost(1, ce.UNMEASURED, **{**RATES, "rate_out": bad})


@pytest.mark.parametrize("bad", [None, 1, "p", (None, 0, None, 0)])
def test_estimate_cost_rejects_non_profile(bad) -> None:
    with pytest.raises(ValueError, match="profile"):
        ce.estimate_cost(1, bad, **RATES)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", BAD_COUNT)
def test_profile_methods_reject_bad_counts(bad) -> None:
    with pytest.raises(ValueError, match="prompt_bytes"):
        ce.UNMEASURED.input_tokens(bad)
    with pytest.raises(ValueError, match="max_tokens"):
        ce.UNMEASURED.output_tokens(bad)


@pytest.mark.parametrize("bad", [0, -1, True, 1.0, "1", None])
def test_run_cost_rejects_bad_run_id(bad) -> None:
    with pytest.raises(ValueError, match="run_id"):
        ce.run_cost(_Untouched(), bad)  # type: ignore[arg-type]


def test_valid_edges_still_accepted(engine) -> None:
    assert ce.estimate_cost(0, ce.UNMEASURED, rate_in=0, rate_out=0.0, max_tokens=0) == 0.0
    assert ce.run_cost(engine, 1) == 0.0
