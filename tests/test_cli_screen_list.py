"""Tests for ``landscape screen-list`` (TRIAGE-771); SQLite under a temp dir, CLI via CliRunner."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core.entity_store import STATUS_UNSCREENED, Entity
from core.runs import Run, create_all
from core.screen_store import (
    STATUS_BORDERLINE,
    STATUS_IN_SCOPE,
    STATUS_INSUFFICIENT_TEXT,
    STATUS_OUT_OF_SCOPE,
    ScreenResultRow,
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
    enough_text: bool | None = True,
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
            enough_text=enough_text,
            created_at=created_at,
        )
        session.add(row)
        session.flush()
        return row.id


def invoke(*args: str):
    return CliRunner().invoke(cli.app, ["screen-list", "--scope", EXAMPLE_SCOPE, *args])


def test_screen_list_default_borderline_and_status_filters(engine) -> None:
    run_id = add_run(engine)
    t0 = datetime(2026, 3, 1, 10, 0, tzinfo=UTC)
    e_b1 = add_entity(engine, "Border One", domain="b1.example", status=STATUS_BORDERLINE)
    e_in = add_entity(engine, "In One", domain="in1.example", status=STATUS_IN_SCOPE)
    e_out = add_entity(engine, "Out One", domain="out1.example", status=STATUS_OUT_OF_SCOPE)
    e_thin = add_entity(engine, "Thin One", domain="thin1.example", status=STATUS_INSUFFICIENT_TEXT)
    e_un = add_entity(engine, "Unscreened One", domain="un1.example", status=STATUS_UNSCREENED)
    e_merged = add_entity(
        engine, "Merged Border", domain="mb.example", status=STATUS_BORDERLINE, merged_into=e_in
    )

    add_verdict(
        engine,
        e_b1,
        run_id,
        in_scope=True,
        segments=["segment_a", "segment_b"],
        confidence=0.55,
        reason="ambiguous offering",
        borderline=True,
        created_at=t0,
    )
    add_verdict(
        engine,
        e_in,
        run_id,
        in_scope=True,
        segments=["segment_a"],
        confidence=0.92,
        reason="clear match",
        borderline=False,
        created_at=t0 + timedelta(minutes=1),
    )
    add_verdict(
        engine,
        e_out,
        run_id,
        in_scope=False,
        segments=[],
        confidence=0.88,
        reason="unrelated",
        borderline=False,
        created_at=t0 + timedelta(minutes=2),
    )
    add_verdict(
        engine,
        e_thin,
        run_id,
        in_scope=False,
        segments=[],
        confidence=0.1,
        reason="too short",
        borderline=False,
        enough_text=False,
        created_at=t0 + timedelta(minutes=3),
    )
    add_verdict(
        engine,
        e_merged,
        run_id,
        in_scope=True,
        segments=["segment_a"],
        confidence=0.5,
        reason="folded",
        borderline=True,
        created_at=t0,
    )

    # Default filter: borderline only (merged excluded)
    res_default = invoke()
    assert res_default.exit_code == 0, res_default.output
    assert res_default.output.splitlines() == [
        f"{e_b1}\tborderline\t0.55\tb1.example\tBorder One\tsegment_a,segment_b\tambiguous offering"
    ]

    # --status in_scope
    res_in = invoke("--status", "in_scope")
    assert res_in.exit_code == 0, res_in.output
    assert res_in.output.splitlines() == [
        f"{e_in}\tin_scope\t0.92\tin1.example\tIn One\tsegment_a\tclear match"
    ]

    # --status all (includes unscreened with '-' placeholders, excludes merged)
    res_all = invoke("--status", "all")
    assert res_all.exit_code == 0, res_all.output
    assert res_all.output.splitlines() == [
        f"{e_b1}\tborderline\t0.55\tb1.example\tBorder One\tsegment_a,segment_b\tambiguous offering",
        f"{e_in}\tin_scope\t0.92\tin1.example\tIn One\tsegment_a\tclear match",
        f"{e_out}\tout_of_scope\t0.88\tout1.example\tOut One\t-\tunrelated",
        f"{e_thin}\tinsufficient_text\t0.10\tthin1.example\tThin One\t-\ttoo short",
        f"{e_un}\tunscreened\t-\tun1.example\tUnscreened One\t-\t-",
    ]

    # --limit
    res_limited = invoke("--status", "all", "--limit", "2")
    assert res_limited.exit_code == 0, res_limited.output
    assert len(res_limited.output.splitlines()) == 2
    assert res_limited.output.splitlines()[0].startswith(f"{e_b1}\t")
    assert res_limited.output.splitlines()[1].startswith(f"{e_in}\t")


def test_screen_list_json_output(engine) -> None:
    run_id = add_run(engine)
    t0 = datetime(2026, 3, 1, 10, 0, tzinfo=UTC)
    e_b = add_entity(engine, "Border Org", domain="b.example", status=STATUS_BORDERLINE)
    e_u = add_entity(engine, "Unscreened Org", domain="u.example", status=STATUS_UNSCREENED)
    add_verdict(
        engine,
        e_b,
        run_id,
        in_scope=True,
        segments=["seg1"],
        confidence=0.6,
        reason="line1\nline2",
        borderline=True,
        enough_text=True,
        created_at=t0,
    )

    res = invoke("--status", "all", "--json")
    assert res.exit_code == 0, res.output
    records = [json.loads(line) for line in res.output.splitlines()]
    assert records == [
        {
            "entity_id": e_b,
            "primary_domain": "b.example",
            "name": "Border Org",
            "status": "borderline",
            "in_scope": True,
            "segments": ["seg1"],
            "confidence": 0.6,
            "reason": "line1\nline2",
            "borderline": True,
            "enough_text": True,
            "screened_at": "2026-03-01T10:00:00+00:00",
        },
        {
            "entity_id": e_u,
            "primary_domain": "u.example",
            "name": "Unscreened Org",
            "status": "unscreened",
            "in_scope": None,
            "segments": [],
            "confidence": None,
            "reason": None,
            "borderline": None,
            "enough_text": None,
            "screened_at": None,
        },
    ]


def test_screen_list_tsv_sanitizes_tabs_and_newlines(engine) -> None:
    run_id = add_run(engine)
    t0 = datetime(2026, 3, 1, 10, 0, tzinfo=UTC)
    entity_id = add_entity(
        engine, "Name\tWith\nNewlines\r\nHere", domain="san.example", status=STATUS_BORDERLINE
    )
    add_verdict(
        engine,
        entity_id,
        run_id,
        in_scope=True,
        segments=["seg1"],
        confidence=0.5,
        reason="first\tcol\nsecond\r\nthird",
        borderline=True,
        created_at=t0,
    )

    res = invoke()
    assert res.exit_code == 0, res.output
    lines = res.output.splitlines()
    assert len(lines) == 1
    fields = lines[0].split("\t")
    assert len(fields) == 7
    assert fields == [
        str(entity_id),
        "borderline",
        "0.50",
        "san.example",
        "Name With Newlines Here",
        "seg1",
        "first col second third",
    ]


def test_screen_list_empty_exits_zero(engine) -> None:
    res = invoke()
    assert res.exit_code == 0, res.output
    assert res.output == ""
    res_json = invoke("--json")
    assert res_json.exit_code == 0, res_json.output
    assert res_json.output == ""


def test_screen_list_invalid_status_exits_2_before_db_open(monkeypatch) -> None:
    def boom(*_args, **_kwargs):
        raise AssertionError("DB should not be opened on invalid --status")

    monkeypatch.setattr(cli, "_open_engine", boom)
    res = invoke("--status", "bogus")
    assert res.exit_code == 2
    assert "invalid --status" in res.output.lower()
