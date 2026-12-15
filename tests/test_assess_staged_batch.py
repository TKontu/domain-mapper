"""CV-07 batched criteria: ``landscape assess --staged --batch --entity E``.

Fake model clients only; SQLite under a temp dir; ``scopes/_example`` only.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from adapters.llm import LlmError
from app import cli
from core import assess_staged
from core.assess import EVIDENCE_BEGIN, SILENT
from core.runs import FINISHED, Run, WorkUnit
from tests.injection_cases import CASE_IDS, CASES
from tests.test_assess_staged import (
    ISO,
    PACK,
    RUBRIC,
    TERMS,
    FakeLLM,
    _single_block,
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


ISO_TEXT = "We deliver certified translation under ISO 17100 ourselves."
TERMS_TEXT = "Our general terms and conditions are published here."
VERDICT = {"status": "standard", "self_quotes": [0], "reason": "Own delivery."}


def answer(cid: str, status: str, chunk: int, quote: str) -> dict[str, Any]:
    return {
        "criterion_id": cid,
        "status": status,
        "quotes": [{"chunk_id": chunk, "quote": quote}],
        "rationale": "Stated.",
    }


def two_pages(db: sa.Engine, relation: str = "self_delivered") -> tuple[int, list[int]]:
    eid, ids = seed(db, "acme", [ISO_TEXT, TERMS_TEXT])
    store_brief(db, eid, [offering(ids[0], relation=relation)])
    return eid, ids


def rows(db: sa.Engine) -> dict[str, Any]:
    return {r.criterion_id: r for r in assessments(db)}


def test_two_gated_criteria_one_call(engine) -> None:  # noqa: F811
    eid, ids = two_pages(engine)
    llm = FakeLLM(
        {
            "answers": [
                answer("iso17100", "standard", ids[0], "certified translation under ISO 17100"),
                answer("public_terms", "standard", ids[1], "general terms and conditions"),
            ]
        }
    )
    ver = FakeLLM(VERDICT)
    result = invoke(llm, ver, "--entity", str(eid), *BARE_STAGED, "--batch")
    assert result.exit_code == 0, result.output
    assert llm.purposes == [assess_staged.BATCH_PURPOSE]
    got = rows(engine)
    assert set(got) == {"iso17100", "public_terms"}
    assert all(r.pipeline == "staged" for r in got.values())
    assert got["iso17100"].status == "standard" and got["public_terms"].status == "standard"
    assert len(ver.prompts) == 2  # verifier runs per criterion
    # rerun with unchanged inputs: zero model calls
    again = invoke(llm, ver, "--entity", str(eid), *BARE_STAGED, "--batch")
    assert again.exit_code == 0, again.output
    assert "skipped 2" in again.output
    assert len(llm.prompts) == 1 and len(ver.prompts) == 2


def test_gated_out_stored_with_reason_and_one_call(engine) -> None:  # noqa: F811
    eid, ids = two_pages(engine, relation="mentioned_only")
    llm = FakeLLM(
        {"answers": [answer("public_terms", "standard", ids[1], "general terms and conditions")]}
    )
    result = invoke(llm, FakeLLM(VERDICT), "--entity", str(eid), *BARE_STAGED, "--batch")
    assert result.exit_code == 0, result.output
    assert len(llm.prompts) == 1
    assert "Criterion iso17100" not in llm.prompts[0]
    got = rows(engine)
    assert (got["iso17100"].status, got["iso17100"].abstain_reason) == (
        SILENT,
        "not_self_delivered",
    )
    assert got["public_terms"].status == "standard"


def test_adjudicate_route_exits_1_after_all_criteria(engine) -> None:  # noqa: F811
    eid, ids = two_pages(engine)
    llm = FakeLLM(
        {
            "answers": [
                # first in rubric order fails its quote check, so a later criterion still runs
                answer("iso17100", "standard", ids[0], "words that are on no page"),
                answer("public_terms", "standard", ids[1], "general terms and conditions"),
            ]
        }
    )
    result = invoke(llm, FakeLLM(VERDICT), "--entity", str(eid), *BARE_STAGED, "--batch")
    assert result.exit_code == 1, result.output
    got = rows(engine)
    assert set(got) == {"iso17100", "public_terms"}
    for cid, kind in (("iso17100", "adjudicate"), ("public_terms", "accept")):
        line = f"criterion {cid} status standard route {kind} assessment {got[cid].id}"
        assert line in result.output
    assert "skipped 0" in result.output
    with Session(engine) as session:
        [run] = session.scalars(sa.select(Run).where(Run.stage == "assess"))
    assert run.status == FINISHED  # as the single-criterion path closes an adjudicate outcome


@pytest.mark.parametrize(
    "bad",
    [
        [],  # missing
        "dup",
        [{"criterion_id": "public_terms", "status": "nonsense", "quotes": [], "rationale": ""}],
    ],
)
def test_missing_duplicate_or_bad_entry_falls_back(engine, bad: Any) -> None:  # noqa: F811
    eid, ids = two_pages(engine)
    iso = answer("iso17100", "standard", ids[0], "certified translation under ISO 17100")
    terms = answer("public_terms", "standard", ids[1], "general terms and conditions")
    entries = [iso, terms, terms] if bad == "dup" else [iso, *bad]
    single = {k: v for k, v in terms.items() if k != "criterion_id"}
    llm = FakeLLM({"answers": [*entries, answer("unknown_x", SILENT, ids[0], "x")]}, single)
    result = invoke(llm, FakeLLM(VERDICT), "--entity", str(eid), *BARE_STAGED, "--batch")
    assert result.exit_code == 0, result.output
    assert llm.purposes == [assess_staged.BATCH_PURPOSE, assess_staged.PURPOSE]
    assert "Criterion: " + TERMS.question in llm.prompts[1]
    got = rows(engine)
    assert got["public_terms"].status == "standard"
    assert got["iso17100"].status == "standard"


def test_size_cap_splits_batches() -> None:
    it = item(confidence="high", chunk_id=1)
    units = [
        assess_staged.BatchUnit(ISO, ((1, "certified translation under ISO 17100"),), (it,)),
        assess_staged.BatchUnit(TERMS, ((2, "general terms and conditions"),)),
    ]
    llm = FakeLLM(
        {"answers": [answer("iso17100", SILENT, 1, "x") | {"quotes": []}]},
        {"answers": [answer("public_terms", SILENT, 2, "x") | {"quotes": []}]},
    )
    out = assess_staged.assess_staged_batch(
        llm, FakeLLM(VERDICT), RUBRIC, units, brief(it), run_id=1, max_batch_chars=10
    )
    assert len(llm.prompts) == 2
    assert llm.purposes == [assess_staged.BATCH_PURPOSE] * 2
    assert set(out) == {"iso17100", "public_terms"}
    assert all(o.abstain_reason == "not_addressed" for o in out.values())


def test_size_cap_counts_criterion_heads_when_rubric_given() -> None:
    packed = [
        (assess_staged.BatchUnit(ISO, ((1, "A."),)), [(1, "A.")]),
        (assess_staged.BatchUnit(TERMS, ((2, "B."),)), [(2, "B.")]),
    ]
    evidence = sum(len(assess_staged.format_evidence(used)) for _, used in packed)
    cap = evidence + 1  # evidence alone fits; the criterion heads push it over
    assert len(assess_staged.plan_batches(packed, cap)) == 1
    batches = assess_staged.plan_batches(packed, cap, rubric=RUBRIC)
    assert [[u.criterion.id for u, _ in b] for b in batches] == [["iso17100"], ["public_terms"]]
    prompt = assess_staged.build_batch_prompt(RUBRIC, packed, None)
    for unit, used in packed:
        cost = assess_staged._unit_cost(unit, used, None, RUBRIC)
        assert cost > len(assess_staged.format_evidence(used))
        assert assess_staged._criterion_head(RUBRIC, unit.criterion) in prompt


def test_size_cap_counts_context_block_when_brief_given() -> None:
    packed = [
        (assess_staged.BatchUnit(ISO, ((1, "A."),)), [(1, "A.")]),
        (assess_staged.BatchUnit(TERMS, ((2, "B."),)), [(2, "B.")]),
    ]
    units_cost = sum(assess_staged._unit_cost(u, used, None, RUBRIC) for u, used in packed)
    b = brief()
    ctx_len = len(assess_staged.context_block(b, ()))
    assert ctx_len > 0
    cap = units_cost + ctx_len - 1  # units fit alone, but context_block pushes the batch over
    assert len(assess_staged.plan_batches(packed, cap, rubric=RUBRIC)) == 1
    assert len(assess_staged.plan_batches(packed, cap, rubric=RUBRIC, brief=None)) == 1
    batches = assess_staged.plan_batches(packed, cap, rubric=RUBRIC, brief=b)
    assert [[u.criterion.id for u, _ in batch] for batch in batches] == [
        ["iso17100"],
        ["public_terms"],
    ]


def test_size_cap_counts_deduped_union_items_in_context_block() -> None:
    it1 = item(id_=10, offering_id="certified_translation")
    it2 = item(id_=11, offering_id="interpretation")
    b = brief(it1, it2)
    packed_dup = [
        (assess_staged.BatchUnit(ISO, ((1, "A."),), (it1,)), [(1, "A.")]),
        (assess_staged.BatchUnit(TERMS, ((2, "B."),), (it1,)), [(2, "B.")]),
    ]
    packed_distinct = [
        (assess_staged.BatchUnit(ISO, ((1, "A."),), (it1,)), [(1, "A.")]),
        (assess_staged.BatchUnit(TERMS, ((2, "B."),), (it2,)), [(2, "B.")]),
    ]
    units_cost = sum(assess_staged._unit_cost(u, used, None, RUBRIC) for u, used in packed_dup)
    one_item_ctx = len(assess_staged.context_block(b, (it1,)))
    two_items_ctx = len(assess_staged.context_block(b, (it1, it2)))
    assert two_items_ctx > one_item_ctx
    # Exact fit for deduped single item, too tight once the second distinct item grows the union.
    cap = units_cost + one_item_ctx
    assert len(assess_staged.plan_batches(packed_dup, cap, rubric=RUBRIC, brief=b)) == 1
    batches = assess_staged.plan_batches(packed_distinct, cap, rubric=RUBRIC, brief=b)
    assert [[u.criterion.id for u, _ in batch] for batch in batches] == [
        ["iso17100"],
        ["public_terms"],
    ]


def test_size_cap_never_drops_single_oversized_unit_with_context() -> None:
    it = item()
    b = dataclasses.replace(brief(it), summary="x" * 600)
    packed = [(assess_staged.BatchUnit(ISO, ((1, "A."),), (it,)), [(1, "A.")])]
    total = assess_staged._unit_cost(packed[0][0], packed[0][1], None, RUBRIC) + len(
        assess_staged.context_block(b, (it,))
    )
    batches = assess_staged.plan_batches(packed, cap=total - 10, rubric=RUBRIC, brief=b)
    assert [[u.criterion.id for u, _ in batch] for batch in batches] == [["iso17100"]]


def test_assess_staged_batch_splits_on_large_brief() -> None:
    it = item(confidence="high", chunk_id=1)
    units = [
        assess_staged.BatchUnit(ISO, ((1, "certified translation under ISO 17100"),), (it,)),
        assess_staged.BatchUnit(TERMS, ((2, "general terms and conditions"),)),
    ]
    b = dataclasses.replace(brief(it), summary="Detailed provider profile. " * 25)
    units_cost = sum(assess_staged._unit_cost(u, list(u.chunks), None, RUBRIC) for u in units)
    ctx_len = len(assess_staged.context_block(b, (it,)))
    # Units fit together without context, but adding context_block(b, union) exceeds cap.
    cap = units_cost + ctx_len - 1
    llm = FakeLLM(
        {"answers": [answer("iso17100", SILENT, 1, "x") | {"quotes": []}]},
        {"answers": [answer("public_terms", SILENT, 2, "x") | {"quotes": []}]},
    )
    out = assess_staged.assess_staged_batch(
        llm, FakeLLM(VERDICT), RUBRIC, units, b, run_id=1, max_batch_chars=cap
    )
    assert len(llm.prompts) == 2
    assert llm.purposes == [assess_staged.BATCH_PURPOSE] * 2
    assert set(out) == {"iso17100", "public_terms"}


def test_batch_prompt_shape() -> None:
    it = item()
    units = [
        (assess_staged.BatchUnit(ISO, ((1, "A."),), (it,)), [(1, "A.")]),
        (assess_staged.BatchUnit(TERMS, ((2, "B."),)), [(2, "B.")]),
    ]
    prompt = assess_staged.build_batch_prompt(RUBRIC, units, brief(it))
    _single_block(prompt)
    start = prompt.index(EVIDENCE_BEGIN)
    assert prompt.count("[context: entity profile") == 1
    assert prompt.index("[context: entity profile") > start
    assert prompt.index("[evidence for criterion iso17100]") > start
    assert prompt.index("[evidence for criterion public_terms]") > start
    assert prompt.index(f"Criterion iso17100: {ISO.question}") < start


@pytest.mark.parametrize("page", [p for _, p in CASES], ids=CASE_IDS)
def test_injection_stays_inside_untrusted_block(page: str) -> None:
    hostile = dataclasses.replace(brief(), summary=page)
    units = [
        (assess_staged.BatchUnit(TERMS, ((1, page),)), [(1, page)]),
        (assess_staged.BatchUnit(ISO, ((2, page),)), [(2, page)]),
    ]
    prompt = assess_staged.build_batch_prompt(RUBRIC, units, hostile)
    _single_block(prompt)
    start = prompt.index(EVIDENCE_BEGIN)
    assert prompt.index("[context: entity profile") > start


def test_without_batch_staged_prompt_and_hash_unchanged(engine, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setenv("DM_LOCAL_MODEL", "fake")  # SA-10: fakes run the settings default
    monkeypatch.setenv("DM_VERIFIER_MODEL", "fake")
    eid, ids = seed(engine, "acme", [ISO_TEXT])
    bid = store_brief(engine, eid, [offering(ids[0])])
    llm = FakeLLM(
        {
            "status": "standard",
            "quotes": [{"chunk_id": ids[0], "quote": "certified translation under ISO 17100"}],
            "rationale": "Stated.",
        }
    )
    args = ("--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED)
    result = invoke(llm, FakeLLM(VERDICT), *args)
    assert result.exit_code == 0, result.output
    from core.brief_store import current_briefs

    b = next(iter(current_briefs(engine, [eid])))
    gated = assess_staged.gate(ISO, b)
    chunks = [(ids[0], ISO_TEXT)]
    labels = cli.chunk_labels(engine, ids)
    assert llm.prompts == [
        assess_staged.build_staged_prompt(RUBRIC, ISO, chunks, b, gated.items, labels)
    ]
    fp = cli._chunk_fingerprints(engine, [eid])[eid]
    payload = json.dumps(
        [
            PACK.scope.id,
            ISO.canonical_json(),
            6,
            24,
            None,
            None,
            fp,
            ["staged", assess_staged.PROMPT_VERSION, bid, None, [i.id for i in gated.items]],
        ]
    )
    with Session(engine) as session:
        [unit] = session.scalars(sa.select(WorkUnit))
    assert unit.input_hash == hashlib.sha256(payload.encode()).hexdigest()


def test_batch_hash_differs_from_single(engine) -> None:  # noqa: F811
    eid, ids = two_pages(engine)
    from core.brief_store import current_briefs

    b = next(iter(current_briefs(engine, [eid])))
    single, _ = cli._assess_unit_hash(
        engine, PACK, ISO, eid, 6, 24, None, None, staged=True, brief=b
    )
    batched, _ = cli._assess_unit_hash(
        engine, PACK, ISO, eid, 6, 24, None, None, staged=True, brief=b, batch=True
    )
    assert single != batched


@pytest.mark.parametrize(
    "args",
    [
        ("--no-staged", "--entity", "1", "--batch"),
        (*BARE_STAGED, "--batch"),
        ("--entity", "1", *BARE_STAGED, "--batch", "--criterion", "iso17100"),
    ],
)
def test_invalid_batch_flags_exit_2(args: tuple[str, ...]) -> None:
    result = invoke(FakeLLM({}), FakeLLM({}), *args)
    assert result.exit_code == 2
    assert "--batch needs --staged and --entity" in result.output


class FailingLLM(FakeLLM):
    """Raises ``LlmError`` on the n-th call of ``purpose`` (1-based; 0 means every call)."""

    def __init__(self, purpose: str, nth: int, *parsed: object) -> None:
        super().__init__(*parsed)
        self.fail_purpose, self.nth, self.seen = purpose, nth, 0

    def complete(self, prompt: str, *, purpose: str, **kw: Any) -> Any:
        if purpose == self.fail_purpose:
            self.seen += 1
            if self.nth in (0, self.seen):
                self.prompts.append(prompt)
                self.purposes.append(purpose)
                raise LlmError("boom")
        return super().complete(prompt, purpose=purpose, **kw)


def _units() -> tuple[list[assess_staged.BatchUnit], Any]:
    it = item(confidence="high", chunk_id=1)
    return [
        assess_staged.BatchUnit(ISO, ((1, "certified translation under ISO 17100"),), (it,)),
        assess_staged.BatchUnit(TERMS, ((2, "general terms and conditions"),)),
    ], it


def test_failed_batch_call_falls_back_per_criterion(caplog: pytest.LogCaptureFixture) -> None:
    units, it = _units()
    silent = {"status": SILENT, "quotes": [], "rationale": "Not stated."}
    llm = FailingLLM(assess_staged.BATCH_PURPOSE, 0, silent)
    with caplog.at_level("INFO"):
        out = assess_staged.assess_staged_batch(
            llm, FakeLLM(VERDICT), RUBRIC, units, brief(it), run_id=1
        )
    assert llm.purposes == [assess_staged.BATCH_PURPOSE] + [assess_staged.PURPOSE] * 2
    assert set(out) == {"iso17100", "public_terms"}
    assert all(o.abstain_reason == "not_addressed" for o in out.values())
    failed = [r for r in caplog.records if "batch call failed" in r.getMessage()]
    assert len(failed) == 1 and "boom" in failed[0].getMessage()


def test_failed_single_fallback_call_propagates() -> None:
    units, it = _units()
    silent = {"status": SILENT, "quotes": [], "rationale": "Not stated."}
    both = FailingLLM(assess_staged.BATCH_PURPOSE, 0, silent)
    # batch fails, then the first single fallback fails too
    orig = both.complete

    def complete(prompt: str, *, purpose: str, **kw: Any) -> Any:
        if purpose == assess_staged.PURPOSE:
            raise LlmError("single boom")
        return orig(prompt, purpose=purpose, **kw)

    both.complete = complete  # type: ignore[method-assign]
    with pytest.raises(LlmError, match="single boom"):
        assess_staged.assess_staged_batch(
            both, FakeLLM(VERDICT), RUBRIC, units, brief(it), run_id=1
        )


def test_batch_gate_confidence_medium_keeps_hash_and_low_is_rejected(engine) -> None:  # noqa: F811
    """CV-14 on the batch path: explicit ``medium`` keeps the hash; ``low`` is rejected."""
    eid, ids = seed(engine, "acme", [ISO_TEXT, TERMS_TEXT])
    store_brief(engine, eid, [offering(ids[0], confidence="low")])
    args = ("--entity", str(eid), *BARE_STAGED, "--batch")
    terms = answer("public_terms", "standard", ids[1], "general terms and conditions")
    llm = FakeLLM({"answers": [terms]})
    default = invoke(llm, FakeLLM(VERDICT), *args)
    assert default.exit_code == 0, default.output
    assert len(llm.prompts) == 1 and "Criterion iso17100" not in llm.prompts[0]
    assert rows(engine)["iso17100"].abstain_reason == "weak_delivery_evidence"
    with Session(engine) as session:
        before = {(u.unit_key, u.input_hash) for u in session.scalars(sa.select(WorkUnit))}
    explicit = invoke(llm, FakeLLM(VERDICT), *args, "--gate-confidence", "medium")
    assert explicit.exit_code == 0, explicit.output
    assert "skipped 2" in explicit.output  # default level: hash unchanged
    relaxed = invoke(llm, FakeLLM(VERDICT), *args, "--gate-confidence", "low")
    assert relaxed.exit_code == 2  # CV-14: `low` removed after the §8.7 rerun
    assert len(llm.prompts) == 1
    with Session(engine) as session:
        after = {(u.unit_key, u.input_hash) for u in session.scalars(sa.select(WorkUnit))}
    assert after == before


def test_temperature_joins_the_unit_hash_only_when_set(engine) -> None:  # noqa: F811
    """CV-10-DT: temperature 0 changes the hash; unset keeps it identical."""
    eid, _ = two_pages(engine)
    base, _ = cli._assess_unit_hash(engine, PACK, ISO, eid, 6, 24, None, None)
    unset, _ = cli._assess_unit_hash(engine, PACK, ISO, eid, 6, 24, None, None, temperature=None)
    zero, _ = cli._assess_unit_hash(engine, PACK, ISO, eid, 6, 24, None, None, temperature=0.0)
    assert base == unset
    assert zero != base


def test_batch_outcome_reports_omitted_count() -> None:  # AS-20
    units = [
        assess_staged.BatchUnit(TERMS, ((1, "a" * 30), (2, "b" * 30), (3, "c" * 10))),
        assess_staged.BatchUnit(ISO, ((4, "d" * 10),)),
    ]
    llm = FakeLLM(
        {
            "answers": [
                answer("public_terms", SILENT, 1, "x") | {"quotes": []},
                answer("iso17100", SILENT, 4, "x") | {"quotes": []},
            ]
        }
    )
    out = assess_staged.assess_staged_batch(
        llm, FakeLLM(VERDICT), RUBRIC, units, brief(), run_id=1, max_chars=45
    )
    assert (out["public_terms"].omitted, out["iso17100"].omitted) == (2, 0)


def _votes(db: sa.Engine) -> dict[str, list[tuple[int, str]]]:
    from core.assessment_store import AssessmentVoteRow

    got: dict[str, list[tuple[int, str]]] = {}
    ids = {r.id: cid for cid, r in rows(db).items()}
    with Session(db) as session:
        for v in session.scalars(
            sa.select(AssessmentVoteRow).order_by(
                AssessmentVoteRow.assessment_id, AssessmentVoteRow.sample
            )
        ):
            got.setdefault(ids[v.assessment_id], []).append((v.sample, v.status))
    return got


def test_batch_quote_vote_stores_sample_statuses_sa09(engine) -> None:  # noqa: F811
    """SA-09: ``--batch --quote-vote 3`` samples each batch three times and stores each
    criterion's sample statuses as ``assessment_vote`` rows in sample order."""
    eid, ids = two_pages(engine)
    iso = ("iso17100", ids[0], "certified translation under ISO 17100")
    terms = ("public_terms", ids[1], "general terms and conditions")

    def batch(iso_status: str, terms_status: str) -> dict[str, Any]:
        return {
            "answers": [
                answer(*iso[:1], iso_status, *iso[1:]),
                answer(*terms[:1], terms_status, *terms[1:]),
            ]
        }

    llm = FakeLLM(batch("standard", "weak"), batch("weak", "weak"), batch("standard", "standard"))
    flags = [f for f in BARE_STAGED if f not in ("--quote-vote", "1")]
    result = invoke(
        llm, FakeLLM(VERDICT), "--entity", str(eid), *flags, "--quote-vote", "3", "--batch"
    )
    assert result.exit_code == 0, result.output
    assert llm.purposes == [assess_staged.BATCH_PURPOSE] * 3
    assert _votes(engine) == {
        "iso17100": [(0, "standard"), (1, "weak"), (2, "standard")],
        "public_terms": [(0, "weak"), (1, "weak"), (2, "standard")],
    }


def test_batch_quote_vote_one_stores_no_votes_sa09(engine) -> None:  # noqa: F811
    eid, ids = two_pages(engine)
    llm = FakeLLM(
        {
            "answers": [
                answer("iso17100", "standard", ids[0], "certified translation under ISO 17100"),
                answer("public_terms", "standard", ids[1], "general terms and conditions"),
            ]
        }
    )
    result = invoke(llm, FakeLLM(VERDICT), "--entity", str(eid), *BARE_STAGED, "--batch")
    assert result.exit_code == 0, result.output
    assert len(rows(engine)) == 2 and _votes(engine) == {}
