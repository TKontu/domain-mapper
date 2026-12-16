"""OPFACT-721: operator statements on the capability map (invented providers of scopes/_example)."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from app import cli
from core import capability_map as cm
from core import operator_statements as ops
from core import review_site

EXAMPLE = Path("scopes/_example")
DAY = "2026-02-03"
REGISTER = {"outcome": "confirmed", "check_date": DAY, "matches": [{"register": "R"}]}


def _item(eid: int, kind: str, text: str) -> dict[str, object]:
    return {
        "entity_id": eid, "kind": kind, "text": text, "quote": f"we do {text}",
        "url": f"https://p{eid}.example/", "retrieved_utc": DAY, "accepted": True,
        "grounded": True, "model": "m", "value": text,
    }  # fmt: skip


@pytest.fixture(autouse=True)
def _ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_git_ignored", lambda p: True)


def _rows(tmp_path: Path) -> list[dict[str, Any]]:
    """The example file, copied with its receipt to ``tmp_path``."""
    for name in ("operator-statements.jsonl", "operator-receipt.md"):
        shutil.copy(EXAMPLE / name, tmp_path / name)
    text = (tmp_path / "operator-statements.jsonl").read_text()
    return [json.loads(x) for x in text.splitlines()]


def _render(tmp_path: Path, name: str, rows: list[dict[str, Any]] | None = None) -> Any:
    items = [_item(e, "service", t) for e in (1, 2) for t in ("legal", "subtitles")]
    items.append(_item(1, "service", "braille"))  # one provider: no column on the map
    (tmp_path / "items.jsonl").write_text("\n".join(json.dumps(r) for r in items))
    ids = [i.id for i in cm.load_items(json.dumps(r) for r in items)]
    tax = {"services": {"Legal translation": [ids[0], ids[2]], "Subtitling": [ids[1], ids[3]],
                        "Braille": [ids[4]]}}  # fmt: skip
    (tmp_path / "tax.json").write_text(json.dumps(tax))
    owner = {"value": "X", "receipt": {"register_source": "r", "register_sha256": "ab"}}
    export = [{"entity_id": e, "criterion_id": "iso17100", "facts": {"owner": owner},
               "register": REGISTER} for e in (1, 2, 3)]  # fmt: skip
    (tmp_path / "export.jsonl").write_text("\n".join(json.dumps(r) for r in export))
    site = [_item(1, "turnaround", "5 days"), _item(2, "turnaround", "2 weeks")]
    (tmp_path / "site.jsonl").write_text("\n".join(json.dumps(r) for r in site))
    pages = tmp_path / "src"
    pages.mkdir(exist_ok=True)
    for e in (1, 2, 3):
        (pages / f"{e}-x.html").write_text(f"<html><head></head><body>{e}</body></html>")
    args = ["capability-map", "--out", str(tmp_path / name), "--entity-pages", str(pages)]
    for option, file in (("items", "items.jsonl"), ("taxonomy", "tax.json"),
                         ("export", "export.jsonl"), ("site-columns", "site.jsonl")):  # fmt: skip
        args += [f"--{option}", str(tmp_path / file)]
    if rows is not None:
        path = tmp_path / "st.jsonl"
        path.write_text("\n".join(json.dumps(r) for r in rows))
        args += ["--operator-statements", str(path)]
    return CliRunner().invoke(cli.app, args)


def _data(page: Path) -> dict[str, Any]:
    found = re.search(r'id="cap-data">(.*?)</script>', page.read_text(), re.S)
    assert found
    data: dict[str, Any] = json.loads(found[1].replace("<\\/", "</"))
    return data


def _cells(page: Path) -> dict[tuple[int, str], dict[str, Any]]:
    data = _data(page)
    out = {}
    for key, cell in data["cells"].items():
        eid, n = key.split(":")
        out[int(eid), data["cols"][int(n)]["key"]] = cell
    return out


def _files(out: Path) -> dict[str, bytes]:
    return {str(p.relative_to(out)): p.read_bytes() for p in out.rglob("*") if p.is_file()}


LEGAL, SUBS, TIME = "services:Legal translation", "services:Subtitling", "facts:site_turnaround"


def test_example_fills_confirms_denies_and_lists_the_conflict(tmp_path: Path) -> None:
    res = _render(tmp_path, "o", _rows(tmp_path))
    assert res.exit_code == 0, res.output
    assert _render(tmp_path, "plain").exit_code == 0
    out, plain = tmp_path / "o", tmp_path / "plain"
    now, before = (_cells(d / "pages" / "compare.html") for d in (out, plain))
    assert now[3, LEGAL]["v"] == f"operator statement {DAY}" and now[3, LEGAL]["s"] == "operator"
    assert now[3, TIME]["v"] == f"3 working days (operator statement {DAY})"
    assert now[3, SUBS]["s"] == "not_offered" and "not offered" in now[3, SUBS]["v"]
    assert now[1, LEGAL]["n"] == f"confirmed by operator statement {DAY}"
    assert now[2, SUBS]["n"] == f"operator says: not offered ({DAY})"
    for key in ((1, LEGAL), (2, SUBS)):  # the evidence stays as it was
        cell = {k: v for k, v in now[key].items() if k != "n"}
        cell["d"] = {k: v for k, v in cell["d"].items() if k != cm.OPERATOR_DETAIL}
        assert cell == before[key]
    touched = {(3, LEGAL), (3, TIME), (3, SUBS), (1, LEGAL), (2, SUBS)}
    assert {k: v for k, v in now.items() if k not in touched} == {
        k: v for k, v in before.items() if k not in touched
    }
    fill = json.loads((out / "fill.json").read_text())
    old = json.loads((plain / "fill.json").read_text())
    said = fill["operator_statements"]
    assert (said["statements"], said["unsure"]) == (6, 1)
    assert [len(said[k]) for k in ("filled", "confirmed", "not_offered")] == [2, 1, 1]
    assert said["conflicts"] == [
        {"entity_id": 2, "column": SUBS, "date": DAY, "map": "offers", "operator": "not offered"}
    ]
    assert fill["after_without_operator_statements"] == old["after"]
    new, was = fill["after"]["overall"], old["after"]["overall"]
    assert new["value_or_listed"] == was["value_or_listed"]
    assert (new["operator_statement"], new["not_offered"]) == (2, 1)
    assert new["blank"] == was["blank"] - 3 and new["cells"] == was["cells"]
    assert fill["columns_excluded"] == old["columns_excluded"]


def test_every_page_names_the_source(tmp_path: Path) -> None:
    assert _render(tmp_path, "o", _rows(tmp_path)).exit_code == 0
    pages = tmp_path / "o" / "pages"
    for name in ("capability-map", "capability-matrix", "compare", "3-x"):
        text = (pages / f"{name}.html").read_text()
        assert f"operator statement {DAY}" in text, name
        assert "operator-receipt.md" in text and "Gamma translates legal texts" in text, name
    matrix = (pages / "capability-matrix.html").read_text()
    assert "offers</a>" + cm.OPERATOR_MARK in matrix  # the words are in its tip and drawer
    assert f"confirmed by operator statement {DAY}" in matrix.partition('id="cap-data"')[2]
    assert "methods: certified translation" in (pages / "3-x.html").read_text()
    method = (pages / "method.html").read_text()
    assert "not evidence found by a model" in method
    assert "2 rest only on an operator statement and 1 says" in method
    assert "op[*" not in matrix and '"operator": "Operator statement"' in matrix
    # a provider without a service does not come up when a buyer filters on it
    row = re.search(r'<tr class="provider" ([^>]*)data-search="entity 3"', matrix)
    assert row and "Legal translation" in row[1] and "Subtitling" not in row[1]


def test_without_the_option_and_with_only_unsure_answers_nothing_changes(tmp_path: Path) -> None:
    unsure = [{**r, "answer": "?"} for r in _rows(tmp_path) if "value" not in r]
    assert _render(tmp_path, "plain").exit_code == 0
    assert _render(tmp_path, "unsure", unsure).exit_code == 0
    plain, other = _files(tmp_path / "plain"), _files(tmp_path / "unsure")
    del other["fill.json"], plain["fill.json"]
    assert plain == other
    # no trace of the optional parts of the shared script and style
    assert all(b"op[*" not in x and b"operator" not in x for x in plain.values())


def test_statement_does_not_bring_a_column_on_the_map(tmp_path: Path) -> None:
    row = {**_rows(tmp_path)[0], "column": "Braille"}  # would be its second provider
    res = _render(tmp_path, "o", [row])
    assert res.exit_code == 0, res.output
    fill = json.loads((tmp_path / "o" / "fill.json").read_text())
    said = fill["operator_statements"]
    assert [x["column"] for x in said["column_not_on_map"]] == ["services:Braille"]
    assert "Braille" not in (tmp_path / "o" / "pages" / "compare.html").read_text()


def test_another_stated_value_is_a_conflict_and_the_same_one_a_confirmation(tmp_path: Path) -> None:
    base = _rows(tmp_path)[1]
    res = _render(tmp_path, "o", [{**base, "entity_id": 1}, {**base, "entity_id": 2,
                                                             "value": "2", "unit": "weeks"}])  # fmt: skip
    assert res.exit_code == 0, res.output
    said = json.loads((tmp_path / "o" / "fill.json").read_text())["operator_statements"]
    assert [(x["entity_id"], x["operator"]) for x in said["conflicts"]] == [(1, "3 working days")]
    assert [x["entity_id"] for x in said["confirmed"]] == [2]


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"entity_id": 9}, "provider 9 is not on the map"),
        ({"entity_id": "3"}, "entity_id"),
        ({"column": "Dubbing"}, "not a column of the map"),
        ({"column": "iso17100"}, "from registers only"),
        ({"column": "owner", "value": "Y Oy"}, "from registers only"),
        ({"column": TIME}, "needs a value"),
        ({"value": "3"}, "takes no value"),
        ({"answer": "N", "value": "3"}, "only the answer Y"),
        ({"answer": "yes"}, "answer is not"),
        ({"date": ""}, "no date"),
        ({"date": "3.2.2026"}, "YYYY-MM-DD"),
        ({"receipt": None}, "no receipt"),
        ({"receipt": "gone.md"}, "cannot be read"),
        ({"sha256": "0" * 64}, "another sha256"),
        ({"verbatim": " "}, "no verbatim"),
        ({"detail": "x"}, "detail"),
        ({"note": "x"}, "unknown key note"),
    ],
)
def test_bad_statement_exits_2_and_writes_nothing(
    tmp_path: Path, change: dict[str, Any], message: str
) -> None:
    res = _render(tmp_path, "o", [{**_rows(tmp_path)[0], **change}])
    assert res.exit_code == 2 and message in res.output, res.output
    assert not _files(tmp_path / "o")


def test_contradicting_rows_are_refused_and_agreeing_ones_kept_together(tmp_path: Path) -> None:
    row = _rows(tmp_path)[0]
    res = _render(tmp_path, "o", [row, {**row, "column": LEGAL, "answer": "N"}])
    assert res.exit_code == 2 and "lines 1 and 2 contradict" in res.output
    res = _render(tmp_path, "o", [row, {**row, "date": "2026-03-04", "verbatim": "Still so."}])
    assert res.exit_code == 0, res.output
    cell = _cells(tmp_path / "o" / "pages" / "compare.html")[3, LEGAL]
    assert cell["v"] == "operator statement 2026-03-04"
    assert len(cell["d"][cm.OPERATOR_DETAIL]["statements"]) == 2


def test_a_not_disclosed_cell_is_filled_and_an_ambiguous_label_refused(tmp_path: Path) -> None:
    _rows(tmp_path)
    said = ops.load_statements(tmp_path / "operator-statements.jsonl")[1]
    searched = cm.Cell("not disclosed (searched x)", state=cm.NOT_DISCLOSED)
    column = cm.Column("facts", TIME, "Turnaround", {3: searched})
    (got,), report = ops.apply_statements([column], [column], [said], {3})
    assert report["filled"] and column.cells[3] is searched  # the input is not changed
    assert got.cells[3].state == cm.OPERATOR and "not disclosed" in str(got.cells[3].detail["why"])
    twins = [cm.Column(g, f"{g}:Legal translation", "Legal translation") for g in cm.COUNT_GROUPS]
    legal = ops.load_statements(tmp_path / "operator-statements.jsonl")[0]
    with pytest.raises(ops.OperatorStatementsError, match="several columns"):
        ops.apply_statements(twins, twins, [legal], {3})


def test_example_receipt_digest_and_private_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    digest = hashlib.sha256((EXAMPLE / "operator-receipt.md").read_bytes()).hexdigest()
    rows = _rows(tmp_path)
    assert {r["sha256"] for r in rows} == {digest}
    monkeypatch.setattr(cli, "_git_ignored", lambda p: False)
    res = _render(tmp_path, "o", rows)
    assert res.exit_code == 2 and "gitignored" in res.output


def test_only_the_map_command_reads_statements() -> None:
    """The separate tier: no prompt, judge, gold, precision or export code knows the file."""
    users = {
        str(p) for d in ("core", "app", "adapters", "scripts") for p in Path(d).rglob("*.py")
        if re.search(r"operator_statements|OPERATOR_DETAIL", p.read_text())
    }  # fmt: skip
    assert users == {
        "app/cli.py", "core/capability_map.py", "core/operator_statements.py",
        "core/review_site.py", "core/topic_map.py",
    }  # fmt: skip
    source = Path("app/cli.py").read_text()
    first = source.index("def capability_map_cmd(")
    inside = source[first : source.index("\ndef ", first)]
    used = source.count("operator_statements_mod")
    assert used == inside.count("operator_statements_mod") + 1  # the import
    assert source.count('"--operator-statements"') == 1


def test_optional_parts_of_the_script_are_cut_or_kept_whole() -> None:
    for text in (review_site.CSS, review_site.JS, review_site.OPERATOR_CSS, review_site.OPERATOR_JS):
        assert "op[*" not in text and "*]op" not in text
    assert "operator" not in review_site.JS + review_site.CSS
