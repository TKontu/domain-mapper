"""Tests for scripts/gate_attrition.py (GA-01): hint matching and first lost gate."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from core.assess import Extraction
from core.assessment_store import record_assessment
from core.runs import Run, create_all
from core.scope_pack import load_scope_pack
from core.verify import Route
from tests.test_understand import EXAMPLE_SCOPE, seed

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
    assert gate(in_body_only=False, in_chunks=False, retrieved=[], packed=[]) is None
    assert gate(in_body_only=True, in_chunks=False, retrieved=[], packed=[]) == "g1_body_only"
    assert (
        gate(in_body_only=False, in_chunks=True, retrieved=[False, False], packed=[False, False])
        == "g3_not_retrieved"
    )
    assert (
        gate(
            in_body_only=False,
            in_chunks=True,
            retrieved=[False, False, True],
            packed=[False, False],
        )
        == "g4_not_packed"
    )
    assert (
        gate(in_body_only=False, in_chunks=True, retrieved=[False, True], packed=[False, True])
        == "g5_model_silent"
    )
    # PACK-717: rank 2 was skipped, the phrase is in rank 3, the second packed chunk
    assert (
        gate(
            in_body_only=False, in_chunks=True, retrieved=[False, False, True], packed=[False, True]
        )
        == "g5_model_silent"
    )


def test_body_text_strips_markup_and_skips_binary_types() -> None:
    body = b"<html><script>var x='widget';</script><p>Widget&nbsp;tests</p></html>"
    text = ga.body_text(body, "text/html; charset=utf-8")
    assert text is not None and "Widget" in text and "var x" not in text
    assert ga.body_text(b"%PDF-1.7", "application/pdf") is None


@pytest.mark.parametrize(("omitted", "unconfirmed"), [(1, None), (2, 1), (None, 1)])
def test_main_judges_the_chunk_packed_after_a_skipped_one(  # PACK-717
    tmp_path, capsys, omitted, unconfirmed
) -> None:
    """The phrase is only in rank 3 and rank 2 does not fit: packed, so the model lost it. An
    answer packed by the old rule (2 omitted) or without a stored count is counted apart."""
    crit = next(
        c
        for t in load_scope_pack(EXAMPLE_SCOPE).rubric.topics
        for c in t.criteria
        if c.id == "public_terms"
    )
    db = tmp_path / "s.sqlite"
    engine = create_engine(f"sqlite:///{db}")
    create_all(engine)
    eid, ids = seed(engine, "acme", {"/": ["alpha", "b" * 500, "Our liability is limited."]})
    with Session(engine) as session, session.begin():
        run = Run(stage="assess", status="finished")
        session.add(run)
        session.flush()
        run_id = run.id
    aid = record_assessment(
        engine,
        entity_id=eid,
        criterion_id=crit.id,
        extraction=Extraction("silent", (), "r", True, (), omitted=omitted or 0),
        route=Route("silent", None, "r"),
        rubric_version="1",
        extractor_model="m",
        verifier_model="m",
        run_id=run_id,
        retrieved_chunk_ids=ids["/"],
    )
    if omitted is None:
        with engine.begin() as conn:
            conn.execute(
                sa.text("update assessment set omitted_chunks=null where id=:i"), {"i": aid}
            )
    engine.dispose()
    cells = tmp_path / "cells.txt"
    cells.write_text(f"{eid} {crit.id}\n")
    args = ["--db", db, "--pack", EXAMPLE_SCOPE, "--cells", cells, "--out", tmp_path / "out"]
    assert ga.main([str(a) for a in args] + ["--max-chars", "200"]) == 0
    totals = json.loads(capsys.readouterr().out.splitlines()[0])["totals"]
    assert totals["g5_model_silent"] == 1 and "g4_not_packed" not in totals
    assert totals.get("repack_unconfirmed") == unconfirmed
