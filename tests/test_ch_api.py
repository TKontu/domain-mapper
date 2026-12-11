"""UK01-PREP: ``adapters.ch_api`` with a fake transport and a docs-shaped fixture; offline."""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

import adapters.ch_api as ch_api_module
from adapters.ch_api import API, DELAY_S, KEY_ENV, OGL_NOTICE, ChApiRegister
from adapters.registers import RegisterError

BODY = (Path(__file__).parent / "fixtures" / "ch_api" / "00000006.json").read_bytes()
NUMBER = "00000006"
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


class FakeGet:
    def __init__(self, result: bytes | Exception) -> None:
        self.result = result
        self.calls: list[tuple[str, str]] = []

    def __call__(self, url: str, key: str) -> bytes:
        self.calls.append((url, key))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _register(get: FakeGet) -> ChApiRegister:
    return ChApiRegister(name="ch", get=get, key=lambda: "k", clock=lambda: NOW)


def test_maps_profile_and_records_receipt() -> None:
    get = FakeGet(BODY)
    register = _register(get)
    record = register.lookup(NUMBER)
    assert record is not None
    assert record.register_id == NUMBER and record.name == "EXAMPLE TEST COMPANY LIMITED"
    assert record.country == "GB" and record.status == "active"
    assert record.founded == date(1990, 1, 15)
    assert record.business_line == "62012; 71129" and record.sites == "Cardiff"
    assert record.source_url == API + NUMBER
    assert get.calls == [(API + NUMBER, "k")]
    receipt = register.receipt_for(NUMBER)
    assert receipt is not None and receipt.url == API + NUMBER and receipt.fetched_utc == NOW
    assert receipt.sha256 == hashlib.sha256(BODY).hexdigest()


def test_cache_hit_makes_no_second_request() -> None:
    get = FakeGet(BODY)
    register = _register(get)
    first = register.lookup(NUMBER)
    assert register.lookup(NUMBER) is first and len(get.calls) == 1


def test_not_found_is_none_without_receipt_and_cached() -> None:
    get = FakeGet(b"")
    register = _register(get)
    assert register.lookup(NUMBER) is None and register.lookup(NUMBER) is None
    assert len(get.calls) == 1 and register.receipt_for(NUMBER) is None


def test_fetch_error_raises_and_is_not_cached() -> None:
    get = FakeGet(OSError("HTTP Error 503"))
    register = _register(get)
    for _ in range(2):
        with pytest.raises(RegisterError, match="fetch failed"):
            register.lookup(NUMBER)
    assert len(get.calls) == 2 and register.receipt_for(NUMBER) is None


@pytest.mark.parametrize(
    "body", [b"<html>", b"\xff\xfe", b"[1, 2]", b'{"company_number": "00000006"}']
)
def test_malformed_body_raises(body: bytes) -> None:
    register = _register(FakeGet(body))
    with pytest.raises(RegisterError, match="bad response"):
        register.lookup(NUMBER)
    assert register.receipt_for(NUMBER) is None


def test_missing_key_in_live_mode_names_env_var_and_does_not_fetch() -> None:
    get = FakeGet(BODY)
    register = ChApiRegister(name="ch", get=get, key=lambda: None)
    with pytest.raises(RegisterError, match=KEY_ENV):
        register.lookup(NUMBER)
    assert get.calls == []


def test_key_is_not_in_error_messages() -> None:
    register = ChApiRegister(name="ch", get=FakeGet(OSError("boom")), key=lambda: "SECRETKEY")
    with pytest.raises(RegisterError) as info:
        register.lookup(NUMBER)
    assert "SECRETKEY" not in str(info.value)


def test_offline_never_fetches_and_needs_no_key() -> None:
    get = FakeGet(BODY)
    register = ChApiRegister(name="ch", get=get, key=lambda: None, offline=True)
    assert register.lookup(NUMBER) is None
    assert get.calls == [] and register.would_fetch == {NUMBER}


def test_pacing_stays_below_600_per_five_minutes() -> None:
    """Operator ruling r643: at least 0.6 s between requests (at most 500 per 5 minutes)."""
    assert DELAY_S >= 0.6


def test_ogl_notice_text() -> None:
    assert OGL_NOTICE == (
        "Contains public sector information licensed under the Open Government Licence v3.0."
    )


def test_requests_only_the_company_profile() -> None:
    """Profile only: every URL is API + number, never officers, PSC or filing-history paths."""
    get = FakeGet(b"")
    register = _register(get)
    for number in (NUMBER, "sc000007", " 00000008 "):
        register.lookup(number)
    assert get.calls
    for url, _key in get.calls:
        assert url.startswith(API)
        rest = url[len(API) :]
        assert rest and "/" not in rest and "?" not in rest and rest.isalnum()


def test_docstring_states_profile_only_and_notice() -> None:
    doc = ch_api_module.__doc__ or ""
    assert "profile only" in doc.lower()
    assert "OGL_NOTICE" in doc and "Open Government Licence" in doc


# UK01-IDS-646: name path via the company search, exact normalized match only.


def _search_body(*titles: str) -> bytes:
    import json

    items = [
        {
            "company_number": f"0000{i:04d}",
            "title": title,
            "company_status": "active",
            "date_of_creation": "2001-02-03",
            "address": {"locality": "Leeds"},
        }
        for i, title in enumerate(titles)
    ]
    return json.dumps({"items": items}).encode()


def test_named_exact_match_with_receipt() -> None:
    from adapters.ch_api import SEARCH_API

    body = _search_body("ACME WIDGETS LIMITED", "ACME WIDGETS HOLDINGS LIMITED")
    get = FakeGet(body)
    register = _register(get)
    records = register.named("Acme Widgets Limited", "GB")
    assert [r.name for r in records] == ["ACME WIDGETS LIMITED"]
    assert get.calls == [(SEARCH_API + "Acme%20Widgets%20Limited", "k")]
    receipt = register.receipt_for(records[0].register_id)
    assert receipt is not None and receipt.sha256 == hashlib.sha256(body).hexdigest()
    assert records[0].sites == "Leeds" and records[0].founded == date(2001, 2, 3)


def test_named_suffix_and_punctuation_normalized() -> None:
    register = _register(FakeGet(_search_body("ACME WIDGETS LTD.")))
    assert len(register.named("acme widgets", "GB")) == 1


def test_named_near_miss_rejected() -> None:
    register = _register(FakeGet(_search_body("ACME WIDGET LTD", "ACME WIDGETS UK LTD")))
    assert register.named("Acme Widgets Ltd", "GB") == []


def test_named_two_exact_matches_both_returned() -> None:
    register = _register(FakeGet(_search_body("ACME WIDGETS LTD", "Acme Widgets PLC")))
    assert len(register.named("Acme Widgets", "GB")) == 2


@pytest.mark.parametrize("body", [b"", b'{"items": []}', b"{}"])
def test_named_not_found_or_empty(body: bytes) -> None:
    assert _register(FakeGet(body)).named("Acme Widgets", "GB") == []


def test_named_other_country_makes_no_request() -> None:
    get = FakeGet(_search_body("ACME WIDGETS LTD"))
    assert _register(get).named("Acme Widgets", "FI") == [] and get.calls == []


def test_named_offline_records_query() -> None:
    get = FakeGet(b"")
    register = ChApiRegister(name="ch", get=get, key=lambda: None, offline=True)
    assert register.named("Acme Widgets", "GB") == []
    assert register.would_fetch == {"Acme Widgets"} and get.calls == []


def test_named_key_never_in_errors() -> None:
    secret = "sekrit-key-value"
    register = ChApiRegister(name="ch", get=FakeGet(OSError(secret)), key=lambda: secret)
    with pytest.raises(RegisterError) as info:
        register.named("Acme Widgets", "GB")
    assert secret not in str(info.value)
    register = ChApiRegister(name="ch", get=FakeGet(b"not json"), key=lambda: secret)
    with pytest.raises(RegisterError) as info:
        register.named("Acme Widgets", "GB")
    assert secret not in str(info.value)


@pytest.mark.parametrize(
    "name",
    ["Example Oy", "Example OYJ", "Example AB", "Example A/S", "Example GmbH.", "Example B.V.",
     "Example N.V.", "Example Sp. z o.o.", "Example S.r.l.", "Example S.p.A.", "Example OÜ",
     "Example ApS", "Example AG", "Example ASA", "Example Abp"],
)  # fmt: skip
def test_named_skips_foreign_legal_form_without_request(name: str) -> None:
    """UK01-FORM-662: a clearly non-UK legal form is never searched at Companies House."""
    get = FakeGet(_search_body("EXAMPLE OY"))
    register = _register(get)
    assert register.named(name, "GB") == []
    assert get.calls == [] and register.requests == 0 and register.skipped_foreign == 1


@pytest.mark.parametrize("name", ["Example Ltd", "Example SA", "Example PLC", "Example Inc",
                                  "Example Limited", "Example LLP", "Example SL", "Boy"])  # fmt: skip
def test_named_still_searches_uk_or_ambiguous_forms(name: str) -> None:
    get = FakeGet(b'{"items": []}')
    register = _register(get)
    assert register.named(name, "GB") == []
    assert len(get.calls) == 1 and register.skipped_foreign == 0


def test_named_offline_foreign_form_not_in_would_fetch() -> None:
    register = ChApiRegister(name="ch", get=FakeGet(b""), key=lambda: None, offline=True)
    assert register.named("Example Oy", "GB") == []
    assert register.would_fetch == set() and register.skipped_foreign == 1
