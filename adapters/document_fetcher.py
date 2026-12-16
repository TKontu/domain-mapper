"""Direct GET of one PDF document's own bytes (SO-01), a :class:`~adapters.fetcher.Fetcher`.

The Firecrawl adapter returns ``rawHtml`` as text and cannot carry a PDF, so ``landscape crawl``
fetches document links with this stdlib client. One :meth:`DocumentFetcher.fetch`:

* sends a GET with the crawler's user agent; a redirect is followed by hand, at most
  :data:`_MAX_REDIRECTS` times, and only when ``accept_redirect(url)`` says so (the crawl passes
  the accepted hosts, the robots check and the per-host limiter);
* connects only to public addresses, on the first request and on each redirect. The name is
  resolved once and the checked address is the one connected to, so a second DNS answer cannot
  differ. System proxy settings are not used;
* reads in blocks and stops at ``max_bytes``, or when :data:`_TOTAL_TIMEOUT_S` is over;
* returns a non-2xx status without its body, for the caller to skip, except that a 5xx response is
  peeked up to :data:`~adapters.crawl_policy._MAX_CHALLENGE_BYTES` so a protection-service challenge
  body is kept for :class:`~adapters.crawl_policy.RefusalFetcher`. A 2xx HTML or non-PDF challenge
  in place of a PDF raises :class:`~adapters.crawl_policy.SiteRefusedError`.

A body counts as a PDF when ``%PDF-`` is in its first 1024 bytes (where readers look for it) and
its declared type is a PDF type, a generic binary type or absent; the result's ``content_type`` is
then ``application/pdf``, which is what selects the parser later.

Errors: :class:`DocumentSkippedError` carries a ``reason`` a new attempt would not change
(``not_pdf``, ``not_html``, ``too_large``, ``redirect_refused``, ``private_address``);
:class:`~adapters.fetcher.TransientFetchError` is a transport failure worth one retry.

:class:`PageFetcher` is the same client for HTML pages, the default of every page fetch: the site
sees the crawler's own user agent, which the page service replaces with a browser's. No script is
run, and the bytes are kept as sent. A charset that only the page itself names is added to the
``content_type``, because the parser reads it there.

Memory bound: one body of at most ``max_bytes``. Production callers: ``landscape crawl``
and ``landscape dossier-sources`` (:mod:`app.cli`).
"""

from __future__ import annotations

import codecs
import http.client
import ipaddress
import math
import re
import socket
import ssl
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Final
from urllib.parse import quote, urldefrag, urljoin, urlsplit

from adapters.crawl_policy import _MAX_CHALLENGE_BYTES, SiteRefusedError, challenge_mark
from adapters.fetcher import (
    DEFAULT_MAX_BYTES,
    Fetcher,
    FetchError,
    FetchResult,
    TransientFetchError,
)

__all__ = ["DocumentFetcher", "DocumentSkippedError", "PageFetcher"]

_MAX_REDIRECTS: Final = 5
_READ_TIMEOUT_S: Final = 30.0
_TOTAL_TIMEOUT_S: Final = 120.0
_BLOCK_BYTES: Final = 64 * 1024
_MAGIC_WINDOW: Final = 1024
_META_WINDOW: Final = 4096  # HTML asks for the charset in the first 1024 bytes; sites are later
_META_CHARSET: Final = re.compile(rb"""<meta[^>]{0,200}?charset\s*=\s*["']?([\w.:-]{1,40})""", re.I)
_REDIRECT_STATUSES: Final = frozenset({301, 302, 303, 307, 308})
_HTML_TYPES: Final = frozenset({"text/html", "application/xhtml+xml"})
_PDF_TYPES: Final = frozenset(
    {"application/pdf", "application/x-pdf", "application/octet-stream", "binary/octet-stream", ""}
)


class DocumentSkippedError(FetchError):
    """The address gives no usable document, and a retry would not change that."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _check_public(address: str) -> None:
    ip = ipaddress.ip_address(address.partition("%")[0])
    mapped = ip.ipv4_mapped if isinstance(ip, ipaddress.IPv6Address) else None
    ip = mapped or ip
    if not ip.is_global or ip.is_multicast:
        raise DocumentSkippedError("private_address")


def _public_addresses(host: str, port: int) -> list[tuple[str, int]]:
    """Resolve ``host``; refuse it when any of its addresses is not public."""
    found = [
        (str(info[4][0]), port) for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    ]
    for address, _ in found:
        _check_public(address)
    return found


def _connect(address: tuple[str, int], timeout: float, *_: object) -> socket.socket:
    """``socket.create_connection`` over checked addresses only."""
    error: OSError = OSError("no address")
    for target in _public_addresses(*address):
        try:
            return socket.create_connection(target, timeout)
        except OSError as exc:
            error = exc
    raise error


def _connection(
    scheme: str, host: str, port: int | None, timeout: float = _READ_TIMEOUT_S
) -> http.client.HTTPConnection:
    connection: http.client.HTTPConnection
    if scheme == "https":
        connection = http.client.HTTPSConnection(
            host, port, timeout=timeout, context=ssl.create_default_context()
        )
    else:
        connection = http.client.HTTPConnection(host, port, timeout=timeout)
    # The stdlib's own hook for the TCP connect; TLS still verifies the host name.
    connection._create_connection = _connect  # type: ignore[attr-defined]
    return connection


class DocumentFetcher:
    """Fetch PDF documents directly; see the module docstring for the rules."""

    _accept = "application/pdf"

    def __init__(
        self,
        *,
        user_agent: str,
        accept_redirect: Callable[[str], bool],
        max_bytes: int = DEFAULT_MAX_BYTES,
        max_redirects: int = _MAX_REDIRECTS,
        read_timeout: float = _READ_TIMEOUT_S,
        total_timeout: float = _TOTAL_TIMEOUT_S,
    ) -> None:
        if isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1:
            raise ValueError("max_bytes must be a positive integer")
        if (
            not isinstance(user_agent, str)
            or not user_agent.strip()
            or "\r" in user_agent
            or "\n" in user_agent
        ):
            raise ValueError("user_agent must be a non-empty single-line string")
        if (
            isinstance(max_redirects, bool)
            or not isinstance(max_redirects, int)
            or max_redirects < 0
        ):
            raise ValueError("max_redirects must be a non-negative integer")
        if (
            isinstance(read_timeout, bool)
            or not isinstance(read_timeout, (int, float))
            or not math.isfinite(read_timeout)
            or read_timeout <= 0
        ):
            raise ValueError("read_timeout must be a positive finite number")
        if (
            isinstance(total_timeout, bool)
            or not isinstance(total_timeout, (int, float))
            or not math.isfinite(total_timeout)
            or total_timeout <= 0
        ):
            raise ValueError("total_timeout must be a positive finite number")
        self._headers = {
            "User-Agent": user_agent,
            "Accept": self._accept,
            "Accept-Encoding": "identity",
        }
        self._accept_redirect = accept_redirect
        self._max_bytes = max_bytes
        self._max_redirects = max_redirects
        self._read_timeout = float(read_timeout)
        self._total_timeout = float(total_timeout)

    def fetch(self, url: str, *, render_js: bool = False) -> FetchResult:
        """GET ``url``; ``render_js`` is accepted for the protocol and changes nothing."""
        deadline = time.monotonic() + self._total_timeout
        for _ in range(self._max_redirects + 1):
            try:
                outcome = self._get(url, deadline)
            except FetchError:
                raise
            except (OSError, http.client.HTTPException) as exc:
                raise TransientFetchError(f"transport failed: {type(exc).__name__}") from None
            except ValueError as exc:  # a port or host name that cannot be used
                raise FetchError(f"unusable address: {type(exc).__name__}") from None
            if isinstance(outcome, FetchResult):
                return outcome
            if not self._accept_redirect(outcome):
                break
            url = outcome
        raise DocumentSkippedError("redirect_refused")

    def _get(self, url: str, deadline: float) -> FetchResult | str:
        """One request: the response, or the absolute address it redirects to."""
        if "\r" in url or "\n" in url:
            raise FetchError("URL must not contain CR or LF")
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or "@" in parts.netloc:
            raise FetchError("not an http(s) URL")
        target = quote(parts.path or "/", safe="/%:@!$&'()*+,;=~")
        if parts.query:
            target += "?" + quote(parts.query, safe="/%:@!$&'()*+,;=~?")
        connection = _connection(
            parts.scheme, parts.hostname, parts.port, timeout=self._read_timeout
        )
        try:
            connection.request("GET", target, headers=self._headers)
            response = connection.getresponse()
            if response.status in _REDIRECT_STATUSES:
                return self._redirect_target(url, response.getheader("Location"))
            declared = (response.getheader("Content-Type") or "").split(";")[0].strip().lower()
            if 500 <= response.status <= 599:
                body = self._peek_challenge(response, deadline)
                if challenge_mark(body):
                    return FetchResult(url, response.status, declared, body)
                return FetchResult(url, response.status, "", b"")
            if not 200 <= response.status <= 299:
                return FetchResult(url, response.status, "", b"")
            try:
                content_type = self._content_type(
                    declared, response.getheader("Content-Type") or ""
                )
            except DocumentSkippedError:
                if declared in _HTML_TYPES:
                    self._raise_if_challenge(url, response, deadline)
                raise
            return FetchResult(
                url, response.status, content_type, self._read(url, response, deadline)
            )
        finally:
            connection.close()

    def _content_type(self, declared: str, header: str) -> str:
        """The result's type for a ``declared`` type that is wanted; a skip for another."""
        if declared not in _PDF_TYPES:
            raise DocumentSkippedError("not_pdf")
        return "application/pdf"

    def _check_start(self, start: bytes) -> None:
        """Refuse a body by its first :data:`_MAGIC_WINDOW` bytes."""
        if b"%PDF-" not in start:
            raise DocumentSkippedError("not_pdf")

    @staticmethod
    def _redirect_target(url: str, location: str | None) -> str:
        if not location or "\r" in location or "\n" in location:
            raise DocumentSkippedError("redirect_refused")
        try:
            target = urldefrag(urljoin(url, location.strip())).url
            parts = urlsplit(target)
        except ValueError:
            raise DocumentSkippedError("redirect_refused") from None
        usable = parts.scheme in ("http", "https") and parts.hostname and "@" not in parts.netloc
        if not usable or target == url:
            raise DocumentSkippedError("redirect_refused")
        return target

    def _peek_challenge(
        self,
        response: http.client.HTTPResponse,
        deadline: float,
        prefix: bytearray | None = None,
    ) -> bytes:
        """Read up to ``min(self._max_bytes, _MAX_CHALLENGE_BYTES)`` bytes for a challenge check."""
        cap = min(self._max_bytes, _MAX_CHALLENGE_BYTES)
        body = bytearray(prefix) if prefix is not None else bytearray()
        if len(body) > cap:
            return b""
        if response.length is not None and len(body) + response.length > cap:
            return b""
        try:
            while len(body) <= cap:
                if time.monotonic() > deadline:
                    return b""
                remaining = cap + 1 - len(body)
                block = response.read1(min(_BLOCK_BYTES, remaining))
                if not block:
                    break
                body += block
                if len(body) > cap or time.monotonic() > deadline:
                    return b""
        except (OSError, http.client.HTTPException):
            return b""
        return bytes(body)

    def _raise_if_challenge(
        self,
        url: str,
        response: http.client.HTTPResponse,
        deadline: float,
        prefix: bytearray | None = None,
    ) -> None:
        """Raise :class:`SiteRefusedError` if ``response`` carries a recognised challenge page."""
        body = self._peek_challenge(response, deadline, prefix=prefix)
        if mark := challenge_mark(body):
            raise SiteRefusedError(f"challenge={mark}", final_url=url)

    def _read(self, url: str, response: http.client.HTTPResponse, deadline: float) -> bytes:
        if response.length is not None and response.length > self._max_bytes:
            raise DocumentSkippedError("too_large")
        body = bytearray()
        checked = False
        while True:
            if time.monotonic() > deadline:
                raise TransientFetchError("document took too long")
            remaining = self._max_bytes + 1 - len(body)
            block = response.read1(min(_BLOCK_BYTES, remaining))
            if not block:
                break
            body += block
            if len(body) > self._max_bytes:
                raise DocumentSkippedError("too_large")
            if time.monotonic() > deadline:
                raise TransientFetchError("document took too long")
            if not checked and len(body) >= _MAGIC_WINDOW:
                try:
                    self._check_start(bytes(body[:_MAGIC_WINDOW]))  # not a PDF: read no more of it
                except DocumentSkippedError:
                    self._raise_if_challenge(url, response, deadline, prefix=body)
                    raise
                checked = True
        if not checked:
            try:
                self._check_start(bytes(body[:_MAGIC_WINDOW]))
            except DocumentSkippedError:
                self._raise_if_challenge(url, response, deadline, prefix=body)
                raise
        if response.length:
            raise TransientFetchError("document ended early")
        return bytes(body)


class PageFetcher(DocumentFetcher):
    """Fetch HTML pages directly; see the module docstring."""

    _accept = "text/html,application/xhtml+xml"

    def _content_type(self, declared: str, header: str) -> str:
        if declared not in _HTML_TYPES:
            raise DocumentSkippedError("not_html")
        return header.strip()

    def _check_start(self, start: bytes) -> None:
        """A page has no fixed first bytes."""

    def _get(self, url: str, deadline: float) -> FetchResult | str:
        result = super()._get(url, deadline)
        if (
            isinstance(result, str)
            or not 200 <= result.status <= 299
            or "charset" in result.content_type.lower()
        ):
            return result
        named = _META_CHARSET.search(result.body_bytes[:_META_WINDOW])
        try:
            charset = codecs.lookup(named[1].decode("ascii")).name if named else ""
        except LookupError:  # an unknown name: read as UTF-8, like a page that names none
            charset = ""
        if not charset or charset.startswith("utf-16"):  # HTML: such a page was readable as ASCII
            return result
        return replace(result, content_type=f"{result.content_type}; charset={charset}")


def _conforms() -> Fetcher:
    """Static check: mypy rejects this if the adapter drifts from the protocol."""
    return DocumentFetcher(user_agent="agent", accept_redirect=lambda url: False)
