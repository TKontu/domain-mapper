"""Tests for single-page ingest (IN-01). Offline, in-memory SQLite, neutral fixtures."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from adapters.blob_store import BlobStoreError, FilesystemBlobStore, InMemoryBlobStore
from adapters.fetcher import FetchError, FetchResult, InMemoryFetcher
from adapters.html_parser import HtmlParser
from adapters.parser import ParseError
from core.chunk_store import ChunkRow
from core.digest import build_digest
from core.ingest import IngestResult, NonSuccessStatusError, ingest_page
from core.keyword_search import search_chunks
from core.runs import create_all
from core.snapshot_store import SnapshotRow

URL = "https://example.test/page"
FINAL = "https://example.test/page/"
HTML = (
    b"<html><head><title>Example</title></head><body>"
    b"<h1>Guide</h1><p>Intro text about widgets.</p>"
    b"<h2>Setup</h2><p>Install the widget carefully.</p>"
    b"</body></html>"
)


def memory_engine() -> Engine:
    engine = create_engine(
        "sqlite+pysqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    create_all(engine)
    return engine


def fetcher(
    body: bytes = HTML, content_type: str = "text/html; charset=utf-8", *, status: int = 200
) -> InMemoryFetcher:
    result = FetchResult(final_url=FINAL, status=status, content_type=content_type, body_bytes=body)
    return InMemoryFetcher({FINAL: result}, redirects={URL: FINAL})


def snapshots(engine: Engine) -> list[SnapshotRow]:
    with Session(engine) as s:
        return list(s.scalars(sa.select(SnapshotRow).order_by(SnapshotRow.id)))


def chunks(engine: Engine) -> list[ChunkRow]:
    with Session(engine) as s:
        return list(s.scalars(sa.select(ChunkRow).order_by(ChunkRow.snapshot_id, ChunkRow.seq)))


def test_happy_path_writes_snapshot_and_heading_chunks() -> None:
    engine = memory_engine()
    f = fetcher()
    result = ingest_page(
        engine, fetcher=f, parser=HtmlParser(), url=URL, entity_id=7, source_kind="web"
    )
    assert isinstance(result, IngestResult)
    assert result.final_url == FINAL
    assert f.calls == [(URL, False)]
    [snap] = snapshots(engine)
    assert snap.id == result.snapshot_id
    assert snap.url == URL and snap.final_url == FINAL and snap.entity_id == 7
    assert snap.sha256 == hashlib.sha256(HTML).hexdigest()
    rows = chunks(engine)
    assert len(rows) == result.chunks_written > 0
    assert all(r.snapshot_id == snap.id for r in rows)
    paths = [tuple(r.heading_path) for r in rows]
    assert ("Guide",) in paths or ("Guide", "Setup") in paths
    assert all(p and p[0] == "Guide" for p in paths)
    # EQ-02: both sections are short, so they merge into one chunk under the
    # shared heading prefix and the intervening heading line is part of the text.
    setup = [r for r in rows if "Install" in r.text]
    assert setup and tuple(setup[0].heading_path) == ("Guide",)
    assert "Setup" in setup[0].text and "Intro" in setup[0].text


def test_render_js_is_passed_to_fetcher() -> None:
    f = fetcher()
    ingest_page(
        memory_engine(),
        fetcher=f,
        parser=HtmlParser(),
        url=URL,
        entity_id=None,
        source_kind="web",
        render_js=True,
    )
    assert f.calls == [(URL, True)]


def test_run_id_is_stored_on_the_snapshot() -> None:
    engine = memory_engine()
    ingest_page(
        engine,
        fetcher=fetcher(),
        parser=HtmlParser(),
        url=URL,
        entity_id=None,
        source_kind="web",
        run_id=17,
    )
    [snap] = snapshots(engine)
    assert snap.run_id == 17


def test_run_id_defaults_to_none_on_the_snapshot() -> None:
    engine = memory_engine()
    ingest_page(
        engine, fetcher=fetcher(), parser=HtmlParser(), url=URL, entity_id=None, source_kind="web"
    )
    [snap] = snapshots(engine)
    assert snap.run_id is None


def test_fetch_error_writes_no_snapshot() -> None:
    engine = memory_engine()
    f = InMemoryFetcher({})
    with pytest.raises(FetchError):
        ingest_page(
            engine, fetcher=f, parser=HtmlParser(), url=URL, entity_id=None, source_kind="web"
        )
    assert snapshots(engine) == []
    assert chunks(engine) == []


@pytest.mark.parametrize("status", [199, 300, 302, 404, 500])
def test_non_2xx_status_writes_and_puts_nothing(status: int) -> None:
    """CR-07: a non-2xx fetch is a skip, not an observation."""
    engine = memory_engine()
    store = CountingStore()
    f = fetcher(status=status)
    with pytest.raises(NonSuccessStatusError) as raised:
        ingest_page(
            engine,
            fetcher=f,
            parser=HtmlParser(),
            url=URL,
            entity_id=None,
            source_kind="web",
            blob_store=store,
        )
    assert raised.value.status == status
    assert f.calls == [(URL, False)]
    assert snapshots(engine) == []
    assert chunks(engine) == []
    assert store.puts == 0


@pytest.mark.parametrize("status", [200, 204, 299])
def test_2xx_status_is_ingested_as_before(status: int) -> None:
    engine = memory_engine()
    result = ingest_page(
        engine,
        fetcher=fetcher(status=status),
        parser=HtmlParser(),
        url=URL,
        entity_id=None,
        source_kind="web",
    )
    assert len(snapshots(engine)) == 1
    assert result.chunks_written > 0


def test_parse_error_keeps_snapshot_and_writes_no_chunks() -> None:
    engine = memory_engine()
    with pytest.raises(ParseError):
        ingest_page(
            engine,
            fetcher=fetcher(b"\x00\x01", "application/octet-stream"),
            parser=HtmlParser(),
            url=URL,
            entity_id=None,
            source_kind="web",
        )
    assert len(snapshots(engine)) == 1
    assert chunks(engine) == []
    assert snapshots(engine)[0].parsed_chunks is None  # rejected: unknown, not empty


def test_empty_refetch_keeps_older_text_in_search_and_digest() -> None:
    """CR-346 end to end: ingest text, then a script-only body of the same page."""
    engine = memory_engine()
    url = "https://example.com/"
    kw = dict(parser=HtmlParser(), url=url, entity_id=1, source_kind="web")
    day1, day2 = datetime(2026, 1, 1, tzinfo=UTC), datetime(2026, 1, 2, tzinfo=UTC)

    def at(body: bytes, when: datetime) -> InMemoryFetcher:
        result = FetchResult(
            final_url=url,
            status=200,
            content_type="text/html",
            body_bytes=body,
            headers={},
            fetched_at=when,
        )
        return InMemoryFetcher({url: result})

    text = b"<html><body><h1>Widgets</h1><p>We repair widgets.</p></body></html>"
    script = b"<html><body><script>render()</script></body></html>"
    old = ingest_page(engine, fetcher=at(text, day1), **kw)  # type: ignore[arg-type]
    new = ingest_page(engine, fetcher=at(script, day2), **kw)  # type: ignore[arg-type]
    assert new.chunks_written == 0
    assert {h.snapshot_id for h in search_chunks(engine, "widgets", entity_id=1)} == {
        old.snapshot_id
    }
    digest = build_digest(engine, 1)
    assert "We repair widgets." in digest.text
    assert digest.pages_included == 1
    assert [s.parsed_chunks for s in snapshots(engine)] == [old.chunks_written, 0]


def test_reingest_creates_new_snapshot() -> None:
    engine = memory_engine()
    kw = dict(parser=HtmlParser(), url=URL, entity_id=None, source_kind="web")
    a = ingest_page(engine, fetcher=fetcher(), **kw)  # type: ignore[arg-type]
    b = ingest_page(engine, fetcher=fetcher(), **kw)  # type: ignore[arg-type]
    assert a.snapshot_id != b.snapshot_id
    assert len(snapshots(engine)) == 2
    assert {r.snapshot_id for r in chunks(engine)} == {a.snapshot_id, b.snapshot_id}


def test_chunks_stream_without_materialising(monkeypatch: pytest.MonkeyPatch) -> None:
    import core.ingest as ingest_mod

    seen: dict[str, object] = {}

    def spy_store(engine: Engine, snapshot_id: int, items: object, **_: object) -> int:
        seen["type"] = type(items)
        assert isinstance(items, Iterator)
        return sum(1 for _ in items)

    monkeypatch.setattr(ingest_mod, "store_chunks", spy_store)
    result = ingest_page(
        memory_engine(),
        fetcher=fetcher(),
        parser=HtmlParser(),
        url=URL,
        entity_id=None,
        source_kind="web",
    )
    assert seen["type"] is not list
    assert result.chunks_written > 0


# --- RS-02: raw blob store wiring -------------------------------------------


class RaisingStore(InMemoryBlobStore):
    def put(self, data: bytes) -> str:
        raise BlobStoreError("disk full")


class WrongDigestStore(InMemoryBlobStore):
    def put(self, data: bytes) -> str:
        super().put(data)
        return "0" * 64


class CountingStore(InMemoryBlobStore):
    def __init__(self) -> None:
        super().__init__()
        self.puts = 0

    def put(self, data: bytes) -> str:
        self.puts += 1
        return super().put(data)


@pytest.mark.parametrize("kind", ["memory", "filesystem"])
def test_blob_stored_and_retrievable_by_snapshot_sha(kind: str, tmp_path: Path) -> None:
    engine = memory_engine()
    store = InMemoryBlobStore() if kind == "memory" else FilesystemBlobStore(tmp_path)
    result = ingest_page(
        engine,
        fetcher=fetcher(),
        parser=HtmlParser(),
        url=URL,
        entity_id=None,
        source_kind="web",
        blob_store=store,
    )
    [snap] = snapshots(engine)
    assert result.raw_digest == snap.sha256 == hashlib.sha256(HTML).hexdigest()
    assert store.get(snap.sha256) == HTML


def test_no_store_leaves_raw_digest_none() -> None:
    result = ingest_page(
        memory_engine(),
        fetcher=fetcher(),
        parser=HtmlParser(),
        url=URL,
        entity_id=None,
        source_kind="web",
    )
    assert result.raw_digest is None


def test_store_put_error_writes_no_snapshot() -> None:
    engine = memory_engine()
    with pytest.raises(BlobStoreError):
        ingest_page(
            engine,
            fetcher=fetcher(),
            parser=HtmlParser(),
            url=URL,
            entity_id=None,
            source_kind="web",
            blob_store=RaisingStore(),
        )
    assert snapshots(engine) == []
    assert chunks(engine) == []


def test_store_wrong_digest_raises_and_writes_no_snapshot() -> None:
    engine = memory_engine()
    with pytest.raises(BlobStoreError):
        ingest_page(
            engine,
            fetcher=fetcher(),
            parser=HtmlParser(),
            url=URL,
            entity_id=None,
            source_kind="web",
            blob_store=WrongDigestStore(),
        )
    assert snapshots(engine) == []
    assert chunks(engine) == []


def test_fetch_error_puts_nothing() -> None:
    store = CountingStore()
    with pytest.raises(FetchError):
        ingest_page(
            memory_engine(),
            fetcher=InMemoryFetcher({}),
            parser=HtmlParser(),
            url=URL,
            entity_id=None,
            source_kind="web",
            blob_store=store,
        )
    assert store.puts == 0
