"""Live Companies House API adapter (UK company profile) with a receipt per response.

Profile only: the adapter requests nothing but the company profile (:data:`API` ``+ number``, no
further path segment); it never calls the officers, persons-with-significant-control or
filing-history endpoints. Data is used under the Open Government Licence v3.0, and the caller
prints :data:`OGL_NOTICE` ("Contains public sector information licensed under the Open Government
Licence v3.0.") whenever this register is opened.

One GET per company number (:meth:`ChApiRegister.lookup`) to :data:`API` ``+ number``; the JSON
company profile maps to :class:`BusinessRecord` (name, status, incorporation date, SIC codes as
``business_line``, registered-office locality as ``sites``) and each record keeps its own
:class:`RegisterReceipt` (request URL, fetch UTC, sha256 of the raw bytes), as
:mod:`adapters.ytj_api` does. Responses are cached per number for the object's life.

Name path (GB only): :meth:`~ChApiRegister.named` makes one GET to :data:`SEARCH_API` ``+ query``
(the public company search) and returns only items whose normalized title equals the normalized
query (case, punctuation and the legal suffixes LTD/LIMITED/PLC/LLP stripped), so an ambiguous name
yields several records and the caller keeps none. Search items carry no SIC codes; each returned
record keeps the receipt of the search response it came from. Any other country, or a 404/empty
response, gives ``[]``; offline, the query is added to :attr:`~ChApiRegister.would_fetch` and
nothing is fetched. :meth:`~ChApiRegister.search` still returns nothing.

Authentication is HTTP basic with the API key as user name and an empty password. The default
``key`` getter reads :data:`KEY_ENV` from the environment; the key is never logged or put in an
error message. ``get`` is injectable (tests pass a fake) and receives ``(url, key)``; the default
paces requests :data:`DELAY_S` apart (at most 500 requests per 5 minutes, below the 600 limit),
enforces a response size cap of ``max_response_bytes`` (default :data:`MAX_RESPONSE_BYTES`, 4 MiB)
during the socket read and post-read, and returns ``b""`` on HTTP 404, which is an unknown number
(None, cached, no receipt). Transient HTTP errors (:data:`TRANSIENT_STATUSES`: 408, 429, 500, 502,
503, 504) are retried at most once after ``retry_delay`` seconds. A failed fetch, a malformed
response or a missing key in live mode raises :class:`RegisterError`. With ``offline=True`` nothing
is fetched and no key is needed: every lookup is None and its number is added to
:attr:`~ChApiRegister.would_fetch`.

Production caller: ``landscape attributes-from-register`` (:mod:`app.cli`) for a source with
adapter ``ch_api``; offline in a dry run, live (one receipt per record) with ``--apply``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any, Final

from adapters.registers import BusinessRecord, RegisterError, _require_text
from adapters.ytj_api import RegisterReceipt

API: Final = "https://api.company-information.service.gov.uk/company/"
SEARCH_API: Final = "https://api.company-information.service.gov.uk/search/companies?q="
KEY_ENV: Final = "COMPANIES_HOUSE_API_KEY"
DELAY_S: Final = 0.6
TIMEOUT_S: Final = 30.0
USER_AGENT: Final = "register-reader/1.0 (automated)"
MAX_RESPONSE_BYTES: Final = 4 * 1024 * 1024
DEFAULT_RETRY_DELAY_S: Final = 1.0
TRANSIENT_STATUSES: Final = frozenset({408, 429, 500, 502, 503, 504})
OGL_NOTICE: Final = (
    "Contains public sector information licensed under the Open Government Licence v3.0."
)

__all__ = [
    "API",
    "DEFAULT_RETRY_DELAY_S",
    "DELAY_S",
    "KEY_ENV",
    "MAX_RESPONSE_BYTES",
    "OGL_NOTICE",
    "SEARCH_API",
    "TRANSIENT_STATUSES",
    "ChApiRegister",
    "RegisterReceipt",
]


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


def _env_key() -> str | None:
    return os.environ.get(KEY_ENV) or None


def _http_get(
    url: str,
    key: str,
    *,
    max_bytes: int = MAX_RESPONSE_BYTES,
    _last: list[float] = [0.0],  # noqa: B006 - pacing
) -> bytes:
    limit = _require_positive_int(max_bytes, "max_bytes")
    wait = _last[0] + DELAY_S - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    token = base64.b64encode(f"{key}:".encode()).decode("ascii")
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Authorization": f"Basic {token}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:  # noqa: S310
            body = bytes(response.read(limit + 1))
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code == 404:
            return b""
        raise
    finally:
        _last[0] = time.monotonic()
    if len(body) > limit:
        raise RegisterError(f"response exceeds {limit} bytes")
    return body


_SUFFIXES: Final = frozenset({"LTD", "LIMITED", "PLC", "LLP"})


def normalize_name(name: str) -> str:
    """Upper-case words without punctuation and without trailing LTD/LIMITED/PLC/LLP suffixes."""
    words = re.sub(r"[^0-9A-Z]+", " ", name.upper().replace("&", " AND ")).split()
    while words and words[-1] in _SUFFIXES:
        words.pop()
    return " ".join(words)


def _search_record(item: dict[str, Any]) -> BusinessRecord:
    number = _require_text(item["company_number"], "company_number")
    created = item.get("date_of_creation")
    address = item.get("address") or {}
    locality = address.get("locality") if isinstance(address, dict) else None
    return BusinessRecord(
        register="Companies House",
        register_id=number,
        name=_require_text(item["title"], "title"),
        country="GB",
        founded=date.fromisoformat(created) if created else None,
        employees_band=None,
        status=_require_text(item.get("company_status"), "company_status"),
        source_url=API + number,
        business_line=None,
        sites=locality if isinstance(locality, str) and locality.strip() else None,
    )


def _record(profile: dict[str, Any]) -> BusinessRecord:
    number = _require_text(profile["company_number"], "company_number")
    created = profile.get("date_of_creation")
    sic = profile.get("sic_codes") or []
    if not isinstance(sic, list) or not all(isinstance(c, str) for c in sic):
        raise TypeError("sic_codes must be a list of strings")
    office = profile.get("registered_office_address") or {}
    locality = office.get("locality") if isinstance(office, dict) else None
    return BusinessRecord(
        register="Companies House",
        register_id=number,
        name=_require_text(profile["company_name"], "company_name"),
        country="GB",
        founded=date.fromisoformat(created) if created else None,
        employees_band=None,
        status=_require_text(profile.get("company_status"), "company_status"),
        source_url=API + number,
        business_line="; ".join(sic) or None,
        sites=locality if isinstance(locality, str) and locality.strip() else None,
    )


# UK01-FORM-662: clearly non-UK legal forms (final token, case-insensitive, trailing punctuation
# dropped). Ambiguous forms (SA, SL, Ltd, Limited, LLP, PLC, Inc) are deliberately absent.
FOREIGN_FORMS = frozenset(
    {"oy", "oyj", "ab", "abp", "as", "a/s", "asa", "aps", "gmbh", "ag", "bv", "b.v", "nv", "n.v",
     "sp. z o.o", "s.r.l", "s.p.a", "oü"}
)  # fmt: skip


def foreign_legal_form(name: str) -> bool:
    """True when ``name`` ends in a clearly non-UK legal-form suffix."""
    text = " ".join(name.split()).rstrip(" .,;:").casefold()
    return any(text.endswith(" " + form) for form in FOREIGN_FORMS)


class ChApiRegister:
    """Business register read live from the Companies House API, one receipt per response."""

    def __init__(
        self,
        *,
        name: str,
        get: Callable[[str, str], bytes] = _http_get,
        key: Callable[[], str | None] = _env_key,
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

            def _bounded_get(url: str, api_key: str) -> bytes:
                return _http_get(url, api_key, max_bytes=limit)

            self._get: Callable[[str, str], bytes] = _bounded_get
        else:
            self._get = get
        self._key = key
        self._clock = clock
        self._records: dict[str, BusinessRecord | None] = {}
        self._receipts: dict[str, RegisterReceipt] = {}
        self._offline = offline
        self.would_fetch: set[str] = set()
        self.requests = 0  # live HTTP requests made (profile + search)
        self.skipped_foreign = 0  # name searches skipped for a non-UK legal form

    def _fetch(self, url: str, api_key: str, *, prefix: str, action: str) -> bytes:
        self.requests += 1
        try:
            body = self._get(url, api_key)
        except RegisterError:
            raise
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code not in TRANSIENT_STATUSES:
                raise RegisterError(f"{prefix}: {action} failed ({type(exc).__name__})") from exc
            if self._retry_delay > 0:
                self._sleep(self._retry_delay)
            self.requests += 1
            try:
                body = self._get(url, api_key)
            except RegisterError:
                raise
            except urllib.error.HTTPError as retry_exc:
                retry_exc.close()
                raise RegisterError(
                    f"{prefix}: {action} failed ({type(retry_exc).__name__})"
                ) from retry_exc
            except OSError as retry_exc:
                raise RegisterError(
                    f"{prefix}: {action} failed ({type(retry_exc).__name__})"
                ) from retry_exc
        except OSError as exc:
            raise RegisterError(f"{prefix}: {action} failed ({type(exc).__name__})") from exc
        if len(body) > self._max_response_bytes:
            raise RegisterError(f"{prefix}: response exceeds {self._max_response_bytes} bytes")
        return body

    def lookup(self, register_id: str) -> BusinessRecord | None:
        number = _require_text(register_id, "register_id").strip().upper()
        if number in self._records:
            return self._records[number]
        if self._offline:  # dry run: never a live request; remember what would be fetched
            self.would_fetch.add(number)
            return None
        api_key = self._key()
        if not api_key:
            raise RegisterError(f"register {self.name}: {KEY_ENV} is not set")
        url = API + number
        body = self._fetch(url, api_key, prefix=f"register {self.name}: {number}", action="fetch")
        fetched = self._clock()
        record: BusinessRecord | None = None
        if body:
            try:
                profile = json.loads(body.decode("utf-8"))
                if not isinstance(profile, dict):
                    raise TypeError("response is not a JSON object")
                record = _record(profile)
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
                raise RegisterError(
                    f"register {self.name}: {number}: bad response ({exc})"
                ) from exc
            if record.register_id != number:
                record = None
        self._records[number] = record
        if record is not None:
            self._receipts[number] = RegisterReceipt(url, fetched, hashlib.sha256(body).hexdigest())
        return record

    def receipt_for(self, register_id: str) -> RegisterReceipt | None:
        """The receipt of the response ``register_id``'s record came from; None if not fetched."""
        return self._receipts.get(register_id)

    def search(
        self, name: str, *, country: str | None = None, limit: int = 0
    ) -> list[BusinessRecord]:
        return []

    def named(self, name: str, country: str) -> list[BusinessRecord]:
        """Exact normalized-name matches from the company search; several means ambiguous."""
        query = _require_text(name, "name").strip()
        if country.strip().upper() not in {"GB", "UK"}:
            return []
        wanted = normalize_name(query)
        if not wanted:
            return []
        if foreign_legal_form(query):
            self.skipped_foreign += 1
            return []
        if self._offline:
            self.would_fetch.add(query)
            return []
        api_key = self._key()
        if not api_key:
            raise RegisterError(f"register {self.name}: {KEY_ENV} is not set")
        url = SEARCH_API + urllib.parse.quote(query)
        body = self._fetch(url, api_key, prefix=f"register {self.name}", action="search")
        fetched = self._clock()
        if not body:
            return []
        try:
            payload = json.loads(body.decode("utf-8"))
            if not isinstance(payload, dict):
                raise TypeError("response is not a JSON object")
            items = payload.get("items") or []
            if not isinstance(items, list):
                raise TypeError("items is not a list")
            records = [
                _search_record(item)
                for item in items
                if isinstance(item, dict)
                and isinstance(item.get("title"), str)
                and normalize_name(item["title"]) == wanted
            ]
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
            raise RegisterError(f"register {self.name}: bad search response ({exc})") from exc
        receipt = RegisterReceipt(url, fetched, hashlib.sha256(body).hexdigest())
        for record in records:
            self._receipts[record.register_id] = receipt
        return records
