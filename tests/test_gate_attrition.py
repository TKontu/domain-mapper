"""Tests for scripts/gate_attrition.py (GA-01): hint matching and first lost gate."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "gate_attrition.py"
_spec = importlib.util.spec_from_file_location("gate_attrition", _PATH)
assert _spec is not None and _spec.loader is not None
ga = importlib.util.module_from_spec(_spec)
sys.modules["gate_attrition"] = ga
_spec.loader.exec_module(ga)


def test_long_hint_matches_inflected_ending_at_token_start() -> None:
    normed = ga.norm("We hold Certification-ready widgets.")
    assert ga.hint_found("certification", normed)
    assert not ga.hint_found("ready widget x", normed)
    assert not ga.hint_found("ertification", normed)  # must start at a token start


def test_short_hint_needs_whole_token() -> None:
    normed = ga.norm("Semi-finished parts; SEM imaging")
    assert ga.hint_found("SEM", normed)
    assert not ga.hint_found("SEM", ga.norm("Semi-finished parts"))


def test_whole_words_mode_disables_prefix_match() -> None:
    normed = ga.norm("widgets inspected")
    assert ga.hint_found("widget", normed)
    ga.WHOLE["value"] = True
    try:
        assert not ga.hint_found("widget", normed)
        assert ga.hint_found("widgets", normed)
    finally:
        ga.WHOLE["value"] = False


def test_blank_hint_never_matches() -> None:
    assert not ga.hint_found(" - ", ga.norm("anything"))


def test_first_lost_gate_order() -> None:
    gate = ga.first_lost_gate
    assert gate(in_body_only=False, in_chunks=False, retrieved=[], packed=0) is None
    assert gate(in_body_only=True, in_chunks=False, retrieved=[], packed=0) == "g1_body_only"
    assert (
        gate(in_body_only=False, in_chunks=True, retrieved=[False, False], packed=2)
        == "g3_not_retrieved"
    )
    assert (
        gate(in_body_only=False, in_chunks=True, retrieved=[False, False, True], packed=2)
        == "g4_not_packed"
    )
    assert (
        gate(in_body_only=False, in_chunks=True, retrieved=[False, True], packed=2)
        == "g5_model_silent"
    )


def test_body_text_strips_markup_and_skips_binary_types() -> None:
    body = b"<html><script>var x='widget';</script><p>Widget&nbsp;tests</p></html>"
    text = ga.body_text(body, "text/html; charset=utf-8")
    assert text is not None and "Widget" in text and "var x" not in text
    assert ga.body_text(b"%PDF-1.7", "application/pdf") is None
