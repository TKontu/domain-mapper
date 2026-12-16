"""SE01-PREP: ``adapters.scb_api`` with a fake transport and OpenAPI-shaped fixtures; offline."""

from __future__ import annotations

import hashlib
import http.client
import http.server
import io
import json
import math
import threading
import urllib.error
from datetime import UTC, date, datetime
from email.message import Message as HTTPMessage
from pathlib import Path

import pytest

import adapters.scb_api as scb_api_module
from adapters.registers import RegisterError
from adapters.scb_api import API, DELAY_S, KEY_ENV, ScbApiRegister, _http_get, normalise_orgnr

FIXTURES = Path(__file__).parent / "fixtures" / "scb_api"
JE = (FIXTURES / "je_5555555555.json").read_bytes()
AE = (FIXTURES / "ae_5555555555.json").read_bytes()
NUMBER = "555555-5555"
JE_URL = API + "juridiskaenheter/165555555555/full"
AE_URL = API + "arbetsstallen/peorgnr/165555555555/full"
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


class FakeGet:
    def __init__(self, responses: dict[str, bytes | Exception]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, str]] = []

    def __call__(self, url: str, key: str) -> bytes:
        self.calls.append((url, key))
        result = self.responses[url]
        if isinstance(result, Exception):
            raise result
        return result


def _register(get: FakeGet) -> ScbApiRegister:
    return ScbApiRegister(name="scb", get=get, key=lambda: "k", clock=lambda: NOW)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("5555555555", NUMBER), ("555555-5555", NUMBER), ("165555555555", NUMBER),
     ("555555 5555", NUMBER), ("5555555554", None), ("55555-5555", None), ("abc", None)],
)  # fmt: skip
def test_normalise_and_luhn(raw: str, expected: str | None) -> None:
    assert normalise_orgnr(raw)[0] == expected


def test_invalid_number_is_skipped_with_reason_and_no_request() -> None:
    get = FakeGet({})
    register = _register(get)
    assert register.lookup("555555-5554") is None
    assert get.calls == [] and register.skipped == {"555555-5554": "Luhn check digit fails"}
    offline = ScbApiRegister(name="scb", get=get, key=lambda: None, offline=True)
    assert offline.lookup("123") is None and offline.would_fetch == set()


def test_maps_entity_and_workplaces_with_receipt_per_value() -> None:
    get = FakeGet({JE_URL: JE, AE_URL: AE})
    register = _register(get)
    record = register.lookup("5555555555")
    assert record is not None
    assert record.register_id == NUMBER and record.name == "Exempelbolaget AB"
    assert record.country == "SE" and record.status == "active"
    assert record.founded == date(1998, 11, 20)
    assert record.business_line == "62010; 71129"
    assert record.sites == "Göteborg; Stockholm"
    assert record.employees_band == "20-49"
    assert record.source_url == JE_URL
    assert get.calls == [(JE_URL, "k"), (AE_URL, "k")]
    je = register.receipt_for(NUMBER, "founded")
    ae = register.receipt_for(NUMBER, "sites")
    assert je is not None and je.url == JE_URL and je.fetched_utc == NOW
    assert je.sha256 == hashlib.sha256(JE).hexdigest()
    assert ae is not None and ae.url == AE_URL and ae.sha256 == hashlib.sha256(AE).hexdigest()
    assert register.lookup(NUMBER) is record and len(get.calls) == 2


def test_not_found_is_none_cached_without_workplace_call() -> None:
    get = FakeGet({JE_URL: b""})
    register = _register(get)
    assert register.lookup(NUMBER) is None and register.lookup(NUMBER) is None
    assert get.calls == [(JE_URL, "k")] and register.receipt_for(NUMBER) is None


def test_no_workplaces_leaves_sites_empty() -> None:
    register = _register(FakeGet({JE_URL: JE, AE_URL: b""}))
    record = register.lookup(NUMBER)
    assert record is not None and record.sites is None
    assert register.receipt_for(NUMBER, "sites") is None


@pytest.mark.parametrize(
    ("failing", "error"),
    [(JE_URL, OSError("HTTP Error 503")), (AE_URL, OSError("HTTP Error 503")),
     (JE_URL, http.client.IncompleteRead(b"x")), (AE_URL, http.client.RemoteDisconnected("x"))],
)  # fmt: skip
def test_fetch_error_raises_and_is_not_cached(failing: str, error: Exception) -> None:
    responses: dict[str, bytes | Exception] = {JE_URL: JE, AE_URL: AE}
    responses[failing] = error
    get = FakeGet(responses)
    register = _register(get)
    with pytest.raises(RegisterError, match="fetch failed"):
        register.lookup(NUMBER)
    assert register.receipt_for(NUMBER) is None and NUMBER not in register.would_fetch


@pytest.mark.parametrize("body", [b"<html>", b"\xff\xfe", b"[1]", b'{"orgNr": "5555555555"}'])
def test_malformed_entity_raises(body: bytes) -> None:
    register = _register(FakeGet({JE_URL: body, AE_URL: AE}))
    with pytest.raises(RegisterError, match="bad response"):
        register.lookup(NUMBER)


def test_missing_key_names_env_var_and_does_not_fetch() -> None:
    get = FakeGet({})
    with pytest.raises(RegisterError, match=KEY_ENV):
        ScbApiRegister(name="scb", get=get, key=lambda: None).lookup(NUMBER)
    assert get.calls == []


def test_key_is_not_in_error_messages() -> None:
    register = ScbApiRegister(
        name="scb", get=FakeGet({JE_URL: OSError("boom")}), key=lambda: "SECRETKEY"
    )
    with pytest.raises(RegisterError) as info:
        register.lookup(NUMBER)
    assert "SECRETKEY" not in str(info.value)


def test_dry_run_lists_would_fetch_without_credentials() -> None:
    get = FakeGet({})
    register = ScbApiRegister(name="scb", get=get, key=lambda: None, offline=True)
    assert register.lookup("5555555555") is None
    assert get.calls == [] and register.would_fetch == {NUMBER}


def test_pacing_is_within_five_per_second() -> None:
    assert 1 / DELAY_S <= 5


def test_workplace_status_as_string_counts_as_active() -> None:
    places = json.loads(AE)
    for place in places:
        place["aeStat"] = str(place["aeStat"])
    register = _register(FakeGet({JE_URL: JE, AE_URL: json.dumps(places).encode()}))
    record = register.lookup(NUMBER)
    assert record is not None and record.sites == "Göteborg; Stockholm"


# AD-764A: response-size capping, HTTPError.close(), RecursionError guard,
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
    def __init__(self, code: int, msg: str | None = None, url: str = JE_URL) -> None:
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
    assert scb_api_module.MAX_RESPONSE_BYTES == 4 * 1024 * 1024
    assert scb_api_module.DEFAULT_RETRY_DELAY_S == 1.0
    assert scb_api_module.TRANSIENT_STATUSES == frozenset({408, 429, 500, 502, 503, 504})
    for name in ("MAX_RESPONSE_BYTES", "DEFAULT_RETRY_DELAY_S", "TRANSIENT_STATUSES"):
        assert name in scb_api_module.__all__


@pytest.mark.parametrize("bad", [0, -1, True, False, 1.5, "10"])
def test_http_get_rejects_invalid_max_bytes(bad: object) -> None:
    with pytest.raises(ValueError, match="max_bytes"):
        _http_get("https://example.invalid/ok", "k", max_bytes=bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [0, -1, True, False, 1.5, "10"])
def test_init_rejects_invalid_max_response_bytes(bad: object) -> None:
    with pytest.raises(ValueError, match="max_response_bytes"):
        ScbApiRegister(
            name="scb",
            get=FakeGet({}),
            key=lambda: "k",
            max_response_bytes=bad,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("bad", [-0.1, math.nan, math.inf, -math.inf, True, False, "1"])
def test_init_rejects_invalid_retry_delay(bad: object) -> None:
    with pytest.raises(ValueError, match="retry_delay"):
        ScbApiRegister(
            name="scb",
            get=FakeGet({}),
            key=lambda: "k",
            retry_delay=bad,  # type: ignore[arg-type]
        )


def test_http_get_loopback_enforces_size_cap_and_handles_http_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(scb_api_module.time, "sleep", lambda _: None)

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/exact":
                body = b"12345"
                self.send_response(200)
            elif self.path == "/over":
                body = b"1234567890"
                self.send_response(200)
            elif self.path == "/missing":
                body = b"not found"
                self.send_response(404)
            else:
                body = b"service unavailable"
                self.send_response(503)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return None

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        assert _http_get(f"{base}/exact", "k", max_bytes=5, _last=[0.0]) == b"12345"
        with pytest.raises(RegisterError, match="exceeds 5 bytes"):
            _http_get(f"{base}/over", "k", max_bytes=5, _last=[0.0])
        assert _http_get(f"{base}/missing", "k", max_bytes=5, _last=[0.0]) == b""
        with pytest.raises(urllib.error.HTTPError) as info:
            _http_get(f"{base}/err", "k", max_bytes=5, _last=[0.0])
        assert info.value.code == 503
        assert info.value.fp is None or info.value.fp.closed
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_http_get_reads_bounded_bytes_and_closes_http_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(scb_api_module.time, "sleep", lambda _: None)

    exact_resp = _FakeResponse(b"12345")
    monkeypatch.setattr(scb_api_module.urllib.request, "urlopen", lambda req, timeout: exact_resp)
    assert _http_get("https://example.invalid/ok", "k", max_bytes=5, _last=[0.0]) == b"12345"
    assert exact_resp.read_sizes == [6]

    over_resp = _FakeResponse(b"1234567890")
    monkeypatch.setattr(scb_api_module.urllib.request, "urlopen", lambda req, timeout: over_resp)
    with pytest.raises(RegisterError, match="exceeds 5 bytes"):
        _http_get("https://example.invalid/big", "k", max_bytes=5, _last=[0.0])
    assert over_resp.read_sizes == [6]

    err404 = _TrackingHTTPError(404)

    def _boom_404(req: object, timeout: float) -> object:
        raise err404

    monkeypatch.setattr(scb_api_module.urllib.request, "urlopen", _boom_404)
    assert _http_get("https://example.invalid/missing", "k", _last=[0.0]) == b""
    assert err404.closed is True

    err503 = _TrackingHTTPError(503)

    def _boom_503(req: object, timeout: float) -> object:
        raise err503

    monkeypatch.setattr(scb_api_module.urllib.request, "urlopen", _boom_503)
    with pytest.raises(urllib.error.HTTPError):
        _http_get("https://example.invalid/err", "k", _last=[0.0])
    assert err503.closed is True


def test_default_get_enforces_max_response_bytes_during_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(scb_api_module.time, "sleep", lambda _: None)
    resp = _FakeResponse(b"x" * 20)
    monkeypatch.setattr(scb_api_module.urllib.request, "urlopen", lambda req, timeout: resp)
    register = ScbApiRegister(name="scb", key=lambda: "k", max_response_bytes=10)
    with pytest.raises(RegisterError, match="exceeds 10 bytes"):
        register.lookup(NUMBER)
    assert resp.read_sizes == [11]
    assert register.receipt_for(NUMBER) is None


def test_injected_get_enforces_max_response_bytes_post_read() -> None:
    limit = max(len(JE), len(AE))
    exact = ScbApiRegister(
        name="scb", get=FakeGet({JE_URL: JE, AE_URL: AE}), key=lambda: "k", max_response_bytes=limit
    )
    assert exact.lookup(NUMBER) is not None

    sleeps: list[float] = []
    je_get = FakeGet({JE_URL: JE, AE_URL: AE})
    je_too_small = ScbApiRegister(
        name="scb",
        get=je_get,
        key=lambda: "k",
        max_response_bytes=len(JE) - 1,
        sleep=sleeps.append,
    )
    with pytest.raises(RegisterError, match="exceeds"):
        je_too_small.lookup(NUMBER)
    assert je_too_small.receipt_for(NUMBER) is None
    assert len(je_get.calls) == 1 and sleeps == []

    # Oversized AE response fails post-read without storing receipts or caching.
    big_ae = b"[" + b" " * (len(JE) + 10) + b"]"
    ae_get = FakeGet({JE_URL: JE, AE_URL: big_ae})
    ae_too_small = ScbApiRegister(
        name="scb",
        get=ae_get,
        key=lambda: "k",
        max_response_bytes=len(JE),
        sleep=sleeps.append,
    )
    with pytest.raises(RegisterError, match="exceeds"):
        ae_too_small.lookup(NUMBER)
    assert ae_too_small.receipt_for(NUMBER, "founded") is None
    assert ae_too_small.receipt_for(NUMBER, "sites") is None
    assert len(ae_get.calls) == 2 and sleeps == []


def test_register_error_from_get_is_preserved_without_double_wrapping() -> None:
    original = RegisterError("response exceeds 10 bytes")
    sleeps: list[float] = []
    get_je = SequenceGet([original])
    reg_je = ScbApiRegister(name="scb", get=get_je, key=lambda: "k", sleep=sleeps.append)
    with pytest.raises(RegisterError) as info_je:
        reg_je.lookup(NUMBER)
    assert info_je.value is original
    assert sleeps == [] and len(get_je.calls) == 1

    # Also preserved when raised on the retry attempt.
    err503 = _TrackingHTTPError(503)
    get_retry = SequenceGet([err503, original])
    reg_retry = ScbApiRegister(
        name="scb", get=get_retry, key=lambda: "k", retry_delay=0.1, sleep=sleeps.append
    )
    with pytest.raises(RegisterError) as info_retry:
        reg_retry.lookup(NUMBER)
    assert info_retry.value is original
    assert err503.closed is True and sleeps == [0.1] and len(get_retry.calls) == 2


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_je_transient_http_error_retries_once_and_succeeds(status: int) -> None:
    err = _TrackingHTTPError(status, url=JE_URL)
    get = SequenceGet([err, JE, AE])
    sleeps: list[float] = []
    register = ScbApiRegister(
        name="scb",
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
    assert get.calls == [(JE_URL, "k"), (JE_URL, "k"), (AE_URL, "k")]
    assert register.receipt_for(NUMBER, "founded") is not None
    assert register.receipt_for(NUMBER, "sites") is not None


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_ae_transient_http_error_retries_once_and_succeeds(status: int) -> None:
    err = _TrackingHTTPError(status, url=AE_URL)
    get = SequenceGet([JE, err, AE])
    sleeps: list[float] = []
    register = ScbApiRegister(
        name="scb",
        get=get,
        key=lambda: "k",
        clock=lambda: NOW,
        retry_delay=0.25,
        sleep=sleeps.append,
    )
    record = register.lookup(NUMBER)
    assert record is not None and record.sites == "Göteborg; Stockholm"
    assert err.closed is True
    assert sleeps == [0.25]
    assert get.calls == [(JE_URL, "k"), (AE_URL, "k"), (AE_URL, "k")]
    assert register.receipt_for(NUMBER, "sites") is not None


def test_transient_http_error_with_zero_retry_delay_skips_sleep() -> None:
    err = _TrackingHTTPError(503)
    get = SequenceGet([err, JE, AE])
    sleeps: list[float] = []
    register = ScbApiRegister(
        name="scb", get=get, key=lambda: "k", retry_delay=0.0, sleep=sleeps.append
    )
    assert register.lookup(NUMBER) is not None
    assert err.closed is True and sleeps == [] and len(get.calls) == 3


def test_je_transient_http_error_exhausted_closes_both_and_hides_key() -> None:
    secret = "super-secret-scb-key"
    err1 = _TrackingHTTPError(502, msg=f"bad gateway {secret}", url=JE_URL)
    err2 = _TrackingHTTPError(503, msg=f"unavailable {secret}", url=JE_URL)
    get = SequenceGet([err1, err2])
    sleeps: list[float] = []
    register = ScbApiRegister(
        name="scb", get=get, key=lambda: secret, retry_delay=0.5, sleep=sleeps.append
    )
    with pytest.raises(RegisterError, match="fetch failed") as info:
        register.lookup(NUMBER)
    assert secret not in str(info.value)
    assert err1.closed is True and err2.closed is True
    assert sleeps == [0.5] and len(get.calls) == 2
    assert register.receipt_for(NUMBER) is None


def test_ae_transient_http_error_exhausted_with_transport_error_hides_key() -> None:
    secret = "super-secret-scb-key"
    err1 = _TrackingHTTPError(429, msg=f"rate limited {secret}", url=AE_URL)
    err2 = http.client.RemoteDisconnected(f"closed {secret}")
    get = SequenceGet([JE, err1, err2])
    sleeps: list[float] = []
    register = ScbApiRegister(
        name="scb", get=get, key=lambda: secret, retry_delay=0.5, sleep=sleeps.append
    )
    with pytest.raises(RegisterError, match="fetch failed") as info:
        register.lookup(NUMBER)
    assert secret not in str(info.value)
    assert err1.closed is True
    assert sleeps == [0.5] and len(get.calls) == 3
    assert register.receipt_for(NUMBER, "founded") is None
    assert register.receipt_for(NUMBER, "sites") is None


@pytest.mark.parametrize("status", [400, 401, 403])
def test_non_transient_http_error_not_retried_and_closed(status: int) -> None:
    secret = "secret-scb-token"
    err_je = _TrackingHTTPError(status, msg=f"denied {secret}", url=JE_URL)
    get_je = SequenceGet([err_je, JE, AE])
    sleeps: list[float] = []
    reg_je = ScbApiRegister(
        name="scb", get=get_je, key=lambda: secret, retry_delay=0.5, sleep=sleeps.append
    )
    with pytest.raises(RegisterError, match="fetch failed") as info_je:
        reg_je.lookup(NUMBER)
    assert secret not in str(info_je.value)
    assert err_je.closed is True and sleeps == [] and len(get_je.calls) == 1

    err_ae = _TrackingHTTPError(status, msg=f"denied {secret}", url=AE_URL)
    get_ae = SequenceGet([JE, err_ae, AE])
    reg_ae = ScbApiRegister(
        name="scb", get=get_ae, key=lambda: secret, retry_delay=0.5, sleep=sleeps.append
    )
    with pytest.raises(RegisterError, match="fetch failed") as info_ae:
        reg_ae.lookup(NUMBER)
    assert secret not in str(info_ae.value)
    assert err_ae.closed is True and sleeps == [] and len(get_ae.calls) == 2


@pytest.mark.parametrize(
    "error",
    [
        OSError("connection reset"),
        http.client.IncompleteRead(b"x"),
        http.client.RemoteDisconnected("closed"),
    ],
)
def test_transport_errors_are_not_retried(error: Exception) -> None:
    sleeps: list[float] = []
    get_je = SequenceGet([error, JE, AE])
    reg_je = ScbApiRegister(
        name="scb", get=get_je, key=lambda: "k", retry_delay=0.5, sleep=sleeps.append
    )
    with pytest.raises(RegisterError, match="fetch failed"):
        reg_je.lookup(NUMBER)
    assert sleeps == [] and len(get_je.calls) == 1


def test_deeply_nested_json_recursion_error_maps_to_register_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_loads = json.loads

    def _boom_je(text: str) -> object:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(scb_api_module.json, "loads", _boom_je)
    reg_je = ScbApiRegister(name="scb", get=FakeGet({JE_URL: JE, AE_URL: AE}), key=lambda: "k")
    with pytest.raises(RegisterError, match="bad response"):
        reg_je.lookup(NUMBER)
    assert reg_je.receipt_for(NUMBER) is None

    calls = 0

    def _boom_ae(text: str) -> object:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RecursionError("maximum recursion depth exceeded")
        return real_loads(text)

    monkeypatch.setattr(scb_api_module.json, "loads", _boom_ae)
    reg_ae = ScbApiRegister(name="scb", get=FakeGet({JE_URL: JE, AE_URL: AE}), key=lambda: "k")
    with pytest.raises(RegisterError, match="bad workplace response"):
        reg_ae.lookup(NUMBER)
    assert reg_ae.receipt_for(NUMBER, "founded") is None
    assert reg_ae.receipt_for(NUMBER, "sites") is None
