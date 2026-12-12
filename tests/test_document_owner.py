"""PDF-702: a stored PDF that does not name the provider is held back (invented names)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from app import cli
from core import capability_map as cm
from core import document_owner as owner
from core import dossier_extract
from core.document_owner import DocumentsError, ProviderNames, provider_names
from tests.test_unit_rows import _row

SITE = "https://acme.example"
OWN, FOREIGN = f"{SITE}/own.pdf", f"{SITE}/maker.pdf"
PLAIN, HTML = f"{SITE}/download?id=4", f"{SITE}/services"
NO_TEXT, GONE = f"{SITE}/scan.pdf", f"{SITE}/gone.pdf"
BETA = "https://beta.example/"


# --- which names count ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "domain", "legal", "names"),
    [
        # a page title: only the part that the domain confirms, never the topic
        ("Failure Analysis | Acme Labs", "acmelabs.example", [], {"Acme Labs"}),
        ("Testing - Acme", "www.acme.example", [], {"Acme"}),
        ("Testing – ACME North | Home", "acme.co.example", [], {"ACME North"}),
        # a company name, also without its legal form when the domain confirms it
        ("Acme Widgets Oy", "acme.example", [], {"Acme Widgets Oy", "Acme Widgets"}),
        # "Industrial Services" alone proves nothing, and neither does the word of the domain
        ("Industrial Services Oy (gears.example)", "gears.example", [], {"Industrial Services Oy"}),
        ("Testing Services", "acme.example", [], set()),
        ("Testing | Home", "acme.example", ["Beta Testing Oy"], {"Beta Testing Oy"}),
        ("Institute of Things", "iot.example", ["Esineiden Instituutti"],
         {"Esineiden Instituutti"}),
        # too short as a word of its own
        ("Testing - ABC", "abc.example", ["ABC Oy"], {"ABC Oy"}),
        ("7", "", ["Solutions"], set()),
    ],
)  # fmt: skip
def test_names_that_count(name: str, domain: str, legal: list[str], names: set[str]) -> None:
    assert set(provider_names(name, domain, legal).names) == names


@pytest.mark.parametrize(
    ("text", "named"),
    [
        ("Brochure of ACME\n  widgets OY", True),
        ("Acme Widgetsin esite", False),  # an inflected name is not guessed
        ("MegaAcme Widgets makes gears", False),
        ("the acme of quality", False),
        ("write to sales@Acme.example.", True),
        ("www.acme.example/fi", True),
        ("www.my-acme.example", False),
        ("www.acme.example.org", False),
        ("www.megaacme.example", False),
    ],
)
def test_text_names_the_provider_as_whole_words(text: str, named: bool) -> None:
    assert provider_names("Acme Widgets Oy", "acme.example", []).named_in(text) is named


# --- declaration ------------------------------------------------------------------------------


def test_declaration_gives_accepted_addresses() -> None:
    doc = {"7": {"accept": {"HTTPS://Acme.example/own.pdf#p2": "read: the provider's own terms"}}}
    assert owner.load_accepted(json.dumps(doc), {7}) == {7: frozenset({OWN})}


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("{", "not JSON"),
        ("[]", "object"),
        ("{}", "no accepted document"),
        ('{"x": {"accept": {"https://a.example": "r"}}}', "entity id"),
        ('{"9": {"accept": {"https://a.example": "r"}}}', "not in the map"),
        ('{"7": ["https://a.example"]}', "object"),
        ('{"7": {}}', "accept"),
        ('{"7": {"accept": {}}}', "accept"),
        ('{"7": {"accept": ["https://a.example"]}}', "accept"),
        ('{"7": {"accept": {"https://a.example": "r"}, "pages": []}}', "unknown key"),
        ('{"7": {"accept": {"https://a.example": " "}}}', "reason"),
        ('{"7": {"accept": {"https://a.example": null}}}', "reason"),
        ('{"7": {"accept": {"a.example/x.pdf": "r"}}}', "http"),
        ('{"7": {"accept": {"file:///x.pdf": "r"}}}', "http"),
        ('{"7": {"accept": {"https://a.example": "r", "https://a.example": "s"}}}', "twice"),
        ('{"7": {"accept": {"https://a.example/x": "r", "https://A.example/x/": "s"}}}', "twice"),
        ('{"7": {"accept": {"https://a.example": "r"}}, "07": {}}', "twice"),
    ],
)
def test_declaration_refusals(raw: str, message: str) -> None:
    with pytest.raises(DocumentsError, match=message):
        owner.load_accepted(raw, {7})


# --- rule -------------------------------------------------------------------------------------

PAGES: dict[str, tuple[str, str | None]] = {  # address -> stored type, text
    OWN: ("application/pdf", "Acme Oy: our services"),
    FOREIGN: ("Application/PDF; charset=binary", "Maker Gears manufactures gears"),
    PLAIN: ("application/pdf", "Maker Gears manual"),
    HTML: ("text/html; charset=utf-8", "We do things"),
    NO_TEXT: ("application/pdf", None),
}
ROWS = [
    _row(1, "service", "Own service", OWN, "s1"),
    _row(1, "service", "Maker gears", FOREIGN, "s2"),
    _row(1, "business_model", "Maker sells worldwide", FOREIGN, "s2"),
    {**_row(1, "service", "Maker refused", FOREIGN, "s2"), "accepted": False},
    _row(1, "service", "Maker manual", PLAIN, "s3"),
    _row(1, "service", "Web service", HTML, "s4"),
    _row(1, "service", "Scanned service", NO_TEXT, "s5"),
    _row(1, "service", "Lost service", GONE, "s6"),
    _row(2, "service", "Beta gears", BETA, "b1"),
]


def _filter(accepted: dict[int, frozenset[str]], names: ProviderNames | None = None) -> Any:
    asked: list[str] = []

    def text(item: cm.Item) -> str | None:
        asked.append(item.url)
        return PAGES[item.url][1]

    result = owner.filter_items(
        cm.load_items(json.dumps(r) for r in ROWS if r["entity_id"] == 1),
        {1: names or provider_names("Acme Oy", "acme.example", [])},
        accepted,
        lambda item: {PAGES[item.url][0]} if item.url in PAGES else set(),
        text,
    )
    return result, asked


def test_only_pdfs_that_do_not_name_the_provider_are_held() -> None:
    (kept, counts, held), asked = _filter({})
    assert [i.text for i in kept] == [
        "Own service", "Web service", "Scanned service", "Lost service"
    ]  # fmt: skip
    assert counts[1] == {
        "pdfs": 4, "pdfs_held": 2, "items_on_pdfs": 5, "items_held": 3,
        "items_accepted_by_declaration": 0, "items_not_checked": 2,
    }  # fmt: skip
    assert [i.text for i in held] == ["Maker gears", "Maker sells worldwide", "Maker manual"]
    assert asked == [OWN, FOREIGN, PLAIN, NO_TEXT]  # each version once; no web page


def test_an_accepted_document_counts_and_is_reported_apart() -> None:
    (kept, counts, held), asked = _filter({1: frozenset({FOREIGN})})
    assert "Maker gears" in {i.text for i in kept} and [i.text for i in held] == ["Maker manual"]
    assert counts[1]["items_accepted_by_declaration"] == 2 and counts[1]["items_held"] == 1
    assert FOREIGN not in asked


def test_a_provider_without_a_usable_name_is_not_checked() -> None:
    (kept, counts, held), asked = _filter({}, ProviderNames((), ""))
    assert len(kept) == 7 and not held and not asked
    assert counts[1]["items_not_checked"] == 6  # every PDF item and the one that is not stored


def test_each_stored_version_of_a_document_is_judged() -> None:
    rows = [_row(1, "service", "old", OWN, "v1"), _row(1, "service", "new", OWN, "v2")]
    kept, counts, held = owner.filter_items(
        cm.load_items(json.dumps(r) for r in rows),
        {1: provider_names("Acme Oy", "acme.example", [])}, {},
        lambda item: {"application/pdf"},
        lambda item: "Acme Oy" if item.sha256 == "v2" else "Maker",
    )  # fmt: skip
    assert [i.text for i in kept] == ["new"] and [i.text for i in held] == ["old"]
    assert (counts[1]["pdfs"], counts[1]["pdfs_held"]) == (1, 0)  # part of it still counts


# --- CLI --------------------------------------------------------------------------------------


def _store(path: Path) -> Path:
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE entity (id INTEGER, name TEXT, primary_domain TEXT);"
        "CREATE TABLE entity_identifier (entity_id INTEGER, legal_name TEXT, country TEXT,"
        " confidence TEXT, source TEXT);"
        "CREATE TABLE snapshot (id INTEGER, url TEXT, final_url TEXT, sha256 TEXT,"
        " entity_id INTEGER, content_type TEXT);"
        "CREATE TABLE chunk (snapshot_id INTEGER, seq INTEGER, text TEXT, page INTEGER,"
        " char_start INTEGER DEFAULT 0, char_end INTEGER DEFAULT 0);"
    )
    con.executemany(
        "INSERT INTO entity VALUES (?, ?, ?)",
        [(1, "Acme Oy", "acme.example"), (2, "Beta Oy", "beta.example")],
    )
    # a low-confidence identifier may belong to another company
    con.execute("INSERT INTO entity_identifier VALUES (1, 'Maker Gears', 'FI', 'low', 'x')")
    for sid, (url, (kind, text)) in enumerate(PAGES.items(), 1):
        con.execute(
            "INSERT INTO snapshot VALUES (?, ?, ?, ?, 1, ?)",
            (sid, f"{url}?from", url, f"s{sid}", kind),
        )
        if text:
            con.execute("INSERT INTO chunk (snapshot_id, seq, text) VALUES (?, 0, ?)", (sid, text))
    con.execute("INSERT INTO snapshot VALUES (9, ?, ?, 'b1', 2, 'text/html')", (BETA, BETA))
    con.commit()
    con.close()
    return path


def _args(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    monkeypatch.setattr(cli, "_git_ignored", lambda p: True)
    (tmp_path / "items.jsonl").write_text("\n".join(json.dumps(r) for r in ROWS))
    ids = {i.text: i.id for i in cm.load_items(json.dumps(r) for r in ROWS)}
    tax = {
        "services": {
            "Gears": [ids["Maker gears"], ids["Beta gears"]],
            "Other": [ids["Web service"]],
        },
        "sectors": {},
    }
    (tmp_path / "tax.json").write_text(json.dumps(tax))
    (tmp_path / "export.jsonl").write_text('{"entity_id": 1}\n{"entity_id": 2}')
    pages = tmp_path / "src"
    pages.mkdir()
    section = dossier_extract.render_section(
        [r for r in ROWS if r["entity_id"] == 1 and r["accepted"]]
    )
    (pages / "1-aa.html").write_text(
        dossier_extract.insert_section("<html><body><h1>a</h1></body></html>", section)
    )
    return ["capability-map", "--items", str(tmp_path / "items.jsonl"), "--taxonomy",
            str(tmp_path / "tax.json"), "--export", str(tmp_path / "export.jsonl"),
            "--entity-pages", str(pages), "--out", str(tmp_path / "o"),
            "--entity-names-db", str(_store(tmp_path / "s.db"))]  # fmt: skip


def _method(tmp_path: Path) -> str:
    return (tmp_path / "o" / "pages" / "method.html").read_text()


def _run(args: list[str], tmp_path: Path) -> tuple[str, dict[str, Any], str]:
    """Output, fill.json and the page of entity 1."""
    res = CliRunner().invoke(cli.app, args)
    assert res.exit_code == 0, res.output
    fill = json.loads((tmp_path / "o" / "fill.json").read_text())
    return res.output, fill, (tmp_path / "o" / "pages" / "1-aa.html").read_text()


def test_cli_holds_back_and_lists_documents_of_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out, fill, page = _run(_args(tmp_path, monkeypatch), tmp_path)
    assert (
        "documents of entity 1: held back 2 of 4 PDFs and 3 of 5 items on PDFs (text does not name"
        " the provider); accepted by declaration: 0 items; not checked: 2 items" in out
    )
    assert fill["pdf_owner"]["held"] == [
        {"entity_id": 1, "url": PLAIN, "items": 1, "items_accepted": 1},
        {"entity_id": 1, "url": FOREIGN, "items": 3, "items_accepted": 2},
    ]
    assert fill["pdf_owner"]["entities"]["1"]["items_not_checked"] == 2
    assert "2" not in fill["pdf_owner"]["entities"]
    assert fill["after"]["groups"]["services"]["columns"] == 0  # "Gears" has one provider left
    assert "2 documents with 3 accepted statements" in _method(tmp_path)  # PDF-703
    assert "2 statements could not be checked" in _method(tmp_path)
    for gone in ("Maker gears", "Maker manual", "Maker sells worldwide", FOREIGN):
        assert gone not in page
    for kept in ("Own service", "Web service", "Scanned service", "Lost service"):
        assert page.count(kept) >= 2  # profile and dossier section


def test_cli_declaration_accepts_a_document_and_names_unused_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _args(tmp_path, monkeypatch)
    doc = {"1": {"accept": {FOREIGN: "read: own", f"{SITE}/old.pdf": "read: own"}}}
    (tmp_path / "docs.json").write_text(json.dumps(doc))
    out, fill, page = _run([*args, "--accepted-documents", str(tmp_path / "docs.json")], tmp_path)
    assert [h["url"] for h in fill["pdf_owner"]["held"]] == [PLAIN]
    assert fill["after"]["groups"]["services"]["columns"] == 1
    assert "Maker sells worldwide" in page and "Maker manual" not in page
    assert "entity 1: 1 accepted document(s) cited by no item" in out


def test_cli_counts_an_item_excluded_by_the_unit_rule_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _args(tmp_path, monkeypatch)
    unit = {"1": {"names": ["Acme Oy"], "pages": [PLAIN]}}
    (tmp_path / "units.json").write_text(json.dumps(unit))
    _, fill, page = _run([*args, "--unit-rows", str(tmp_path / "units.json")], tmp_path)
    assert fill["unit_rows"]["1"]["items_excluded"] == 5  # FOREIGN (2), HTML, NO_TEXT, GONE
    counts = fill["pdf_owner"]["entities"]["1"]
    assert counts["items_on_pdfs"] == 2 and counts["items_held"] == 1
    # a page checked for the unit rule still needs the declaration of documents
    assert [(h["url"], h["items_accepted"]) for h in fill["pdf_owner"]["held"]] == [(PLAIN, 1)]
    assert "Own service" in page and "Maker manual" not in page


@pytest.mark.parametrize(
    ("doc", "message"),
    [
        ('{"5": {"accept": {"https://a.example": "r"}}}', "not in the map"),
        ('{"1": {"accept": {"ftp://a.example": "r"}}}', "http"),
        (None, "accepted documents"),
    ],
)
def test_cli_bad_declaration_exits_before_writing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, doc: str | None, message: str
) -> None:
    args = _args(tmp_path, monkeypatch)
    if doc is not None:
        (tmp_path / "docs.json").write_text(doc)
    res = CliRunner().invoke(
        cli.app, [*args, "--accepted-documents", str(tmp_path / "docs.json")]
    )
    assert res.exit_code == 2 and message in res.output and not (tmp_path / "o").exists()


def test_cli_store_without_page_tables(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Names only: every item is kept and reported as not checked; a declaration is refused."""
    args = _args(tmp_path, monkeypatch)
    con = sqlite3.connect(tmp_path / "s.db")
    con.execute("DROP TABLE snapshot")
    con.commit()
    con.close()
    doc = ["--accepted-documents", str(tmp_path / "docs.json")]
    (tmp_path / "docs.json").write_text(json.dumps({"1": {"accept": {FOREIGN: "read: own"}}}))
    res = CliRunner().invoke(cli.app, [*args, *doc])
    assert res.exit_code == 2 and "snapshot" in res.output and not (tmp_path / "o").exists()
    out, fill, page = _run(args, tmp_path)
    assert "warning: the store has no snapshot.content_type" in out and "snapshot" in out
    assert fill["pdf_owner"]["held"] == [] and "snapshot" in fill["pdf_owner"]["not_run"]
    assert fill["pdf_owner"]["entities"]["1"]["items_not_checked"] == 7
    assert "Maker gears" in page and "held back" not in _method(tmp_path)


def test_cli_without_a_store_says_that_nothing_was_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _args(tmp_path, monkeypatch)[:-2]
    out, fill, _ = _run(args, tmp_path)
    assert "note: cited PDFs were not checked" in out and "pdf_owner" not in fill
    assert "held back" not in _method(tmp_path)
    (tmp_path / "docs.json").write_text("{}")
    res = CliRunner().invoke(
        cli.app, [*args, "--accepted-documents", str(tmp_path / "docs.json")]
    )
    assert res.exit_code == 2 and "--entity-names-db" in res.output
