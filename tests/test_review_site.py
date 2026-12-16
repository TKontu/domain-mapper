"""STYLE-597: offline tests of the served review-site renderer (synthetic, domain-neutral data)."""

from __future__ import annotations

import json
import re

import pytest

from core import capability_map as cm
from core import review_site as rs

PROVIDERS = [
    cm.Provider(1, "Alpha Translations", "1-ab"),
    cm.Provider(2, "Beta Lingua", "2-ab"),
    cm.Provider(3, "Gamma </script> Words", ""),
]


def _columns() -> list[cm.Column]:
    items = [
        cm.Item("e1-a", 1, "service", "Legal translation", "We translate contracts.", "https://a.example/x",
                "2026-12-01T00:00:00", model="m-1", judge_model="j-1", verdict="accept",
                judge_reason="quote names it"),
        cm.Item("e2-a", 2, "service", "Subtitling", "Subtitles for film.", "https://b.example/y",
                "2026-12-02T00:00:00"),
    ]  # fmt: skip
    services = cm.service_columns(
        {"services": {"Legal": ["e1-a"], "Media": ["e2-a"]}}, items, "services"
    )
    for c in services:
        c.family = "Language services"
    facts = cm.fact_columns(
        [
            {
                "entity_id": 2,
                "run_id": 77,
                "extractor_model": "m-2",
                "rubric_version": "0.1",
                "facts": {
                    "staff": {
                        "value": "12",
                        "basis": "inferred",
                        "evidence": [
                            {
                                "quote": "a team of twelve",
                                "url": "https://b.example/team",
                                "fetched_at": "2026-12-03",
                                "source_tier": "marketing_page",
                            }
                        ],
                    }
                },
            }
        ],  # fmt: skip
        {1: {"confidence": "high", "country": "XA", "source": "https://reg.example/1"}},
    )
    reg = cm.accreditation_columns(
        [
            {
                "entity_id": 1,
                "criterion_id": "iso_x",
                "run_id": 9,
                "register": {
                    "outcome": "confirmed",
                    "check_date": "2026-12-08",
                    "register_sha256": "abc",
                    "matches": [
                        {"register": "REG", "scope": "scope s", "source_url": "https://r/1"}
                    ],
                },
            }
        ],
        {},
    )
    return [*services, *facts, *reg]


def _data(page: str) -> dict[str, object]:
    m = re.search(r'<script type="application/json" id="cap-data">(.*?)</script>', page, re.S)
    assert m is not None
    return json.loads(m.group(1))


def test_overview_shell_legend_and_groups() -> None:
    cols = _columns()
    page = rs.render_cards(cols, PROVIDERS)
    for _pid, label in rs.TABS:  # top bar: every tab, search, theme toggle
        assert f">{label}</a>" in page
    assert 'class="tab on" href="capability-map"' in page
    assert 'id="rs-q"' in page and "rsTheme()" in page
    assert page.count('<tr class="prov"') == 3 and '<a href="1-ab">Alpha' in page
    # one box per column in a fixed order
    first = page.split('<tr class="prov"')[1]
    assert first.count('class="sq"') == len(cols)
    assert re.findall(r'data-k="(\d+):(\d+)"', first)[0][1] == "0"
    # legend counts sum to providers x columns
    counts = [int(n) for n in re.findall(r'data-kind="state".*?<span class="n">(\d+)</span>', page)]
    assert sum(counts) == len(cols) * len(PROVIDERS)
    assert re.findall(r'data-kind="topic" data-val="(\w+)"', page) == ["r0", "r1", "r2"]
    # what the rows can be grouped by
    assert re.findall(r'data-by-country="([^"]*)"', page) == ["XA", "not stated", "not stated"]
    assert 'id="rs-filter"' in page and 'value="filled"' in page


def test_drilldown_data_carries_evidence() -> None:
    cols = _columns()
    data = _data(rs.render_cards(cols, PROVIDERS))
    cells = data["cells"]
    assert isinstance(cells, dict)
    legal = cells["1:0"]["d"]
    assert legal["quotes"][0] == {
        "quote": "We translate contracts.",
        "url": "https://a.example/x",
        "date": "2026-12-01T00:00:00",
    }
    assert (
        legal["model"] == "m-1" and legal["judge_model"] == "j-1" and legal["verdict"] == "accept"
    )
    staff = next(v for k, v in cells.items() if v["v"] == "12")
    assert staff["s"] == "inferred"
    assert staff["d"]["quotes"][0]["tier"] == "marketing_page" and staff["d"]["run_id"] == 77
    listed = next(v for v in cells.values() if v["s"] == "offers" and "matches" in v["d"])
    assert listed["d"]["criterion"] == "iso_x" and listed["d"]["check_date"] == "2026-12-08"
    assert data["flag"] == "/api/flag"


def test_json_cannot_close_script_and_no_external_resources() -> None:
    page = rs.render_cards(_columns(), PROVIDERS)
    payload = page.split('id="cap-data">', 1)[1].split("</script>", 1)[0]
    assert "</" not in payload and "Gamma" in payload
    assert not re.search(r"<(script|link|img)[^>]+(src|href)=[\"']https?:", page)
    assert "@import" not in page


def test_matrix_cells_clickable_and_wrapped() -> None:
    cols = _columns()
    page = rs.matrix_page(cm.render_map(cols, PROVIDERS, title="Matrix"), cols, PROVIDERS)
    assert 'class="tab on" href="capability-matrix"' in page
    keys = re.findall(r'<td class="[^"]*\bk\b[^"]*"[^>]*data-k="(\d+:\d+)"', page)
    assert sorted(set(keys)) == sorted(f"{p.entity_id}:{i}" for p in PROVIDERS for i in range(5))
    assert 'id="cap-data"' in page and 'data-search="Alpha Translations"' in page


def test_wrap_is_idempotent_and_keeps_content() -> None:
    legacy = "<html><head><title>x</title></head><body><form class='flag'>f</form></body></html>"
    once = rs.wrap(legacy, "mosaic")
    twice = rs.wrap(once, "mosaic")
    assert once == twice
    assert "<form class='flag'>f</form>" in once
    assert once.count('class="site-bar"') == 1 and 'class="tab on" href="mosaic"' in once


def test_entity_page_lists_evidence_and_not_stated() -> None:
    cols = _columns()
    page = rs.entity_page("<html><head></head><body><h1>A</h1></body></html>", cols, 1)
    assert "Capability map evidence" in page and "We translate contracts." in page
    assert "Not stated: Media" in page and "https://a.example/x" in page
    again = rs.entity_page(page, cols, 1)
    assert again.count("Capability map evidence") == 1


def test_compare_and_method_pages() -> None:
    cols = _columns()
    cmp_page = rs.render_compare(cols, PROVIDERS)
    assert cmp_page.count('<select class="pick">') == 4 and 'id="rs-compare"' in cmp_page
    method = rs.render_method(cols, PROVIDERS, {"rule": "r1", "model": "m-x"})
    assert "r1" in method and "m-x" in method and "LLM-built" in method


def test_square_state_mapping() -> None:
    assert rs.square_state(None) == "not_stated"
    assert rs.square_state(cm.Cell("x")) == "offers"
    assert rs.square_state(cm.Cell("x", state="listed")) == "offers"
    assert rs.square_state(cm.Cell("x", state="not_listed")) == "not_stated"
    assert rs.square_state(cm.Cell("x", state="inferred")) == "inferred"


# --- STYLE-599: review follow-ups -------------------------------------------------------------

HOSTILE = 'Evil <script>alert(1)</script> "q" \'s'


def _hostile_columns() -> list[cm.Column]:
    items = [
        cm.Item("e1-h", 1, "service", HOSTILE, f"quote {HOSTILE}", "javascript:alert(1)",
                "2026-12-01T00:00:00"),
        cm.Item("e2-h", 2, "service", "Plain", "plain quote", "https://ok.example/p",
                "2026-12-02T00:00:00"),
    ]  # fmt: skip
    return cm.service_columns({"services": {"H": ["e1-h"], "P": ["e2-h"]}}, items, "services")


HOSTILE_PROVIDERS = [
    cm.Provider(1, HOSTILE, "1-ab"),
    cm.Provider(2, "javascript:alert(2)", "2-ab"),
]


def test_safe_url_allows_only_http_and_https() -> None:
    assert cm.safe_url("https://a.example/x") == "https://a.example/x"
    assert cm.safe_url("HTTP://a.example") == "HTTP://a.example"
    for bad in ("javascript:alert(1)", " javascript:x", "data:text/html,x", "/rel", "", None):
        assert cm.safe_url(bad) == ""


def test_non_http_urls_render_as_plain_text() -> None:
    cols = _hostile_columns()
    entity = rs.entity_page("<html><head></head><body></body></html>", cols, 1)
    matrix = rs.matrix_page(cm.render_map(cols, HOSTILE_PROVIDERS), cols, HOSTILE_PROVIDERS)
    for page in (entity, matrix):
        assert 'href="javascript' not in page.lower()
    assert "javascript:alert(1)" in entity  # still shown, as text
    ok = rs.entity_page("<html><head></head><body></body></html>", cols, 2)
    assert 'href="https://ok.example/p"' in ok


def test_matrix_cells_carry_state() -> None:
    cols = _columns()
    page = rs.matrix_page(cm.render_map(cols, PROVIDERS, title="Matrix"), cols, PROVIDERS)
    table = page.split('<table class="mx">', 1)[1].split("</table>", 1)[0]
    tds = re.findall(r'<td class="[^"]*\bk\b[^"]*"[^>]*>', table)
    assert tds and all(re.search(r'data-s="(%s)"' % "offers|inferred|not_stated", td) for td in tds)
    assert any('data-s="offers"' in td for td in tds)


def test_hostile_data_escaped_in_every_page() -> None:
    cols = _hostile_columns()
    ps = HOSTILE_PROVIDERS
    pages = [
        rs.render_cards(cols, ps),
        rs.matrix_page(cm.render_map(cols, ps), cols, ps),
        rs.render_compare(cols, ps),
        rs.render_method(cols, ps, {"rule": HOSTILE}),
        rs.entity_page("<html><head></head><body></body></html>", cols, 1),
    ]
    for full in pages:
        head, _, rest = full.partition('id="cap-data">')
        payload, _, tail = rest.partition("</script>")
        assert "</" not in payload  # JSON data block cannot close its script element
        assert '"h":"javascript' not in payload  # drill-down link target is scheme-filtered
        page = head + tail
        assert "<script>alert" not in page
        assert 'href="javascript' not in page.lower()
        assert not re.search(r'"q" \'s', page)  # raw quotes never reach markup


def test_matrix_search_and_select_filter_compose() -> None:
    # search pass defers to the matrix select filter, which also applies the search term
    assert "window.capFilter" in rs.JS
    assert "rs-q" in cm._JS and "data-search" in cm._JS


def test_served_js_parses_with_node(tmp_path):
    import shutil
    import subprocess

    import pytest

    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    for name, src in (("rs.js", rs.JS), ("cm.js", cm._JS)):
        f = tmp_path / name
        f.write_text(src, encoding="utf-8")
        r = subprocess.run([node, "--check", str(f)], capture_output=True, text=True)
        assert r.returncode == 0, f"{name}: {r.stderr}"


def test_entity_page_fact_line_shows_register_receipt() -> None:
    """CAPMAP-613: an entity-page fact line carries the fact receipt, not only its run id."""
    fact = {
        "value": "FI",
        "receipt": {
            "run_id": 7,
            "stage": "register",
            "register_source": "https://avoindata.prh.fi/x",
            "register_fetched_utc": "2026-12-01T00:00:00Z",
            "register_sha256": "ab" * 32,
        },
    }
    cell = cm._fact_value(fact)
    assert cell is not None
    cols = [cm.Column("facts", "country", "Country", {1: cell})]
    html_out = rs.capabilities_section(cols, 1)
    assert '<a href="https://avoindata.prh.fi/x">' in html_out
    assert "sha256: " + "ab" * 32 in html_out
    assert "run_id: 7" in html_out and "stage: register" in html_out


# --- MAP-702: how many statements a service or sector cell rests on -----------------------------


def _counted(quotes: list[str], group: str = "services") -> cm.Cell:
    """The one cell built from items with these quotes, each on its own address."""
    items = [
        cm.Item(f"e1-{n}", 1, "service", f"Text {n}", q, f"https://a.example/{n}", "2026-12-01")
        for n, q in enumerate(quotes)
    ]
    cols = cm.service_columns({group: {"L": [i.id for i in items]}}, items, group)
    return cols[0].cells[1]


def _listed(cell: cm.Cell) -> list[str]:
    quotes = cell.detail["quotes"]
    assert isinstance(quotes, list)
    return [q["quote"] for q in quotes]


def _rows(n: int) -> list[str]:
    return [f"Quote number {k}." for k in range(n)]


def test_statement_count_singular_plural_and_both_groups() -> None:
    for group in cm.COUNT_GROUPS:
        one, three = _counted(_rows(1), group), _counted(_rows(3), group)
        assert one.detail["statements"] == "1 statement"
        assert three.detail["statements"] == "3 statements"
        assert one.title == "1 statement · Text 0 — “Quote number 0.”"
        assert three.title.startswith("3 statements · Text 0 — ")
        assert one.text == three.text == ("offers" if group == "services" else "serves")


def test_repeated_quote_counts_and_shows_once() -> None:
    cell = _counted(["We test oil.", "  we TEST\n oil. ", "We test steel."])
    assert cell.detail["statements"] == "2 statements"
    assert _listed(cell) == ["We test oil.", "We test steel."]


def test_quote_contained_in_another_counts_once_and_the_longer_is_shown() -> None:
    longer = "Our laboratory offers Oil analysis for ships."
    cell = _counted(["Oil analysis", "We test steel.", longer])
    assert cell.detail["statements"] == "2 statements"
    assert _listed(cell) == [longer, "We test steel."]  # in the place of the shorter one
    # the cell itself still names its first item
    assert "Text 0 — “Oil analysis”" in cell.title and cell.href == "https://a.example/0"
    # whole words only
    assert _counted(["oil", "We test soil."]).detail["statements"] == "2 statements"
    # one quote in two longer ones: the two longer ones are the statements
    assert _listed(_counted(["oil", "oil A", "oil B"])) == ["oil A", "oil B"]
    assert _listed(_counted(["oil", "test oil", "we test oil"])) == ["we test oil"]
    assert _counted(["", "We test oil."]).detail["statements"] == "1 statement"


def test_count_is_full_when_the_list_is_capped() -> None:
    at, over = _counted(_rows(cm.MAX_QUOTES)), _counted([*_rows(8), "quote number 0."])
    assert at.detail["shown"] == "5 statements" and len(_listed(at)) == 5
    assert over.detail["statements"] == "8 statements"
    assert over.detail["shown"] == "showing 5 of 8 statements" and len(_listed(over)) == 5


def test_statement_count_on_entity_matrix_and_method_pages() -> None:
    cell = _counted([f"{HOSTILE} {q}" for q in _rows(8)])
    cols = [cm.Column("services", "services:L", "L", {1: cell}), *_columns()[2:]]
    section = rs.capabilities_section(cols, 1)
    assert "</span> offers · showing 5 of 8 statements<blockquote>" in section
    assert section.count("statements") == 1  # facts and accreditation carry no count
    plain = cm.render_map(cols, PROVIDERS)
    matrix = rs.matrix_page(plain, cols, PROVIDERS)
    for page, mark, n in ((plain, "<table>", 1), (matrix, '<table class="mx">', 0)):
        table = page.split(mark, 1)[1].split("</table>", 1)[0]
        assert table.count(" statements · ") == n and "<script>" not in table  # else in its tip
        assert ">offers</a></td>" in table  # the visible text is unchanged
    method = rs.render_method(cols, PROVIDERS, {"rule": "r1"})
    assert method.count(rs._e(rs.STATEMENTS_NOTE)) == 1


def _owner(held: list[int], unchecked: int = 0) -> dict[str, object]:
    """A ``pdf_owner`` report: accepted statements per held-back document, items not checked."""
    return {
        "entities": {"1": {"items_not_checked": unchecked}, "2": {"items_not_checked": 0}},
        "held": [
            {"entity_id": 1, "url": f"https://a.example/{n}.pdf", "items": 9, "items_accepted": k}
            for n, k in enumerate(held)
        ],
    }


@pytest.mark.parametrize(
    ("owner", "result"),
    [
        (_owner([]), "No document was held back for this map."),
        (
            _owner([1]),
            "For this map 1 document with 1 accepted statement (repeated quotes included)"
            " was held back.",
        ),
        (
            _owner([2, 1]),
            "For this map 2 documents with 3 accepted statements (repeated quotes included)"
            " were held back.",
        ),
        (
            _owner([], 1),
            "No document was held back for this map. 1 statement could not be checked and was"
            " kept.",
        ),
        (
            _owner([1], 4),
            "For this map 1 document with 1 accepted statement (repeated quotes included)"
            " was held back. 4 statements could not be checked and were kept.",
        ),
    ],
)
def test_method_page_tells_the_document_rule(owner: dict[str, object], result: str) -> None:
    method = rs.render_method(_columns(), PROVIDERS, {"rule": "r1", "pdf_owner": owner})
    assert f"<p>{rs._e(rs.DOCUMENTS_NOTE)} {result}</p>" in method
    assert "a.example" not in method and not any(p.name in method for p in PROVIDERS)


@pytest.mark.parametrize(
    "report",
    [
        {},
        {"pdf_owner": None},
        {"pdf_owner": {"not_run": "no table", "held": [], "entities": _owner([], 7)["entities"]}},
    ],
)
def test_method_page_is_silent_when_the_document_rule_did_not_run(
    report: dict[str, object],
) -> None:
    method = rs.render_method(_columns(), PROVIDERS, {"rule": "r1", **report})
    assert "held back" not in method and "could not be checked" not in method


def _run(model: str = "j/m-1", version: str = "v1", passes: object = 2) -> dict[str, object]:
    """A judge record of one run, with fields that the page must not show."""
    return {
        "model": model,
        "prompt_version": version,
        "passes": passes,
        "seed": 987654,
        "dropped_labels": ["Dropped label"],
        "inputs": {"items": "d1gest", "taxonomies": ["d1gest"]},
        "unjudged_pairs": [["sectors", "Unjudged label", "e1-a"]],
    }


def _two_parts(services: object, sectors: object) -> dict[str, object]:
    """The record that ``capability-judge --rejudge-sectors`` writes."""
    wrapped = {"prompt_versions": ["v1"], "taxonomy": "d1gest", "record": services}
    return {"services": wrapped, "sectors": sectors}


def _judged_page(record: object) -> str:
    report = {"rule": "r1", "model": "l-x", "prompt_version": "v7", "judge": record}
    return rs.render_method(_columns(), PROVIDERS, report)


def _judge_lines(page: str) -> dict[str, str]:
    found = re.findall(r"<li>(Service|Sector) labels checked by: (.*?)</li>", page)
    assert len(found) == len(dict(found))
    return dict(found)


ONE = "j/m-1, judging prompt v1, 2 passes"
TWO = "j/m-2, judging prompt v2, 1 pass"


@pytest.mark.parametrize(
    ("record", "services", "sectors"),
    [
        (_run(), ONE, ONE),
        ({"merged": [_run(), _run()]}, ONE, ONE),
        ({"merged": [_run(), _run("j/m-2", "v2", 1)]}, f"{ONE}; {TWO}", f"{ONE}; {TWO}"),
        (_two_parts(_run(), _run("j/m-2", "v2", 1)), ONE, TWO),
        (_two_parts({"merged": [_run(), _run()]}, _run("j/m-2", "v2", 1)), ONE, TWO),
        (
            {"merged": [_two_parts(_run(), _run("j/m-2", "v2", 1)), _run()]},
            ONE,
            f"{TWO}; {ONE}",
        ),
    ],
)
def test_method_page_tells_who_checked_services_and_sectors(
    record: object, services: str, sectors: str
) -> None:
    page = _judged_page(record)
    assert _judge_lines(page) == {"Service": services, "Sector": sectors}
    assert "<li>Labels given by: l-x, labelling prompt v7</li>" in page
    assert "prompt_version" not in page  # it would not say which prompt
    assert rs._e(rs.JUDGE_NOTE) in page and rs.JUDGE_UNREADABLE not in page
    for private in ("987654", "d1gest", "Dropped label", "Unjudged label"):
        assert private not in page


def test_method_page_without_a_judge_record_is_unchanged() -> None:
    report = {"rule": "r1", "model": "l-x", "prompt_version": "v7", "families_prompt_version": "f"}
    page = rs.render_method(_columns(), PROVIDERS, report)
    assert (
        "<h2>Models and versions</h2><ul><li>model: l-x</li><li>prompt_version: v7</li>"
        "<li>families_prompt_version: f</li></ul><h2>What each conclusion rests on</h2>"
    ) in page
    assert "checked by" not in page
    assert rs.render_method(_columns(), PROVIDERS, {**report, "judge": None}) == page


def _nested(depth: int) -> object:
    record: object = _run()
    for _ in range(depth):
        record = {"merged": [record]}
    return record


@pytest.mark.parametrize(
    "record",
    [
        {},
        [],
        "v1",
        1,
        {"merged": []},
        {"merged": {"a": _run()}},
        {"merged": [_run(), {}]},
        {"merged": [_run(), None]},
        {"services": None, "sectors": None},
        {"services": {"prompt_versions": ["v1"]}, "sectors": []},
        {**_run(), "model": None},
        {**_run(), "model": " "},
        {**_run(), "prompt_version": ["v1"]},
        _run(passes=0),
        _run(passes=True),
        _run(passes="2"),
        _nested(5000),
    ],
)
def test_method_page_does_not_show_a_malformed_record_as_judged(record: object) -> None:
    page = _judged_page(record)
    assert _judge_lines(page) == {"Service": rs.JUDGE_UNREADABLE, "Sector": rs.JUDGE_UNREADABLE}
    assert rs._e(rs.JUDGE_NOTE) not in page and "judging prompt" not in page


def test_method_page_keeps_the_readable_part_of_a_judge_record() -> None:
    page = _judged_page(_two_parts(_run(), {"model": "j/m-2"}))
    assert _judge_lines(page) == {"Service": ONE, "Sector": rs.JUDGE_UNREADABLE}


def test_method_page_escapes_the_judge_record() -> None:
    page = _judged_page(_two_parts(_run(HOSTILE, HOSTILE), _run(HOSTILE, HOSTILE)))
    assert rs._e(HOSTILE) in page and HOSTILE not in page


def test_method_page_gives_the_number_of_quotes_listed(monkeypatch: pytest.MonkeyPatch) -> None:
    method = rs.render_method(_columns(), PROVIDERS, {"rule": "r1"})
    assert "in full" not in method and f"at most {cm.MAX_QUOTES} quotes" in method
    monkeypatch.setattr(rs, "MAX_QUOTES", 3)
    assert "at most 3 quotes" in rs.render_method(_columns(), PROVIDERS, {"rule": "r1"})


def test_fact_cells_list_at_most_the_same_number_of_quotes() -> None:
    """The method page gives one number for services, sectors and facts."""
    evidence = [{"quote": f"quote {n}", "url": "https://a.example/"} for n in range(8)]
    rows = [{"entity_id": 1, "facts": {"size": {"value": "12", "evidence": evidence}}}]
    cols = cm.fact_columns(rows, {})
    assert rs.capabilities_section(cols, 1).count("<blockquote>") == cm.MAX_QUOTES


def test_facts_and_accreditation_carry_no_count() -> None:
    for c in _columns()[2:]:
        for cell in c.cells.values():
            assert not {"statements", "shown"} & set(cell.detail)
            assert "statement" not in cell.title


_DOM_STUB = """
const fs=require('fs'),[,,js,data,keys]=process.argv,on={},made=[];
const node=()=>({style:{},dataset:{},classList:{add(){},remove(){},toggle(){}},setAttribute(){}});
global.window=global;global.innerWidth=1000;global.location={search:''};
global.localStorage={getItem(){return null;},setItem(){}};
global.document={documentElement:node(),body:{appendChild(){},classList:node().classList},
 createElement(){const n=node();made.push(n);return n;},
 getElementById(){return {textContent:fs.readFileSync(data,'utf8')};},
 querySelector(){return null;},querySelectorAll(){return [];},
 addEventListener(t,f){(on[t]=on[t]||[]).push(f);}};
new Function(fs.readFileSync(js,'utf8'))();
const out={};
for(const k of JSON.parse(keys)){
 window.rsOpen(k);const cell={getAttribute(){return k;}};
 on.mouseover.forEach(f=>f({target:{closest(){return cell;}}}));
 out[k]={tip:made[0].innerHTML,drawer:made[1].innerHTML};}
console.log(JSON.stringify(out));
"""


def test_drawer_and_tooltip_show_the_count(tmp_path):
    import shutil
    import subprocess

    import pytest

    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    cols = [
        cm.Column("services", "services:A", "A", {2: _counted(_rows(8))}),
        cm.Column("sectors", "sectors:B", "B", {2: _counted(_rows(1), "sectors")}),
        *_columns()[2:],
    ]
    staff = next(i for i, c in enumerate(cols) if c.label == "staff")
    for name, text in (
        ("rs.js", rs.JS),
        ("stub.js", _DOM_STUB),
        ("data.json", json.dumps(rs.site_data(cols, PROVIDERS))),
    ):
        (tmp_path / name).write_text(text, encoding="utf-8")
    keys = ["2:0", "2:1", f"2:{staff}"]
    r = subprocess.run(
        [node, "stub.js", "rs.js", "data.json", json.dumps(keys)],
        capture_output=True, text=True, cwd=tmp_path,
    )  # fmt: skip
    assert r.returncode == 0, r.stderr
    many, one, fact = (json.loads(r.stdout)[k] for k in keys)
    assert "<h3>Quotes: showing 5 of 8 statements</h3>" in many["drawer"]
    assert many["drawer"].count("<blockquote>") == 5
    assert "offers · 8 statements<q>" in many["tip"]
    assert "<h3>Quotes: 1 statement</h3>" in one["drawer"]
    assert "serves · 1 statement<q>" in one["tip"]
    assert "<h3>Quotes (1)</h3>" in fact["drawer"] and "12 · inferred<q>" in fact["tip"]
    assert "statement" not in fact["drawer"] + fact["tip"]


# --- COLUMNS-732A1: unclear, parent_group, custom groups, row_filter_key, off_map, banner -----


def test_unclear_state_in_review_site() -> None:
    assert rs.KIND_WORDS[cm.UNCLEAR] == "Mentioned, unclear"
    assert cm.UNCLEAR not in rs._ALWAYS
    assert cm.UNCLEAR not in rs._FILLED
    assert cm.UNCLEAR in rs._KIND_MEANING
    assert "[data-c=unclear]" in rs.CSS or '[data-c="unclear"]' in rs.CSS

    # Legacy map without unclear cells does not show unclear in legend
    legacy_page = rs.render_cards(_columns(), PROVIDERS)
    assert 'data-val="unclear"' not in legacy_page

    # Map with unclear cell shows it in legend, square, entity page, and does not count as filled
    cols = [
        cm.Column(
            "services",
            "services:a",
            "Topic A",
            {
                1: cm.Cell("offers", state="value"),
                2: cm.Cell("mentioned", state=cm.UNCLEAR, title="Vague mention"),
            },
        )
    ]
    page = rs.render_cards(cols, PROVIDERS[:2])
    assert 'data-val="unclear"' in page
    assert "Mentioned, unclear" in page
    assert 'data-c="unclear"' in page
    # Provider 1 has 1 filled, Provider 2 has 0 filled (unclear is not in _FILLED)
    p2_row = next(r for r in page.split('<tr class="prov"')[1:] if 'data-name="beta lingua"' in r)
    assert 'data-filled="0"' in p2_row

    sec = rs.capabilities_section(cols, 2)
    assert 'data-c="unclear"' in sec


def test_parent_group_mark_in_review_site() -> None:
    # Legacy map has no parent-group legend key or pg flag
    legacy_cols = _columns()
    legacy_page = rs.render_cards(legacy_cols, PROVIDERS)
    legacy_body = legacy_page.split("<script")[0]
    assert 'class="pg"' not in legacy_body
    assert "evidence from a parent group" not in legacy_body.lower()
    assert all("pg" not in cell for cell in _data(legacy_page)["cells"].values())  # type: ignore[union-attr]

    cols = [
        cm.Column(
            "services",
            "services:a",
            "Topic A",
            {
                1: cm.Cell("offers", detail={cm.PARENT_GROUP_DETAIL: True}),
                2: cm.Cell("offers"),
            },
        )
    ]
    page = rs.render_cards(cols, PROVIDERS[:2])
    assert '<i class="pg"></i>' in page
    assert "evidence from a parent group" in page.lower()
    data = _data(page)
    assert data["cells"]["1:0"]["pg"] is True  # type: ignore[index]
    assert "pg" not in data["cells"]["2:0"]  # type: ignore[index]

    sec1 = rs.capabilities_section(cols, 1)
    assert "Evidence from a parent group" in sec1
    sec2 = rs.capabilities_section(cols, 2)
    assert "Evidence from a parent group" not in sec2


def test_custom_topic_groups_in_review_site() -> None:
    cols = [
        cm.Column("rubric_b", "rubric_b:1", "Col B", {1: cm.Cell("yes")}, family="Group B"),
        cm.Column("services", "services:1", "Svc 1", {1: cm.Cell("offers")}, family="Core"),
        cm.Column("rubric_a", "rubric_a:1", "Col A", {2: cm.Cell("yes")}),
    ]
    assert rs.row_label(cols[0]) == "Group B"
    assert rs.row_label(cols[2]) == "rubric_a"

    ordered = rs.ordered_rows(cols)
    # GROUPS ("services") first, then extra groups in first-appearance order ("Group B", "rubric_a")
    assert [label for label, _idxs in ordered] == ["Core", "Group B", "rubric_a"]
    assert [idxs for _label, idxs in ordered] == [[1], [0], [2]]

    page = rs.render_cards(cols, PROVIDERS[:2])
    assert "Group B" in page and "rubric_a" in page
    method = rs.render_method(cols, PROVIDERS[:2], {"rule": "r1"})
    assert "Group B" in method and "rubric_a" in method


def test_row_filter_key_in_cards_and_matrix() -> None:
    cols = [
        cm.Column(
            "services",
            "services:gate",
            "Key <Topic>",
            {
                1: cm.Cell("offers", state="value"),
                2: cm.Cell("mentioned", state=cm.UNCLEAR),
                3: cm.Cell("yes", state=cm.OPERATOR),
            },
        )
    ]
    # Without row_filter_key: no topic filter control or data-gate
    plain_cards = rs.render_cards(cols, PROVIDERS)
    assert 'id="rs-topic-filter"' not in plain_cards and "data-gate=" not in plain_cards

    # With row_filter_key on render_cards
    cards = rs.render_cards(cols, PROVIDERS, row_filter_key="services:gate")
    assert 'id="rs-topic-filter"' in cards
    assert "All providers" in cards
    assert "Only: Key &lt;Topic&gt;" in cards
    assert "<Topic>" not in cards.split("<script")[0]
    # Check data-gate values per provider
    by_name = {}
    for chunk in cards.split('<tr class="prov"')[1:]:
        name = re.search(r'data-name="([^"]+)"', chunk)
        gate = re.search(r'data-gate="([01])"', chunk)
        assert name and gate
        by_name[name.group(1)] = gate.group(1)
    assert by_name == {
        "alpha translations": "1",
        "beta lingua": "0",
        "gamma &lt;/script&gt; words": "1",
    }

    # With row_filter_key on matrix_page (from render_map without row_filter_key)
    raw_map = cm.render_map(cols, PROVIDERS)
    mx = rs.matrix_page(raw_map, cols, PROVIDERS, row_filter_key="services:gate")
    assert mx.count('id="rs-topic-filter"') == 1
    assert "Only: Key &lt;Topic&gt;" in mx
    assert re.findall(r'data-gate="([01])"', mx) == ["1", "0", "1"]

    # When render_map already had row_filter_key, matrix_page does not duplicate it
    raw_map_gated = cm.render_map(cols, PROVIDERS, row_filter_key="services:gate")
    mx2 = rs.matrix_page(raw_map_gated, cols, PROVIDERS, row_filter_key="services:gate")
    assert mx2.count('id="rs-topic-filter"') == 1
    assert re.findall(r'data-gate="([01])"', mx2) == ["1", "0", "1"]


def test_off_map_section_and_entity_page_idempotency() -> None:
    assert rs.OFF_MAP_MARKER == "<!-- off-map-evidence -->"
    main_cols = _columns()
    extra_cols = [
        cm.Column(
            "extra",
            "extra:notes",
            "Extra Note",
            {1: cm.Cell("detail text", detail={cm.PARENT_GROUP_DETAIL: True})},
            family="Supplementary",
        )
    ]
    sec = rs.off_map_section(extra_cols, 1)
    assert sec.startswith(rs.OFF_MAP_MARKER) and sec.endswith(rs.OFF_MAP_MARKER)
    assert "Additional details (not on overview map)" in sec
    assert "Extra Note" in sec and "Evidence from a parent group" in sec

    custom_sec = rs.off_map_section(extra_cols, 1, heading="More <Details>")
    assert "More &lt;Details&gt;" in custom_sec and "<Details>" not in custom_sec

    base_html = cm.minimal_entity_page("Alpha", [], 1)
    once = rs.entity_page(base_html, main_cols, 1, off_map_columns=extra_cols)
    assert once.count(rs.OFF_MAP_MARKER) == 2
    assert once.count(rs.CAPS_MARKER) == 2
    assert "Additional details (not on overview map)" in once

    # Idempotent on re-run
    twice = rs.entity_page(once, main_cols, 1, off_map_columns=extra_cols)
    assert twice.count(rs.OFF_MAP_MARKER) == 2
    assert twice.count(rs.CAPS_MARKER) == 2
    assert twice.count("Additional details (not on overview map)") == 1

    # Without off_map_columns, no off-map marker is inserted
    plain = rs.entity_page(base_html, main_cols, 1)
    assert rs.OFF_MAP_MARKER not in plain


def test_notice_banner_across_pages_and_escaping() -> None:
    cols = _columns()
    hostile = 'Preview <script>alert("x")</script> notice'
    escaped = rs._e(hostile)

    cards = rs.render_cards(cols, PROVIDERS, banner=hostile)
    assert escaped in cards and "<script>alert" not in cards
    assert 'class="banner"' in cards

    mx = rs.matrix_page(cm.render_map(cols, PROVIDERS), cols, PROVIDERS, banner=hostile)
    assert escaped in mx and "<script>alert" not in mx

    cmp_page = rs.render_compare(cols, PROVIDERS, banner=hostile)
    assert escaped in cmp_page and "<script>alert" not in cmp_page

    base_html = cm.minimal_entity_page("Alpha", [], 1)
    ent = rs.entity_page(base_html, cols, 1, banner=hostile)
    assert ent.count('class="banner"') == 1
    assert escaped in ent and "<script>alert" not in ent
    # Idempotent on re-run
    ent2 = rs.entity_page(ent, cols, 1, banner=hostile)
    assert ent2.count('class="banner"') == 1

    # Empty banner omits notice bar
    assert 'class="banner"' not in rs.render_cards(cols, PROVIDERS)
    assert 'class="banner"' not in rs.render_compare(cols, PROVIDERS)
    assert 'class="banner"' not in rs.entity_page(base_html, cols, 1)


def test_js_drawer_unclear_parent_group_and_topic_filter(tmp_path) -> None:
    import shutil
    import subprocess

    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    cols = [
        cm.Column(
            "services",
            "services:a",
            "Topic A",
            {
                1: cm.Cell("mentioned", state=cm.UNCLEAR, detail={cm.PARENT_GROUP_DETAIL: True}),
                2: cm.Cell("offers", state="value"),
            },
        )
    ]
    for name, text in (
        ("rs.js", rs.JS),
        ("stub.js", _DOM_STUB),
        ("data.json", json.dumps(rs.site_data(cols, PROVIDERS[:2]))),
    ):
        (tmp_path / name).write_text(text, encoding="utf-8")
    r = subprocess.run(
        [node, "stub.js", "rs.js", "data.json", json.dumps(["1:0", "2:0"])],
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert r.returncode == 0, r.stderr
    res = json.loads(r.stdout)
    assert "Mentioned, unclear" in res["1:0"]["drawer"]
    assert "Evidence from a parent group" in res["1:0"]["drawer"]
    assert "Evidence from a parent group" not in res["2:0"]["drawer"]

    # Also verify #rs-topic-filter wiring in JS
    filter_stub = """
const fs=require('fs'),[,,js]=process.argv;
const listeners={};
const tf={value:'1',addEventListener(t,f){listeners['tf:'+t]=f;}};
const rows=[
  {style:{},getAttribute(a){return a==='data-search'?'alpha':a==='data-gate'?'1':'';}},
  {style:{},getAttribute(a){return a==='data-search'?'beta':a==='data-gate'?'0':'';}},
];
const node=()=>({style:{},dataset:{},classList:{add(){},remove(){},toggle(){}},setAttribute(){}});
global.window=global;global.innerWidth=1000;global.location={search:''};
global.localStorage={getItem(){return null;},setItem(){}};
global.document={documentElement:node(),body:{appendChild(){},classList:node().classList},
 createElement(){return node();},getElementById(){return null;},
 querySelector(s){return s==='#rs-topic-filter'?tf:null;},
 querySelectorAll(s){return s==='[data-search]'?rows:[];},
 addEventListener(){}};
new Function(fs.readFileSync(js,'utf8'))();
console.log(JSON.stringify(rows.map(r=>r.style.display)));
"""
    (tmp_path / "filter_stub.js").write_text(filter_stub, encoding="utf-8")
    rf = subprocess.run(
        [node, "filter_stub.js", "rs.js"],
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert rf.returncode == 0, rf.stderr
    assert json.loads(rf.stdout) == ["", "none"]


# --- COLUMNS-732B2: method banner, unverified_llm notices, clean operator receipt metadata ----


def test_render_method_banner() -> None:
    cols = _columns()
    hostile = 'Preview <script>alert("m")</script> notice'
    escaped = rs._e(hostile)

    with_banner = rs.render_method(cols, PROVIDERS, {"rule": "r1"}, banner=hostile)
    assert f'<div class="banner" role="note">{escaped}</div>' in with_banner
    assert "<script>alert" not in with_banner

    assert 'class="banner"' not in rs.render_method(cols, PROVIDERS, {"rule": "r1"})
    assert 'class="banner"' not in rs.render_method(cols, PROVIDERS, {"rule": "r1"}, banner="")


def test_unverified_llm_notice_in_entity_page_site_data_and_drawer(tmp_path) -> None:
    import shutil
    import subprocess

    default_notice = "Read by an LLM; not through the answer check"
    custom_note = 'Preview <script>alert("n")</script> note'
    cols = [
        cm.Column(
            "topics",
            "topics:a",
            "Topic A",
            {
                1: cm.Cell(
                    "yes",
                    detail={
                        "unverified_llm": True,
                        "note": custom_note,
                        "quotes": [{"quote": "We do A.", "url": "https://a.example/a"}],
                    },
                ),
                2: cm.Cell("yes", detail={"unverified_llm": True}),
                3: cm.Cell(
                    "yes", detail={"quotes": [{"quote": "Verified.", "url": "https://c.example"}]}
                ),
            },
            family="Topics",
        )
    ]

    sec1 = rs.capabilities_section(cols, 1)
    assert rs._e(custom_note) in sec1 and "<script>alert" not in sec1
    sec2 = rs.capabilities_section(cols, 2)
    assert default_notice in sec2
    sec3 = rs.capabilities_section(cols, 3)
    assert default_notice not in sec3 and "Preview" not in sec3

    ent2 = rs.entity_page("<html><head></head><body><h1>B</h1></body></html>", cols, 2)
    assert default_notice in ent2

    data = rs.site_data(cols, PROVIDERS)
    cells = data["cells"]
    assert isinstance(cells, dict)
    assert cells["1:0"]["d"]["unverified_llm"] is True
    assert cells["1:0"]["d"]["note"] == custom_note
    assert cells["2:0"]["d"]["unverified_llm"] is True
    assert cells["2:0"]["d"]["note"] == default_notice
    assert not cells["3:0"]["d"].get("unverified_llm")
    assert "note" not in cells["3:0"]["d"]

    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    for name, text in (
        ("rs.js", rs.JS),
        ("stub.js", _DOM_STUB),
        ("data.json", json.dumps(data)),
    ):
        (tmp_path / name).write_text(text, encoding="utf-8")
    r = subprocess.run(
        [node, "stub.js", "rs.js", "data.json", json.dumps(["1:0", "2:0", "3:0"])],
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert r.returncode == 0, r.stderr
    res = json.loads(r.stdout)
    assert rs._e(custom_note) in res["1:0"]["drawer"]
    assert "<script>alert" not in res["1:0"]["drawer"]
    assert default_notice in res["2:0"]["drawer"]
    assert default_notice not in res["3:0"]["drawer"]
    assert "Notice" not in res["3:0"]["drawer"]


def test_operator_block_and_drawer_omit_empty_optional_fields(tmp_path) -> None:
    import shutil
    import subprocess

    full_stmt = {
        "verbatim": "Confirmed by desk.",
        "date": "2026-03-04",
        "detail": "methods: certified",
        "receipt": "op-receipt.md",
        "sha256": "deadbeef",
    }
    partial_stmt = {
        "verbatim": "Partial receipt only.",
        "date": "2026-03-05",
        "detail": "",
        "receipt": "op-partial.md",
        "sha256": "",
    }
    receipt_only_stmt = {
        "verbatim": "Receipt without date.",
        "date": "",
        "detail": "",
        "receipt": "op-only.md",
        "sha256": "",
    }
    bare_stmt = {
        "verbatim": "Bare statement.",
        "date": "",
        "detail": "",
        "receipt": "",
        "sha256": "",
    }

    c_full = cm.Cell(
        "yes", state=cm.OPERATOR, detail={cm.OPERATOR_DETAIL: {"statements": [full_stmt]}}
    )
    c_partial = cm.Cell(
        "yes", state=cm.OPERATOR, detail={cm.OPERATOR_DETAIL: {"statements": [partial_stmt]}}
    )
    c_receipt = cm.Cell(
        "yes", state=cm.OPERATOR, detail={cm.OPERATOR_DETAIL: {"statements": [receipt_only_stmt]}}
    )
    c_bare = cm.Cell(
        "yes", state=cm.OPERATOR, detail={cm.OPERATOR_DETAIL: {"statements": [bare_stmt]}}
    )

    b_full = rs._operator_block(c_full)
    assert "2026-03-04 · methods: certified · receipt op-receipt.md, sha256 deadbeef" in b_full

    b_partial = rs._operator_block(c_partial)
    assert '<span class="src">2026-03-05 · receipt op-partial.md</span>' in b_partial
    assert "sha256" not in b_partial

    b_receipt = rs._operator_block(c_receipt)
    assert '<span class="src">receipt op-only.md</span>' in b_receipt
    assert " · receipt" not in b_receipt and "sha256" not in b_receipt

    b_bare = rs._operator_block(c_bare)
    assert "<blockquote>\u201cBare statement.\u201d</blockquote>" in b_bare
    assert "receipt" not in b_bare and "sha256" not in b_bare

    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    cols = [
        cm.Column("topics", "topics:op", "Op Topic", {1: c_full, 2: c_partial, 3: c_bare}),
    ]
    data = rs.site_data(cols, PROVIDERS)
    for name, text in (
        ("rs_op.js", rs.OPERATOR_JS),
        ("stub.js", _DOM_STUB),
        ("data.json", json.dumps(data)),
    ):
        (tmp_path / name).write_text(text, encoding="utf-8")
    r = subprocess.run(
        [node, "stub.js", "rs_op.js", "data.json", json.dumps(["1:0", "2:0", "3:0"])],
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )
    assert r.returncode == 0, r.stderr
    res = json.loads(r.stdout)
    assert (
        "2026-03-04 · methods: certified · receipt op-receipt.md, sha256 deadbeef"
        in res["1:0"]["drawer"]
    )
    assert "<small>2026-03-05 · receipt op-partial.md</small>" in res["2:0"]["drawer"]
    assert "sha256" not in res["2:0"]["drawer"]
    assert "<blockquote>\u201cBare statement.\u201d</blockquote>" in res["3:0"]["drawer"]
    assert "receipt" not in res["3:0"]["drawer"] and "sha256" not in res["3:0"]["drawer"]
