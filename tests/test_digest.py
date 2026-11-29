"""Tests for the CV-01 site digest builder and ``landscape digest``; synthetic SQLite."""

from __future__ import annotations

import hashlib
import os
from datetime import UTC, datetime, timedelta

import pytest
from core.digest import build_digest, iter_digests
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from typer.testing import CliRunner

import core.snapshot_store  # noqa: F401  (registers the snapshot table)
from adapters.fetcher import FetchResult
from app import cli
from core.assess import ChunkLabel, chunk_header
from core.chunk_store import ChunkRow
from core.runs import create_all
from core.snapshot_store import record_snapshot

T0 = datetime(2026, 11, 1, tzinfo=UTC)


@pytest.fixture
def engine(tmp_path, monkeypatch) -> Engine:
    for key in list(os.environ):
        if key.startswith("DM_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    url = f"sqlite:///{tmp_path}/dm.sqlite"
    monkeypatch.setenv("DM_DATABASE_URL", url)
    eng = create_engine(url)
    create_all(eng)
    try:
        yield eng
    finally:
        eng.dispose()


def page(
    engine: Engine,
    url: str,
    texts: list[str],
    *,
    entity: int = 1,
    ctype: str = "text/html",
    at: datetime = T0,
    heading: list[str] | None = None,
) -> list[int]:
    result = FetchResult(
        final_url=url,
        status=200,
        content_type=ctype,
        body_bytes=(url + str(at)).encode(),
        headers={},
        fetched_at=at,
    )
    sid = record_snapshot(engine, entity_id=entity, url=url, result=result, source_kind="crawl")
    ids: dict[int, int] = {}
    with Session(engine) as session, session.begin():
        # insert in reverse seq so ordering by seq is exercised
        for seq in reversed(range(len(texts))):
            row = ChunkRow(
                snapshot_id=sid,
                seq=seq,
                text=texts[seq],
                lang=None,
                page=None,
                heading_path=heading or [],
                char_start=0,
                char_end=len(texts[seq]),
            )
            session.add(row)
            session.flush()
            ids[seq] = row.id
    return [ids[s] for s in range(len(texts))]


def site(engine: Engine) -> None:
    page(engine, "https://e.com/a/b/deep", ["deep"])
    page(engine, "https://e.com/doc.pdf", ["pdf"])
    page(engine, "https://e.com/report", ["rep"], ctype="application/pdf")
    page(engine, "https://e.com/z", ["z0", "z1"])
    page(engine, "https://e.com/", ["home"])
    page(engine, "https://e.com/b", ["b"])


def test_order_headers_and_latest_snapshot(engine):
    site(engine)
    page(engine, "https://e.com/b", ["b-old"], at=T0 - timedelta(days=1))
    d = build_digest(engine, 1)
    lines = [ln for ln in d.text.splitlines() if ln.startswith("[page")]
    assert [ln.split(" ", 2)[2] for ln in lines] == [
        "https://e.com/",
        "https://e.com/b",
        "https://e.com/z",
        "https://e.com/a/b/deep",
        "https://e.com/doc.pdf",
        "https://e.com/report",
    ]
    assert [ln.split(" ", 2)[1].rstrip("]") for ln in lines] == ["1", "2", "3", "4", "5", "6"]
    assert "b-old" not in d.text
    assert d.text.index("z0") < d.text.index("z1")
    assert d.pages_included == 6 and d.pages_omitted == 0
    assert d.chars == len(d.text)
    assert d.sha256 == hashlib.sha256(d.text.encode()).hexdigest()


def test_chunk_header_reused(engine):
    (cid,) = page(engine, "https://e.com/", ["home"], heading=["H1", "H2"])
    d = build_digest(engine, 1)
    hdr = chunk_header(cid, {cid: ChunkLabel(("H1", "H2"), "https://e.com/")})
    assert d.text.startswith("[page 1] https://e.com/\n" + hdr + "home")


def test_hash_deterministic(engine):
    site(engine)
    assert build_digest(engine, 1) == build_digest(engine, 1)


def test_cap_drops_whole_trailing_pages(engine):
    site(engine)
    full = build_digest(engine, 1)
    cap = full.text.index("[page 4]")
    d = build_digest(engine, 1, cap=cap)
    assert d.pages_included == 3 and d.pages_omitted == 3
    assert d.chars <= cap and "z1" in d.text and "deep" not in d.text
    assert full.text.startswith(d.text)
    assert build_digest(engine, 1, cap=5).pages_included == 0


def test_iter_digests_batches_entities(engine):
    page(engine, "https://a.com/", ["a"], entity=3)
    page(engine, "https://b.com/", ["b"], entity=1)
    page(engine, "https://c.com/", ["c"], entity=2)
    got = [d.entity_id for d in iter_digests(engine, batch_size=2)]
    assert got == [1, 2, 3]


def invoke(*args: str):
    return CliRunner().invoke(cli.app, list(args))


def test_cli_entity(engine):
    site(engine)
    d = build_digest(engine, 1)
    r = invoke("digest", "--entity", "1")
    assert r.exit_code == 0, r.output
    assert r.stdout.splitlines() == [
        f"entity 1 pages 6 omitted 0 chars {d.chars} sha256 {d.sha256}"
    ]
    t = invoke("digest", "--entity", "1", "--text")
    assert t.stdout.endswith(d.text + "\n")
    c = invoke("digest", "--entity", "1", "--cap", "10")
    assert "pages 0 omitted 6 chars 0" in c.stdout


def test_cli_all_stats(engine):
    page(engine, "https://a.com/", ["aaaa"], entity=1)
    page(engine, "https://b.com/", ["b"], entity=2)
    page(engine, "https://c.com/", ["c"], entity=3)
    ds = list(iter_digests(engine))
    r = invoke("digest", "--all", "--stats")
    assert r.exit_code == 0, r.output
    chars = sorted(d.chars for d in ds)
    assert r.stdout.splitlines() == [
        *(f"entity {d.entity_id} pages 1 omitted 0 chars {d.chars}" for d in ds),
        f"entities 3 median_chars {chars[1]} max_chars {chars[2]}",
    ]


def test_cli_requires_one_mode(engine):
    assert invoke("digest").exit_code == 2
    assert invoke("digest", "--all").exit_code == 2
    assert invoke("digest", "--all", "--stats", "--entity", "1").exit_code == 2
