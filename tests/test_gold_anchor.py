"""GS-06: stratified anchor subset for minimum human review."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from core.gold_anchor import pick_anchor, read_anchor
from typer.testing import CliRunner

from app import cli
from core.gold_pages import write_gold_pages
from core.scope_pack import load_scope_pack

EXAMPLE = Path(__file__).resolve().parents[1] / "scopes" / "_example"
STATUSES = ["zzst_meets", "zzst_partial", "zzst_not_stated", "zzst_red_flag"]


def _write(
    tmp_path: Path, n_cells: int = 40, statuses: list[str] | None = None
) -> tuple[Path, Path]:
    statuses = statuses or STATUSES
    cells, keys = [], []
    for i in range(n_cells):
        cid = f"c-{i:016x}"
        cells.append(
            {
                "cell_id": cid,
                "primary_domain": f"e{i % 7}.example.com",
                "criterion_id": f"crit{i % 5}",
                "criterion": "Q?",
                "evidence": [],
            }
        )
        # Skewed: the first status dominates.
        status = statuses[0 if i % 3 else (i // 3) % len(statuses)]
        keys.append({"cell_id": cid, "status": status})
    cp, kp = tmp_path / "cells.jsonl", tmp_path / "cells.key.jsonl"
    cp.write_text("".join(json.dumps(r) + "\n" for r in cells), encoding="utf-8")
    kp.write_text("".join(json.dumps(r) + "\n" for r in keys), encoding="utf-8")
    return cp, kp


def test_same_seed_same_ids(tmp_path: Path) -> None:
    cp, kp = _write(tmp_path)
    a = pick_anchor(cp, kp, n=15, seed=1)
    assert a == pick_anchor(cp, kp, n=15, seed=1)
    ids = a["cell_ids"]
    assert isinstance(ids, list) and len(ids) == 15 and len(set(ids)) == 15
    assert a["n"] == 15 and a["seed"] == 1
    assert pick_anchor(cp, kp, n=15, seed=2)["cell_ids"] != ids


def test_n_capped_at_cell_count(tmp_path: Path) -> None:
    cp, kp = _write(tmp_path, n_cells=6)
    a = pick_anchor(cp, kp, n=15, seed=1)
    assert isinstance(a["cell_ids"], list) and len(a["cell_ids"]) == 6
    assert a["n"] == 6


def test_every_status_represented(tmp_path: Path) -> None:
    cp, kp = _write(tmp_path)
    a = pick_anchor(cp, kp, n=4, seed=3)
    assert a["strata"] == {s: 1 for s in sorted(STATUSES)}
    a = pick_anchor(cp, kp, n=15, seed=1)
    strata = a["strata"]
    assert isinstance(strata, dict)
    assert set(strata) == set(STATUSES) and sum(strata.values()) == 15


def test_spreads_entities(tmp_path: Path) -> None:
    cp, kp = _write(tmp_path)
    a = pick_anchor(cp, kp, n=7, seed=1)
    ids = a["cell_ids"]
    assert isinstance(ids, list)
    assert len({int(c[2:], 16) % 7 for c in ids}) >= 5


def test_missing_key_refused(tmp_path: Path) -> None:
    cp, kp = _write(tmp_path, n_cells=3)
    kp.write_text(kp.read_text().splitlines()[0] + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="no status"):
        pick_anchor(cp, kp, n=2, seed=1)


def test_cli_and_pages(tmp_path: Path) -> None:
    cp, kp = _write(tmp_path, n_cells=12)
    out = tmp_path / "anchor.json"
    args = ["gold-anchor", "--cells", str(cp), "--key", str(kp)]
    r = CliRunner().invoke(cli.app, [*args, "--n", "5", "--seed", "1", "--out", str(out)])
    assert r.exit_code == 0, r.output
    data = json.loads(out.read_text())
    assert set(data) == {"cell_ids", "n", "seed", "strata"}
    assert "zzst" not in r.output
    ids = read_anchor(out)
    assert ids == data["cell_ids"]

    plain, anch = tmp_path / "plain", tmp_path / "anch"
    base = ["gold-pages", "--scope", str(EXAMPLE), "--cells", str(cp), "--root"]
    r = CliRunner().invoke(cli.app, [*base, str(plain)])
    assert r.exit_code == 0, r.output
    r = CliRunner().invoke(cli.app, [*base, str(anch), "--anchor", str(out)])
    assert r.exit_code == 0, r.output
    reg = json.loads((anch / "pages.json").read_text())
    keys = list(reg)
    assert set(keys[:5]) == set(ids)
    assert all(reg[k].startswith("anchor · ") for k in keys[:5])
    assert not any("anchor" in reg[k] for k in keys[5:])
    assert {p.name for p in (anch / "pages").iterdir()} == {
        p.name for p in (plain / "pages").iterdir()
    }
    for f in [anch / "pages.json", *(anch / "pages").iterdir()]:
        assert "zzst" not in f.read_text()


def test_without_anchor_byte_identical(tmp_path: Path) -> None:
    cp, _ = _write(tmp_path, n_cells=8)
    pack = load_scope_pack(EXAMPLE)
    a, b = tmp_path / "a", tmp_path / "b"
    write_gold_pages(pack, cp, a)
    write_gold_pages(pack, cp, b, anchor=None)
    files = sorted(f for f in a.rglob("*") if f.is_file())
    assert files
    for f in files:
        assert f.read_bytes() == (b / f.relative_to(a)).read_bytes()
    # Order and titles are the plain cells order.
    reg = json.loads((a / "pages.json").read_text())
    assert list(reg) == [f"c-{i:016x}" for i in range(8)]
    assert reg["c-0000000000000000"] == "e0.example.com / crit0"


def test_unknown_anchor_id_refused(tmp_path: Path) -> None:
    cp, _ = _write(tmp_path, n_cells=3)
    pack = load_scope_pack(EXAMPLE)
    with pytest.raises(ValueError, match="not in cells"):
        write_gold_pages(pack, cp, tmp_path / "r", anchor=["c-ffffffffffffffff"])


def test_review_index_lists_anchor_titles_first() -> None:
    from app.review_server import _index_key

    pages = {
        "a1": "plain one",
        "b2": "anchor · second",
        "c3": "plain three",
        "d4": "anchor · fourth",
    }
    order = [k for k, _ in sorted(pages.items(), key=_index_key)]
    assert order == ["b2", "d4", "a1", "c3"]
    plain = {"z": "z", "a": "a", "m": "m"}
    assert [k for k, _ in sorted(plain.items(), key=_index_key)] == sorted(plain)
