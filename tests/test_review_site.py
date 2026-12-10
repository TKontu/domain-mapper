"""STYLE-597: offline tests of the served review-site renderer (synthetic, domain-neutral data)."""

from __future__ import annotations

import json
import re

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


def test_cards_page_shell_cards_legend_and_groups() -> None:
    cols = _columns()
    page = rs.render_cards(cols, PROVIDERS)
    for _pid, label in rs.TABS:  # top bar: every tab, search, theme toggle
        assert f">{label}</a>" in page
    assert 'class="tab on" href="capability-map"' in page
    assert 'id="rs-q"' in page and "rsTheme()" in page
    assert page.count('<article class="card"') == 3 * 3  # three groupings of three providers
    assert 'href="1-ab" title="open entity page">+</a>' in page
    # one square per column per card, fixed order, with state and topic row
    first = page.split('<article class="card"')[1]
    assert first.count('class="sq st-') == len(cols)
    assert re.findall(r'data-k="(\d+):(\d+)"', first)[0][1] == "0"
    # legend counts sum to providers x columns
    counts = [int(n) for n in re.findall(r'data-kind="state".*?<span class="n">(\d+)</span>', page)]
    assert len(counts) == len(rs.STATES) and sum(counts) == len(cols) * len(PROVIDERS)
    assert 'data-val="inferred"' in page and "Topic key" in page
    # grouped by country with a count per group
    assert re.search(r"<h2>XA</h2><span class=\"n\">1</span>", page)
    assert re.search(r"<h2>not stated</h2><span class=\"n\">2</span>", page)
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
    assert tds and all(re.search(r'data-s="(%s)"' % "|".join(rs.STATES), td) for td in tds)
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
