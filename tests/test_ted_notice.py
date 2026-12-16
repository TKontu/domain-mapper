"""TENDER-714: award notice files are read safely and say who signed. Invented notices only."""

from __future__ import annotations

import pytest

from adapters.ted_notice import TRANSIENT_STATUSES, NoticeFiles, own_host, parse_notice
from core.tender_match import MatchEntity, award_outcome
from tests.ted_notice_files import notice_xml

WINNER = MatchEntity(1, "Beta Words Oy", ("1111111-1",))
LOSER = MatchEntity(2, "Delta Phrase AB", ("2222222-2",))
MEMBER = MatchEntity(3, "Gamma Text AB", ("3333333-3",))
ORGS = {
    "ORG-1": ("Beta Words Oy", "FI11111111"),
    "ORG-2": ("Delta Phrase Ab", "2222222-2"),
    "ORG-3": ("Gamma Text Ab", "3333333-3"),
}
PARTIES = {"TPA-1": ["ORG-1", "ORG-3"], "TPA-2": ["ORG-2"]}


def outcome(raw: bytes, entity: MatchEntity, matched_by: str = "id") -> str:
    return award_outcome(parse_notice(raw), entity, matched_by)


def one_lot(contracts: list[list[str]]) -> bytes:
    tenders = {"TEN-1": ("TPA-1", "LOT-1"), "TEN-2": ("TPA-2", "LOT-1")}
    return notice_xml(ORGS, PARTIES, tenders, contracts)


@pytest.mark.parametrize("matched_by", ["id", "name"])
def test_winner_consortium_member_and_loser(matched_by: str) -> None:
    raw = one_lot([["TEN-1"]])
    assert outcome(raw, WINNER, matched_by) == "won"
    assert outcome(raw, MEMBER, matched_by) == "won"
    assert outcome(raw, LOSER, matched_by) == "lost"


def test_identifier_match_is_not_compared_by_name() -> None:
    namesake = MatchEntity(9, "Beta Words Oy", ("9999999-9",))
    assert outcome(one_lot([["TEN-1"]]), namesake, "id") == "not_known"
    assert outcome(one_lot([["TEN-1"]]), namesake, "name") == "won"


def test_two_lots() -> None:
    tenders = {
        "TEN-1": ("TPA-1", "LOT-1"),
        "TEN-2": ("TPA-2", "LOT-1"),
        "TEN-3": ("TPA-2", "LOT-2"),
    }
    both = notice_xml(ORGS, PARTIES, tenders, [["TEN-1"], ["TEN-3"]])
    assert outcome(both, WINNER) == "won"
    assert outcome(both, LOSER) == "won"  # lost lot 1, won lot 2


def test_contract_for_another_lot_only_is_not_known() -> None:
    tenders = {"TEN-1": ("TPA-1", "LOT-1"), "TEN-2": ("TPA-2", "LOT-2")}
    assert outcome(notice_xml(ORGS, PARTIES, tenders, [["TEN-1"]]), LOSER) == "not_known"


@pytest.mark.parametrize("contracts", [[], [[]], [["TEN-1"], []], [["TEN-1"], ["TEN-9"]]])
def test_no_or_unresolvable_contract_is_never_lost(contracts: list[list[str]]) -> None:
    assert outcome(one_lot(contracts), LOSER) == "not_known"


def test_signed_tender_without_party_is_not_known_for_others() -> None:
    tenders = {"TEN-1": ("TPA-9", "LOT-1"), "TEN-2": ("TPA-2", "LOT-1")}
    assert outcome(notice_xml(ORGS, PARTIES, tenders, [["TEN-1"]]), LOSER) == "not_known"


def test_provider_that_is_no_tenderer_is_not_known() -> None:
    assert outcome(one_lot([["TEN-1"]]), MatchEntity(7, "X", ("7777777-7",))) == "not_known"


ENTITY = b'<!DOCTYPE a [<!ENTITY x "xxxxxxxxxx"><!ENTITY y "&x;&x;&x;">]>'
EXTERNAL = b'<!DOCTYPE a [<!ENTITY x SYSTEM "file:///etc/hostname">]>'


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"not xml",
        b"<a><b></a>",
        b"<a/>",
        one_lot([["TEN-1"]])[:-30],
        ENTITY + one_lot([["TEN-1"]]),
        EXTERNAL + one_lot([["TEN-1"]]),
        b'<?xml version="1.0" encoding="no-such"?><a/>',
        b"<a>" * 5000 + b"</a>" * 5000,
    ],
)
def test_broken_or_unsafe_file_is_unreadable(raw: bytes) -> None:
    assert parse_notice(raw) is None
    assert outcome(raw, WINNER) == "not_known"


class Files:
    def __init__(self, *answers: tuple[int, bytes] | Exception) -> None:
        self.answers = list(answers)
        self.urls: list[str] = []

    def __call__(self, url: str) -> tuple[int, bytes]:
        self.urls.append(url)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer


GOOD = one_lot([["TEN-1"]])


def test_read_asks_the_service_paced() -> None:
    files, waits = Files((200, GOOD)), []
    reader = NoticeFiles(files, sleep=waits.append)
    assert reader.read("100001-2026") is not None
    assert reader.read("100002-2026") is not None
    assert files.urls[0] == "https://ted.europa.eu/en/notice/100001-2026/xml"
    assert len(waits) == 2 and min(waits) >= 1.0


@pytest.mark.parametrize("notice_id", ["", "../x-2026", "1-2026/../..", "1-2026\n", "١-2026"])
def test_bad_notice_id_is_not_requested(notice_id: str) -> None:
    files = Files((200, GOOD))
    assert NoticeFiles(files, sleep=lambda _s: None).read(notice_id) is None
    assert files.urls == []


def test_missing_oversized_and_failing_files_are_unreadable() -> None:
    files = Files((404, b""), (200, GOOD), OSError("down"))
    reader = NoticeFiles(files, sleep=lambda _s: None, max_bytes=len(GOOD) - 1)
    assert [reader.read(f"{n}-2026") for n in range(1, 4)] == [None, None, None]


def test_rate_limit_is_retried_with_backoff() -> None:
    files, waits = Files((429, b""), (200, GOOD)), []
    assert NoticeFiles(files, sleep=waits.append).read("1-2026") is not None
    assert waits[1] > waits[0]


def test_requests_are_bounded_per_run() -> None:
    files = Files((200, GOOD))
    reader = NoticeFiles(files, sleep=lambda _s: None, max_requests=2)
    assert [reader.read(f"{n}-2026") is not None for n in range(1, 5)] == [True, True, False, False]
    assert reader.requests == len(files.urls) == 2


def test_dead_service_stops_the_reading() -> None:
    files = Files(OSError("down"))
    reader = NoticeFiles(files, sleep=lambda _s: None)
    assert all(reader.read(f"{n}-2026") is None for n in range(1, 50))
    assert len(files.urls) == 5


def test_own_host() -> None:
    assert own_host("https://ted.europa.eu/en/notice/1-2026/xml")
    for url in (
        "http://ted.europa.eu/x",
        "https://ted.europa.eu.example.org/x",
        "https://u@ted.europa.eu/x",
        "https://ted.europa.eu:8443/x",
        "https://example.org/ted.europa.eu",
    ):
        assert not own_host(url)


# AD-764B: strict constructor validation, full transient HTTP retry with doubling backoff,
# and RecursionError guard in parse_notice.


def test_transient_statuses_constant() -> None:
    assert TRANSIENT_STATUSES == frozenset({408, 429, 500, 502, 503, 504})


@pytest.mark.parametrize(
    "kwargs",
    [
        {"max_bytes": 0},
        {"max_bytes": -1},
        {"max_bytes": True},
        {"max_bytes": False},
        {"max_bytes": 1.5},
        {"max_requests": 0},
        {"max_requests": -1},
        {"max_requests": True},
        {"max_requests": False},
        {"max_requests": 1.5},
        {"max_failures": 0},
        {"max_failures": -1},
        {"max_failures": True},
        {"max_failures": False},
        {"max_failures": 1.5},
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
def test_constructor_rejects_invalid_numeric_parameters(kwargs: dict[str, object]) -> None:
    files = Files((200, GOOD))
    with pytest.raises(ValueError):
        NoticeFiles(files, **kwargs)  # type: ignore[arg-type]


def test_constructor_accepts_boundary_values() -> None:
    files = Files((200, GOOD))
    reader = NoticeFiles(
        files,
        sleep=lambda _s: None,
        max_bytes=1,
        max_requests=1,
        max_failures=1,
        max_retries=0,
        pace=0,
        backoff=0,
    )
    assert reader.read("1-2026") is None
    assert reader.requests == 1


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_transient_status_retried_with_doubling_backoff(status: int) -> None:
    files, waits = Files((status, b""), (status, b""), (200, GOOD)), []
    reader = NoticeFiles(files, sleep=waits.append, pace=1.0, backoff=2.0, max_retries=3)
    assert reader.read("1-2026") is not None
    assert reader.requests == 3
    assert waits == [1.0, 2.0, 4.0]


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_transient_retry_exhaustion_increments_failures_and_trips_max_failures(status: int) -> None:
    files, waits = Files((status, b"")), []
    reader = NoticeFiles(
        files,
        sleep=waits.append,
        pace=0.5,
        backoff=1.0,
        max_retries=2,
        max_failures=2,
    )
    assert reader.read("1-2026") is None
    assert reader.read("2-2026") is None
    assert reader.read("3-2026") is None
    assert reader.requests == 6
    assert len(files.urls) == 6
    assert waits == [0.5, 1.0, 2.0, 0.5, 1.0, 2.0]


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_non_transient_4xx_not_retried_and_resets_failures(status: int) -> None:
    files, waits = Files(OSError("blip"), (status, b""), OSError("blip"), (200, GOOD)), []
    reader = NoticeFiles(
        files,
        sleep=waits.append,
        pace=0.5,
        backoff=2.0,
        max_retries=3,
        max_failures=2,
    )
    assert reader.read("1-2026") is None
    assert reader.read("2-2026") is None
    assert reader.read("3-2026") is None
    assert reader.read("4-2026") is not None
    assert reader.requests == 4
    assert waits == [0.5, 0.5, 0.5, 0.5]


@pytest.mark.parametrize("status", [501, 505])
def test_non_transient_5xx_not_retried_and_increments_failures(status: int) -> None:
    files, waits = Files((status, b"")), []
    reader = NoticeFiles(
        files,
        sleep=waits.append,
        pace=0.5,
        backoff=2.0,
        max_retries=3,
        max_failures=2,
    )
    assert reader.read("1-2026") is None
    assert reader.read("2-2026") is None
    assert reader.read("3-2026") is None
    assert reader.requests == 2
    assert waits == [0.5, 0.5]


def test_max_retries_zero_does_not_retry_transient_status() -> None:
    files, waits = Files((503, b""), (200, GOOD)), []
    reader = NoticeFiles(
        files,
        sleep=waits.append,
        pace=0.5,
        backoff=2.0,
        max_retries=0,
        max_failures=1,
    )
    assert reader.read("1-2026") is None
    assert reader.read("2-2026") is None
    assert reader.requests == 1
    assert waits == [0.5]


def test_max_requests_respected_mid_retry() -> None:
    files, waits = Files((503, b"")), []
    reader = NoticeFiles(
        files,
        sleep=waits.append,
        pace=1.0,
        backoff=2.0,
        max_retries=3,
        max_requests=2,
    )
    assert reader.read("1-2026") is None
    assert reader.read("2-2026") is None
    assert reader.requests == 2
    assert len(files.urls) == 2
    assert waits == [1.0, 2.0]


def test_parse_notice_catches_recursion_error(monkeypatch: pytest.MonkeyPatch) -> None:
    def _boom(_raw: bytes) -> object:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr("adapters.ted_notice._tree", _boom)
    assert parse_notice(GOOD) is None
