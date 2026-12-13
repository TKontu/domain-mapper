"""ASSESS-721: the default gate ceiling does not ask a reserved question whose offering the
profile does not list, and such a pair is opened again by its own input hash.

Offline only (fake model clients); ``scopes/_example`` and synthetic data only (D-003).
"""

from __future__ import annotations

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app import cli
from core import assess_staged
from core.assess import SILENT
from core.assessment_store import current_assessments
from core.runs import WorkUnit
from tests.test_assess_staged import ISO, PACK, RUBRIC, FakeLLM, brief, invoke, offering
from tests.test_assess_staged import store_brief as store
from tests.test_cli_assess import assessments, engine, evidence, seed  # noqa: F401

TEXT = "We deliver certified translation under ISO 17100 ourselves."
VERIFIER = {"status": "strong", "self_quotes": [0], "reason": "ok", "coverage": "full"}

# Work unit hashes of commit 4746c04 (before ASSESS-721), seeded as in _case.
BASE_HASHES = {
    "accepted": "2c8ff90c77014746d9ac6de68de8e77c6a3ceaa738a594011eea7e0fb77b9f89",
    "mentioned_only": "c092b5dd2155ea9fe2269a378e1d78d13dd41f9e0732e283e9e4d9b015c0feb4",
    "weak": "b54456ddeac6a70d9d62fab3b6a59734be6356b0d62d77ba74a9b3d2de6cd271",
    "other_party": "c092b5dd2155ea9fe2269a378e1d78d13dd41f9e0732e283e9e4d9b015c0feb4",
    "not_a_provider": "6625c7e4f8b5993528fcfb028a623c69fb882c1676e791638eed121c536100d2",
    "not_reserved": "0b70b48b96be80b2f74610003a784745b596360d530b20815f10796ed1672bf6",
    "ceiling_off": "b0596564a9edc35a06b77365ce1c512efa2f9ba18dc773889c342ce1925e8b15",
    "batch": "c938d0dd0b6006104acb5dd47fea75dedac19f1251aa2e0000dafb176db8ff3d",
}
BASE_CLOSED_HASH = "8715303e5c90c14f8341aa7087767e13935eb215c6ad535d775f6dcc145dc4aa"


@pytest.fixture(autouse=True)
def _clear_caches() -> None:
    cli._STALE_WARNED.clear()
    cli._DIGEST_SHA.clear()


def _llm(chunk_id: int) -> FakeLLM:
    quotes = [{"chunk_id": chunk_id, "quote": TEXT}]
    return FakeLLM(
        {"status": "strong", "quotes": quotes, "rationale": "Own.", "subject_match": "direct"}
    )


def _hashes(db: sa.Engine) -> dict[str, str]:
    with Session(db) as session:
        units = session.scalars(sa.select(WorkUnit).where(WorkUnit.stage == "assess"))
        return {u.unit_key: u.input_hash for u in units}


CASES = {
    "accepted": ("iso17100", {}, None, ()),
    "mentioned_only": ("iso17100", {"relation": "mentioned_only"}, None, ()),
    "weak": ("iso17100", {"confidence": "low"}, None, ()),
    "other_party": ("iso17100", {"relation": "resold"}, None, ()),
    "not_a_provider": ("iso17100", None, {"abstain_reason": "not_a_provider"}, ()),
    "not_reserved": ("public_terms", None, None, ()),
    "ceiling_off": ("iso17100", None, None, ("--no-gate-ceiling",)),
    "batch": ("iso17100", {"confidence": "low"}, None, ("--batch",)),
}


def _case(db: sa.Engine, name: str) -> tuple[str, FakeLLM]:
    criterion, item, coverage, flags = CASES[name]
    eid, ids = seed(db, "acme", [TEXT])
    store(db, eid, [] if item is None else [offering(ids[0], **item)], coverage)
    llm = _llm(ids[0])
    which = () if "--batch" in flags else ("--criterion", criterion)
    result = invoke(llm, FakeLLM(VERIFIER), "--entity", str(eid), *which, *flags)
    assert "--batch" in flags or result.exit_code == 0, result.output  # fake batch answer: exit 1
    return _hashes(db)[f"{eid}:{criterion}"], llm


@pytest.mark.parametrize("name", CASES)
def test_hash_of_every_other_question_is_unchanged(engine, name) -> None:  # noqa: F811
    assert _case(engine, name)[0] == BASE_HASHES[name]


def test_not_in_inventory_gets_no_ceiling() -> None:
    gated = assess_staged.gate(ISO, brief())
    assert gated.reason == assess_staged.NOT_IN_INVENTORY
    assert assess_staged.gate_ceiling(RUBRIC, ISO, brief(), gated) is None


def test_default_flags_close_the_question_without_a_call(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", [TEXT])
    store(engine, eid, [])
    llm, ver = _llm(ids[0]), FakeLLM(VERIFIER)
    result = invoke(llm, ver, "--entity", str(eid), "--criterion", "iso17100")
    assert result.exit_code == 0, result.output
    assert llm.prompts == [] and ver.prompts == []
    [row] = assessments(engine)
    assert (row.status, row.abstain_reason) == (SILENT, "not_in_inventory")
    assert (row.precap_status, row.cap_reason, row.own_abstain_reason) == (None, None, None)


@pytest.mark.parametrize("scope", ["entity", "all"])
def test_batch_closes_the_question_without_a_call(engine, scope) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", [TEXT])
    store(engine, eid, [])
    llm = FakeLLM({})  # the other criterion finds no chunk, so nothing at all is asked
    which = ("--entity", str(eid)) if scope == "entity" else ("--all",)
    result = invoke(llm, FakeLLM({"status": SILENT}), *which, "--batch")
    assert result.exit_code == 0, result.output
    assert llm.prompts == []
    rows = {r.criterion_id: r for r in assessments(engine)}
    assert (rows["iso17100"].status, rows["iso17100"].abstain_reason) == (
        SILENT, "not_in_inventory",
    )  # fmt: skip


def test_standing_capped_answer_is_retired_and_kept_as_history(
    engine,  # noqa: F811
    monkeypatch,
) -> None:
    """An answer of the rule before ASSESS-721: its finished unit does not stop the new run."""
    eid, ids = seed(engine, "acme", [TEXT])
    store(engine, eid, [])
    args = ("--entity", str(eid), "--criterion", "iso17100")
    with monkeypatch.context() as old:
        old.setattr(assess_staged, "GATE_CLOSED_VERSION", assess_staged.GATE_CEILING_VERSION)
        old.setattr(
            assess_staged, "gate_ceiling",
            lambda *a: assess_staged.Ceiling("not_in_inventory", "weak"),
        )  # fmt: skip
        assert invoke(_llm(ids[0]), FakeLLM(VERIFIER), *args).exit_code == 0
    assert _hashes(engine) == {f"{eid}:iso17100": BASE_CLOSED_HASH}
    [capped] = assessments(engine)
    assert (capped.status, capped.cap_reason) == ("weak", "gate_ceiling:not_in_inventory")
    quotes = len(evidence(engine))
    assert quotes

    llm = _llm(ids[0])
    assert invoke(llm, FakeLLM(VERIFIER), *args).exit_code == 0
    assert llm.prompts == []
    kept, closed = assessments(engine)
    assert (kept.id, kept.status, kept.cap_reason) == (capped.id, "weak", capped.cap_reason)
    assert len(evidence(engine)) == quotes
    assert (closed.status, closed.abstain_reason) == (SILENT, "not_in_inventory")
    [current] = current_assessments(
        engine, entity_id=eid, criterion_id="iso17100", rubric_version=PACK.scope.version
    )
    assert current.id == closed.id

    again = invoke(llm, FakeLLM(VERIFIER), *args)  # closed once, then skipped
    assert again.exit_code == 0 and llm.prompts == []
    assert len(assessments(engine)) == 2
