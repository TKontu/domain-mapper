"""M1-LAYOUT-731: where each cell of the map comes from, its colour, and the rebuilt first page."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from core import capability_map as cm
from core import operator_statements as ops
from core import review_site as rs

DAY = "2026-02-03"
REGISTER_URL = "https://register.example/doc.pdf"
PROVIDERS = [
    cm.Provider(1, "Alpha", "1-a", "www.alpha.example"),
    cm.Provider(2, "Beta", "", "beta.example"),
    cm.Provider(3, "Gamma", "", "gamma.example"),
]


def _quoted(*urls: str, **more: object) -> cm.Cell:
    quotes = [{"quote": "we do it", "url": u, "date": DAY} for u in urls]
    return cm.Cell("offers", "title", urls[0], detail={"quotes": quotes, **more})


def _said(eid: int, answer: str = "Y") -> ops.Statement:
    return ops.Statement(
        1, eid, "Legal", answer, "Their desk told us so.", DAY, "note.md", "ab" * 32
    )


def _columns() -> list[cm.Column]:
    own = "https://shop.alpha.example/x"
    listed = cm.accreditation_cell(
        {
            "outcome": "confirmed",
            "check_date": DAY,
            "matches": [{"register": "R", "source_url": REGISTER_URL}],
        },
        "high",
    )
    assert listed is not None
    columns = [
        cm.Column("services", "services:Legal", "Legal", {
            1: _quoted(own), 2: _quoted("https://else.example/x")}),
        cm.Column("services", "services:Film", "Film", {
            1: _quoted(own, "https://else.example/x"), 2: _quoted("https://beta.example/", REGISTER_URL),
            3: _quoted("https://notgamma.example/")}),
        cm.Column("facts", "facts:country", "Country", {
            1: cm.Cell("XA", detail={"rule": "company identifier, confidence high"})}),
        cm.Column("facts", "facts:founded", "founded", {
            1: cm.Cell("1990", detail={"quotes": [], "sha256": "ab"}),
            2: cm.Cell("1991", detail={"quotes": []})}),
        cm.Column("facts", cm.PRICE_KEY, "Price", {
            1: cm.Cell(f"not disclosed (searched {DAY})", state=cm.NOT_DISCLOSED)}),
        cm.Column("accreditation", "accreditation:iso", "iso", {
            1: listed, 2: cm.register_absent_cell({"check_date": DAY})}),
    ]  # fmt: skip
    return columns


def _operator_columns() -> list[cm.Column]:
    columns, _ = ops.apply_statements(
        _columns(), _columns(), [_said(1), _said(3)], {p.entity_id for p in PROVIDERS}
    )
    return columns


def _data(page: str) -> dict[str, Any]:
    found = re.search(r'id="cap-data">(.*?)</script>', page, re.S)
    assert found
    data: dict[str, Any] = json.loads(found[1])
    return data


def _pages(columns: list[cm.Column]) -> dict[str, str]:
    return {
        "overview": rs.render_cards(columns, PROVIDERS),
        "matrix": rs.matrix_page(cm.render_map(columns, PROVIDERS), columns, PROVIDERS),
        "compare": rs.render_compare(columns, PROVIDERS),
    }


@pytest.mark.parametrize(
    ("place", "kind"),
    [
        ((1, 0), "own"),  # a subdomain of the provider's own domain
        ((2, 0), "other"),
        ((1, 1), "other"),  # several sources: the strongest one decides
        ((2, 1), "register"),  # a page on the address of a register of the map
        ((3, 1), "other"),  # only ends like the domain
        ((1, 2), "register"),  # identifier
        ((1, 3), "register"),  # receipt of a business register
        ((2, 3), "value"),  # nothing tells where it is from
        ((1, 4), "not_disclosed"),
        ((1, 5), "register"),
        ((2, 5), "not_listed"),
        ((3, 5), "blank"),
    ],
)
def test_kind_of_every_cell(place: tuple[int, int], kind: str) -> None:
    assert cm.cell_kinds(_columns(), PROVIDERS)[place] == kind


def test_kind_of_other_cells() -> None:
    columns = _operator_columns()
    kinds = cm.cell_kinds(columns, PROVIDERS)
    assert kinds[3, 0] == "operator" and kinds[1, 0] == "own"  # evidence keeps its kind
    denied, _ = ops.apply_statements(_columns(), _columns(), [_said(3, "N")], {3})
    assert cm.cell_kinds(denied, PROVIDERS)[3, 0] == "not_offered"
    tier = cm.Cell(
        "x", detail={"quotes": [{"url": "https://any.example", "tier": "register document R 1"}]}
    )
    page = _quoted("https://p.example/")
    column = cm.Column("services", "services:A", "A", {1: tier, 2: page})
    people = [cm.Provider(1, "A", "", "a.example"), cm.Provider(2, "B")]
    kinds = cm.cell_kinds([column], people)
    assert kinds[1, 0] == "register"
    assert kinds[2, 0] == "value"  # without a known domain no page is called own or another's


def test_page_data_has_the_kind_as_its_only_new_field() -> None:
    columns = _operator_columns()
    kinds = cm.cell_kinds(columns, PROVIDERS)
    for page in _pages(columns).values():
        data = _data(page)
        assert list(data) == ["flag", "cols", "providers", "cells", "order"]
        for key, cell in data["cells"].items():
            eid, n = map(int, key.split(":"))
            source = columns[n].cells[eid]
            assert cell.pop("c") == kinds[eid, n]
            note = cm.operator_note(source)
            assert cell == {
                "s": cm.square_state(source), "v": source.text, "t": source.title,
                "h": source.href, "d": dict(source.detail), **({"n": note} if note else {}),
            }  # fmt: skip


def test_legend_on_three_pages_adds_up_to_all_cells() -> None:
    for columns in (_columns(), _operator_columns()):
        kinds = list(cm.cell_kinds(columns, PROVIDERS).values())
        assert len(kinds) == len(columns) * len(PROVIDERS)
        for name, page in _pages(columns).items():
            found = re.findall(
                r'<button data-kind="state" data-val="(\w+)".*?<span class="n">(\d+)<', page
            )
            assert {k: int(n) for k, n in found if n != "0"} == {
                k: kinds.count(k) for k in set(kinds)
            }, name
            assert sum(int(n) for _k, n in found) == len(kinds)
    one = [cm.Column("services", "services:A", "A", {1: _quoted("https://alpha.example/")})]
    page = rs.render_cards(one, PROVIDERS)
    assert re.findall(r'data-kind="state" data-val="(\w+)"', page) == [
        "own", "register", "not_listed", "not_disclosed", "blank"]  # fmt: skip


def test_overview_is_one_table_with_providers_as_rows() -> None:
    columns = _columns()
    page = rs.render_cards(columns, PROVIDERS)
    assert page.partition("<script>")[0].count("<table") == 1
    head, body = re.findall(r"<thead>(.*?)</thead>\s*<tbody>(.*?)</tbody>", page, re.S)[0]
    groups = re.findall(r'<th scope="colgroup" colspan="(\d+)".*?<button[^>]*>([^<]+)<', head)
    assert groups == [("2", "Services"), ("3", "Company facts"), ("1", "Accreditation")]
    names = re.findall(r'<th scope="col" class="t[^"]*"[^>]* title="([^"]+)"><span>([^<]+)<', head)
    assert names == [(c.label, c.label) for c in columns]
    rows = re.findall(r"<tr .*?</tr>", body, re.S)
    assert [re.findall(r'<th scope="row".*?>([A-Z]\w+)<', r) for r in rows] == [
        ["Alpha"], ["Beta"], ["Gamma"]]  # fmt: skip
    for p, row in zip(PROVIDERS, rows, strict=True):
        assert re.findall(r'data-k="(\d+:\d+)"', row) == [f"{p.entity_id}:{i}" for i in range(6)]
        assert row.count("<button") == row.count("aria-label=") == 6
    assert body.count('tabindex="0"') == 1  # arrow keys lead to the others
    assert 'href="1-a"' in rows[0] and 'data-c="own"' in rows[0]
    for control in ("rs-filter", "rs-group", "rs-sort"):
        assert f'id="{control}"' in page


def test_names_of_the_groups() -> None:
    def names(*made: tuple[str, str]) -> list[str]:
        columns = [cm.Column(g, f"{g}:{n}", str(n), {}, f) for n, (g, f) in enumerate(made)]
        return [label for _n, label, _idxs in rs.topic_groups(columns)]

    assert names(("services", ""), ("sectors", "")) == ["Services", "Sectors served"]
    assert names(("services", "Text"), ("services", ""), ("sectors", "Law"), ("sectors", "")) == [
        "Text", "Other services", "Law (sectors)", "Other sectors"]  # fmt: skip


@pytest.mark.parametrize(
    ("specs", "expected_labels"),
    [
        (
            [("services", ""), ("sectors", "")],
            ["Services", "Sectors served"],
        ),
        (
            [("services", "Text"), ("services", ""), ("sectors", "Law"), ("sectors", "")],
            ["Text", "Other services", "Law (sectors)", "Other sectors"],
        ),
    ],
    ids=["unnamed-only", "mixed-named-and-unnamed"],
)
def test_topic_group_headings_consistent_across_site_data_entity_and_search(
    specs: list[tuple[str, str]], expected_labels: list[str]
) -> None:
    cell = _quoted("https://alpha.example/x")
    columns = [
        cm.Column(g, f"{g}:C{n}", f"C{n}", {1: cell}, family) for n, (g, family) in enumerate(specs)
    ]
    groups = rs.topic_groups(columns)

    # 1. site_data(): row_label, row IDs, and order match topic_groups()
    data = rs.site_data(columns, PROVIDERS)
    cols = data["cols"]
    assert [c["row_label"] for c in cols] == expected_labels
    assert [c["row"] for c in cols] == [rid for rid, _lbl, idxs in groups for _i in idxs]
    assert data["order"] == [i for _rid, _lbl, idxs in groups for i in idxs]
    assert "Other" not in [c["row_label"] for c in cols]
    assert "Other (sectors)" not in [c["row_label"] for c in cols]

    # 2. capabilities_section(): <h3> headings match resolved topic_groups() headings
    section = rs.capabilities_section(columns, 1, domain="alpha.example")
    headings = re.findall(r"<h3>([^<]+)</h3>", section)
    assert headings == expected_labels
    assert "<h3>Other</h3>" not in section
    assert "<h3>Other (sectors)</h3>" not in section

    # 3. _search_text() and rendered data-search use resolved headings
    expected_search = " ".join(
        ["Alpha", *(part for n, label in enumerate(expected_labels) for part in (f"C{n}", label))]
    )
    search = rs._search_text(columns, PROVIDERS[0])
    assert search == expected_search
    assert "Other (sectors)" not in search

    overview = rs.render_cards(columns, PROVIDERS)
    m = re.search(r'data-name="alpha"[^>]*data-search="([^"]+)"', overview)
    assert m is not None
    assert m[1] == expected_search


def test_matrix_has_a_marker_and_the_words_only_in_the_data() -> None:
    columns = _operator_columns()
    for page in (*_pages(columns).values(),):
        before, _, rest = page.partition('id="cap-data">')
        payload = rest.partition("</script>")[0]
        grid = before.partition("<main")[2]
        assert "Their desk" not in grid and "operator statement " + DAY not in grid
        assert "Their desk told us so." in payload and "confirmed by operator statement" in payload
    matrix = _pages(columns)["matrix"].partition('id="cap-data">')[0]
    assert matrix.partition("<table")[2].count('<i class="op"') == 2
    assert re.search(r'data-c="operator">yes<i class="op"', matrix)
    plain = cm.render_map(columns, PROVIDERS)  # it has no drill-down: the words are in the title
    assert "Their desk told us so." in plain and "confirmed by operator statement" in plain
    assert not re.search(r">[^<]*operator statement", plain)
    overview = rs.render_cards(columns, PROVIDERS)
    assert overview.split("<tbody>")[1].split("</tbody>")[0].count('<i class="op"') == 2
    assert "<i class" not in rs.render_cards(_columns(), PROVIDERS)


def test_entity_page_uses_the_same_kinds() -> None:
    page = rs.entity_page("<html><body></body></html>", _columns(), 1, domain="alpha.example")
    assert re.findall(r'class="sq" data-c="(\w+)"', page) == [
        "own", "other", "register", "register", "not_disclosed", "register"]  # fmt: skip


_PAGE_JS = """
const {readFileSync:r}=require('fs');const it={};let all=[];
const el=()=>({dataset:{},style:{},classList:{add(){},remove(){},toggle(){}},setAttribute(){},
 appendChild(){},getBoundingClientRect(){return {left:0,top:0}},focus(){}});
const made=[];
global.window={};global.innerWidth=1000;global.innerHeight=800;global.location={search:''};
global.document={documentElement:el(),body:el(),activeElement:null,
 createElement(){const e=el();made.push(e);return e;},
 getElementById(){return {textContent:r('data.json','utf8')}},
 querySelector(){return null},querySelectorAll(){return []},
 addEventListener(t,f){(it[t]=it[t]||[]).push(f)}};
new Function(r('rs.js','utf8'))();
const out={};
for(const k of JSON.parse(process.argv[2])){
 const t={getAttribute:()=>k,closest:s=>s==='[data-k]'?t:null,getBoundingClientRect:()=>({left:0,top:0})};
 it.mouseover.forEach(f=>f({target:t}));const tip=made[0].innerHTML;window.rsOpen(k);
 out[k]={tip,drawer:made[1].innerHTML};}
console.log(JSON.stringify(out));
"""


def test_tip_and_drawer_name_the_source_and_quote_the_operator(tmp_path: Path) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    data = rs.site_data(_operator_columns(), PROVIDERS)
    for name, text in (("rs.js", rs.OPERATOR_JS), ("run.js", _PAGE_JS), ("data.json", json.dumps(data))):  # fmt: skip
        (tmp_path / name).write_text(text, encoding="utf-8")
    keys = ["1:0", "3:0", "3:5"]
    r = subprocess.run([node, "run.js", json.dumps(keys)], capture_output=True, text=True, cwd=tmp_path)  # fmt: skip
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)
    for part in ("tip", "drawer"):
        assert "own site" in got["1:0"][part]
        assert "Their desk told us so." in got["1:0"][part]
        assert "Their desk told us so." in got["3:0"][part]
        assert rs.KIND_WORDS["blank"] in got["3:5"][part]
    assert "Alpha" in got["1:0"]["tip"] and "Services" in got["1:0"]["drawer"]


_COMPARE_JS = """
const {readFileSync:r}=require('fs');const listeners={};
const el=()=>({dataset:{},style:{},classList:{add(){},remove(){},toggle(){}},setAttribute(){},
 appendChild(){},getBoundingClientRect(){return {left:0,top:0}},focus(){}});
const cmp={innerHTML:''};
const diff={checked:false,addEventListener(t,f){(listeners[t]=listeners[t]||[]).push(f)}};
const picks=JSON.parse(process.argv[2]).map(v=>({value:String(v),addEventListener(){}}));
global.window={};global.innerWidth=1000;global.innerHeight=800;global.location={search:''};
global.document={documentElement:el(),body:el(),activeElement:null,
 createElement(){return el();},
 getElementById(){return {textContent:r('data.json','utf8')}},
 querySelector(s){if(s==='#rs-compare')return cmp;if(s==='#rs-diff')return diff;return null;},
 querySelectorAll(s){return s==='select.pick'?picks:[];},
 addEventListener(){}};
new Function(r('rs.js','utf8'))();
const allHtml=cmp.innerHTML;
diff.checked=true;
(listeners.change||[]).forEach(f=>f());
console.log(JSON.stringify({all:allHtml,diff:cmp.innerHTML}));
"""


@pytest.mark.parametrize("script", [rs.JS, rs.OPERATOR_JS], ids=["public", "operator"])
def test_compare_only_differences_compares_cell_kind(tmp_path: Path, script: str) -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    reg_quote = cm.Cell(
        "offers", "title", REGISTER_URL,
        detail={"quotes": [{"quote": "listed", "url": REGISTER_URL, "tier": "register document R 1"}]},
    )  # fmt: skip
    columns = [
        cm.Column("services", "services:SameOwn", "SameOwn", {
            1: _quoted("https://alpha.example/a"), 2: _quoted("https://beta.example/b")}),
        cm.Column("services", "services:BothBlank", "BothBlank", {}),
        cm.Column("services", "services:OwnVsOther", "OwnVsOther", {
            1: _quoted("https://alpha.example/a"), 2: _quoted("https://else.example/b")}),
        cm.Column("services", "services:OwnVsRegister", "OwnVsRegister", {
            1: _quoted("https://alpha.example/a"), 2: reg_quote}),
        cm.Column("services", "services:OwnVsBlank", "OwnVsBlank", {
            1: _quoted("https://alpha.example/a")}),
    ]  # fmt: skip
    data = rs.site_data(columns, PROVIDERS)
    # Sanity check: OwnVsOther and OwnVsRegister share legacy c.s ('offers') but differ in c.c
    assert data["cells"]["1:2"]["s"] == data["cells"]["2:2"]["s"] == "offers"
    assert (data["cells"]["1:2"]["c"], data["cells"]["2:2"]["c"]) == ("own", "other")
    assert data["cells"]["1:3"]["s"] == data["cells"]["2:3"]["s"] == "offers"
    assert (data["cells"]["1:3"]["c"], data["cells"]["2:3"]["c"]) == ("own", "register")

    for name, text in (("rs.js", script), ("run.js", _COMPARE_JS), ("data.json", json.dumps(data))):
        (tmp_path / name).write_text(text, encoding="utf-8")
    r = subprocess.run([node, "run.js", json.dumps([1, 2])], capture_output=True, text=True, cwd=tmp_path)  # fmt: skip
    assert r.returncode == 0, r.stderr
    got = json.loads(r.stdout)

    all_rows = re.findall(r'<th scope="row">([^<]+)</th>', got["all"])
    diff_rows = re.findall(r'<th scope="row">([^<]+)</th>', got["diff"])
    assert all_rows == ["SameOwn", "BothBlank", "OwnVsOther", "OwnVsRegister", "OwnVsBlank"]
    assert diff_rows == ["OwnVsOther", "OwnVsRegister", "OwnVsBlank"]
    assert 'data-s="' in got["diff"]


def _luminance(colour: str) -> float:
    parts = [int(colour[i : i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def test_text_on_every_tint_has_contrast() -> None:
    share = {k: int(n) for k, n in re.findall(r"--t:color-mix\(in srgb,var\(--k-(\w+)\) (\d+)%", rs.OPERATOR_CSS)}  # fmt: skip
    assert set(share) == {"own", "reg", "absent", "nd", "op", "value"}
    for block in re.findall(r":root(?:\[data-theme=dark\])?\{(.*?)\}", rs.OPERATOR_CSS, re.S):
        tokens = dict(re.findall(r"--([\w-]+):(#[0-9a-f]{6})", block))
        if "panel" not in tokens:
            continue
        for name, n in share.items():
            mixed = "#" + "".join(
                f"{round((int(tokens[f'k-{name}'][i : i + 2], 16) * n + int(tokens['panel'][i : i + 2], 16) * (100 - n)) / 100):02x}"  # noqa: E501
                for i in (1, 3, 5)
            )
            high, low = sorted((_luminance(mixed), _luminance(tokens["ink"])), reverse=True)
            assert (high + 0.05) / (low + 0.05) >= 4.5, name
