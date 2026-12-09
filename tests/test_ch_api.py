"""UK01-PREP: ``adapters.ch_api`` with a fake transport and a docs-shaped fixture; offline."""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from adapters.ch_api import API, DELAY_S, KEY_ENV, ChApiRegister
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


def test_pacing_is_600_per_five_minutes() -> None:
    assert 300 / DELAY_S == 600
