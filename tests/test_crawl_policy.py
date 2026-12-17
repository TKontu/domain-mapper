"""Tests for the crawl politeness policy (CR-02).

robots.txt is reached only through the injected ``fetch_robots`` callable and
the rate limiter through an injected clock and sleep, so this suite never
touches the network and never really sleeps. Fixtures use example.com /
example.org only (D-003).
"""

from __future__ import annotations

import threading
import time
from typing import Any, SupportsIndex, overload

import pytest

from adapters.crawl_policy import (
    _MAX_CHALLENGE_BYTES,
    MAX_ROBOTS_BYTES,
    MAX_ROBOTS_MERGED_RULES,
    CrawlPolicyError,
    ExcludedDomains,
    ExcludingFetcher,
    HostRateLimiter,
    RefusedHosts,
    RobotsPolicy,
    _merge_robots_groups,
    _redirect_target,
    _robots_lines,
    _split_http,
)
from adapters.fetcher import FetchResult

ROBOTS_URL = "https://example.com/robots.txt"
USER_AGENT = "PoliteBot/1.0"

ALLOW_PRIVATE_ROBOTS = b"User-agent: *\nDisallow: /private\n"


class FakeRobots:
    """Canned ``(status, body)`` robots.txt responses keyed by URL.

    Every requested URL is recorded in :attr:`calls`; an unknown URL answers
    ``404`` (no robots.txt). A response that is an exception instance is
    raised, standing in for a transport failure. A parameterised response may
    also be a :class:`list` of responses, consumed in order.
    """

    def __init__(self, responses: dict[str, object] | None = None) -> None:
        self._responses = dict(responses or {})
        self.calls: list[str] = []

    def __call__(self, url: str) -> tuple[int, bytes] | tuple[int, bytes, str | None]:
        self.calls.append(url)
        response = self._responses.get(url, (404, b""))
        if isinstance(response, list):
            response = response.pop(0)
        if isinstance(response, BaseException):
            raise response
        assert isinstance(response, tuple)
        return response


class FakeClock:
    """Monotonic-looking clock whose ``sleep`` advances time."""

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def make_policy(
    body: bytes = ALLOW_PRIVATE_ROBOTS,
    *,
    status: int = 200,
    user_agent: str = USER_AGENT,
    url: str = ROBOTS_URL,
) -> tuple[RobotsPolicy, FakeRobots]:
    fetch = FakeRobots({url: (status, body)})
    return RobotsPolicy(fetch, user_agent), fetch


def make_limiter(min_interval: float = 1.0) -> tuple[HostRateLimiter, FakeClock]:
    clock = FakeClock()
    return HostRateLimiter(min_interval, clock.clock, clock.sleep), clock


# --- robots.txt -----------------------------------------------------------


def test_disallows_private_path_and_allows_public_path() -> None:
    policy, fetch = make_policy()
    assert policy.allowed("https://example.com/public/page") is True
    assert policy.allowed("https://example.com/private/secret") is False
    assert fetch.calls == [ROBOTS_URL]


def test_user_agent_section_is_used() -> None:
    body = b"User-agent: PoliteBot\nDisallow: /bot-only\n\nUser-agent: *\nDisallow: /everyone\n"
    polite, _ = make_policy(body, user_agent="PoliteBot/1.0")
    other, _ = make_policy(body, user_agent="OtherBot/1.0")
    assert polite.allowed("https://example.com/bot-only") is False
    assert polite.allowed("https://example.com/everyone") is True
    assert other.allowed("https://example.com/bot-only") is True
    assert other.allowed("https://example.com/everyone") is False


def test_one_fetch_per_scheme_and_host() -> None:
    fetch = FakeRobots({ROBOTS_URL: (200, ALLOW_PRIVATE_ROBOTS)})
    policy = RobotsPolicy(fetch, USER_AGENT)
    policy.allowed("https://example.com/a")
    policy.allowed("https://example.com/b")
    assert fetch.calls == [ROBOTS_URL]

    policy.allowed("https://example.org/a")
    assert fetch.calls == [ROBOTS_URL, "https://example.org/robots.txt"]

    policy.allowed("http://example.com/a")
    assert fetch.calls[-1] == "http://example.com/robots.txt"
    assert len(fetch.calls) == 3


def test_port_is_part_of_the_cache_key_and_the_robots_url() -> None:
    url = "https://example.com:8443/robots.txt"
    fetch = FakeRobots({url: (200, b"User-agent: *\nDisallow: /\n")})
    policy = RobotsPolicy(fetch, USER_AGENT)
    assert policy.allowed("https://example.com:8443/anything") is False
    assert policy.allowed("https://example.com:8443/other") is False
    assert fetch.calls == [url]


@pytest.mark.parametrize("status", [404, 410])
def test_missing_robots_allows_everything(status: int) -> None:
    policy, _ = make_policy(b"User-agent: *\nDisallow: /\n", status=status)
    assert policy.allowed("https://example.com/anything") is True


@pytest.mark.parametrize("status", [400, 401, 403, 404, 410, 429, 451])
def test_any_4xx_robots_allows_everything(status: int) -> None:
    # CR-19 / RFC 9309 §2.3.1.3: any 4xx (incl. 401/403) means "no robots.txt".
    policy, _ = make_policy(b"User-agent: *\nDisallow: /\n", status=status)
    assert policy.allowed("https://example.com/anything") is True


@pytest.mark.parametrize("status", [301, 500, 503])
def test_other_failure_statuses_disallow_and_are_cached(status: int) -> None:
    policy, fetch = make_policy(b"", status=status)
    assert policy.allowed("https://example.com/anything") is False
    assert policy.allowed("https://example.com/other") is False
    assert fetch.calls == [ROBOTS_URL]


@pytest.mark.parametrize(
    "error",
    [OSError("connection reset"), TimeoutError(), RuntimeError("boom")],
)
def test_fetch_exception_disallows_and_is_cached(error: BaseException) -> None:
    fetch = FakeRobots({ROBOTS_URL: error})
    policy = RobotsPolicy(fetch, USER_AGENT)
    assert policy.allowed("https://example.com/anything") is False
    assert policy.allowed("https://example.com/other") is False
    assert fetch.calls == [ROBOTS_URL]


def test_rules_within_the_body_cap_are_honoured() -> None:
    body = b"User-agent: *\nDisallow: /early\n" + b"# " + b"x" * MAX_ROBOTS_BYTES
    policy, _ = make_policy(body)
    assert policy.allowed("https://example.com/early") is False


def test_rules_beyond_the_body_cap_are_ignored() -> None:
    body = b"User-agent: *\n# " + b"x" * MAX_ROBOTS_BYTES + b"\nDisallow: /late\n"
    oversized, _ = make_policy(body)
    assert oversized.allowed("https://example.com/late") is True

    # Control: the very same rule is honoured when the body fits under the cap.
    small, _ = make_policy(b"User-agent: *\nDisallow: /late\n")
    assert small.allowed("https://example.com/late") is False


def test_oversized_invalid_utf8_body_does_not_crash() -> None:
    body = b"User-agent: *\n" + b"\xff\xfe" * (MAX_ROBOTS_BYTES // 2 + 16)
    policy, _ = make_policy(body)
    assert policy.allowed("https://example.com/anything") is True


def test_body_cap_is_512_kib() -> None:
    assert MAX_ROBOTS_BYTES == 512 * 1024


def test_crawl_delay_is_parsed_from_robots() -> None:
    policy, _ = make_policy(b"User-agent: *\nCrawl-delay: 2\n")
    delay = policy.crawl_delay("https://example.com/page")
    assert delay == 2.0
    assert isinstance(delay, float)


def test_crawl_delay_is_none_when_absent_or_robots_missing() -> None:
    absent, _ = make_policy(ALLOW_PRIVATE_ROBOTS)
    assert absent.crawl_delay("https://example.com/page") is None
    missing, _ = make_policy(b"", status=404)
    assert missing.crawl_delay("https://example.com/page") is None


def test_crawl_delay_accepts_a_decimal_value() -> None:
    policy, _ = make_policy(b"User-agent: *\nCrawl-delay: 1.5\n")
    delay = policy.crawl_delay("https://example.com/page")
    assert delay == 1.5
    assert isinstance(delay, float)


def test_zero_crawl_delay_is_kept() -> None:
    policy, _ = make_policy(b"User-agent: *\nCrawl-delay: 0\n")
    assert policy.crawl_delay("https://example.com/page") == 0.0


def test_decimal_crawl_delay_does_not_disturb_allow_rules() -> None:
    policy, _ = make_policy(b"User-agent: *\nCrawl-delay: 0.25\nDisallow: /private\n")
    assert policy.allowed("https://example.com/private/secret") is False
    assert policy.allowed("https://example.com/public") is True
    assert policy.crawl_delay("https://example.com/public") == 0.25


def test_crawl_delay_tolerates_space_and_a_trailing_comment() -> None:
    policy, _ = make_policy(b"User-agent: *\nCrawl-delay:   0.75   # politely\n")
    assert policy.crawl_delay("https://example.com/page") == 0.75


def test_specific_agent_delay_wins_over_the_star_fallback() -> None:
    body = b"User-agent: PoliteBot\nCrawl-delay: 4.5\n\nUser-agent: *\nCrawl-delay: 1\n"
    polite, _ = make_policy(body, user_agent="PoliteBot/1.0")
    other, _ = make_policy(body, user_agent="OtherBot/1.0")
    assert polite.crawl_delay("https://example.com/page") == 4.5
    assert other.crawl_delay("https://example.com/page") == 1.0


def test_matching_specific_group_without_delay_does_not_fall_back_to_star() -> None:
    # A group for our agent shadows the ``*`` group even when it carries no
    # Crawl-delay; the ``*`` group is only a fallback.
    body = b"User-agent: PoliteBot\nDisallow: /bot\n\nUser-agent: *\nCrawl-delay: 3\n"
    policy, _ = make_policy(body)
    assert policy.crawl_delay("https://example.com/page") is None


def test_crawl_delay_applies_to_every_agent_in_a_group() -> None:
    body = b"User-agent: ABot\nUser-agent: PoliteBot\nCrawl-delay: 2.5\n"
    policy, _ = make_policy(body)
    assert policy.crawl_delay("https://example.com/page") == 2.5


def test_the_longest_delay_of_the_groups_for_our_agent_counts() -> None:
    # RFC 9309 combines the groups of one user agent.
    for first, second in ((b"2.5", b"9"), (b"9", b"2.5")):
        body = (
            b"User-agent: PoliteBot\nCrawl-delay: " + first + b"\n\n"
            b"User-agent: politebot\nCrawl-delay: " + second + b"\n"
        )
        policy, _ = make_policy(body)
        assert policy.crawl_delay("https://example.com/page") == 9


@pytest.mark.parametrize("agent", [b"PoliteBot", b"*"])
def test_a_delay_in_a_later_group_for_the_same_agent_is_not_lost(agent: bytes) -> None:
    body = (
        b"User-agent: " + agent + b"\nDisallow: /a\n"
        b"User-agent: OtherBot\nCrawl-delay: 30\n"
        b"User-agent: " + agent + b"\nCrawl-delay: 9\n"
    )
    policy, _ = make_policy(body)
    assert policy.crawl_delay("https://example.com/page") == 9


def test_a_group_shared_with_the_star_counts_for_our_agent() -> None:
    body = (
        b"User-agent: *\nUser-agent: PoliteBot\nCrawl-delay: 9\n\n"
        b"User-agent: PoliteBot\nDisallow: /a\n\nUser-agent: *\nCrawl-delay: 30\n"
    )
    policy, _ = make_policy(body)
    assert policy.crawl_delay("https://example.com/page") == 9


def test_the_longest_delay_inside_one_group_counts() -> None:
    policy, _ = make_policy(b"User-agent: *\nCrawl-delay: 9\nCrawl-delay: 2\n")
    assert policy.crawl_delay("https://example.com/page") == 9


#: Lines that end no group (CRAWL-727).
GAPS = {
    "blank": b"\n",
    "several": b"\n\n\n",
    "crlf": b"\r\n\r\n",
    "spaces": b"  \t \n",
    "comment": b"# note\n",
    "comment-between-blanks": b"\n  # note\n\n",
    "sitemap": b"\nSitemap: https://example.com/sitemap.xml\n\n",
}


#: File with ``GAP`` in it, our agent, the barred paths, the allowed paths and the delay.
GAP_FILES = {
    "after-a-rule": (
        b"User-agent: *\nAllow: /a\nGAPDisallow: /b\nGAPCrawl-delay: 10\n",
        (USER_AGENT, ["/b"], ["/a"], 10),
    ),
    "before-the-first-rule": (
        b"User-agent: *\nGAPDisallow: /b\nCrawl-delay: 10\n",
        (USER_AGENT, ["/b"], ["/a"], 10),
    ),
    "between-agents-first": (
        b"User-agent: PoliteBot\nGAPUser-agent: OtherBot\nDisallow: /b\nCrawl-delay: 10\n",
        (USER_AGENT, ["/b"], ["/a"], 10),
    ),
    "between-agents-second": (
        b"User-agent: PoliteBot\nGAPUser-agent: OtherBot\nDisallow: /b\nCrawl-delay: 10\n",
        ("OtherBot/1.0", ["/b"], ["/a"], 10),
    ),
    "two-groups-own": (
        b"User-agent: *\nDisallow: /a\nCrawl-delay: 30\nGAP"
        b"User-agent: PoliteBot\nDisallow: /b\nGAPCrawl-delay: 2\n",
        (USER_AGENT, ["/b"], ["/a"], 2),
    ),
    "two-groups-star": (
        b"User-agent: *\nDisallow: /a\nCrawl-delay: 30\nGAP"
        b"User-agent: PoliteBot\nDisallow: /b\nGAPCrawl-delay: 2\n",
        ("OtherBot/1.0", ["/a"], ["/b"], 30),
    ),
}


@pytest.mark.parametrize("gap", GAPS.values(), ids=GAPS.keys())
@pytest.mark.parametrize(("body", "expected"), GAP_FILES.values(), ids=GAP_FILES.keys())
def test_a_gap_changes_no_rule(
    body: bytes, expected: tuple[str, list[str], list[str], float], gap: bytes
) -> None:
    agent, barred, allowed, _ = expected
    policy, _ = make_policy(body.replace(b"GAP", gap), user_agent=agent)
    assert [p for p in barred if policy.allowed(f"https://example.com{p}")] == []
    assert [p for p in allowed if not policy.allowed(f"https://example.com{p}")] == []


@pytest.mark.parametrize("gap", GAPS.values(), ids=GAPS.keys())
@pytest.mark.parametrize(("body", "expected"), GAP_FILES.values(), ids=GAP_FILES.keys())
def test_a_gap_changes_no_delay(
    body: bytes, expected: tuple[str, list[str], list[str], float], gap: bytes
) -> None:
    policy, _ = make_policy(body.replace(b"GAP", gap), user_agent=expected[0])
    assert policy.crawl_delay("https://example.com/a") == expected[3]


def test_request_rate_alone_still_defines_a_specific_group() -> None:
    # The stdlib treats request-rate as starting a group, so this group still
    # shadows the ``*`` delay even though it carries no Crawl-delay.
    body = b"User-agent: PoliteBot\nRequest-rate: 1/5\n\nUser-agent: *\nCrawl-delay: 3\n"
    policy, _ = make_policy(body)
    assert policy.crawl_delay("https://example.com/page") is None


def test_an_invalid_later_delay_keeps_an_earlier_valid_one() -> None:
    # Parity with the stdlib: an unparsable value leaves the group's delay as-is.
    body = b"User-agent: *\nCrawl-delay: 1.5\nCrawl-delay: nope\n"
    policy, _ = make_policy(body)
    assert policy.crawl_delay("https://example.com/page") == 1.5


@pytest.mark.parametrize(
    "value",
    [
        "",
        "abc",
        "-1",
        "-0.5",
        "+1.5",
        "inf",
        "-inf",
        "Infinity",
        "nan",
        "NaN",
        "1e3",
        "1.5.2",
        "1,5",
        "1.5s",
        "1_0",
        "9" * 400,  # overflows float() to inf
    ],
)
def test_invalid_crawl_delay_values_are_none(value: str) -> None:
    policy, _ = make_policy(f"User-agent: *\nCrawl-delay: {value}\n".encode())
    assert policy.crawl_delay("https://example.com/page") is None


@pytest.mark.parametrize("status", [404, 500])
def test_crawl_delay_is_none_for_blanket_rules(status: int) -> None:
    policy, _ = make_policy(b"User-agent: *\nCrawl-delay: 1.5\n", status=status)
    assert policy.crawl_delay("https://example.com/page") is None


def test_crawl_delay_is_none_when_the_fetch_fails() -> None:
    fetch = FakeRobots({ROBOTS_URL: OSError("connection reset")})
    policy = RobotsPolicy(fetch, USER_AGENT)
    assert policy.crawl_delay("https://example.com/page") is None


def test_crawl_delay_beyond_the_body_cap_is_ignored() -> None:
    body = b"User-agent: *\n# " + b"x" * MAX_ROBOTS_BYTES + b"\nCrawl-delay: 5\n"
    policy, _ = make_policy(body)
    assert policy.crawl_delay("https://example.com/page") is None


@pytest.mark.parametrize(
    "url",
    ["", "example.com/page", "ftp://example.com/x", "https:///path", "mailto:a@example.com"],
)
def test_policy_rejects_non_http_urls(url: str) -> None:
    policy, fetch = make_policy()
    with pytest.raises(CrawlPolicyError):
        policy.allowed(url)
    with pytest.raises(CrawlPolicyError):
        policy.crawl_delay(url)
    assert fetch.calls == []


def test_policy_rejects_an_unparsable_port() -> None:
    policy, _ = make_policy()
    with pytest.raises(CrawlPolicyError):
        policy.allowed("https://example.com:notaport/x")


@pytest.mark.parametrize("agent", ["", "   "])
def test_policy_requires_a_user_agent(agent: str) -> None:
    with pytest.raises(CrawlPolicyError):
        RobotsPolicy(FakeRobots(), agent)


# --- per-host rate limiter ------------------------------------------------


def test_first_call_for_a_host_never_sleeps() -> None:
    limiter, clock = make_limiter(2.0)
    limiter.wait("https://example.com/a")
    assert clock.sleeps == []


def test_same_host_calls_are_spaced_by_the_minimum_interval() -> None:
    limiter, clock = make_limiter(2.0)
    limiter.wait("https://example.com/a")
    limiter.wait("https://example.com/b")
    assert clock.sleeps == [pytest.approx(2.0)]
    limiter.wait("https://example.com/c")
    assert clock.sleeps == [pytest.approx(2.0), pytest.approx(2.0)]
    assert clock.now == pytest.approx(1004.0)


def test_different_hosts_never_wait_for_each_other() -> None:
    limiter, clock = make_limiter(5.0)
    limiter.wait("https://example.com/a")
    limiter.wait("https://example.org/a")
    limiter.wait("https://example.com/b")
    assert clock.sleeps == [pytest.approx(5.0)]


def test_no_sleep_when_the_interval_already_elapsed() -> None:
    limiter, clock = make_limiter(1.0)
    limiter.wait("https://example.com/a")
    clock.now += 10.0
    limiter.wait("https://example.com/b")
    assert clock.sleeps == []


def test_override_sets_a_longer_per_host_interval() -> None:
    limiter, clock = make_limiter(1.0)
    limiter.wait("https://example.com/a")
    limiter.set_interval("example.com", 7.5)
    limiter.wait("https://example.com/b")
    assert clock.sleeps == [pytest.approx(7.5)]

    limiter.wait("https://example.org/a")
    assert clock.sleeps == [pytest.approx(7.5)]
    limiter.wait("https://example.org/b")
    assert clock.sleeps == [pytest.approx(7.5), pytest.approx(1.0)]


def test_override_never_shortens_below_the_minimum() -> None:
    limiter, clock = make_limiter(5.0)
    limiter.wait("https://example.com/a")
    limiter.set_interval("example.com", 0.25)
    limiter.wait("https://example.com/b")
    assert clock.sleeps == [pytest.approx(5.0)]


def test_override_host_key_is_case_insensitive() -> None:
    limiter, clock = make_limiter(1.0)
    limiter.wait("https://example.com/a")
    limiter.set_interval("EXAMPLE.com", 3.0)
    limiter.wait("https://example.com/b")
    assert clock.sleeps == [pytest.approx(3.0)]


def test_zero_min_interval_never_sleeps() -> None:
    limiter, clock = make_limiter(0.0)
    limiter.wait("https://example.com/a")
    limiter.wait("https://example.com/b")
    assert clock.sleeps == []


@pytest.mark.parametrize("interval", [-1.0, float("nan"), float("inf"), True, "1.0"])
def test_rate_limiter_rejects_invalid_min_interval(interval: object) -> None:
    clock = FakeClock()
    with pytest.raises(CrawlPolicyError):
        HostRateLimiter(interval, clock.clock, clock.sleep)  # type: ignore[arg-type]


@pytest.mark.parametrize("seconds", [-0.5, float("nan"), float("inf"), True, "2"])
def test_set_interval_rejects_invalid_values(seconds: object) -> None:
    limiter, _ = make_limiter()
    with pytest.raises(CrawlPolicyError):
        limiter.set_interval("example.com", seconds)  # type: ignore[arg-type]


@pytest.mark.parametrize("host", ["", "   ", "https://example.com", "example.com/path", "a@b"])
def test_set_interval_rejects_non_host_keys(host: str) -> None:
    limiter, _ = make_limiter()
    with pytest.raises(CrawlPolicyError):
        limiter.set_interval(host, 1.0)


@pytest.mark.parametrize("url", ["", "example.com", "ftp://example.com/x"])
def test_rate_limiter_rejects_non_http_urls(url: str) -> None:
    limiter, clock = make_limiter()
    with pytest.raises(CrawlPolicyError):
        limiter.wait(url)
    assert clock.sleeps == []


def test_crawl_delay_can_feed_the_host_override() -> None:
    policy, _ = make_policy(b"User-agent: *\nCrawl-delay: 3\n")
    limiter, clock = make_limiter(0.5)
    delay = policy.crawl_delay("https://example.com/a")
    assert delay == 3.0
    limiter.set_interval("example.com", delay)
    limiter.wait("https://example.com/a")
    limiter.wait("https://example.com/b")
    assert clock.sleeps == [pytest.approx(3.0)]


A_URL = "https://a.example.com/robots.txt"
B_URL = "https://b.example.com/robots.txt"
C_URL = "https://c.example.com/robots.txt"


def test_least_recently_used_origin_is_evicted_and_refetched() -> None:
    fetch = FakeRobots()
    policy = RobotsPolicy(fetch, USER_AGENT, max_origins=2)
    for host in ("a", "b", "c"):
        policy.allowed(f"https://{host}.example.com/page")
    policy.allowed("https://a.example.com/page")
    assert fetch.calls == [A_URL, B_URL, C_URL, A_URL]


def test_touching_an_origin_keeps_it_cached() -> None:
    fetch = FakeRobots()
    policy = RobotsPolicy(fetch, USER_AGENT, max_origins=2)
    policy.allowed("https://a.example.com/page")
    policy.allowed("https://b.example.com/page")
    policy.allowed("https://a.example.com/other")
    policy.allowed("https://c.example.com/page")
    policy.allowed("https://a.example.com/page")
    assert fetch.calls == [A_URL, B_URL, C_URL]
    policy.allowed("https://b.example.com/page")
    assert fetch.calls == [A_URL, B_URL, C_URL, B_URL]


def test_cached_origin_is_fetched_once_under_a_bound() -> None:
    fetch = FakeRobots({A_URL: (200, ALLOW_PRIVATE_ROBOTS)})
    policy = RobotsPolicy(fetch, USER_AGENT, max_origins=1)
    assert policy.allowed("https://a.example.com/public")
    assert not policy.allowed("https://a.example.com/private")
    assert policy.crawl_delay("https://a.example.com/x") is None
    assert fetch.calls == [A_URL]


@pytest.mark.parametrize("bad", [0, -1, True, 1.5])
def test_invalid_max_origins_is_rejected(bad: object) -> None:
    with pytest.raises(CrawlPolicyError):
        RobotsPolicy(FakeRobots(), USER_AGENT, max_origins=bad)  # type: ignore[arg-type]


def test_default_bound_is_1024() -> None:
    fetch = FakeRobots()
    policy = RobotsPolicy(fetch, USER_AGENT)
    for i in range(1025):
        policy.allowed(f"https://h{i}.example.com/")
    policy.allowed("https://h1.example.com/")
    assert len(fetch.calls) == 1025
    policy.allowed("https://h0.example.com/")
    assert len(fetch.calls) == 1026


# --- CR-19: RFC 9309 §2.3.1 redirects -------------------------------------------------------

REDIRECT_BODY = b"User-agent: *\nCrawl-delay: 2.5\nDisallow: /private\n"


def _chain(n: int, final: object = (200, REDIRECT_BODY), status: int = 302) -> FakeRobots:
    """``ROBOTS_URL`` redirects ``n`` times through ``/r1..rn`` before ``final``."""
    responses: dict[str, object] = {}
    current = ROBOTS_URL
    for i in range(1, n + 1):
        target = f"https://example.com/r{i}"
        responses[current] = (status, b"", target)
        current = target
    responses[current] = final
    return FakeRobots(responses)


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirect_to_200_applies_rules_crawl_delay_and_disallow(status: int) -> None:
    fetch = _chain(1, status=status)
    policy = RobotsPolicy(fetch, USER_AGENT)
    assert policy.allowed("https://example.com/public") is True
    assert policy.allowed("https://example.com/private/x") is False
    assert policy.crawl_delay("https://example.com/") == 2.5
    assert fetch.calls == [ROBOTS_URL, "https://example.com/r1"]


def test_redirect_to_other_host_rules_apply_to_original_host_and_cache() -> None:
    fetch = FakeRobots(
        {
            ROBOTS_URL: (301, b"", "https://www.example.org/robots.txt"),
            "https://www.example.org/robots.txt": (200, REDIRECT_BODY),
        }
    )
    policy = RobotsPolicy(fetch, USER_AGENT)
    assert policy.allowed("https://example.com/private") is False
    assert policy.allowed("https://example.com/ok") is True
    assert policy.crawl_delay("https://example.com/") == 2.5
    assert fetch.calls == [ROBOTS_URL, "https://www.example.org/robots.txt"]


def test_chain_of_five_redirects_is_followed() -> None:
    policy = RobotsPolicy(_chain(5), USER_AGENT)
    assert policy.allowed("https://example.com/ok") is True
    assert policy.allowed("https://example.com/private") is False


def test_six_redirects_disallow_all() -> None:
    fetch = _chain(6)
    policy = RobotsPolicy(fetch, USER_AGENT)
    assert policy.allowed("https://example.com/ok") is False
    assert len(fetch.calls) == 6


def test_redirect_loop_disallows_all() -> None:
    fetch = FakeRobots(
        {
            ROBOTS_URL: (302, b"", "https://example.com/r1"),
            "https://example.com/r1": (302, b"", ROBOTS_URL),
        }
    )
    policy = RobotsPolicy(fetch, USER_AGENT)
    assert policy.allowed("https://example.com/ok") is False
    assert fetch.calls == [ROBOTS_URL, "https://example.com/r1"]


def test_relative_location_resolves_against_current_robots_url() -> None:
    fetch = FakeRobots(
        {
            ROBOTS_URL: (301, b"", "/sub/robots.txt"),
            "https://example.com/sub/robots.txt": (302, b"", "next.txt"),
            "https://example.com/sub/next.txt": (200, REDIRECT_BODY),
        }
    )
    policy = RobotsPolicy(fetch, USER_AGENT)
    assert policy.allowed("https://example.com/private") is False
    assert policy.allowed("https://example.com/ok") is True
    assert fetch.calls[-1] == "https://example.com/sub/next.txt"


@pytest.mark.parametrize("location", [None, "", "   ", "ftp://example.com/robots.txt", "http://"])
def test_missing_or_invalid_location_disallows_all(location: str | None) -> None:
    policy = RobotsPolicy(FakeRobots({ROBOTS_URL: (301, b"", location)}), USER_AGENT)
    assert policy.allowed("https://example.com/ok") is False


@pytest.mark.parametrize("status", [401, 403, 404, 410])
def test_4xx_after_redirect_allows_all(status: int) -> None:
    policy = RobotsPolicy(_chain(2, final=(status, b"")), USER_AGENT)
    assert policy.allowed("https://example.com/private") is True


@pytest.mark.parametrize("final", [(500, b""), OSError("reset")])
def test_5xx_or_exception_after_redirect_disallows_all(final: object) -> None:
    policy = RobotsPolicy(_chain(1, final=final), USER_AGENT)
    assert policy.allowed("https://example.com/ok") is False


def test_non_redirect_3xx_disallows_all() -> None:
    policy = RobotsPolicy(FakeRobots({ROBOTS_URL: (304, b"", "/x")}), USER_AGENT)
    assert policy.allowed("https://example.com/ok") is False


# --- CRAWL-737: RFC 9309 §2.2.1 repeated User-agent groups ----------------------------------


def _parsed_entries(policy: RobotsPolicy, url: str = "https://example.com/page") -> list[object]:
    parser: Any = policy._rules_for(url).parser
    assert parser is not None
    entries = list(parser.entries)
    if parser.default_entry is not None and parser.default_entry not in entries:
        entries.append(parser.default_entry)
    return entries


def test_repeated_star_groups_merge_into_one_entry_and_enforce_all_rules() -> None:
    body = (
        b"User-agent: *\nDisallow: /first\n\nUser-agent: *\nAllow: /second/ok\nDisallow: /second\n"
    )
    policy, _ = make_policy(body)
    assert policy.allowed("https://example.com/first/x") is False
    assert policy.allowed("https://example.com/second/secret") is False
    assert policy.allowed("https://example.com/second/ok") is True
    assert policy.allowed("https://example.com/public") is True

    entries = _parsed_entries(policy)
    agents = [agent.lower() for entry in entries for agent in entry.useragents]  # type: ignore[attr-defined]
    assert agents == ["*"]
    assert len(entries) == 1


def test_repeated_specific_agent_groups_merge_case_insensitively() -> None:
    body = (
        b"User-agent: Research-Crawler\nDisallow: /first\n\n"
        b"User-agent: *\nDisallow: /star-only\n\n"
        b"User-agent: research-crawler\nAllow: /second/ok\nDisallow: /second\n"
    )
    crawler, _ = make_policy(body, user_agent="Research-Crawler/1.0")
    other, _ = make_policy(body, user_agent="OtherBot/1.0")

    assert crawler.allowed("https://example.com/first") is False
    assert crawler.allowed("https://example.com/second/secret") is False
    assert crawler.allowed("https://example.com/second/ok") is True
    assert crawler.allowed("https://example.com/star-only") is True

    assert other.allowed("https://example.com/star-only") is False
    assert other.allowed("https://example.com/first") is True
    assert other.allowed("https://example.com/second/secret") is True

    entries = _parsed_entries(crawler)
    agents = [agent.lower() for entry in entries for agent in entry.useragents]  # type: ignore[attr-defined]
    assert agents == ["research-crawler", "*"]
    assert len(entries) == 2


def test_multi_agent_group_and_later_single_agent_group_merge_independently() -> None:
    body = (
        b"User-agent: AgentA\nUser-agent: AgentB\nDisallow: /shared\n\n"
        b"User-agent: agenta\nDisallow: /a-only\n"
    )
    agent_a, _ = make_policy(body, user_agent="AgentA/1.0")
    agent_b, _ = make_policy(body, user_agent="AgentB/1.0")

    assert agent_a.allowed("https://example.com/shared/x") is False
    assert agent_a.allowed("https://example.com/a-only/x") is False
    assert agent_a.allowed("https://example.com/public") is True

    assert agent_b.allowed("https://example.com/shared/x") is False
    assert agent_b.allowed("https://example.com/a-only/x") is True
    assert agent_b.allowed("https://example.com/public") is True

    entries = _parsed_entries(agent_a)
    agents = [agent.lower() for entry in entries for agent in entry.useragents]  # type: ignore[attr-defined]
    assert agents == ["agenta", "agentb"]
    assert len(entries) == 2


def test_repeated_groups_preserve_agent_and_rule_order_for_parser(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from urllib.robotparser import RobotFileParser

    captured: list[list[str]] = []
    real_parse = RobotFileParser.parse

    def spy_parse(self: RobotFileParser, lines: object) -> None:
        materialized = list(lines)  # type: ignore[call-overload]
        captured.append(materialized)
        real_parse(self, materialized)

    monkeypatch.setattr(RobotFileParser, "parse", spy_parse)

    body = (
        b"User-agent: Research-Crawler\n"
        b"Disallow: /a # trailing comment\n"
        b"User-agent: AgentB\n"
        b"User-agent: research-crawler\n"
        b"Allow: /b/ok\n"
        b"Disallow: /b\n"
        b"User-agent: *\n"
        b"Disallow: /star1\n"
        b"User-agent: *\n"
        b"Disallow: /star2\n"
    )
    policy, _ = make_policy(body, user_agent="Research-Crawler/1.0")
    assert policy.allowed("https://example.com/a") is False
    assert captured == [
        [
            "User-agent: research-crawler",
            "Disallow: /a",
            "Allow: /b/ok",
            "Disallow: /b",
            "User-agent: agentb",
            "Allow: /b/ok",
            "Disallow: /b",
            "User-agent: *",
            "Disallow: /star1",
            "Disallow: /star2",
        ]
    ]


def test_delay_only_group_still_shadows_star_for_allowed() -> None:
    body = b"User-agent: PoliteBot\nCrawl-delay: 5\n\nUser-agent: *\nDisallow: /secret\n"
    polite, _ = make_policy(body, user_agent="PoliteBot/1.0")
    other, _ = make_policy(body, user_agent="OtherBot/1.0")

    assert polite.allowed("https://example.com/secret") is True
    assert polite.crawl_delay("https://example.com/secret") == 5.0
    assert other.allowed("https://example.com/secret") is False


def test_duplicate_agent_in_same_group_does_not_duplicate_rules(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from urllib.robotparser import RobotFileParser

    captured: list[list[str]] = []
    real_parse = RobotFileParser.parse

    def spy_parse(self: RobotFileParser, lines: object) -> None:
        materialized = list(lines)  # type: ignore[call-overload]
        captured.append(materialized)
        real_parse(self, materialized)

    monkeypatch.setattr(RobotFileParser, "parse", spy_parse)

    body = b"User-agent: PoliteBot\nUser-agent: politebot\nDisallow: /a\n"
    policy, _ = make_policy(body)
    assert policy.allowed("https://example.com/a") is False
    assert captured == [["User-agent: politebot", "Disallow: /a"]]


def test_percent_encoded_user_agents_round_trip_without_wildcard_or_double_unquote(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from urllib.robotparser import RobotFileParser

    captured: list[list[str]] = []
    real_parse = RobotFileParser.parse

    def spy_parse(self: RobotFileParser, lines: object) -> None:
        materialized = list(lines)  # type: ignore[call-overload]
        captured.append(materialized)
        real_parse(self, materialized)

    monkeypatch.setattr(RobotFileParser, "parse", spy_parse)

    body = (
        b"User-agent: %23badbot\nDisallow: /\n\n"
        b"User-agent: %20\nDisallow: /\n\n"
        b"User-agent: foo%2520bar\nDisallow: /only-foo\n"
    )
    crawler, _ = make_policy(body, user_agent="Research-Crawler/1.0")
    assert crawler.allowed("https://example.com/a") is True
    assert captured == [
        [
            "User-agent: %23badbot",
            "Disallow: /",
            "User-agent: %20",
            "Disallow: /",
            "User-agent: foo%2520bar",
            "Disallow: /only-foo",
        ]
    ]

    # Single-group parity with stdlib RobotFileParser: foo%2520bar never double-unquotes
    # to "foo bar", and matches the same agent spelling as stdlib on both 3.12 and 3.14.
    foo_body = b"User-agent: foo%2520bar\nDisallow: /only-foo\n"
    raw_rp = RobotFileParser()
    real_parse(raw_rp, foo_body.decode().splitlines())

    for ua in ("foo bar/1.0", "foo%20bar/1.0", "foo%2520bar/1.0"):
        policy, _ = make_policy(foo_body, user_agent=ua)
        assert policy.allowed("https://example.com/only-foo") is raw_rp.can_fetch(
            ua, "https://example.com/only-foo"
        )
    foo_space, _ = make_policy(foo_body, user_agent="foo bar/1.0")
    assert foo_space.allowed("https://example.com/only-foo") is True


def test_merge_robots_groups_caps_expanded_rules() -> None:
    lines = [
        "User-agent: agent-a",
        "User-agent: agent-b",
        "User-agent: agent-c",
        "Disallow: /one",
        "Disallow: /two",
    ]
    merged = _merge_robots_groups(lines, max_rules=6)
    assert len(merged) == 9  # 3 User-agent lines + 6 Disallow lines

    with pytest.raises(CrawlPolicyError):
        _merge_robots_groups(lines, max_rules=5)

    # Cumulative across multiple groups.
    multi_group = [
        "User-agent: agent-a",
        "Disallow: /1",
        "Disallow: /2",
        "Disallow: /3",
        "User-agent: agent-b",
        "Disallow: /4",
        "Disallow: /5",
        "Disallow: /6",
    ]
    assert len(_merge_robots_groups(multi_group, max_rules=6)) == 8
    with pytest.raises(CrawlPolicyError):
        _merge_robots_groups(multi_group, max_rules=5)

    # Delay-only groups still count at least 1 rule slot per agent.
    delay_only = [
        "User-agent: agent-a",
        "User-agent: agent-b",
        "User-agent: agent-c",
        "Crawl-delay: 2",
    ]
    assert len(_merge_robots_groups(delay_only, max_rules=3)) == 6
    with pytest.raises(CrawlPolicyError):
        _merge_robots_groups(delay_only, max_rules=2)


@pytest.mark.parametrize("bad_max", [0, -1, True, False, 1.5, "10"])
def test_merge_robots_groups_rejects_invalid_max_rules(bad_max: object) -> None:
    with pytest.raises(CrawlPolicyError):
        _merge_robots_groups(["User-agent: *", "Disallow: /"], max_rules=bad_max)  # type: ignore[arg-type]


def test_over_cap_multi_agent_robots_fails_closed() -> None:
    assert MAX_ROBOTS_MERGED_RULES == 100_000
    # 500 agents x 250 rules = 125,000 expanded rules (> MAX_ROBOTS_MERGED_RULES).
    agents = "".join(f"User-agent: bot-{i}\n" for i in range(500))
    rules = "".join(f"Disallow: /p/{j}\n" for j in range(250))
    body = f"{agents}Crawl-delay: 3\n{rules}".encode()
    assert len(body) <= MAX_ROBOTS_BYTES

    with pytest.raises(CrawlPolicyError):
        _merge_robots_groups(_robots_lines(body))

    policy, _ = make_policy(body, user_agent="PoliteBot/1.0")
    assert policy.allowed("https://example.com/public") is False
    assert policy.crawl_delay("https://example.com/public") is None


def test_pathological_512kib_multi_agent_robots_fails_closed_in_bounded_memory() -> None:
    # Realistic ~512 KiB pathological file: 4,000 User-agent lines + 4,000 Disallow lines
    # would expand to 16,000,000 rules without MAX_ROBOTS_MERGED_RULES.
    agents = "".join(f"User-agent: crawler-bot-{i:04d}\n" for i in range(4000))
    rules = "".join(f"Disallow: /section/{j:04d}/" + ("x" * 70) + "\n" for j in range(4000))
    body = f"{agents}Crawl-delay: 2\n{rules}".encode()
    assert 450 * 1024 <= len(body) <= MAX_ROBOTS_BYTES

    with pytest.raises(CrawlPolicyError):
        _merge_robots_groups(_robots_lines(body))

    policy, _ = make_policy(body, user_agent="crawler-bot-0000/1.0")
    assert policy.allowed("https://example.com/public") is False
    assert policy.allowed("https://example.com/") is False
    assert policy.crawl_delay("https://example.com/public") is None


def test_normal_multi_agent_robots_below_cap_unchanged() -> None:
    body = (
        b"User-agent: BotOne\n"
        b"User-agent: BotTwo\n"
        b"Disallow: /private\n"
        b"Allow: /private/open\n"
        b"Crawl-delay: 2\n"
        b"User-agent: *\n"
        b"Disallow: /admin\n"
    )
    assert _merge_robots_groups(_robots_lines(body)) == [
        "User-agent: botone",
        "Disallow: /private",
        "Allow: /private/open",
        "User-agent: bottwo",
        "Disallow: /private",
        "Allow: /private/open",
        "User-agent: *",
        "Disallow: /admin",
    ]
    bot_one, _ = make_policy(body, user_agent="BotOne/1.0")
    assert bot_one.allowed("https://example.com/private") is False
    assert bot_one.allowed("https://example.com/private/open") is True
    assert bot_one.allowed("https://example.com/admin") is True
    assert bot_one.crawl_delay("https://example.com/private") == 2.0


# --- CR-748: thread safety -------------------------------------------------------------------


def test_robots_policy_coalesces_concurrent_cold_fetches_for_same_origin() -> None:
    threads_count = 8
    start_barrier = threading.Barrier(threads_count)
    fetch_entered = threading.Event()
    release_fetch = threading.Event()
    fetch_lock = threading.Lock()
    fetch_calls: list[str] = []

    def fetch(url: str) -> tuple[int, bytes]:
        with fetch_lock:
            fetch_calls.append(url)
        fetch_entered.set()
        assert release_fetch.wait(timeout=5.0)
        return (200, ALLOW_PRIVATE_ROBOTS)

    policy = RobotsPolicy(fetch, USER_AGENT)
    results: list[tuple[bool, bool]] = []
    results_lock = threading.Lock()
    errors: list[BaseException] = []

    def worker(idx: int) -> None:
        try:
            start_barrier.wait(timeout=5.0)
            allowed_public = policy.allowed(f"https://example.com/public/{idx}")
            allowed_private = policy.allowed(f"https://example.com/private/{idx}")
            with results_lock:
                results.append((allowed_public, allowed_private))
        except BaseException as exc:  # noqa: BLE001
            with results_lock:
                errors.append(exc)

    workers = [threading.Thread(target=worker, args=(i,)) for i in range(threads_count)]
    for t in workers:
        t.start()

    assert fetch_entered.wait(timeout=5.0)
    # Give sibling threads a moment to reach _rules_for while the first fetch is in flight.
    time.sleep(0.02)
    release_fetch.set()

    for t in workers:
        t.join(timeout=5.0)
        assert not t.is_alive()

    assert not errors
    assert len(fetch_calls) == 1
    assert results == [(True, False)] * threads_count


def test_robots_policy_fetches_different_origins_in_parallel() -> None:
    fetch_barrier = threading.Barrier(2)
    errors: list[BaseException] = []
    results: dict[str, bool] = {}
    lock = threading.Lock()

    def fetch(url: str) -> tuple[int, bytes]:
        fetch_barrier.wait(timeout=5.0)
        if "a.example" in url:
            return (200, b"User-agent: *\nDisallow: /a-secret\n")
        return (200, b"User-agent: *\nDisallow: /b-secret\n")

    policy = RobotsPolicy(fetch, USER_AGENT)

    def worker(host: str, path: str) -> None:
        try:
            verdict = policy.allowed(f"https://{host}{path}")
            with lock:
                results[host] = verdict
        except BaseException as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)

    t1 = threading.Thread(target=worker, args=("a.example", "/a-secret"))
    t2 = threading.Thread(target=worker, args=("b.example", "/ok"))
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)
    assert not t1.is_alive() and not t2.is_alive()
    assert not errors
    assert results == {"a.example": False, "b.example": True}


def test_robots_policy_concurrent_lru_eviction_stays_bounded() -> None:
    max_origins = 8
    threads_count = 8
    origins_per_thread = 40
    start_barrier = threading.Barrier(threads_count)
    errors: list[BaseException] = []
    errors_lock = threading.Lock()

    def fetch(url: str) -> tuple[int, bytes]:
        return (200, ALLOW_PRIVATE_ROBOTS)

    policy = RobotsPolicy(fetch, USER_AGENT, max_origins=max_origins)

    def worker(tid: int) -> None:
        try:
            start_barrier.wait(timeout=5.0)
            for i in range(origins_per_thread):
                host = f"h{(tid * 7 + i) % 32}.example"
                assert policy.allowed(f"https://{host}/ok") is True
                assert policy.allowed(f"https://{host}/private") is False
                assert len(policy._cache) <= max_origins
        except BaseException as exc:  # noqa: BLE001
            with errors_lock:
                errors.append(exc)

    workers = [threading.Thread(target=worker, args=(i,)) for i in range(threads_count)]
    for t in workers:
        t.start()
    for t in workers:
        t.join(timeout=10.0)
        assert not t.is_alive()

    assert not errors
    assert len(policy._cache) <= max_origins


def test_rate_limiter_serializes_same_host_without_losing_spacing() -> None:
    threads_count = 8
    interval = 1.0
    start_barrier = threading.Barrier(threads_count)
    clock_lock = threading.Lock()
    now = 0.0
    sleeps: list[float] = []

    def clock() -> float:
        # Tiny real yield exposes any unsynchronized read-then-sleep race deterministically.
        time.sleep(0.002)
        with clock_lock:
            return now

    def sleep(dt: float) -> None:
        nonlocal now
        with clock_lock:
            sleeps.append(dt)
            now += dt

    limiter = HostRateLimiter(interval, clock, sleep)
    errors: list[BaseException] = []
    errors_lock = threading.Lock()

    def worker(idx: int) -> None:
        try:
            start_barrier.wait(timeout=5.0)
            limiter.wait(f"https://example.com/p/{idx}")
        except BaseException as exc:  # noqa: BLE001
            with errors_lock:
                errors.append(exc)

    workers = [threading.Thread(target=worker, args=(i,)) for i in range(threads_count)]
    for t in workers:
        t.start()
    for t in workers:
        t.join(timeout=10.0)
        assert not t.is_alive()

    assert not errors
    assert len(sleeps) == threads_count - 1
    assert all(dt == pytest.approx(interval) for dt in sleeps)
    assert now == pytest.approx((threads_count - 1) * interval)


def test_rate_limiter_allows_different_hosts_to_sleep_in_parallel() -> None:
    sleep_barrier = threading.Barrier(2)
    clock_lock = threading.Lock()
    now = 0.0
    errors: list[BaseException] = []

    def clock() -> float:
        with clock_lock:
            return now

    def sleep(dt: float) -> None:
        nonlocal now
        sleep_barrier.wait(timeout=5.0)
        with clock_lock:
            now += dt

    limiter = HostRateLimiter(1.0, clock, sleep)
    # Prime both hosts so the next wait on each host must call sleep().
    limiter.wait("https://a.example/1")
    limiter.wait("https://b.example/1")

    def worker(url: str) -> None:
        try:
            limiter.wait(url)
        except BaseException as exc:  # noqa: BLE001
            with clock_lock:
                errors.append(exc)

    t1 = threading.Thread(target=worker, args=("https://a.example/2",))
    t2 = threading.Thread(target=worker, args=("https://b.example/2",))
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)
    assert not t1.is_alive() and not t2.is_alive()
    assert not errors


def test_rate_limiter_set_interval_concurrent_with_wait() -> None:
    clock_lock = threading.Lock()
    now = 0.0

    def clock() -> float:
        with clock_lock:
            return now

    def sleep(dt: float) -> None:
        nonlocal now
        with clock_lock:
            now += dt

    limiter = HostRateLimiter(0.5, clock, sleep)
    stop = threading.Event()
    errors: list[BaseException] = []

    def updater() -> None:
        try:
            for i in range(200):
                limiter.set_interval("example.com", 0.5 + (i % 5) * 0.25)
        except BaseException as exc:  # noqa: BLE001
            with clock_lock:
                errors.append(exc)
        finally:
            stop.set()

    def waiter() -> None:
        try:
            while not stop.is_set():
                limiter.wait("https://example.com/page")
        except BaseException as exc:  # noqa: BLE001
            with clock_lock:
                errors.append(exc)

    t_up = threading.Thread(target=updater)
    t_wait = threading.Thread(target=waiter)
    t_up.start()
    t_wait.start()
    t_up.join(timeout=5.0)
    t_wait.join(timeout=5.0)
    assert not t_up.is_alive() and not t_wait.is_alive()
    assert not errors


def test_excluded_domains_concurrent_refuse_loses_zero_entries() -> None:
    threads_count = 8
    urls_per_thread = 100
    start_barrier = threading.Barrier(threads_count)
    excluded = ExcludedDomains(["blocked.example"])
    errors: list[BaseException] = []
    errors_lock = threading.Lock()

    def worker(tid: int) -> None:
        try:
            start_barrier.wait(timeout=5.0)
            for i in range(urls_per_thread):
                assert excluded.refuse(f"https://sub.blocked.example/t{tid}/{i}") is True
                assert excluded.refuse(f"https://allowed.example/t{tid}/{i}") is False
        except BaseException as exc:  # noqa: BLE001
            with errors_lock:
                errors.append(exc)

    workers = [threading.Thread(target=worker, args=(i,)) for i in range(threads_count)]
    for t in workers:
        t.start()
    for t in workers:
        t.join(timeout=10.0)
        assert not t.is_alive()

    assert not errors
    assert excluded.refused == threads_count * urls_per_thread


def test_refused_hosts_concurrent_end_leave_out_and_reasons() -> None:
    threads_count = 8
    hosts_per_thread = 50
    start_barrier = threading.Barrier(threads_count)
    refused = RefusedHosts()
    errors: list[BaseException] = []
    errors_lock = threading.Lock()

    def worker(tid: int) -> None:
        try:
            start_barrier.wait(timeout=5.0)
            for i in range(hosts_per_thread):
                url = f"https://host-{tid}-{i}.example/page"
                reason = "status=403" if i % 2 == 0 else "status=429"
                refused.end(url, reason)
                assert refused.reason(url) == reason
                assert refused.leave_out(url) == reason
                if i % 5 == 0:
                    _ = refused.reasons()
        except BaseException as exc:  # noqa: BLE001
            with errors_lock:
                errors.append(exc)

    workers = [threading.Thread(target=worker, args=(i,)) for i in range(threads_count)]
    for t in workers:
        t.start()
    for t in workers:
        t.join(timeout=10.0)
        assert not t.is_alive()

    assert not errors
    total = threads_count * hosts_per_thread
    counts = refused.reasons()
    assert counts == {"status=403": total // 2, "status=429": total // 2}
    assert refused.not_asked == total


# --- AD-767C hardening ------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://example.com/a\r\nb",
        "https://example.com/a\nb",
        "https://example.com/a\rb",
        "http://[::1/path",
        "https://[bad",
        "https://example.com:99999/path",
        "https://example.com:abc/path",
        "https://example.com:-1/path",
    ],
)
def test_split_http_rejects_crlf_malformed_url_and_bad_port(bad_url: str) -> None:
    with pytest.raises(CrawlPolicyError):
        _split_http(bad_url)


@pytest.mark.parametrize(
    "bad_location",
    [
        "https://example.com/robots2.txt\r\n",
        "\r\nhttps://example.com/robots2.txt",
        "/robots2.txt\r\nX-Injected: 1",
        "/robots2.txt\n",
        "/robots2.txt\r",
        "https://example.com:99999/robots2.txt",
        "https://example.com:abc/robots2.txt",
        "http://[::1/robots2.txt",
    ],
)
def test_redirect_target_rejects_crlf_and_invalid_port(bad_location: str) -> None:
    assert _redirect_target(ROBOTS_URL, bad_location) is None


@pytest.mark.parametrize(
    "bad_location",
    [
        "https://example.com/robots2.txt\r\n",
        "/robots2.txt\nX-Injected: 1",
        "https://example.com:99999/robots2.txt",
    ],
)
def test_robots_policy_disallows_on_crlf_or_bad_port_redirect(bad_location: str) -> None:
    fetch = FakeRobots(
        {
            ROBOTS_URL: (301, b"", bad_location),
            "https://example.com/robots2.txt": (200, b"User-agent: *\nDisallow:\n"),
        }
    )
    policy = RobotsPolicy(fetch, USER_AGENT)
    assert policy.allowed("https://example.com/page") is False
    assert fetch.calls == [ROBOTS_URL]


@pytest.mark.parametrize(
    "bad_ua",
    [
        "PoliteBot/1.0\r\nX-Injected: 1",
        "PoliteBot/1.0\n",
        "PoliteBot/1.0\r",
        "\rPoliteBot/1.0",
    ],
)
def test_robots_policy_rejects_crlf_in_user_agent(bad_ua: str) -> None:
    with pytest.raises(CrawlPolicyError):
        RobotsPolicy(FakeRobots(), bad_ua)


def test_robots_load_slices_large_body_before_refusal_check() -> None:
    class TrackingBytearray(bytearray):
        def __init__(self, data: bytes) -> None:
            super().__init__(data)
            self.slice_stops: list[int | None] = []

        @overload
        def __getitem__(self, key: SupportsIndex, /) -> int: ...

        @overload
        def __getitem__(self, key: slice, /) -> bytearray: ...

        def __getitem__(self, key: SupportsIndex | slice, /) -> int | bytearray:
            if isinstance(key, slice):
                self.slice_stops.append(key.stop)
                return super().__getitem__(key)
            return super().__getitem__(key)

    challenge_prefix = b"<html><script>window._cf_chl_opt = {};</script></html>"
    oversized = TrackingBytearray(challenge_prefix + b" " * (_MAX_CHALLENGE_BYTES + 1024))
    refused = RefusedHosts()
    fetch = FakeRobots({ROBOTS_URL: (404, oversized)})
    policy = RobotsPolicy(fetch, USER_AGENT, refused=refused)
    assert policy.allowed("https://example.com/page") is True
    assert refused.reason("https://example.com/page") is None
    assert _MAX_CHALLENGE_BYTES + 1 in oversized.slice_stops


def test_robots_load_detects_challenge_in_small_bytearray() -> None:
    challenge = bytearray(b"<html><script>window._cf_chl_opt = {};</script></html>")
    refused = RefusedHosts()
    fetch = FakeRobots({ROBOTS_URL: (200, challenge)})
    policy = RobotsPolicy(fetch, USER_AGENT, refused=refused)
    assert policy.allowed("https://example.com/page") is False
    assert refused.reason("https://example.com/page") == "robots.txt challenge=cloudflare"


class _StubFetcher:
    def __init__(self, final_url: str = "https://example.com/ok") -> None:
        self.final_url = final_url
        self.calls: list[str] = []

    def fetch(self, url: str, *, render_js: bool = False) -> FetchResult:
        self.calls.append(url)
        return FetchResult(
            final_url=self.final_url,
            status=200,
            content_type="text/html",
            body_bytes=b"ok",
        )


@pytest.mark.parametrize("bad_probe", ["not-callable", 123, True, object()])
def test_excluding_fetcher_rejects_non_callable_probe_redirect(bad_probe: object) -> None:
    with pytest.raises(CrawlPolicyError):
        ExcludingFetcher(
            _StubFetcher(),
            ExcludedDomains(["blocked.example"]),
            probe_redirect=bad_probe,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("bad_max", [True, False, 0, -1, 1.5, "2", None])
def test_excluding_fetcher_rejects_invalid_max_redirects(bad_max: object) -> None:
    with pytest.raises(CrawlPolicyError):
        ExcludingFetcher(
            _StubFetcher(),
            ExcludedDomains(["blocked.example"]),
            max_redirects=bad_max,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize(
    "probe_result",
    [
        (True, "https://blocked.example/x"),
        (False, "https://blocked.example/x"),
        ("301", "https://blocked.example/x"),
        (301.0, "https://blocked.example/x"),
        (None, "https://blocked.example/x"),
        (301, 123),
        (301, b"https://blocked.example/x"),
        (301, "https://blocked.example/x\r\n"),
        (301, "\nhttps://blocked.example/x"),
        (301, "/next\r\nX-Injected: 1"),
        (301, "http://[::1/bad"),
    ],
)
def test_excluding_fetcher_probe_guards_bad_status_and_location(
    probe_result: tuple[object, object],
) -> None:
    inner = _StubFetcher()
    probe_calls: list[str] = []

    def probe(url: str) -> tuple[int, str | None]:
        probe_calls.append(url)
        return probe_result  # type: ignore[return-value]

    fetcher = ExcludingFetcher(
        inner,
        ExcludedDomains(["blocked.example"]),
        probe_redirect=probe,
    )
    result = fetcher.fetch("https://example.com/start")
    assert result.status == 200
    assert probe_calls == ["https://example.com/start"]
    assert inner.calls == ["https://example.com/start"]
