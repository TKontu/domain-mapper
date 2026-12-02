"""CV-15 (D-013 option a): ``landscape assess`` defaults to the staged chain.

The CLI resolves the defaults and hands :func:`app.cli.run_assess` explicit values, so these tests
capture the arguments ``run_assess`` receives. ``--no-staged`` must reproduce the old flat call
exactly (same arguments, hence the same unit hash and call path).
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest
from typer.testing import CliRunner

from app import cli

EXAMPLE_SCOPE = "scopes/example"
PARAMS = list(inspect.signature(cli.run_assess).parameters)

# Arguments the old flat default (no flags) passed to run_assess.
OLD_FLAT = {
    "staged": False,
    "batch": False,
    "cloud": False,
    "gate_confidence": None,
    "calibrate_weak": False,
    "gate_own_service": False,
    "calibrate_weak_skip": (),
    "gate_ceiling": False,
    "subject_match": False,
    "conjunct_cap": False,
    "quote_vote": 1,
    "all_entities": False,
    "limit": None,
    "temperature": None,
}


@pytest.fixture
def captured(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def fake(*args: Any, **kwargs: Any) -> None:
        calls.append({**dict(zip(PARAMS, args, strict=False)), **kwargs})

    monkeypatch.setattr(cli, "run_assess", fake)
    return calls


def invoke(*args: str) -> Any:
    return CliRunner().invoke(cli.app, ["assess", "--scope", EXAMPLE_SCOPE, *args])


def test_default_is_staged_with_the_four_settings(captured: list[dict[str, Any]]) -> None:
    result = invoke("--entity", "1", "--criterion", "c")
    assert result.exit_code == 0, result.output
    call = captured[0]
    assert call["staged"] is True
    assert call["gate_ceiling"] is True
    assert call["subject_match"] is True
    assert call["conjunct_cap"] is True
    assert call["quote_vote"] == 3
    assert call["cloud"] is False  # r397: --cloud stays opt-in (local-first)


def test_no_staged_is_the_old_flat_call(captured: list[dict[str, Any]]) -> None:
    result = invoke("--entity", "1", "--criterion", "c", "--no-staged")
    assert result.exit_code == 0, result.output
    call = captured[0]
    assert {key: call[key] for key in OLD_FLAT} == OLD_FLAT
    assert "deprecated" not in result.output


def test_staged_alias_warns_and_equals_default(captured: list[dict[str, Any]]) -> None:
    plain = invoke("--entity", "1", "--criterion", "c")
    alias = invoke("--entity", "1", "--criterion", "c", "--staged")
    assert alias.exit_code == 0, alias.output
    assert captured[0] == captured[1]
    warnings = [line for line in alias.output.splitlines() if "deprecated" in line]
    assert len(warnings) == 1 and "--staged" in warnings[0]
    assert "deprecated" not in plain.output


@pytest.mark.parametrize(
    ("flags", "key", "value"),
    [
        (["--quote-vote", "1"], "quote_vote", 1),
        (["--quote-vote", "5"], "quote_vote", 5),
        (["--no-gate-ceiling"], "gate_ceiling", False),
        (["--no-subject-match"], "subject_match", False),
        (["--no-conjunct-cap"], "conjunct_cap", False),
    ],
)
def test_sub_flag_override_wins(
    captured: list[dict[str, Any]], flags: list[str], key: str, value: object
) -> None:
    result = invoke("--entity", "1", "--criterion", "c", *flags)
    assert result.exit_code == 0, result.output
    assert captured[0][key] == value
    assert captured[0]["staged"] is True


def test_batch_default_keeps_single_sample(captured: list[dict[str, Any]]) -> None:
    """``--quote-vote`` N > 1 is rejected with ``--batch``, so the batch default stays 1."""
    result = invoke("--entity", "1", "--batch")
    assert result.exit_code == 0, result.output
    assert captured[0]["staged"] is True and captured[0]["quote_vote"] == 1


def test_calibrate_weak_default_drops_subject_match(captured: list[dict[str, Any]]) -> None:
    """``--subject-match`` is not combined with ``--calibrate-weak``; old staged scripts keep working."""
    result = invoke("--entity", "1", "--criterion", "c", "--staged", "--calibrate-weak")
    assert result.exit_code == 0, result.output
    assert captured[0]["subject_match"] is False and captured[0]["calibrate_weak"] is True


def test_explicit_sub_flag_with_no_staged_still_rejected() -> None:
    result = invoke("--entity", "1", "--criterion", "c", "--no-staged", "--gate-ceiling")
    assert result.exit_code == 2
