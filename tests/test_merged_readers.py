"""RV-06: cells left on an entity merged into another (RD-00) leave every assessment reader."""

from __future__ import annotations

import sqlalchemy as sa

from app import binary_review
from core import cell_flag, evidence_audit, silent_audit, support_check
from core.assessment_store import AssessmentRow
from core.search_receipt import search_receipts
from tests.test_support_check import CRIT, TEXT, _cell, _run
from tests.test_understand import engine, seed  # noqa: F401


def _merged_pair(engine):  # noqa: F811
    """Target and merged source entity, each with one cell; returns (run, t, s, t_cell, s_cell)."""
    run_id = _run(engine)
    t, tchunks = seed(engine, "keep", {"/terms": [TEXT]})
    s, schunks = seed(engine, "dup", {"/terms": [TEXT]})
    ta = _cell(engine, run_id, t, tchunks["/terms"][0])
    sa_ = _cell(engine, run_id, s, schunks["/terms"][0])
    with engine.begin() as conn:
        conn.execute(
            sa.text("UPDATE entity SET status = 'merged', merged_into = :t WHERE id = :s"),
            {"t": t, "s": s},
        )
    return run_id, t, s, ta, sa_


def test_evidence_audit_sample_excludes_merged(engine) -> None:  # noqa: F811
    _, _, _, ta, _ = _merged_pair(engine)
    assert evidence_audit.sample_current_ids(engine, 10, 0) == [ta]


def test_silent_audit_sample_excludes_merged(engine) -> None:  # noqa: F811
    run_id, _, _, ta, _ = _merged_pair(engine)
    with engine.begin() as conn:
        conn.execute(
            sa.update(AssessmentRow).values(route_kind="silent", abstain_reason="no_evidence")
        )
    assert [c.assessment_id for c in silent_audit.sample_cells(engine, run_id, 10, 0)] == [ta]


def test_search_receipts_exclude_merged(engine) -> None:  # noqa: F811
    _, _, _, ta, sa_ = _merged_pair(engine)
    with engine.connect() as conn:
        assert set(search_receipts(conn, [ta, sa_], {})) == {ta}


def test_support_check_items_exclude_merged(engine) -> None:  # noqa: F811
    _, _, _, ta, _ = _merged_pair(engine)
    assert {i.assessment_id for i in support_check.iter_items(engine)} == {ta}


def test_cell_flag_queue_ignores_merged_cell(engine) -> None:  # noqa: F811
    _, _, s, _, _ = _merged_pair(engine)
    cell_flag.add_flag(engine, "example", str(s), CRIT.id, {CRIT.id}, "check", "test")
    [item] = cell_flag.queue(engine, "example")
    assert item.status == cell_flag.NO_ASSESSMENT


def test_binary_review_rows_exclude_merged(engine) -> None:  # noqa: F811
    _, t, s, _, _ = _merged_pair(engine)
    rows = binary_review.build_rows(
        engine, {CRIT.id: "q"}, {CRIT.id: []}, [(t, CRIT.id), (s, CRIT.id)]
    )
    assert rows and {r.cell for r in rows} == {f"{t}:{CRIT.id}"}
