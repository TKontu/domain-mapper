"""Tests for RD-00 ``core.entity_merge`` and ``landscape entity-merge`` (fold one entity into another)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core import entity_merge as em
from core.assessment_store import AssessmentRow, current_assessments
from core.cell_flag import add_flag
from core.migrate import migrate_additive
from tests.test_support_check import CRIT, TEXT, _cell, _run
from tests.test_understand import EXAMPLE_SCOPE, engine, seed  # noqa: F401


def _status(engine, aid: int, status: str, minutes: int = 0) -> None:  # noqa: F811
    at = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=minutes)
    with engine.begin() as conn:
        conn.execute(
            sa.update(AssessmentRow)
            .where(AssessmentRow.id == aid)
            .values(status=status, created_at=at)
        )


def _pair(engine):  # noqa: F811
    """Two entities, each with one snapshot and one cell on the same criterion."""
    run_id = _run(engine)
    t, tchunks = seed(engine, "keep", {"/terms": [TEXT]})
    s, schunks = seed(engine, "dup", {"/terms": [TEXT]})
    ta = _cell(engine, run_id, t, tchunks["/terms"][0])
    sa_ = _cell(engine, run_id, s, schunks["/terms"][0])
    return s, t, sa_, ta


def _owner(engine, aid: int) -> int:  # noqa: F811
    with Session(engine) as session:
        return session.get(AssessmentRow, aid).entity_id  # type: ignore[union-attr]


def test_dry_run_writes_nothing(engine) -> None:  # noqa: F811
    s, t, _, _ = _pair(engine)
    with engine.connect() as conn:
        before = conn.execute(sa.text("SELECT * FROM snapshot ORDER BY id")).fetchall()
    plan = em.merge_entities(engine, "example", s, t, apply=False)
    assert plan.applied is False
    assert plan.moved["snapshot"] == 1
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT * FROM snapshot ORDER BY id")).fetchall() == before
        status = conn.execute(sa.text("SELECT status FROM entity WHERE id = :i"), {"i": s})
        assert status.scalar_one() == "in_scope"


def test_apply_repoints_rows_and_hides_source(engine) -> None:  # noqa: F811
    s, t, sa_, ta = _pair(engine)
    _status(engine, ta, "silent", 0)
    _status(engine, sa_, "strong", 1)
    add_flag(engine, "example", str(s), CRIT.id, {CRIT.id}, "check", "test")
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO candidate (name, url, channel, found_at, resolved_entity_id)"
                " VALUES ('dup', 'https://dup.example', 'list', '2026-01-01', :s)"
            ),
            {"s": s},
        )
    plan = em.merge_entities(engine, "example", s, t, apply=True)
    assert plan.applied
    assert plan.moved["snapshot"] == 1 and plan.moved["cell_flag"] == 1
    assert plan.moved["candidate"] == 1
    with engine.connect() as conn:
        n = conn.execute(sa.text("SELECT count(*) FROM snapshot WHERE entity_id = :t"), {"t": t})
        assert n.scalar_one() == 2
        row = conn.execute(
            sa.text("SELECT status, merged_into FROM entity WHERE id = :s"), {"s": s}
        ).one()
        assert tuple(row) == (em.STATUS_MERGED, t)
    # the stronger source cell is now the target's current cell; source has no current cell
    current = current_assessments(engine)
    assert {c.entity_id for c in current} == {t}
    assert [c.id for c in current] == [sa_]
    assert [c.kept for c in plan.conflicts] == ["source"]


def test_conflict_keeps_stronger_target_and_reports_other(engine) -> None:  # noqa: F811
    s, t, sa_, ta = _pair(engine)
    _status(engine, ta, "strong", 0)
    _status(engine, sa_, "weak", 5)  # later, so a plain re-point would make it current
    plan = em.merge_entities(engine, "example", s, t, apply=True)
    (conflict,) = plan.conflicts
    assert conflict.kept == "target"
    assert conflict.dropped_id == sa_ and conflict.dropped_status == "weak"
    assert _owner(engine, sa_) == s
    assert [c.id for c in current_assessments(engine)] == [ta]


def test_conflict_tie_keeps_target(engine) -> None:  # noqa: F811
    s, t, sa_, ta = _pair(engine)
    _status(engine, ta, "silent", 0)
    _status(engine, sa_, "silent", 5)
    plan = em.merge_entities(engine, "example", s, t, apply=True)
    assert [c.kept for c in plan.conflicts] == ["target"]
    assert [c.id for c in current_assessments(engine)] == [ta]


def test_source_only_cell_moves_with_history(engine) -> None:  # noqa: F811
    run_id = _run(engine)
    t, _ = seed(engine, "keep", {"/a": [TEXT]})
    s, chunks = seed(engine, "dup", {"/terms": [TEXT]})
    old = _cell(engine, run_id, s, chunks["/terms"][0])
    new = _cell(engine, run_id, s, chunks["/terms"][0])
    plan = em.merge_entities(engine, "example", s, t, apply=True)
    assert plan.moved["assessment"] == 2 and not plan.conflicts
    assert _owner(engine, old) == t and _owner(engine, new) == t


def test_rank_published_beats_any_unpublished() -> None:
    assert em.cell_rank("published", "weak") > em.cell_rank("unverified", "strong")
    assert em.cell_rank("unverified", "strong") > em.cell_rank("unverified", "weak")
    assert em.cell_rank("unverified", "weak") > em.cell_rank("n/a", "silent")
    # PA-01: a presence not_stated cell is no claim, ranked like silent.
    assert em.cell_rank("n/a", "not_stated") == em.cell_rank("n/a", "silent")
    weak_unsure = em.cell_rank("unverified", "weak", "unsure")
    assert weak_unsure > em.cell_rank("unverified", "strong", "refuted")


@pytest.mark.parametrize("case", ["same", "missing", "scope", "merged"])
def test_refusals(engine, case: str) -> None:  # noqa: F811
    s, t, _, _ = _pair(engine)
    if case == "merged":
        em.merge_entities(engine, "example", s, t, apply=True)
    args = {
        "same": (t, t, "example"),
        "missing": (999, t, "example"),
        "scope": (s, t, "other"),
        "merged": (s, t, "example"),
    }[case]
    with pytest.raises(em.MergeError):
        em.merge_entities(engine, args[2], args[0], args[1], apply=True)


def test_column_added_additively(engine) -> None:  # noqa: F811
    with engine.begin() as conn:
        conn.execute(sa.text("ALTER TABLE entity DROP COLUMN merged_into"))
    plan = migrate_additive(engine)
    assert any("merged_into" in s for s in plan.statements)


def test_cli_dry_run_then_apply(monkeypatch, engine) -> None:  # noqa: F811
    s, t, _, _ = _pair(engine)
    monkeypatch.setattr(cli, "_open_engine", lambda settings: engine)
    monkeypatch.setattr(engine, "dispose", lambda: None)
    base = ["entity-merge", "--scope", str(EXAMPLE_SCOPE), "--source", str(s), "--into", str(t)]
    dry = CliRunner().invoke(cli.app, base)
    assert dry.exit_code == 0, dry.output
    assert "dry run" in dry.output and "conflicts 1" in dry.output
    done = CliRunner().invoke(cli.app, [*base, "--apply"])
    assert done.exit_code == 0, done.output
    assert "applied" in done.output
    again = CliRunner().invoke(cli.app, [*base, "--apply"])
    assert again.exit_code == 2
