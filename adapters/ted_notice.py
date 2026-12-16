"""Award notice files of the EU notice service: who tendered, and whose tender was signed.

The search API's ``winner-identifier`` also lists losing bidders (docs/runs/TENDER-713.md), so
the winner is read from the notice file (eForms XML): settled contract -> lot tender -> tendering
party -> organisation. :class:`NoticeFiles` fetches one file at a time through an injected
transport; :func:`parse_notice` turns it into :class:`NoticeTenders`, which
:func:`core.tender_match.award_outcome` judges.

Safety: the URL is built from a checked notice id on :data:`HOST`, and :func:`own_host` is the
redirect rule for the real transport. Files over ``max_bytes`` are refused. Any document type
declaration is refused, so no entity can be declared, fetched or expanded; nesting is bounded.
Requests are paced and bounded per run (:data:`MAX_REQUESTS`), and reading stops after
:data:`MAX_FAILURES` requests in a row without an answer. Everything unreadable is ``None``.

Production caller: ``landscape tender-match`` (:func:`app.cli.run_tender_match`).
"""

from __future__ import annotations

import math
import re
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlsplit
from xml.etree.ElementTree import Element, TreeBuilder
from xml.parsers import expat

HOST: Final = "ted.europa.eu"
MAX_BYTES: Final = 10_000_000
MAX_DEPTH: Final = 200
MAX_REQUESTS: Final = 500
MAX_FAILURES: Final = 5
MAX_RETRIES: Final = 3
PACE_SECONDS: Final = 1.0
BACKOFF_SECONDS: Final = 5.0
TRANSIENT_STATUSES: Final = frozenset({408, 429, 500, 502, 503, 504})
_NOTICE_ID = re.compile(r"[0-9]{1,12}-[0-9]{4}")

NoticeTransport = Callable[[str], tuple[int, bytes]]
"""GET one URL; returns the status and at most ``MAX_BYTES + 1`` body bytes."""


@dataclass(frozen=True)
class Bidder:
    """One organisation behind a tender, as the notice file names it."""

    names: tuple[str, ...]
    identifiers: tuple[str, ...]


@dataclass(frozen=True)
class Tender:
    """One lot tender: its lots, every member of the tendering party, and whether it is signed."""

    lots: tuple[str, ...]
    bidders: tuple[Bidder, ...]
    signed: bool


@dataclass(frozen=True)
class NoticeTenders:
    """The tenders of one notice; ``complete`` when every signed contract names its parties."""

    tenders: tuple[Tender, ...]
    complete: bool


class _Unreadable(ValueError):
    """The file is unsafe, broken or not a resolvable award notice."""


def own_host(url: str) -> bool:
    """True for an https URL on the service's own host (no user, no port)."""
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.netloc == HOST


def _tree(raw: bytes) -> Element:
    """Parse ``raw``; refuse every document type declaration and deep nesting."""
    builder = TreeBuilder()
    parser = expat.ParserCreate(namespace_separator="}")
    depth = 0

    def start(tag: str, attrs: dict[str, str]) -> None:
        nonlocal depth
        depth += 1
        if depth > MAX_DEPTH:
            raise _Unreadable("nested too deeply")
        builder.start(tag, attrs)

    def end(tag: str) -> None:
        nonlocal depth
        depth -= 1
        builder.end(tag)

    def doctype(*_args: object) -> None:
        raise _Unreadable("document type declaration refused")

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = builder.data
    parser.StartDoctypeDeclHandler = doctype
    parser.Parse(raw, True)
    return builder.close()


def _local(element: Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _children(elements: Iterable[Element], *path: str) -> list[Element]:
    """Elements reached by child names (namespace ignored) from ``elements``."""
    current = list(elements)
    for name in path:
        current = [child for e in current for child in e if _local(child) == name]
    return current


def _texts(element: Element, *path: str) -> tuple[str, ...]:
    found = ((e.text or "").strip() for e in _children([element], *path))
    return tuple(t for t in found if t)


def _by_id(elements: Iterable[Element], *path: str) -> dict[str, Element]:
    """Elements by their one id; a missing or repeated id makes the notice unresolvable."""
    out: dict[str, Element] = {}
    for element in elements:
        ids = _texts(element, *path)
        if len(ids) != 1 or ids[0] in out:
            raise _Unreadable("missing or repeated id")
        out[ids[0]] = element
    return out


def _tenders(root: Element) -> NoticeTenders:
    results = [e for e in root.iter() if _local(e) == "NoticeResult"]
    if len(results) != 1:
        raise _Unreadable("no single notice result")
    companies = _by_id(
        (c for o in root.iter() if _local(o) == "Organization" for c in _children([o], "Company")),
        "PartyIdentification",
        "ID",
    )
    bidders = {
        i: Bidder(_texts(c, "PartyName", "Name"), _texts(c, "PartyLegalEntity", "CompanyID"))
        for i, c in companies.items()
    }
    parties = _by_id(_children(results, "TenderingParty"), "ID")
    lot_tenders = _by_id(_children(results, "LotTender"), "ID")
    signed: set[str] = set()
    complete = True
    for contract in _children(results, "SettledContract"):
        refs = _texts(contract, "LotTender", "ID")
        signed.update(refs)
        complete = complete and bool(refs) and all(r in lot_tenders for r in refs)
    tenders: list[Tender] = []
    for tender_id, element in lot_tenders.items():
        members = [
            m
            for p in _texts(element, "TenderingParty", "ID")
            for m in (_texts(parties[p], "Tenderer", "ID") if p in parties else ("",))
        ]
        if tender_id in signed and not (members and all(m in bidders for m in members)):
            complete = False
        tenders.append(
            Tender(
                lots=_texts(element, "TenderLot", "ID"),
                bidders=tuple(bidders[m] for m in members if m in bidders),
                signed=tender_id in signed,
            )
        )
    return NoticeTenders(tuple(tenders), complete)


def _require_positive_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _require_non_negative_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


def _require_non_negative_seconds(value: object, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError(f"{name} must be a finite number of seconds >= 0")
    return float(value)


def parse_notice(raw: bytes) -> NoticeTenders | None:
    """Read the tenders of one award notice file; ``None`` when broken, unsafe or unresolvable."""
    try:
        return _tenders(_tree(raw))
    except (expat.ExpatError, LookupError, ValueError, AssertionError, RecursionError):
        return None


class NoticeFiles:
    """Reads notice files one at a time: paced, size-bounded and bounded in number."""

    def __init__(
        self,
        transport: NoticeTransport,
        *,
        sleep: Callable[[float], None] | None = None,
        max_bytes: int = MAX_BYTES,
        max_requests: int = MAX_REQUESTS,
        pace: float = PACE_SECONDS,
        backoff: float = BACKOFF_SECONDS,
        max_retries: int = MAX_RETRIES,
        max_failures: int = MAX_FAILURES,
    ) -> None:
        self._transport = transport
        self._sleep = sleep if sleep is not None else time.sleep
        self._max_bytes = _require_positive_int(max_bytes, "max_bytes")
        self._max_requests = _require_positive_int(max_requests, "max_requests")
        self._pace = _require_non_negative_seconds(pace, "pace")
        self._backoff = _require_non_negative_seconds(backoff, "backoff")
        self._max_retries = _require_non_negative_int(max_retries, "max_retries")
        self._max_failures = _require_positive_int(max_failures, "max_failures")
        self._failures = 0
        self.requests = 0

    def _get(self, url: str) -> bytes | None:
        for attempt in range(self._max_retries + 1):
            if self.requests >= self._max_requests or self._failures >= self._max_failures:
                return None
            self._sleep(self._backoff * 2 ** (attempt - 1) if attempt else self._pace)
            self.requests += 1
            try:
                status, raw = self._transport(url)
            except Exception:  # noqa: BLE001 - any transport error leaves the notice unread
                self._failures += 1
                return None
            if status in TRANSIENT_STATUSES:
                continue
            self._failures = self._failures + 1 if status >= 500 else 0
            return raw if status == 200 and len(raw) <= self._max_bytes else None
        self._failures += 1
        return None

    def read(self, notice_id: str) -> NoticeTenders | None:
        """Fetch and parse one notice file; ``None`` when it cannot be had or read."""
        if _NOTICE_ID.fullmatch(notice_id) is None:
            return None
        raw = self._get(f"https://{HOST}/en/notice/{notice_id}/xml")
        return None if raw is None else parse_notice(raw)
