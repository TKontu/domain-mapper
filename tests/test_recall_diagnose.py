"""Offline tests for scripts/recall_diagnose.py miss classification (CV-10 round 272)."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "recall_diagnose.py"
_spec = importlib.util.spec_from_file_location("recall_diagnose", _PATH)
assert _spec is not None and _spec.loader is not None
rd = importlib.util.module_from_spec(_spec)
sys.modules["recall_diagnose"] = rd
_spec.loader.exec_module(rd)


def test_quote_found_normalises_case_space_and_ellipsis() -> None:
    text = "Intro.\nWe  OFFER the Widget service\nto all clients. More text."
    assert rd.quote_found("we offer the widget service to all clients", text)
    assert rd.quote_found("We offer the widget ... to all clients", text)
    assert not rd.quote_found("we sell gadgets", text)
    assert not rd.quote_found("", text)


def test_is_miss_only_when_auto_silent_and_reference_not() -> None:
    assert rd.is_miss("silent", "strong")
    assert not rd.is_miss("silent", "silent")
    assert not rd.is_miss("weak", "strong")


def test_classify_absent_from_pages() -> None:
    label, _ = rd.classify(abstain_reason="not_in_inventory", in_pages=False, in_digest=False)
    assert label == "a"


def test_classify_cut_by_digest_cap() -> None:
    label, _ = rd.classify(abstain_reason="not_in_inventory", in_pages=True, in_digest=False)
    assert label == "b"


def test_classify_listed_then_lowered() -> None:
    for reason in ("not_self_delivered", "weak_delivery_evidence", "verifier_downgrade"):
        label, _ = rd.classify(abstain_reason=reason, in_pages=True, in_digest=True)
        assert label == "c", reason


def test_classify_other_names_the_step() -> None:
    label, why = rd.classify(abstain_reason="not_in_inventory", in_pages=True, in_digest=True)
    assert label == "d" and "understand" in why
    label, why = rd.classify(abstain_reason="not_addressed", in_pages=True, in_digest=True)
    assert label == "d" and "extractor" in why


def test_classify_reference_without_quote_is_other() -> None:
    label, why = rd.classify(
        abstain_reason="not_in_inventory", in_pages=False, in_digest=False, has_quote=False
    )
    assert label == "d" and "no quote" in why
