"""UNIT-698: rows named after a legal unit count only that unit's pages (invented names)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core import capability_map as cm
from core import dossier_extract, unit_rows
from core.attribute_store import AttributeValueRow
from core.runs import Base, create_db_engine
from core.unit_rows import UnitRow, UnitRowsError

GROUP = "https://acme.example/services"
OWN = "https://acme.example/fi"
LISTED = "https://acme.example/north/"
GONE = "https://acme.example/gone"
OTHER = "https://beta.example/"


def _row(eid: int, kind: str, text: str, url: str, sha: str) -> dict[str, object]:
    return {
        "entity_id": eid, "kind": kind, "text": text, "quote": f"q {text}", "url": url,
        "retrieved_utc": "2026-01-01T00:00:00+00:00", "sha256": sha, "model": "m",
        "accepted": True, "grounded": True,
    }  # fmt: skip


ROWS = [
    _row(1, "service", "Group catering", GROUP, "a1"),
    _row(1, "service", "Unit printing", OWN, "a2"),
    _row(1, "service", "Listed binding", LISTED, "a3"),
    _row(1, "service", "Lost service", GONE, "a4"),
    _row(1, "business_model", "Group owns many firms", GROUP, "a1"),
    _row(2, "service", "Beta catering", OTHER, "b1"),
]


# --- declaration ------------------------------------------------------------------------------


def test_load_declares_names_and_pages() -> None:
    doc = {"7": {"names": ["Acme Widgets Oy", " Acme  Widgets "], "pages": [LISTED]}}
    assert unit_rows.load_unit_rows(json.dumps(doc), {7, 8}) == {
        7: UnitRow(("Acme Widgets Oy", "Acme Widgets"), frozenset({"https://acme.example/north"}))
    }


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("{", "not JSON"),
        ("[]", "object"),
        ("{}", "no unit row"),
        ('{"x": {"names": ["A"]}}', "entity id"),
        ('{"9": {"names": ["A"]}}', "not in the map"),
        ('{"7": {}}', "name"),
        ('{"7": {"names": []}}', "name"),
        ('{"7": {"names": ["  "]}}', "name"),
        ('{"7": {"names": "Acme"}}', "name"),
        ('{"7": {"names": ["A"], "pages": "https://a.example"}}', "pages"),
        ('{"7": {"names": ["A"], "pages": ["a.example"]}}', "pages"),
        ('{"7": {"names": ["A"], "page": []}}', "unknown key"),
        ('{"7": {"names": ["A"]}, "7": {"names": ["B"]}}', "twice"),
        ('{"7": {"names": ["A"]}, "07": {"names": ["B"]}}', "twice"),
    ],
)
def test_load_refuses_bad_declarations(raw: str, message: str) -> None:
    with pytest.raises(UnitRowsError, match=message):
        unit_rows.load_unit_rows(raw, {7})


# --- name match -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ("Contact ACME\n  Widgets oy, North", True),
        ("(Acme Widgets Oy)", True),
        ("Acme Widgets Oyj is another company", False),
        ("MegaAcme Widgets Oy", False),
        ("Acme Widgets AB", False),
        ("the Acme group", False),
    ],
)
def test_names_match_on_word_boundaries(text: str, named: bool) -> None:
    assert UnitRow(("Acme Widgets Oy",), frozenset()).named_in(text) is named


def test_name_is_literal_and_may_end_in_punctuation() -> None:
    unit = UnitRow(("A.C. Goods Ltd.",), frozenset())
    assert unit.named_in("by A.C. Goods Ltd. in 2020") and not unit.named_in("AxC. Goods Ltd.")


# --- filter -----------------------------------------------------------------------------------


def test_filter_keeps_only_unit_pages_of_declared_rows() -> None:
    items = cm.load_items(json.dumps(r) for r in ROWS)
    texts = {GROUP: "The Acme group", OWN: "Acme Oy prints"}
    asked: list[str] = []

    def page_text(item: cm.Item) -> str | None:
        asked.append(item.url)
        return texts.get(item.url)

    units = {1: UnitRow(("Acme Oy",), frozenset({unit_rows.url_key(LISTED)}))}
    kept, report = unit_rows.filter_items(items, units, page_text)
    assert [i.text for i in kept] == ["Unit printing", "Listed binding", "Beta catering"]
    assert report[1] == {
        "items": 5, "items_kept": 2, "items_excluded": 3, "items_without_page_text": 1,
        "pages": 4, "pages_excluded": 2, "pages_without_text": 1,
    }  # fmt: skip
    assert asked == [GROUP, OWN, GONE]  # each page once; not listed pages, not other rows


def test_filter_judges_each_stored_version_of_a_page() -> None:
    rows = [_row(1, "service", "old", OWN, "v1"), _row(1, "service", "new", OWN, "v2")]
    items = cm.load_items(json.dumps(r) for r in rows)
    units = {1: UnitRow(("Acme Oy",), frozenset())}
    kept, report = unit_rows.filter_items(
        items, units, lambda i: "Acme Oy" if i.sha256 == "v2" else "the group"
    )
    assert [i.text for i in kept] == ["new"]
    assert report[1]["pages"] == 1 and report[1]["pages_excluded"] == 0


# --- CLI --------------------------------------------------------------------------------------


def _store(path: Path) -> Path:
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE entity (id INTEGER, name TEXT, primary_domain TEXT);"
        "CREATE TABLE snapshot (id INTEGER, url TEXT, final_url TEXT, sha256 TEXT,"
        " entity_id INTEGER DEFAULT 1);"
        "CREATE TABLE chunk (snapshot_id INTEGER, seq INTEGER, text TEXT, page INTEGER,"
        " char_start INTEGER DEFAULT 0, char_end INTEGER DEFAULT 0);"
    )
    con.executemany(
        "INSERT INTO entity VALUES (?, ?, ?)",
        [(1, "Acme Oy", "acme.example"), (2, "Beta Oy", "beta.example")],
    )
    con.executemany(
        "INSERT INTO snapshot (id, url, final_url, sha256) VALUES (?, ?, ?, ?)",
        [(1, GROUP, GROUP, "a1"), (2, "https://acme.example/old", OWN, "a2"),
         (3, LISTED, LISTED, "a3"), (4, GONE, GONE, "a4"), (5, GONE, GONE, "other"),
         (6, OWN, OWN, "a2")],
    )  # fmt: skip
    con.executemany(  # snapshot 4 is stored without text; 5 is another version of that page
        "INSERT INTO chunk (snapshot_id, seq, text) VALUES (?, ?, ?)",
        [(1, 0, "The Acme group"), (2, 1, "Oy prints"), (2, 0, "About Acme"), (3, 0, "North"),
         (5, 0, "Acme Oy")],
    )  # fmt: skip
    con.commit()
    con.close()
    return path


def _args(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setattr(cli, "_git_ignored", lambda p: True)
    (tmp_path / "items.jsonl").write_text("\n".join(json.dumps(r) for r in ROWS))
    ids = {i.text: i.id for i in cm.load_items(json.dumps(r) for r in ROWS)}
    tax = {
        "services": {
            "Catering": [ids["Group catering"], ids["Beta catering"]],
            "Printing": [ids["Unit printing"]],
        },
        "sectors": {"Retail": [ids["Group owns many firms"], ids["Beta catering"]]},
    }
    (tmp_path / "tax.json").write_text(json.dumps(tax))
    export = [{"entity_id": 1, "facts": {"founded": {"value": "1990"}}}, {"entity_id": 2}]
    (tmp_path / "export.jsonl").write_text("\n".join(json.dumps(r) for r in export))
    (tmp_path / "units.json").write_text(
        json.dumps({"1": {"names": ["Acme Oy"], "pages": [LISTED]}})
    )
    return ["capability-map", "--items", str(tmp_path / "items.jsonl"), "--taxonomy",
            str(tmp_path / "tax.json"), "--export", str(tmp_path / "export.jsonl"),
            "--entity-names-db", str(_store(tmp_path / "s.db"))]  # fmt: skip


def _pages(tmp_path: Path) -> Path:
    """A source page of entity 1 with a section pre-rendered by ``dossier-render``."""
    pages = tmp_path / "src"
    pages.mkdir()
    section = dossier_extract.render_section([r for r in ROWS if r["entity_id"] == 1])
    (pages / "1-aa.html").write_text(
        dossier_extract.insert_section("<html><body><h1>a</h1></body></html>", section)
    )
    return pages


def test_cli_applies_the_rule_to_cells_profile_and_dossier_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _args(tmp_path, monkeypatch)
    out = tmp_path / "o"
    res = CliRunner().invoke(
        cli.app, [*args, "--out", str(out), "--entity-pages", str(_pages(tmp_path)),
                  "--unit-rows", str(tmp_path / "units.json")],
    )  # fmt: skip
    assert res.exit_code == 0, res.output
    assert (
        "unit row 1: excluded 3 of 5 items and 2 of 4 pages"
        " (no stored page text: 1 items, 1 pages)" in res.output
    )
    page = (out / "pages" / "1-aa.html").read_text()
    for gone in ("Group catering", "Group owns many firms", "Lost service", GROUP):
        assert gone not in page
    for kept in ("Unit printing", "Listed binding"):
        assert page.count(kept) >= 2  # profile and dossier section
    fill = json.loads((out / "fill.json").read_text())
    assert fill["unit_rows"]["1"]["items_excluded"] == 3
    # "Catering" and "Retail" lose the unit and fall under the 2-provider rule
    assert fill["after"]["groups"]["services"]["columns"] == 0
    assert fill["after"]["groups"]["sectors"]["columns"] == 0
    assert fill["after"]["groups"]["facts"]["filled"] == 0  # EXPORT-706: not from a register
    assert "named after a legal unit" in (out / "pages" / "method.html").read_text()


def test_cli_unit_row_without_items_left_keeps_its_minimal_page(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A page of an earlier render must be overwritten, not left with group statements."""
    args = _args(tmp_path, monkeypatch)
    (tmp_path / "empty").mkdir()
    args += ["--out", str(tmp_path / "o"), "--entity-pages", str(tmp_path / "empty")]
    assert CliRunner().invoke(cli.app, args).exit_code == 0
    page = tmp_path / "o" / "pages" / "1-profile.html"
    assert "Group catering" in page.read_text()
    (tmp_path / "units.json").write_text('{"1": {"names": ["Nobody Oy"]}}')
    res = CliRunner().invoke(cli.app, [*args, "--unit-rows", str(tmp_path / "units.json")])
    assert res.exit_code == 0, res.output
    text = page.read_text()
    assert "Group catering" not in text and "No verified dossier items" in text


def test_cli_without_the_option_is_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _args(tmp_path, monkeypatch)
    out = tmp_path / "o"
    res = CliRunner().invoke(
        cli.app, [*args, "--out", str(out), "--entity-pages", str(_pages(tmp_path))]
    )
    assert res.exit_code == 0 and "unit row" not in res.output
    assert "unit_rows" not in json.loads((out / "fill.json").read_text())
    assert "legal unit" not in (out / "pages" / "method.html").read_text()
    assert "Group catering" in (out / "pages" / "1-aa.html").read_text()


@pytest.mark.parametrize(
    ("doc", "message"),
    [('{"5": {"names": ["X"]}}', "not in the map"), ('{"1": {"names": []}}', "name")],
)
def test_cli_bad_declaration_exits_before_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, doc: str, message: str
) -> None:
    args = _args(tmp_path, monkeypatch)
    (tmp_path / "units.json").write_text(doc)
    res = CliRunner().invoke(
        cli.app, [*args, "--out", str(tmp_path / "o"), "--unit-rows", str(tmp_path / "units.json")]
    )
    assert res.exit_code == 2 and message in res.output and not (tmp_path / "o").exists()


def test_cli_needs_a_store_and_a_readable_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = [*_args(tmp_path, monkeypatch), "--out", str(tmp_path / "o")]
    units = ["--unit-rows", str(tmp_path / "units.json")]
    i = args.index("--entity-names-db")
    res = CliRunner().invoke(cli.app, [*args[:i], *args[i + 2 :], *units])
    assert res.exit_code == 2 and "--entity-names-db" in res.output
    res = CliRunner().invoke(cli.app, [*args, "--unit-rows", str(tmp_path / "no.json")])
    assert res.exit_code == 2 and "unit rows" in res.output


# --- EXPORT-705: stored facts of an entity without assessments ----------------------------------

SOURCE = "https://register.example/acme"


def _fact(attribute: str, value: str, tier: str | None = "registry") -> dict[str, object]:
    if tier is None:
        return {"attribute_id": attribute, "value_json": value, "basis": "asserted"}
    return {
        "attribute_id": attribute, "value_json": value, "basis": "stated", "source_tier": tier,
        "register_source": SOURCE, "register_sha256": "5beaac5d",
    }  # fmt: skip


def _add_facts(db: Path, facts: dict[int, list[dict[str, object]]]) -> None:
    """The fact tables of the real schema in ``db``, with ``facts`` per entity id."""
    engine = create_db_engine(f"sqlite:///{db}")
    Base.metadata.create_all(engine)  # keeps the small tables of _store
    with Session(engine) as session:
        session.add_all(
            AttributeValueRow(entity_id=eid, **fact) for eid, rows in facts.items() for fact in rows
        )
        session.commit()
    engine.dispose()


def _files(out: Path) -> dict[str, bytes]:
    return {str(p.relative_to(out)): p.read_bytes() for p in out.rglob("*") if p.is_file()}


def _render(tmp_path: Path, args: list[str], name: str) -> tuple[dict[str, bytes], str, int]:
    """Files, output and the number of filled fact cells of one render."""
    res = CliRunner().invoke(cli.app, [*args, "--out", str(tmp_path / name)])
    assert res.exit_code == 0, res.output
    files = _files(tmp_path / name)
    filled = json.loads(files["fill.json"])["after"]["groups"]["facts"]["filled"]
    return files, res.output, filled


def test_cli_map_shows_stored_facts_of_an_entity_without_export_facts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _args(tmp_path, monkeypatch)
    # entity 2 has items only
    (tmp_path / "export.jsonl").write_text(
        json.dumps({"entity_id": 1, "facts": {"founded": {"value": "1990"}}})
    )
    _, _, before = _render(tmp_path, args, "before")
    _add_facts(
        tmp_path / "s.db", {2: [_fact("founded", "2012-03-12"), _fact("sites", "NORTHTOWN")]}
    )
    files, output, after = _render(tmp_path, args, "after")
    assert (before, after) == (1, 3)
    grid = files["capability-map.html"].decode()
    assert "2012-03-12" in grid and "NORTHTOWN" in grid and "1990" in grid
    assert SOURCE in grid and "register sha256: 5beaac5d" in grid  # source and receipt
    assert "stored facts: 2 added for 1 provider(s) without facts in the export" in output


def test_cli_map_keeps_export_facts_when_the_store_differs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _args(tmp_path, monkeypatch)
    before, _, _ = _render(tmp_path, args, "before")
    _add_facts(tmp_path / "s.db", {1: [_fact("founded", "1991"), _fact("sites", "NORTHTOWN")]})
    files, output, _ = _render(tmp_path, args, "after")
    assert files == before  # neither the other value nor the fact only the store has
    assert "warning: stored facts of 1 provider(s) differ from the export" in output


def test_cli_map_does_not_warn_when_export_and_store_agree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _args(tmp_path, monkeypatch)
    _add_facts(tmp_path / "s.db", {1: [_fact("founded", "1990")]})
    assert "stored facts" not in _render(tmp_path, args, "o")[1]


def test_cli_map_stored_facts_make_no_new_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The rows are the entities of the export and the items; facts alone add none."""
    args = _args(tmp_path, monkeypatch)
    before, _, _ = _render(tmp_path, args, "before")
    _add_facts(tmp_path / "s.db", {3: [_fact("founded", "2012-03-12")]})
    files, output, _ = _render(tmp_path, args, "after")
    assert files == before and "stored facts" not in output


def test_cli_map_store_without_facts_changes_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _args(tmp_path, monkeypatch)
    before, _, _ = _render(tmp_path, args, "no_table")
    _add_facts(tmp_path / "s.db", {})
    files, output, _ = _render(tmp_path, args, "empty_table")
    assert files == before and "stored facts" not in output


def test_cli_map_adds_only_register_facts_to_a_unit_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _args(tmp_path, monkeypatch)
    (tmp_path / "export.jsonl").write_text(json.dumps({"entity_id": 2}))
    facts = [_fact("founded", "2012-03-12"), _fact("sites", "SITETOWN", tier=None)]
    _add_facts(tmp_path / "s.db", {1: facts})
    assert _render(tmp_path, args, "plain")[2] == 2
    files, output, filled = _render(
        tmp_path, [*args, "--unit-rows", str(tmp_path / "units.json")], "units"
    )
    grid = files["capability-map.html"].decode()
    assert filled == 1 and "2012-03-12" in grid and "SITETOWN" not in grid
    assert "stored facts: 1 added for 1 provider(s)" in output
    assert "1 left out of unit rows (not from a register)" in output


def test_cli_map_unreadable_stored_facts_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _args(tmp_path, monkeypatch)
    con = sqlite3.connect(tmp_path / "s.db")
    con.execute("CREATE TABLE attribute_value (id INTEGER)")
    con.close()
    res = CliRunner().invoke(cli.app, [*args, "--out", str(tmp_path / "o")])
    assert res.exit_code == 2 and "cannot read stored facts" in res.output
