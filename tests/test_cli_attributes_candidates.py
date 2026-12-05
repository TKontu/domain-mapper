"""Tests for ``landscape attributes-candidates`` (AT-13); SQLite temp dir, read-only, no LLM."""

from __future__ import annotations

import os
import re
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core.chunk_store import store_chunks
from core.chunking import Chunk
from core.entity_store import Entity
from core.runs import Run, create_all
from core.snapshot_store import SnapshotRow

EXAMPLE_SCOPE = str(Path(__file__).resolve().parent.parent / "scopes" / "_example")
LINE = re.compile(r"^entity (\d+) score (\d+\.\d{4}) chunk (\d+)$")


@pytest.fixture
def engine(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith("DM_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    url = f"sqlite:///{tmp_path}/dm.sqlite"
    monkeypatch.setenv("DM_DATABASE_URL", url)
    engine = sa.create_engine(url)
    create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def seed(engine, name: str, texts: list[str], status: str = "in_scope") -> int:
    with Session(engine) as session, session.begin():
        entity = Entity(
            scope_id="example", name=name, primary_domain=f"{name}.example", status=status
        )
        session.add(entity)
        session.flush()
        entity_id = entity.id
        snap = SnapshotRow(
            entity_id=entity_id,
            url=f"https://{name}.example/",
            final_url=f"https://{name}.example/",
            content_type="text/html",
            sha256="0" * 64,
            fetched_at=datetime.now(UTC),
            source_kind="web",
        )
        session.add(snap)
        session.flush()
        snap_id = snap.id
    chunks = [
        Chunk(seq=i, text=t, page=None, heading_path=("S",), char_start=0, char_end=len(t))
        for i, t in enumerate(texts)
    ]
    store_chunks(engine, snap_id, chunks)
    return entity_id


def invoke(*args: str):
    return CliRunner().invoke(cli.app, ["attributes-candidates", "--scope", EXAMPLE_SCOPE, *args])


def parse(output: str) -> list[tuple[int, float, int]]:
    rows = []
    for line in output.splitlines():
        m = LINE.match(line)
        if m:
            rows.append((int(m.group(1)), float(m.group(2)), int(m.group(3))))
    return rows


def test_enum_match_ranks_above_non_match_and_omits_no_match(engine):
    strong = seed(engine, "a", ["Our pricing model is per_word for every language pair."])
    weak = seed(engine, "b", ["We publish a model of our services and pricing."])
    none = seed(engine, "c", ["Completely unrelated text about gardens."])
    seed(engine, "d", ["Pricing model per_word per_page per_hour."], status="out_of_scope")
    result = invoke("--attribute", "pricing_model")
    assert result.exit_code == 0, result.output
    rows = parse(result.output)
    ids = [r[0] for r in rows]
    assert ids == [strong, weak]
    assert none not in ids
    assert rows[0][1] > rows[1][1]
    assert result.output.strip().splitlines()[-1] == "entities 2"
    with Session(engine) as session:
        assert session.query(Run).count() == 0


def test_limit_caps_output_default_20(engine):
    for i in range(22):
        seed(engine, f"e{i}", ["Our headcount is 10 staff."])
    result = invoke("--attribute", "headcount")
    assert result.exit_code == 0, result.output
    rows = parse(result.output)
    assert len(rows) == 20
    ids = [r[0] for r in rows]
    assert ids == sorted(ids)  # equal scores tie by ascending entity id
    assert result.output.strip().splitlines()[-1] == "entities 20"
    result = invoke("--attribute", "headcount", "--limit", "3")
    assert len(parse(result.output)) == 3


def test_streams_keyset_pages_with_bounded_heap(engine, monkeypatch):
    for i in range(5):
        seed(engine, f"e{i}", ["Our headcount is 10 staff."])
    monkeypatch.setattr(cli, "ATTRIBUTE_EXTRACT_PAGE", 2)
    calls = []
    real = cli.iter_entities

    def spy(*args, **kwargs):
        calls.append(kwargs)
        return real(*args, **kwargs)

    with (
        mock.patch.object(cli, "iter_entities", spy),
        mock.patch.object(cli.heapq, "heappush", wraps=cli.heapq.heappush),
    ):
        result = invoke("--attribute", "headcount", "--limit", "2")
    assert result.exit_code == 0, result.output
    assert calls and calls[0]["batch"] == 2 and calls[0]["status"] == "in_scope"
    assert len(parse(result.output)) == 2


@pytest.mark.parametrize(
    "args",
    [
        ["--attribute", "nope"],
        ["--attribute", "headcount", "--limit", "0"],
        ["--attribute", "headcount", "--k", "0"],
    ],
)
def test_bad_input_exits_2(engine, args):
    assert invoke(*args).exit_code == 2


def test_undecided_entities_are_counted_on_stderr_only(engine):  # SC-05
    text = ["Our headcount is 10 staff."]
    seed(engine, "a", text)
    seed(engine, "b", text, status="out_of_scope")
    with Session(engine) as session, session.begin():
        session.add(
            Entity(scope_id="other", name="z", primary_domain="z.example", status="borderline")
        )
    before = invoke("--attribute", "headcount")
    assert before.exit_code == 0, before.output
    assert before.stderr == ""  # only decided entities in this scope
    for name, status in [
        ("c", "unscreened"),
        ("d", "new_status"),
        ("e", "borderline"),
        ("f", "borderline"),
    ]:
        seed(engine, name, text, status=status)
    after = invoke("--attribute", "headcount")
    assert after.stderr == (
        "skipped 4 undecided entities (borderline: 2, new_status: 1, unscreened: 1); "
        "screen them again or use attributes-extract --entity\n"
    )
    # BM25 scores depend on the corpus size, so compare the listed entities, not the scores.
    assert [r[0] for r in parse(after.stdout)] == [r[0] for r in parse(before.stdout)]
    assert after.stdout.splitlines()[-1] == before.stdout.splitlines()[-1] == "entities 1"
    assert len(after.stdout.splitlines()) == len(before.stdout.splitlines())
    assert after.exit_code == before.exit_code
