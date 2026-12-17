"""Fetcher adapter interface for the Crawl & snapshot stage (AD-06).

ARCHITECTURE.md §4 (Crawl & snapshot) fixes the contract
``fetch(url, *, render_js=False) -> FetchResult``. This module defines only the
interface: :class:`Fetcher` is the protocol, :class:`FetchResult` its frozen
record, :class:`FetchError` the failure type and :class:`TransientFetchError`
the retryable subset a caller may retry once. :class:`InMemoryFetcher` is a
bounded fake for tests and the example scope.

No real scraping tool, network call, robots.txt handling, rate limiting or raw
storage lives here (raw storage is an open decision).

Bound: a fetch returns at most ``max_bytes`` of body (default
:data:`DEFAULT_MAX_BYTES`); larger bodies raise :class:`FetchError`. A real
implementation must stream the response and stop reading at the cap rather
than download and then check.

The module is **unwired by design**: the first production caller is the
Phase 1 Crawl & snapshot row.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Final, Protocol, runtime_checkable
from urllib.parse import urlsplit

DEFAULT_MAX_BYTES: Final = 10 * 1024 * 1024

__all__ = [
    "DEFAULT_MAX_BYTES",
    "FetchError",
    "FetchResult",
    "Fetcher",
    "InMemoryFetcher",
    "TransientFetchError",
]


class FetchError(ValueError):
    """An invalid fetch request or a failed fetch."""


class TransientFetchError(FetchError):
    """A fetch failure worth one retry: a transport timeout or a 408/429/5xx reply."""


@dataclass(frozen=True)
class FetchResult:
    """One fetched response; headers are stored as a read-only copy.

    ``fetched_at`` must be timezone-aware; it defaults to the current UTC time
    (aware non-UTC values are kept as given).
    """

    final_url: str
    status: int
    content_type: str
    body_bytes: bytes
    headers: Mapping[str, str] = field(default_factory=dict)
    fetched_at: datetime = field(default_factory=lambda: datetime.now(UTC))

    def __post_init__(self) -> None:
        if (
            not isinstance(self.final_url, str)
            or not self.final_url.strip()
            or "\r" in self.final_url
            or "\n" in self.final_url
        ):
            raise FetchError("final_url must be a non-blank string without CR or LF")
        if isinstance(self.status, bool) or not isinstance(self.status, int):
            raise FetchError("status must be an integer")
        if not isinstance(self.content_type, str):
            raise FetchError("content_type must be a string")
        if not isinstance(self.body_bytes, bytes):
            raise FetchError("body_bytes must be bytes")
        if not isinstance(self.headers, Mapping):
            raise FetchError("headers must be a mapping of string keys and values")
        headers_copy: dict[str, str] = {}
        for key, value in self.headers.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise FetchError("headers must contain only string keys and string values")
            headers_copy[key] = value
        if not isinstance(self.fetched_at, datetime):
            raise FetchError(f"fetched_at must be a datetime: {self.fetched_at!r}")
        tzinfo = self.fetched_at.tzinfo
        if tzinfo is None or tzinfo.utcoffset(self.fetched_at) is None:
            raise FetchError(f"fetched_at must be timezone-aware: {self.fetched_at!r}")
        object.__setattr__(self, "headers", MappingProxyType(headers_copy))

    @property
    def sha256(self) -> str:
        """Hex SHA-256 of ``body_bytes``."""
        return hashlib.sha256(self.body_bytes).hexdigest()


@runtime_checkable
class Fetcher(Protocol):
    """Fetches one URL, optionally rendering JavaScript."""

    def fetch(self, url: str, *, render_js: bool = False) -> FetchResult: ...


def _check_url(url: str) -> None:
    if not isinstance(url, str):
        raise FetchError("url must be a string")
    if "\r" in url or "\n" in url:
        raise FetchError("url must not contain CR or LF characters")
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise FetchError("invalid URL") from exc
    if parts.username is not None or parts.password is not None:
        raise FetchError("url must not contain embedded credentials")
    try:
        _ = parts.port
    except ValueError as exc:
        raise FetchError("url contains an invalid port") from exc
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise FetchError(f"not an http(s) URL: {url!r}")


class InMemoryFetcher:
    """Fake :class:`Fetcher` over canned results (tests, example scope).

    ``redirects`` maps a URL to one target URL (a single hop; the target is
    looked up in ``results`` directly). ``render_js`` does not change the
    result; every call is recorded in :attr:`calls` as ``(url, render_js)``.
    """

    def __init__(
        self,
        results: Mapping[str, FetchResult],
        *,
        redirects: Mapping[str, str] | None = None,
        max_bytes: int = DEFAULT_MAX_BYTES,
    ) -> None:
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes <= 0:
            raise FetchError("max_bytes must be a positive integer")
        if not isinstance(results, Mapping):
            raise FetchError("results must be a mapping of URL strings to FetchResult")
        validated_results: dict[str, FetchResult] = {}
        for key, value in results.items():
            if not isinstance(key, str) or not isinstance(value, FetchResult):
                raise FetchError("results must map URL strings to FetchResult records")
            validated_results[key] = value
        validated_redirects: dict[str, str] = {}
        if redirects is not None:
            if not isinstance(redirects, Mapping):
                raise FetchError("redirects must be a mapping of URL strings to URL strings")
            for src, dst in redirects.items():
                if not isinstance(src, str) or not isinstance(dst, str):
                    raise FetchError("redirects must map string keys to string values")
                validated_redirects[src] = dst
        self._results = validated_results
        self._redirects = validated_redirects
        self._max_bytes = max_bytes
        self.calls: list[tuple[str, bool]] = []

    def fetch(self, url: str, *, render_js: bool = False) -> FetchResult:
        if not isinstance(render_js, bool):
            raise FetchError("render_js must be a bool")
        _check_url(url)
        self.calls.append((url, render_js))
        target = self._redirects.get(url, url)
        if target != url:
            _check_url(target)
        result = self._results.get(target)
        if result is None:
            raise FetchError(f"no canned result for {target!r}")
        if len(result.body_bytes) > self._max_bytes:
            raise FetchError(f"body exceeds {self._max_bytes} bytes: {target!r}")
        return result


def _conforms() -> Fetcher:
    """Static check: mypy rejects this if the fake drifts from the protocol."""
    return InMemoryFetcher({})
