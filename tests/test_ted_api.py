"""Offline tests for the TED Search API v3 tender-award adapter (TENDER-TED, r578)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from adapters.registers import RegisterError, TenderSource
from adapters.ted_api import API, TRANSIENT_STATUSES, TedSearch, _award, build_query


@pytest.fixture(autouse=True)
def _no_real_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("adapters.ted_api.time.sleep", lambda _s: None)


FIXTURE = Path(__file__).parent / "fixtures" / "ted_v3_search.json"


class FakeTransport:
    def __init__(self, pages: list[bytes], status: int = 200) -> None:
        self.pages = pages
        self.status = status
        self.calls: list[dict[str, object]] = []

    def __call__(self, url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        assert url == API
        self.calls.append(json.loads(body))
        return self.status, self.pages[min(len(self.calls) - 1, len(self.pages) - 1)]


def _page(n: int, start: int = 0) -> bytes:
    notices = [{"publication-number": f"{start + i}-2026"} for i in range(n)]
    return json.dumps({"notices": notices, "totalNoticeCount": 1000}).encode()


def test_query_builder_cpv_keyword_country_since() -> None:
    q = build_query(
        classification_codes=["42000000", "45210000-2"],
        keywords=['steel "beam"\\'],
        country="fi",
        since=date(2026, 1, 2),
    )
    assert "form-type IN (result)" in q
    assert "classification-cpv IN (42000000 45210000)" in q
    assert 'FT ~ ("steel beam")' in q
    assert "winner-country IN (FIN)" in q
    assert "publication-date>=20260102" in q


def test_query_builder_until_adds_upper_date_bound() -> None:
    query = build_query(since=date(2024, 1, 1), until=date(2024, 6, 30))
    assert query.endswith("publication-date>=20240101 AND publication-date<=20240630")
    assert "<=" not in build_query(since=date(2024, 1, 1))


def test_award_notices_passes_until() -> None:
    t = FakeTransport([b'{"notices": []}'])
    TedSearch(transport=t).award_notices(until=date(2025, 2, 3))
    assert "publication-date<=20250203" in str(t.calls[0]["query"])


@pytest.mark.parametrize(
    "kwargs",
    [
        {"classification_codes": ["42) OR (1"]},
        {"country": "F; DROP"},
        {"keywords": ['""']},
    ],
)
def test_query_builder_rejects_bad_input(kwargs: dict[str, object]) -> None:
    with pytest.raises(RegisterError):
        build_query(**kwargs)  # type: ignore[arg-type]


def test_parses_awards_and_tolerates_missing_fields() -> None:
    t = FakeTransport([FIXTURE.read_bytes()])
    awards = TedSearch(transport=t).award_notices(classification_codes=["42000000"])
    first, second = awards
    assert first.notice_id == "123456-2026"
    assert first.title == "Supply of synthetic widgets"
    assert first.buyer == "Example Municipality"
    assert first.supplier == "Widget Works Oy"
    assert first.country == "FIN"
    assert first.classification_codes == ("42000000", "42100000")
    assert first.award_date == date(2026, 3, 4)
    assert first.value == Decimal("125000.5")
    assert first.currency == "EUR"
    assert first.source_url == "https://ted.europa.eu/en/notice/-/detail/123456-2026"
    assert second.buyer is None and second.value is None and second.award_date is None
    assert second.source_url.endswith("654321-2026")


@pytest.mark.parametrize("body", [b"not json", b"[]", b'{"notices": 5}', b"x" * 2000])
def test_malformed_or_oversized_raises(body: bytes) -> None:
    with pytest.raises(RegisterError):
        TedSearch(transport=FakeTransport([body]), max_bytes=1000).award_notices()


def test_http_error_raises() -> None:
    with pytest.raises(RegisterError):
        TedSearch(transport=FakeTransport([b"{}"], status=500)).award_notices()


def test_pagination_stops_at_limit() -> None:
    t = FakeTransport([_page(10), _page(10, 10), _page(10, 20)])
    awards = TedSearch(transport=t, page_size=10).award_notices(limit=15)
    assert len(awards) == 15
    assert [c["page"] for c in t.calls] == [1, 2]


def test_pagination_stops_on_short_page_and_max_pages() -> None:
    t = FakeTransport([_page(3)])
    assert len(TedSearch(transport=t, page_size=10).award_notices(limit=50)) == 3
    t2 = FakeTransport([_page(10)])
    TedSearch(transport=t2, page_size=10, max_pages=2).award_notices(limit=100)
    assert len(t2.calls) == 2


def test_is_tender_source() -> None:
    assert isinstance(TedSearch(transport=FakeTransport([b"{}"])), TenderSource)


def test_repeated_per_lot_cpv_codes_are_deduplicated() -> None:
    # Live TED v3 (TEDLIVE-581) repeats classification-cpv once per lot.
    page = {
        "notices": [
            {
                "publication-number": "1-2026",
                "classification-cpv": ["79530000", "79530000", "79540000", "79530000"],
            }
        ]
    }
    t = FakeTransport([json.dumps(page).encode()])
    (award,) = TedSearch(transport=t).award_notices()
    assert award.classification_codes == ("79530000", "79540000")


# TMID-587: winner identifiers and paging beyond 50.


def test_winner_identifier_field_requested_and_parsed() -> None:
    page = {
        "notices": [
            {
                "publication-number": "2-2026",
                "winner-identifier": ["1234567-8", "1234567-8", "FI87654321"],
            },
            {"publication-number": "3-2026"},
        ]
    }
    t = FakeTransport([json.dumps(page).encode()])
    first, second = TedSearch(transport=t).award_notices()
    assert "winner-identifier" in t.calls[0]["fields"]  # type: ignore[operator]
    assert first.winner_ids == ("1234567-8", "FI87654321")
    assert second.winner_ids == ()


def test_limit_above_page_size_fetches_second_page() -> None:
    t = FakeTransport([_page(50), _page(50, 50), _page(50, 100)])
    awards = TedSearch(transport=t).award_notices(limit=80)
    assert len(awards) == 80
    assert [(c["page"], c["limit"]) for c in t.calls] == [(1, 50), (2, 50)]


class RateLimitedTransport:
    """Returns HTTP 429 for the first ``limited`` calls, then a short page."""

    def __init__(self, limited: int) -> None:
        self.limited = limited
        self.calls = 0

    def __call__(self, url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        self.calls += 1
        if self.calls <= self.limited:
            return 429, b"{}"
        return 200, _page(1)


def test_http_429_is_retried_with_backoff() -> None:
    sleeps: list[float] = []
    t = RateLimitedTransport(limited=2)
    awards = TedSearch(transport=t, sleep=sleeps.append).award_notices()
    assert len(awards) == 1
    assert t.calls == 3
    assert len(sleeps) == 2 and sleeps[1] > sleeps[0] > 0


def test_http_429_gives_up_after_bounded_retries() -> None:
    sleeps: list[float] = []
    t = RateLimitedTransport(limited=100)
    with pytest.raises(RegisterError, match="429"):
        TedSearch(transport=t, sleep=sleeps.append, max_retries=3).award_notices()
    assert t.calls == 4 and len(sleeps) == 3


def test_pages_are_paced() -> None:
    sleeps: list[float] = []
    t = FakeTransport([_page(10), _page(10, 10), _page(3, 20)])
    TedSearch(transport=t, page_size=10, sleep=sleeps.append, pace=1.0).award_notices(limit=50)
    assert len(t.calls) == 3
    assert sleeps == [1.0, 1.0]


# TENDER-739: all winner names are read into TenderAward.winner_names.


def test_winner_names_reads_all_values_deduplicated_in_order() -> None:
    page = {
        "notices": [
            {
                "publication-number": "10-2026",
                "winner-name": {
                    "fin": ["First Winner Oy", "Second Winner Oy"],
                    "eng": ["First Winner Oy", "Third Winner Oy", "First Winner Oy"],
                },
            },
            {
                "publication-number": "11-2026",
                "winner-name": ["Alpha Oy", "Beta Ab", "Alpha Oy"],
            },
            {
                "publication-number": "12-2026",
            },
        ]
    }
    t = FakeTransport([json.dumps(page).encode()])
    first, second, third = TedSearch(transport=t).award_notices()
    assert first.supplier == "First Winner Oy"
    assert first.winner_names == ("First Winner Oy", "Third Winner Oy", "Second Winner Oy")
    assert second.supplier == "Alpha Oy"
    assert second.winner_names == ("Alpha Oy", "Beta Ab")
    assert third.supplier is None
    assert third.winner_names == ()


# AD-763B: strict constructor validation, transient HTTP retry, no RegisterError double-wrap,
# and RecursionError guards.


class _SequenceStatusTransport:
    """Returns a sequence of HTTP status codes before falling back to 200."""

    def __init__(self, statuses: list[int], success_body: bytes | None = None) -> None:
        self._statuses = list(statuses)
        self._success_body = success_body if success_body is not None else _page(1)
        self.calls = 0

    def __call__(self, url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        self.calls += 1
        if self.calls <= len(self._statuses):
            return self._statuses[self.calls - 1], b"{}"
        return 200, self._success_body


def test_transient_statuses_constant() -> None:
    assert TRANSIENT_STATUSES == frozenset({408, 429, 500, 502, 503, 504})


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_transient_http_status_retried_until_success(status: int) -> None:
    sleeps: list[float] = []
    t = _SequenceStatusTransport([status, status])
    awards = TedSearch(transport=t, sleep=sleeps.append, backoff=2.0).award_notices()
    assert len(awards) == 1
    assert t.calls == 3
    assert sleeps == [2.0, 4.0]


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_transient_http_status_gives_up_after_max_retries(status: int) -> None:
    sleeps: list[float] = []
    t = _SequenceStatusTransport([status] * 10)
    with pytest.raises(RegisterError, match=str(status)):
        TedSearch(transport=t, sleep=sleeps.append, max_retries=3, backoff=2.0).award_notices()
    assert t.calls == 4
    assert sleeps == [2.0, 4.0, 8.0]


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_non_transient_http_4xx_not_retried(status: int) -> None:
    sleeps: list[float] = []
    t = _SequenceStatusTransport([status] * 5)
    with pytest.raises(RegisterError, match=str(status)):
        TedSearch(transport=t, sleep=sleeps.append, max_retries=3, backoff=2.0).award_notices()
    assert t.calls == 1
    assert sleeps == []


def test_transport_exception_not_retried_and_wrapped() -> None:
    calls = 0
    sleeps: list[float] = []

    def boom(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        nonlocal calls
        calls += 1
        raise OSError("connection reset")

    with pytest.raises(RegisterError, match="TED request failed: connection reset"):
        TedSearch(transport=boom, sleep=sleeps.append, max_retries=3).award_notices()
    assert calls == 1
    assert sleeps == []


def test_transport_register_error_not_double_wrapped() -> None:
    calls = 0
    sleeps: list[float] = []

    def boom(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        nonlocal calls
        calls += 1
        raise RegisterError("response too large")

    with pytest.raises(RegisterError) as exc_info:
        TedSearch(transport=boom, sleep=sleeps.append, max_retries=3).award_notices()
    assert str(exc_info.value) == "response too large"
    assert exc_info.value.__cause__ is None
    assert calls == 1
    assert sleeps == []


def test_deeply_nested_json_raises_register_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(_raw: bytes) -> object:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr("adapters.ted_api.json.loads", _boom)

    def transport(_url: str, _body: bytes, _headers: Mapping[str, str]) -> tuple[int, bytes]:
        return 200, b"{}"

    with pytest.raises(RegisterError, match="nested too deeply"):
        TedSearch(transport=transport).award_notices()


def test_deeply_nested_json_notice_end_to_end_raises_register_error() -> None:
    payload = (
        b'{"notices": [{"publication-number": "1-2026", "notice-title": '
        + b"[" * 1500
        + b'"x"'
        + b"]" * 1500
        + b"}]}"
    )
    t = FakeTransport([payload])
    with pytest.raises(RegisterError, match="nested too deeply"):
        TedSearch(transport=t).award_notices()


def test_deeply_nested_notice_field_raises_register_error() -> None:
    nested: object = "leaf"
    for _ in range(1500):
        nested = [nested]
    notice = {"publication-number": "1-2026", "notice-title": nested}
    with pytest.raises(RegisterError, match="nested too deeply"):
        _award(notice)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"name": ""},
        {"name": "   "},
        {"name": None},
        {"name": 123},
        {"max_bytes": 0},
        {"max_bytes": -1},
        {"max_bytes": True},
        {"max_bytes": False},
        {"max_bytes": 1.5},
        {"page_size": 0},
        {"page_size": -5},
        {"page_size": True},
        {"page_size": False},
        {"max_pages": 0},
        {"max_pages": -1},
        {"max_pages": True},
        {"max_pages": False},
        {"max_retries": -1},
        {"max_retries": True},
        {"max_retries": False},
        {"max_retries": 1.5},
        {"pace": -0.1},
        {"pace": -1},
        {"pace": True},
        {"pace": False},
        {"pace": float("nan")},
        {"pace": float("inf")},
        {"pace": float("-inf")},
        {"backoff": -0.1},
        {"backoff": -1},
        {"backoff": True},
        {"backoff": False},
        {"backoff": float("nan")},
        {"backoff": float("inf")},
        {"backoff": float("-inf")},
    ],
)
def test_constructor_rejects_invalid_parameters(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        TedSearch(transport=FakeTransport([b"{}"]), **kwargs)  # type: ignore[arg-type]


def test_constructor_accepts_zero_retries_and_zero_delays() -> None:
    sleeps: list[float] = []
    t = _SequenceStatusTransport([503])
    source = TedSearch(transport=t, sleep=sleeps.append, max_retries=0, pace=0, backoff=0.0)
    with pytest.raises(RegisterError, match="503"):
        source.award_notices()
    assert t.calls == 1
    assert sleeps == []
