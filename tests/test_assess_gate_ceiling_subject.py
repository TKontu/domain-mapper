"""CV-10 Proposals 1 and 2 (report cv10-recall-283 §5): ``--gate-ceiling`` and ``--subject-match``.

Offline only (fake model clients); ``scopes/_example`` only. Both flags off must leave the
default prompts (goldens from ``test_assess_calibrate_weak``) and unit hashes unchanged.
"""

from __future__ import annotations

import re

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from core import assess_staged
from core.assess import SILENT, AssessError
from core.runs import WorkUnit
from tests.test_assess_calibrate_weak import BATCH_GOLDEN, SINGLE_GOLDEN, _batch, _sha, _single
from tests.test_assess_staged import (
    ISO,
    RUBRIC,
    TERMS,
    FakeLLM,
    brief,
    invoke,
    item,
    offering,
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


TEXT = "We deliver certified translation under ISO 17100 ourselves."
STRONG = {"status": "strong", "quotes": [{"chunk_id": 0, "quote": TEXT}], "rationale": "Own."}
VERIFIER = {"status": "strong", "self_quotes": [0], "reason": "ok"}


def _hashes(db) -> list[str]:
    with Session(db) as session:
        return [u.input_hash for u in session.scalars(sa.select(WorkUnit))]


def _strong(chunk_id: int, subject: str | None = None) -> dict[str, object]:
    out: dict[str, object] = {**STRONG, "quotes": [{"chunk_id": chunk_id, "quote": TEXT}]}
    if subject is not None:
        out["subject_match"] = subject
    return out


# --- defaults unchanged -------------------------------------------------------------------------


def test_default_prompts_identical_to_base() -> None:
    assert _sha(_single()) == SINGLE_GOLDEN
    assert _sha(_batch()) == BATCH_GOLDEN
    assert _sha(_single(subject_match=False)) == SINGLE_GOLDEN
    assert assess_staged.SUBJECT_MATCH not in _single()


def test_default_schema_has_no_subject_field() -> None:
    schema = assess_staged._schema(RUBRIC, [1], False)
    assert "subject_match" not in schema["properties"]  # type: ignore[operator]
    on = assess_staged._schema(RUBRIC, [1], True)
    assert on["required"][-1] == "subject_match"  # type: ignore[index]


# --- Proposal 1: gate ceiling -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("b", "status", "n_items"),
    [
        (brief(), "weak", 0),  # not_in_inventory: lowest positive status (BO-16)
        (brief(item(relation="mentioned_only")), "standard", 1),  # listed but lowered
        (brief(item(relation="unclear")), "standard", 1),
        (brief(item(confidence="low")), "standard", 1),  # weak_delivery_evidence
    ],
)
def test_soft_reasons_get_a_ceiling(b, status, n_items) -> None:
    gated = assess_staged.gate(ISO, b)
    ceiling = assess_staged.gate_ceiling(RUBRIC, ISO, b, gated)
    assert ceiling is not None
    assert (ceiling.reason, ceiling.status, len(ceiling.items)) == (gated.reason, status, n_items)


@pytest.mark.parametrize("relation", ["subcontracted", "resold", "brokered", "planned_or_past"])
def test_other_party_relations_stay_hard(relation) -> None:
    b = brief(item(relation=relation))
    gated = assess_staged.gate(ISO, b)
    assert gated.reason == "not_self_delivered"
    assert assess_staged.gate_ceiling(RUBRIC, ISO, b, gated) is None


def test_not_a_provider_and_pass_stay_as_they_are() -> None:
    nap = brief(item(), coverage={"abstain_reason": "not_a_provider"})
    assert assess_staged.gate_ceiling(RUBRIC, ISO, nap, assess_staged.gate(ISO, nap)) is None
    ok = brief(item())
    assert assess_staged.gate_ceiling(RUBRIC, ISO, ok, assess_staged.gate(ISO, ok)) is None
    no_pages = assess_staged.GateResult(assess_staged.NO_PAGES)
    assert assess_staged.gate_ceiling(RUBRIC, ISO, ok, no_pages) is None


def test_apply_ceiling_caps_and_keeps_reason() -> None:
    ceiling = assess_staged.Ceiling("not_in_inventory", "red_flag")
    out = assess_staged.gated_outcome("x")
    capped_silent = assess_staged.apply_ceiling(RUBRIC, out, ceiling)
    assert capped_silent.extraction.status == SILENT
    assert capped_silent.abstain_reason == "not_in_inventory"
    strong = out.__class__(
        out.extraction.__class__("strong", (), "r", True, ()),
        out.route.__class__("accept", "high", "ok"), None, None, (),
    )  # fmt: skip
    capped = assess_staged.apply_ceiling(RUBRIC, strong, ceiling)
    assert capped.extraction.status == "red_flag"
    assert capped.abstain_reason == "not_in_inventory"
    assert "gate ceiling red_flag" in capped.route.reason


def test_not_in_inventory_ceiling_keeps_red_flag_and_caps_standard() -> None:
    """BO-16: the cap is never a value <= 0 status; it only lowers."""
    b = brief()
    ceiling = assess_staged.gate_ceiling(RUBRIC, ISO, b, assess_staged.gate(ISO, b))
    assert ceiling is not None and ceiling.status == "weak"
    out = assess_staged.gated_outcome("x")
    for status, expected in (("standard", "weak"), ("strong", "weak"), ("red_flag", "red_flag")):
        cell = out.__class__(
            out.extraction.__class__(status, (), "r", True, ()),
            out.route.__class__("accept", "high", "ok"), None, None, (),
        )  # fmt: skip
        assert assess_staged.apply_ceiling(RUBRIC, cell, ceiling).extraction.status == expected


def test_lowest_positive_falls_back_without_positive_status() -> None:
    scale = tuple(s for s in RUBRIC.status_scale if s.value is None or s.value <= 0)
    rubric = RUBRIC.__class__(**{**RUBRIC.__dict__, "status_scale": scale})
    assert assess_staged._lowest_positive(rubric) == assess_staged._lowest(rubric) == "red_flag"


def test_apply_ceiling_keeps_subject_not_direct() -> None:
    ceiling = assess_staged.Ceiling("not_in_inventory", "red_flag")
    out = assess_staged.gated_outcome("x")
    subject = out.__class__(
        out.extraction.__class__(SILENT, (), "r", True, ()),
        out.route.__class__("abstain", "high", "subject"),
        assess_staged.SUBJECT_NOT_DIRECT, None, (),
    )  # fmt: skip
    kept = assess_staged.apply_ceiling(RUBRIC, subject, ceiling)
    assert kept == subject
    assert kept.abstain_reason == assess_staged.SUBJECT_NOT_DIRECT


def test_cli_gate_ceiling_needs_staged(engine) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", ["Text."])
    result = invoke(
        FakeLLM({}), FakeLLM({}), "--entity", str(eid), "--criterion", "iso17100",
        "--no-staged", "--gate-ceiling",
    )  # fmt: skip
    assert result.exit_code == 2
    assert "--gate-ceiling needs --staged" in result.output


def test_cli_gate_ceiling_off_abstains_on_runs_and_caps(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", [TEXT])
    store_brief(engine, eid, [offering(ids[0], relation="mentioned_only")])
    args = ("--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED)
    llm, ver = FakeLLM(_strong(ids[0])), FakeLLM(VERIFIER)
    off = invoke(llm, ver, *args)
    assert off.exit_code == 0, off.output
    assert llm.prompts == []
    on = invoke(llm, ver, *args, "--gate-ceiling")
    assert on.exit_code == 0, on.output
    assert len(llm.prompts) == 1
    assert "relation mentioned_only" in llm.prompts[0]  # the lowered item is in the context
    first, second = assessments(engine)
    assert (first.status, first.abstain_reason) == (SILENT, "not_self_delivered")
    assert (second.status, second.abstain_reason) == ("standard", "not_self_delivered")
    assert len(set(_hashes(engine))) == 2


def test_cli_gate_ceiling_keeps_hard_abstention(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", [TEXT])
    store_brief(engine, eid, [offering(ids[0], relation="resold")])
    llm = FakeLLM(_strong(ids[0]))
    result = invoke(
        llm, FakeLLM(VERIFIER), "--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED,
        "--gate-ceiling",
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    assert llm.prompts == []
    [row] = assessments(engine)
    assert (row.status, row.abstain_reason) == (SILENT, "not_self_delivered")


def test_cli_batch_gate_ceiling_caps(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", [TEXT])
    store_brief(engine, eid, [])  # not_in_inventory for iso17100
    answer = {"answers": [{"criterion_id": ISO.id, **_strong(ids[0])},
                          {"criterion_id": TERMS.id, "status": SILENT, "quotes": [],
                           "rationale": "No."}]}  # fmt: skip
    llm = FakeLLM(answer)
    result = invoke(
        llm, FakeLLM(VERIFIER), "--entity", str(eid), *BARE_STAGED, "--batch", "--gate-ceiling"
    )
    assert llm.prompts, result.output
    rows = {r.criterion_id: r for r in assessments(engine)}
    assert (rows[ISO.id].status, rows[ISO.id].abstain_reason) == ("weak", "not_in_inventory")


# --- Proposal 2: subject match ------------------------------------------------------------------


def test_subject_rule_added_once_after_discipline() -> None:
    for prompt, default in ((_single(subject_match=True), _single()),
                            (_batch(subject_match=True), _batch())):  # fmt: skip
        assert prompt.count(assess_staged.SUBJECT_MATCH) == 1
        assert prompt.index(assess_staged.SUBJECT_MATCH) == prompt.index(
            assess_staged.DISCIPLINE
        ) + len(assess_staged.DISCIPLINE)
        assert prompt.replace(assess_staged.SUBJECT_MATCH, "", 1) == default


def test_subject_rule_text_is_neutral() -> None:
    words = set(re.findall(r"[a-z]+", assess_staged.SUBJECT_MATCH.lower()))
    assert not words & {"iso", "translation", "certified", "certification", "terms", "language"}
    assert {"direct", "adjacent", "none"} <= words


@pytest.mark.parametrize(("subject", "status", "reason", "verifier_calls"), [
    ("direct", "strong", None, 1),
    ("adjacent", SILENT, "subject_not_direct", 0),
    ("none", SILENT, "subject_not_direct", 0),
])  # fmt: skip
def test_subject_match_routes(subject, status, reason, verifier_calls) -> None:
    it = item(chunk_id=1)
    llm, ver = FakeLLM(_strong(1, subject)), FakeLLM(VERIFIER)
    got = assess_staged.assess_staged(
        llm, ver, RUBRIC, ISO, [(1, TEXT)], brief(it), [it], run_id=1, subject_match=True
    )
    assert (got.extraction.status, got.abstain_reason) == (status, reason)
    assert len(ver.prompts) == verifier_calls


def test_subject_match_missing_field_is_an_error() -> None:
    it = item(chunk_id=1)
    with pytest.raises(AssessError, match="subject_match"):
        assess_staged.assess_staged(
            FakeLLM(_strong(1)), FakeLLM(VERIFIER), RUBRIC, ISO, [(1, TEXT)], brief(it), [it],
            run_id=1, subject_match=True,
        )  # fmt: skip


def test_subject_match_off_ignores_field() -> None:
    it = item(chunk_id=1)
    got = assess_staged.assess_staged(
        FakeLLM(_strong(1, "adjacent")), FakeLLM(VERIFIER), RUBRIC, ISO, [(1, TEXT)], brief(it),
        [it], run_id=1,
    )  # fmt: skip
    assert got.extraction.status == "strong"


def test_batch_subject_match_adjacent_is_silent() -> None:
    it = item(chunk_id=1)
    units = [assess_staged.BatchUnit(ISO, ((1, TEXT),), (it,))]
    llm = FakeLLM({"answers": [{"criterion_id": ISO.id, **_strong(1, "adjacent")}]})
    out = assess_staged.assess_staged_batch(
        llm, FakeLLM(VERIFIER), RUBRIC, units, brief(it), run_id=1, subject_match=True
    )
    assert (out[ISO.id].extraction.status, out[ISO.id].abstain_reason) == (
        SILENT, "subject_not_direct",
    )  # fmt: skip
    assert assess_staged.SUBJECT_MATCH in llm.prompts[0]


@pytest.mark.parametrize("extra", [(), ("--calibrate-weak", *BARE_STAGED)])
def test_cli_subject_match_bad_combinations_exit_2(engine, extra) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", ["Text."])
    result = invoke(
        FakeLLM({}), FakeLLM({}), "--entity", str(eid), "--criterion", "iso17100",
        "--subject-match", *extra,
    )  # fmt: skip
    assert result.exit_code == 2
    assert assessments(engine) == []


def test_cli_subject_match_changes_prompt_hash_and_stores_silent(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", [TEXT])
    store_brief(engine, eid, [offering(ids[0])])
    args = ("--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED)
    llm = FakeLLM(_strong(ids[0], "adjacent"))
    off = invoke(llm, FakeLLM(VERIFIER), *args)
    assert off.exit_code == 0, off.output
    on = invoke(llm, FakeLLM(VERIFIER), *args, "--subject-match")
    assert on.exit_code == 0, on.output
    assert assess_staged.SUBJECT_MATCH not in llm.prompts[0]
    assert assess_staged.SUBJECT_MATCH in llm.prompts[1]
    first, second = assessments(engine)
    assert first.status == "strong"
    assert (second.status, second.abstain_reason) == (SILENT, "subject_not_direct")
    assert len(set(_hashes(engine))) == 2


# --- CV-10-SG-OBS: the parsed subject label is carried to the outcome and stdout -----------------

SILENT_ADJACENT = {"status": SILENT, "quotes": [], "rationale": "r", "subject_match": "adjacent"}


@pytest.mark.parametrize(("answer", "expected"), [
    (SILENT_ADJACENT, "adjacent"),
    (_strong(1, "direct"), "direct"),
])  # fmt: skip
def test_outcome_carries_subject_label(answer, expected) -> None:
    it = item(chunk_id=1)
    got = assess_staged.assess_staged(
        FakeLLM(answer), FakeLLM(VERIFIER), RUBRIC, ISO, [(1, TEXT)], brief(it), [it], run_id=1,
        subject_match=True,
    )  # fmt: skip
    assert got.subject == expected


def test_outcome_subject_none_when_flag_off() -> None:
    it = item(chunk_id=1)
    got = assess_staged.assess_staged(
        FakeLLM(SILENT_ADJACENT), FakeLLM(VERIFIER), RUBRIC, ISO, [(1, TEXT)], brief(it), [it],
        run_id=1,
    )  # fmt: skip
    assert got.subject is None


def test_batch_outcome_carries_subject_label() -> None:
    it = item(chunk_id=1)
    units = [assess_staged.BatchUnit(ISO, ((1, TEXT),), (it,))]
    llm = FakeLLM({"answers": [{"criterion_id": ISO.id, **SILENT_ADJACENT}]})
    out = assess_staged.assess_staged_batch(
        llm, FakeLLM(VERIFIER), RUBRIC, units, brief(it), run_id=1, subject_match=True
    )
    assert out[ISO.id].subject == "adjacent"


def test_cli_prints_subject_only_with_flag(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", [TEXT])
    store_brief(engine, eid, [offering(ids[0])])
    args = ("--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED)
    llm = FakeLLM(SILENT_ADJACENT)
    off = invoke(llm, FakeLLM(VERIFIER), *args)
    assert off.exit_code == 0, off.output
    assert not any(line.startswith("subject") for line in off.output.splitlines())
    on = invoke(llm, FakeLLM(VERIFIER), *args, "--subject-match")
    assert on.exit_code == 0, on.output
    lines = on.output.splitlines()
    rationale = next(i for i, line in enumerate(lines) if line.startswith("rationale"))
    assert lines[rationale + 1] == "subject adjacent"


def test_apply_ceiling_keeps_pre_cap_status() -> None:
    """D-018 (round 513): a lowering ceiling records the pre-cap status; a no-op does not."""
    ceiling = assess_staged.Ceiling("not_in_inventory", "weak")
    out = assess_staged.gated_outcome("x")
    strong = out.__class__(
        out.extraction.__class__("strong", (), "r", True, ()),
        out.route.__class__("accept", "high", "ok"), None, None, (),
    )  # fmt: skip
    capped = assess_staged.apply_ceiling(RUBRIC, strong, ceiling)
    assert (capped.extraction.status, capped.precap_status) == ("weak", "strong")
    assert capped.cap_reason == "gate_ceiling:not_in_inventory"
    already = assess_staged.apply_ceiling(RUBRIC, capped, ceiling)
    assert (already.precap_status, already.cap_reason) == ("strong", capped.cap_reason)
    low = out.__class__(
        out.extraction.__class__("weak", (), "r", True, ()),
        out.route.__class__("accept", "high", "ok"), None, None, (),
    )  # fmt: skip
    kept = assess_staged.apply_ceiling(RUBRIC, low, ceiling)
    assert (kept.precap_status, kept.cap_reason) == (None, None)


def test_cli_gate_ceiling_stores_pre_cap_status(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", [TEXT])
    store_brief(engine, eid, [])  # not_in_inventory: capped at weak
    result = invoke(
        FakeLLM(_strong(ids[0])), FakeLLM(VERIFIER), "--entity", str(eid), "--criterion",
        "iso17100", *BARE_STAGED, "--gate-ceiling",
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    [row] = assessments(engine)
    assert (row.status, row.precap_status, row.cap_reason) == (
        "weak", "strong", "gate_ceiling:not_in_inventory")  # fmt: skip
