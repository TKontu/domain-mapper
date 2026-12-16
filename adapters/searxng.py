"""SearXNG implementation of the :class:`~adapters.search.Search` protocol (AD-12).

SearXNG is the decided search backend (D-004). :class:`SearxngSearch` sends one
GET to ``{base_url}/search?q=...&format=json&pageno=1`` per call and maps the
JSON ``results`` list to :class:`~adapters.search.SearchResult` records ranked
``1..n`` with ``backend="searxng"``, stopping at ``query.limit``.

Query mapping:

* ``site`` is folded into ``q`` as ``site:<host>``.
* ``language`` is sent as ``language=``. SearXNG has no country parameter but
  accepts locale codes, so language *and* country become ``language=<lang>-<CC>``.
  A country without a language is not sent and cannot be filtered client-side
  (results carry no country); results then have ``country=None`` (residual).

Errors: a transport failure, non-2xx status, a response over
``max_response_bytes``, non-JSON body or JSON nested too deeply
(``RecursionError`` from ``json.loads``), missing or ill-typed ``results``, or
any entry within the limit lacking a string http(s) ``url`` (or with non-string
``title``/``content``) raise :class:`SearchError`. Bad entries are **not**
skipped: a malformed response is treated as a failed call. Messages never
contain the base URL, query text or response body.

HTTP goes through an injectable GET transport (the :mod:`adapters.embedding`
pattern, GET variant defined here); the default uses only :mod:`urllib.request`
and caps socket reads at ``max_bytes + 1`` bytes.

Bound: one response body in memory, capped at ``max_response_bytes`` (default
:data:`MAX_RESPONSE_BYTES`, 4 MiB) in both the default transport and the
post-read backstop; at most ``query.limit`` results; page 1 only; at most one
retry (2 GETs total) after ``retry_delay`` on transient HTTP statuses
(:data:`TRANSIENT_STATUSES`: 408, 429, 500, 502, 503, 504). No pagination, rate
limiting or caching.

``from_env()`` reads ``SEARXNG_URL`` (mirrors ``FirecrawlFetcher.from_env``).
The first production caller is the CLI ``web-search`` command (DS-01); Discover
stage wiring is a later row.
"""

from __future__ import annotations

import json
import math
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from http.client import responses as _HTTP_REASONS
from typing import Any, Final, Protocol
from urllib.parse import urlencode, urlsplit

from adapters.embedding import HttpResponse
from adapters.search import Search, SearchError, SearchQuery, SearchResult

__all__ = [
    "DEFAULT_RETRY_DELAY_SECONDS",
    "HttpResponse",
    "MAX_RESPONSE_BYTES",
    "SearxngSearch",
    "TRANSIENT_STATUSES",
    "Transport",
    "urllib_get_transport",
]

BACKEND: Final = "searxng"
DEFAULT_TIMEOUT_SECONDS: Final = 10.0
DEFAULT_RETRY_DELAY_SECONDS: Final = 1.0
MAX_RESPONSE_BYTES: Final = 4 * 1024 * 1024
TRANSIENT_STATUSES: Final = frozenset({408, 429, 500, 502, 503, 504})
_ENV_VAR: Final = "SEARXNG_URL"


class Transport(Protocol):
    """Injected HTTP GET transport; the default is :func:`urllib_get_transport`."""

    def __call__(self, url: str, *, headers: Mapping[str, str], timeout: float) -> HttpResponse: ...


def _positive_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


def urllib_get_transport(
    url: str,
    *,
    headers: Mapping[str, str],
    timeout: float,
    max_bytes: int = MAX_RESPONSE_BYTES,
) -> HttpResponse:
    """Default transport: one stdlib GET reading at most ``max_bytes + 1`` bytes."""
    limit = _positive_int("max_bytes", max_bytes)
    request = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read(limit + 1)
            status = response.status
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        return HttpResponse(status=code)
    if len(body) > limit:
        raise SearchError(f"response exceeds {limit} bytes")
    return HttpResponse(status=status, body=body)


def _is_http_url(value: object) -> bool:
    if not isinstance(value, str):
        return False
    parts = urlsplit(value)
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def _validate_timeout(timeout: float) -> float:
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise ValueError("timeout must be a finite number of seconds > 0")
    return float(timeout)


def _validate_retry_delay(retry_delay: float) -> float:
    if (
        isinstance(retry_delay, bool)
        or not isinstance(retry_delay, (int, float))
        or not math.isfinite(retry_delay)
        or retry_delay < 0
    ):
        raise ValueError("retry_delay must be a finite number of seconds >= 0")
    return float(retry_delay)


class SearxngSearch:
    """:class:`~adapters.search.Search` over a SearXNG instance's JSON API."""

    def __init__(
        self,
        base_url: str,
        *,
        transport: Transport | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
        retry_delay: float = DEFAULT_RETRY_DELAY_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not _is_http_url(base_url):
            raise ValueError("base_url must be an http(s) URL")
        self._base = base_url.rstrip("/")
        self._timeout = _validate_timeout(timeout)
        self._max_response_bytes = _positive_int("max_response_bytes", max_response_bytes)
        self._retry_delay = _validate_retry_delay(retry_delay)
        self._sleep = sleep
        if transport is None:
            limit = self._max_response_bytes

            def _default_transport(
                url: str, *, headers: Mapping[str, str], timeout: float
            ) -> HttpResponse:
                return urllib_get_transport(url, headers=headers, timeout=timeout, max_bytes=limit)

            self._transport: Transport = _default_transport
        else:
            self._transport = transport

    @classmethod
    def from_env(
        cls,
        *,
        transport: Transport | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
        retry_delay: float = DEFAULT_RETRY_DELAY_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
    ) -> SearxngSearch:
        """Build from ``SEARXNG_URL``; ``ValueError`` names the variable, never its value."""
        base_url = os.environ.get(_ENV_VAR, "").strip()
        if not base_url:
            raise ValueError(f"{_ENV_VAR} is not set; set it to the SearXNG base URL")
        if not _is_http_url(base_url):
            raise ValueError(f"{_ENV_VAR} must be an http(s) URL")
        return cls(
            base_url,
            transport=transport,
            timeout=timeout,
            max_response_bytes=max_response_bytes,
            retry_delay=retry_delay,
            sleep=sleep,
        )

    def __repr__(self) -> str:  # never expose the instance URL
        return "SearxngSearch(<base_url hidden>)"

    def _url(self, query: SearchQuery) -> str:
        text = query.text.strip()
        if query.site:
            text = f"{text} site:{query.site.strip()}"
        params: dict[str, str] = {"q": text, "format": "json", "pageno": "1"}
        if query.language:
            lang = query.language.strip()
            if query.country:
                lang = f"{lang}-{query.country.strip().upper()}"
            params["language"] = lang
        return f"{self._base}/search?{urlencode(params)}"

    def _get_once(self, url: str) -> HttpResponse:
        try:
            return self._transport(
                url, headers={"Accept": "application/json"}, timeout=self._timeout
            )
        except SearchError:
            raise
        except Exception as exc:
            raise SearchError(f"transport failed: {type(exc).__name__}") from None

    def _fetch(self, url: str) -> list[Any]:
        response = self._get_once(url)
        if response.status in TRANSIENT_STATUSES:
            self._sleep(self._retry_delay)
            response = self._get_once(url)
        if not 200 <= response.status < 300:
            reason = _HTTP_REASONS.get(response.status, "error")
            raise SearchError(f"HTTP {response.status} {reason}")
        if len(response.body) > self._max_response_bytes:
            raise SearchError(f"response exceeds {self._max_response_bytes} bytes")
        try:
            payload = json.loads(response.body)
        except (ValueError, RecursionError):
            raise SearchError("response body is not valid JSON") from None
        if not isinstance(payload, dict):
            raise SearchError("response body is not a JSON object")
        results = payload.get("results")
        if not isinstance(results, list):
            raise SearchError("response has no results list")
        return results

    def search(self, query: SearchQuery) -> list[SearchResult]:
        return self.search_counted(query)[0]

    def search_counted(self, query: SearchQuery) -> tuple[list[SearchResult], int]:
        """Like :meth:`search`, also returning how many results the backend sent (SA-03)."""
        out: list[SearchResult] = []
        entries = self._fetch(self._url(query))
        for entry in entries:
            if len(out) >= query.limit:
                break
            if not isinstance(entry, dict) or not _is_http_url(entry.get("url")):
                raise SearchError(f"result {len(out) + 1} has no http(s) url")
            title = entry.get("title")
            snippet = entry.get("content")
            title = "" if title is None else title
            snippet = "" if snippet is None else snippet
            if not isinstance(title, str) or not isinstance(snippet, str):
                raise SearchError(f"result {len(out) + 1} has a non-string title or content")
            out.append(
                SearchResult(
                    query=query.text,
                    url=entry["url"],
                    title=title,
                    snippet=snippet,
                    rank=len(out) + 1,
                    backend=BACKEND,
                    language=query.language,
                    country=query.country if query.language else None,
                )
            )
        return out, len(entries)


def _conforms() -> Search:
    """Static check: mypy rejects this if the adapter drifts from the protocol."""
    return SearxngSearch(
        "http://search.invalid", transport=lambda url, *, headers, timeout: HttpResponse(200)
    )
