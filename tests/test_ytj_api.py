"""``adapters.ytj_api`` error, cache, size-cap, retry and parser hardening tests; offline."""

from __future__ import annotations

import io
import math
import urllib.error
from http.client import HTTPMessage
from pathlib import Path

import pytest

from adapters import ytj_api
from adapters.registers import RegisterError
from adapters.ytj_api import (
    API,
    DEFAULT_RETRY_DELAY_S,
    MAX_RESPONSE_BYTES,
    TRANSIENT_STATUSES,
    YtjApiRegister,
    _http_get,
)

BODY = (Path(__file__).parent / "fixtures" / "ytj_v3" / "0000001-9.json").read_bytes()
KEY = "0000001-9"


class FakeGet:
    def __init__(self, result: bytes | Exception) -> None:
        self.result = result
        self.urls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class SequenceGet:
    def __init__(self, outcomes: list[bytes | Exception]) -> None:
        self._outcomes = list(outcomes)
        self.urls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.urls.append(url)
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class _TrackingHTTPError(urllib.error.HTTPError):
    def __init__(self, code: int) -> None:
        super().__init__(API + KEY, code, f"HTTP {code}", HTTPMessage(), io.BytesIO(b"err"))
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


def test_http_error_raises_register_error_and_is_not_cached() -> None:
    get = FakeGet(OSError("HTTP Error 503"))
    register = YtjApiRegister(name="r", get=get)
    with pytest.raises(RegisterError, match="fetch failed"):
        register.lookup(KEY)
    with pytest.raises(RegisterError):
        register.lookup(KEY)
    assert len(get.urls) == 2 and register.receipt_for(KEY) is None


@pytest.mark.parametrize(
    "body", [b"<html>not json</html>", b"\xff\xfe", b"[1, 2]", b'{"companies": [1]}']
)
def test_malformed_body_raises_register_error(body: bytes) -> None:
    sleeps: list[float] = []
    get = FakeGet(body)
    register = YtjApiRegister(name="r", get=get, sleep=sleeps.append)
    with pytest.raises(RegisterError, match="bad response"):
        register.lookup(KEY)
    assert register.receipt_for(KEY) is None
    assert get.urls == [API + KEY] and sleeps == []


def test_not_found_entity_is_none_without_receipt_and_cached() -> None:
    get = FakeGet(b'{"companies": []}')
    register = YtjApiRegister(name="r", get=get)
    assert register.lookup(KEY) is None
    assert register.lookup(KEY) is None
    assert get.urls == [API + KEY] and register.receipt_for(KEY) is None


def test_cache_miss_fetches_once_then_hit_makes_no_second_request() -> None:
    get = FakeGet(BODY)
    register = YtjApiRegister(name="r", get=get)
    first = register.lookup(KEY)
    assert first is not None and first.register_id == KEY
    assert register.lookup(KEY) is first
    assert get.urls == [API + KEY]
    assert register.receipt_for(KEY) is not None


def test_offline_never_fetches_and_reports_what_would_be_fetched() -> None:
    get = FakeGet(BODY)
    register = YtjApiRegister(name="r", get=get, offline=True)
    assert register.lookup(KEY) is None
    assert register.lookup(KEY) is None
    assert get.urls == [] and register.would_fetch == {KEY}


def test_constants_match_contract() -> None:
    assert MAX_RESPONSE_BYTES == 4 * 1024 * 1024
    assert DEFAULT_RETRY_DELAY_S == 1.0
    assert TRANSIENT_STATUSES == frozenset({408, 429, 500, 502, 503, 504})


@pytest.mark.parametrize("bad", [0, -1, True, False, 1.5, "10"])
def test_init_rejects_invalid_max_response_bytes(bad: object) -> None:
    with pytest.raises(ValueError, match="max_response_bytes"):
        YtjApiRegister(name="r", get=FakeGet(BODY), max_response_bytes=bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [-0.1, math.nan, math.inf, -math.inf, True, False, "1"])
def test_init_rejects_invalid_retry_delay(bad: object) -> None:
    with pytest.raises(ValueError, match="retry_delay"):
        YtjApiRegister(name="r", get=FakeGet(BODY), retry_delay=bad)  # type: ignore[arg-type]


def test_http_get_reads_bounded_bytes_and_rejects_oversized(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ytj_api.time, "sleep", lambda _: None)
    exact_resp = _FakeResponse(b"12345")
    monkeypatch.setattr(ytj_api.urllib.request, "urlopen", lambda req, timeout: exact_resp)
    assert _http_get("https://example.invalid/ok", max_bytes=5, _last=[0.0]) == b"12345"
    assert exact_resp.read_sizes == [6]

    over_resp = _FakeResponse(b"1234567890")
    monkeypatch.setattr(ytj_api.urllib.request, "urlopen", lambda req, timeout: over_resp)
    with pytest.raises(RegisterError, match="exceeds 5 bytes"):
        _http_get("https://example.invalid/big", max_bytes=5, _last=[0.0])
    assert over_resp.read_sizes == [6]


def test_http_get_closes_http_error_before_reraising(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ytj_api.time, "sleep", lambda _: None)
    err = _TrackingHTTPError(503)

    def _boom(req: object, timeout: float) -> object:
        raise err

    monkeypatch.setattr(ytj_api.urllib.request, "urlopen", _boom)
    with pytest.raises(urllib.error.HTTPError):
        _http_get("https://example.invalid/err", _last=[0.0])
    assert err.closed is True


def test_default_get_enforces_max_response_bytes_during_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(ytj_api.time, "sleep", lambda _: None)
    resp = _FakeResponse(b"x" * 20)
    monkeypatch.setattr(ytj_api.urllib.request, "urlopen", lambda req, timeout: resp)
    register = YtjApiRegister(name="r", max_response_bytes=10)
    with pytest.raises(RegisterError, match="exceeds 10 bytes"):
        register.lookup(KEY)
    assert resp.read_sizes == [11]
    assert register.receipt_for(KEY) is None


def test_injected_get_enforces_max_response_bytes_post_read() -> None:
    exact = YtjApiRegister(name="r", get=FakeGet(BODY), max_response_bytes=len(BODY))
    assert exact.lookup(KEY) is not None
    assert exact.receipt_for(KEY) is not None

    sleeps: list[float] = []
    get = FakeGet(BODY)
    too_small = YtjApiRegister(
        name="r", get=get, max_response_bytes=len(BODY) - 1, sleep=sleeps.append
    )
    with pytest.raises(RegisterError, match="exceeds"):
        too_small.lookup(KEY)
    assert too_small.receipt_for(KEY) is None
    assert get.urls == [API + KEY] and sleeps == []
    # Not cached: a second lookup attempts again.
    with pytest.raises(RegisterError, match="exceeds"):
        too_small.lookup(KEY)
    assert len(get.urls) == 2


@pytest.mark.parametrize("status", sorted(TRANSIENT_STATUSES))
def test_transient_http_error_retries_once_and_succeeds(status: int) -> None:
    err = _TrackingHTTPError(status)
    get = SequenceGet([err, BODY])
    sleeps: list[float] = []
    register = YtjApiRegister(name="r", get=get, retry_delay=0.25, sleep=sleeps.append)
    record = register.lookup(KEY)
    assert record is not None and record.register_id == KEY
    assert err.closed is True
    assert sleeps == [0.25]
    assert get.urls == [API + KEY, API + KEY]
    assert register.receipt_for(KEY) is not None


def test_transient_http_error_with_zero_retry_delay_skips_sleep() -> None:
    err = _TrackingHTTPError(503)
    get = SequenceGet([err, BODY])
    sleeps: list[float] = []
    register = YtjApiRegister(name="r", get=get, retry_delay=0.0, sleep=sleeps.append)
    record = register.lookup(KEY)
    assert record is not None
    assert err.closed is True
    assert sleeps == []
    assert len(get.urls) == 2


def test_transient_http_error_exhausted_after_one_retry_is_not_cached() -> None:
    err1 = _TrackingHTTPError(502)
    err2 = _TrackingHTTPError(503)
    get = SequenceGet([err1, err2])
    sleeps: list[float] = []
    register = YtjApiRegister(name="r", get=get, retry_delay=0.5, sleep=sleeps.append)
    with pytest.raises(RegisterError, match="fetch failed"):
        register.lookup(KEY)
    assert err1.closed is True and err2.closed is True
    assert sleeps == [0.5]
    assert len(get.urls) == 2
    assert register.receipt_for(KEY) is None


@pytest.mark.parametrize("status", [400, 404])
def test_non_transient_http_error_is_not_retried_and_closed(status: int) -> None:
    err = _TrackingHTTPError(status)
    get = SequenceGet([err, BODY])
    sleeps: list[float] = []
    register = YtjApiRegister(name="r", get=get, retry_delay=0.5, sleep=sleeps.append)
    with pytest.raises(RegisterError, match="fetch failed"):
        register.lookup(KEY)
    assert err.closed is True
    assert sleeps == []
    assert get.urls == [API + KEY]
    assert register.receipt_for(KEY) is None


def test_plain_os_error_is_not_retried() -> None:
    get = SequenceGet([OSError("connection reset"), BODY])
    sleeps: list[float] = []
    register = YtjApiRegister(name="r", get=get, retry_delay=0.5, sleep=sleeps.append)
    with pytest.raises(RegisterError, match="fetch failed"):
        register.lookup(KEY)
    assert sleeps == []
    assert get.urls == [API + KEY]


def test_register_error_from_get_is_preserved_without_double_wrapping() -> None:
    original = RegisterError("response exceeds 10 bytes")
    get = FakeGet(original)
    sleeps: list[float] = []
    register = YtjApiRegister(name="r", get=get, sleep=sleeps.append)
    with pytest.raises(RegisterError) as exc_info:
        register.lookup(KEY)
    assert exc_info.value is original
    assert sleeps == []
    assert get.urls == [API + KEY]
    assert register.receipt_for(KEY) is None


def test_deeply_nested_json_recursion_error_maps_to_register_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(text: str) -> object:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(ytj_api.json, "loads", _boom)
    sleeps: list[float] = []
    get = FakeGet(b"{}")
    register = YtjApiRegister(name="r", get=get, sleep=sleeps.append)
    with pytest.raises(RegisterError, match="bad response"):
        register.lookup(KEY)
    assert sleeps == []
    assert get.urls == [API + KEY]
    assert register.receipt_for(KEY) is None
