"""CV-10: opt-in ``--gate-own-service`` and ``--calibrate-weak-skip`` (offline, fake models)."""

from __future__ import annotations

import json
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from core import assess_staged
from core.brief_store import CurrentOffering, OfferingInput
from core.runs import WorkUnit
from tests.test_assess_calibrate_weak import BATCH_GOLDEN, SINGLE_GOLDEN, _batch, _sha, _single
from tests.test_assess_staged import (
    ISO,
    OFFER,
    RUBRIC,
    TERMS,
    FakeLLM,
    brief,
    invoke,
    store_brief,
)
from tests.test_cli_assess import assessments, engine, seed  # noqa: F401

# CV-15: staged is the CLI default; these tests pin the pre-CV-15 bare staged chain.
BARE_STAGED = (
    "--staged",
    "--no-gate-ceiling",
    "--no-subject-match",
    "--no-conjunct-cap",
    "--quote-vote",
    "1",
)


def marked(relation: str, confidence: str, markers: list[str], id_: int = 10) -> CurrentOffering:
    quotes = json.dumps([{"chunk_id": 1, "quote": "x", "markers": markers}])
    return CurrentOffering(id_, OFFER, "Certified translation", relation, confidence, quotes, "[]")


@pytest.mark.parametrize(
    ("relation", "confidence", "reason"),
    [("mentioned_only", "low", "not_self_delivered"), ("self_delivered", "low",
                                                        "weak_delivery_evidence")],
)  # fmt: skip
@pytest.mark.parametrize("marker", ["own_resources", "dedicated_section"])
def test_own_service_marker_passes_only_when_on(relation, confidence, reason, marker) -> None:
    it = marked(relation, confidence, [marker])
    assert assess_staged.gate(ISO, brief(it)) == assess_staged.GateResult(reason)
    assert assess_staged.gate(ISO, brief(it), own_service=True) == assess_staged.GateResult(
        None, (it,)
    )


def test_own_service_without_marker_keeps_reasons() -> None:
    for relation, confidence, reason in (
        ("mentioned_only", "low", "not_self_delivered"),
        ("self_delivered", "low", "weak_delivery_evidence"),
    ):
        it = marked(relation, confidence, ["named_standard"])
        got = assess_staged.gate(ISO, brief(it), own_service=True)
        assert got == assess_staged.GateResult(reason)


def test_own_service_keeps_other_reasons_and_normal_pass() -> None:
    it = marked("self_delivered", "high", [])
    assert assess_staged.gate(ISO, brief(it), own_service=True).items == (it,)
    assert assess_staged.gate(ISO, brief(), own_service=True).reason == "not_in_inventory"
    nap = brief(marked("mentioned_only", "low", ["own_resources"]),
                coverage={"abstain_reason": "not_a_provider"})  # fmt: skip
    assert assess_staged.gate(ISO, nap, own_service=True).reason == "not_a_provider"
    assert assess_staged.gate(TERMS, brief(), own_service=True) == assess_staged.GateResult(None)


def test_default_prompts_unchanged_with_empty_skip() -> None:
    assert _sha(_single()) == SINGLE_GOLDEN
    assert _sha(_batch()) == BATCH_GOLDEN


def test_single_skip_drops_rule_for_listed_criterion_only() -> None:
    it = marked("self_delivered", "high", [])
    answer = {"status": "silent", "quotes": [], "rationale": "No."}
    for skip, expect in (((ISO.id,), 0), ((TERMS.id,), 1)):
        llm = FakeLLM(answer)
        assess_staged.assess_staged(
            llm, FakeLLM({}), RUBRIC, ISO, [(1, "Text.")], brief(it), [it], run_id=1,
            calibrate_weak=True, calibrate_weak_skip=skip,
        )  # fmt: skip
        assert llm.prompts[0].count(assess_staged.CALIBRATE_WEAK) == expect


def test_batch_skip_splits_skipped_criteria_into_own_batch() -> None:
    it = marked("self_delivered", "high", [])
    units = [
        assess_staged.BatchUnit(ISO, ((1, "Text."),), (it,)),
        assess_staged.BatchUnit(TERMS, ((2, "Terms."),), ()),
    ]
    llm = FakeLLM({"answers": []}, {"status": "silent", "quotes": [], "rationale": "No."})
    silent = {"status": "silent", "quotes": [], "rationale": "No."}
    llm.parsed = [{"answers": []}, silent, {"answers": []}, silent]  # batch, fallback, x2
    assess_staged.assess_staged_batch(
        llm, FakeLLM({}), RUBRIC, units, brief(it), run_id=1,
        calibrate_weak=True, calibrate_weak_skip=(TERMS.id,),
    )  # fmt: skip
    batch_prompts = [p for p, k in zip(llm.prompts, llm.purposes, strict=True)
                     if k == assess_staged.BATCH_PURPOSE]  # fmt: skip
    assert len(batch_prompts) == 2
    by_crit = {("Criterion " + TERMS.id) in p: p for p in batch_prompts}
    assert assess_staged.CALIBRATE_WEAK in by_crit[False]
    assert assess_staged.CALIBRATE_WEAK not in by_crit[True]
    assert ("Criterion " + ISO.id) not in by_crit[True]
    singles = [p for p, k in zip(llm.prompts, llm.purposes, strict=True)
               if k != assess_staged.BATCH_PURPOSE]  # fmt: skip
    for p in singles:  # fallbacks honour the skip too
        assert (assess_staged.CALIBRATE_WEAK in p) == (TERMS.question not in p)


def _offering(chunk_id: int, relation: str, confidence: str, markers: list[str]) -> Any:
    quotes = json.dumps([{"chunk_id": chunk_id, "quote": "x", "markers": markers}])
    return OfferingInput(OFFER, "Certified translation", relation, confidence, quotes, "[]")


def test_cli_skip_needs_calibrate_weak(engine) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", ["Text."])
    result = invoke(
        FakeLLM({}), FakeLLM({}), "--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED,
        "--calibrate-weak-skip", "iso17100",
    )  # fmt: skip
    assert result.exit_code == 2
    assert "--calibrate-weak-skip needs --calibrate-weak" in result.output
    assert assessments(engine) == []


def test_cli_gate_own_service_needs_staged(engine) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", ["Text."])
    result = invoke(
        FakeLLM({}), FakeLLM({}), "--entity", str(eid), "--criterion", "iso17100",
        "--gate-own-service",
    )  # fmt: skip
    assert result.exit_code == 2


def _hashes(db) -> list[str]:
    with Session(db) as session:
        return [u.input_hash for u in session.scalars(sa.select(WorkUnit))]


def test_cli_gate_own_service_passes_gate_and_changes_hash(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", ["We run our own team of certified translators."])
    store_brief(engine, eid, [_offering(ids[0], "mentioned_only", "low", ["own_resources"])])
    args = ("--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED)
    llm = FakeLLM({"status": "silent", "quotes": [], "rationale": "No."})
    off = invoke(llm, FakeLLM({}), *args)
    assert off.exit_code == 0, off.output
    assert llm.prompts == []
    assert assessments(engine)[-1].abstain_reason == "not_self_delivered"
    again = invoke(llm, FakeLLM({}), *args)
    assert "skipped 1" in again.output  # hash unchanged when the options are off
    on = invoke(llm, FakeLLM({}), *args, "--gate-own-service")
    assert on.exit_code == 0, on.output
    assert len(llm.prompts) == 1
    assert len(set(_hashes(engine))) == 2


def test_cli_skip_changes_hash_only_when_set(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", ["We deliver certified translation under ISO 17100 ourselves."])
    store_brief(engine, eid, [_offering(ids[0], "self_delivered", "high", [])])
    args = ("--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED, "--calibrate-weak")
    llm = FakeLLM({"status": "silent", "quotes": [], "rationale": "No."})
    assert invoke(llm, FakeLLM({}), *args).exit_code == 0
    skipped = invoke(llm, FakeLLM({}), *args, "--calibrate-weak-skip", "iso17100")
    assert skipped.exit_code == 0, skipped.output
    assert len(llm.prompts) == 2
    assert assess_staged.CALIBRATE_WEAK in llm.prompts[0]
    assert assess_staged.CALIBRATE_WEAK not in llm.prompts[1]
    assert len(set(_hashes(engine))) == 2
