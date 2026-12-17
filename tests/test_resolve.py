"""Tests for ``core.resolve`` (RV-01); SQLite in-memory only, no network."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.candidate_store import Candidate
from core.resolve import DomainGroup, apply_resolution, group_candidates, normalize_domain
from core.runs import create_all

FOUND_AT = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)


@pytest.fixture
def engine() -> sa.Engine:
    eng = sa.create_engine("sqlite://")
    create_all(eng)
    return eng


def _seed(engine: sa.Engine, rows: Iterable[tuple[str, str, int | None]] = ()) -> list[Candidate]:
    """Insert ``(name, url, resolved_entity_id)`` rows in order; return them."""
    with Session(engine) as session, session.begin():
        for name, url, resolved in rows:
            session.add(
                Candidate(
                    name=name,
                    url=url,
                    channel="search",
                    query=None,
                    found_at=FOUND_AT,
                    resolved_entity_id=resolved,
                )
            )
    return list_rows(engine)


def list_rows(engine: sa.Engine) -> list[Candidate]:
    with Session(engine) as session:
        return list(session.scalars(sa.select(Candidate).order_by(Candidate.id)))


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("HTTPS://WWW.Example.COM:8443/a?b", "example.com"),
        ("http://example.com.", "example.com"),
        ("http://www.example.com", "example.com"),
        ("  https://example.com/path  ", "example.com"),
        ("http://user:secret@Example.com:8080/path?q=1#frag", "example.com"),
        ("https://münchen.example/kontakt", "xn--mnchen-3ya.example"),
        ("http://[::1]/", "::1"),
        ("http://127.0.0.1:8000/x", "127.0.0.1"),
        ("ftp://example.com/file", None),
        ("ftp://x", None),
        ("mailto:someone@example.com", None),
        ("", None),
        ("   ", None),
        ("not a url", None),
        ("http://", None),
        ("http://exa mple.com/", None),
        ("http://exa%6dple.com/", None),
        ("http://a..b/", None),
        # RV-03: invalid ports and a bare ``www`` host are unnormalisable.
        ("http://example.com:99999/", None),
        ("http://example.com:abc/", None),
        ("https://www./", None),
        ("http://WWW/", None),
        ("https://www.example.com:8443/a", "example.com"),
        ("http://example.com:0/", "example.com"),
        # Reject carriage-return, newline, and horizontal-tab characters before urlsplit.
        ("https://exam\nple.com/", None),
        ("https://exam\rple.com/", None),
        ("https://exam\tple.com/", None),
        ("https://example.com/path\n", None),
        ("\thttps://example.com/", None),
        ("https://example.com/\r\n", None),
    ],
)
def test_normalize_domain(url: str, expected: str | None) -> None:
    assert normalize_domain(url) == expected


@pytest.mark.parametrize("bad_url", [None, 123, b"https://example.com/", ["https://example.com/"]])
def test_normalize_domain_rejects_non_str(bad_url: object) -> None:
    assert normalize_domain(bad_url) is None  # type: ignore[arg-type]


def test_groups_sorted_by_count_then_domain(engine: sa.Engine) -> None:
    _seed(
        engine,
        [
            ("A first", "https://a.example.com/1", None),
            ("B", "https://b.example.com/", None),
            ("A second", "https://www.a.example.com/2", None),
            ("C", "https://C.EXAMPLE.COM:443/", None),
        ],
    )
    summary = group_candidates(engine)
    assert summary.groups == (
        DomainGroup(domain="a.example.com", name="A first", count=2),
        DomainGroup(domain="b.example.com", name="B", count=1),
        DomainGroup(domain="c.example.com", name="C", count=1),
    )
    assert (summary.candidates, summary.skipped) == (4, 0)


def test_resolved_rows_never_counted(engine: sa.Engine) -> None:
    _seed(
        engine,
        [
            ("kept", "https://a.example.com/", None),
            ("same domain but resolved", "https://www.a.example.com/", 7),
            ("other domain but resolved", "https://z.example.com/", 7),
        ],
    )
    summary = group_candidates(engine)
    # A removed ``resolved_entity_id IS NULL`` filter would show a count of 3 and two domains.
    assert summary.groups == (DomainGroup(domain="a.example.com", name="kept", count=1),)
    assert (summary.candidates, summary.skipped) == (1, 0)


def test_unnormalisable_urls_counted_as_skipped(engine: sa.Engine) -> None:
    _seed(
        engine,
        [
            ("ok", "https://a.example.com/", None),
            ("not a url", "not a url", None),
            ("ftp", "ftp://files.example.com/x", None),
            ("blank url", "", None),
            ("bad port", "http://b.example.com:99999/", None),
            ("skipped but resolved", "not a url either", 3),
        ],
    )
    summary = group_candidates(engine)
    assert summary.groups == (DomainGroup(domain="a.example.com", name="ok", count=1),)
    assert (summary.candidates, summary.skipped) == (1, 4)


def test_empty_table(engine: sa.Engine) -> None:
    summary = group_candidates(engine)
    assert summary.groups == ()
    assert (summary.candidates, summary.skipped) == (0, 0)


@pytest.mark.parametrize("batch", [1, 2, 3])
def test_every_row_seen_across_pages(engine: sa.Engine, batch: int) -> None:
    rows = [(f"N{i}", f"https://d{i}.example.com/", None) for i in range(5)]
    rows += [("dup", "https://d0.example.com/again", None), ("bad", "nope", None)]
    _seed(engine, rows)
    summary = group_candidates(engine, batch=batch)
    assert len(summary.groups) == 5
    assert summary.groups[0] == DomainGroup(domain="d0.example.com", name="N0", count=2)
    assert summary.candidates == 6
    assert summary.skipped == 1


@pytest.mark.parametrize("bad_batch", [0, -1, True, False, 1.5, "10", None])
def test_group_candidates_rejects_invalid_batch(engine: sa.Engine, bad_batch: object) -> None:
    with pytest.raises(ValueError, match="batch"):
        group_candidates(engine, batch=bad_batch)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_batch", [0, -1, True, False, 1.5, "10", None])
def test_apply_resolution_rejects_invalid_batch(engine: sa.Engine, bad_batch: object) -> None:
    with pytest.raises(ValueError, match="batch"):
        apply_resolution(engine, "example", batch=bad_batch)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_scope", ["", "   ", "\t\n", None, 123, b"example"])
def test_apply_resolution_rejects_invalid_scope_id(engine: sa.Engine, bad_scope: object) -> None:
    with pytest.raises(ValueError, match="scope_id"):
        apply_resolution(engine, bad_scope)  # type: ignore[arg-type]


def test_performs_no_insert_update_or_delete(engine: sa.Engine) -> None:
    _seed(
        engine,
        [
            ("a", "https://a.example.com/", None),
            ("b", "https://b.example.com/", 5),
            ("bad", "not a url", None),
        ],
    )
    before = [(r.id, r.name, r.url, r.resolved_entity_id) for r in list_rows(engine)]
    statements: list[str] = []

    def record(conn, cursor, statement, parameters, context, executemany):  # noqa: ANN001
        statements.append(statement)

    sa.event.listen(engine, "before_cursor_execute", record)
    try:
        group_candidates(engine)
    finally:
        sa.event.remove(engine, "before_cursor_execute", record)
    writes = [
        s for s in statements if s.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
    ]
    assert writes == []
    after = [(r.id, r.name, r.url, r.resolved_entity_id) for r in list_rows(engine)]
    assert after == before


def _seed_tagged(
    engine: sa.Engine,
    rows: Iterable[tuple[str, str, str, str | None, str | None, int | None]],
) -> None:
    """Insert ``(name, url, channel, country_hint, segment_hint, resolved_entity_id)`` rows."""
    with Session(engine) as session, session.begin():
        for name, url, channel, country_hint, segment_hint, resolved in rows:
            session.add(
                Candidate(
                    name=name,
                    url=url,
                    channel=channel,
                    country_hint=country_hint,
                    segment_hint=segment_hint,
                    query=None,
                    found_at=FOUND_AT,
                    resolved_entity_id=resolved,
                )
            )


def test_group_candidates_filters_by_channel_country_segment(engine: sa.Engine) -> None:
    _seed_tagged(
        engine,
        [
            ("S-XA-A", "https://a.example.com/", "search", "XA", "agency", None),
            ("S-XA-F", "https://b.example.com/", "search", "XA", "freelancer_network", None),
            ("S-XB-A", "https://c.example.com/", "search", "XB", "agency", None),
            ("L-XA-A", "https://d.example.com/", "llm_recall", "XA", "agency", None),
            ("S-NULL", "https://e.example.com/", "search", None, None, None),
            ("L-BAD", "not a url", "llm_recall", "XA", "agency", None),
            ("S-RESOLVED", "https://f.example.com/", "search", "XA", "agency", 99),
        ],
    )
    by_channel = group_candidates(engine, channel="llm_recall")
    assert by_channel.groups == (DomainGroup(domain="d.example.com", name="L-XA-A", count=1),)
    assert (by_channel.candidates, by_channel.skipped) == (1, 1)

    by_country = group_candidates(engine, country="XB")
    assert by_country.groups == (DomainGroup(domain="c.example.com", name="S-XB-A", count=1),)
    assert (by_country.candidates, by_country.skipped) == (1, 0)

    by_segment = group_candidates(engine, segment="freelancer_network")
    assert by_segment.groups == (DomainGroup(domain="b.example.com", name="S-XA-F", count=1),)
    assert (by_segment.candidates, by_segment.skipped) == (1, 0)

    combined = group_candidates(engine, channel="search", country="XA", segment="agency")
    assert combined.groups == (DomainGroup(domain="a.example.com", name="S-XA-A", count=1),)
    assert (combined.candidates, combined.skipped) == (1, 0)


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"channel": ""}, "channel"),
        ({"channel": "   "}, "channel"),
        ({"channel": 123}, "channel"),
        ({"channel": "search\n"}, "channel"),
        ({"channel": "sea\rrch"}, "channel"),
        ({"country": ""}, "country"),
        ({"country": "  "}, "country"),
        ({"country": b"XA"}, "country"),
        ({"country": "XA\r\n"}, "country"),
        ({"country": "\nXA"}, "country"),
        ({"segment": ""}, "segment"),
        ({"segment": "\t"}, "segment"),
        ({"segment": ["agency"]}, "segment"),
        ({"segment": "agen\ncy"}, "segment"),
        ({"segment": "agency\r"}, "segment"),
    ],
)
def test_group_candidates_rejects_blank_or_non_str_filters(
    engine: sa.Engine, kwargs: dict[str, object], match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        group_candidates(engine, **kwargs)  # type: ignore[arg-type]


class _BrokenEngine:
    """Stub engine that fails loudly if any DB access is attempted."""

    def __getattr__(self, name: str) -> object:
        raise AssertionError(f"engine.{name} must not be accessed before validation")


@pytest.mark.parametrize(
    "bad_scope",
    ["example\n", "example\r", "ex\nample", "ex\rample", "\nexample", "example\r\n"],
)
def test_apply_resolution_rejects_crlf_scope_id_before_engine(bad_scope: str) -> None:
    with pytest.raises(ValueError, match="scope_id"):
        apply_resolution(_BrokenEngine(), bad_scope)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_run_id", [0, -1, -99, True, False, 1.5, "1", b"1", []])
def test_apply_resolution_rejects_invalid_run_id_before_engine(bad_run_id: object) -> None:
    with pytest.raises(ValueError, match="run_id"):
        apply_resolution(_BrokenEngine(), "example", run_id=bad_run_id)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"batch": 0}, "batch"),
        ({"batch": True}, "batch"),
        ({"channel": "search\n"}, "channel"),
        ({"country": "XA\r"}, "country"),
        ({"segment": "ag\r\nency"}, "segment"),
    ],
)
def test_group_candidates_validates_before_touching_engine(
    kwargs: dict[str, object], match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        group_candidates(_BrokenEngine(), **kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("scope_id", "kwargs", "match"),
    [
        ("", {}, "scope_id"),
        ("example\n", {}, "scope_id"),
        ("example", {"batch": 0}, "batch"),
        ("example", {"run_id": 0}, "run_id"),
        ("example", {"run_id": True}, "run_id"),
        ("example", {"channel": "search\r"}, "channel"),
        ("example", {"country": "XA\n"}, "country"),
        ("example", {"segment": "agency\r\n"}, "segment"),
    ],
)
def test_apply_resolution_validates_before_touching_engine(
    scope_id: str, kwargs: dict[str, object], match: str
) -> None:
    with pytest.raises(ValueError, match=match):
        apply_resolution(_BrokenEngine(), scope_id, **kwargs)  # type: ignore[arg-type]
