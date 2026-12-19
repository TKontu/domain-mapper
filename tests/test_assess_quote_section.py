"""COREQ-783 (a): a verbatim quote cited under the wrong section of its page is kept.

Fake model clients only; SQLite under a temp dir; ``scopes/_example`` only.
"""

from __future__ import annotations

from typing import Any

import pytest

from core.assess import (
    AssessError,
    ChunkLabel,
    ChunkNeighbours,
    Extraction,
    build_prompt,
    extract_criterion,
)
from core.assess_staged import PRESENCE_NOT_STATED, PRESENCE_STATED, assess_presence
from core.retrieve import chunk_labels
from tests import test_assess_staged as staged
from tests import test_assess_staged_batch as batch
from tests import test_cli_assess as flat
from tests.test_assess import FakeLLM, _out, _rubric
from tests.test_cli_assess import assessments, engine, evidence, seed  # noqa: F401

TERMS = "Our general terms are published on this page."
REPLY = "We answer within two business days."


def _labels(places: dict[int, tuple[int, int]]) -> dict[int, ChunkLabel]:
    return {cid: ChunkLabel(("S",), "https://x.test/", place) for cid, place in places.items()}


def _run(
    quotes: list[tuple[int, str]],
    chunks: list[tuple[int, str]],
    places: dict[int, tuple[int, int]],
    evidence_min: int = 1,
    **kw: Any,
) -> Extraction:
    rubric, criterion = _rubric(evidence_min)
    parsed = _out(quotes=[{"chunk_id": c, "quote": q} for c, q in quotes])
    return extract_criterion(
        FakeLLM(parsed), rubric, criterion, chunks, run_id=7, headings=_labels(places), **kw
    )


def test_quote_is_stored_with_the_section_it_stands_in() -> None:
    ex = _run([(11, REPLY)], [(11, TERMS), (12, "Intro. " + REPLY)], {11: (1, 0), 12: (1, 1)})
    [q] = ex.quotes
    assert (q.chunk_id, q.cited_chunk_id) == (12, 11)
    assert (q.grounded, q.method, q.span) == (True, "exact", (7, 7 + len(REPLY)))
    assert ex.checks_passed and ex.failures == ()


def test_tier_2_match_in_another_section_is_kept() -> None:
    ex = _run([(11, "we answer, within two business days")], [(11, TERMS), (12, REPLY)],
              {11: (1, 0), 12: (1, 1)})  # fmt: skip
    assert (ex.quotes[0].chunk_id, ex.quotes[0].method) == (12, "normalised")


@pytest.mark.parametrize(
    ("seqs", "expected"),
    [
        ({11: 5, 12: 1, 13: 7}, 13),  # nearest by seq, not first shown
        ({11: 5, 12: 6, 13: 4}, 13),  # same distance: the lower seq
        ({11: 5, 12: 4, 13: 6}, 12),
    ],
)
def test_nearest_section_wins_then_the_lower_seq(seqs: dict[int, int], expected: int) -> None:
    chunks = [(11, TERMS), (12, REPLY), (13, "Again: " + REPLY)]
    ex = _run([(11, REPLY)], chunks, {cid: (1, seq) for cid, seq in seqs.items()})
    assert ex.quotes[0].chunk_id == expected


def test_quote_of_another_page_stays_not_grounded() -> None:
    ex = _run([(11, REPLY)], [(11, TERMS), (12, REPLY)], {11: (1, 0), 12: (2, 1)})
    [q] = ex.quotes
    assert (q.chunk_id, q.grounded, q.span, q.cited_chunk_id) == (11, False, None, None)
    assert ex.failures[0] == "quote 0: not found verbatim in chunk 11"


def test_fuzzy_or_markdown_match_in_another_section_is_not_kept() -> None:
    near = "We always answer mail within two or three business days."
    linked = "We answer within [two](https://x.test/two) business days."
    for text in (near, linked):
        ex = _run([(11, REPLY)], [(11, TERMS), (12, text)], {11: (1, 0), 12: (1, 1)})
        assert (ex.quotes[0].chunk_id, ex.quotes[0].grounded) == (11, False)
        assert ex.failures[0] == "quote 0: not found verbatim in chunk 11"


def test_quote_found_in_its_cited_chunk_is_never_moved() -> None:
    chunks = [(11, TERMS), (12, REPLY), (13, REPLY)]
    ex = _run([(13, REPLY)], chunks, {11: (1, 0), 12: (1, 1), 13: (1, 2)})
    assert (ex.quotes[0].chunk_id, ex.quotes[0].cited_chunk_id) == (13, None)


def test_chunk_id_not_given_stays_an_error() -> None:
    with pytest.raises(AssessError, match="not a given id"):
        _run([(99, REPLY)], [(11, TERMS), (12, REPLY)], {11: (1, 0), 12: (1, 1), 99: (1, 2)})


def test_not_quotable_neighbour_text_is_not_searched() -> None:
    places = {11: (1, 0), 12: (1, 1)}
    context = {11: ChunkNeighbours(after=(12, REPLY))}
    ex = _run([(11, REPLY)], [(11, TERMS)], places, neighbours=context)
    assert not ex.quotes[0].grounded


def test_moved_quote_does_not_count_the_same_passage_twice() -> None:
    chunks, places = [(11, TERMS), (12, REPLY)], {11: (1, 0), 12: (1, 1)}
    twice = _run([(11, REPLY), (12, REPLY)], chunks, places, evidence_min=2)
    assert twice.failures == ("evidence_min: 1 grounded quote(s), need 2",)
    two = _run([(11, REPLY), (11, TERMS)], chunks, places, evidence_min=2)
    assert two.checks_passed and [q.chunk_id for q in two.quotes] == [12, 11]


BARE = REPLY.removesuffix(".")


@pytest.mark.parametrize(
    "quotes",
    [
        [(11, REPLY), (12, BARE)],
        [(11, BARE), (12, REPLY)],
        [(11, REPLY), (10, BARE)],  # both moved
        [(11, BARE), (10, REPLY)],
        [(11, BARE), (13, REPLY)],  # it stands in two sections (sections of a page overlap)
        [(11, "two business days"), (12, REPLY)],  # a part of a counted sentence
        [(12, "two business days"), (11, REPLY)],  # the part stands where it is cited
        [(11, "two business days"), (10, REPLY)],  # both moved
        [(10, REPLY), (11, "two business days")],
    ],
)
def test_one_sentence_under_two_sections_counts_once(quotes: list[tuple[int, str]]) -> None:
    chunks = [(10, "Intro."), (11, TERMS), (12, REPLY), (13, REPLY)]
    places = {10: (1, 0), 11: (1, 1), 12: (1, 2), 13: (1, 3)}
    once = _run(quotes, chunks, places, evidence_min=2)
    assert all(q.grounded for q in once.quotes)
    assert once.failures == ("evidence_min: 1 grounded quote(s), need 2",)


def test_two_different_moved_sentences_count_twice() -> None:
    chunks = [(11, TERMS), (12, REPLY + " Our office is open daily.")]
    quotes = [(11, REPLY), (11, "Our office is open daily.")]
    assert _run(quotes, chunks, {11: (1, 0), 12: (1, 1)}, evidence_min=2).checks_passed


@pytest.mark.parametrize("cited", [21, 22])  # under the wrong section of page 2, or the right one
@pytest.mark.parametrize("quote", [REPLY, "two business days"])
def test_a_sentence_of_another_page_is_evidence_of_its_own(quote: str, cited: int) -> None:
    chunks = [(11, REPLY), (21, TERMS), (22, "Contact. " + REPLY)]
    places = {11: (1, 0), 21: (2, 0), 22: (2, 1)}
    ex = _run([(11, REPLY), (cited, quote)], chunks, places, evidence_min=2)
    assert [q.chunk_id for q in ex.quotes] == [11, 22]
    assert ex.checks_passed, ex.failures


@pytest.mark.parametrize("quote", ["We", "answer wit"])
def test_short_word_or_part_of_a_word_is_not_moved(quote: str) -> None:
    ex = _run([(11, quote)], [(11, TERMS), (12, REPLY)], {11: (1, 0), 12: (1, 1)})
    assert (ex.quotes[0].chunk_id, ex.quotes[0].grounded) == (11, False)
    assert ex.failures[0] == "quote 0: not found verbatim in chunk 11"


@pytest.mark.parametrize(
    ("evidence_min", "quotes", "status"),
    [
        (1, [(11, REPLY)], PRESENCE_STATED),
        (2, [(11, REPLY), (12, REPLY)], PRESENCE_NOT_STATED),
    ],
)
def test_presence_answer(evidence_min: int, quotes: list[tuple[int, str]], status: str) -> None:
    _presence(evidence_min, quotes, status, {11: (1, 0), 12: (1, 1)})


def test_presence_counts_a_sentence_of_two_pages_twice() -> None:
    places = {11: (1, 0), 12: (1, 1), 21: (2, 0), 22: (2, 1)}
    _presence(2, [(12, REPLY), (21, REPLY)], PRESENCE_STATED, places)


def _presence(
    evidence_min: int, quotes: list[tuple[int, str]], status: str, places: dict[int, Any]
) -> None:
    rubric, criterion = _rubric(evidence_min)
    scale = [*rubric.status_scale]
    stated = scale[0].model_copy(update={"id": PRESENCE_STATED})
    rubric = rubric.model_copy(update={"status_scale": [stated, *scale[1:]]})
    parsed = _out(PRESENCE_STATED, [{"chunk_id": c, "quote": q} for c, q in quotes])
    out = assess_presence(
        FakeLLM(parsed), rubric, criterion,
        [(c, TERMS if seq == 0 else REPLY) for c, (_, seq) in places.items()],
        run_id=7, headings=_labels(places),
    )  # fmt: skip
    assert out.extraction.status == status
    if status == PRESENCE_STATED:
        assert [q.chunk_id for q in out.extraction.quotes] == sorted(places)[1::2]


def test_place_changes_no_prompt() -> None:
    rubric, criterion = _rubric()
    chunks = [(11, TERMS), (12, REPLY)]
    plain = {cid: ChunkLabel(("S",), "https://x.test/") for cid in (11, 12)}
    placed = _labels({11: (1, 0), 12: (1, 1)})
    assert build_prompt(rubric, criterion, chunks, placed) == build_prompt(
        rubric, criterion, chunks, plain
    )


# --- landscape assess: the stored row and the output --------------------------------------------

PAGE = [
    "Our general terms and conditions are published here.",
    "Intro sentence. Payment terms and conditions are thirty days net.",
]
MOVED = "Payment terms and conditions are thirty days net."


def _stored(db: Any) -> list[tuple[int, bool, str | None, str | None, str | None]]:
    return [(e.chunk_id, e.grounded, e.source_tier, e.page_kind, e.context) for e in evidence(db)]


def test_labels_carry_the_place(engine) -> None:  # noqa: F811
    _, ids = seed(engine, "acme", PAGE)
    places = [label.place for label in chunk_labels(engine, ids).values()]
    assert [p and p[1] for p in places] == [0, 1]
    assert len({p and p[0] for p in places}) == 1


@pytest.mark.parametrize("chain", ["flat", "staged"])
def test_cli_single_stores_the_right_section(engine, chain: str) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", PAGE)
    answer = {
        "status": "strong" if chain == "flat" else "standard",
        "quotes": [{"chunk_id": ids[0], "quote": MOVED}],
        "rationale": "Published.",
    }
    args = ("--entity", str(eid), "--criterion", flat.CRIT)
    if chain == "flat":
        result = flat.invoke(flat.FakeLLM(answer), *args)
    else:
        staged.store_brief(engine, eid, [staged.offering(ids[0])])
        verifier = staged.FakeLLM(batch.VERDICT)
        result = staged.invoke(staged.FakeLLM(answer), verifier, *args, *batch.BARE_STAGED)
        assert f"quote 0 (chunk {ids[1]})" in verifier.prompts[0]
    assert result.exit_code == 0, result.output
    assert f'quote chunk {ids[1]} grounded exact "{MOVED}" moved from chunk {ids[0]}\n' in (
        result.output
    )
    assert _stored(engine) == [(ids[1], True, "marketing_page", "homepage", "S | Intro sentence.")]


def test_cli_batch_finds_a_section_shown_for_another_criterion(engine) -> None:  # noqa: F811
    eid, ids = batch.two_pages(engine)
    quote = "certified translation under ISO 17100"
    llm = staged.FakeLLM(
        {
            "answers": [
                batch.answer("iso17100", "standard", ids[0], quote),
                batch.answer("public_terms", "standard", ids[1], quote),
            ]
        }
    )
    verifier = staged.FakeLLM(batch.VERDICT)
    result = staged.invoke(llm, verifier, "--entity", str(eid), *batch.BARE_STAGED, "--batch")
    assert result.exit_code == 0, result.output
    section = llm.prompts[0].split("[evidence for criterion public_terms]")[1]
    assert f"[chunk {ids[0]}]" not in section.split("[evidence for criterion")[0]
    assert len(llm.prompts) == 1  # no second call for the criterion
    assert [e.chunk_id for e in evidence(engine)] == [ids[0], ids[0]]
    lines = {line.split()[1]: line for line in result.output.splitlines() if "status" in line}
    assert lines["public_terms"].endswith(" moved 1")
    assert "moved" not in lines["iso17100"]
    # the verifier reads the section the quote was moved to, and it is stored as shown
    assert f"[chunk {ids[0]}]" in verifier.prompts[1]
    assert {r.criterion_id: r.status for r in assessments(engine)}["public_terms"] == "standard"


def test_cli_batch_refuses_an_id_shown_for_another_criterion_only(engine) -> None:  # noqa: F811
    eid, ids = batch.two_pages(engine)
    iso, terms = "certified translation under ISO 17100", "general terms and conditions"
    llm = staged.FakeLLM(
        {
            "answers": [
                batch.answer("iso17100", "standard", ids[0], iso),
                batch.answer("public_terms", "standard", ids[0], iso),  # not given for this one
            ]
        },
        batch.answer("public_terms", "standard", ids[1], terms),  # the single-call fallback
    )
    verifier = staged.FakeLLM(batch.VERDICT)
    result = staged.invoke(llm, verifier, "--entity", str(eid), *batch.BARE_STAGED, "--batch")
    assert result.exit_code == 0, result.output
    assert f"[chunk {ids[0]}]" in llm.prompts[0]
    assert len(llm.prompts) == 2 and f"[chunk {ids[0]}]" not in llm.prompts[1]
    assert [(e.chunk_id, e.quote) for e in evidence(engine)] == [(ids[0], iso), (ids[1], terms)]
    assert "moved" not in result.output
