"""Tests for GS-07 ``landscape gold-adjudicate``; neutral ``scopes/_example``-style fakes only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from app import cli
from core.gold_adjudicate import GoldAdjudicateError, adjudicate
from core.gold_import import import_labels
from core.gold_pick import cell_id

SECRET = "SECRET-QUOTE-TEXT"
STATUSES = {"strong", "standard", "weak", "red_flag", "silent", "na"}
C1 = cell_id("a.example", "iso17100")
C2 = cell_id("a.example", "public_terms")
C3 = cell_id("b.example", "iso17100")
C4 = cell_id("b.example", "public_terms")


def ans(status: str, quote: str = "q", note: str = "n") -> dict[str, str]:
    return {"status": status, "quote": quote, "note": note}


def write(tmp_path: Path, name: str, obj: object) -> Path:
    path = tmp_path / name / "answers.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj), encoding="utf-8")
    return path


def cells_file(tmp_path: Path) -> Path:
    path = tmp_path / "cells.jsonl"
    rows = [
        {"cell_id": cell_id(d, c), "primary_domain": d, "criterion_id": c, "evidence": []}
        for d in ("a.example", "b.example")
        for c in ("iso17100", "public_terms")
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def fixture(tmp_path: Path) -> tuple[Path, Path, Path]:
    a = write(tmp_path, "A", {C1: ans("strong"), C2: ans("cant_judge"), C3: ans("cant_judge")})
    b = write(tmp_path, "B", {C1: ans("strong"), C2: ans("cant_judge"), C3: ans("weak", "QB")})
    return a, b, cells_file(tmp_path)


def test_split_agree_and_dispute(tmp_path):
    a, b, cells = fixture(tmp_path)
    out = tmp_path / "out"
    s = adjudicate(a, b, cells, out)
    assert (s.agreed, s.disputed, s.unjudged, s.open) == (2, 1, 1, 1)
    agreed = json.loads((out / "agreed.json").read_text())
    assert set(agreed) == {C1, C2} and agreed[C2]["status"] == "cant_judge"
    rows = [json.loads(x) for x in (out / "disputed.jsonl").read_text().splitlines()]
    assert rows == [
        {
            "cell_id": C3,
            "a": {"status": "cant_judge", "quote": "q", "note": "n"},
            "b": {"status": "weak", "quote": "QB", "note": "n"},
        }
    ]
    assert not list(out.glob("*.tmp"))


def test_one_sided_answer_disputes(tmp_path):
    a = write(tmp_path, "A", {C4: ans("silent")})
    b = write(tmp_path, "B", {})
    s = adjudicate(a, b, cells_file(tmp_path), tmp_path / "out")
    assert (s.agreed, s.disputed) == (0, 1)


def test_agreed_is_importable(tmp_path):
    a, b, cells = fixture(tmp_path)
    out = tmp_path / "out"
    adjudicate(a, b, cells, out)
    root = tmp_path / "root"
    root.mkdir()
    (root / "answers.json").write_text((out / "agreed.json").read_text())
    summary = import_labels(root, cells, tmp_path / "labels", STATUSES)
    assert (summary.imported, summary.cant_judge) == (1, 1)


def test_unknown_cell_names_id_only(tmp_path):
    a = write(tmp_path, "A", {"zz-unknown": ans("strong", SECRET, SECRET)})
    b = write(tmp_path, "B", {})
    with pytest.raises(GoldAdjudicateError) as err:
        adjudicate(a, b, cells_file(tmp_path), tmp_path / "out")
    assert "zz-unknown" in str(err.value) and SECRET not in str(err.value)


def test_existing_output_refused_unless_force(tmp_path):
    a, b, cells = fixture(tmp_path)
    out = tmp_path / "out"
    adjudicate(a, b, cells, out)
    with pytest.raises(GoldAdjudicateError, match="--force"):
        adjudicate(a, b, cells, out)
    adjudicate(a, b, cells, out, force=True)


def test_resolve_merges_and_counts_open(tmp_path):
    a, b, cells = fixture(tmp_path)
    b = write(tmp_path, "B", {C1: ans("strong"), C2: ans("weak"), C3: ans("weak")})
    r = write(tmp_path, "R", {C3: ans("weak", "QR")})
    out = tmp_path / "out"
    s = adjudicate(a, b, cells, out, resolved_path=r)
    assert (s.agreed, s.disputed, s.resolved, s.open) == (1, 2, 1, 1)
    merged = json.loads((out / "answers.json").read_text())
    assert set(merged) == {C1, C3} and merged[C3]["quote"] == "QR"


def test_resolve_refuses_undisputed_cell(tmp_path):
    a, b, cells = fixture(tmp_path)
    r = write(tmp_path, "R", {C1: ans("weak", SECRET)})
    out = tmp_path / "out"
    with pytest.raises(GoldAdjudicateError) as err:
        adjudicate(a, b, cells, out, resolved_path=r)
    assert C1 in str(err.value) and SECRET not in str(err.value)
    assert not out.exists()


def test_cli(tmp_path):
    a, b, cells = fixture(tmp_path)
    r = write(tmp_path, "R", {C3: ans("weak")})
    out = tmp_path / "out"
    args = ["gold-adjudicate", "--a", str(a), "--b", str(b), "--cells", str(cells)]
    res = CliRunner().invoke(cli.app, [*args, "--out", str(out), "--resolved", str(r)])
    assert res.exit_code == 0, res.output
    assert "agreed 2 disputed 1 unjudged 1 resolved 1 open 0" in res.output
    res = CliRunner().invoke(cli.app, [*args, "--out", str(out)])
    assert res.exit_code == 2 and "--force" in res.output
