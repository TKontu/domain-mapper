"""RETR-735: ``landscape assess --staged --carry-evidence`` shows the passage of the last quoted
answer again, and asks a pair that lost it once more.

Fake model clients only; SQLite under a temp dir; ``scopes/_example`` only.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app import cli
from core import assess_staged, retrieve
from core.assess import SILENT, Extraction, Quote
from core.assessment_store import AssessmentRetrievalRow, AssessmentRow, record_assessment
from core.chunk_store import ChunkRow
from core.retrieve import CARRIED_MAX, carried_evidence
from core.runs import Run, WorkUnit
from core.snapshot_store import SnapshotRow
from core.verify import Route
from tests.test_assess_staged import BARE_STAGED, PACK, FakeLLM, invoke, offering, store_brief
from tests.test_cli_assess import assessments, engine, seed  # noqa: F401
from tests.test_refetch_assess import before_sd04
from tests.test_refetch_fingerprint import fetch

HOME = "https://acme.example/"
OTHER = "https://acme.example/other"
ITEM = "Acme offers certified translation."
# The passage shares no word with the question or its hints, so BM25 never returns it.
FACT = "Audited yearly by Nordcert since 2019."
# Each outranks the passage for both criteria of the example pack.
NOISE = [f"ISO 17100 certified translation terms conditions page {i}." for i in range(8)]
CRITERIA = ("iso17100", "public_terms")
VERDICT = {"status": "standard", "self_quotes": [0], "reason": "Own delivery."}
CARRY = "--carry-evidence"


@pytest.fixture(autouse=True)
def _new_process() -> Iterator[None]:
    cli._STALE_WARNED.clear()
    cli._DIGEST_SHA.clear()
    yield


class Reader(FakeLLM):
    """Quotes ``fact`` for every criterion whose evidence holds it; silent otherwise.

    ``blind`` is silent whatever it is shown."""

    def __init__(self, fact: str = FACT, *, blind: bool = False) -> None:
        super().__init__({})
        self.fact, self.blind = fact, blind

    def _answer(self, text: str) -> dict[str, Any]:
        for cid, body in re.findall(r"\[chunk (\d+)[^\n]*\n(.*?)(?=\n\[chunk |\Z)", text, re.S):
            if self.fact in body and not self.blind:
                quote = {"chunk_id": int(cid), "quote": self.fact}
                return {"status": "standard", "quotes": [quote], "rationale": "Stated."}
        return {"status": SILENT, "quotes": [], "rationale": "None."}

    def complete(self, prompt: str, **kw: Any) -> Any:
        parts = re.split(r"\[evidence for criterion (\w+)\]\n", prompt)
        if len(parts) == 1:
            self.parsed = [self._answer(prompt)]
        else:
            pairs = zip(parts[1::2], parts[2::2], strict=True)
            self.parsed = [{"answers": [{"criterion_id": c, **self._answer(t)} for c, t in pairs]}]
        return super().complete(prompt, **kw)


def run(eid: int, batch: bool, *args: str, llm: FakeLLM | None = None) -> FakeLLM:
    """One ``assess`` of the pair (or of every criterion with ``batch``); its extractor."""
    llm = llm or Reader()
    which = ("--batch",) if batch else ("--criterion", "iso17100")
    result = invoke(llm, FakeLLM(VERDICT), "--entity", str(eid), *which, *BARE_STAGED, *args)
    assert result.exit_code == 0, result.output
    return llm


def record(
    db: sa.Engine, eid: int, quotes: list[tuple[int, str]], cid: str = "iso17100", **kw: Any
) -> int:
    """An earlier assessment row of the pair, as another run stored it."""
    with Session(db) as s, s.begin():
        row = Run(stage="assess", status="finished")
        s.add(row)
        s.flush()
        rid = row.id
    found = tuple(Quote(c, q, kw.get("grounded", True), None, None) for c, q in quotes)
    status = kw.get("status", "standard" if quotes else SILENT)
    return record_assessment(
        db, entity_id=eid, criterion_id=cid, extraction=Extraction(status, found, "r", True, ()),
        route=Route("accept" if quotes else "silent", None, "r"), rubric_version="0",
        extractor_model="fake", verifier_model="fake", run_id=rid,
        retrieved_chunk_ids=kw.get("shown", ()), pipeline="staged",
        abstain_reason=kw.get("reason"),
    )  # fmt: skip


def store(db: sa.Engine) -> tuple[int, list[int]]:
    """An entity whose fact is ranked out; its last answer quoted the fact."""
    eid, ids = seed(db, "acme", [ITEM, *NOISE, FACT])
    store_brief(db, eid, [offering(ids[0])])
    for cid in CRITERIA:
        record(db, eid, [(ids[-1], FACT)], cid)
    return eid, ids


def latest(db: sa.Engine, cid: str = "iso17100") -> AssessmentRow:
    return max((a for a in assessments(db) if a.criterion_id == cid), key=lambda a: a.id)


def hashes(db: sa.Engine) -> list[tuple[str, str, str]]:
    with Session(db) as s:
        rows = s.execute(
            sa.select(WorkUnit.unit_key, WorkUnit.input_hash, WorkUnit.status)
            .where(WorkUnit.stage == "assess")
            .order_by(WorkUnit.id)
        )
        return [(r.unit_key, r.input_hash, r.status) for r in rows]


def shown(db: sa.Engine, assessment_id: int) -> list[int]:
    stmt = (
        sa.select(AssessmentRetrievalRow.chunk_id)
        .where(AssessmentRetrievalRow.assessment_id == assessment_id)
        .order_by(AssessmentRetrievalRow.rank)
    )
    with Session(db) as s:
        return list(s.scalars(stmt))


MODES = pytest.mark.parametrize("batch", [False, True], ids=["single", "batch"])


# --- the carried chunks -------------------------------------------------------------------------


def test_carried_is_the_current_chunk_with_the_quote(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", ["One.", FACT])
    assert carried_evidence(engine, eid, "iso17100") == []
    record(engine, eid, [(ids[1], FACT)])
    record(engine, eid, [])  # a later silent answer does not hide it
    assert carried_evidence(engine, eid, "iso17100") == [(ids[1], FACT)]
    assert carried_evidence(engine, eid, "public_terms") == []
    assert carried_evidence(engine, eid + 1, "iso17100") == []


def test_quote_is_found_by_text_in_the_newest_crawl(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", [FACT])
    record(engine, eid, [(ids[0], FACT)])
    text = "Moved.  AUDITED yearly by\nNordcert since 2019. More."
    fetch(engine, eid, HOME, ["New head.", text])
    [(cid, got)] = carried_evidence(engine, eid, "iso17100")
    assert cid not in ids and got == text


def test_changed_superseded_or_old_parse_text_is_never_carried(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", [FACT])
    record(engine, eid, [(ids[0], FACT)])
    sid = fetch(engine, eid, HOME, ["Audited yearly by Nordcert since 2020.", FACT])
    assert len(carried_evidence(engine, eid, "iso17100")) == 1
    with Session(engine) as s, s.begin():  # kept from an earlier parse (REPARSE-722)
        s.execute(sa.update(SnapshotRow).where(SnapshotRow.id == sid).values(parsed_chunks=1))
    assert carried_evidence(engine, eid, "iso17100") == []


def test_other_entitys_page_is_never_carried(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", [FACT])
    record(engine, eid, [(ids[0], FACT)])
    other, _ = seed(engine, "other", [FACT])
    with Session(engine) as s, s.begin():
        s.execute(sa.update(SnapshotRow).where(SnapshotRow.entity_id == eid).values(entity_id=None))
    assert carried_evidence(engine, eid, "iso17100") == []
    assert other != eid


def test_latest_answer_with_grounded_quotes_counts(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", ["Old fact.", "New fact.", "Not checked."])
    record(engine, eid, [(ids[0], "Old fact.")])
    record(engine, eid, [(ids[1], "New fact.")])
    record(engine, eid, [(ids[2], "Not checked.")], grounded=False)
    record(engine, eid, [(ids[2], "Not checked.")], status=SILENT)
    assert carried_evidence(engine, eid, "iso17100") == [(ids[1], "New fact.")]


def test_at_most_two_in_quote_order_without_repeats(engine) -> None:  # noqa: F811
    texts = ["Fact a.", "Fact b and fact c.", "Fact d.", "fact  A."]
    eid, ids = seed(engine, "acme", texts)
    quotes = [(ids[3], "fact A."), (ids[1], "Fact b"), (ids[1], "fact c"), (ids[2], "Fact d.")]
    record(engine, eid, quotes)
    want = [(ids[3], "fact  A."), (ids[1], texts[1])]  # the cited chunk first, then the lowest id
    assert CARRIED_MAX == 2
    assert carried_evidence(engine, eid, "iso17100") == want
    fetch(engine, eid, OTHER, texts)
    assert carried_evidence(engine, eid, "iso17100") == want
    fetch(engine, eid, HOME, ["Nothing."])
    got = [text for _, text in carried_evidence(engine, eid, "iso17100")]
    assert got == ["Fact a.", texts[1]]


def test_empty_quote_carries_nothing(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", ["One."])
    record(engine, eid, [(ids[0], " ")])
    assert carried_evidence(engine, eid, "iso17100") == []


def test_fast_path_skips_full_entity_chunk_scan(engine) -> None:  # noqa: F811
    """RETR-740: when cited chunks are current and match, no full-entity chunk scan runs."""
    texts = ["Quote A.", "Filler 1.", "Filler 2.", "Quote A.", "Quote B."]
    eid, ids = seed(engine, "acme", texts)
    record(engine, eid, [(ids[3], "Quote A."), (ids[4], "Quote B.")])
    queries: list[str] = []

    def _on_execute(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        queries.append(statement)

    sa.event.listen(engine, "before_cursor_execute", _on_execute)
    try:
        got = carried_evidence(engine, eid, "iso17100")
    finally:
        sa.event.remove(engine, "before_cursor_execute", _on_execute)

    assert got == [(ids[3], "Quote A."), (ids[4], "Quote B.")]
    chunk_queries = [sql for sql in queries if "FROM chunk" in sql]
    assert len(chunk_queries) == 1
    assert "chunk.id IN" in chunk_queries[0]
    assert "ORDER BY chunk.id" not in chunk_queries[0]


def test_partial_fast_path_and_early_exit_fallback(engine) -> None:  # noqa: F811
    """RETR-740: resolved cited chunk beats lower-id duplicate; fallback exits once matched."""
    tail = [f"Tail noise {i}." for i in range(10)]
    texts = ["Quote A.", "Moved quote B.", *tail, "Quote A.", "Final noise."]
    eid, ids = seed(engine, "acme", texts)
    old_sid = fetch(engine, eid, OTHER, ["Moved quote B."])
    with Session(engine) as s:
        old_cid = s.scalars(sa.select(ChunkRow.id).where(ChunkRow.snapshot_id == old_sid)).one()
    fetch(engine, eid, OTHER, ["Superseded."])
    record(engine, eid, [(ids[12], "Quote A."), (old_cid, "Moved quote B.")])

    with mock.patch.object(retrieve, "normalise_text", wraps=retrieve.normalise_text) as spy:
        got = carried_evidence(engine, eid, "iso17100")

    assert got == [(ids[12], "Quote A."), (ids[1], "Moved quote B.")]
    seen_texts = [call.args[0] for call in spy.call_args_list]
    assert not any(
        t.startswith("Tail noise") or t in {"Final noise.", "Superseded."} for t in seen_texts
    )


def test_fast_path_rejects_non_present_and_other_entity_cited_chunks(engine) -> None:  # noqa: F811
    """RETR-740: fast path ignores seq >= parsed_chunks and other-entity chunks, falling back."""
    eid, ids = seed(engine, "acme", ["Keep.", FACT])
    other_eid, other_ids = seed(engine, "other", [FACT])
    assert other_eid != eid
    # Non-present cited chunk (seq >= parsed_chunks) falls back to a present chunk on another page.
    with Session(engine) as s, s.begin():
        s.execute(
            sa.update(SnapshotRow).where(SnapshotRow.entity_id == eid).values(parsed_chunks=1)
        )
    fetch(engine, eid, OTHER, [FACT])
    record(engine, eid, [(ids[1], FACT)])
    [(cid, got_text)] = carried_evidence(engine, eid, "iso17100")
    assert cid != ids[1] and got_text == FACT

    # Other entity's cited chunk is ignored by fast path; fallback resolves own entity's chunk.
    record(engine, eid, [(other_ids[0], FACT)])
    [(cid2, got_text2)] = carried_evidence(engine, eid, "iso17100")
    assert cid2 == cid and got_text2 == FACT


# --- evidence of both staged paths --------------------------------------------------------------


@MODES
def test_passage_is_shown_after_the_items_and_before_retrieval(engine, batch) -> None:  # noqa: F811
    eid, ids = store(engine)
    llm = run(eid, batch, CARRY)
    row = latest(engine)
    assert row.status == "standard"
    got = shown(engine, row.id)
    assert got[:2] == [ids[0], ids[-1]] and len(got) >= 2 + 5  # in addition to n
    assert len(got) == len(set(got))
    if batch:
        assert len(llm.prompts) == 1
        assert FACT in llm.prompts[0].split("[evidence for criterion public_terms]")[1]
        assert latest(engine, "public_terms").status == "standard"


@MODES
def test_prompt_has_no_hint_of_the_earlier_answer(engine, batch) -> None:  # noqa: F811
    """Same prompt as when the same chunks come from the other sources alone."""
    eid, ids = store(engine)
    carried = run(eid, batch, CARRY).prompts
    order = assess_staged.order_evidence

    def plain(first: Any, rest: Any) -> Any:
        return order([*first, (ids[-1], FACT)], rest)

    with Session(engine) as s, s.begin():  # no memory of any earlier answer
        s.execute(sa.delete(WorkUnit))
    with mock.patch.object(assess_staged, "order_evidence", plain):
        assert run(eid, batch).prompts == carried


@MODES
def test_flag_off_changes_nothing(engine, batch) -> None:  # noqa: F811
    eid, ids = store(engine)
    with (
        mock.patch.object(cli, "carried_evidence", side_effect=AssertionError),
        mock.patch.object(assess_staged, "lost_passage", side_effect=AssertionError),
    ):
        llm = run(eid, batch)
        assert FACT not in llm.prompts[0]
        assert run(eid, batch).prompts == []
    assert latest(engine).status == SILENT and ids[-1] not in shown(engine, latest(engine).id)


# --- which pairs are asked again ----------------------------------------------------------------


@MODES
def test_flag_alone_never_asks_an_answered_pair_again(engine, batch) -> None:  # noqa: F811
    eid, _ = store(engine)
    run(eid, batch, llm=Reader(NOISE[0]))
    assert latest(engine).status == "standard"
    before = hashes(engine)
    assert run(eid, batch, CARRY).prompts == []
    assert hashes(engine) == before


@MODES
def test_silent_pair_without_an_earlier_answer_is_not_asked_again(engine, batch) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", [ITEM, *NOISE, FACT])
    store_brief(engine, eid, [offering(ids[0])])
    run(eid, batch)
    before = hashes(engine)
    assert run(eid, batch, CARRY).prompts == [] and hashes(engine) == before


@MODES
@pytest.mark.parametrize("blind", [True, False], ids=["silent-again", "regained"])
def test_lost_pair_is_asked_once_more(engine, batch, blind) -> None:  # noqa: F811
    eid, ids = store(engine)
    run(eid, batch)
    assert latest(engine).status == SILENT
    before = hashes(engine)
    llm = run(eid, batch, CARRY, llm=Reader(blind=blind))
    assert len(llm.prompts) == 1 and FACT in llm.prompts[0]
    assert latest(engine).status == (SILENT if blind else "standard")
    assert ids[-1] in shown(engine, latest(engine).id)
    assert len(hashes(engine)) == len(before) * 2
    for _ in range(2):
        assert run(eid, batch, CARRY).prompts == []
    assert run(eid, batch).prompts == []  # nor by a run without the flag


@MODES
@pytest.mark.parametrize("blind", [True, False], ids=["silent-again", "regained"])
def test_unit_that_is_owed_anyway_is_asked_once(engine, batch, blind) -> None:  # noqa: F811
    """Silent on the old text; the text then changes, so the pair is owed without the flag."""
    eid, _ = store(engine)
    run(eid, batch)
    fetch(engine, eid, OTHER, ["A new page."])
    cli._DIGEST_SHA.clear()
    assert len(run(eid, batch, CARRY, llm=Reader(blind=blind)).prompts) == 1
    assert run(eid, batch, CARRY).prompts == []


@MODES
@pytest.mark.parametrize("blind", [True, False], ids=["silent-again", "regained"])
def test_unit_done_before_sd04_is_asked_once(engine, batch, blind) -> None:  # noqa: F811
    """SD-07: today's hash of such a pair is never done, its old unit stands for it."""
    eid, _ = store(engine)
    with before_sd04(engine):
        run(eid, batch)
    assert run(eid, batch).prompts == []
    assert len(run(eid, batch, CARRY, llm=Reader(blind=blind)).prompts) == 1
    assert run(eid, batch, CARRY).prompts == []


@MODES
def test_page_on_a_barred_domain_does_not_reopen_it(engine, batch) -> None:  # noqa: F811
    """SITE-721 reopens units of such an entity; the answer of the carried run is not from then."""
    eid, _ = store(engine)
    with mock.patch.object(cli, "_page_was_left_out", return_value=True):
        run(eid, batch)
        assert len(run(eid, batch, CARRY, llm=Reader(blind=True)).prompts) == 1
        assert run(eid, batch, CARRY).prompts == []


@MODES
def test_pair_lost_again_by_a_run_without_the_flag_is_asked_again(engine, batch) -> None:  # noqa: F811
    """Text A, B, A: the carried unit of A is done, but the latest silent answer is newer."""
    eid, _ = store(engine)
    fetch(engine, eid, OTHER, ["Text A."])
    run(eid, batch)
    assert run(eid, batch, CARRY).prompts and latest(engine).status == "standard"
    for text in ("Text B.", "Text A."):
        fetch(engine, eid, OTHER, [text])
        cli._DIGEST_SHA.clear()
        assert run(eid, batch).prompts and latest(engine).status == SILENT
    assert len(run(eid, batch, CARRY).prompts) == 1
    assert latest(engine).status == "standard"
    assert run(eid, batch, CARRY).prompts == []


@MODES
def test_passage_that_does_not_fit_is_not_paid_for(engine, batch) -> None:  # noqa: F811
    """The gated item's chunk fills the prompt: asking again could not show the passage."""
    big = ITEM + " x" * 5980
    eid, ids = seed(engine, "acme", [big, FACT + " y" * 100])
    store_brief(engine, eid, [offering(ids[0])])
    for cid in CRITERIA:
        record(engine, eid, [(ids[1], FACT)], cid)
    with mock.patch.object(cli, "_assess_retrieve", return_value=[]):
        run(eid, False)
        assert ids[1] not in shown(engine, latest(engine).id)
        assert run(eid, False, CARRY).prompts == []
        # owed anyway, and the passage is left out again: not asked a second time either
        fetch(engine, eid, OTHER, ["A new page."])
        cli._DIGEST_SHA.clear()
        assert run(eid, batch, CARRY).prompts
        assert run(eid, batch, CARRY).prompts == []


@MODES
def test_passage_retrieved_but_left_out_by_size_is_lost(engine, batch) -> None:  # noqa: F811
    """The single path stores every retrieved chunk, also those that did not fit in the prompt."""
    long = ["p" * 7000, "q" * 4800]
    eid, ids = seed(engine, "acme", [ITEM, *long, FACT + " y" * 100])
    store_brief(engine, eid, [offering(ids[0])])
    for cid in CRITERIA:
        record(engine, eid, [(ids[3], FACT)], cid)
    found = list(zip(ids, [ITEM, *long, FACT + " y" * 100], strict=True))[1:]
    with mock.patch.object(cli, "_assess_retrieve", return_value=found):
        llm = run(eid, batch)
        assert latest(engine).status == SILENT and not any(FACT in p for p in llm.prompts)
        assert (ids[3] in shown(engine, latest(engine).id)) is not batch
        assert run(eid, batch).prompts == []
        assert FACT in run(eid, batch, CARRY).prompts[0]
        assert latest(engine).status == "standard"
        assert run(eid, batch, CARRY).prompts == []


@MODES
def test_closed_question_is_not_asked(engine, batch) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", [ITEM, *NOISE, FACT])
    store_brief(engine, eid, [offering(ids[0], relation="mentioned_only")])
    record(engine, eid, [(ids[-1], FACT)])
    run(eid, batch)
    assert latest(engine).abstain_reason == "not_self_delivered"
    assert run(eid, batch, CARRY).prompts == []


def test_lost_passage_rule(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", ["One.", FACT, FACT.upper()])

    def lost() -> bool:
        return assess_staged.lost_passage(engine, eid, "iso17100", [])

    assert not lost()
    record(engine, eid, [(ids[1], FACT)])
    assert not lost()  # answered now
    record(engine, eid, [], reason="not_in_inventory")
    assert not lost()  # the gate kept it from the extractor
    record(engine, eid, [], shown=[ids[0]], reason="not_addressed")
    assert lost()
    record(engine, eid, [], reason="not_addressed")
    assert lost()  # let through, retrieval found nothing
    record(engine, eid, [], shown=[ids[2]], reason="not_addressed")
    assert not lost()  # the same text under another id was shown
    record(engine, eid, [], shown=[ids[0]], reason="not_addressed", status="not_stated")
    assert lost()  # the silent value of a presence question


def test_stopped_run_counts_lost_pairs_as_not_done(engine) -> None:  # noqa: F811
    """``_assess_batch_owed`` also counts what a run that hit the spend cap leaves undone."""
    eid, _ = store(engine)
    run(eid, True)
    current = next(iter(cli.current_briefs(engine, [eid])))
    kw: dict[str, Any] = dict(
        brief=current, extractor_model="fake", verifier_model="fake", default_models=("", "")
    )
    owed = cli._assess_batch_owed(engine, PACK, eid, 6, 24, None, None, **kw)
    assert owed == []
    owed = cli._assess_batch_owed(engine, PACK, eid, 6, 24, None, None, carry_evidence=True, **kw)
    assert [c.id for c, _ in owed] == list(CRITERIA)


def test_flag_needs_staged(engine) -> None:  # noqa: F811
    eid, _ = store(engine)
    args = ("--entity", str(eid), "--criterion", "iso17100", "--no-staged", CARRY)
    result = invoke(FakeLLM({}), FakeLLM({}), *args)
    assert result.exit_code == 2 and "--carry-evidence needs --staged" in result.output
