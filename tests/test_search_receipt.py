"""Tests for CE-01 search receipts (``core.search_receipt``), their export columns and RFQ list."""

from __future__ import annotations

import csv
import json
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from app.mosaic import render_entity_page
from core.assess import Extraction
from core.assessment_store import AssessmentRetrievalRow, record_assessment
from core.chunk_store import ChunkRow
from core.scope_pack import load_scope_pack
from core.search_receipt import BATCH, search_receipts
from core.snapshot_store import SnapshotRow
from core.verify import Route
from tests._fact_free_scope import fact_free_example
from tests.test_cli_scores_export import (  # noqa: F401  (engine is a fixture)
    EXAMPLE_SCOPE,
    VERSION,
    add,
    add_run,
    engine,
)

T1 = datetime(2026, 1, 1, tzinfo=UTC)
T2 = datetime(2026, 2, 1, tzinfo=UTC)


def _page(engine, entity: int, url: str, kind: str, at: datetime, texts: list[str]) -> None:  # noqa: ANN001, F811
    with Session(engine) as s, s.begin():
        snap = SnapshotRow(
            entity_id=entity,
            url=url,
            final_url=url,
            content_type="text/html",
            sha256="0" * 64,
            fetched_at=at,
            source_kind=kind,
        )
        s.add(snap)
        s.flush()
        for i, text in enumerate(texts):
            s.add(
                ChunkRow(
                    snapshot_id=snap.id,
                    seq=i,
                    text=text,
                    heading_path=[],
                    char_start=0,
                    char_end=len(text),
                )
            )


def _silent(engine, rid: int, entity: int, crit: str, reason: str, omitted: int, n: int) -> int:  # noqa: ANN001, F811
    aid = record_assessment(
        engine,
        entity_id=entity,
        criterion_id=crit,
        extraction=Extraction("silent", (), "r", True, (), omitted=omitted),
        route=Route("silent", None, "r"),
        rubric_version=VERSION,
        extractor_model="e",
        verifier_model="v",
        run_id=rid,
        pipeline="staged",
        abstain_reason=reason,
    )
    with Session(engine) as s, s.begin():
        s.add_all(AssessmentRetrievalRow(assessment_id=aid, rank=k, chunk_id=k) for k in range(n))
    return aid


def _seed(engine) -> tuple[int, int, int]:  # noqa: ANN001, F811
    rid = add_run(engine)
    _page(engine, 1, "https://a.example/", "homepage", T1, ["We are certified.", "Contact"])
    _page(engine, 1, "https://a.example/t", "link", T2, ["Pricing", "Prices"])
    _page(engine, 2, "https://b.example/", "homepage", T1, ["other entity terms"])
    asked = _silent(engine, rid, 1, "iso17100", "not_addressed", 1, 3)
    gated = _silent(engine, rid, 1, "public_terms", "not_in_inventory", 0, 0)
    return rid, asked, gated


def test_receipt_fields_for_asked_and_not_asked_cells(engine) -> None:  # noqa: F811
    rid, asked, gated = _seed(engine)
    hints = {"iso17100": ["certified"], "public_terms": ["terms"]}
    with engine.connect() as conn:
        got = search_receipts(conn, [asked, gated], hints)
    a, g = got[asked], got[gated]
    assert (a.pages_read, a.chunks_total, a.source_kinds) == (2, 4, ["homepage", "link"])
    assert a.last_fetched == T2.isoformat()
    assert (a.retrieved, a.packed, a.hints) == (3, 2, ["certified"])
    assert a.hint_present is True and a.question_asked is True
    assert (a.abstain_reason, a.run_id) == ("not_addressed", rid)
    assert a.run_date is not None
    assert "question was not answered" in a.text and "registers were not checked" in a.text
    # another entity's page with the hint does not count; gated cell: question not asked
    assert g.hint_present is False and g.question_asked is False
    assert (g.retrieved, g.packed) == (0, 0)
    assert "the question was not asked" in g.text and "own pages" in g.text
    assert a.text != g.text


def test_packed_is_null_without_omitted_chunks_and_empty_input_queries_nothing(engine) -> None:  # noqa: F811
    _, asked, _ = _seed(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("UPDATE assessment SET omitted_chunks = NULL")
    with engine.connect() as conn:
        assert search_receipts(conn, [asked], {})[asked].packed is None
        assert search_receipts(conn, [], {}) == {}
    assert BATCH == 500


def _export(tmp_path: Path, fmt: str) -> str:
    out = tmp_path / f"e.{fmt}"
    result = CliRunner().invoke(
        # CE-03: column positions are pinned on the example pack without attributes.
        cli.app,
        ["export", "--scope", fact_free_example(), "--out", str(out), "--format", fmt],
    )
    assert result.exit_code == 0, result.output
    return out.read_text(encoding="utf-8")


def test_export_appends_receipt_key_and_csv_columns(engine, tmp_path) -> None:  # noqa: F811
    rid, asked, gated = _seed(engine)
    add(engine, rid, 2, "iso17100", "strong")
    rows = {r["id"]: r for r in map(json.loads, _export(tmp_path, "json").splitlines())}
    assert list(rows[asked])[-7:-5] == ["cell_state", "receipt"]
    assert rows[asked]["receipt"]["hint_present"] is True  # pack hint "certified"
    assert rows[asked]["receipt"]["question_asked"] is True
    assert rows[gated]["receipt"]["question_asked"] is False
    [other] = [r for r in rows.values() if r["status"] != "silent"]
    assert other["receipt"] is None
    reader = csv.reader(_export(tmp_path, "csv").splitlines())
    header = next(reader)
    assert header == [*cli.EXPORT_CSV_HEADER, *cli.EXPORT_ORIGIN_HEADER, "criterion_stale"]
    assert header[-18:-14] == ["cell_state", "pages_read", "hint_present", "question_asked"]
    by_id = {r[0]: r[-17:-14] for r in reader}
    assert by_id[str(asked)] == ["2", "True", "True"]
    assert by_id[str(gated)] == ["2", "False", "False"]


def test_entity_page_lists_not_stated_criteria_with_question() -> None:
    pack = load_scope_pack(EXAMPLE_SCOPE)
    questions = {c.id: c.question for t in pack.rubric.topics for c in t.criteria}
    line = {"entity_id": 1, "entity_status": "in_scope", "segments": ["agency"], "topics": []}
    receipt = {"text": "Searched 2 pages; the question was not answered."}
    rows = {"public_terms": {"status": "silent", "abstain_reason": "x", "receipt": receipt}}
    page = render_entity_page(pack, line, rows, "../p.html")
    assert '<section class="rfq">' in page
    rfq = page.split('<section class="rfq">', 1)[1].split("</section>", 1)[0]
    # silent cell and the unassessed applicable criterion are both not_stated
    for crit in ("public_terms", "iso17100"):
        assert f'data-criterion="{crit}"' in rfq
        assert questions[crit].replace("'", "&#x27;") in rfq
    assert "Searched 2 pages" in rfq


def test_entity_page_without_not_stated_cells_has_no_rfq_list() -> None:
    pack = load_scope_pack(EXAMPLE_SCOPE)
    line = {"entity_id": 1, "entity_status": "out_of_scope", "segments": ["agency"], "topics": []}
    assert 'class="rfq"' not in render_entity_page(pack, line, {}, "../p.html")
