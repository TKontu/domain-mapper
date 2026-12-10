"""SO-09: the CSV business register adapter; offline."""

from __future__ import annotations

from pathlib import Path

import pytest
from adapters.business_csv import COLUMNS, OPTIONAL_COLUMNS, CsvBusinessRegister

from adapters.registers import BusinessRegister, RegisterError
from core.claim_check import normalise_name

HEADER = ",".join(COLUMNS)
ROW = "Reg,R-1,Alpha Ltd,XA,2001-02-03,10-49,active,https://r.example/1,Holding Oy,Top AG"


def write(tmp_path: Path, *lines: str) -> Path:
    path = tmp_path / "b.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_reads_records_with_owners(tmp_path) -> None:
    other = "Reg,R-2,Alpha Ltd,XB,,,active,https://r.example/2,,"
    path = write(tmp_path, HEADER, ROW, other)
    register = CsvBusinessRegister(path, name="b", fold=normalise_name)
    assert isinstance(register, BusinessRegister)
    record = register.lookup("R-1")
    assert record is not None and record.owner == "Holding Oy" and record.ultimate_owner == "Top AG"
    assert str(record.founded) == "2001-02-03"
    second = register.lookup("R-2")
    assert second is not None and second.owner is None and second.founded is None
    assert [r.register_id for r in register.named("ALPHA, ltd.", "XA")] == ["R-1"]
    assert register.named("Alpha", "XA") == []
    assert [r.register_id for r in register.search("alpha")] == ["R-1", "R-2"]
    assert [r.register_id for r in register.search("alpha", country="xb")] == ["R-2"]
    assert len(register.sha256) == 64


@pytest.mark.parametrize(
    "lines",
    [
        ("a,b",),
        (HEADER,),
        (HEADER, ROW, ROW),
        (HEADER, ROW.replace("XA", "X1")),
        (HEADER, ROW.replace("2001-02-03", "2001-2-3")),
        (HEADER, "Reg,R-1"),
        (HEADER, ROW, ""),
    ],
)
def test_refuses_bad_files(tmp_path, lines) -> None:
    with pytest.raises(RegisterError):
        CsvBusinessRegister(write(tmp_path, *lines), name="b", fold=normalise_name)


def test_missing_file(tmp_path) -> None:
    with pytest.raises(RegisterError, match="cannot be read"):
        CsvBusinessRegister(tmp_path / "none.csv", name="b", fold=normalise_name)


def test_reads_optional_business_line_and_sites(tmp_path) -> None:
    header = ",".join(COLUMNS + OPTIONAL_COLUMNS)
    other = "Reg,R-2,Alpha Ltd,XB,,,active,https://r.example/2,,,,"
    path = write(tmp_path, header, ROW + ",71202 Testing,HELSINKI; TAMPERE", other)
    register = CsvBusinessRegister(path, name="b", fold=normalise_name)
    record = register.lookup("R-1")
    assert record is not None
    assert (record.business_line, record.sites) == ("71202 Testing", "HELSINKI; TAMPERE")
    other = register.lookup("R-2")
    assert other is not None and other.business_line is None and other.sites is None


def test_old_files_have_no_business_line_or_sites(tmp_path) -> None:
    record = CsvBusinessRegister(write(tmp_path, HEADER, ROW), name="b", fold=normalise_name)
    found = record.lookup("R-1")
    assert found is not None and found.business_line is None and found.sites is None


def test_new_header_rows_need_all_cells(tmp_path) -> None:
    header = ",".join(COLUMNS + OPTIONAL_COLUMNS)
    with pytest.raises(RegisterError, match="row 2"):
        CsvBusinessRegister(write(tmp_path, header, ROW), name="b", fold=normalise_name)
