"""SO-02: the register export adapter; offline, temporary files only."""

from __future__ import annotations

import hashlib
from datetime import date
from pathlib import Path

import pytest

from adapters.accreditation_csv import COLUMNS, CsvAccreditationRegister
from adapters.registers import AccreditationRecord, AccreditationRegister, RegisterError
from core.claim_check import normalise_name

HEADER = ",".join(COLUMNS)
GOOD = "Reg,R-1,Arven Ltd,xa,active,All work,2025-01-01,2027-01-01,https://r.example/1"


def load(tmp_path: Path, *rows: str, header: str = HEADER) -> CsvAccreditationRegister:
    path = tmp_path / "r.csv"
    path.write_text("\n".join([header, *rows]) + "\n", encoding="utf-8")
    return CsvAccreditationRegister(path, name="reg", fold=normalise_name)


def test_columns_map_one_to_one_onto_the_record(tmp_path):
    assert COLUMNS == tuple(AccreditationRecord.__dataclass_fields__)
    register = load(tmp_path, GOOD, "Reg,R-2,Other,,withdrawn,,,,https://r.example/2")
    assert isinstance(register, AccreditationRegister)
    assert register.lookup("R-1") == AccreditationRecord(
        "Reg", "R-1", "Arven Ltd", "XA", "active", "All work",
        date(2025, 1, 1), date(2027, 1, 1), "https://r.example/1",
    )  # fmt: skip
    other = register.lookup("R-2")
    assert other is not None
    assert (other.country, other.scope_text, other.valid_from, other.valid_until) == (
        None, "", None, None,
    )  # fmt: skip
    assert register.lookup("R-3") is None


def test_hash_is_the_file_content(tmp_path):
    register = load(tmp_path, GOOD)
    assert register.sha256 == hashlib.sha256((tmp_path / "r.csv").read_bytes()).hexdigest()


def test_byte_order_mark_and_quoted_line_break(tmp_path):
    path = tmp_path / "r.csv"
    row = 'Reg,R-1,"Arven, Ltd",XA,active,"one\ntwo",,,https://r.example/1'
    path.write_bytes(b"\xef\xbb\xbf" + f"{HEADER}\r\n{row}\r\n".encode())
    record = CsvAccreditationRegister(path, name="reg", fold=normalise_name).lookup("R-1")
    assert record is not None
    assert (record.organisation, record.scope_text) == ("Arven, Ltd", "one\ntwo")


def test_entries_for_is_a_folded_substring_search_with_filters_and_limit(tmp_path):
    register = load(
        tmp_path,
        "Reg,1,Árven-Works Ltd,XA,active,,,,https://r.example/1",
        "Reg,2,ARVEN WORKS,XB,withdrawn,,,,https://r.example/2",
        "Reg,3,Other,XA,active,,,,https://r.example/3",
    )

    def ids(**kw):
        return [r.register_id for r in register.entries_for("arven works", **kw)]

    assert ids() == ["1", "2"]
    assert ids(country="xb") == ["2"]
    assert ids(status="active") == ["1"]
    assert ids(limit=1) == ["1"]
    with pytest.raises(ValueError):
        ids(limit=0)
    with pytest.raises(ValueError):
        register.entries_for("--")


@pytest.mark.parametrize(
    ("rows", "message"),
    [
        ([GOOD, GOOD], "row 3.*repeats register_id"),
        ([GOOD.replace("active", "Active")], "row 2.*status"),
        ([GOOD.replace("active", "")], "row 2.*status"),
        ([GOOD.replace("2025-01-01", "01.01.2025")], "row 2.*valid_from"),
        ([GOOD.replace("2025-01-01", "20250101")], "row 2.*valid_from"),
        ([GOOD.replace("2027-01-01", "2027-02-30")], "row 2.*valid_until"),
        ([GOOD.replace("2027-01-01", "2024-01-01")], "row 2.*valid_until"),
        ([GOOD.replace("xa", "Xaland")], "row 2.*country"),
        ([GOOD.replace("Arven Ltd", " ")], "row 2.*organisation"),
        ([GOOD.replace("Arven Ltd", "--")], "row 2.*organisation"),
        ([GOOD.replace("R-1", "")], "row 2.*register_id"),
        ([GOOD.replace("https://r.example/1", "")], "row 2.*source_url"),
        ([GOOD + ",extra"], "row 2.*10 cells"),
        ([GOOD, "Reg,R-2"], "row 3.*2 cells"),
        ([GOOD, "", GOOD.replace("R-1", "R-2")], "row 3.*0 cells"),
        ([GOOD, 'Reg,"R-2'], "row 3"),
        ([], "no entries"),
    ],
)
def test_bad_rows_are_refused_by_number(tmp_path, rows, message):
    with pytest.raises(RegisterError, match=message):
        load(tmp_path, *rows)


@pytest.mark.parametrize("header", ["", "a,b", HEADER + ",x", HEADER.replace("status", "state")])
def test_bad_header_is_refused(tmp_path, header):
    with pytest.raises(RegisterError, match="row 1.*header"):
        load(tmp_path, GOOD, header=header)


def test_empty_missing_and_undecodable_files_are_refused(tmp_path):
    path = tmp_path / "r.csv"
    with pytest.raises(RegisterError, match="cannot be read"):
        CsvAccreditationRegister(path, name="reg", fold=normalise_name)
    path.write_bytes(b"")
    with pytest.raises(RegisterError, match="row 1.*header"):
        CsvAccreditationRegister(path, name="reg", fold=normalise_name)
    path.write_bytes(f"{HEADER}\n".encode() + GOOD.replace("Arven", "Årven").encode("latin-1"))
    with pytest.raises(RegisterError, match="row 2.*UTF-8"):
        CsvAccreditationRegister(path, name="reg", fold=normalise_name)
