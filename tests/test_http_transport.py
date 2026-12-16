"""Tests for the stdlib HTTP transport (CL-01). Local ``http.server`` on 127.0.0.1 only."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from adapters.fetcher import FetchError
from adapters.http_transport import get_capped, get_robots, make_post_transport, probe_redirect


class _Handler(BaseHTTPRequestHandler):
    seen: dict[str, object] = {}

    def log_message(self, *args: object) -> None:
        pass

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        _Handler.seen = {"body": self.rfile.read(length), "ctype": self.headers["Content-Type"]}
        size = int(self.path.rsplit("/", 1)[-1]) if self.path.startswith("/size/") else 2
        if self.path == "/redirect":
            self._redirect()
            return
        status = 500 if self.path == "/fail" else 200
        self._send(status, b"x" * size)

    def do_HEAD(self) -> None:  # noqa: N802
        _Handler.seen = {"method": "HEAD", "ua": self.headers["User-Agent"]}
        if self.path == "/moved/page":
            self._redirect()
        elif self.path == "/target":
            _Handler.seen = {"followed": True}
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif self.path == "/no-head":
            self.send_response(405)
            self.send_header("Content-Length", "0")
            self.end_headers()
        else:
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        _Handler.seen = {"ua": self.headers["User-Agent"]}
        if self.path == "/moved/robots.txt":
            self._redirect()
        elif self.path == "/target":
            _Handler.seen = {"followed": True}
            self._send(200, b"User-agent: *\nAllow: /\n")
        elif self.path == "/missing/robots.txt":
            self._send(404, b"nope")
        else:
            self._send(200, b"a" * (600 * 1024))

    def _redirect(self) -> None:
        self.send_response(302)
        self.send_header("Location", "/target")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send(self, status: int, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture
def base() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def test_post_sends_body_and_headers(base: str) -> None:
    post = make_post_transport(max_bytes=10, timeout_s=5)
    status, body = post(base + "/ok", b'{"a":1}', {"Content-Type": "application/json"})
    assert (status, body) == (200, b"xx")
    assert _Handler.seen == {"body": b'{"a":1}', "ctype": "application/json"}


def test_post_read_cap_enforced(base: str) -> None:
    post = make_post_transport(max_bytes=10, timeout_s=5)
    assert post(base + "/size/10", b"", {})[1] == b"x" * 10
    with pytest.raises(FetchError, match="exceeds 10 bytes"):
        post(base + "/size/11", b"", {})


def test_post_non_2xx_returns_status(base: str) -> None:
    post = make_post_transport(max_bytes=10, timeout_s=5)
    assert post(base + "/fail", b"", {})[0] == 500


def test_post_rejects_non_http() -> None:
    post = make_post_transport(max_bytes=10, timeout_s=5)
    with pytest.raises(FetchError):
        post("file:///etc/passwd", b"", {})


def test_robots_get_caps_body_and_sends_user_agent(base: str) -> None:
    status, body, _ = get_robots(base + "/robots.txt", user_agent="ua-test", timeout_s=5)
    assert status == 200
    assert len(body) == 512 * 1024
    assert _Handler.seen == {"ua": "ua-test"}


def test_robots_get_404_status(base: str) -> None:
    assert get_robots(base + "/missing/robots.txt", user_agent="ua", timeout_s=5)[0] == 404


def test_post_does_not_follow_redirect(base: str) -> None:
    post = make_post_transport(max_bytes=10, timeout_s=5)
    _Handler.seen = {}
    assert post(base + "/redirect", b"", {}) == (302, b"")
    assert "followed" not in _Handler.seen


def test_robots_get_does_not_follow_redirect(base: str) -> None:
    _Handler.seen = {}
    # CR-19: the 3xx surfaces with its Location so RobotsPolicy follows it hop by hop.
    assert get_robots(base + "/moved/robots.txt", user_agent="ua", timeout_s=5) == (
        302,
        b"",
        "/target",
    )
    assert "followed" not in _Handler.seen


def test_robots_get_non_redirect_has_no_location(base: str) -> None:
    assert get_robots(base + "/missing/robots.txt", user_agent="ua", timeout_s=5)[2] is None
    assert get_robots(base + "/robots.txt", user_agent="ua", timeout_s=5)[2] is None


def test_get_capped_asks_before_following_a_redirect(base: str) -> None:
    asked: list[str] = []

    def refuse(target: str) -> bool:
        asked.append(target)
        return False

    _Handler.seen = {}
    got = get_capped(
        base + "/moved/robots.txt", user_agent="ua", timeout_s=5, limit=99, accept_redirect=refuse
    )
    assert got == (302, b"") and asked == [base + "/target"]
    assert "followed" not in _Handler.seen
    got = get_capped(
        base + "/moved/robots.txt", user_agent="ua", timeout_s=5, limit=99,
        accept_redirect=lambda target: True,
    )  # fmt: skip
    assert got[0] == 200 and "followed" in _Handler.seen


def test_probe_redirect_returns_3xx_location_without_following(base: str) -> None:
    _Handler.seen = {}
    assert probe_redirect(base + "/moved/page", user_agent="ua-probe", timeout_s=5) == (
        302,
        "/target",
    )
    assert _Handler.seen == {"method": "HEAD", "ua": "ua-probe"}
    assert "followed" not in _Handler.seen


def test_probe_redirect_non_3xx_returns_none_location(base: str) -> None:
    assert probe_redirect(base + "/ok", user_agent="ua-probe", timeout_s=5) == (200, None)
    assert _Handler.seen == {"method": "HEAD", "ua": "ua-probe"}
    assert probe_redirect(base + "/no-head", user_agent="ua-probe", timeout_s=5) == (405, None)


def test_probe_redirect_rejects_non_http() -> None:
    with pytest.raises(FetchError):
        probe_redirect("file:///etc/passwd", user_agent="ua-probe", timeout_s=5)


_BAD_POSITIVE_INTS: tuple[object, ...] = (True, False, 0, -1, 1.5, "10", None)
_BAD_TIMEOUTS: tuple[object, ...] = (
    True,
    False,
    0,
    0.0,
    -1,
    -0.5,
    float("nan"),
    float("inf"),
    float("-inf"),
    "5",
    None,
)
_BAD_USER_AGENTS: tuple[object, ...] = (
    "",
    "   ",
    "\t",
    "ua\r\nX-Inject: 1",
    "ua\r",
    "ua\n",
    None,
    123,
)
_BAD_URLS: tuple[str, ...] = (
    "http://user:pass@127.0.0.1/ok",
    "https://user@127.0.0.1/ok",
    "http://@127.0.0.1/ok",
    "http://127.0.0.1/ok\r\nX-Inject: 1",
    "http://127.0.0.1/ok\r",
    "http://127.0.0.1/ok\n",
)


@pytest.mark.parametrize("bad_max_bytes", _BAD_POSITIVE_INTS)
def test_make_post_transport_rejects_invalid_max_bytes(bad_max_bytes: object) -> None:
    with pytest.raises(ValueError):
        make_post_transport(max_bytes=bad_max_bytes, timeout_s=5)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_timeout", _BAD_TIMEOUTS)
def test_make_post_transport_rejects_invalid_timeout(bad_timeout: object) -> None:
    with pytest.raises(ValueError):
        make_post_transport(max_bytes=10, timeout_s=bad_timeout)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_timeout", _BAD_TIMEOUTS)
def test_get_robots_rejects_invalid_timeout(bad_timeout: object) -> None:
    with pytest.raises(ValueError):
        get_robots(
            "http://127.0.0.1/robots.txt",
            user_agent="ua-test",
            timeout_s=bad_timeout,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("bad_ua", _BAD_USER_AGENTS)
def test_get_robots_rejects_invalid_user_agent(bad_ua: object) -> None:
    with pytest.raises(ValueError):
        get_robots(
            "http://127.0.0.1/robots.txt",
            user_agent=bad_ua,  # type: ignore[arg-type]
            timeout_s=5,
        )


@pytest.mark.parametrize("bad_timeout", _BAD_TIMEOUTS)
def test_probe_redirect_rejects_invalid_timeout(bad_timeout: object) -> None:
    with pytest.raises(ValueError):
        probe_redirect(
            "http://127.0.0.1/ok",
            user_agent="ua-probe",
            timeout_s=bad_timeout,  # type: ignore[arg-type]
        )


@pytest.mark.parametrize("bad_ua", _BAD_USER_AGENTS)
def test_probe_redirect_rejects_invalid_user_agent(bad_ua: object) -> None:
    with pytest.raises(ValueError):
        probe_redirect(
            "http://127.0.0.1/ok",
            user_agent=bad_ua,  # type: ignore[arg-type]
            timeout_s=5,
        )


@pytest.mark.parametrize("bad_limit", _BAD_POSITIVE_INTS)
def test_get_capped_rejects_invalid_limit(bad_limit: object) -> None:
    with pytest.raises(ValueError):
        get_capped(
            "http://127.0.0.1/ok",
            user_agent="ua-test",
            timeout_s=5,
            limit=bad_limit,  # type: ignore[arg-type]
            accept_redirect=lambda _: False,
        )


@pytest.mark.parametrize("bad_timeout", _BAD_TIMEOUTS)
def test_get_capped_rejects_invalid_timeout(bad_timeout: object) -> None:
    with pytest.raises(ValueError):
        get_capped(
            "http://127.0.0.1/ok",
            user_agent="ua-test",
            timeout_s=bad_timeout,  # type: ignore[arg-type]
            limit=10,
            accept_redirect=lambda _: False,
        )


@pytest.mark.parametrize("bad_ua", _BAD_USER_AGENTS)
def test_get_capped_rejects_invalid_user_agent(bad_ua: object) -> None:
    with pytest.raises(ValueError):
        get_capped(
            "http://127.0.0.1/ok",
            user_agent=bad_ua,  # type: ignore[arg-type]
            timeout_s=5,
            limit=10,
            accept_redirect=lambda _: False,
        )


@pytest.mark.parametrize("bad_url", _BAD_URLS)
def test_all_helpers_reject_credentials_and_crlf_urls(bad_url: str) -> None:
    post = make_post_transport(max_bytes=10, timeout_s=5)
    with pytest.raises(FetchError):
        post(bad_url, b"", {})
    with pytest.raises(FetchError):
        get_robots(bad_url, user_agent="ua-test", timeout_s=5)
    with pytest.raises(FetchError):
        probe_redirect(bad_url, user_agent="ua-probe", timeout_s=5)
    with pytest.raises(FetchError):
        get_capped(
            bad_url,
            user_agent="ua-test",
            timeout_s=5,
            limit=10,
            accept_redirect=lambda _: False,
        )


def test_at_sign_in_path_is_allowed(base: str) -> None:
    post = make_post_transport(max_bytes=10, timeout_s=5)
    assert post(base + "/user@example.com", b"", {"Content-Type": "text/plain"})[0] == 200
    assert probe_redirect(base + "/user@example.com", user_agent="ua-probe", timeout_s=5) == (
        200,
        None,
    )


def test_validation_rejects_before_opening_connection(base: str) -> None:
    _Handler.seen = {}
    with pytest.raises(ValueError):
        get_robots(base + "/robots.txt", user_agent="", timeout_s=5)
    with pytest.raises(ValueError):
        probe_redirect(base + "/ok", user_agent="ua-probe", timeout_s=float("inf"))
    with pytest.raises(ValueError):
        get_capped(
            base + "/ok",
            user_agent="ua-test",
            timeout_s=5,
            limit=0,
            accept_redirect=lambda _: False,
        )
    cred_url = base.replace("http://", "http://user:pass@") + "/ok"
    post = make_post_transport(max_bytes=10, timeout_s=5)
    with pytest.raises(FetchError):
        post(cred_url, b"", {})
    with pytest.raises(FetchError):
        get_robots(cred_url, user_agent="ua-test", timeout_s=5)
    with pytest.raises(FetchError):
        probe_redirect(cred_url, user_agent="ua-probe", timeout_s=5)
    with pytest.raises(FetchError):
        get_capped(
            cred_url,
            user_agent="ua-test",
            timeout_s=5,
            limit=10,
            accept_redirect=lambda _: False,
        )
    assert _Handler.seen == {}
