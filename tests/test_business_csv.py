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


@pytest.mark.parametrize("bad_path", ["b.csv", None, 123])
def test_init_rejects_non_path(bad_path) -> None:
    with pytest.raises(ValueError, match="path must be a Path"):
        CsvBusinessRegister(bad_path, name="b", fold=normalise_name)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_fold", [None, "normalise", 123])
def test_init_rejects_non_callable_fold(tmp_path, bad_fold) -> None:
    path = write(tmp_path, HEADER, ROW)
    with pytest.raises(ValueError, match="fold must be callable"):
        CsvBusinessRegister(path, name="b", fold=bad_fold)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_max", [True, False, 0, -1, 1.5, "10"])
def test_init_rejects_invalid_max_bytes(tmp_path, bad_max) -> None:
    path = write(tmp_path, HEADER, ROW)
    with pytest.raises(ValueError, match="max_bytes must be an integer >= 1"):
        CsvBusinessRegister(path, name="b", fold=normalise_name, max_bytes=bad_max)  # type: ignore[arg-type]


def test_max_bytes_exact_fit_and_exceeded_while_streaming(tmp_path) -> None:
    path = write(tmp_path, HEADER, ROW)
    size = path.stat().st_size
    register = CsvBusinessRegister(path, name="b", fold=normalise_name, max_bytes=size)
    assert register.lookup("R-1") is not None

    with pytest.raises(RegisterError, match=f"register b: file exceeds {size - 1} bytes"):
        CsvBusinessRegister(path, name="b", fold=normalise_name, max_bytes=size - 1)

    # Streaming: fails on byte cap before reading/decoding later invalid UTF-8 lines.
    streaming_path = tmp_path / "streaming.csv"
    streaming_path.write_bytes(f"{HEADER}\n{ROW}\n".encode() + b"\xff\xfe\n")
    cap = len(HEADER.encode()) + 1
    with pytest.raises(RegisterError, match=f"register b: file exceeds {cap} bytes"):
        CsvBusinessRegister(streaming_path, name="b", fold=normalise_name, max_bytes=cap)


@pytest.mark.parametrize("bad_name", [None, 123, "", "   "])
def test_search_rejects_invalid_name(tmp_path, bad_name) -> None:
    register = CsvBusinessRegister(write(tmp_path, HEADER, ROW), name="b", fold=normalise_name)
    with pytest.raises(ValueError, match="name"):
        register.search(bad_name)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_name", [None, 123, "", "   "])
def test_named_rejects_invalid_name(tmp_path, bad_name) -> None:
    register = CsvBusinessRegister(write(tmp_path, HEADER, ROW), name="b", fold=normalise_name)
    with pytest.raises(ValueError, match="name"):
        register.named(bad_name, "XA")  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_country", [None, 123, "", "   "])
def test_named_rejects_invalid_country(tmp_path, bad_country) -> None:
    register = CsvBusinessRegister(write(tmp_path, HEADER, ROW), name="b", fold=normalise_name)
    with pytest.raises(ValueError, match="country"):
        register.named("Alpha Ltd", bad_country)  # type: ignore[arg-type]


def test_named_punctuation_only_and_country_normalisation(tmp_path) -> None:
    register = CsvBusinessRegister(write(tmp_path, HEADER, ROW), name="b", fold=normalise_name)
    assert register.named("--", "XA") == []
    assert register.named("...", "xa") == []
    assert [r.register_id for r in register.named("Alpha Ltd", " xa ")] == ["R-1"]
    assert [r.register_id for r in register.named("Alpha Ltd", "xa")] == ["R-1"]


def test_nul_byte_raises_register_error_with_row_number(tmp_path) -> None:
    path = tmp_path / "nul.csv"
    path.write_bytes(f"{HEADER}\n{ROW.replace('Alpha', 'Al\x00pha')}\n".encode())
    with pytest.raises(RegisterError, match="row 2"):
        CsvBusinessRegister(path, name="b", fold=normalise_name)
