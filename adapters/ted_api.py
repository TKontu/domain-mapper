"""Tender-award adapter for the TED Search API v3 (EU Publications Office open data).

:class:`TedSearch` implements :class:`adapters.registers.TenderSource`: one anonymous
``POST https://api.ted.europa.eu/v3/notices/search`` per page with an expert query built by
:func:`build_query` (result notices, CPV codes, quoted full-text keywords, winner country,
publication date, optionally bounded by ``until``). User input never reaches the query
unescaped: CPV codes must be 8 digits (an optional ``-check`` digit is dropped), countries
must be ISO 3166 alpha-2/alpha-3 letters
(alpha-2 EU/EEA codes are mapped to TED's alpha-3), keywords lose quotes, backslashes and
brackets and are wrapped in double quotes.

``transport`` is an injected :data:`adapters.firecrawl.Transport` (tests pass a fake; the CLI
passes :func:`adapters.http_transport.make_post_transport`). Responses over ``max_bytes``, non-2xx
statuses and malformed JSON raise :class:`RegisterError`. Requests are paced ``pace`` seconds
apart across one instance, and transient HTTP statuses (:data:`TRANSIENT_STATUSES`: 408, 429, 500,
502, 503, 504) are retried up to ``max_retries`` times with doubling backoff (TEDM1-588: an unpaced
burst over FI+Nordic queries was rate-limited after ~10 pages).
Paging stops at ``limit`` awards, a short page, or ``max_pages``. Field and query names were
confirmed by a live run (docs/runs/TEDLIVE-581.md); TED repeats ``classification-cpv`` per lot,
so codes are de-duplicated. ``winner-identifier`` (national registration numbers, de-duplicated)
was confirmed by a public request in TMID-587. Despite its name it also lists losing bidders
(docs/runs/TENDER-713.md) and is not aligned with ``winner-name``: use it to find notices, and
:mod:`adapters.ted_notice` to learn who won.

Notices from before November 2023 carry no winner fields, so a winner filter skips them silently;
:meth:`TedSearch.older_notice_count` counts them.

Production callers: ``landscape tender-awards`` and ``landscape tender-match``
(:func:`app.cli.run_tender_awards`, :func:`app.cli.run_tender_match`).
"""

from __future__ import annotations

import json
import math
import re
import time
from collections.abc import Callable, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Final

from adapters.firecrawl import Transport
from adapters.registers import DEFAULT_LIMIT, RegisterError, TenderAward, _require_text

API: Final = "https://api.ted.europa.eu/v3/notices/search"
NOTICE_URL: Final = "https://ted.europa.eu/en/notice/-/detail/"
MAX_BYTES: Final = 5_000_000
PAGE_SIZE: Final = 50
MAX_PAGES: Final = 20
PACE_SECONDS: Final = 1.0
MAX_RETRIES: Final = 3
BACKOFF_SECONDS: Final = 5.0
TRANSIENT_STATUSES: Final = frozenset({408, 429, 500, 502, 503, 504})
LAST_WITHOUT_WINNER: Final = date(2023, 10, 31)
FIELDS: Final = (
    "publication-number",
    "notice-title",
    "buyer-name",
    "winner-name",
    "winner-identifier",
    "buyer-country",
    "classification-cpv",
    "publication-date",
    "total-value",
    "total-value-cur",
    "links",
)
_ALPHA2: Final = {
    "AT": "AUT", "BE": "BEL", "BG": "BGR", "HR": "HRV", "CY": "CYP", "CZ": "CZE", "DK": "DNK",
    "EE": "EST", "FI": "FIN", "FR": "FRA", "DE": "DEU", "GR": "GRC", "EL": "GRC", "HU": "HUN",
    "IE": "IRL", "IT": "ITA", "LV": "LVA", "LT": "LTU", "LU": "LUX", "MT": "MLT", "NL": "NLD",
    "PL": "POL", "PT": "PRT", "RO": "ROU", "SK": "SVK", "SI": "SVN", "ES": "ESP", "SE": "SWE",
    "NO": "NOR", "IS": "ISL", "LI": "LIE", "CH": "CHE", "GB": "GBR", "UK": "GBR",
}  # fmt: skip
_CPV = re.compile(r"(\d{8})(?:-\d)?")
_KEYWORD_DROP = re.compile(r'["\\()\[\]{}<>~]')


def _country(value: str) -> str:
    code = value.strip().upper()
    if re.fullmatch(r"[A-Z]{3}", code):
        return code
    if code in _ALPHA2:
        return _ALPHA2[code]
    raise RegisterError(f"unsupported country code: {value!r}")


def build_query(
    *,
    classification_codes: Sequence[str] = (),
    keywords: Sequence[str] = (),
    country: str | None = None,
    since: date | None = None,
    until: date | None = None,
    buyer_country: str | None = None,
) -> str:
    """Return a TED expert query for result (award) notices matching every given filter.

    ``country`` is the winner's country, ``buyer_country`` the buyer's.
    ``since`` and ``until`` bound the publication date inclusively (``until`` is optional).
    """
    parts = ["form-type IN (result)"]
    if classification_codes:
        codes = []
        for raw in classification_codes:
            match = _CPV.fullmatch(raw.strip())
            if match is None:
                raise RegisterError(f"invalid CPV code: {raw!r}")
            codes.append(match.group(1))
        parts.append(f"classification-cpv IN ({' '.join(codes)})")
    if keywords:
        terms = []
        for raw in keywords:
            text = " ".join(_KEYWORD_DROP.sub(" ", raw).split())
            if not text:
                raise RegisterError(f"empty keyword: {raw!r}")
            terms.append(f'"{text}"')
        parts.append(f"FT ~ ({' OR '.join(terms)})")
    if country is not None:
        parts.append(f"winner-country IN ({_country(country)})")
    if buyer_country is not None:
        parts.append(f"buyer-country IN ({_country(buyer_country)})")
    if since is not None:
        parts.append(f"publication-date>={since:%Y%m%d}")
    if until is not None:
        parts.append(f"publication-date<={until:%Y%m%d}")
    return " AND ".join(parts)


def _first(value: object) -> str | None:
    """First non-empty text of a TED value: str, list, or language map (English preferred)."""
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    if isinstance(value, list):
        for item in value:
            text = _first(item)
            if text:
                return text
        return None
    if isinstance(value, dict):
        for key in ("eng", "ENG", "en", *value.keys()):
            if key in value:
                text = _first(value[key])
                if text:
                    return text
    return None


def _all(value: object) -> tuple[str, ...]:
    """All non-empty texts of a TED value: str, list, or language map (English first)."""
    if isinstance(value, str):
        text = value.strip()
        return (text,) if text else ()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return (str(value),)
    if isinstance(value, list):
        return tuple(t for item in value for t in _all(item))
    if isinstance(value, dict):
        items: list[str] = []
        for key in dict.fromkeys(("eng", "ENG", "en", *value.keys())):
            if key in value:
                items.extend(_all(value[key]))
        return tuple(items)
    return ()


def _date(value: object) -> date | None:
    text = _first(value)
    if text is None:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _decimal(value: object) -> Decimal | None:
    text = _first(value)
    if text is None:
        return None
    try:
        number = Decimal(text)
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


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


def _award(notice: object) -> TenderAward | None:
    if not isinstance(notice, dict):
        return None
    try:
        notice_id = _first(notice.get("publication-number"))
        if notice_id is None:
            return None
        links = notice.get("links")
        url = _first(links.get("html")) if isinstance(links, dict) else None
        return TenderAward(
            notice_id=notice_id,
            title=_first(notice.get("notice-title")) or "",
            buyer=_first(notice.get("buyer-name")),
            supplier=_first(notice.get("winner-name")),
            country=_first(notice.get("buyer-country")) or "",
            classification_codes=tuple(dict.fromkeys(_all(notice.get("classification-cpv")))),
            award_date=_date(notice.get("publication-date")),
            value=_decimal(notice.get("total-value")),
            currency=_first(notice.get("total-value-cur")),
            source_url=url if url and url.startswith("https://") else NOTICE_URL + notice_id,
            winner_ids=tuple(dict.fromkeys(_all(notice.get("winner-identifier")))),
            winner_names=tuple(dict.fromkeys(_all(notice.get("winner-name")))),
        )
    except RecursionError as exc:
        raise RegisterError("TED notice is nested too deeply") from exc


class TedSearch:
    """Award notices read from the TED Search API v3 through an injected POST transport."""

    def __init__(
        self,
        *,
        transport: Transport,
        name: str = "ted",
        max_bytes: int = MAX_BYTES,
        page_size: int = PAGE_SIZE,
        max_pages: int = MAX_PAGES,
        sleep: Callable[[float], None] | None = None,
        pace: float = PACE_SECONDS,
        max_retries: int = MAX_RETRIES,
        backoff: float = BACKOFF_SECONDS,
    ) -> None:
        self.name = _require_text(name, "name")
        self._transport = transport
        self._max_bytes = _require_positive_int(max_bytes, "max_bytes")
        self._page_size = _require_positive_int(page_size, "page_size")
        self._max_pages = _require_positive_int(max_pages, "max_pages")
        self._sleep = sleep if sleep is not None else time.sleep
        self._pace = _require_non_negative_seconds(pace, "pace")
        self._max_retries = _require_non_negative_int(max_retries, "max_retries")
        self._backoff = _require_non_negative_seconds(backoff, "backoff")
        self._sent = False
        self.requests = 0

    def _post(self, body: bytes, headers: dict[str, str]) -> tuple[int, bytes]:
        for attempt in range(self._max_retries + 1):
            if attempt:
                self._sleep(self._backoff * 2 ** (attempt - 1))
            elif self._sent and self._pace > 0:
                self._sleep(self._pace)
            self._sent = True
            self.requests += 1
            try:
                status, raw = self._transport(API, body, headers)
            except RegisterError:
                raise
            except Exception as exc:  # transport errors surface as the adapter error
                raise RegisterError(f"TED request failed: {exc}") from exc
            if status not in TRANSIENT_STATUSES:
                return status, raw
        return status, raw

    def _search(self, query: str, page: int, size: int, fields: Sequence[str]) -> object:
        body = json.dumps(
            {
                "query": query,
                "fields": list(fields),
                "page": page,
                "limit": size,
                "paginationMode": "PAGE_NUMBER",
            }
        ).encode()
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        status, raw = self._post(body, headers)
        if not 200 <= status < 300:
            raise RegisterError(f"TED returned HTTP {status}")
        if len(raw) > self._max_bytes:
            raise RegisterError(f"TED response exceeds {self._max_bytes} bytes")
        try:
            data: object = json.loads(raw)
        except ValueError as exc:
            raise RegisterError("TED response is not JSON") from exc
        except RecursionError as exc:
            raise RegisterError("TED response is nested too deeply") from exc
        return data

    def _page(self, query: str, page: int, size: int) -> list[object]:
        data = self._search(query, page, size, FIELDS)
        notices = data.get("notices", []) if isinstance(data, dict) else None
        if not isinstance(notices, list):
            raise RegisterError("TED response has no notices list")
        return notices

    def award_notices(
        self,
        *,
        classification_codes: Sequence[str] = (),
        keywords: Sequence[str] = (),
        country: str | None = None,
        since: date | None = None,
        limit: int = DEFAULT_LIMIT,
        until: date | None = None,
    ) -> list[TenderAward]:
        if limit < 1:
            return []
        query = build_query(
            classification_codes=classification_codes,
            keywords=keywords,
            country=country,
            since=since,
            until=until,
        )
        awards: list[TenderAward] = []
        size = min(self._page_size, limit)
        for page in range(1, self._max_pages + 1):
            notices = self._page(query, page, size)
            for notice in notices:
                award = _award(notice)
                if award is not None:
                    awards.append(award)
                    if len(awards) >= limit:
                        return awards
            if len(notices) < size:
                break
        return awards

    def older_notice_count(
        self, *, classification_codes: Sequence[str], buyer_country: str | None, since: date
    ) -> int | None:
        """Count award notices up to :data:`LAST_WITHOUT_WINNER`, which no winner filter finds.

        One request without a winner filter, by the buyer's country because the winner's is not
        in these notices. ``None`` when the service gives no total.
        """
        if since > LAST_WITHOUT_WINNER:
            return 0
        query = build_query(
            classification_codes=classification_codes,
            since=since,
            until=LAST_WITHOUT_WINNER,
            buyer_country=buyer_country,
        )
        try:
            data = self._search(query, 1, 1, ("publication-number",))
        except RegisterError:
            return None
        if not isinstance(data, dict) or data.get("timedOut") is True:
            return None
        total = data.get("totalNoticeCount")
        return total if type(total) is int and total >= 0 else None
