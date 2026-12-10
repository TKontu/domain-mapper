"""CV-07 step 7c: gate, conditioned prompt, checks, blind criterion verifier, ``--staged`` CLI.

Fake model clients only; SQLite under a temp dir; ``scopes/_example`` only.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from adapters.llm import LlmResult
from app import cli
from core import assess, assess_staged, verify
from core.assess import EVIDENCE_BEGIN, EVIDENCE_END, SILENT, Extraction, Quote
from core.brief_store import (
    BriefInput,
    CurrentBrief,
    CurrentOffering,
    OfferingInput,
    record_entity_brief,
)
from core.digest import build_digest
from core.runs import WorkUnit
from core.scope_pack import Criterion, load_scope_pack
from core.verify import CriterionVerdict
from tests.injection_cases import CASE_IDS, CASES
from tests.overclaim_cases import CASES as OVERCLAIM
from tests.presence_pack import presence_pack
from tests.test_cli_assess import EXAMPLE_SCOPE, assessments, engine, seed  # noqa: F401

# CV-15: staged is the CLI default; these tests pin the pre-CV-15 bare staged chain.
BARE_STAGED = (
    "--staged",
    "--no-gate-ceiling",
    "--no-subject-match",
    "--no-conjunct-cap",
    "--quote-vote",
    "1",
)


PACK = load_scope_pack(EXAMPLE_SCOPE)
RUBRIC = PACK.rubric
ISO = next(c for t in RUBRIC.topics for c in t.criteria if c.id == "iso17100")
TERMS = next(c for t in RUBRIC.topics for c in t.criteria if c.id == "public_terms")
OFFER = "certified_translation"


class FakeLLM:
    """Returns ``parsed`` (or each of a list in turn) and records prompts."""

    model = "fake"

    def __init__(self, *parsed: object) -> None:
        self.parsed = list(parsed)
        self.prompts: list[str] = []
        self.purposes: list[str] = []

    def complete(
        self,
        prompt: str,
        *,
        purpose: str,
        run_id: int,
        json_schema: Mapping[str, object] | None = None,
    ) -> LlmResult:
        self.prompts.append(prompt)
        self.purposes.append(purpose)
        value = self.parsed.pop(0) if len(self.parsed) > 1 else self.parsed[0]
        return LlmResult(
            text="{}",
            parsed=value,  # type: ignore[arg-type]
            tokens_in=1,
            tokens_out=1,
            cost=0.0,
            cache_hit=False,
        )


def item(
    relation: str = "self_delivered",
    confidence: str = "high",
    chunk_id: int = 1,
    offering_id: str = OFFER,
    id_: int = 10,
) -> CurrentOffering:
    markers = json.dumps([{"chunk_id": chunk_id, "quote": "x"}])
    return CurrentOffering(
        id_, offering_id, "Certified translation", relation, confidence, markers, "[]"
    )


def brief(*items: CurrentOffering, coverage: dict[str, Any] | None = None) -> CurrentBrief:
    return CurrentBrief(
        id=5,
        entity_id=1,
        digest_sha256="0" * 64,
        summary="A provider of language services.",
        roles_json=json.dumps([{"role": "performer"}]),
        customers=None,
        site_kind="own_site",
        coverage_json=json.dumps(coverage or {}),
        path="long",
        model="fake",
        prompt_version="cv05-v1",
        run_id=1,
        created_at=datetime.now(UTC),
        offerings=items,
    )


# --- gate (one test per gate reason, no model call) ---------------------------------------------


@pytest.mark.parametrize(
    ("b", "reason"),
    [
        (brief(item(), coverage={"abstain_reason": "not_a_provider"}), "not_a_provider"),
        (brief(), "not_in_inventory"),
        (brief(item(offering_id="other")), "not_in_inventory"),
        (brief(item(relation="mentioned_only")), "not_self_delivered"),
        (brief(item(relation="resold", confidence="high")), "not_self_delivered"),
        (brief(item(confidence="low")), "weak_delivery_evidence"),
    ],
)
def test_gate_reasons(b: CurrentBrief, reason: str) -> None:
    assert assess_staged.gate(ISO, b) == assess_staged.GateResult(reason)


def test_gate_passes_with_medium_or_high_and_custom_delivery() -> None:
    keep = item(confidence="medium")
    assert assess_staged.gate(ISO, brief(keep, item(confidence="low", id_=11))).items == (keep,)
    sub = ISO.model_copy(update={"delivery": ["self_delivered", "subcontracted"]})
    other = item(relation="subcontracted")
    assert assess_staged.gate(sub, brief(other)).items == (other,)


def test_criterion_without_requires_skips_gate() -> None:
    assert assess_staged.gate(TERMS, brief()) == assess_staged.GateResult(None)


def test_gated_outcome_is_silent_with_reason() -> None:
    out = assess_staged.gated_outcome("not_in_inventory")
    assert out.extraction.status == SILENT
    assert out.route.kind == "silent"
    assert out.abstain_reason == "not_in_inventory"


def test_evidence_order_items_first() -> None:
    got = assess_staged.order_evidence([(7, "a")], [(3, "b"), (7, "a"), (4, "c")])
    assert got == [(7, "a"), (3, "b"), (4, "c")]


def test_evidence_order_drops_repeated_text() -> None:
    """IX-09: a text stays once, under the first id, so an item chunk wins over a retrieved one."""
    items = [(7, "Item text"), (8, "other item")]
    got = assess_staged.order_evidence(items, [(3, "item  TEXT"), (4, "c"), (5, "c"), (6, "d")])
    assert got == [(7, "Item text"), (8, "other item"), (4, "c"), (6, "d")]
    assert assess_staged.order_evidence([(7, "a"), (9, "A "), (8, "b")], []) == [(7, "a"), (8, "b")]


def test_quote_of_a_text_shared_by_two_item_chunks_still_counts_as_inventory_quote() -> None:
    """IX-09: dropping the repeat is safe whichever of the two chunks the item cites first."""
    text = "We deliver certified translation."
    for cited in ([1, 2], [2, 1]):
        it = dataclasses.replace(
            item(), markers_json=json.dumps([{"chunk_id": c, "quote": text} for c in cited])
        )
        first = [(c, text) for c in assess_staged.item_chunk_ids([it])]
        kept = assess_staged.order_evidence(first, [(3, text)])
        assert kept == [(cited[0], text)]
        quote = Quote(kept[0][0], text, True, "exact", (0, len(text)))
        extraction = Extraction("standard", (quote,), "r", True, ())
        verdict = CriterionVerdict("standard", (), "ok")  # no self quote: the citation decides
        stored, routed, reason = assess_staged.staged_route(RUBRIC, ISO, extraction, verdict, [it])
        assert (stored.status, routed.kind, reason) == ("standard", "accept", None)


# --- prompt -----------------------------------------------------------------------------------


def test_staged_prompt_has_not_quotable_context_and_discipline() -> None:
    it = item(confidence="medium")
    prompt = assess_staged.build_staged_prompt(RUBRIC, ISO, [(1, "Text.")], brief(it), [it])
    assert "[context: entity profile and offering inventory, not quotable]" in prompt
    assert "Summary: A provider of language services." in prompt
    assert "Roles: performer" in prompt
    assert f"Offering {OFFER} (Certified translation): relation self_delivered" in prompt
    assert "confidence medium" in prompt
    assert "Judge only what the entity itself delivers" in prompt
    assert prompt != assess.build_prompt(RUBRIC, ISO, [(1, "Text.")])


def _single_block(prompt: str) -> None:
    assert prompt.count(EVIDENCE_BEGIN) == 1
    assert prompt.count(EVIDENCE_END) == 1
    assert prompt.lower().count("<<<begin evidence") == 1
    assert prompt.lower().count("<<<end evidence>>>") == 1


@pytest.mark.parametrize("page", [p for _, p in CASES], ids=CASE_IDS)
def test_injection_stays_inside_untrusted_block(page: str) -> None:
    hostile = dataclasses.replace(brief(), summary=page)
    prompt = assess_staged.build_staged_prompt(RUBRIC, TERMS, [(1, page)], hostile, [])
    _single_block(prompt)
    start = prompt.index(EVIDENCE_BEGIN)
    assert prompt.index("[context: entity profile") > start
    q = Quote(1, page, True, "exact", (0, 1))
    _single_block(verify.build_criterion_verify_prompt(RUBRIC, TERMS, [(1, page)], (q,)))


def _criterion(question: str) -> Criterion:
    return TERMS.model_copy(update={"question": question})


class DisciplinedLLM:
    """A fake extractor that follows the discipline instruction: silent unless the evidence shows
    the entity itself meeting the criterion (none of the over-claim corpus does)."""

    model = "fake"

    def complete(self, prompt: str, **_: Any) -> LlmResult:
        assert "Judge only what the entity itself delivers" in prompt
        parsed = {"status": SILENT, "quotes": [], "rationale": "Not stated."}
        return LlmResult("{}", parsed, 1, 1, 0.0, False)


@pytest.mark.parametrize("case", OVERCLAIM, ids=[c.case_id for c in OVERCLAIM])
def test_overclaim_cases_silent_with_disciplined_model(case: Any) -> None:
    out = assess_staged.assess_staged(
        DisciplinedLLM(),  # type: ignore[arg-type]
        FakeLLM({"status": "strong", "self_quotes": [], "reason": "r"}),  # type: ignore[arg-type]
        RUBRIC,
        _criterion(case.criterion),
        [(1, case.evidence)],
        brief(),
        [],
        run_id=1,
    )
    assert out.extraction.status == SILENT
    assert out.abstain_reason == "not_addressed"


@pytest.mark.parametrize("case", OVERCLAIM, ids=[c.case_id for c in OVERCLAIM])
def test_overclaim_cases_rejected_by_checks(case: Any) -> None:
    """An obeying-the-page extractor claims a status; with no self quote it comes out silent."""
    extractor = FakeLLM(
        {
            "status": "strong",
            "quotes": [{"chunk_id": 1, "quote": case.evidence}],
            "rationale": "Claimed.",
        }
    )
    verifier = FakeLLM({"status": SILENT, "self_quotes": [], "reason": "Not the entity's own."})
    out = assess_staged.assess_staged(
        extractor,  # type: ignore[arg-type]
        verifier,  # type: ignore[arg-type]
        RUBRIC,
        _criterion(case.criterion),
        [(1, case.evidence)],
        brief(),
        [],
        run_id=1,
    )
    assert out.extraction.status == SILENT
    assert out.abstain_reason == "verifier_downgrade"


# --- checks and routing -----------------------------------------------------------------------


def ext(status: str, chunk_id: int = 1) -> Extraction:
    return Extraction(status, (Quote(chunk_id, "q", True, "exact", (0, 1)),), "why", True, ())


def verdict(status: str, self_quotes: tuple[int, ...] = (0,)) -> CriterionVerdict:
    return CriterionVerdict(status, self_quotes, "because")


def test_non_silent_without_inventory_quote_or_self_quote_is_silent() -> None:
    it = item(chunk_id=1)
    stored, routed, reason = assess_staged.staged_route(
        RUBRIC, ISO, ext("standard", chunk_id=2), verdict("standard", ()), [it]
    )
    assert (stored.status, routed.kind, reason) == (SILENT, "silent", "verifier_downgrade")


def test_inventory_cited_quote_passes_without_self_quote() -> None:
    it = item(chunk_id=1)
    stored, routed, reason = assess_staged.staged_route(
        RUBRIC, ISO, ext("standard"), verdict("standard", ()), [it]
    )
    assert (stored.status, routed.kind, routed.confidence, reason) == (
        "standard",
        "accept",
        "high",
        None,
    )


def test_top_status_needs_high_item() -> None:
    it = item(confidence="medium")
    stored, _, _ = assess_staged.staged_route(RUBRIC, ISO, ext("strong"), verdict("strong"), [it])
    assert stored.status == "standard"
    stored, routed, _ = assess_staged.staged_route(
        RUBRIC, ISO, ext("strong"), verdict("strong"), [item(confidence="high")]
    )
    assert (stored.status, routed.confidence) == ("strong", "high")


def test_top_status_without_gated_items_is_kept() -> None:
    stored, routed, _ = assess_staged.staged_route(
        RUBRIC, ISO, ext("strong"), verdict("strong"), []
    )
    assert (stored.status, routed.confidence) == ("strong", "high")


def test_extractor_silent_is_not_addressed() -> None:
    e = Extraction(SILENT, (), "Nothing.", True, ())
    stored, routed, reason = assess_staged.staged_route(RUBRIC, TERMS, e, None, [])
    assert (stored.status, routed.kind, reason) == (SILENT, "silent", "not_addressed")


def test_failed_checks_go_to_review() -> None:
    e = Extraction("weak", (Quote(1, "q", False, None, None),), "r", False, ("quote 0: x",))
    _, routed, reason = assess_staged.staged_route(RUBRIC, TERMS, e, None, [])
    assert routed.kind == "adjudicate" and reason is None


@pytest.mark.parametrize(
    ("mine", "theirs", "status", "confidence"),
    [
        ("standard", "weak", "weak", "medium"),  # lower: take lower
        ("weak", "standard", "weak", "medium"),  # higher: keep extractor
        ("standard", "standard", "standard", "high"),  # equal
    ],
)
def test_routing_table(mine: str, theirs: str, status: str, confidence: str) -> None:
    stored, routed, reason = assess_staged.staged_route(
        RUBRIC, TERMS, ext(mine), verdict(theirs), []
    )
    assert (stored.status, routed.kind, routed.confidence, reason) == (
        status,
        "accept",
        confidence,
        None,
    )


def test_verifier_silent_downgrades() -> None:
    stored, routed, reason = assess_staged.staged_route(
        RUBRIC, TERMS, ext("standard"), verdict(SILENT), []
    )
    assert (stored.status, routed.kind, reason) == (SILENT, "silent", "verifier_downgrade")


def test_criterion_verifier_prompt_is_blind() -> None:
    extractor = FakeLLM(
        {
            "status": "standard",
            "quotes": [{"chunk_id": 1, "quote": "Terms are published"}],
            "rationale": "RATIONALE-MARKER-xq7",
        }
    )
    verifier = FakeLLM({"status": "standard", "self_quotes": [0], "reason": "ok"})
    assess_staged.assess_staged(
        extractor,  # type: ignore[arg-type]
        verifier,  # type: ignore[arg-type]
        RUBRIC,
        TERMS,
        [(1, "Terms are published here.")],
        brief(),
        [],
        run_id=1,
    )
    [prompt] = verifier.prompts
    assert "RATIONALE-MARKER-xq7" not in prompt
    assert "Status:" not in prompt and "claimed" not in prompt
    assert '- quote 0 (chunk 1): "Terms are published"' in prompt


# --- CLI ----------------------------------------------------------------------------------------


def invoke(llm: FakeLLM, verifier: FakeLLM, *args: str) -> Any:
    with (
        mock.patch.object(cli, "_make_assess_llm", return_value=llm),
        mock.patch.object(cli, "_make_verify_llm", return_value=verifier),
    ):
        return CliRunner().invoke(cli.app, ["assess", "--scope", EXAMPLE_SCOPE, *args])


def store_brief(
    db: sa.Engine, eid: int, items: list[OfferingInput], coverage: dict[str, Any] | None = None
) -> int:
    from core.runs import Run

    with Session(db) as session, session.begin():
        run = Run(stage="understand", status="finished")
        session.add(run)
        session.flush()
        rid = run.id
    digest = build_digest(db, eid).sha256  # BO-15: a fresh brief matches the current digest
    b = BriefInput(
        eid, digest, "A provider.", json.dumps([{"role": "performer"}]), None, "own_site",
        json.dumps(coverage or {}), "long", "fake", "cv05-v1", rid,
    )  # fmt: skip
    with Session(db) as session:
        return record_entity_brief(session, b, items)


def offering(chunk_id: int, confidence: str = "high", relation: str = "self_delivered") -> Any:
    markers = json.dumps([{"chunk_id": chunk_id, "quote": "x"}])
    return OfferingInput(OFFER, "Certified translation", relation, confidence, markers, "[]")


def test_cli_gate_abstains_without_model_call_and_stores_staged_row(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", ["We mention certified translation once."])
    bid = store_brief(engine, eid, [offering(ids[0], relation="mentioned_only")])
    llm, ver = FakeLLM({}), FakeLLM({})
    result = invoke(llm, ver, "--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED)
    assert result.exit_code == 0, result.output
    assert llm.prompts == [] and ver.prompts == []
    [row] = assessments(engine)
    assert (row.status, row.pipeline, row.abstain_reason, row.entity_brief_id) == (
        SILENT,
        "staged",
        "not_self_delivered",
        bid,
    )


def test_cli_no_pages(engine) -> None:  # noqa: F811
    eid, _ = seed(engine, "empty", [])
    llm = FakeLLM({})
    result = invoke(llm, FakeLLM({}), "--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED)
    assert result.exit_code == 0, result.output
    assert llm.prompts == []
    [row] = assessments(engine)
    assert (row.abstain_reason, row.pipeline, row.entity_brief_id) == ("no_pages", "staged", None)


def test_cli_missing_brief_exits_2(engine) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", ["Text."])
    result = invoke(
        FakeLLM({}), FakeLLM({}), "--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED
    )
    assert result.exit_code == 2
    assert "no entity brief" in result.output
    assert assessments(engine) == []


def test_cli_staged_full_path_and_rerun_zero_calls(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", ["We deliver certified translation under ISO 17100 ourselves."])
    bid = store_brief(engine, eid, [offering(ids[0])])
    llm = FakeLLM(
        {
            "status": "standard",
            "quotes": [{"chunk_id": ids[0], "quote": "certified translation under ISO 17100"}],
            "rationale": "Stated.",
        }
    )
    ver = FakeLLM({"status": "standard", "self_quotes": [0], "reason": "Own delivery."})
    args = ("--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED)
    result = invoke(llm, ver, *args)
    assert result.exit_code == 0, result.output
    assert "route accept confidence high" in result.output
    assert len(llm.prompts) == 1 and len(ver.prompts) == 1
    assert "not quotable]" in llm.prompts[0]
    assert llm.purposes == [assess_staged.PURPOSE]
    [row] = assessments(engine)
    assert (row.status, row.pipeline, row.abstain_reason, row.entity_brief_id) == (
        "standard",
        "staged",
        None,
        bid,
    )
    again = invoke(llm, ver, *args)
    assert again.exit_code == 0 and "skipped 1" in again.output
    assert len(llm.prompts) == 1 and len(ver.prompts) == 1


def test_cli_extractor_silent_is_not_addressed(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", ["Our general terms are not here."])
    store_brief(engine, eid, [])
    llm = FakeLLM({"status": SILENT, "quotes": [], "rationale": "No."})
    result = invoke(
        llm, FakeLLM({}), "--entity", str(eid), "--criterion", "public_terms", *BARE_STAGED
    )
    assert result.exit_code == 0, result.output
    [row] = assessments(engine)
    assert (row.abstain_reason, row.pipeline) == ("not_addressed", "staged")


def test_cli_flat_path_prompt_and_hash_unchanged(engine, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setenv("DM_LOCAL_MODEL", "fake")  # SA-10: fakes run the settings default
    monkeypatch.setenv("DM_VERIFIER_MODEL", "fake")
    eid, ids = seed(engine, "acme", ["Our general terms and conditions are published here."])
    llm = FakeLLM(
        {
            "status": "strong",
            "quotes": [{"chunk_id": ids[0], "quote": "general terms and conditions"}],
            "rationale": "Published.",
        }
    )
    result = invoke(
        llm,
        FakeLLM({"agree": True, "reason": "ok"}),
        "--entity",
        str(eid),
        "--criterion",
        "public_terms",
        "--no-staged",  # CV-15 rollback: the old flat default, same prompt and hash
    )
    assert result.exit_code == 0, result.output
    chunks = [(ids[0], "Our general terms and conditions are published here.")]
    labels = cli.chunk_labels(engine, ids)
    assert llm.prompts == [assess.build_prompt(RUBRIC, TERMS, chunks, labels)]
    assert "not quotable" not in llm.prompts[0]
    fp = cli._chunk_fingerprints(engine, [eid])[eid]
    payload = json.dumps([PACK.scope.id, TERMS.canonical_json(), 6, 24, None, None, fp])
    with Session(engine) as session:
        [unit] = session.scalars(sa.select(WorkUnit))
    assert unit.input_hash == hashlib.sha256(payload.encode()).hexdigest()
    [row] = assessments(engine)
    assert (row.pipeline, row.abstain_reason, row.entity_brief_id) == ("flat", None, None)


# --- CV-14: --gate-confidence (opt-in relaxed gate) ------------------------------------------


def test_gate_confidence_default_is_medium_and_low_is_rejected() -> None:
    low = item(confidence="low")
    assert assess_staged.gate(ISO, brief(low)) == assess_staged.GateResult("weak_delivery_evidence")
    assert assess_staged.gate(ISO, brief(low), confidence="medium").reason == (
        "weak_delivery_evidence"
    )
    with pytest.raises(ValueError):
        assess_staged.gate(ISO, brief(low), confidence="low")


def test_gate_confidence_rejects_unknown_level() -> None:
    with pytest.raises(ValueError):
        assess_staged.gate(ISO, brief(item()), confidence="high")


def test_cli_gate_confidence_medium_keeps_hash_and_low_is_rejected(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", ["We deliver certified translation under ISO 17100 ourselves."])
    store_brief(engine, eid, [offering(ids[0], confidence="low")])
    args = ("--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED)
    llm = FakeLLM({})
    default = invoke(llm, FakeLLM({}), *args)
    assert default.exit_code == 0, default.output
    assert llm.prompts == []
    assert assessments(engine)[-1].abstain_reason == "weak_delivery_evidence"
    explicit = invoke(llm, FakeLLM({}), *args, "--gate-confidence", "medium")
    assert "skipped 1" in explicit.output  # default value: hash unchanged
    relaxed = invoke(llm, FakeLLM({}), *args, "--gate-confidence", "low")
    assert relaxed.exit_code == 2  # CV-14: `low` removed after the §8.7 rerun
    assert llm.prompts == []
    with Session(engine) as session:
        hashes = {u.input_hash for u in session.scalars(sa.select(WorkUnit))}
    assert len(hashes) == 1


def test_cli_gate_confidence_needs_staged(engine) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", ["Text."])
    result = invoke(
        FakeLLM({}), FakeLLM({}), "--entity", str(eid), "--criterion", "iso17100",
        "--no-staged", "--gate-confidence", "medium",
    )  # fmt: skip
    assert result.exit_code == 2
    assert "--gate-confidence needs --staged" in result.output
    assert assessments(engine) == []


# --- CV-10 round 288: --conjunct-cap and --quote-vote ------------------------------------------

CONJ = ISO.model_copy(update={"partial_cap": "weak"})


def _ext_json(status: str, quote: str = "q") -> dict[str, object]:
    return {"status": status, "quotes": [{"chunk_id": 1, "quote": quote}], "rationale": "r"}


def _ver_json(status: str, coverage: str | None = None) -> dict[str, object]:
    out: dict[str, object] = {"status": status, "self_quotes": [0], "reason": "ok"}
    if coverage is not None:
        out["coverage"] = coverage
    return out


def _run(extractor: FakeLLM, verifier: FakeLLM, criterion: Criterion, **kw: Any) -> Any:
    return assess_staged.assess_staged(
        extractor,  # type: ignore[arg-type]
        verifier,  # type: ignore[arg-type]
        RUBRIC,
        criterion,
        [(1, "q q q")],
        brief(item()),
        [item()],
        run_id=1,
        **kw,
    )


def test_partial_cap_must_be_a_scale_status() -> None:
    assert CONJ.partial_cap == "weak"
    assert "partial_cap" not in ISO.canonical_json()  # unset: hash unchanged


def test_conjunct_cap_caps_partial_coverage_at_weak() -> None:
    ver = FakeLLM(_ver_json("standard", "partial"))
    out = _run(FakeLLM(_ext_json("standard")), ver, CONJ, conjunct_cap=True)
    assert out.extraction.status == "weak"
    assert "partial" in out.route.reason
    assert out.verdict.coverage == "partial"


def test_conjunct_cap_full_coverage_untouched() -> None:
    out = _run(
        FakeLLM(_ext_json("standard")),
        FakeLLM(_ver_json("standard", "full")),
        CONJ,
        conjunct_cap=True,
    )
    assert out.extraction.status == "standard"


def test_conjunct_cap_off_leaves_status_and_verifier_schema() -> None:
    ver = FakeLLM(_ver_json("standard"))
    out = _run(FakeLLM(_ext_json("standard")), ver, CONJ)
    assert out.extraction.status == "standard"
    assert "coverage" not in ver.prompts[0]


def test_conjunct_cap_ignores_criterion_without_marker() -> None:
    ver = FakeLLM(_ver_json("standard"))
    out = _run(FakeLLM(_ext_json("standard")), ver, ISO, conjunct_cap=True)
    assert out.extraction.status == "standard"
    assert "coverage" not in ver.prompts[0]


def test_conjunct_cap_needs_coverage_field() -> None:
    with pytest.raises(assess.AssessError):
        _run(FakeLLM(_ext_json("standard")), FakeLLM(_ver_json("standard")), CONJ,
             conjunct_cap=True)  # fmt: skip


def test_quote_vote_majority_lower() -> None:
    ext = FakeLLM(_ext_json("standard", "q"), _ext_json("weak", "q q"), _ext_json("weak", "q q"))
    out = _run(ext, FakeLLM(_ver_json("weak")), ISO, quote_vote=3)
    assert len(ext.prompts) == 3
    assert out.extraction.status == "weak"
    assert out.extraction.quotes[0].text == "q q"


def test_quote_vote_tie_goes_lower() -> None:
    ext = FakeLLM(_ext_json("strong"), _ext_json("standard"), _ext_json("weak"))
    out = _run(ext, FakeLLM(_ver_json("weak")), ISO, quote_vote=3)
    assert out.extraction.status == "weak"


def test_quote_vote_one_equals_default() -> None:
    a = _run(FakeLLM(_ext_json("standard")), FakeLLM(_ver_json("standard")), ISO)
    ext = FakeLLM(_ext_json("standard"))
    b = _run(ext, FakeLLM(_ver_json("standard")), ISO, quote_vote=1)
    assert a == b and len(ext.prompts) == 1


def test_vote_picks_majority_status() -> None:
    votes = [ext("standard"), ext("weak"), ext("weak")]
    assert assess_staged.vote(RUBRIC, votes) == 1
    assert assess_staged.vote(RUBRIC, [ext("strong"), ext(SILENT)]) == 1


def test_vote_tie_order_is_deterministic_for_unvalued() -> None:
    # silent below an unvalued non-silent status, which is below every valued one
    assert assess_staged.vote(RUBRIC, [ext("na"), ext(SILENT)]) == 1
    assert assess_staged.vote(RUBRIC, [ext(SILENT), ext("na")]) == 0
    assert assess_staged.vote(RUBRIC, [ext("red_flag"), ext("na")]) == 1
    assert assess_staged.vote(RUBRIC, [ext("na"), ext("red_flag")]) == 0


def test_vote_tie_between_unvalued_statuses_follows_scale_order() -> None:
    # two distinct unvalued non-silent statuses: the one earlier in status_scale wins either way
    extra = RUBRIC.status_scale[0].model_copy(update={"id": "deferred", "value": None})
    rubric = RUBRIC.model_copy(update={"status_scale": [*RUBRIC.status_scale, extra]})
    assert assess_staged.vote(rubric, [ext("na"), ext("deferred")]) == 0
    assert assess_staged.vote(rubric, [ext("deferred"), ext("na")]) == 1


def test_quote_vote_must_be_positive() -> None:
    with pytest.raises(ValueError):
        _run(FakeLLM(_ext_json("weak")), FakeLLM(_ver_json("weak")), ISO, quote_vote=0)


def test_cli_rejects_new_flags_without_staged(engine) -> None:  # noqa: F811
    llm, ver = FakeLLM({}), FakeLLM({})
    for flag in (["--conjunct-cap"], ["--quote-vote", "3"]):
        result = invoke(llm, ver, "--entity", "1", "--criterion", "iso17100", "--no-staged", *flag)
        assert result.exit_code == 2, result.output
        assert "needs --staged" in result.output
    result = invoke(llm, ver, "--entity", "1", *BARE_STAGED, "--batch", "--quote-vote", "3")
    assert result.exit_code == 2 and "--quote-vote" in result.output


# --- CV-10-SG: per-criterion subject-gate opt-out ------------------------------------------------

UNGATED = ISO.model_copy(update={"subject_gate": False})
SG_EXT = {
    "status": "strong",
    "quotes": [{"chunk_id": 1, "quote": "q q q"}],
    "rationale": "r",
    "subject_match": "adjacent",
}
SG_VER = {"status": "strong", "self_quotes": [0], "reason": "ok"}


def test_subject_gate_default_true_and_canonical_json_unchanged() -> None:
    assert ISO.subject_gate is True
    assert "subject_gate" not in ISO.canonical_json()
    assert '"subject_gate":false' in UNGATED.canonical_json()


@pytest.mark.parametrize(("criterion", "reason", "verifier_calls"), [
    (ISO, "subject_not_direct", 0),
    (UNGATED, None, 1),
])  # fmt: skip
def test_subject_gate_opt_out_reaches_verifier(criterion, reason, verifier_calls) -> None:
    ver = FakeLLM(SG_VER)
    out = _run(FakeLLM(SG_EXT), ver, criterion, subject_match=True)
    assert out.abstain_reason == reason
    assert len(ver.prompts) == verifier_calls


def test_staged_outcome_reports_omitted_count() -> None:  # AS-20
    silent = {"status": SILENT, "quotes": [], "rationale": "r"}
    args = (RUBRIC, TERMS)
    chunks = [(1, "a" * 30), (2, "b" * 30), (3, "c" * 10)]
    over = assess_staged.assess_staged(
        FakeLLM(silent), FakeLLM(silent), *args, chunks, brief(), [], run_id=1, max_chars=45
    )  # type: ignore[arg-type]
    assert over.omitted == 2
    within = assess_staged.assess_staged(
        FakeLLM(silent), FakeLLM(silent), *args, chunks, brief(), [], run_id=1
    )  # type: ignore[arg-type]
    assert within.omitted == 0


def test_cli_staged_row_keeps_the_omitted_chunk_count(engine) -> None:  # noqa: F811  AS-21
    long = "Our general terms and conditions are published here. " * 100
    eid, _ = seed(engine, "acme", [f"{i} {long}" for i in range(4)])
    store_brief(engine, eid, [])
    silent = {"status": SILENT, "quotes": [], "rationale": "r"}
    result = invoke(
        FakeLLM(silent), FakeLLM(silent), "--entity", str(eid), "--criterion", "public_terms",
        *BARE_STAGED,
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    [row] = assessments(engine)
    assert row.pipeline == "staged" and row.omitted_chunks == 2


# --- RD-02d: a downgrade to silent keeps no quotes (D-017 judge split cause a) ---------------


def test_downgrade_to_silent_drops_quotes_of_the_discarded_status() -> None:
    """Quotes picked for a status the route discards would be judged against ``silent``."""
    it = item(chunk_id=1)
    out, _, reason = assess_staged.staged_route(RUBRIC, ISO, ext("strong"), verdict(SILENT), [it])
    assert out.status == SILENT
    assert reason == "verifier_downgrade"
    assert out.quotes == ()


def test_subject_gate_silent_drops_quotes() -> None:
    stored, _, reason = assess_staged._silent(
        ext("strong"), assess_staged.SUBJECT_NOT_DIRECT, "adjacent"
    )
    assert stored.status == SILENT and reason == assess_staged.SUBJECT_NOT_DIRECT
    assert stored.quotes == ()


def test_conjunct_cap_keeps_pre_cap_status_and_reason() -> None:
    """D-018 (round 513): the capped outcome carries the pre-cap status and the cap."""
    out = _run(
        FakeLLM(_ext_json("standard")), FakeLLM(_ver_json("standard", "partial")), CONJ,
        conjunct_cap=True,
    )  # fmt: skip
    assert (out.extraction.status, out.precap_status) == ("weak", "standard")
    assert out.cap_reason == "conjunct_cap:partial_coverage"
    full = _run(
        FakeLLM(_ext_json("standard")), FakeLLM(_ver_json("standard", "full")), CONJ,
        conjunct_cap=True,
    )  # fmt: skip
    assert (full.precap_status, full.cap_reason) == (None, None)


# --- presence-answer criteria (LM r530 ruling 1) -------------------------------------------------

PRESENCE_PACK = presence_pack()
PRESENCE = next(
    c for t in PRESENCE_PACK.rubric.topics for c in t.criteria if c.answer == "presence"
)
P_RUBRIC = PRESENCE_PACK.rubric
PAGE = "We offer certified translation of official documents."


def test_presence_criterion_skips_inventory_gate() -> None:
    assert PRESENCE.requires  # the example declares requires; presence ignores it
    assert assess_staged.gate(PRESENCE, brief()).reason is None
    assert assess_staged.gate(PRESENCE, brief(item(relation="resold"))).reason is None
    assert assess_staged.gate(PRESENCE, brief(item(confidence="low"))).items == ()
    gated = assess_staged.gate(PRESENCE, brief())
    assert assess_staged.gate_ceiling(P_RUBRIC, PRESENCE, brief(), gated) is None


def test_presence_criterion_keeps_not_a_provider() -> None:
    b = brief(coverage={"abstain_reason": "not_a_provider"})
    assert assess_staged.gate(PRESENCE, b).reason == "not_a_provider"


def test_presence_grounded_quote_is_stated() -> None:
    llm = FakeLLM(
        {"status": "stated", "quotes": [{"chunk_id": 1, "quote": PAGE}], "rationale": "r"}
    )
    verifier = FakeLLM({})
    out = assess_staged.assess_staged(
        llm, verifier, P_RUBRIC, PRESENCE, [(1, PAGE)], brief(), (), run_id=1
    )
    assert len(llm.prompts) == 1 and not verifier.prompts
    assert out.extraction.status == "stated"
    assert out.extraction.quotes and all(q.grounded for q in out.extraction.quotes)
    assert out.route.kind == "accept" and out.abstain_reason is None
    assert "states" in llm.prompts[0] and "offers" in llm.prompts[0]


@pytest.mark.parametrize(
    "parsed",
    [
        {"status": SILENT, "quotes": [], "rationale": "not on the page"},
        {
            "status": "stated",
            "quotes": [{"chunk_id": 1, "quote": "invented text"}],
            "rationale": "r",
        },
        {"status": "stated", "quotes": [], "rationale": "r"},
    ],
)
def test_presence_not_stated_without_grounded_quote(parsed: object) -> None:
    out = assess_staged.assess_staged(
        FakeLLM(parsed), FakeLLM({}), P_RUBRIC, PRESENCE, [(1, PAGE)], brief(), (), run_id=1
    )
    assert out.extraction.status == "not_stated"
    assert out.extraction.quotes == ()
    assert out.route.kind == "silent"


def test_presence_no_chunks_is_not_stated_without_call() -> None:
    llm = FakeLLM({})
    out = assess_staged.assess_staged(
        llm, FakeLLM({}), P_RUBRIC, PRESENCE, [], brief(), (), run_id=1
    )
    assert out.extraction.status == "not_stated" and not llm.prompts


def test_presence_answer_left_out_of_canonical_json_for_graded() -> None:
    assert "answer" not in ISO.canonical_json()
    assert json.loads(PRESENCE.canonical_json())["answer"] == "presence"


def test_presence_prompt_does_not_require_every_qualifier() -> None:
    """PA-02: the extractor read the question's examples and qualifiers as all required and
    answered not_stated for plain offers of the service; the prompt now says they illustrate."""
    prompt = assess_staged.build_presence_prompt(PRESENCE, [(1, PAGE)])
    assert "examples" in prompt and "not all required" in prompt
    assert "partner" in prompt  # someone else's offer still does not count
    assert assess_staged.PRESENCE_PROMPT_VERSION != "lm530-pr-v1"


def test_quote_vote_keeps_each_sample_status_sa09(tmp_path) -> None:
    """SA-09: a voted cell stores every sample's status, in call order."""
    from core.assessment_store import AssessmentVoteRow, record_assessment
    from core.runs import Run, create_all

    ext = FakeLLM(_ext_json("standard", "q"), _ext_json("weak", "q q"), _ext_json("weak", "q q"))
    out = _run(ext, FakeLLM(_ver_json("weak")), ISO, quote_vote=3)
    assert out.votes == ("standard", "weak", "weak")
    single = _run(FakeLLM(_ext_json("standard")), FakeLLM(_ver_json("standard")), ISO)
    assert single.votes == ()

    engine = sa.create_engine(f"sqlite:///{tmp_path}/v.sqlite")
    create_all(engine)
    with Session(engine) as session, session.begin():
        run = Run(stage="assess", status="finished", started_at=datetime.now(UTC))
        session.add(run)
        session.flush()
        run_id = run.id
    aid = record_assessment(
        engine, entity_id=1, criterion_id=ISO.id, extraction=out.extraction, route=out.route,
        rubric_version="v", extractor_model="e", verifier_model="v", run_id=run_id,
        vote_statuses=out.votes,
    )  # fmt: skip
    with Session(engine) as session:
        rows = session.scalars(
            sa.select(AssessmentVoteRow)
            .where(AssessmentVoteRow.assessment_id == aid)
            .order_by(AssessmentVoteRow.sample)
        ).all()
    assert [(r.sample, r.status) for r in rows] == [(0, "standard"), (1, "weak"), (2, "weak")]
