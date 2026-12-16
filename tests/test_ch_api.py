"""UK01-PREP: ``adapters.ch_api`` with a fake transport and a docs-shaped fixture; offline."""

from __future__ import annotations

import hashlib
import io
import math
import urllib.error
from datetime import UTC, date, datetime
from http.client import HTTPMessage
from pathlib import Path

import pytest

import adapters.ch_api as ch_api_module
from adapters.ch_api import (
    API,
    DELAY_S,
    KEY_ENV,
    OGL_NOTICE,
    SEARCH_API,
    ChApiRegister,
    _http_get,
)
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


@pytest.mark.parametrize(
    "name",
    [
        "Example Ltd",
        "Example SA",
        "Example PLC",
        "Example Inc",
        "Example Limited",
        "Example LLP",
        "Example SL",
        "Boy",
    ],
)
def test_named_still_searches_uk_or_ambiguous_forms(name: str) -> None:
    get = FakeGet(b'{"items": []}')
    register = _register(get)
    assert register.named(name, "GB") == []
    assert len(get.calls) == 1 and register.skipped_foreign == 0


def test_named_offline_foreign_form_not_in_would_fetch() -> None:
    register = ChApiRegister(name="ch", get=FakeGet(b""), key=lambda: None, offline=True)
    assert register.named("Example Oy", "GB") == []
    assert register.would_fetch == set() and register.skipped_foreign == 1


# AD-763A: response-size capping, HTTPError.close(), RecursionError guard,
# strict validation, and bounded single transient HTTP retry.


class SequenceGet:
    def __init__(self, outcomes: list[bytes | Exception]) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[tuple[str, str]] = []

    def __call__(self, url: str, key: str) -> bytes:
        self.calls.append((url, key))
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class _TrackingHTTPError(urllib.error.HTTPError):
    def __init__(self, code: int, msg: str | None = None, url: str = API + NUMBER) -> None:
        super().__init__(url, code, msg or f"HTTP {code}", HTTPMessage(), io.BytesIO(b"err"))
        self.closed = False

    def close(self) -> None:
        self.closed = True
        super().close()


class _FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self._payload = payload
        self.read_sizes: list[int | None] = []

    def read(self, size: int | None = None) -> bytes:
        self.read_sizes.append(size)
        return self._payload if size is None else self._payload[:size]

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


def test_constants_match_contract_and_exported() -> None:
    assert ch_api_module.MAX_RESPONSE_BYTES == 4 * 1024 * 1024
    assert ch_api_module.DEFAULT_RETRY_DELAY_S == 1.0
    assert ch_api_module.TRANSIENT_STATUSES == frozenset({408, 429, 500, 502, 503, 504})
    for name in ("MAX_RESPONSE_BYTES", "DEFAULT_RETRY_DELAY_S", "TRANSIENT_STATUSES"):
        assert name in ch_api_module.__all__


@pytest.mark.parametrize("bad", [0, -1, True, False, 1.5, "10"])
def test_http_get_rejects_invalid_max_bytes(bad: object) -> None:
    with pytest.raises(ValueError, match="max_bytes"):
        _http_get("https://example.invalid/ok", "k", max_bytes=bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [0, -1, True, False, 1.5, "10"])
def test_init_rejects_invalid_max_response_bytes(bad: object) -> None:
    with pytest.raises(ValueError, match="max_response_bytes"):
        ChApiRegister(
            name="ch",
            get=FakeGet(BODY),
            key=lambda: "k",
            max_response_bytes=bad,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("bad", [-0.1, math.nan, math.inf, -math.inf, True, False, "1"])
def test_init_rejects_invalid_retry_delay(bad: object) -> None:
    with pytest.raises(ValueError, match="retry_delay"):
        ChApiRegister(
            name="ch",
            get=FakeGet(BODY),
            key=lambda: "k",
            retry_delay=bad,  # type: ignore[arg-type]
        )


def test_http_get_reads_bounded_bytes_and_rejects_oversized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ch_api_module.time, "sleep", lambda _: None)
    exact_resp = _FakeResponse(b"12345")
    monkeypatch.setattr(ch_api_module.urllib.request, "urlopen", lambda req, timeout: exact_resp)
    assert _http_get("https://example.invalid/ok", "k", max_bytes=5, _last=[0.0]) == b"12345"
    assert exact_resp.read_sizes == [6]

    over_resp = _FakeResponse(b"1234567890")
    monkeypatch.setattr(ch_api_module.urllib.request, "urlopen", lambda req, timeout: over_resp)
    with pytest.raises(RegisterError, match="exceeds 5 bytes"):
        _http_get("https://example.invalid/big", "k", max_bytes=5, _last=[0.0])
    assert over_resp.read_sizes == [6]


def test_http_get_closes_http_error_on_404_and_reraise(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ch_api_module.time, "sleep", lambda _: None)

    err404 = _TrackingHTTPError(404)

    def _boom_404(req: object, timeout: float) -> object:
        raise err404

    monkeypatch.setattr(ch_api_module.urllib.request, "urlopen", _boom_404)
    assert _http_get("https://example.invalid/missing", "k", _last=[0.0]) == b""
    assert err404.closed is True

    err503 = _TrackingHTTPError(503)

    def _boom_503(req: object, timeout: float) -> object:
        raise err503

    monkeypatch.setattr(ch_api_module.urllib.request, "urlopen", _boom_503)
    with pytest.raises(urllib.error.HTTPError):
        _http_get("https://example.invalid/err", "k", _last=[0.0])
    assert err503.closed is True


def test_default_get_enforces_max_response_bytes_during_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ch_api_module.time, "sleep", lambda _: None)

    resp_lookup = _FakeResponse(b"x" * 20)
    monkeypatch.setattr(ch_api_module.urllib.request, "urlopen", lambda req, timeout: resp_lookup)
    register = ChApiRegister(name="ch", key=lambda: "k", max_response_bytes=10)
    with pytest.raises(RegisterError, match="exceeds 10 bytes"):
        register.lookup(NUMBER)
    assert resp_lookup.read_sizes == [11]
    assert register.receipt_for(NUMBER) is None

    resp_named = _FakeResponse(b"y" * 20)
    monkeypatch.setattr(ch_api_module.urllib.request, "urlopen", lambda req, timeout: resp_named)
    with pytest.raises(RegisterError, match="exceeds 10 bytes"):
        register.named("Acme Widgets", "GB")
    assert resp_named.read_sizes == [11]


def test_injected_get_enforces_max_response_bytes_post_read_lookup() -> None:
    exact = ChApiRegister(
        name="ch", get=FakeGet(BODY), key=lambda: "k", max_response_bytes=len(BODY)
    )
    assert exact.lookup(NUMBER) is not None
    assert exact.receipt_for(NUMBER) is not None

    sleeps: list[float] = []
    get = FakeGet(BODY)
    too_small = ChApiRegister(
        name="ch",
        get=get,
        key=lambda: "k",
        max_response_bytes=len(BODY) - 1,
        sleep=sleeps.append,
    )
    with pytest.raises(RegisterError, match="exceeds"):
        too_small.lookup(NUMBER)
    assert too_small.receipt_for(NUMBER) is None
    assert len(get.calls) == 1 and too_small.requests == 1 and sleeps == []
    # Not cached: a second lookup attempts again.
    with pytest.raises(RegisterError, match="exceeds"):
        too_small.lookup(NUMBER)
    assert len(get.calls) == 2 and too_small.requests == 2


def test_injected_get_enforces_max_response_bytes_post_read_named() -> None:
    body = _search_body("ACME WIDGETS LIMITED")
    exact = ChApiRegister(
        name="ch", get=FakeGet(body), key=lambda: "k", max_response_bytes=len(body)
    )
    assert len(exact.named("Acme Widgets Limited", "GB")) == 1

    sleeps: list[float] = []
    get = FakeGet(body)
    too_small = ChApiRegister(
        name="ch",
        get=get,
        key=lambda: "k",
        max_response_bytes=len(body) - 1,
        sleep=sleeps.append,
    )
    with pytest.raises(RegisterError, match="exceeds"):
        too_small.named("Acme Widgets Limited", "GB")
    assert len(get.calls) == 1 and too_small.requests == 1 and sleeps == []


def test_register_error_from_get_is_preserved_without_double_wrapping() -> None:
    original = RegisterError("response exceeds 10 bytes")
    sleeps: list[float] = []
    get = FakeGet(original)
    register = ChApiRegister(name="ch", get=get, key=lambda: "k", sleep=sleeps.append)

    with pytest.raises(RegisterError) as info_lookup:
        register.lookup(NUMBER)
    assert info_lookup.value is original

    with pytest.raises(RegisterError) as info_named:
        register.named("Acme Widgets", "GB")
    assert info_named.value is original
    assert sleeps == [] and register.requests == 2


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_lookup_transient_http_error_retries_once_and_succeeds(status: int) -> None:
    err = _TrackingHTTPError(status)
    get = SequenceGet([err, BODY])
    sleeps: list[float] = []
    register = ChApiRegister(
        name="ch",
        get=get,
        key=lambda: "k",
        clock=lambda: NOW,
        retry_delay=0.25,
        sleep=sleeps.append,
    )
    record = register.lookup(NUMBER)
    assert record is not None and record.register_id == NUMBER
    assert err.closed is True
    assert sleeps == [0.25]
    assert get.calls == [(API + NUMBER, "k"), (API + NUMBER, "k")]
    assert register.requests == 2
    assert register.receipt_for(NUMBER) is not None


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_named_transient_http_error_retries_once_and_succeeds(status: int) -> None:
    body = _search_body("ACME WIDGETS LIMITED")
    err = _TrackingHTTPError(status, url=SEARCH_API + "Acme%20Widgets")
    get = SequenceGet([err, body])
    sleeps: list[float] = []
    register = ChApiRegister(
        name="ch",
        get=get,
        key=lambda: "k",
        clock=lambda: NOW,
        retry_delay=0.25,
        sleep=sleeps.append,
    )
    records = register.named("Acme Widgets", "GB")
    assert len(records) == 1
    assert err.closed is True
    assert sleeps == [0.25]
    assert len(get.calls) == 2 and register.requests == 2
    assert register.receipt_for(records[0].register_id) is not None


def test_transient_http_error_with_zero_retry_delay_skips_sleep() -> None:
    err = _TrackingHTTPError(503)
    get = SequenceGet([err, BODY])
    sleeps: list[float] = []
    register = ChApiRegister(
        name="ch", get=get, key=lambda: "k", retry_delay=0.0, sleep=sleeps.append
    )
    assert register.lookup(NUMBER) is not None
    assert err.closed is True and sleeps == [] and register.requests == 2


def test_lookup_transient_http_error_exhausted_closes_both_and_hides_key() -> None:
    secret = "super-secret-ch-key"
    err1 = _TrackingHTTPError(502, msg=f"bad gateway {secret}")
    err2 = _TrackingHTTPError(503, msg=f"unavailable {secret}")
    get = SequenceGet([err1, err2])
    sleeps: list[float] = []
    register = ChApiRegister(
        name="ch", get=get, key=lambda: secret, retry_delay=0.5, sleep=sleeps.append
    )
    with pytest.raises(RegisterError, match="fetch failed") as info:
        register.lookup(NUMBER)
    assert secret not in str(info.value)
    assert err1.closed is True and err2.closed is True
    assert sleeps == [0.5]
    assert len(get.calls) == 2 and register.requests == 2
    assert register.receipt_for(NUMBER) is None


def test_named_transient_http_error_exhausted_with_oserror_hides_key() -> None:
    secret = "super-secret-ch-key"
    err1 = _TrackingHTTPError(429, msg=f"rate limited {secret}")
    err2 = OSError(f"reset {secret}")
    get = SequenceGet([err1, err2])
    sleeps: list[float] = []
    register = ChApiRegister(
        name="ch", get=get, key=lambda: secret, retry_delay=0.5, sleep=sleeps.append
    )
    with pytest.raises(RegisterError, match="search failed") as info:
        register.named("Acme Widgets", "GB")
    assert secret not in str(info.value)
    assert err1.closed is True
    assert sleeps == [0.5]
    assert len(get.calls) == 2 and register.requests == 2


@pytest.mark.parametrize("status", [400, 401, 403])
def test_non_transient_http_error_not_retried_and_closed(status: int) -> None:
    secret = "secret-token-xyz"
    err_lookup = _TrackingHTTPError(status, msg=f"denied {secret}")
    get_lookup = SequenceGet([err_lookup, BODY])
    sleeps: list[float] = []
    reg_lookup = ChApiRegister(
        name="ch", get=get_lookup, key=lambda: secret, retry_delay=0.5, sleep=sleeps.append
    )
    with pytest.raises(RegisterError, match="fetch failed") as info_lookup:
        reg_lookup.lookup(NUMBER)
    assert secret not in str(info_lookup.value)
    assert err_lookup.closed is True and sleeps == [] and reg_lookup.requests == 1
    assert reg_lookup.receipt_for(NUMBER) is None

    err_named = _TrackingHTTPError(status, msg=f"denied {secret}")
    get_named = SequenceGet([err_named, _search_body("ACME WIDGETS")])
    reg_named = ChApiRegister(
        name="ch", get=get_named, key=lambda: secret, retry_delay=0.5, sleep=sleeps.append
    )
    with pytest.raises(RegisterError, match="search failed") as info_named:
        reg_named.named("Acme Widgets", "GB")
    assert secret not in str(info_named.value)
    assert err_named.closed is True and sleeps == [] and reg_named.requests == 1


def test_plain_os_error_is_not_retried() -> None:
    sleeps: list[float] = []
    get_lookup = SequenceGet([OSError("connection reset"), BODY])
    reg_lookup = ChApiRegister(
        name="ch", get=get_lookup, key=lambda: "k", retry_delay=0.5, sleep=sleeps.append
    )
    with pytest.raises(RegisterError, match="fetch failed"):
        reg_lookup.lookup(NUMBER)
    assert sleeps == [] and reg_lookup.requests == 1

    get_named = SequenceGet([OSError("connection reset"), _search_body("ACME WIDGETS")])
    reg_named = ChApiRegister(
        name="ch", get=get_named, key=lambda: "k", retry_delay=0.5, sleep=sleeps.append
    )
    with pytest.raises(RegisterError, match="search failed"):
        reg_named.named("Acme Widgets", "GB")
    assert sleeps == [] and reg_named.requests == 1


def test_deeply_nested_json_recursion_error_maps_to_register_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(text: str) -> object:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(ch_api_module.json, "loads", _boom)
    sleeps: list[float] = []
    get = FakeGet(b"{}")
    register = ChApiRegister(name="ch", get=get, key=lambda: "k", sleep=sleeps.append)

    with pytest.raises(RegisterError, match="bad response"):
        register.lookup(NUMBER)
    assert register.receipt_for(NUMBER) is None

    with pytest.raises(RegisterError, match="bad search response"):
        register.named("Acme Widgets", "GB")
    assert sleeps == [] and register.requests == 2
