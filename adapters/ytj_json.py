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
import os
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from adapters.business_csv import COLUMNS, OPTIONAL_COLUMNS
from adapters.registers import RegisterError

API = "https://avoindata.prh.fi/opendata-ytj-api/v3/companies?businessId="
_STATUS = {"1": "unregistered", "2": "registered"}
_LANGUAGES = ("3", "1")  # YTJ language codes: English, Finnish


def _require_dict_list(value: Any, field: str) -> list[dict[str, Any]]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(item, dict) for item in value):
        raise ValueError(f"{field} must be a list of objects")
    return value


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
    raw_line = company.get("mainBusinessLine")
    if raw_line is None:
        return ""
    if not isinstance(raw_line, dict):
        raise ValueError("mainBusinessLine must be an object")
    code = str(raw_line.get("type") or "").strip()
    descriptions = _require_dict_list(raw_line.get("descriptions"), "descriptions")
    text = _preferred(descriptions, "description", _LANGUAGES)
    return " ".join(p for p in (code, text) if p)


def _sites(company: dict[str, Any]) -> str:
    cities: list[str] = []
    addresses = sorted(
        _require_dict_list(company.get("addresses"), "addresses"),
        key=lambda a: str(a.get("type", "")),
    )
    for address in addresses:
        post_offices = _require_dict_list(address.get("postOffices"), "postOffices")
        city = _preferred(post_offices, "city", ("1",))
        if city and city not in cities:
            cities.append(city)
    return "; ".join(cities)


def _row(company: dict[str, Any]) -> list[str]:
    if not isinstance(company, dict):
        raise ValueError("company must be an object")
    business_id_obj = company.get("businessId")
    if not isinstance(business_id_obj, dict):
        raise ValueError("businessId must be an object")
    business_id = business_id_obj.get("value")
    if not isinstance(business_id, str) or not business_id.strip():
        raise ValueError("businessId.value must be a non-empty string")
    name_entries = _require_dict_list(company.get("names"), "names")
    primary_name = ""
    for entry in name_entries:
        if entry.get("type") == "1" and not entry.get("endDate"):
            candidate = entry.get("name")
            if isinstance(candidate, str) and candidate:
                primary_name = candidate
                break
    status = str(company.get("status", ""))
    reg_date = business_id_obj.get("registrationDate")
    return [
        "YTJ",
        business_id,
        primary_name,
        "FI",
        "" if reg_date is None else str(reg_date),
        "",
        _STATUS.get(status, f"status {status}"),
        API + business_id,
        "",
        "",
        _business_line(company),
        _sites(company),
    ]


def _load_companies(path: Path, *, max_bytes: int | None) -> list[Any]:
    try:
        with path.open("rb") as raw_file:
            data = raw_file.read() if max_bytes is None else raw_file.read(max_bytes + 1)
    except OSError as exc:
        raise RegisterError(f"{path}: {exc}") from exc
    if max_bytes is not None and len(data) > max_bytes:
        raise RegisterError(f"{path}: file exceeds max_bytes ({max_bytes})")
    try:
        payload = json.loads(data.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("JSON root must be an object")
        raw_companies = payload.get("companies")
        if raw_companies is None:
            return []
        if not isinstance(raw_companies, list):
            raise ValueError("companies must be a list")
        return raw_companies
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError, ValueError) as exc:
        raise RegisterError(f"{path}: {exc}") from exc


def convert(
    paths: Iterable[Path],
    out: Path,
    *,
    max_bytes: int | None = None,
) -> tuple[int, int]:
    """Write ``out`` from the saved responses; return ``(rows written, empty responses)``."""
    if not isinstance(out, Path):
        raise ValueError("out must be a Path")
    if isinstance(paths, (str, bytes, bytearray, Path)):
        raise ValueError("paths must be an iterable of Path")
    try:
        iterator = iter(paths)
    except TypeError as exc:
        raise ValueError("paths must be an iterable of Path") from exc
    path_list: list[Path] = []
    for item in iterator:
        if not isinstance(item, Path):
            raise ValueError("paths must be an iterable of Path")
        path_list.append(item)
    if max_bytes is not None and (
        isinstance(max_bytes, bool) or not isinstance(max_bytes, int) or max_bytes < 1
    ):
        raise ValueError("max_bytes must be an integer >= 1")

    written = empty = 0
    tmp_path: Path | None = None
    try:
        try:
            tmp_file = tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                newline="",
                dir=out.parent,
                prefix=f".{out.name}.",
                suffix=".tmp",
                delete=False,
            )
        except OSError as exc:
            raise RegisterError(f"{out}: {exc}") from exc
        tmp_path = Path(tmp_file.name)
        try:
            with tmp_file:
                writer = csv.writer(tmp_file, lineterminator="\n")
                writer.writerow(COLUMNS + OPTIONAL_COLUMNS)
                for path in path_list:
                    companies = _load_companies(path, max_bytes=max_bytes)
                    if not companies:
                        empty += 1
                    for company in companies:
                        try:
                            row = _row(company)
                        except (ValueError, RecursionError) as exc:
                            raise RegisterError(f"{path}: {exc}") from exc
                        writer.writerow(row)
                        written += 1
            os.replace(tmp_path, out)
        except OSError as exc:
            raise RegisterError(f"{out}: {exc}") from exc
    except BaseException:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise
    return written, empty


if __name__ == "__main__":  # pragma: no cover - thin operator entry point
    w, e = convert([Path(p) for p in sys.argv[2:]], Path(sys.argv[1]))
    print(f"rows {w} empty {e}")
