"""Live SCB allmänna företagsregistret (AFR) API adapter (SE) with a receipt per value.

One Swedish organisationsnummer (:meth:`ScbApiRegister.lookup`) costs two GETs against the AFR
OpenAPI contract (``https://apiafr.scb.se/swagger/v1/swagger.json``, see docs/runs/SE01-595.md):

* ``/v1/juridiskaenheter/{peOrgNr}/full`` (``jeFullData``): name (``namn``), founded
  (``regDat``, Registreringsdatum), status (``ftgStat``, Företagsstatus), SNI codes
  (``naringsgrenar[].naringsgren`` by ``rangordning``) as ``business_line`` and the employee size
  class (``anstKl``) as ``employees_band``;
* ``/v1/arbetsstallen/peorgnr/{peOrgNr}/full`` (list of ``aeFullData``): the localities of the
  active workplaces (``aeStat`` 1 or "1"; ``belagenhetsadress.bPostOrt``, else
  ``postAdress.postOrt``) as ``sites``.

``peOrgNr`` is ``16`` followed by the 10-digit number (legal persons; Variabelbeskrivning). The
number is normalised to ``NNNNNN-NNNN`` and Luhn-checked offline first: an invalid number makes
no request, returns None and is kept in :attr:`~ScbApiRegister.skipped` with its reason. Each
response keeps its own :class:`RegisterReceipt`; :meth:`~ScbApiRegister.receipt_for` returns the
workplace receipt for ``sites`` and the legal-entity receipt for every other field.

Authentication is the ``X-API-Key`` header. The default ``key`` getter reads :data:`KEY_ENV`;
the key is never logged or put in an error message. ``get`` is injectable (tests pass a fake)
and receives ``(url, key)``; the default paces requests :data:`DELAY_S` apart (the API allows 5
calls per second per key), enforces a response size cap of ``max_response_bytes`` (default
:data:`MAX_RESPONSE_BYTES`, 4 MiB) during the socket read and post-read, and returns ``b""`` on
HTTP 404 (unknown number: None, cached, no receipt). Transient HTTP errors
(:data:`TRANSIENT_STATUSES`: 408, 429, 500, 502, 503, 504) are retried at most once after
``retry_delay`` seconds. A failed fetch, a malformed response or a missing key in live mode raises
:class:`RegisterError`. With ``offline=True`` nothing is fetched and no key is needed: every valid
lookup is None and its number is added to :attr:`~ScbApiRegister.would_fetch`.

Production caller: ``landscape attributes-from-register`` (:mod:`app.cli`) for a source with
adapter ``scb_api``; offline in a dry run, live (receipts per value) with ``--apply``.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import math
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any, Final

from adapters.registers import BusinessRecord, RegisterError, _require_text
from adapters.ytj_api import RegisterReceipt

API: Final = "https://apiafr.scb.se/v1/"
KEY_ENV: Final = "SCB_API_KEY"
DELAY_S: Final = 0.25
TIMEOUT_S: Final = 30.0
USER_AGENT: Final = "register-reader/1.0 (automated)"
MAX_RESPONSE_BYTES: Final = 4 * 1024 * 1024
DEFAULT_RETRY_DELAY_S: Final = 1.0
TRANSIENT_STATUSES: Final = frozenset({408, 429, 500, 502, 503, 504})

# Företagsstatus (Variabelbeskrivning API, "Företagsstatus").
FTG_STAT: Final = {"0": "never active", "1": "active", "9": "inactive"}
# Storleksklass Anställda (Variabelbeskrivning API); 0 "Uppgift saknas" is no band.
ANST_KL: Final = {
    "1": "0", "2": "1-4", "3": "5-9", "4": "10-19", "5": "20-49", "6": "50-99",
    "7": "100-199", "8": "200-499", "9": "500-999", "10": "1000-1499", "11": "1500-1999",
    "12": "2000-2999", "13": "3000-3999", "14": "4000-4999", "15": "5000-9999", "16": "10000-",
}  # fmt: skip

__all__ = [
    "API",
    "DEFAULT_RETRY_DELAY_S",
    "DELAY_S",
    "KEY_ENV",
    "MAX_RESPONSE_BYTES",
    "TRANSIENT_STATUSES",
    "RegisterReceipt",
    "ScbApiRegister",
    "normalise_orgnr",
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


def normalise_orgnr(value: str) -> tuple[str | None, str]:
    """``(NNNNNN-NNNN, "")`` for a valid organisationsnummer, else ``(None, reason)``.

    Accepts the 10 digits with or without the hyphen or spaces, or the 12-digit ``16`` form.
    """
    digits = "".join(ch for ch in value if ch not in " -")
    if len(digits) == 12 and digits.startswith("16"):
        digits = digits[2:]
    if len(digits) != 10 or not digits.isascii() or not digits.isdigit():
        return None, "not a 10-digit organisationsnummer"
    total = 0
    for i, ch in enumerate(digits):
        n = int(ch) * (2 if i % 2 == 0 else 1)
        total += n - 9 if n > 9 else n
    if total % 10:
        return None, "Luhn check digit fails"
    return f"{digits[:6]}-{digits[6:]}", ""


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
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "X-API-Key": key, "Accept": "application/json"}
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


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _record(entity: dict[str, Any], url: str) -> BusinessRecord:
    org = _require_text(entity["orgNr"], "orgNr").replace("-", "")
    registered = _text(entity.get("regDat"))
    branches = entity.get("naringsgrenar") or []
    if not isinstance(branches, list) or not all(isinstance(b, dict) for b in branches):
        raise TypeError("naringsgrenar must be a list of objects")
    codes = [
        code
        for b in sorted(branches, key=lambda b: int(b.get("rangordning") or 0))
        if (code := _text(b.get("naringsgren")))
    ]
    status = str(entity.get("ftgStat", "")).strip()
    if not status:
        raise KeyError("ftgStat")
    return BusinessRecord(
        register="SCB företagsregister",
        register_id=f"{org[:6]}-{org[6:]}" if len(org) == 10 else org,
        name=_require_text(entity["namn"], "namn"),
        country="SE",
        founded=date.fromisoformat(registered[:10]) if registered else None,
        employees_band=ANST_KL.get(str(entity.get("anstKl", "")).strip()),
        status=FTG_STAT.get(status, f"ftgStat {status}"),
        source_url=url,
        business_line="; ".join(codes) or None,
    )


def _sites(workplaces: object) -> str | None:
    if not isinstance(workplaces, list) or not all(isinstance(w, dict) for w in workplaces):
        raise TypeError("workplace response is not a list of objects")
    places: set[str] = set()
    for w in workplaces:
        if str(w.get("aeStat", "")).strip() != "1":
            continue
        located = w.get("belagenhetsadress") or {}
        postal = w.get("postAdress") or {}
        town = _text(located.get("bPostOrt") if isinstance(located, dict) else None) or _text(
            postal.get("postOrt") if isinstance(postal, dict) else None
        )
        if town:
            places.add(town.title())
    return "; ".join(sorted(places)) or None


class ScbApiRegister:
    """Business register read live from the SCB AFR API, one receipt per response."""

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
        self._receipts: dict[tuple[str, str], RegisterReceipt] = {}
        self._offline = offline
        self.would_fetch: set[str] = set()
        self.skipped: dict[str, str] = {}

    def _fetch(self, number: str, url: str, api_key: str) -> tuple[bytes, datetime]:
        try:
            body = self._get(url, api_key)
        except RegisterError:
            raise
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code not in TRANSIENT_STATUSES:
                raise RegisterError(
                    f"register {self.name}: {number}: fetch failed ({type(exc).__name__})"
                ) from exc
            if self._retry_delay > 0:
                self._sleep(self._retry_delay)
            try:
                body = self._get(url, api_key)
            except RegisterError:
                raise
            except urllib.error.HTTPError as retry_exc:
                retry_exc.close()
                raise RegisterError(
                    f"register {self.name}: {number}: fetch failed ({type(retry_exc).__name__})"
                ) from retry_exc
            except (OSError, http.client.HTTPException) as retry_exc:
                raise RegisterError(
                    f"register {self.name}: {number}: fetch failed ({type(retry_exc).__name__})"
                ) from retry_exc
        except (OSError, http.client.HTTPException) as exc:
            raise RegisterError(
                f"register {self.name}: {number}: fetch failed ({type(exc).__name__})"
            ) from exc
        if len(body) > self._max_response_bytes:
            raise RegisterError(
                f"register {self.name}: {number}: response exceeds {self._max_response_bytes} bytes"
            )
        return body, self._clock()

    def lookup(self, register_id: str) -> BusinessRecord | None:
        raw = _require_text(register_id, "register_id").strip()
        number, reason = normalise_orgnr(raw)
        if number is None:  # checked offline: no request for a number that cannot exist
            self.skipped[raw] = reason
            return None
        if number in self._records:
            return self._records[number]
        if self._offline:  # dry run: never a live request; remember what would be fetched
            self.would_fetch.add(number)
            return None
        api_key = self._key()
        if not api_key:
            raise RegisterError(f"register {self.name}: {KEY_ENV} is not set")
        pe = "16" + number.replace("-", "")
        je_url = f"{API}juridiskaenheter/{pe}/full"
        ae_url = f"{API}arbetsstallen/peorgnr/{pe}/full"
        body, fetched = self._fetch(number, je_url, api_key)
        record: BusinessRecord | None = None
        if body:
            try:
                entity = json.loads(body.decode("utf-8"))
                if not isinstance(entity, dict):
                    raise TypeError("response is not a JSON object")
                record = _record(entity, je_url)
            except (ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
                raise RegisterError(
                    f"register {self.name}: {number}: bad response ({exc})"
                ) from exc
            if record.register_id != number:
                record = None
        if record is not None:
            ae_body, ae_fetched = self._fetch(number, ae_url, api_key)
            sites = None
            if ae_body:
                try:
                    sites = _sites(json.loads(ae_body.decode("utf-8")))
                except (ValueError, TypeError, AttributeError, RecursionError) as exc:
                    raise RegisterError(
                        f"register {self.name}: {number}: bad workplace response ({exc})"
                    ) from exc
                self._receipts[(number, "ae")] = RegisterReceipt(
                    ae_url, ae_fetched, hashlib.sha256(ae_body).hexdigest()
                )
            record = replace(record, sites=sites)
            self._receipts[(number, "je")] = RegisterReceipt(
                je_url, fetched, hashlib.sha256(body).hexdigest()
            )
        self._records[number] = record
        return record

    def receipt_for(self, register_id: str, field: str | None = None) -> RegisterReceipt | None:
        """The receipt of the response ``field`` came from (``sites``: workplaces); None if none."""
        return self._receipts.get((register_id, "ae" if field == "sites" else "je"))

    def search(
        self, name: str, *, country: str | None = None, limit: int = 0
    ) -> list[BusinessRecord]:
        return []

    def named(self, name: str, country: str) -> list[BusinessRecord]:
        return []
