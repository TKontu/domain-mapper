"""Crawl politeness policy: robots.txt and per-host rate limiting (CR-02).

ARCHITECTURE.md §4 (Crawl & snapshot) and §9 (Legal & ethical constraints)
require a polite crawler: respect ``robots.txt``, keep a per-host rate limit
and identify with a stable user agent. This module is the policy half; the
fetch itself stays behind :mod:`adapters.fetcher`.

:class:`RobotsPolicy` answers ``allowed(url)`` and reports the site's
``Crawl-delay``. It performs no I/O: the caller injects
``fetch_robots(url) -> (status, body)`` or ``(status, body, location)``, so
the same policy drives the real fetcher and the offline tests. Status handling
follows RFC 9309 §2.3.1 (CR-19):

* one parse is cached per scheme + host + port for the life of the policy
  object (one crawl run); the cache is never evicted (residual: it grows by one
  entry per host crawled);
* a ``301``/``302``/``303``/``307``/``308`` is followed to its ``location``
  (relative values resolve against the current robots URL), each hop one
  ``fetch_robots`` call, for at most :data:`MAX_ROBOTS_REDIRECTS` hops; the final
  answer applies to the *original* origin (the cache key never changes). More
  hops, a loop, a missing/invalid location or a non-http(s) target → nothing on
  that host is allowed;
* any ``4xx`` (incl. ``401``/``403``/``404``/``410``) means "no robots.txt" →
  everything on that host is allowed;
* ``5xx``, any other status and any exception raised by ``fetch_robots`` →
  nothing on that host is allowed (no retry), and that decision is cached like a
  parse;
* at most :data:`MAX_ROBOTS_BYTES` of the body is decoded and parsed; rules
  beyond the cap are ignored rather than buffered. Invalid UTF-8 is replaced,
  never raised.

``Crawl-delay`` is parsed from the same capped body as the rules, because
:class:`urllib.robotparser.RobotFileParser` accepts integer seconds only.
Integer and decimal seconds are accepted (``1`` and ``1.5``); invalid,
negative and non-finite values read as ``None``. As in RFC 9309 a group ends at
the ``User-agent`` line that follows a rule; a blank line ends nothing, for the
rules and the delay alike (CRAWL-727: :func:`_robots_lines` drops blank lines
before either parser). A group named for the agent wins over the ``*`` group, and
does not fall back to it when it has no delay. The longest delay of all the groups
for the same agent counts. Repeated groups for the same user-agent are merged by
:func:`_merge_robots_groups` before :class:`urllib.robotparser.RobotFileParser`
parses them (CRAWL-737), so ``Allow``/``Disallow`` rules across repeated groups
are enforced consistently on Python 3.12 and newer.

:class:`HostRateLimiter` spaces requests by host. It keeps only the last
request time per host: two calls for the same host are at least
``max(min_interval, per-host override)`` apart, different hosts never wait for
each other, and the first call for a host never sleeps. Clock and sleep are
injected; production passes :func:`time.monotonic` and :func:`time.sleep`.

:class:`ExcludedDomains` (SITE-707) holds the domains a scope pack excludes. An excluded
host is never asked for its robots.txt, and :class:`ExcludingFetcher` refuses a page whose
address or final address is excluded before anything of it is stored. :class:`FetchBarred`
(CRAWL-719) adds the domains that are not crawled again. Stored pages are not judged by either.

:class:`RefusedHosts` (CRAWL-719) holds the hosts that refused this client in this run: a 403, a
429 or a challenge page (:func:`challenge_mark`). :class:`RefusalFetcher` finds a refusal in a
page answer and :class:`RobotsPolicy`, when given the same object, in a robots.txt answer; nothing
more is asked of such a host. A policy without it keeps the RFC 9309 reading of every ``4xx``.

:class:`RobotsPolicy`, :class:`HostRateLimiter`, :class:`ExcludedDomains` and
:class:`RefusedHosts` are thread-safe (CR-748): concurrent calls do not hold a
global lock across ``fetch_robots`` I/O or ``sleep()``.
"""

from __future__ import annotations

import math
import re
import threading
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Final
from urllib.parse import SplitResult, quote, unquote, urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from adapters.fetcher import Fetcher, FetchError, FetchResult, TransientFetchError

#: Largest robots.txt body that is decoded and parsed (512 KiB).
MAX_ROBOTS_BYTES: Final = 512 * 1024

#: Path appended to an origin to form the robots.txt URL.
ROBOTS_PATH: Final = "/robots.txt"

_HTTP_SCHEMES: Final = frozenset({"http", "https"})
_REDIRECT_STATUSES: Final = frozenset({301, 302, 303, 307, 308})

#: Most robots.txt redirects followed before the host counts as unreachable (RFC 9309).
MAX_ROBOTS_REDIRECTS: Final = 5

#: Most page redirect hops probed before falling through to the inner fetcher (CRAWL-742).
MAX_PAGE_REDIRECTS: Final = 10

#: Most expanded rule entries emitted by :func:`_merge_robots_groups` before failing closed.
MAX_ROBOTS_MERGED_RULES: Final = 100_000

#: ``fetch_robots``: ``(robots_url) -> (status, body[, location])``; may raise on failure.
#: ``location`` is the raw ``Location`` header of a redirect, ``None`` when absent.
RobotsFetch = Callable[[str], tuple[int, bytes] | tuple[int, bytes, str | None]]

#: ``probe_redirect``: ``(url) -> (status, location)``; one no-redirect HEAD hop (CRAWL-742).
RedirectProbe = Callable[[str], tuple[int, str | None]]


class CrawlPolicyError(ValueError):
    """A crawl-policy input is invalid: a non-http URL, host or interval."""


class SiteExcludedError(FetchError):
    """The address, or the one it redirects to, is on a domain the scope pack excludes or bars
    from being crawled again; the message is :meth:`ExcludedDomains.why`."""


class SiteRefusedError(FetchError):
    """The host refused this client, now or earlier in the run; the message is the reason."""

    def __init__(self, reason: str, *, final_url: str = "") -> None:
        super().__init__(reason)
        self.final_url = final_url


def _ascii_host(host: str) -> str:
    """``host`` in lower case without a final dot, in its ASCII (IDNA) spelling if it has one."""
    host = unquote(host).strip().rstrip(".").lower()
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        return host


class ExcludedDomains:
    """Domains the pack excludes, each with all its subdomains (``excluded_domains``, SITE-707).

    Hosts are compared by whole labels: ``notexample.org`` is not ``example.org``. An address
    without a scheme is read as a host with a path. :meth:`refuse` also counts the address for
    the line on stderr; it keeps one string per distinct refused address.
    """

    def __init__(self, domains: Iterable[str] = ()) -> None:
        self._domains = frozenset(_ascii_host(d) for d in domains)
        self._refused: set[str] = set()
        self._lock = threading.Lock()

    def __bool__(self) -> bool:
        """Whether any domain is excluded."""
        return bool(self._domains)

    @property
    def refused(self) -> int:
        """Distinct addresses refused so far."""
        with self._lock:
            return len(self._refused)

    def matches(self, url: str) -> bool:
        """Whether the host of ``url`` is an excluded domain or below one."""
        if not self._domains or not url:
            return False
        try:
            host = urlsplit(url if "//" in url.split("?", 1)[0] else f"//{url}").hostname
        except ValueError:
            return False
        labels = _ascii_host(host or "").split(".")
        return any(".".join(labels[i:]) in self._domains for i in range(len(labels)))

    def refuse(self, url: str) -> bool:
        """:meth:`matches`, and count ``url`` when it does."""
        if not self.matches(url):
            return False
        with self._lock:
            self._refused.add(url)
        return True

    def why(self, url: str) -> str:
        """The word printed for a refused ``url``."""
        return "excluded"


class FetchBarred(ExcludedDomains):
    """What no request may go to: the ``excluded`` domains and the pack's ``no_crawl_domains``.

    Only for code that sends requests; stored pages of these domains stay in use (SITE-721). Each
    of the two counts its own addresses: :attr:`refused` here has the ``no_crawl`` ones only.
    """

    def __init__(self, excluded: ExcludedDomains, no_crawl: Iterable[str] = ()) -> None:
        super().__init__(no_crawl)
        self._excluded = excluded

    def __bool__(self) -> bool:
        return super().__bool__() or bool(self._excluded)

    def matches(self, url: str) -> bool:
        return self._excluded.matches(url) or super().matches(url)

    def refuse(self, url: str) -> bool:
        return self._excluded.refuse(url) or super().refuse(url)

    def why(self, url: str) -> str:
        return "excluded" if self._excluded.matches(url) else "not crawled again"


#: Statuses by which a site refuses this client. A 404 or a 5xx is not a refusal.
_REFUSAL_STATUSES: Final = frozenset({403, 429})

#: A challenge page is small and has next to no text; a larger body is not looked at.
_MAX_CHALLENGE_BYTES: Final = 256 * 1024
_MAX_CHALLENGE_TEXT: Final = 1000

_SCRIPT: Final = re.compile(rb"<script\b[^>]*>(.*?)</script", re.I | re.S)
_NOT_TEXT: Final = re.compile(
    rb"<!--.*?-->|<(script|style|noscript)\b.*?</\1\s*>|<[^>]*>", re.I | re.S
)
#: One of these is in every challenge page recognised here; looked for first, so that the patterns
#: below never run over an ordinary page, however odd its markup.
_CHALLENGE_TOKENS: Final = (
    b"_cf_chl_opt", b"gokuProps", b"sucuri_cloudproxy_js",
    b"_Incapsula_Resource", b"captcha-delivery.com", b"sgcaptcha",
)  # fmt: skip
#: Marks inside a script, and marks that are an element. Each is what the protection service puts
#: in the page shown instead of the site, not what it adds to ordinary pages of the same site.
_SCRIPT_MARKS: Final = (
    ("cloudflare", re.compile(rb"\bwindow\._cf_chl_opt\s*=")),
    ("aws-waf", re.compile(rb"\bwindow\.gokuProps\s*=")),
    ("sucuri", re.compile(rb"\bsucuri_cloudproxy_js\s*=")),
)
_ELEMENT_MARKS: Final = (
    ("imperva", re.compile(rb"""<iframe\b[^>]*\ssrc\s*=\s*["']?/_Incapsula_Resource\?""", re.I)),
    (
        "datadome",
        re.compile(rb"""<script\b[^>]*\ssrc\s*=\s*["']?https://ct\.captcha-delivery\.com/""", re.I),
    ),
    (
        "siteground",
        re.compile(
            rb"""<meta\b[^>]*\shttp-equiv\s*=\s*["']?refresh\b[^>]*/\.well-known/sgcaptcha/""", re.I
        ),
    ),
)


def challenge_mark(body: bytes) -> str | None:
    """The protection service whose challenge page ``body`` is, or None (CRAWL-719).

    Needs both a technical mark of the service in its own place (a script or an element, never the
    words of a text) and a page with next to no text, so a page about challenges does not match.
    """
    if len(body) > _MAX_CHALLENGE_BYTES or not any(t in body for t in _CHALLENGE_TOKENS):
        return None
    scripts = b"\n".join(_SCRIPT.findall(body))
    found = next((name for name, mark in _SCRIPT_MARKS if mark.search(scripts)), None)
    found = found or next((name for name, mark in _ELEMENT_MARKS if mark.search(body)), None)
    if found is None or len(b" ".join(_NOT_TEXT.sub(b" ", body).split())) > _MAX_CHALLENGE_TEXT:
        return None
    return found


def refusal(status: int, body: bytes = b"") -> str | None:
    """Why an answer is a refusal (``status=403``, ``challenge=<service>``), or None."""
    if status in _REFUSAL_STATUSES:
        return f"status={status}"
    mark = challenge_mark(body)
    return f"challenge={mark}" if mark else None


class RefusedHosts:
    """The hosts that are asked nothing more in this run, each with the reason (CRAWL-719).

    A host and its ``www.`` form are one; scheme and port do not matter. Other subdomains are
    other hosts. Holds one entry per such host and a count of the addresses left out.
    """

    def __init__(self) -> None:
        self._reasons: dict[str, str] = {}
        self._not_asked = 0
        self._lock = threading.Lock()

    @property
    def not_asked(self) -> int:
        """Addresses left out because their host was already refused."""
        with self._lock:
            return self._not_asked

    @staticmethod
    def _key(url: str) -> str:
        try:
            return _ascii_host(urlsplit(url).hostname or "").removeprefix("www.")
        except ValueError:
            return ""

    def end(self, url: str, reason: str) -> None:
        """Ask nothing more of the host of ``url``; the first reason is kept."""
        if key := self._key(url):
            with self._lock:
                self._reasons.setdefault(key, reason)

    def reason(self, url: str) -> str | None:
        """Why the host of ``url`` is asked nothing more; None while it may be asked."""
        key = self._key(url)
        with self._lock:
            return self._reasons.get(key)

    def leave_out(self, url: str) -> str | None:
        """:meth:`reason`, and count ``url`` as not asked when there is one."""
        key = self._key(url)
        with self._lock:
            reason = self._reasons.get(key)
            if reason is not None:
                self._not_asked += 1
            return reason

    def reasons(self) -> dict[str, int]:
        """Hosts per reason."""
        with self._lock:
            counts = Counter(self._reasons.values())
        return dict(sorted(counts.items()))


class RefusalFetcher:
    """A :class:`~adapters.fetcher.Fetcher` that ends a host at its first refusal.

    The host that answered is ended, not one that only redirected to it. ``follows_redirects``
    says that ``inner`` follows redirects without asking (the page service): then the address asked
    for is ended too, also when it led to a barred domain, since each further page could lead there
    again. A 429 that the service itself answers is not retried: it cannot be told whether it is
    the site's, so the host is ended and the failure is reported as one.
    """

    def __init__(
        self, inner: Fetcher, refused: RefusedHosts, *, follows_redirects: bool = False
    ) -> None:
        self._inner = inner
        self._refused = refused
        self._follows_redirects = follows_redirects

    def fetch(self, url: str, *, render_js: bool = False) -> FetchResult:
        if earlier := self._refused.reason(url):
            raise SiteRefusedError(earlier)
        try:
            result = self._inner.fetch(url, render_js=render_js)
        except SiteRefusedError as exc:
            why = str(exc)
            self._refused.end(exc.final_url or url, why)
            if self._follows_redirects:
                self._refused.end(url, why)
            raise
        except SiteExcludedError:
            if self._follows_redirects:
                self._refused.end(url, "redirect to a barred site")
            raise
        except TransientFetchError as exc:
            if str(exc) != "HTTP 429":  # the message of adapters.firecrawl
                raise
            self._refused.end(url, "status=429")
            raise FetchError("HTTP 429, not retried") from None
        if reason := refusal(result.status, result.body_bytes):
            self._refused.end(result.final_url, reason)
            if self._follows_redirects:
                self._refused.end(url, reason)
            raise SiteRefusedError(reason, final_url=result.final_url)
        return result


class ExcludingFetcher:
    """A :class:`~adapters.fetcher.Fetcher` that gives nothing from an excluded domain.

    An excluded address is not fetched. When ``probe_redirect`` is supplied (for fetchers that
    follow redirects themselves, such as the page service), HTTP 3xx hops are probed with
    no-redirect HEAD requests before calling ``inner.fetch`` so a barred redirect target is never
    requested by the page service (CRAWL-742). The post-fetch ``result.final_url`` check remains
    as a backstop for JavaScript or meta-refresh redirects before any body reaches the raw store
    or the database.
    """

    def __init__(
        self,
        inner: Fetcher,
        excluded: ExcludedDomains,
        *,
        probe_redirect: RedirectProbe | None = None,
        max_redirects: int = MAX_PAGE_REDIRECTS,
    ) -> None:
        if probe_redirect is not None and not callable(probe_redirect):
            raise CrawlPolicyError("probe_redirect must be callable or None")
        if (
            isinstance(max_redirects, bool)
            or not isinstance(max_redirects, int)
            or max_redirects < 1
        ):
            raise CrawlPolicyError(f"max_redirects must be an int >= 1: {max_redirects!r}")
        self._inner = inner
        self._excluded = excluded
        self._probe_redirect = probe_redirect
        self._max_redirects = max_redirects

    def _probe_for_barred_redirect(self, url: str) -> None:
        assert self._probe_redirect is not None
        current = url
        seen = {current}
        for _ in range(self._max_redirects):
            try:
                status, location = self._probe_redirect(current)
            except Exception:  # noqa: BLE001 - fall through to inner fetcher on probe errors
                return
            if (
                isinstance(status, bool)
                or not isinstance(status, int)
                or status not in _REDIRECT_STATUSES
            ):
                return
            if (
                not isinstance(location, str)
                or "\r" in location
                or "\n" in location
                or not location.strip()
            ):
                return
            try:
                next_url = urljoin(current, location.strip())
            except ValueError:
                return
            if self._excluded.refuse(next_url):
                raise SiteExcludedError(self._excluded.why(next_url))
            try:
                parts = urlsplit(next_url)
            except ValueError:
                return
            if parts.scheme not in _HTTP_SCHEMES or not parts.hostname or next_url in seen:
                return
            seen.add(next_url)
            current = next_url

    def fetch(self, url: str, *, render_js: bool = False) -> FetchResult:
        if self._excluded.refuse(url):
            raise SiteExcludedError(self._excluded.why(url))
        if self._probe_redirect is not None and bool(self._excluded):
            self._probe_for_barred_redirect(url)
        result = self._inner.fetch(url, render_js=render_js)
        if self._excluded.refuse(result.final_url):
            raise SiteExcludedError(self._excluded.why(result.final_url))
        return result


def _split_http(url: str) -> SplitResult:
    """Parse an http(s) URL, rejecting anything else."""
    if not isinstance(url, str) or "\r" in url or "\n" in url:
        raise CrawlPolicyError(f"not an http(s) URL: {url!r}")
    try:
        parts = urlsplit(url)
    except ValueError as exc:
        raise CrawlPolicyError(f"not an http(s) URL: {url!r}") from exc
    if parts.scheme not in _HTTP_SCHEMES or not parts.hostname:
        raise CrawlPolicyError(f"not an http(s) URL: {url!r}")
    _port(parts, url)
    return parts


def _port(parts: SplitResult, url: str) -> int | None:
    try:
        return parts.port
    except ValueError as exc:  # unparsable or out-of-range port
        raise CrawlPolicyError(f"invalid port in URL: {url!r}") from exc


def _origin(url: str) -> tuple[str, str, int | None, str]:
    """Return ``(scheme, host, port, robots_url)`` for an http(s) URL.

    The robots URL is rebuilt from scheme + host + port, so userinfo, query and
    fragment in the crawled URL never leak into it.
    """
    parts = _split_http(url)
    assert parts.hostname is not None  # guaranteed by _split_http
    host = parts.hostname
    port = _port(parts, url)
    netloc = f"[{host}]" if ":" in host else host
    if port is not None:
        netloc = f"{netloc}:{port}"
    return parts.scheme, host, port, f"{parts.scheme}://{netloc}{ROBOTS_PATH}"


_DELAY_RE: Final = re.compile(r"\d+(?:\.\d+)?")


def _parse_delay(value: str) -> float | None:
    """Parse a ``Crawl-delay`` value as non-negative finite seconds.

    Only plain decimal notation is accepted: ``2``, ``1.5``, ``0.25``.
    Scientific notation, signs, underscores and non-finite spellings are
    invalid, as are values that overflow ``float``.
    """
    text = value.strip()
    if not _DELAY_RE.fullmatch(text):
        return None
    seconds = float(text)
    return seconds if math.isfinite(seconds) else None


@dataclass(frozen=True)
class _DelayEntry:
    """One robots.txt group's user agents (lower case) and optional ``Crawl-delay``."""

    user_agents: tuple[str, ...]
    delay: float | None = None


@dataclass(frozen=True)
class _DelayRules:
    """``Crawl-delay`` values by group.

    An agent is matched like in the stdlib parser: the first group naming it decides under which
    name, else ``*``. All groups with that name count, and the longest delay is taken.
    """

    entries: tuple[_DelayEntry, ...] = ()

    def crawl_delay(self, user_agent: str) -> float | None:
        ours = user_agent.split("/")[0].lower()
        names = (agent for entry in self.entries for agent in entry.user_agents)
        name = next((agent for agent in names if agent != "*" and agent in ours), "*")
        delays = [e.delay for e in self.entries if name in e.user_agents and e.delay is not None]
        return max(delays, default=None)


def _parse_crawl_delays(lines: Iterable[str]) -> _DelayRules:
    """Collect ``Crawl-delay`` per group from the lines of :func:`_robots_lines`.

    A group is one or more ``User-agent`` lines and the rules up to the next ``User-agent`` line,
    the same as for :class:`urllib.robotparser.RobotFileParser` given the same lines, so a group
    means the same thing to the policy's delay as it does to its allow/deny rules. The longest
    valid delay in a group counts.
    """
    entries: list[_DelayEntry] = []
    user_agents: list[str] = []
    delay: float | None = None
    state = 0

    def add_entry() -> None:
        nonlocal user_agents, delay
        entries.append(_DelayEntry(tuple(user_agents), delay))
        user_agents, delay = [], None

    for line in lines:
        comment = line.find("#")
        if comment >= 0:
            line = line[:comment]
        line = line.strip()
        if not line:
            continue
        field, separator, value = line.partition(":")
        if not separator:
            continue
        field = field.strip().lower()
        if field == "user-agent":
            if state == 2:
                add_entry()
            user_agents.append(unquote(value.strip()).lower())
            state = 1
        elif field in ("allow", "disallow", "crawl-delay", "request-rate"):
            if state == 0:
                continue
            if field == "crawl-delay":
                parsed = _parse_delay(value)
                if parsed is not None:
                    delay = parsed if delay is None else max(delay, parsed)
            state = 2
    if state == 2:
        add_entry()
    return _DelayRules(tuple(entries))


@dataclass(frozen=True)
class _HostRules:
    """One origin's robots.txt outcome: a parsed file, or a blanket decision.

    ``parser`` is ``None`` for the blanket cases ("no robots.txt" → everything
    allowed, any failure → nothing allowed), which carry no crawl delay.
    ``delays`` holds the same file's ``Crawl-delay`` groups, parsed by
    :func:`_parse_crawl_delays` because the stdlib parser drops fractions.
    """

    parser: RobotFileParser | None = None
    delays: _DelayRules | None = None
    allowed: bool = True

    def can_fetch(self, user_agent: str, url: str) -> bool:
        if self.parser is None:
            return self.allowed
        return self.parser.can_fetch(user_agent, url)

    def crawl_delay(self, user_agent: str) -> float | None:
        if self.delays is None:
            return None
        return self.delays.crawl_delay(user_agent)


def _allow_all() -> _HostRules:
    return _HostRules(allowed=True)


def _disallow_all() -> _HostRules:
    return _HostRules(allowed=False)


def _robots_text(body: object) -> str:
    """Decode at most :data:`MAX_ROBOTS_BYTES` of a robots.txt body."""
    if not isinstance(body, (bytes, bytearray, memoryview)):
        raise TypeError(f"robots.txt body must be bytes, not {type(body).__name__}")
    return bytes(body[:MAX_ROBOTS_BYTES]).decode("utf-8", errors="replace")


def _robots_lines(body: object) -> list[str]:
    """The lines of a robots.txt body without the blank ones, for both parsers.

    A blank line has no meaning in RFC 9309, but the stdlib parser of Python 3.12 ends the group
    there and drops the rules that follow.
    """
    return [line for line in _robots_text(body).splitlines() if line.strip()]


def _merge_robots_groups(
    lines: Iterable[str],
    *,
    max_rules: int = MAX_ROBOTS_MERGED_RULES,
) -> list[str]:
    """Merge repeated ``User-agent`` groups into one group per lowercased agent (CRAWL-737).

    RFC 9309 §2.2.1 combines all groups for the same user-agent, whereas Python 3.12's
    :class:`urllib.robotparser.RobotFileParser` keeps only the first group for each agent
    (and only the first ``*`` default entry). Emitting one group per distinct lowercased
    user-agent in first-seen order, with its ``Allow``/``Disallow`` rules in original order,
    makes repeated groups behave consistently across Python versions.

    Raises :class:`CrawlPolicyError` before allocating if the expanded rule count would
    exceed ``max_rules`` (CRAWL-738), so :class:`RobotsPolicy` fails closed in O(lines)
    time and memory on pathological multi-agent files.
    """
    if isinstance(max_rules, bool) or not isinstance(max_rules, int) or max_rules < 1:
        raise CrawlPolicyError(f"max_rules must be an int >= 1: {max_rules!r}")

    rules_by_agent: dict[str, list[str]] = {}
    current_agents: dict[str, None] = {}
    current_rules: list[str] = []
    total_rules = 0
    state = 0

    def flush() -> None:
        nonlocal current_agents, current_rules, total_rules
        added = len(current_agents) * max(len(current_rules), 1)
        if total_rules + added > max_rules:
            raise CrawlPolicyError(f"robots.txt expanded rule count exceeds limit ({max_rules})")
        total_rules += added
        for agent in current_agents:
            rules_by_agent.setdefault(agent, []).extend(current_rules)
        current_agents, current_rules = {}, []

    for line in lines:
        comment = line.find("#")
        if comment >= 0:
            line = line[:comment]
        line = line.strip()
        if not line:
            continue
        field, separator, value = line.partition(":")
        if not separator:
            continue
        field = field.strip().lower()
        if field == "user-agent":
            if state == 2:
                flush()
            agent = unquote(value.strip()).lower()
            current_agents[agent] = None
            state = 1
        elif field in ("allow", "disallow", "crawl-delay", "request-rate"):
            if state == 0:
                continue
            if field == "allow":
                current_rules.append(f"Allow: {value.strip()}")
            elif field == "disallow":
                current_rules.append(f"Disallow: {value.strip()}")
            state = 2
    if state == 2:
        flush()

    merged: list[str] = []
    for agent, rules in rules_by_agent.items():
        merged.append(f"User-agent: {quote(agent, safe='*')}")
        if rules:
            merged.extend(rules)
        else:
            merged.append("Disallow:")
    return merged


@dataclass
class _InFlight:
    """Coordination record for one in-progress robots.txt fetch of an origin."""

    event: threading.Event
    rules: _HostRules | None = None


class RobotsPolicy:
    """``robots.txt`` decisions for one user agent, cached per origin.

    At most ``max_origins`` origins are cached; the least recently used one is
    evicted and its robots.txt is fetched again on its next use. Thread-safe:
    concurrent cold fetches for the same origin coalesce into one fetch, while
    different origins fetch in parallel.

    Nothing is allowed on an ``excluded`` host and its robots.txt is not fetched; a robots.txt
    redirect to one is not followed and disallows the host that sent it.

    With ``refused`` a robots.txt that is answered by a refusal ends the host that answered, and
    nothing is allowed on an ended host nor on one whose robots.txt lives there; without it such an
    answer is a ``4xx`` like any other.
    """

    def __init__(
        self,
        fetch_robots: RobotsFetch,
        user_agent: str,
        *,
        max_origins: int = 1024,
        excluded: ExcludedDomains | None = None,
        refused: RefusedHosts | None = None,
    ) -> None:
        if (
            not isinstance(user_agent, str)
            or not user_agent.strip()
            or "\r" in user_agent
            or "\n" in user_agent
        ):
            raise CrawlPolicyError("user_agent must be a non-empty string without CR/LF")
        if not callable(fetch_robots):
            raise CrawlPolicyError("fetch_robots must be callable")
        if isinstance(max_origins, bool) or not isinstance(max_origins, int) or max_origins < 1:
            raise CrawlPolicyError(f"max_origins must be an int >= 1: {max_origins!r}")
        self._max_origins = max_origins
        self._excluded = excluded or ExcludedDomains()
        self._refused = refused
        self._fetch_robots = fetch_robots
        self._user_agent = user_agent
        self._lock = threading.Lock()
        self._cache: OrderedDict[tuple[str, str, int | None], _HostRules] = OrderedDict()
        self._inflight: dict[tuple[str, str, int | None], _InFlight] = {}

    @property
    def user_agent(self) -> str:
        return self._user_agent

    def allowed(self, url: str) -> bool:
        """Whether ``user_agent`` may fetch ``url`` under its host's robots.txt."""
        return self._rules_for(url).can_fetch(self._user_agent, url)

    def crawl_delay(self, url: str) -> float | None:
        """The host's ``Crawl-delay`` for ``user_agent``, in seconds, if any."""
        return self._rules_for(url).crawl_delay(self._user_agent)

    def _rules_for(self, url: str) -> _HostRules:
        scheme, host, port, robots_url = _origin(url)
        if self._excluded.refuse(url) or self._ended(url):
            return _disallow_all()
        key = (scheme, host, port)
        while True:
            with self._lock:
                rules = self._cache.get(key)
                if rules is not None:
                    self._cache.move_to_end(key)
                    return rules
                inflight = self._inflight.get(key)
                if inflight is None:
                    inflight = _InFlight(threading.Event())
                    self._inflight[key] = inflight
                    owner = True
                else:
                    owner = False
            if not owner:
                inflight.event.wait()
                if inflight.rules is not None:
                    return inflight.rules
                continue
            try:
                rules = self._load(robots_url)
                inflight.rules = rules
                with self._lock:
                    self._cache[key] = rules
                    self._cache.move_to_end(key)
                    while len(self._cache) > self._max_origins:
                        self._cache.popitem(last=False)
                return rules
            finally:
                with self._lock:
                    if self._inflight.get(key) is inflight:
                        del self._inflight[key]
                inflight.event.set()

    def _ended(self, url: str) -> bool:
        return self._refused is not None and self._refused.reason(url) is not None

    def _load(self, robots_url: str) -> _HostRules:
        seen = {robots_url}
        current = robots_url
        for _hop in range(MAX_ROBOTS_REDIRECTS + 1):
            try:
                response = self._fetch_robots(current)
                status, body = response[0], response[1]
                location = response[2] if len(response) > 2 else None
            except Exception:  # noqa: BLE001 - any transport failure is "disallow"
                return _disallow_all()
            if isinstance(status, bool) or not isinstance(status, int):
                return _disallow_all()
            if status not in _REDIRECT_STATUSES:
                break
            target = _redirect_target(current, location)
            if target is None or target in seen or self._excluded.refuse(target):
                return _disallow_all()
            if self._ended(target):
                return _disallow_all()
            seen.add(target)
            current = target
        else:
            return _disallow_all()  # more than MAX_ROBOTS_REDIRECTS hops
        if self._refused is not None:
            page = (
                bytes(body[: _MAX_CHALLENGE_BYTES + 1])
                if isinstance(body, (bytes, bytearray, memoryview))
                else b""
            )
            if reason := refusal(status, page):
                self._refused.end(current, f"robots.txt {reason}")
                return _disallow_all()
        if 400 <= status < 500:
            return _allow_all()
        if not 200 <= status < 300:
            return _disallow_all()
        try:
            lines = _robots_lines(body)
            parser = RobotFileParser()
            parser.parse(_merge_robots_groups(lines))
            delays = _parse_crawl_delays(lines)
        except Exception:  # noqa: BLE001 - an unparsable body is "disallow"
            return _disallow_all()
        return _HostRules(parser=parser, delays=delays)


def _redirect_target(current: str, location: object) -> str | None:
    """The absolute http(s) URL ``location`` points to from ``current``, or None."""
    if (
        not isinstance(location, str)
        or "\r" in location
        or "\n" in location
        or not location.strip()
    ):
        return None
    try:
        target = urljoin(current, location.strip())
        _split_http(target)
    except (CrawlPolicyError, ValueError):
        return None
    return target


def _check_interval(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CrawlPolicyError(f"{name} must be a finite number >= 0: {value!r}")
    seconds = float(value)
    if not math.isfinite(seconds) or seconds < 0:
        raise CrawlPolicyError(f"{name} must be a finite number >= 0: {value!r}")
    return seconds


def _host_key(host: object) -> str:
    """Normalise a bare hostname used as an override key."""
    if not isinstance(host, str):
        raise CrawlPolicyError(f"host must be a hostname string: {host!r}")
    key = host.strip().lower()
    if not key or any(ch in key for ch in "/:@?#") or any(ch.isspace() for ch in key):
        raise CrawlPolicyError(f"host must be a bare hostname without a port: {host!r}")
    return key


class HostRateLimiter:
    """Keeps requests to one host at least ``min_interval`` seconds apart.

    ``clock`` returns seconds from a monotonic source and ``sleep(seconds)``
    blocks; both are injected so tests never sleep. ``set_interval`` raises the
    spacing for one host (e.g. from its robots ``Crawl-delay``); it can never
    shorten it below ``min_interval``.
    """

    def __init__(
        self,
        min_interval: float,
        clock: Callable[[], float],
        sleep: Callable[[float], None],
    ) -> None:
        self._min_interval = _check_interval(min_interval, "min_interval")
        if not callable(clock) or not callable(sleep):
            raise CrawlPolicyError("clock and sleep must be callable")
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._host_locks: dict[str, threading.Lock] = {}
        self._last: dict[str, float] = {}
        self._overrides: dict[str, float] = {}

    @property
    def min_interval(self) -> float:
        return self._min_interval

    def set_interval(self, host: str, seconds: float) -> None:
        """Set the spacing for ``host`` (a bare hostname, as in ``urlsplit``)."""
        key = _host_key(host)
        interval = _check_interval(seconds, "seconds")
        with self._lock:
            self._overrides[key] = interval

    def wait(self, url: str) -> None:
        """Sleep just long enough for this host's spacing, then record the call."""
        host = _origin(url)[1]
        with self._lock:
            host_lock = self._host_locks.get(host)
            if host_lock is None:
                host_lock = threading.Lock()
                self._host_locks[host] = host_lock
        with host_lock:
            with self._lock:
                interval = max(self._min_interval, self._overrides.get(host, 0.0))
                last = self._last.get(host)
            now = float(self._clock())
            if last is not None and now - last < interval:
                self._sleep(interval - (now - last))
                now = float(self._clock())
            with self._lock:
                self._last[host] = now
