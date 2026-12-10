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
:mod:`adapters.ytj_api` does. Lookup is by number only: :meth:`~ChApiRegister.named` and
:meth:`~ChApiRegister.search` return nothing. Responses are cached per number for the object's life.

Authentication is HTTP basic with the API key as user name and an empty password. The default
``key`` getter reads :data:`KEY_ENV` from the environment; the key is never logged or put in an
error message. ``get`` is injectable (tests pass a fake) and receives ``(url, key)``; the default
paces requests :data:`DELAY_S` apart (at most 500 requests per 5 minutes, below the
600 limit) and returns ``b""`` on HTTP 404,
which is an unknown number (None, cached, no receipt). A failed fetch, a malformed response or a
missing key in live mode raises :class:`RegisterError`. With ``offline=True`` nothing is fetched
and no key is needed: every lookup is None and its number is added to
:attr:`~ChApiRegister.would_fetch`.

Production caller: ``landscape attributes-from-register`` (:mod:`app.cli`) for a source with
adapter ``ch_api``; offline in a dry run, live (one receipt per record) with ``--apply``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any, Final

from adapters.registers import BusinessRecord, RegisterError, _require_text
from adapters.ytj_api import RegisterReceipt

API: Final = "https://api.company-information.service.gov.uk/company/"
KEY_ENV: Final = "COMPANIES_HOUSE_API_KEY"
DELAY_S: Final = 0.6
TIMEOUT_S: Final = 30.0
USER_AGENT: Final = "domain-mapper register reader"
OGL_NOTICE: Final = (
    "Contains public sector information licensed under the Open Government Licence v3.0."
)

__all__ = ["API", "DELAY_S", "KEY_ENV", "OGL_NOTICE", "ChApiRegister", "RegisterReceipt"]


def _env_key() -> str | None:
    return os.environ.get(KEY_ENV) or None


def _http_get(url: str, key: str, _last: list[float] = [0.0]) -> bytes:  # noqa: B006 - pacing
    wait = _last[0] + DELAY_S - time.monotonic()
    if wait > 0:
        time.sleep(wait)
    token = base64.b64encode(f"{key}:".encode()).decode("ascii")
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Authorization": f"Basic {token}"}
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:  # noqa: S310
            return bytes(response.read())
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return b""
        raise
    finally:
        _last[0] = time.monotonic()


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
    ) -> None:
        self.name = _require_text(name, "name")
        self._get = get
        self._key = key
        self._clock = clock
        self._records: dict[str, BusinessRecord | None] = {}
        self._receipts: dict[str, RegisterReceipt] = {}
        self._offline = offline
        self.would_fetch: set[str] = set()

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
        try:
            body = self._get(url, api_key)
        except OSError as exc:
            raise RegisterError(
                f"register {self.name}: {number}: fetch failed ({type(exc).__name__})"
            ) from exc
        fetched = self._clock()
        record: BusinessRecord | None = None
        if body:
            try:
                profile = json.loads(body.decode("utf-8"))
                if not isinstance(profile, dict):
                    raise TypeError("response is not a JSON object")
                record = _record(profile)
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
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
        return []
