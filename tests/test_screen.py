"""Tests for core.screen (SC-01): one-entity relevance screen via the LLM protocol."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

import pytest

from adapters.llm import LlmError, LlmResult, LlmSchemaError
from core.scope_pack import ScopePack, load_scope_pack
from core.screen import (
    BORDERLINE_HIGH,
    ScreenError,
    ScreenResult,
    screen_entity,
)

EXAMPLE_SCOPE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
SECRET_TEXT = "PAGE-TEXT-MARKER-xyz"


class FakeLLM:
    model = "fake-small"

    def __init__(self, parsed: object = None, error: Exception | None = None) -> None:
        self.parsed = parsed
        self.error = error
        self.calls: list[dict[str, object]] = []

    def complete(
        self,
        prompt: str,
        *,
        purpose: str,
        run_id: int,
        json_schema: Mapping[str, object] | None = None,
    ) -> LlmResult:
        self.calls.append(
            {"prompt": prompt, "purpose": purpose, "run_id": run_id, "schema": json_schema}
        )
        if self.error is not None:
            raise self.error
        return LlmResult(
            text="{}",
            parsed=self.parsed,  # type: ignore[arg-type]
            tokens_in=1,
            tokens_out=1,
            cost=0.0,
            cache_hit=False,
        )


@pytest.fixture(scope="module")
def scope() -> ScopePack:
    return load_scope_pack(EXAMPLE_SCOPE)


def ids(scope: ScopePack) -> list[str]:
    return [s.id for s in scope.scope.segments]


def run(llm: FakeLLM, scope: ScopePack, text: str = SECRET_TEXT, **kw: object) -> ScreenResult:
    return screen_entity(
        llm,
        scope,
        name="Acme",
        domain="acme.example",
        text=text,
        run_id=7,
        **kw,  # type: ignore[arg-type]
    )


def valid(scope: ScopePack, **over: object) -> dict[str, object]:
    out: dict[str, object] = {
        "enough_text": True,
        "in_scope": True,
        "segments": list(reversed(ids(scope))) + [ids(scope)[0]],
        "confidence": 0.9,
        "reason": "  makes the thing  ",
    }
    out.update(over)
    return out


def test_valid_output(scope: ScopePack) -> None:
    llm = FakeLLM(valid(scope))
    r = run(llm, scope)
    assert r == ScreenResult(
        in_scope=True,
        segments=tuple(ids(scope)),
        confidence=0.9,
        reason="makes the thing",
        borderline=False,
        enough_text=True,
    )
    call = llm.calls[0]
    assert call["purpose"] == "screen"
    assert call["run_id"] == 7
    schema = call["schema"]
    assert isinstance(schema, Mapping)
    assert schema["properties"]["segments"]["items"]["enum"] == ids(scope)  # type: ignore[index]
    required = {"enough_text", "in_scope", "segments", "confidence", "reason"}
    assert set(schema["required"]) == required  # type: ignore[call-overload]
    assert schema["properties"]["enough_text"] == {"type": "boolean"}  # type: ignore[index]
    prompt = str(call["prompt"])
    assert scope.scope.title in prompt and scope.scope.perspective in prompt
    for seg in scope.scope.segments:
        assert seg.id in prompt and seg.label in prompt and seg.definition in prompt
    assert "enough_text" in prompt
    assert "Acme" in prompt and "acme.example" in prompt and SECRET_TEXT in prompt


def test_prompt_asks_for_enough_text_independently_of_the_scope(scope: ScopePack) -> None:
    llm = FakeLLM(valid(scope))
    run(llm, scope)
    prompt = str(llm.calls[0]["prompt"])
    assert "whatever the scope is" in prompt
    assert "in_scope is false and enough_text is true" in prompt
    assert "neither answer is supported" not in prompt
    assert "Missing evidence" not in prompt


def test_truncates_text(scope: ScopePack) -> None:
    llm = FakeLLM(valid(scope))
    run(llm, scope, text="a" * 50 + "TAIL", max_chars=50)
    prompt = str(llm.calls[0]["prompt"])
    assert "a" * 50 in prompt and "TAIL" not in prompt


def test_max_chars_validated(scope: ScopePack) -> None:
    with pytest.raises(ValueError):
        run(FakeLLM(valid(scope)), scope, max_chars=0)


@pytest.mark.parametrize(
    "bad",
    [
        {"segments": ["nope"]},
        {"segments": "x"},
        {"segments": [1]},
        {"in_scope": "yes"},
        {"enough_text": "false"},
        {"enough_text": 0},
        {"enough_text": None},
        {"confidence": 1.5},
        {"confidence": -0.1},
        {"confidence": "0.5"},
        {"confidence": True},
        {"reason": "   "},
        {"reason": 3},
    ],
)
def test_invalid_output(scope: ScopePack, bad: dict[str, object]) -> None:
    with pytest.raises(ScreenError) as e:
        run(FakeLLM(valid(scope, **bad)), scope)
    assert SECRET_TEXT not in str(e.value)
    assert next(iter(bad)) in str(e.value)


@pytest.mark.parametrize("key", ["enough_text", "in_scope", "segments", "confidence", "reason"])
def test_missing_key(scope: ScopePack, key: str) -> None:
    out = valid(scope)
    del out[key]
    with pytest.raises(ScreenError, match=key):
        run(FakeLLM(out), scope)


def test_missing_parsed(scope: ScopePack) -> None:
    with pytest.raises(ScreenError):
        run(FakeLLM(None), scope)


def test_screen_error_is_value_error() -> None:
    assert issubclass(ScreenError, ValueError)


def test_long_reason_truncated(scope: ScopePack) -> None:
    r = run(FakeLLM(valid(scope, reason="r" * 900)), scope)
    assert len(r.reason) == 500


def test_out_of_scope_drops_segments(scope: ScopePack) -> None:
    r = run(FakeLLM(valid(scope, in_scope=False, confidence=0.95)), scope)
    assert r.segments == () and not r.in_scope and r.reason == "makes the thing"
    assert not r.borderline


@pytest.mark.parametrize("in_scope", [True, False])
@pytest.mark.parametrize(
    ("conf", "border"),
    [
        (0.0, True),
        (0.15, True),
        (0.35, True),
        (0.6499, True),
        (BORDERLINE_HIGH, False),
    ],
)
def test_borderline_below_the_bound(
    scope: ScopePack, conf: float, border: bool, in_scope: bool
) -> None:
    assert BORDERLINE_HIGH == 0.65
    r = run(FakeLLM(valid(scope, in_scope=in_scope, confidence=conf)), scope)
    assert r.in_scope is in_scope
    assert r.borderline is border


def test_in_scope_without_segments_is_borderline(scope: ScopePack) -> None:
    r = run(FakeLLM(valid(scope, segments=[], confidence=0.99)), scope)
    assert r.borderline and r.segments == ()


@pytest.mark.parametrize("in_scope", [True, False])
@pytest.mark.parametrize("conf", [0.2, 0.95])
def test_too_little_text_has_no_segments_and_is_not_borderline(
    scope: ScopePack, conf: float, in_scope: bool
) -> None:
    r = run(FakeLLM(valid(scope, enough_text=False, in_scope=in_scope, confidence=conf)), scope)
    assert r.enough_text is False
    assert r.segments == ()
    assert r.borderline is False
    assert (r.in_scope, r.confidence) == (in_scope, conf)  # the model's own answer is kept


def test_llm_error_propagates(scope: ScopePack) -> None:
    err = LlmError("boom")
    with pytest.raises(LlmError) as e:
        run(FakeLLM(error=err), scope)
    assert e.value is err


# SCRETRY-673 (SC-06 residual): a malformed screen output is retried, LlmError is not.


class SeqLLM(FakeLLM):
    """Returns the queued ``parsed`` outputs in order, one per call."""

    def __init__(self, outputs: list[object]) -> None:
        super().__init__()
        self.outputs = list(outputs)

    def complete(self, prompt: str, **kw: object) -> LlmResult:  # type: ignore[override]
        out = self.outputs[len(self.calls)]
        if isinstance(out, Exception):
            self.calls.append({"prompt": prompt, **kw})
            raise out
        self.parsed = out
        return super().complete(prompt, **kw)  # type: ignore[arg-type]


def _missing_enough_text(scope: ScopePack) -> dict[str, object]:
    out = valid(scope)
    del out["enough_text"]
    return out


def test_retry_after_malformed_output_returns_valid_result(scope: ScopePack) -> None:
    llm = SeqLLM([_missing_enough_text(scope), valid(scope)])
    result = run(llm, scope)
    assert result.in_scope is True and result.enough_text is True
    assert len(llm.calls) == 2


def test_all_attempts_malformed_raises_last_error(scope: ScopePack) -> None:
    bad = valid(scope)
    bad["confidence"] = 2.0
    llm = SeqLLM([_missing_enough_text(scope), _missing_enough_text(scope), bad])
    with pytest.raises(ScreenError, match="confidence"):
        run(llm, scope, attempts=3)
    assert len(llm.calls) == 3


def test_default_attempts_bounds_calls(scope: ScopePack) -> None:
    from core.screen import PARSE_ATTEMPTS

    assert PARSE_ATTEMPTS == 2
    llm = FakeLLM(parsed=_missing_enough_text(scope))
    with pytest.raises(ScreenError, match="enough_text"):
        run(llm, scope)
    assert len(llm.calls) == PARSE_ATTEMPTS


def test_valid_first_makes_one_call(scope: ScopePack) -> None:
    llm = FakeLLM(parsed=valid(scope))
    run(llm, scope)
    assert len(llm.calls) == 1


def test_invalid_json_output_is_retried(scope: ScopePack) -> None:
    llm = SeqLLM([LlmSchemaError("model output is not valid JSON"), valid(scope)])
    result = run(llm, scope)
    assert result.in_scope is True
    assert len(llm.calls) == 2


def test_invalid_json_every_attempt_raises(scope: ScopePack) -> None:
    llm = SeqLLM([LlmSchemaError("a"), LlmSchemaError("b")])
    with pytest.raises(LlmSchemaError, match="b"):
        run(llm, scope)
    assert len(llm.calls) == 2


def test_llm_error_is_not_retried(scope: ScopePack) -> None:
    llm = FakeLLM(error=LlmError("down"))
    with pytest.raises(LlmError):
        run(llm, scope, attempts=3)
    assert len(llm.calls) == 1


@pytest.mark.parametrize("attempts", [0, -1])
def test_attempts_below_one_rejected(scope: ScopePack, attempts: int) -> None:
    llm = FakeLLM(parsed=valid(scope))
    with pytest.raises(ValueError, match="attempts"):
        run(llm, scope, attempts=attempts)
    assert llm.calls == []
