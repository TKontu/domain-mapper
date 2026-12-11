"""Tests for title-form entity names (UK01-NAME-657); synthetic pages, SQLite, offline."""

from __future__ import annotations

import hashlib
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, select
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from adapters.blob_store import FilesystemBlobStore
from app import cli
from core.entity_name import (
    FLAG_CONFLICT,
    FLAG_NO_STRUCTURED_NAME,
    ORIGIN_OG_SITE_NAME,
    ORIGIN_SCHEMA_ORG,
    EntityNameOrigin,
    is_title_form,
    page_names,
    resolve_name,
)
from core.entity_store import Entity
from core.runs import create_all
from core.snapshot_store import SnapshotRow

SCOPE = Path(__file__).resolve().parents[1] / "scopes" / "_example"


def page(og: str | None = None, ld: str | None = None) -> bytes:
    head = "<title>Widgets | Acme Tools</title>"
    if og is not None:
        head += f'<meta property="og:site_name" content="{og}">'
    if ld is not None:
        head += f'<script type="application/ld+json">{ld}</script>'
    return f"<html><head>{head}</head><body><p>x</p></body></html>".encode()


ORG = '{"@context":"https://schema.org","@type":"Organization","name":"Acme Tools Ltd"}'


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Industrial widgets | Acme Tools", True),
        ("Home – Acme", True),
        ("Products - Acme", True),
        ("Acme Tools Ltd", False),
        ("Smith-Jones Ltd", False),
        ("A&B Holdings", False),
    ],
)
def test_is_title_form(name: str, expected: bool) -> None:
    assert is_title_form(name) is expected


def test_page_names_reads_schema_org_graph_and_og() -> None:
    graph = (
        '{"@graph":[{"@type":"WebSite","name":"Site"},'
        '{"@type":["Corporation"],"name":" Acme   Tools Ltd "}]}'
    )
    names = page_names(page(og="Acme", ld=graph))
    assert names.schema_org == {"Acme Tools Ltd"}
    assert names.og_site_name == {"Acme"}


def test_page_names_ignores_bad_json_and_non_org() -> None:
    names = page_names(page(ld='{"@type":"WebPage","name":"P"}') + page(ld="{not json"))
    assert names.schema_org == frozenset()


def test_schema_org_wins_over_og() -> None:
    r = resolve_name([(1, page(og="Acme")), (2, page(ld=ORG))])
    assert (r.name, r.origin, r.snapshot_id) == ("Acme Tools Ltd", ORIGIN_SCHEMA_ORG, 2)


def test_og_used_when_no_schema_org() -> None:
    r = resolve_name([(5, page(og="Acme Tools")), (6, page(og="Acme Tools"))])
    assert (r.name, r.origin, r.snapshot_id) == ("Acme Tools", ORIGIN_OG_SITE_NAME, 5)


def test_conflicting_og_is_flagged_not_guessed() -> None:
    r = resolve_name([(1, page(og="Acme")), (2, page(og="Other"))])
    assert (r.name, r.origin) == (None, FLAG_CONFLICT)


def test_title_form_structured_name_is_not_used() -> None:
    r = resolve_name([(1, page(og="Widgets | Acme"))])
    assert (r.name, r.origin) == (None, FLAG_CONFLICT)


def test_no_structured_name_is_flagged() -> None:
    r = resolve_name([(1, page())])
    assert (r.name, r.origin, r.snapshot_id) == (None, FLAG_NO_STRUCTURED_NAME, None)


@pytest.fixture
def env(tmp_path, monkeypatch) -> Any:
    for key in list(os.environ):
        if key.startswith("DM_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    url = f"sqlite:///{tmp_path}/dm.sqlite"
    monkeypatch.setenv("DM_DATABASE_URL", url)
    monkeypatch.setenv("RAW_STORE_DIR", str(tmp_path / "raw"))
    engine = create_engine(url)
    create_all(engine)
    try:
        yield engine, FilesystemBlobStore(tmp_path / "raw")
    finally:
        engine.dispose()


def add(
    engine: Engine, store: FilesystemBlobStore | None, eid: int, name: str, body: bytes
) -> None:
    if store is not None:
        store.put(body)
    with Session(engine) as session, session.begin():
        session.add(
            Entity(
                id=eid,
                scope_id="example",
                name=name,
                primary_domain=f"e{eid}.test",
                status="unscreened",
            )
        )
        session.add(
            SnapshotRow(
                entity_id=eid,
                url=f"https://e{eid}.test/",
                final_url=f"https://e{eid}.test/",
                content_type="text/html",
                sha256=hashlib.sha256(body).hexdigest(),
                fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
                source_kind="crawl",
            )
        )


def names(engine: Engine) -> dict[int, str]:
    with Session(engine) as session:
        return {i: n for i, n in session.execute(select(Entity.id, Entity.name))}


def test_cli_dry_run_writes_nothing(env) -> None:
    engine, store = env
    add(engine, store, 1, "Widgets | Acme Tools", page(ld=ORG))
    add(engine, store, 2, "Plain Co", page(og="Plain"))
    add(engine, store, 3, "Home | Mystery", page())
    add(engine, None, 4, "About - Gone", page(og="Gone"))
    result = CliRunner().invoke(cli.app, ["entity-names", "--scope", str(SCOPE)])
    assert result.exit_code == 0, result.output
    assert "entity 1 renamed schema.org snapshot 1" in result.output
    assert f"entity 3 flagged {FLAG_NO_STRUCTURED_NAME}" in result.output
    assert result.output.strip().endswith(
        "dry run: entities 4 title_form 3 renamed 1 flagged 2 missing_raw 1"
    )
    assert "Acme" not in result.output  # ids only, no names
    assert names(engine)[1] == "Widgets | Acme Tools"
    with Session(engine) as session:
        assert session.scalars(select(EntityNameOrigin)).first() is None


def test_cli_apply_renames_and_records_origin(env) -> None:
    engine, store = env
    add(engine, store, 1, "Widgets | Acme Tools", page(ld=ORG))
    add(engine, store, 3, "Home | Mystery", page())
    result = CliRunner().invoke(cli.app, ["entity-names", "--scope", str(SCOPE), "--apply"])
    assert result.exit_code == 0, result.output
    assert names(engine) == {1: "Acme Tools Ltd", 3: "Home | Mystery"}
    with Session(engine) as session:
        rows = session.scalars(select(EntityNameOrigin).order_by(EntityNameOrigin.entity_id))
        got = [(r.entity_id, r.old_name, r.new_name, r.origin, r.snapshot_id) for r in rows]
    assert got == [
        (1, "Widgets | Acme Tools", "Acme Tools Ltd", ORIGIN_SCHEMA_ORG, 1),
        (3, "Home | Mystery", None, FLAG_NO_STRUCTURED_NAME, None),
    ]
