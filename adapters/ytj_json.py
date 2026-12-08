"""Convert saved business-register API responses (YTJ v3 JSON shape) to a business_csv file.

Offline: reads JSON files already saved with their receipts and writes the
:data:`adapters.business_csv.COLUMNS` file that ``landscape attributes-from-register`` reads.
Mapped: id, current primary name (type 1, no end date), country ``FI``, ``founded`` (the id's
registration date), ``status`` (``registered``/``unregistered``, else ``status <code>``) and the
API URL. The API publishes no employee band or owner, so those stay empty; business line and
addresses have no column and are not written. A response without companies is counted, not
written.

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

from adapters.business_csv import COLUMNS

API = "https://avoindata.prh.fi/opendata-ytj-api/v3/companies?businessId="
_STATUS = {"1": "unregistered", "2": "registered"}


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
    ]


def convert(paths: Iterable[Path], out: Path) -> tuple[int, int]:
    """Write ``out`` from the saved responses; return ``(rows written, empty responses)``."""
    written = empty = 0
    with out.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(COLUMNS)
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
