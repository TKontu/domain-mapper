"""RD-02f (D-017 cause b): quote context = nearest heading plus one preceding sentence."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.orm import Session

from core import support_check as sc
from core.assess import Extraction, Quote
from core.assessment_store import EvidenceRow, record_assessment
from core.chunk_store import ChunkRow
from core.quote_context import MAX_CONTEXT_CHARS, quote_context
from core.verify import Route
from tests.test_support_check import CRIT, _run
from tests.test_understand import engine, seed  # noqa: F401

LEAD = "Inspection bodies, type A. The scope covers pressure equipment. "
QUOTE = "We hold accreditation number 123."
CHUNK = LEAD + QUOTE + " Other text follows."


def test_context_is_heading_plus_preceding_sentence() -> None:
    start = CHUNK.index(QUOTE)
    ctx = quote_context(CHUNK, (start, start + len(QUOTE)), ("Services", "Accreditation"))
    assert ctx == "Accreditation | The scope covers pressure equipment."


def test_context_without_heading_or_prefix() -> None:
    assert quote_context(QUOTE, (0, len(QUOTE)), ()) is None
    assert quote_context(QUOTE, None, ("H",)) is None
    assert quote_context(QUOTE, (0, len(QUOTE)), ("H",)) == "H"


def test_context_is_capped() -> None:
    lead = "x" * 1000 + ". " + "y" * 1000 + " "
    text = lead + QUOTE
    ctx = quote_context(text, (len(lead), len(text)), ("h" * 500,))
    assert ctx is not None and len(ctx) <= MAX_CONTEXT_CHARS


def test_record_assessment_stores_context_and_literal_quote(engine) -> None:  # noqa: F811
    eid, chunks = seed(engine, "e", {"/acc": [CHUNK]})
    cid = chunks["/acc"][0]
    with engine.begin() as conn:
        conn.execute(
            sa.update(ChunkRow).where(ChunkRow.id == cid).values(heading_path=["Accreditation"])
        )
    start = CHUNK.index(QUOTE)
    ext = Extraction(
        status="strong",
        quotes=(Quote(cid, QUOTE, True, "exact", (start, start + len(QUOTE))),),
        rationale="r",
        checks_passed=True,
        failures=(),
    )
    record_assessment(
        engine, entity_id=eid, criterion_id=CRIT.id, extraction=ext,
        route=Route("accept", "high", "t"), rubric_version="v", extractor_model="m",
        verifier_model="m", run_id=_run(engine),
    )  # fmt: skip
    with Session(engine) as s:
        row = s.scalars(sa.select(EvidenceRow)).one()
    assert row.quote == QUOTE
    assert row.context == "Accreditation | The scope covers pressure equipment."
    item = next(sc.iter_items(engine))
    assert item.context == row.context
    prompt = sc.build_prompt(CRIT, "strong", "e", item)
    assert "Context before quote:" in prompt and row.context in prompt


def test_prompt_unchanged_without_context() -> None:
    item = sc.Item(1, 1, CRIT.id, "strong", 1, 1, QUOTE, CHUNK)
    assert "Context before quote" not in sc.build_prompt(CRIT, "strong", "e", item)
