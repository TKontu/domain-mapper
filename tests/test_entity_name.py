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
    NameResolution,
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


# --- CORE-777C: upfront input validation -------------------------------------------------------


def _broken_session() -> Session:
    """A session on an engine that cannot connect: any DB use raises OperationalError."""
    return Session(create_engine("sqlite:////nonexistent-dir/none.db"))


@pytest.mark.parametrize("bad", [None, 1, b"x", ["a"]])
def test_is_title_form_rejects_non_str(bad: Any) -> None:
    with pytest.raises(ValueError, match="str"):
        is_title_form(bad)


@pytest.mark.parametrize("bad", [None, "x", bytearray(b"x"), 1, ["a"]])
def test_page_names_rejects_non_bytes(bad: Any) -> None:
    with pytest.raises(ValueError, match="bytes"):
        page_names(bad)


def test_page_names_accepts_empty_bytes() -> None:
    assert page_names(b"") == page_names(b"<html></html>")


@pytest.mark.parametrize("bad", [None, 5, "abc", b"abc", bytearray(b"a")])
def test_resolve_name_rejects_non_iterable_pages(bad: Any) -> None:
    with pytest.raises(ValueError, match="pages"):
        resolve_name(bad)


@pytest.mark.parametrize(
    "bad_pair",
    [
        None,
        (1,),
        (1, b"x", 2),
        [1, b"x"],
        (True, b"x"),
        (0, b"x"),
        (-1, b"x"),
        (1.0, b"x"),
        (float("nan"), b"x"),
        (float("inf"), b"x"),
        ("1", b"x"),
        (1, "x"),
        (1, None),
        (1, bytearray(b"x")),
    ],
)
def test_resolve_name_rejects_bad_pairs(bad_pair: Any) -> None:
    with pytest.raises(ValueError):
        resolve_name([bad_pair])


def test_resolve_name_rejects_bad_pair_after_valid_one() -> None:
    with pytest.raises(ValueError, match="snapshot_id"):
        resolve_name([(1, page(og="Acme")), (False, b"x")])


def test_resolve_name_accepts_generator() -> None:
    r = resolve_name((i, page(og="Acme")) for i in (3,))
    assert (r.name, r.snapshot_id) == ("Acme", 3)


def _res() -> Any:
    return resolve_name([(1, page(og="Acme"))])


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"entity_id": True}, "entity_id"),
        ({"entity_id": 0}, "entity_id"),
        ({"entity_id": -3}, "entity_id"),
        ({"entity_id": 1.5}, "entity_id"),
        ({"entity_id": float("nan")}, "entity_id"),
        ({"entity_id": "1"}, "entity_id"),
        ({"old_name": ""}, "old_name"),
        ({"old_name": "   "}, "old_name"),
        ({"old_name": None}, "old_name"),
        ({"old_name": b"x"}, "old_name"),
        ({"resolution": None}, "resolution"),
        ({"resolution": ("Acme", "schema.org", 1)}, "resolution"),
        ({"run_id": True}, "run_id"),
        ({"run_id": 0}, "run_id"),
        ({"run_id": "2"}, "run_id"),
        ({"run_id": float("inf")}, "run_id"),
    ],
)
def test_record_name_origin_rejects_bad_args_before_db(kwargs: dict[str, Any], match: str) -> None:
    args: dict[str, Any] = {
        "entity_id": 1,
        "old_name": "Widgets | Acme",
        "resolution": _res(),
        "run_id": 2,
    }
    args.update(kwargs)
    args["session"] = _broken_session()
    with pytest.raises(ValueError, match=match):
        cli_record(**args)


def cli_record(**args: Any) -> None:
    from core.entity_name import record_name_origin

    record_name_origin(**args)


@pytest.mark.parametrize(
    "resolution",
    [
        NameResolution("", "schema.org", 1),
        NameResolution("a\nb", "schema.org", 1),
        NameResolution("Acme", "", 1),
        NameResolution("Acme", "x\ny", 1),
        NameResolution("Acme", "schema.org", 0),
        NameResolution("Acme", "schema.org", True),
        NameResolution(5, "schema.org", 1),  # type: ignore[arg-type]
    ],
)
def test_record_name_origin_rejects_bad_resolution_fields(resolution: NameResolution) -> None:
    with pytest.raises(ValueError):
        cli_record(
            session=_broken_session(),
            entity_id=1,
            old_name="W | A",
            resolution=resolution,
            run_id=None,
        )


@pytest.mark.parametrize("bad", [None, object(), "session"])
def test_record_name_origin_rejects_non_session(bad: Any) -> None:
    with pytest.raises(ValueError, match="session"):
        cli_record(session=bad, entity_id=1, old_name="W | A", resolution=_res(), run_id=None)


def test_record_name_origin_valid_input_adds_row() -> None:
    engine = create_engine("sqlite://")
    create_all(engine)
    with Session(engine) as session, session.begin():
        cli_record(session=session, entity_id=1, old_name="W | A", resolution=_res(), run_id=None)
    with Session(engine) as session:
        row = session.scalars(select(EntityNameOrigin)).one()
        assert (row.entity_id, row.new_name, row.run_id) == (1, "Acme", None)


@pytest.mark.parametrize("stored", ["Widgets |\nAcme", "Widgets\r\n| Acme"])
def test_record_name_origin_keeps_a_stored_name_with_a_line_break(stored: str) -> None:
    """Candidate names are stored unchecked, so a line break in one must not stop the batch."""
    assert is_title_form(stored)
    engine = create_engine("sqlite://")
    create_all(engine)
    with Session(engine) as session, session.begin():
        cli_record(session=session, entity_id=1, old_name=stored, resolution=_res(), run_id=None)
    with Session(engine) as session:
        assert session.scalars(select(EntityNameOrigin)).one().old_name == stored
