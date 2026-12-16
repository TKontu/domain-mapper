"""Search a public certificate database by holder name, politely and with receipts (CERT-715).

The database is declared in the private scope pack, never here: a ``sources.yaml`` entry with
adapter ``certificate_search`` whose ``params`` are a :class:`SearchSpec`. Two kinds are known:

* ``search``: one JSON ``POST`` per query; the name goes into ``query_field`` next to the fixed
  ``body``. ``page_size`` is the most hits the site shows; an answer that may have been cut
  (``page_size`` reached, ``total`` above the hits shown, ``more`` set) has ``complete`` False.
* ``list``: the site serves its whole register as one JSON answer, read once by ``GET``. Only the
  mapped ``fields`` are stored, so contact persons in such a register are never kept.

``items``, ``total`` and ``more`` are dotted paths into the answer, ``expect`` holds paths with
the value they must have, ``fields`` maps :class:`Certificate` fields to item keys (``holder`` is
required), and ``constants`` fills fields the site does not state per hit.

Rules, all per :class:`CertificateSearch` object (one source, one run):

* robots.txt is read first with this client's own name. The search is refused when the file bars
  the address or cannot be read, other than by a 404 (stricter than the crawl policy, which
  takes any 4xx as "no robots.txt"). A wildcard rule of any group counts too.
* requests are at least :data:`MIN_DELAY_S` apart (longer with a ``Crawl-delay``) and at most
  ``max_requests`` (never above :data:`MAX_REQUESTS`), robots.txt included.
* the first failure (refusal, changed layout, oversized answer, spent budget) raises
  :class:`CertificateSearchError` and stops the source: no later lookup sends anything.
* an answer whose layout does not match the declaration fails; it never reads as "no hit".

A source only lists its own certificates, so an empty answer means "not found in this source".
The transports are injected and do not follow redirects. Memory: one answer per distinct query
(``search``) or one per source (``list``), each at most ``max_bytes``.

Production caller: ``landscape certificate-lookup`` (:func:`app.cli.run_certificate_lookup`).
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from http.client import HTTPException
from typing import Any, Final, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from adapters.crawl_policy import MAX_ROBOTS_BYTES, RobotsFetch, RobotsPolicy
from adapters.fetcher import FetchError
from adapters.firecrawl import Transport
from adapters.registers import RegisterError

USER_AGENT: Final = "certificate-lookup/1.0 (automated)"
MIN_DELAY_S: Final = 2.0
MAX_REQUESTS: Final = 80
MIN_QUERY: Final = 3
TIMEOUT_S: Final = 60.0
CERTIFICATE_FIELDS: Final = (
    "holder", "standard", "number", "scope", "status", "valid_from", "valid_to", "site", "country",
)  # fmt: skip

Relation = Literal["match", "near", "other"]


class CertificateSearchError(RegisterError):
    """The source refused, changed its layout or spent its budget; it is stopped for this run."""


class SearchSpec(BaseModel):
    """How one declared certificate database is asked and how its answer is read."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: Literal["search", "list"]
    url: str
    fields: dict[str, str]
    query_field: str | None = None
    body: dict[str, Any] = Field(default_factory=dict)
    items: str = ""
    page_size: int | None = Field(default=None, ge=1)
    total: str | None = None
    more: str | None = None
    expect: dict[str, Any] = Field(default_factory=dict)
    constants: dict[str, str] = Field(default_factory=dict)
    max_bytes: int = Field(default=2_000_000, ge=1, le=50_000_000)
    max_requests: int = Field(default=MAX_REQUESTS, ge=1, le=MAX_REQUESTS)

    @field_validator("page_size", "max_bytes", "max_requests", mode="before")
    @classmethod
    def _no_bool(cls, value: object) -> object:
        if isinstance(value, bool):
            raise ValueError("must be an integer, not a boolean")
        return value

    @field_validator("url")
    @classmethod
    def _https(cls, url: str) -> str:
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            raise ValueError("url must be an https address")
        return url

    @model_validator(mode="after")
    def _consistent(self) -> SearchSpec:
        unknown = sorted({*self.fields, *self.constants} - set(CERTIFICATE_FIELDS))
        if unknown:
            raise ValueError(f"unknown certificate field: {', '.join(unknown)}")
        if "holder" not in self.fields:
            raise ValueError("fields must map holder")
        if self.kind == "search" and (not self.query_field or self.page_size is None):
            raise ValueError("kind search needs query_field and page_size")
        return self


@dataclass(frozen=True)
class Certificate:
    """One listed certificate, every value as the source writes it; None when it states none."""

    holder: str
    standard: str | None = None
    number: str | None = None
    scope: str | None = None
    status: str | None = None
    valid_from: str | None = None
    valid_to: str | None = None
    site: str | None = None
    country: str | None = None


@dataclass(frozen=True)
class SearchAnswer:
    """One answer: where and when it was read, the bytes to store and what they list."""

    url: str
    fetched_utc: datetime
    status: int
    raw_sha256: str
    stored: bytes
    sha256: str  # of ``stored``; equals ``raw_sha256`` for kind ``search``
    certificates: tuple[Certificate, ...]
    complete: bool


def query_text(name: str, legal_forms: Collection[str]) -> str:
    """``name`` as typed into a search field: no bracketed part, no outer legal form."""
    words = re.sub(r"\([^)]*\)", " ", name).split()

    def form(word: str) -> bool:
        return re.sub(r"[^\w]+", "", word).casefold() in legal_forms

    while len(words) > 1 and form(words[-1]):
        words.pop()
    while len(words) > 1 and form(words[0]):
        words.pop(0)
    return " ".join(words).strip(" ,;")


def _forms(name: str, legal_forms: Collection[str]) -> set[str]:
    words = re.sub(r"[^\w]+", " ", re.sub(r"\([^)]*\)", " ", name)).casefold().split()
    ends = {words[0], words[-1]} if len(words) > 1 else set()
    return {"ltd" if w == "limited" else w for w in ends if w in legal_forms}


def name_relation(
    holder: str, name: str, fold: Callable[[str], str], legal_forms: Collection[str]
) -> Relation:
    """``match`` when both fold to the same name, ``near`` when one's words include the other's.

    The fold drops the legal form, so two stated and different forms (``X Ltd``, ``X Oy``) are
    ``near`` only: they are two companies.
    """
    a, b = fold(holder), fold(name)
    if not a or not b:
        return "other"
    if a == b:
        forms = _forms(holder, legal_forms), _forms(name, legal_forms)
        return "match" if not all(forms) or forms[0] & forms[1] else "near"
    left, right = set(a.split()), set(b.split())
    return "near" if left <= right or right <= left else "other"


def _at(answer: object, path: str) -> object:
    for key in path.split(".") if path else ():
        if not isinstance(answer, dict) or key not in answer:
            raise ValueError(f"no {path!r} in the answer")
        answer = answer[key]
    return answer


def _text(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError(f"a mapped field is a {type(value).__name__}, not text")
    return str(value).strip() or None


def _wildcard_bars(robots: str, url: str) -> bool:
    """True when a ``Disallow`` with ``*`` or ``$`` (unknown to the stdlib parser) matches."""
    parts = urlsplit(url)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    for line in robots.splitlines():
        field, _, value = line.partition("#")[0].partition(":")
        rule = value.strip()
        if field.strip().lower() != "disallow" or not ("*" in rule or rule.endswith("$")):
            continue
        collapsed = re.sub(r"\*+", "*", rule.removesuffix("$"))
        pattern = re.escape(collapsed).replace(r"\*", ".*")
        if re.match(pattern + ("$" if rule.endswith("$") else ""), path):
            return True
    return False


class CertificateSearch:
    """One declared certificate database, asked by holder name."""

    def __init__(
        self,
        *,
        name: str,
        spec: SearchSpec,
        post: Transport,
        get: Callable[[str], tuple[int, bytes]],
        robots: RobotsFetch,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if not isinstance(name, str) or not name.strip():
            raise ValueError("source name must be a non-blank string")
        self.name = name
        self.requests = 0
        self._spec = spec
        self._post = post
        self._get = get
        self._robots = robots
        self._clock = clock
        self._sleep = sleep
        self._monotonic = monotonic
        self._last: float | None = None
        self._delay = MIN_DELAY_S
        self._robots_body = ""
        self._cleared = False
        self._stopped: str | None = None
        self._answers: dict[str, SearchAnswer] = {}

    def lookup(self, query: str) -> SearchAnswer:
        """The source's answer for ``query``; a repeated query sends nothing."""
        text = " ".join(query.split())
        if len(text) < MIN_QUERY:
            raise ValueError(f"a query needs at least {MIN_QUERY} characters")
        key = text if self._spec.kind == "search" else ""
        if key not in self._answers:
            if self._stopped is not None:
                raise CertificateSearchError(f"source {self.name}: stopped: {self._stopped}")
            try:
                self._clear_robots()
                self._answers[key] = self._ask(text)
            except (ValueError, OSError, HTTPException) as exc:
                # a transport error may carry the address: only its type is told
                bare = isinstance(exc, OSError | FetchError | HTTPException)
                self._stopped = type(exc).__name__ if bare else str(exc)
                raise CertificateSearchError(f"source {self.name}: {self._stopped}") from exc
        return self._answers[key]

    def _pace(self) -> None:
        if self.requests >= self._spec.max_requests:
            raise ValueError(f"request budget of {self._spec.max_requests} spent")
        if self._last is not None:
            wait = self._last + self._delay - self._monotonic()
            if wait > 0:
                self._sleep(wait)
        self.requests += 1
        self._last = self._monotonic()

    def _fetch_robots(self, url: str) -> tuple[int, bytes, str | None]:
        self._pace()
        response = self._robots(url)
        status, body = response[0], response[1]
        if 400 <= status < 500 and status != 404:
            raise OSError("robots.txt refused")  # the policy would read this as "no robots.txt"
        self._robots_body = bytes(body[:MAX_ROBOTS_BYTES]).decode("utf-8", errors="replace")
        return status, body, response[2] if len(response) > 2 else None

    def _clear_robots(self) -> None:
        if self._cleared:
            return
        policy = RobotsPolicy(self._fetch_robots, USER_AGENT)
        url = self._spec.url
        if not policy.allowed(url) or _wildcard_bars(self._robots_body, url):
            raise ValueError("robots.txt bars the search or cannot be read")
        self._delay = max(MIN_DELAY_S, policy.crawl_delay(url) or 0.0)
        self._cleared = True

    def _ask(self, query: str) -> SearchAnswer:
        spec = self._spec
        self._pace()
        fetched = self._clock()
        if spec.query_field is not None and spec.kind == "search":
            body = json.dumps({**spec.body, spec.query_field: query}).encode()
            headers = {"User-Agent": USER_AGENT, "Content-Type": "application/json"}
            status, raw = self._post(spec.url, body, headers)
        else:
            status, raw = self._get(spec.url)
        if status != 200:
            raise ValueError(f"the site answered {status}")
        if len(raw) > spec.max_bytes:
            raise ValueError(f"answer exceeds {spec.max_bytes} bytes")
        certificates, complete, kept = self._read(raw)
        stored = raw if spec.kind == "search" else json.dumps(kept, ensure_ascii=False).encode()
        return SearchAnswer(
            url=spec.url, fetched_utc=fetched, status=status,
            raw_sha256=hashlib.sha256(raw).hexdigest(), stored=stored,
            sha256=hashlib.sha256(stored).hexdigest(), certificates=certificates,
            complete=complete,
        )  # fmt: skip

    def _read(self, raw: bytes) -> tuple[tuple[Certificate, ...], bool, list[dict[str, object]]]:
        """Parse an answer; anything the declaration does not describe raises ValueError."""
        spec = self._spec
        try:
            answer = json.loads(raw)
        except RecursionError as exc:
            raise ValueError("the answer is nested too deeply") from exc
        except ValueError as exc:
            raise ValueError("the answer is not JSON (refusal page or changed layout)") from exc
        for path, wanted in spec.expect.items():
            if _at(answer, path) != wanted:
                raise ValueError(f"{path!r} is not {wanted!r}")
        rows = _at(answer, spec.items)
        if not isinstance(rows, list):
            raise ValueError(f"{spec.items!r} is not a list")
        certificates: list[Certificate] = []
        kept: list[dict[str, object]] = []
        for row in rows:
            missing = [k for k in spec.fields.values() if not isinstance(row, dict) or k not in row]
            if missing:
                raise ValueError(f"a hit has no {', '.join(missing)}")
            kept.append({key: row[key] for key in spec.fields.values()})
            values = {field: _text(row[key]) for field, key in spec.fields.items()}
            # some sites write "name, newline, place" into the holder field
            holder, _, place = (values.pop("holder") or "").partition("\n")
            if not holder.strip():
                raise ValueError("a hit has no holder name")
            if place.strip() and not values.get("site"):
                values["site"] = place.strip()
            certificates.append(Certificate(holder=holder.strip(), **{**spec.constants, **values}))
        shown = len(certificates)
        total = _at(answer, spec.total) if spec.total is not None else shown
        if isinstance(total, bool) or not isinstance(total, int) or (total > 0) != (shown > 0):
            raise ValueError(f"the answer counts {total!r} hits and shows {shown}")
        if spec.kind == "list" and not certificates:
            raise ValueError("the register is empty")
        more = bool(_at(answer, spec.more)) if spec.more is not None else False
        cut = spec.page_size is not None and shown >= spec.page_size
        return tuple(certificates), not (more or cut or total > shown), kept
