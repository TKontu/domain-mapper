"""Converter from saved business-register API JSON (YTJ v3 shape) to the business_csv file; offline."""

from __future__ import annotations

import csv
from pathlib import Path

from adapters.business_csv import COLUMNS, CsvBusinessRegister
from adapters.ytj_json import convert

FIXTURES = Path(__file__).parent / "fixtures" / "ytj_v3"


def test_converts_saved_json_to_a_readable_register_file(tmp_path) -> None:
    out = tmp_path / "register.csv"
    written, empty = convert(sorted(FIXTURES.glob("*.json")), out)
    assert (written, empty) == (1, 1)
    rows = list(csv.reader(out.open(encoding="utf-8")))
    assert tuple(rows[0]) == COLUMNS
    assert rows[1] == [
        "YTJ", "0000001-9", "Example Testing Oy (fictional)", "FI", "2001-04-23", "",
        "registered", "https://avoindata.prh.fi/opendata-ytj-api/v3/companies?businessId=0000001-9",
        "", "",
    ]  # fmt: skip
    register = CsvBusinessRegister(out, name="t", fold=str.casefold)
    record = register.lookup("0000001-9")
    assert record is not None and record.employees_band is None
