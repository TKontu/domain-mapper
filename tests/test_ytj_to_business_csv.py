"""Converter from saved business-register API JSON (YTJ v3 shape) to the business_csv file; offline."""

from __future__ import annotations

import csv
from pathlib import Path
from typing import Any

import pytest

from adapters import ytj_json
from adapters.business_csv import COLUMNS, OPTIONAL_COLUMNS, CsvBusinessRegister
from adapters.registers import RegisterError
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


def test_convert_rejects_invalid_out(tmp_path: Path) -> None:
    raw = tmp_path / "r.json"
    raw.write_text('{"companies": []}', encoding="utf-8")
    for bad_out in (str(tmp_path / "out.csv"), None, 123):
        with pytest.raises(ValueError, match="out must be a Path"):
            convert([raw], bad_out)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_paths", ["r.json", b"r.json", Path("r.json"), 123])
def test_convert_rejects_bare_or_non_iterable_paths(tmp_path: Path, bad_paths: Any) -> None:
    out = tmp_path / "out.csv"
    with pytest.raises(ValueError, match="paths must be an iterable of Path"):
        convert(bad_paths, out)
    assert not out.exists()


def test_convert_rejects_non_path_element_in_paths(tmp_path: Path) -> None:
    raw = tmp_path / "r.json"
    raw.write_text('{"companies": []}', encoding="utf-8")
    out = tmp_path / "out.csv"
    with pytest.raises(ValueError, match="paths must be an iterable of Path"):
        convert([raw, str(raw)], out)  # type: ignore[list-item]
    assert not out.exists()


@pytest.mark.parametrize("bad_max_bytes", [True, False, 0, -1, "5", 1.5])
def test_convert_rejects_invalid_max_bytes(tmp_path: Path, bad_max_bytes: Any) -> None:
    out = tmp_path / "out.csv"
    with pytest.raises(ValueError, match="max_bytes must be an integer >= 1"):
        convert([], out, max_bytes=bad_max_bytes)
    assert not out.exists()


def test_max_bytes_exact_fit_succeeds_and_exceeded_fails_without_output(tmp_path: Path) -> None:
    raw = tmp_path / "r.json"
    payload = b'{"companies": [{"businessId": {"value": "0000004-3"}, "status": "2"}]}'
    raw.write_bytes(payload)

    out_ok = tmp_path / "ok.csv"
    assert convert([raw], out_ok, max_bytes=len(payload)) == (1, 0)
    assert out_ok.exists()

    out_fail = tmp_path / "fail.csv"
    with pytest.raises(RegisterError, match=raw.name):
        convert([raw], out_fail, max_bytes=len(payload) - 1)
    assert not out_fail.exists()


def test_missing_file_raises_register_error(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    out = tmp_path / "out.csv"
    with pytest.raises(RegisterError, match="missing.json"):
        convert([missing], out)
    assert not out.exists()


def test_invalid_utf8_and_invalid_json_raise_register_error(tmp_path: Path) -> None:
    bad_utf8 = tmp_path / "bad_utf8.json"
    bad_utf8.write_bytes(b"\xff\xfe\xfd")
    out = tmp_path / "out.csv"
    with pytest.raises(RegisterError, match="bad_utf8.json"):
        convert([bad_utf8], out)
    assert not out.exists()

    bad_json = tmp_path / "bad_json.json"
    bad_json.write_text("{not json", encoding="utf-8")
    with pytest.raises(RegisterError, match="bad_json.json"):
        convert([bad_json], out)
    assert not out.exists()


def test_deeply_nested_json_raises_register_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(text: str) -> object:
        raise RecursionError("maximum recursion depth exceeded")

    monkeypatch.setattr(ytj_json.json, "loads", _boom)
    nested = tmp_path / "nested.json"
    nested.write_text("{}", encoding="utf-8")
    out = tmp_path / "out.csv"
    with pytest.raises(RegisterError, match="nested.json"):
        convert([nested], out)
    assert not out.exists()


@pytest.mark.parametrize(
    "payload",
    [
        "[1, 2]",
        "null",
        '"hello"',
        '{"companies": {}}',
        '{"companies": "bad"}',
        '{"companies": [1]}',
        '{"companies": [{}]}',
        '{"companies": [{"businessId": "0000001-9"}]}',
        '{"companies": [{"businessId": {}}]}',
        '{"companies": [{"businessId": {"value": ""}}]}',
        '{"companies": [{"businessId": {"value": "   "}}]}',
        '{"companies": [{"businessId": {"value": 123}}]}',
        '{"companies": [{"businessId": {"value": "0000001-9"}, "names": "bad"}]}',
        '{"companies": [{"businessId": {"value": "0000001-9"}, "names": ["bad"]}]}',
        '{"companies": [{"businessId": {"value": "0000001-9"}, "mainBusinessLine": "71202"}]}',
        '{"companies": [{"businessId": {"value": "0000001-9"}, "mainBusinessLine": {"descriptions": "bad"}}]}',
        '{"companies": [{"businessId": {"value": "0000001-9"}, "mainBusinessLine": {"descriptions": [1]}}]}',
        '{"companies": [{"businessId": {"value": "0000001-9"}, "addresses": "bad"}]}',
        '{"companies": [{"businessId": {"value": "0000001-9"}, "addresses": [1]}]}',
        '{"companies": [{"businessId": {"value": "0000001-9"}, "addresses": [{"postOffices": "bad"}]}]}',
        '{"companies": [{"businessId": {"value": "0000001-9"}, "addresses": [{"postOffices": [1]}]}]}',
    ],
)
def test_malformed_json_shapes_raise_register_error(tmp_path: Path, payload: str) -> None:
    raw = tmp_path / "malformed.json"
    raw.write_text(payload, encoding="utf-8")
    out = tmp_path / "out.csv"
    with pytest.raises(RegisterError, match="malformed.json"):
        convert([raw], out)
    assert not out.exists()


def test_null_names_and_missing_or_non_str_name_entries_are_handled_safely(tmp_path: Path) -> None:
    raw = tmp_path / "safe.json"
    raw.write_text(
        '{"companies": ['
        '{"businessId": {"value": "0000005-1"}, "status": "2", "names": null},'
        '{"businessId": {"value": "0000006-0"}, "status": "2", "names": [{"type": "1"}, {"type": "1", "name": 42}]}'
        "]}",
        encoding="utf-8",
    )
    out = tmp_path / "out.csv"
    assert convert([raw], out) == (2, 0)
    rows = list(csv.reader(out.open(encoding="utf-8")))
    assert rows[1][1] == "0000005-1" and rows[1][2] == ""
    assert rows[2][1] == "0000006-0" and rows[2][2] == ""


def test_atomic_output_does_not_create_or_clobber_on_second_file_failure(tmp_path: Path) -> None:
    good = tmp_path / "good.json"
    good.write_text(
        '{"companies": [{"businessId": {"value": "0000001-9"}, "status": "2"}]}',
        encoding="utf-8",
    )
    bad = tmp_path / "bad.json"
    bad.write_text("{broken", encoding="utf-8")

    out_new = tmp_path / "new.csv"
    with pytest.raises(RegisterError, match="bad.json"):
        convert([good, bad], out_new)
    assert not out_new.exists()
    assert not list(tmp_path.glob("*.tmp"))

    out_existing = tmp_path / "existing.csv"
    out_existing.write_text("original-content\n", encoding="utf-8")
    with pytest.raises(RegisterError, match="bad.json"):
        convert([good, bad], out_existing)
    assert out_existing.read_text(encoding="utf-8") == "original-content\n"
    assert not list(tmp_path.glob("*.tmp"))


def test_output_oserror_is_wrapped_in_register_error(tmp_path: Path) -> None:
    raw = tmp_path / "good.json"
    raw.write_text('{"companies": []}', encoding="utf-8")
    out = tmp_path / "no_such_dir" / "out.csv"
    with pytest.raises(RegisterError, match="out.csv"):
        convert([raw], out)
