"""Live business-register API adapter (YTJ v3 basic company data) with a receipt per response.

One GET per business id (:meth:`YtjApiRegister.lookup`); the response is parsed with the same
mapping as :mod:`adapters.ytj_json` and each record keeps its own :class:`RegisterReceipt`: the
request URL, the fetch UTC and the sha256 of the raw response bytes (REGTIER-02). The API is
looked up by id only, so :meth:`~YtjApiRegister.named` and :meth:`~YtjApiRegister.search` return
nothing and name matching never guesses. Responses are cached per id for the life of the object.

``get`` is injectable (tests pass a fake); the default does an HTTP GET with an identified user
agent, a timeout, :data:`DELAY_S` seconds between requests and a response size cap of
``max_response_bytes`` (default :data:`MAX_RESPONSE_BYTES`, 4 MiB) enforced both during the socket
read and post-read. Transient HTTP errors (:data:`TRANSIENT_STATUSES`: 408, 429, 500, 502, 503,
504) are retried at most once after ``retry_delay`` seconds. Memory: one response per looked-up
id is kept as a record, the raw bytes are not. A failed fetch or a malformed response raises
:class:`RegisterError` and is not cached. With ``offline=True`` (the command's dry run) nothing is
fetched: every lookup is None and its id is added to :attr:`~YtjApiRegister.would_fetch`.

Production caller: ``landscape attributes-from-register`` for a source with adapter
``ytj_api`` (:func:`app.cli.run_attributes_from_register`).
"""

from __future__ import annotations

import hashlib
import json
import math
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

from adapters.business_csv import _record
from adapters.registers import BusinessRecord, RegisterError, _require_text
from adapters.ytj_json import API, _row

DELAY_S: Final = 2.0
TIMEOUT_S: Final = 30.0
USER_AGENT: Final = "register-reader/1.0 (automated)"
MAX_RESPONSE_BYTES: Final = 4 * 1024 * 1024
DEFAULT_RETRY_DELAY_S: Final = 1.0
TRANSIENT_STATUSES: Final = frozenset({408, 429, 500, 502, 503, 504})


def _require_positive_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer")
    return value


def _validate_retry_delay(retry_delay: object) -> float:
    if (
        isinstance(retry_delay, bool)
        or not isinstance(retry_delay, (int, float))
        or not math.isfinite(retry_delay)
        or retry_delay < 0
    ):
        raise ValueError("retry_delay must be a finite number of seconds >= 0")
    return float(retry_delay)


@dataclass(frozen=True)
class RegisterReceipt:
    """Where and when one register response was read, and the sha256 of its raw bytes."""

    url: str
    fetched_utc: datetime
    sha256: str


def _http_get(
    url: str,
    *,
    max_bytes: int = MAX_RESPONSE_BYTES,
    _last: list[float] = [0.0],  # noqa: B006 - pacing state
) -> bytes:
    limit = _require_positive_int(max_bytes, "max_bytes")
    wait = _last[0] + DELAY_S - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:  # noqa: S310
            body = bytes(response.read(limit + 1))
    except urllib.error.HTTPError as exc:
        exc.close()
        raise
    finally:
        _last[0] = time.monotonic()
    if len(body) > limit:
        raise RegisterError(f"response exceeds {limit} bytes")
    return body


class YtjApiRegister:
    """Business register read live from the YTJ v3 API, one receipt per fetched response."""

    def __init__(
        self,
        *,
        name: str,
        get: Callable[[str], bytes] = _http_get,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        offline: bool = False,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
        retry_delay: float = DEFAULT_RETRY_DELAY_S,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.name = _require_text(name, "name")
        self._max_response_bytes = _require_positive_int(max_response_bytes, "max_response_bytes")
        self._retry_delay = _validate_retry_delay(retry_delay)
        self._sleep = sleep
        if get is _http_get:
            limit = self._max_response_bytes

            def _bounded_get(url: str) -> bytes:
                return _http_get(url, max_bytes=limit)

            self._get: Callable[[str], bytes] = _bounded_get
        else:
            self._get = get
        self._clock = clock
        self._records: dict[str, BusinessRecord | None] = {}
        self._receipts: dict[str, RegisterReceipt] = {}
        self._offline = offline
        self.would_fetch: set[str] = set()

    def _fetch(self, key: str, url: str) -> bytes:
        try:
            body = self._get(url)
        except RegisterError:
            raise
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code not in TRANSIENT_STATUSES:
                raise RegisterError(
                    f"register {self.name}: {key}: fetch failed ({type(exc).__name__})"
                ) from exc
            if self._retry_delay > 0:
                self._sleep(self._retry_delay)
            try:
                body = self._get(url)
            except RegisterError:
                raise
            except urllib.error.HTTPError as retry_exc:
                retry_exc.close()
                raise RegisterError(
                    f"register {self.name}: {key}: fetch failed ({type(retry_exc).__name__})"
                ) from retry_exc
            except OSError as retry_exc:
                raise RegisterError(
                    f"register {self.name}: {key}: fetch failed ({type(retry_exc).__name__})"
                ) from retry_exc
        except OSError as exc:
            raise RegisterError(
                f"register {self.name}: {key}: fetch failed ({type(exc).__name__})"
            ) from exc
        if len(body) > self._max_response_bytes:
            raise RegisterError(
                f"register {self.name}: {key}: response exceeds {self._max_response_bytes} bytes"
            )
        return body

    def lookup(self, register_id: str) -> BusinessRecord | None:
        key = _require_text(register_id, "register_id")
        if key in self._records:
            return self._records[key]
        if self._offline:  # dry run: never a live request; remember what would be fetched
            self.would_fetch.add(key)
            return None
        url = API + key
        body = self._fetch(key, url)
        fetched = self._clock()
        try:
            companies = json.loads(body.decode("utf-8")).get("companies") or []
            records = [_record(_row(c)) for c in companies]
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            raise RegisterError(f"register {self.name}: {key}: bad response ({exc})") from exc
        record = next((r for r in records if r.register_id == key), None)
        self._records[key] = record
        if record is not None:
            self._receipts[key] = RegisterReceipt(url, fetched, hashlib.sha256(body).hexdigest())
        return record

    def receipt_for(self, register_id: str) -> RegisterReceipt | None:
        """The receipt of the response ``register_id``'s record came from; None if not fetched."""
        return self._receipts.get(register_id)

    def search(
        self, name: str, *, country: str | None = None, limit: int = 0
    ) -> list[BusinessRecord]:
        return []

    def named(self, name: str, country: str) -> list[BusinessRecord]:
        return []
