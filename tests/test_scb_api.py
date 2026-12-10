"""SE01-PREP: ``adapters.scb_api`` with a fake transport and OpenAPI-shaped fixtures; offline."""

from __future__ import annotations

import hashlib
import http.client
import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from adapters.registers import RegisterError
from adapters.scb_api import API, DELAY_S, KEY_ENV, ScbApiRegister, normalise_orgnr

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
