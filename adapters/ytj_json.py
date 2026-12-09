"""Convert saved business-register API responses (YTJ v3 JSON shape) to a business_csv file.

Offline: reads JSON files already saved with their receipts and writes the
:data:`adapters.business_csv.COLUMNS` file that ``landscape attributes-from-register`` reads.
Mapped: id, current primary name (type 1, no end date), country ``FI``, ``founded`` (the id's
registration date), ``status`` (``registered``/``unregistered``, else ``status <code>``) and the
API URL. The API publishes no employee band or owner, so those stay empty. ENRICH-PRH:
``business_line`` is the main business line code and its description as published (English,
else Finnish, else the first; the code alone without one) and ``sites`` the distinct address
cities (visiting then postal, Finnish name preferred) joined with ``"; "``; both empty when
absent. A response without companies is counted, not written.

Production caller: ``python -m adapters.ytj_json OUT.csv RAW.json...`` (operator command); memory
holds one response at a time.
"""

from __future__ import annotations

import csv
import json
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from adapters.business_csv import COLUMNS, OPTIONAL_COLUMNS

API = "https://avoindata.prh.fi/opendata-ytj-api/v3/companies?businessId="
_STATUS = {"1": "unregistered", "2": "registered"}
_LANGUAGES = ("3", "1")  # YTJ language codes: English, Finnish


def _preferred(items: list[dict[str, Any]], key: str, languages: tuple[str, ...]) -> str:
    """The ``key`` text of the first item in a preferred language, else of the first item."""
    texts = [(str(i.get("languageCode", "")), str(i.get(key) or "").strip()) for i in items]
    texts = [t for t in texts if t[1]]
    for language in languages:
        for code, text in texts:
            if code == language:
                return text
    return texts[0][1] if texts else ""


def _business_line(company: dict[str, Any]) -> str:
    line = company.get("mainBusinessLine") or {}
    code = str(line.get("type") or "").strip()
    text = _preferred(line.get("descriptions") or [], "description", _LANGUAGES)
    return " ".join(p for p in (code, text) if p)


def _sites(company: dict[str, Any]) -> str:
    cities: list[str] = []
    addresses = sorted(company.get("addresses") or [], key=lambda a: str(a.get("type", "")))
    for address in addresses:
        city = _preferred(address.get("postOffices") or [], "city", ("1",))
        if city and city not in cities:
            cities.append(city)
    return "; ".join(cities)


def _row(company: dict[str, Any]) -> list[str]:
    business_id = company["businessId"]["value"]
    names = [n for n in company.get("names", []) if n.get("type") == "1" and not n.get("endDate")]
    status = str(company.get("status", ""))
    return [
        "YTJ",
        business_id,
        names[0]["name"] if names else "",
        "FI",
        company["businessId"].get("registrationDate") or "",
        "",
        _STATUS.get(status, f"status {status}"),
        API + business_id,
        "",
        "",
        _business_line(company),
        _sites(company),
    ]


def convert(paths: Iterable[Path], out: Path) -> tuple[int, int]:
    """Write ``out`` from the saved responses; return ``(rows written, empty responses)``."""
    written = empty = 0
    with out.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(COLUMNS + OPTIONAL_COLUMNS)
        for path in paths:
            companies = json.loads(path.read_text(encoding="utf-8")).get("companies") or []
            if not companies:
                empty += 1
            for company in companies:
                writer.writerow(_row(company))
                written += 1
    return written, empty


if __name__ == "__main__":  # pragma: no cover - thin operator entry point
    w, e = convert([Path(p) for p in sys.argv[2:]], Path(sys.argv[1]))
    print(f"rows {w} empty {e}")
