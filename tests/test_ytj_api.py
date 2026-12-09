"""REGTIER-02 residuals: ``adapters.ytj_api`` error and cache paths with a fake transport; offline."""

from __future__ import annotations

from pathlib import Path

import pytest

from adapters.registers import RegisterError
from adapters.ytj_api import API, YtjApiRegister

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
    register = YtjApiRegister(name="r", get=FakeGet(body))
    with pytest.raises(RegisterError, match="bad response"):
        register.lookup(KEY)
    assert register.receipt_for(KEY) is None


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
