"""Converter from saved business-register API JSON (YTJ v3 shape) to the business_csv file; offline."""

from __future__ import annotations

import csv
from pathlib import Path

from adapters.business_csv import COLUMNS, OPTIONAL_COLUMNS, CsvBusinessRegister
from adapters.ytj_json import convert

FIXTURES = Path(__file__).parent / "fixtures" / "ytj_v3"


def test_converts_saved_json_to_a_readable_register_file(tmp_path) -> None:
    out = tmp_path / "register.csv"
    written, empty = convert(sorted(FIXTURES.glob("*.json")), out)
    assert (written, empty) == (1, 1)
    rows = list(csv.reader(out.open(encoding="utf-8")))
    assert tuple(rows[0][: len(COLUMNS)]) == COLUMNS
    assert rows[1] == [
        "YTJ", "0000001-9", "Example Testing Oy (fictional)", "FI", "2001-04-23", "",
        "registered", "https://avoindata.prh.fi/opendata-ytj-api/v3/companies?businessId=0000001-9",
        "", "", "71202 Technical testing and analysis", "HELSINKI; TAMPERE",
    ]  # fmt: skip
    register = CsvBusinessRegister(out, name="t", fold=str.casefold)
    record = register.lookup("0000001-9")
    assert record is not None and record.employees_band is None


def test_business_line_and_sites_are_written_and_read_back(tmp_path) -> None:
    out = tmp_path / "register.csv"
    convert(sorted(FIXTURES.glob("*.json")), out)
    rows = list(csv.reader(out.open(encoding="utf-8")))
    assert tuple(rows[0]) == COLUMNS + OPTIONAL_COLUMNS
    assert rows[1][-2:] == ["71202 Technical testing and analysis", "HELSINKI; TAMPERE"]
    record = CsvBusinessRegister(out, name="t", fold=str.casefold).lookup("0000001-9")
    assert record is not None
    assert record.business_line == "71202 Technical testing and analysis"
    assert record.sites == "HELSINKI; TAMPERE"


def test_absent_business_line_and_addresses_leave_cells_empty(tmp_path) -> None:
    raw = tmp_path / "r.json"
    raw.write_text(
        '{"companies": [{"businessId": {"value": "0000003-5"}, "status": "2",'
        ' "names": [{"name": "Bare Oy (fictional)", "type": "1"}],'
        ' "mainBusinessLine": {"type": "71202"}, "addresses": [{"type": 1}]}]}'
    )
    out = tmp_path / "register.csv"
    convert([raw], out)
    rows = list(csv.reader(out.open(encoding="utf-8")))
    assert rows[1][-2:] == ["71202", ""]
    record = CsvBusinessRegister(out, name="t", fold=str.casefold).lookup("0000003-5")
    assert record is not None and record.sites is None
