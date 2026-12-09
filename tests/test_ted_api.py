"""Offline tests for the TED Search API v3 tender-award adapter (TENDER-TED, r578)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from adapters.registers import RegisterError, TenderSource
from adapters.ted_api import API, TedSearch, build_query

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
