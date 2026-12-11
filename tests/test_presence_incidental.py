"""UK01-INCID-663: incidental-context matches do not count in presence extraction; SQLite."""

from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core.chunk_store import ChunkRow
from core.entity_store import Entity
from core.presence_extract import INCIDENTAL_MARKERS, compile_terms, extract_presence
from core.runs import create_all
from core.scope_pack import load_scope_pack
from core.snapshot_store import SnapshotRow

SCOPE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
TERMS = compile_terms({"GB": ["United Kingdom", "UK"]})


def _engine(tmp_path, monkeypatch, texts: list[str]) -> Engine:
    for key in list(os.environ):
        if key.startswith("DM_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    url = f"sqlite:///{tmp_path}/dm.sqlite"
    monkeypatch.setenv("DM_DATABASE_URL", url)
    engine = create_engine(url)
    create_all(engine)
    scope_id = load_scope_pack(SCOPE).scope.id
    with Session(engine) as session, session.begin():
        session.add(Entity(id=1, scope_id=scope_id, name="E1", primary_domain="e1.example",
                           status="unscreened"))  # fmt: skip
        session.add(SnapshotRow(id=10, entity_id=1, url="https://x.example/",
                                final_url="https://x.example/", content_type="text/html",
                                sha256="0" * 64, fetched_at=datetime.now(UTC),
                                source_kind="crawl"))  # fmt: skip
        for i, text in enumerate(texts):
            session.add(ChunkRow(id=100 + i, snapshot_id=10, seq=i, text=text, lang="en",
                                 page=None, heading_path=[], char_start=0,
                                 char_end=len(text)))  # fmt: skip
    return engine


def _found(engine, **kw) -> list[tuple[str, int]]:
    with Session(engine) as session:
        return [(m.country, m.chunk_id) for m in extract_presence(session, TERMS, [1], **kw)]


PRIVACY = "Personal data may be transferred to the United Kingdom under an adequacy decision."
SHIPPING = "Send samples to our shipping address: Unit 4, Leeds, UK."
CERT = "Our products are listed under the UK certification scheme."


@pytest.mark.parametrize("text", [PRIVACY, SHIPPING, CERT])
def test_incidental_sentence_does_not_match(tmp_path, monkeypatch, text):
    assert _found(_engine(tmp_path, monkeypatch, [text])) == []


def test_plain_office_mention_matches(tmp_path, monkeypatch):
    engine = _engine(tmp_path, monkeypatch, ["We have offices in the United Kingdom."])
    assert _found(engine) == [("GB", 100)]


def test_marker_in_other_sentence_does_not_block(tmp_path, monkeypatch):
    engine = _engine(tmp_path, monkeypatch, ["Read our privacy notice. Offices in the UK."])
    assert _found(engine) == [("GB", 100)]


def test_later_plain_chunk_is_cited(tmp_path, monkeypatch):
    engine = _engine(tmp_path, monkeypatch, [PRIVACY, "Our plant in the United Kingdom."])
    assert _found(engine) == [("GB", 101)]


def test_opt_out_restores_old_behaviour(tmp_path, monkeypatch):
    engine = _engine(tmp_path, monkeypatch, [PRIVACY, "Our plant in the United Kingdom."])
    assert _found(engine, skip_incidental=False) == [("GB", 100)]


def test_stats_count_skipped_matches(tmp_path, monkeypatch):
    engine = _engine(tmp_path, monkeypatch, [PRIVACY, SHIPPING])
    stats: dict[str, int] = {}
    with Session(engine) as session:
        assert extract_presence(session, TERMS, [1], stats=stats) == []
    assert stats["incidental_skipped"] == 2


def test_markers_constant_is_tuple():
    assert isinstance(INCIDENTAL_MARKERS, tuple) and "privacy" in INCIDENTAL_MARKERS


@pytest.mark.parametrize("dry_run", [False, True])
def test_cli_line_shows_incidental_skipped(tmp_path, monkeypatch, dry_run):
    _engine(tmp_path, monkeypatch, [PRIVACY, "Our plant in the United Kingdom."])
    args = ["presence-extract", "--scope", str(SCOPE), "--type", "site",
            "--term", "GB:United Kingdom"] + (["--dry-run"] if dry_run else [])  # fmt: skip
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert "entity 1 country GB chunk 101" in result.output
    assert "extracted 1 incidental_skipped 1" in result.output.splitlines()
