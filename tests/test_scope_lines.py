"""SCOPE-707: accredited scope lines from ruled PDF tables, and their map columns (invented data)."""

from __future__ import annotations

import io
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from adapters.scope_document import read_pages
from core import capability_map as cm
from core import review_site as rs
from core import scope_lines as sl

LAYOUT = {
    "headers": {
        "object": ["Item", "Kohde"],
        "test": ["Property", "Kind of check"],
        "method": ["Norm", "Rules used"],
        "site": ["Place"],
    },
    "versions": ["Annex in English", "Annexe en français"],
    "footer": ["^The register is a member"],
    "ignore": ["^Scope$", "^[A-Z] = "],
    "flexible": ["VAR*", "Variable scope"],
}

type Text = tuple[float, float, str]
type Rect = tuple[float, float, float, float]


def pdf(*pages: tuple[list[Text], list[Rect]]) -> io.BytesIO:
    """A PDF whose pages hold ``(x, y, text)`` runs and filled ``(x, y, w, h)`` rectangles."""
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(len(pages)))
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode(),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for i, (texts, rects) in enumerate(pages):
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Resources"
            f" << /Font << /F1 3 0 R >> >> /Contents {5 + 2 * i} 0 R >>".encode()
        )
        # a clip path is not a drawn line: it must not cut a cell
        ops = ["50 10 2 700 re W n"]
        ops += [f"{x} {y} {w} {h} re f" for x, y, w, h in rects]
        ops += [f"BT /F1 10 Tf {x} {y} Td ({t}) Tj ET" for x, y, t in texts]
        stream = "\n".join(ops).encode("latin-1")
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    out, offsets = bytearray(b"%PDF-1.4\n"), []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n" % (len(objects) + 1, xref)
    return io.BytesIO(bytes(out) + b"%%EOF\n")


COLUMNS = ((40.0, 160.0), (200.0, 160.0), (360.0, 160.0))


def under(y: float, *columns: int) -> list[Rect]:
    """The line under a table row, drawn per column."""
    return [(x, y, w, 1.0) for n, (x, w) in enumerate(COLUMNS) if not columns or n in columns]


def row(y: float, *cells: str) -> list[Text]:
    return [(x + 10, y, t) for (x, _), t in zip(COLUMNS, cells, strict=False) if t]


HEADER = ("Item", "Property", "Norm")
FOOT: Text = (40, 20, "The register is a member of a union")


def lines(*pages: tuple[list[Text], list[Rect]], register_id: str = "Z1") -> list[sl.ScopeLine]:
    found = sl.parse_pages(read_pages(pdf(*pages)), sl.load_layout(json.dumps(LAYOUT)), register_id)
    assert found.ungrounded == 0
    return found.lines


def test_rows_headings_and_a_second_table_without_a_line_before_it() -> None:
    first = [
        (40, 740, "Z1, Invented Holder"),
        (40, 725, "Scope"),
        (40, 700, "Ropes/Strength"),
        *row(680, *HEADER),
        *row(650, "Hemp rope", "Pull test", "XN 1:2020"),
        (370, 638, "XN 2:2021"),
        *row(600, "Sail cloth", "Wear test", "VAR* XN 3"),
        (40, 560, "Boats/Noise"),
        *row(540, *HEADER),
        *row(510, "Oars", "Noise test", "XN 4"),
        FOOT,
        (370, 20, "1/9"),
    ]
    got = lines((first, under(670) + under(620) + under(530)))
    assert [(x.field, x.object, x.test, x.method, x.flexible) for x in got] == [
        ("Ropes/Strength", "Hemp rope", "Pull test", "XN 1:2020 XN 2:2021", ""),
        ("Ropes/Strength", "Sail cloth", "Wear test", "VAR* XN 3", "VAR*"),
        ("Boats/Noise", "Oars", "Noise test", "XN 4", ""),
    ]
    assert got[0].quote == "Hemp rope | Pull test | XN 1:2020 XN 2:2021"
    assert got[0].pages == [1]


def test_the_last_row_keeps_its_columns_when_the_next_table_has_others() -> None:
    two = ((40.0, 220.0), (260.0, 260.0))  # the second table: other column edges
    texts = [
        (40, 700, "Ropes"),
        *row(680, *HEADER),
        *row(650, "Hemp rope", "Pull test", "XN 1"),
        *row(600, "Sail", "Wear test"),
        (210, 588, "second line of the test"),
        *row(600, "", "", "XN 3"),
        (40, 560, "Boats"),
        (50, 540, "Item"),
        (270, 540, "Norm"),
        (50, 510, "Oars"),
        (270, 510, "XN 4"),
    ]
    got = lines((texts, under(670) + under(620) + [(x, 530, w, 1.0) for x, w in two]))
    assert [(x.field, x.object, x.test, x.method) for x in got] == [
        ("Ropes", "Hemp rope", "Pull test", "XN 1"),
        ("Ropes", "Sail", "Wear test second line of the test", "XN 3"),
        ("Boats", "Oars", "", "XN 4"),
    ]


def test_a_boxed_note_under_a_table_without_sides_does_not_hide_the_table() -> None:
    texts = [
        (40, 700, "Ropes"),
        *row(680, *HEADER),
        *row(650, "Hemp rope", "Pull test", "XN 1"),
        *row(600, "Sail"),
        (50, 588, "of cloth"),
        *row(600, "", "Wear test", "XN 3"),
        (50, 60, "* a note in a box"),
    ]
    box = [(40, 80, 480, 1.0), (40, 50, 480, 1.0), (40, 50, 0.5, 30), (520, 50, 0.5, 30)]
    got = lines((texts, under(670) + under(620) + box))
    assert [x.object for x in got] == ["Hemp rope", "Sail of cloth"]


def test_a_row_that_goes_on_after_the_page_break_is_one_line() -> None:
    one = [
        (40, 700, "Ropes"),
        *row(680, *HEADER),
        *row(650, "Hemp rope", "Pull test", "XN 1"),
        *row(600, "Sail cloth", "Wear test", "XN 3"),
        FOOT,
    ]
    two = [
        *row(680, *HEADER),
        *row(650, "", "", "XN 5"),
        *row(600, "Net", "Knot test", "XN 6"),
        FOOT,
    ]
    got = lines((one, under(670) + under(620)), (two, under(670) + under(620)))
    assert [(x.object, x.method, x.pages, x.field) for x in got] == [
        ("Hemp rope", "XN 1", [1], "Ropes"),
        ("Sail cloth", "XN 3 XN 5", [1, 2], "Ropes"),
        ("Net", "XN 6", [2], "Ropes"),
    ]


def test_vertical_lines_merged_object_and_full_width_heading() -> None:
    edges = [(40.0, 0.5), (200.0, 0.5), (360.0, 0.5), (520.0, 0.5)]
    texts = [
        *row(680, *HEADER),
        (50, 655, "Ropes, Strength: a heading that is longer than the first column"),
        *row(630, "Hemp rope", "Pull test", "XN 1"),
        *row(590, "", "Wear test", "XN 2"),
        (50, 550, "F = force"),
    ]
    rects = [
        *under(670),
        *under(645),
        *under(610, 1, 2),
        *under(570),
        *[(x, 670, w, 30) for x, w in edges],
        *[(x, 645, w, 25) for x, w in (edges[0], edges[3])],
        *[(x, 570, w, 75) for x, w in edges],
        *[(x, 540, w, 30) for x, w in (edges[0], edges[3])],
    ]
    got = lines((texts, [(a, b, w, h) for a, b, w, h in rects]))
    assert [(x.object, x.test, x.method) for x in got] == [
        ("Hemp rope", "Pull test", "XN 1"),
        ("Hemp rope", "Wear test", "XN 2"),
    ]
    heading = "Ropes, Strength: a heading that is longer than the first column"
    assert {x.field for x in got} == {heading}


def _sided(y0: float, y1: float, *under_rows: float) -> list[Rect]:
    sides = [(x, y0, 0.5, y1 - y0) for x in (40.0, 200.0, 360.0, 520.0)]
    return [*sides, *[r for y in (y0, *under_rows, y1) for r in under(y)]]


def test_a_table_that_goes_on_without_titles_and_a_column_without_one() -> None:
    one = [
        *row(680, "Item", "", "Norm"),
        *row(650, "Hemp rope", "10 kN", "XN 1"),
        FOOT,
    ]
    two = [
        (300, 760, "page two of the annex"),
        *row(680, "", "20 kN", "XN 2"),
        *row(650, "Sail", "30 kN", "XN 3"),
        FOOT,
    ]
    got = lines((one, _sided(640, 700, 670)), (two, _sided(640, 700, 670)))
    assert [(x.object, x.method, x.quote, x.pages) for x in got] == [
        ("Hemp rope", "XN 1", "Hemp rope | 10 kN | XN 1", [1]),
        ("Hemp rope", "XN 2", "Hemp rope | 20 kN | XN 2", [1, 2]),
        ("Sail", "XN 3", "Sail | 30 kN | XN 3", [2]),
    ]


def test_only_the_first_language_version_of_the_document_counts() -> None:
    def page(marker: str, item: str) -> tuple[list[Text], list[Rect]]:
        texts = [(300, 760, marker), *row(680, *HEADER), *row(650, item, "Pull test", "XN 1")]
        return texts, under(670)

    got = lines(page("Annexe en français", "Corde"), page("Annex in English", "Rope"))
    assert [(x.object, x.pages) for x in got] == [("Rope", [2])]


def test_a_document_without_a_known_table_gives_no_line_and_is_counted() -> None:
    doc = pdf(([(50, 700, "Nothing tabular")], []))
    found = sl.parse_pages(read_pages(doc), sl.load_layout(json.dumps(LAYOUT)), "Z1")
    assert (found.lines, found.pages, found.pages_with_table) == ([], 1, 0)


@pytest.mark.parametrize(
    "change", [{"headers": {}}, {"headers": {"colour": ["x"]}}, {"ignore": ["("]}, {"versions": 3}]
)
def test_a_bad_layout_is_refused(change: dict[str, object]) -> None:
    with pytest.raises(sl.ScopeLinesError):
        sl.load_layout(json.dumps({**LAYOUT, **change}))


# --- columns -------------------------------------------------------------------------------------


def _line(eid: int, obj: str, test: str, **kw: object) -> dict[str, object]:
    base = {"field": "Ropes", "method": "XN 1", "site": "", "flexible": "", "pages": [3]}
    doc = {
        "register": "REG", "register_id": f"Z{eid}", "url": f"https://reg.test/Z{eid}.pdf",
        "sha256": "ab" * 32, "retrieved_utc": "2026-01-02T00:00:00Z", "standard": "S 1 lab",
    }  # fmt: skip
    line = {"object": obj, "test": test, "quote": f"{obj} | {test} | XN 1"}
    return {"kind": "line", "entity_id": eid, **base, **doc, **line, **kw}


def _provider(eid: int, outcome: str) -> dict[str, object]:
    return {
        "kind": "provider", "entity_id": eid, "outcome": outcome, "check_date": "2026-01-03",
        "register_sha256": "cd" * 32,
    }  # fmt: skip


RULES = {
    "columns": [
        {"label": "Strength testing", "group": "services", "any": ["pull test"]},
        {"label": "Wear", "group": "scope", "any": ["wear"], "not": ["worn"], "in": ["test"]},
    ]
}


def _scope(*rows: dict[str, object]) -> sl.ScopeFile:
    return sl.load_scope_file([json.dumps(r) for r in rows])


def test_a_rule_links_whole_words_of_the_named_fields_only() -> None:
    rules = sl.load_column_rules(json.dumps(RULES))
    line = _scope(_line(1, "Wear parts", "Pull test, cold")).lines[0]
    assert [r.label for r in rules if r.matches(line)] == ["Strength testing"]
    assert not rules[0].matches(_scope(_line(1, "x", "Pull tester")).lines[0])
    assert rules[1].matches(_scope(_line(1, "x", "Wear test")).lines[0])
    assert not rules[1].matches(_scope(_line(1, "x", "Wear test, worn")).lines[0])


def test_where_narrows_a_rule_and_standard_is_read_only_on_request() -> None:
    entry = {"label": "Labs", "group": "scope", "any": ["lab"]}
    line = _scope(_line(1, "Rope", "Pull test")).lines[0]
    for change, hit in (
        ({}, False),
        ({"in": ["standard"]}, True),
        ({"in": ["standard"], "where": {"field": ["ropes", "sails"]}}, True),
        ({"in": ["standard"], "where": {"field": ["ropes"], "object": ["sail"]}}, False),
    ):
        rule = sl.load_column_rules(json.dumps({"columns": [{**entry, **change}]}))[0]
        assert rule.matches(line) is hit
    for bad in ({"where": {"colour": ["x"]}}, {"where": {"field": []}}, {"in": ["site"]}):
        with pytest.raises(sl.ScopeLinesError):
            sl.load_column_rules(json.dumps({"columns": [{**entry, **bad}]}))


def test_register_cells_fill_gaps_and_leave_existing_cells_as_they_are() -> None:
    old = cm.Cell("offers", "title", "https://a.test", detail={"quotes": [{"quote": "q"}]})
    services = cm.Column("services", "services:Strength testing", "Strength testing", {1: old})
    scope = _scope(
        _provider(1, "confirmed"), _provider(2, "confirmed"), _provider(3, "not_found"),
        _provider(4, "not_checkable"),
        _line(1, "Rope", "Pull test"), _line(2, "Rope", "Pull test"), _line(2, "Rope", "Wear"),
        _line(2, "Rope", "Colour"),
    )  # fmt: skip
    new, report = sl.apply_scope([services], scope, sl.load_column_rules(json.dumps(RULES)))
    cell = services.cells[1]
    assert (cell.text, cell.state, cell.detail["quotes"]) == ("offers", "value", [{"quote": "q"}])
    assert cell.detail["matches"][0]["register_id"] == "Z1"  # type: ignore[index]
    added = services.cells[2]
    assert (added.text, added.state) == ("accredited", "listed")
    assert added.href == "https://reg.test/Z2.pdf#page=3"
    quote = added.detail["quotes"][0]  # type: ignore[index]
    assert quote["quote"] == "Rope | Pull test | XN 1"
    assert "page 3" in quote["tier"] and "REG Z2" in quote["tier"]
    assert added.detail["sha256"] == "ab" * 32
    assert 3 not in services.cells  # a service column says nothing about an absent accreditation
    assert [c.group for c in new] == ["scope"]
    assert new[0].cells[2].state == "listed"
    assert new[0].cells[3].text == "checked, not listed"
    assert set(new[0].cells) == {2, 3}  # 1: accredited for other things; 4: not checkable
    assert report["cells_added"] == {"services": 1, "scope": 1}
    assert report["cells_with_register_receipt_added"] == 1
    assert report["lines"] == 4 and report["lines_without_column"] == 1


def test_a_service_rule_needs_a_label_of_the_map() -> None:
    with pytest.raises(sl.ScopeLinesError, match="Strength testing"):
        sl.apply_scope([], _scope(), sl.load_column_rules(json.dumps(RULES)))


def test_the_scope_group_counts_listed_providers_for_the_two_provider_rule() -> None:
    providers = [cm.Provider(n, str(n)) for n in (1, 2, 3, 4)]
    listed, absent = cm.Cell("accredited", state="listed"), cm.Cell("checked", state="not_listed")
    one = cm.Column("scope", "scope:a", "a", {1: listed, 2: absent, 3: absent})
    two = cm.Column("scope", "scope:b", "b", {1: listed, 2: listed})
    assert cm.select_columns([one, two], providers) == [two]


# --- PAGE-715: how the links were checked ---------------------------------------------------------


def _links(check: object) -> str:
    return json.dumps({**RULES, "links_checked": check})


def _method(**report: object) -> str:
    return rs.render_method([], [cm.Provider(1, "One")], {"rule": "r1", **report})


def test_the_method_page_states_the_recorded_check_with_its_figures() -> None:
    text = _links({"judges": 1, "expert": False, "links": 40, "not_supported": 3})
    assert len(sl.load_column_rules(text)) == 2  # the rules are read as before
    page = _method(link_check=sl.load_link_check(text))
    assert (
        "one LLM judge checked them; no qualified second judge confirmed them. No expert has read"
        " them. Links judged: 40, of which not supported: 3." in page
    )


def test_the_method_page_gives_no_figure_that_the_file_does_not_give() -> None:
    page = _method(link_check=sl.load_link_check(_links({"judges": 1, "expert": False})))
    assert "No expert has read them.</li>" in page and "Links judged" not in page


@pytest.mark.parametrize(
    ("check", "words"),
    [
        ({"judges": 2, "expert": False}, "2 LLM judges each checked them. No expert has read them"),
        ({"judges": 0, "expert": True}, "no LLM judge checked them. An expert has read them"),
    ],
)
def test_the_method_page_follows_the_record(check: object, words: str) -> None:
    page = _method(link_check=sl.load_link_check(_links(check)))
    assert words in page and "second judge" not in page


def test_a_file_without_the_field_is_said_to_record_no_check() -> None:
    check = sl.load_link_check(json.dumps(RULES))
    assert check is None
    page = _method(link_check=check)
    assert "records no check" in page and "LLM judge" not in page


def test_a_map_without_scope_lines_says_nothing_about_links() -> None:
    page = _method()
    assert rs.LINK_CHECK_LABEL not in page
    added = f"<li>{rs.link_check_note(None)}</li>"
    assert _method(link_check=None).replace(added, "") == page


@pytest.mark.parametrize(
    "check",
    [
        None,
        "one judge",
        {},
        {"judges": 1},
        {"expert": False},
        {"judges": 0, "expert": False},
        {"judges": -1, "expert": True},
        {"judges": True, "expert": False},
        {"judges": 1, "expert": "no"},
        {"judges": 1, "expert": False, "links": 40},
        {"judges": 1, "expert": False, "not_supported": 3},
        {"judges": 1, "expert": False, "links": 0, "not_supported": 0},
        {"judges": 1, "expert": False, "links": 40, "not_supported": 41},
        {"judges": 1, "expert": False, "links": 40, "not_supported": -1},
        {"judges": 1, "expert": False, "links": 40.0, "not_supported": 3},
        {"judges": 1, "expert": False, "date": "2026-01-01"},
    ],
)
def test_a_malformed_record_of_the_check_is_refused(check: object) -> None:
    with pytest.raises(sl.ScopeLinesError, match="links_checked"):
        sl.load_link_check(_links(check))


# --- commands ------------------------------------------------------------------------------------


def test_scope_lines_command_and_map(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import hashlib

    import sqlalchemy as sa
    from sqlalchemy.orm import Session
    from typer.testing import CliRunner

    from app import cli
    from core.entity_identifier_store import EntityIdentifierRow
    from core.entity_store import Entity
    from core.runs import Base

    pack = Path(cli.__file__).parents[1] / "scopes" / "_example"
    db = tmp_path / "m.sqlite"
    engine = sa.create_engine(f"sqlite:///{db}")
    Base.metadata.create_all(engine)
    register = (pack / "registers" / "certification_register.csv").read_text().splitlines()
    cells = dict(zip(register[0].split(","), register[1].split(","), strict=False))
    with Session(engine) as session, session.begin():
        for eid, name in ((1, cells["organisation"]), (2, "Nobody Listed")):
            session.add(
                Entity(id=eid, scope_id=cli.load_scope_pack(pack).scope.id, name=name,
                          primary_domain=f"e{eid}.test", status="in_scope")
            )  # fmt: skip
            session.add(
                EntityIdentifierRow(
                    entity_id=eid, country=cells["country"] or "XA", scheme="business_id",
                    value=str(eid), legal_name=name, confidence="high", method="t", source="t",
                    checked_utc=datetime(2026, 1, 1),
                )
            )  # fmt: skip
    engine.dispose()
    docs = tmp_path / "docs"
    docs.mkdir()
    rid = cells["register_id"]
    texts = [(40, 700, "Ropes"), *row(680, *HEADER), *row(650, "Rope", "Pull test", "XN 1")]
    body = pdf(([(40, 740, f"{rid}, {cells['organisation']}"), *texts], under(670))).getvalue()
    (docs / f"{rid}_a.pdf").write_bytes(body)
    receipts = tmp_path / "receipts.csv"
    digest = hashlib.sha256(body).hexdigest()
    head = "file,url,retrieved_utc,sha256\n"
    good = f"{rid}_a.pdf,https://reg.test/{rid}_a.pdf,2026-01-01T00:00:00Z,{digest}\n"
    receipts.write_text(head + good)
    layout = tmp_path / "layout.json"
    layout.write_text(json.dumps(LAYOUT))
    out = tmp_path / "lines.jsonl"
    source = next(
        s.id for s in cli.load_scope_pack(pack).sources.sources if s.adapter == "accreditation_csv"
    )
    args = [
        "scope-lines", "--scope", str(pack), "--source", source, "--entity-names-db", str(db),
        "--documents", str(docs), "--receipts", str(receipts), "--layout", str(layout),
        "--check-date", "2026-01-01", "--out", str(out),
    ]  # fmt: skip
    ran = CliRunner().invoke(cli.app, args)
    assert ran.exit_code == 0, ran.output
    got = [json.loads(x) for x in out.read_text().splitlines()]
    found = [r for r in got if r["kind"] == "line"]
    assert [(r["entity_id"], r["object"], r["sha256"]) for r in found] == [(1, "Rope", digest)]

    item = {
        "entity_id": 2, "kind": "service", "text": "Pulls", "quote": "Pulls", "accepted": True,
        "url": "https://e2.test", "grounded": True, "retrieved_utc": "2026-01-01",
    }  # fmt: skip
    (tmp_path / "items.jsonl").write_text(json.dumps(item) + "\n")
    tax = {"services": {"Strength testing": [cm.item_id(item)]}, "sectors": {}}
    (tmp_path / "tax.json").write_text(json.dumps(tax))
    (tmp_path / "export.jsonl").write_text(
        "".join(json.dumps({"entity_id": e, "criterion_id": "c"}) + "\n" for e in (1, 2))
    )
    (tmp_path / "rules.json").write_text(json.dumps(RULES))
    base = [
        "capability-map", "--items", str(tmp_path / "items.jsonl"), "--taxonomy",
        str(tmp_path / "tax.json"), "--export", str(tmp_path / "export.jsonl"),
    ]  # fmt: skip
    ran = CliRunner().invoke(
        cli.app,
        [*base, "--out", str(tmp_path / "o"), "--scope-lines", str(out), "--scope-columns",
         str(tmp_path / "rules.json")],
    )  # fmt: skip
    assert ran.exit_code == 0, ran.output
    fill = json.loads((tmp_path / "o" / "fill.json").read_text())
    assert fill["after"]["groups"]["services"]["filled"] == 2
    assert fill["scope_lines"]["cells_added"] == {"services": 1, "scope": 0}
    assert fill["scope_lines"]["scope_group_cells"] == {}  # one accredited provider: no column
    assert fill["after_without_scope_group"]["filled"] == fill["after"]["overall"]["filled"]
    assert "accredited" in (tmp_path / "o" / "capability-map.html").read_text()
    method = Path("pages") / f"{rs.METHOD_ID}.html"
    assert "records no check" in (tmp_path / "o" / method).read_text()

    def with_check(name: str, check: object) -> Any:  # PAGE-715
        (tmp_path / "checked.json").write_text(_links(check))
        return CliRunner().invoke(
            cli.app,
            [*base, "--out", str(tmp_path / name), "--scope-lines", str(out), "--scope-columns",
             str(tmp_path / "checked.json")],
        )  # fmt: skip

    ran = with_check("c", {"judges": 1, "expert": False, "links": 40, "not_supported": 3})
    assert ran.exit_code == 0, ran.output
    assert "Links judged: 40, of which not supported: 3." in (tmp_path / "c" / method).read_text()
    assert (tmp_path / "c" / "fill.json").read_text() == (tmp_path / "o/fill.json").read_text()
    ran = with_check("d", {"judges": "one", "expert": False})
    assert ran.exit_code == 2 and "links_checked" in ran.output
    assert not (tmp_path / "d").exists()
    ran = CliRunner().invoke(cli.app, [*base, "--out", str(tmp_path / "n")])
    assert ran.exit_code == 0, ran.output
    assert rs.LINK_CHECK_LABEL not in (tmp_path / "n" / method).read_text()

    ran = CliRunner().invoke(
        cli.app, [*base, "--out", str(tmp_path / "p"), "--scope-lines", str(out)]
    )
    assert ran.exit_code == 2 and "--scope-columns" in ran.output

    receipts.write_text(head + good.replace(digest, "0" * 64))
    ran = CliRunner().invoke(cli.app, args)
    assert ran.exit_code == 2 and "sha256" in ran.output
