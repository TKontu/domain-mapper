"""Tests for ``landscape screen-set`` (TRIAGE-772); SQLite under a temp dir, CLI via CliRunner."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core.entity_store import Entity
from core.runs import Run, create_all
from core.screen_store import (
    STATUS_BORDERLINE,
    STATUS_IN_SCOPE,
    STATUS_OUT_OF_SCOPE,
    ScreenResultRow,
    latest_screen_segments,
)

EXAMPLE_SCOPE = str(Path(__file__).resolve().parent.parent / "scopes" / "_example")


@pytest.fixture
def engine(tmp_path, monkeypatch) -> Engine:
    for key in list(os.environ):
        if key.startswith("DM_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    url = f"sqlite:///{tmp_path}/dm.sqlite"
    monkeypatch.setenv("DM_DATABASE_URL", url)
    engine = create_engine(url)
    create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def add_run(engine: Engine) -> int:
    with Session(engine) as session, session.begin():
        run = Run(stage="screen", status="finished", started_at=datetime.now(UTC))
        session.add(run)
        session.flush()
        return run.id


def add_entity(
    engine: Engine,
    name: str,
    *,
    domain: str,
    status: str,
    scope_id: str = "example",
    merged_into: int | None = None,
) -> int:
    with Session(engine) as session, session.begin():
        entity = Entity(
            scope_id=scope_id,
            name=name,
            primary_domain=domain,
            status=status,
            merged_into=merged_into,
        )
        session.add(entity)
        session.flush()
        return entity.id


def add_verdict(
    engine: Engine,
    entity_id: int,
    run_id: int,
    *,
    in_scope: bool,
    segments: list[str],
    confidence: float,
    reason: str,
    borderline: bool,
    created_at: datetime,
) -> int:
    with Session(engine) as session, session.begin():
        row = ScreenResultRow(
            entity_id=entity_id,
            run_id=run_id,
            in_scope=in_scope,
            segments=segments,
            confidence=confidence,
            reason=reason,
            borderline=borderline,
            enough_text=True,
            created_at=created_at,
        )
        session.add(row)
        session.flush()
        return row.id


def invoke_set(*args: str):
    return CliRunner().invoke(cli.app, ["screen-set", "--scope", EXAMPLE_SCOPE, *args])


def invoke_list(*args: str):
    return CliRunner().invoke(cli.app, ["screen-list", "--scope", EXAMPLE_SCOPE, *args])


def test_screen_set_preserves_segments_and_updates_screen_list(engine) -> None:
    prior_run = add_run(engine)
    entity_id = add_entity(engine, "Border One", domain="b1.example", status=STATUS_BORDERLINE)
    add_verdict(
        engine,
        entity_id,
        prior_run,
        in_scope=True,
        segments=["agency"],
        confidence=0.55,
        reason="ambiguous",
        borderline=True,
        created_at=datetime(2026, 3, 1, 10, 0, tzinfo=UTC),
    )

    res = invoke_set(
        "--entity",
        str(entity_id),
        "--status",
        STATUS_IN_SCOPE,
        "--reason",
        "confirmed certified agency",
    )
    assert res.exit_code == 0, res.output

    with Session(engine) as session:
        latest_run = session.scalar(sa.select(Run).order_by(Run.id.desc()).limit(1))
        latest_row = session.scalar(
            sa.select(ScreenResultRow).order_by(ScreenResultRow.id.desc()).limit(1)
        )
        assert latest_run is not None
        assert latest_row is not None
        assert latest_run.stage == "screen_set"
        assert latest_run.status == "finished"
        expected_line = (
            f"entity {entity_id} (b1.example): borderline -> in_scope "
            f"(result {latest_row.id}, run {latest_run.id})"
        )
    assert res.output.strip() == expected_line

    # Immediately reflected in screen-list
    res_border = invoke_list()
    assert res_border.exit_code == 0, res_border.output
    assert res_border.output == ""

    res_in = invoke_list("--status", "in_scope")
    assert res_in.exit_code == 0, res_in.output
    assert res_in.output.splitlines() == [
        f"{entity_id}\tin_scope\t1.00\tb1.example\tBorder One\tagency\tconfirmed certified agency"
    ]


def test_screen_set_explicit_segment_override(engine) -> None:
    prior_run = add_run(engine)
    entity_id = add_entity(engine, "Switch Org", domain="sw.example", status=STATUS_BORDERLINE)
    add_verdict(
        engine,
        entity_id,
        prior_run,
        in_scope=True,
        segments=["agency"],
        confidence=0.5,
        reason="ambiguous",
        borderline=True,
        created_at=datetime(2026, 3, 1, 10, 0, tzinfo=UTC),
    )

    res = invoke_set(
        "--entity",
        str(entity_id),
        "--status",
        STATUS_OUT_OF_SCOPE,
        "--reason",
        "reclassified",
        "--segment",
        "freelancer_network",
        "--segment",
        "agency",
        "--segment",
        "freelancer_network",
    )
    assert res.exit_code == 0, res.output
    assert latest_screen_segments(engine, entity_id) == ("freelancer_network", "agency")


@pytest.mark.parametrize(
    "args",
    [
        ["--entity", "0", "--status", "in_scope", "--reason", "ok"],
        ["--entity", "-2", "--status", "in_scope", "--reason", "ok"],
        ["--entity", "1", "--status", "bogus", "--reason", "ok"],
        ["--entity", "1", "--status", "unscreened", "--reason", "ok"],
        ["--entity", "1", "--status", "in_scope", "--reason", "   "],
        ["--entity", "1", "--status", "in_scope", "--reason", "line1\nline2"],
        ["--entity", "1", "--status", "in_scope", "--reason", "line1\rline2"],
        ["--entity", "1", "--status", "in_scope", "--reason", "ok", "--segment", "unknown_seg"],
        ["--entity", "1", "--status", "in_scope", "--reason", "ok", "--segment", "   "],
    ],
)
def test_screen_set_invalid_args_exit_2_before_db_open(monkeypatch, args: list[str]) -> None:
    def boom(*_args, **_kwargs):
        raise AssertionError("DB should not be opened on invalid CLI arguments")

    monkeypatch.setattr(cli, "_open_engine", boom)
    res = invoke_set(*args)
    assert res.exit_code == 2
    assert "error:" in res.output.lower()


def test_screen_set_missing_wrong_scope_and_merged_exit_2(engine) -> None:
    target_id = add_entity(engine, "Target", domain="t.example", status=STATUS_IN_SCOPE)
    merged_id = add_entity(
        engine, "Merged", domain="m.example", status=STATUS_BORDERLINE, merged_into=target_id
    )
    other_id = add_entity(
        engine, "Other", domain="o.example", status=STATUS_BORDERLINE, scope_id="other"
    )

    for bad_id in (999999, other_id, merged_id):
        res = invoke_set(
            "--entity",
            str(bad_id),
            "--status",
            STATUS_IN_SCOPE,
            "--reason",
            "attempt",
        )
        assert res.exit_code == 2
        assert "error:" in res.output.lower()

    with Session(engine) as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(Run)) == 0
        assert session.scalar(sa.select(sa.func.count()).select_from(ScreenResultRow)) == 0
