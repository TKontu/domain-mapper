"""RV-07: entity-list readers that drive pipeline stages skip entities merged into another."""

from __future__ import annotations

import csv
import json
import os

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from app.cli import _count_entities_without_brief
from core.entity_store import count_entities_by_status, iter_entities, scope_entity_ids
from core.runs import create_all
from tests.test_understand import engine, seed  # noqa: F401


def _merged_pair(engine):  # noqa: F811
    t, _ = seed(engine, "keep", {})
    s, _ = seed(engine, "dup", {})
    with engine.begin() as conn:
        conn.execute(
            sa.text("UPDATE entity SET status = 'merged', merged_into = :t WHERE id = :s"),
            {"t": t, "s": s},
        )
    return t, s


def test_iter_entities_skips_merged(engine) -> None:  # noqa: F811
    t, s = _merged_pair(engine)
    assert [r.id for r in iter_entities(engine, "example")] == [t]
    assert [r.id for r in iter_entities(engine, "example", include_merged=True)] == [t, s]


def test_count_entities_by_status_skips_merged(engine) -> None:  # noqa: F811
    _merged_pair(engine)
    assert count_entities_by_status(engine, "example") == {"in_scope": 1}


def test_scope_entity_ids_skips_merged(engine) -> None:  # noqa: F811
    t, _ = _merged_pair(engine)
    with Session(engine) as session:
        assert scope_entity_ids(session, "example") == [t]


def test_count_without_brief_skips_merged(engine) -> None:  # noqa: F811
    _merged_pair(engine)
    assert _count_entities_without_brief(engine) == 1


@pytest.mark.parametrize("fmt", ["jsonl", "csv"])
def test_scores_export_skips_merged_entity(tmp_path, monkeypatch, fmt) -> None:
    """RV-05 residual (closed by RV-07): scores-export writes no row for a merged entity."""
    from tests.test_cli_scores_export import EXAMPLE_SCOPE, add_entity, add_run, add_screen

    for key in list(os.environ):
        if key.startswith("DM_"):
            monkeypatch.delenv(key)
    url = f"sqlite:///{tmp_path}/dm.sqlite"
    monkeypatch.setenv("DM_DATABASE_URL", url)
    eng = sa.create_engine(url)
    create_all(eng)
    rid = add_run(eng)
    keep, dup = add_entity(eng, "keep"), add_entity(eng, "dup")
    for eid in (keep, dup):
        add_screen(eng, rid, eid, [])
    merge = ["entity-merge", "--scope", EXAMPLE_SCOPE, "--source", str(dup), "--into", str(keep)]
    assert CliRunner().invoke(cli.app, [*merge, "--apply"]).exit_code == 0
    out = tmp_path / f"scores.{fmt}"
    args = ["scores-export", "--scope", EXAMPLE_SCOPE, "--out", str(out), "--format", fmt]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    lines = out.read_text(encoding="utf-8").splitlines()
    if fmt == "jsonl":
        ids = [json.loads(line)["entity_id"] for line in lines]
    else:
        ids = [int(row[0]) for row in csv.reader(lines[1:])]
    assert ids == [keep]
    eng.dispose()
