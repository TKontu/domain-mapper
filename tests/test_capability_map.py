"""CAPMAP-582: capability map helpers (synthetic fixtures only)."""

from __future__ import annotations

import hashlib
import json

import pytest

from core import capability_map as cm


def _row(eid: int, kind: str, text: str, **kw: object) -> dict[str, object]:
    row: dict[str, object] = {
        "entity_id": eid,
        "kind": kind,
        "text": text,
        "quote": f"quote {text}",
        "url": f"https://example.test/{eid}",
        "retrieved_utc": "2026-01-01T00:00:00+00:00",
        "grounded": True,
        "accepted": True,
    }
    row.update(kw)
    return row


def _items(*rows: dict[str, object]) -> list[cm.Item]:
    return cm.load_items(json.dumps(r) for r in rows)


ITEMS = _items(
    _row(1, "service", "Failure analysis"),
    _row(1, "business_model", "Independent laboratory"),
    _row(2, "service", "Calibration"),
    _row(2, "service", "Rejected thing", accepted=False),
    _row(3, "service", "Ungrounded", grounded=False),
)


def test_load_items_keeps_only_verified() -> None:
    assert sorted(i.text for i in ITEMS) == [
        "Calibration",
        "Failure analysis",
        "Independent laboratory",
    ]


def test_taxonomy_rejects_unknown_item_ids() -> None:
    sid = next(i.id for i in ITEMS if i.text == "Calibration")
    parsed = {"services": [{"label": "Cal", "item_ids": [sid, "e9-deadbeef"]}], "sectors": []}
    with pytest.raises(cm.TaxonomyError, match="unknown"):
        cm.validate_taxonomy(parsed, ITEMS)


def test_taxonomy_rejects_double_service_assignment() -> None:
    sid = next(i.id for i in ITEMS if i.text == "Calibration")
    parsed = {
        "services": [{"label": "A", "item_ids": [sid]}, {"label": "B", "item_ids": [sid]}],
        "sectors": [],
    }
    with pytest.raises(cm.TaxonomyError, match="more than one"):
        cm.validate_taxonomy(parsed, ITEMS)


def test_taxonomy_dedupes_labels_and_merges_ids() -> None:
    a = next(i.id for i in ITEMS if i.text == "Calibration")
    b = next(i.id for i in ITEMS if i.text == "Failure analysis")
    bm = next(i.id for i in ITEMS if i.kind == "business_model")
    parsed = {
        "services": [
            {"label": "Lab  testing", "item_ids": [a]},
            {"label": "lab testing", "item_ids": [b]},
        ],
        "sectors": [{"label": "Energy", "item_ids": [bm, bm]}],
    }
    tax = cm.validate_taxonomy(parsed, ITEMS)
    assert tax["services"] == {"Lab testing": [a, b]}
    assert tax["sectors"] == {"Energy": [bm]}


def test_taxonomy_rejects_business_item_as_service() -> None:
    bm = next(i.id for i in ITEMS if i.kind == "business_model")
    with pytest.raises(cm.TaxonomyError):
        cm.validate_taxonomy({"services": [{"label": "X", "item_ids": [bm]}], "sectors": []}, ITEMS)


PROVIDERS = [cm.Provider(i, f"P{i}") for i in range(1, 11)]


def test_column_kept_only_at_30_percent() -> None:
    col = cm.Column("facts", "facts:x", "X", {1: cm.Cell("a"), 2: cm.Cell("b")})
    assert not cm.keep_column(col, PROVIDERS)
    col.cells[3] = cm.Cell("c")
    assert cm.keep_column(col, PROVIDERS)
    kept = cm.select_columns(
        [col, cm.Column("services", "services:y", "Y", {1: cm.Cell("offers")})], PROVIDERS
    )
    assert [c.key for c in kept] == ["facts:x"]


REG_OK = {
    "outcome": "confirmed",
    "check_date": "2026-01-02",
    "matches": [{"register": "REG", "scope": "ISO/IEC 17025 lab", "source_url": "https://r.test"}],
}
REG_NO = {"outcome": "not_found", "check_date": "2026-01-02", "matches": []}


@pytest.mark.parametrize(
    ("register", "confidence", "expected"),
    [
        (REG_OK, None, ("listed: REG", "listed")),
        (REG_NO, "high", ("checked, not listed", "not_listed")),
        (REG_NO, "medium", ("checked, not listed", "not_listed")),
        (REG_NO, "low", None),
        (REG_NO, None, None),
        ({"outcome": "not_checkable"}, "high", None),
        (None, "high", None),
    ],
)
def test_accreditation_cell_states(
    register: dict[str, object] | None, confidence: str | None, expected: tuple[str, str] | None
) -> None:
    cell = cm.accreditation_cell(register, confidence)
    assert (None if cell is None else (cell.text, cell.state)) == expected
    if cell is not None and cell.state == "listed":
        assert "17025" in cell.title and cell.href == "https://r.test"


def test_profile_cites_only_verified_items() -> None:
    raw = [
        _row(1, "service", "Good service"),
        _row(1, "service", "Bad service", accepted=False),
        _row(2, "service", "Other entity"),
    ]
    items = _items(*raw)
    html_ = cm.render_profile(items, 1)
    assert "Good service." in html_ and "Bad service" not in html_ and "Other" not in html_
    cited = {i.id for i in items if i.entity_id == 1}
    import re

    assert set(re.findall(r'data-item="([^"]+)"', html_)) == cited
    assert html_.count('class="cite"') == html_.count("href=")
    page = cm.insert_profile("<html><body class='x'><h1>T</h1></body></html>", html_)
    assert page.index("Profile") < page.index("<h1>")
    assert cm.insert_profile(page, html_).count(cm.PROFILE_MARKER) == 2


def test_map_html_has_filters_and_fill() -> None:
    providers = PROVIDERS[:4]
    cols = [
        cm.Column("services", "services:A", "A", {1: cm.Cell("offers", "q", "https://u")}),
        cm.Column("facts", "facts:country", "Country", {1: cm.Cell("FI"), 2: cm.Cell("SE")}),
        cm.Column(
            "accreditation", "accreditation:c", "c", {2: cm.Cell("listed: R", state="listed")}
        ),
    ]
    page = cm.render_map(cols, providers)
    for name in cm.FILTERS:
        assert f'<select name="{name}"' in page
    assert "capFilter" in page and 'data-country="[&quot;FI&quot;]"' in page
    assert 'data-accredited="[&quot;yes&quot;]"' in page
    stats = cm.fill(cols, providers)
    three = {"value_or_listed": 4, "checked_not_listed": 0, "blank": 8}  # GRID-708
    assert stats["overall"] == {"columns": 3, "cells": 12, **three, "filled": 4, "pct": 33.3}
    groups = stats["groups"]
    assert isinstance(groups, dict) and groups["facts"]["pct"] == 50.0


def test_fill_from_mosaic_counts_blank_states() -> None:
    page = (
        '<td class="cell" data-cell-state="evidenced">'
        '<td class="cell" data-x="1" data-cell-state="not_stated">'
        '<td class="cell empty" data-cell-state="na">'
        '<td class="cell" data-cell-state="register_not_listed">'
    )
    assert cm.fill_from_mosaic(page) == {"cells": 4, "filled": 2, "pct": 50.0}


def test_fact_columns_country_needs_high_or_medium() -> None:
    rows = [{"entity_id": 1, "facts": {"founded": {"value": "2001", "basis": "stated"}}}]
    ids = {1: {"country": "FI", "confidence": "high", "source": "https://reg"},
           2: {"country": "SE", "confidence": "low", "source": "x"}}  # fmt: skip
    cols = {c.key: c for c in cm.fact_columns(rows, ids)}
    assert set(cols["facts:country"].cells) == {1}
    assert cols["facts:founded"].cells[1].text == "2001"


# --- CLI (fake LLM, synthetic files) ----------------------------------------------------------

from pathlib import Path  # noqa: E402

from typer.testing import CliRunner  # noqa: E402

from app import cli  # noqa: E402
from tests.test_dossier_extract import FakeLLM, _cli_setup, _runs  # noqa: E402
from tests.test_support_check import EXAMPLE_SCOPE  # noqa: E402
from tests.test_understand import engine  # noqa: E402, F401


def _write_items(path: Path) -> list[cm.Item]:
    rows = [_row(1, "service", "Failure analysis"), _row(2, "service", "Calibration"),
            _row(2, "business_model", "Serves energy utilities")]  # fmt: skip
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    return _items(*rows)


def test_cli_taxonomy_writes_validated_file(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _cli_setup(monkeypatch, engine)
    items = _write_items(tmp_path / "items.jsonl")
    s1, s2, bm = (i.id for i in items)
    reply = {"services": [{"label": "Failure analysis", "item_ids": ["n1"]},
                          {"label": "failure  analysis", "item_ids": [s2]}],
             "sectors": [{"label": "Energy", "item_ids": ["n3"]}]}  # fmt: skip
    fake = FakeLLM("deepseek-v4-flash", [reply])
    monkeypatch.setattr(cli, "_make_dossier_llm", lambda s, db, named, **kw: fake)
    out = tmp_path / "tax.json"
    res = CliRunner().invoke(
        cli.app, ["capability-taxonomy", "--scope", str(EXAMPLE_SCOPE),
                  "--items", str(tmp_path / "items.jsonl"), "--out", str(out)],
    )  # fmt: skip
    assert res.exit_code == 0, res.output
    doc = json.loads(out.read_text())
    assert doc["services"] == {"Failure analysis": [s1, s2]} and doc["usd"] == 0.01
    assert fake.purposes == [cm.TAXONOMY_PURPOSE] and "n1 | service | Failure" in fake.prompts[0]


def test_cli_taxonomy_rejects_unknown_ids(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _cli_setup(monkeypatch, engine)
    _write_items(tmp_path / "items.jsonl")
    reply = {"services": [{"label": "X", "item_ids": ["n9"]}], "sectors": []}
    fake = FakeLLM("deepseek-v4-flash", [reply])
    monkeypatch.setattr(cli, "_make_dossier_llm", lambda s, db, named, **kw: fake)
    out = tmp_path / "tax.json"
    res = CliRunner().invoke(
        cli.app, ["capability-taxonomy", "--scope", str(EXAMPLE_SCOPE),
                  "--items", str(tmp_path / "items.jsonl"), "--out", str(out)],
    )  # fmt: skip
    assert res.exit_code == 2 and "unknown" in res.output and not out.exists()


def test_cli_map_writes_grid_pages_and_fill(tmp_path: Path) -> None:
    items = _write_items(tmp_path / "items.jsonl")
    s1, s2, bm = (i.id for i in items)
    tax = {"services": {"Failure analysis": [s1, s2]}, "sectors": {"Energy": [bm]},
           "families": {"Lab work": {"services": ["Failure analysis"], "sectors": []}}}  # fmt: skip
    (tmp_path / "tax.json").write_text(json.dumps(tax))
    export = [
        {"entity_id": 1, "criterion_id": "c17025", "facts": {"founded": {"value": "1990"}},
         "register": REG_OK},
        {"entity_id": 2, "criterion_id": "c17025", "facts": {}, "register": REG_NO},
    ]  # fmt: skip
    (tmp_path / "export.jsonl").write_text("\n".join(json.dumps(r) for r in export))
    pages = tmp_path / "pages"
    pages.mkdir()
    (pages / "1-aa.html").write_text("<html><body><h1>crit</h1></body></html>")
    (tmp_path / "old.html").write_text('<td class="cell" data-cell-state="not_stated">')
    out = tmp_path / "out"
    res = CliRunner().invoke(
        cli.app, ["capability-map", "--items", str(tmp_path / "items.jsonl"),
                  "--taxonomy", str(tmp_path / "tax.json"), "--export",
                  str(tmp_path / "export.jsonl"), "--out", str(out), "--entity-pages",
                  str(pages), "--before-mosaic", str(tmp_path / "old.html")],
    )  # fmt: skip
    assert res.exit_code == 0, res.output
    grid = (out / "capability-map.html").read_text()
    assert "Failure analysis" in grid and "listed: REG" in grid and 'select name="sector"' in grid
    assert "checked, not listed" not in grid  # no identifier confidence -> blank
    assert "crit" not in grid  # rubric criteria stay on entity pages
    assert "</span>Lab work (1)<" in grid  # >= 2 providers; 1-provider sector Energy dropped
    assert ">Energy<" not in grid
    assert "Failure analysis." in (out / "pages" / "1-aa.html").read_text()
    fill = json.loads((out / "fill.json").read_text())
    assert fill["before"]["pct"] == 0.0 and fill["after"]["overall"]["pct"] > 0


def test_cli_map_warns_register_checks_without_identifiers(tmp_path: Path) -> None:
    """ACCRED-675: without --entity-names-db 'checked, not listed' cells are silently blank."""
    items = _write_items(tmp_path / "items.jsonl")
    s1, s2, _ = (i.id for i in items)
    (tmp_path / "tax.json").write_text(json.dumps({"services": {"A": [s1, s2]}, "sectors": {}}))
    export = [{"entity_id": 2, "criterion_id": "c17025", "facts": {}, "register": REG_NO}]
    (tmp_path / "export.jsonl").write_text(json.dumps(export[0]))
    args = ["capability-map", "--items", str(tmp_path / "items.jsonl"), "--taxonomy",
            str(tmp_path / "tax.json"), "--export", str(tmp_path / "export.jsonl")]  # fmt: skip
    res = CliRunner().invoke(cli.app, [*args, "--out", str(tmp_path / "out")])
    assert res.exit_code == 0, res.output
    assert "warning: export has register checks but no identifiers" in res.output
    plain = [{"entity_id": 2, "criterion_id": "c1", "facts": {}}]
    (tmp_path / "export.jsonl").write_text(json.dumps(plain[0]))
    res = CliRunner().invoke(cli.app, [*args, "--out", str(tmp_path / "out2")])
    assert res.exit_code == 0 and "warning" not in res.output


def test_cli_map_writes_minimal_page_for_provider_without_page(monkeypatch, tmp_path: Path) -> None:
    """CAPMAP-PAGE-603: verified items but no rubric page -> minimal linked entity page."""
    items = _write_items(tmp_path / "items.jsonl")
    s1, s2, bm = (i.id for i in items)
    tax = {"services": {"Failure analysis": [s1, s2]}, "sectors": {}}
    (tmp_path / "tax.json").write_text(json.dumps(tax))
    (tmp_path / "export.jsonl").write_text(json.dumps({"entity_id": 1, "facts": {}}))
    (tmp_path / "names.db").write_text("")
    names = {"1": ("Alpha Lab", ""), "2": ('Beta <&"> Lab', "")}
    monkeypatch.setattr(cli, "_private_entity_names", lambda db, outs: names)
    monkeypatch.setattr(cli, "_identifiers", lambda db: {})
    pages = tmp_path / "pages"
    pages.mkdir()
    src = b"<html><body><h1>crit</h1></body></html>"
    (pages / "1-aa.html").write_bytes(src)

    def run(out: Path) -> None:
        res = CliRunner().invoke(
            cli.app, ["capability-map", "--items", str(tmp_path / "items.jsonl"),
                      "--taxonomy", str(tmp_path / "tax.json"), "--export",
                      str(tmp_path / "export.jsonl"), "--out", str(out), "--entity-pages",
                      str(pages), "--entity-names-db", str(tmp_path / "names.db")],
        )  # fmt: skip
        assert res.exit_code == 0, res.output

    out = tmp_path / "out"
    run(out)
    assert (pages / "1-aa.html").read_bytes() == src
    page = (out / "pages" / "2-profile.html").read_text()
    assert "Beta &lt;&amp;&quot;&gt; Lab" in page and 'Beta <&"> Lab' not in page
    assert "Calibration." in page and "Serves energy utilities." in page
    assert cm.NO_ASSESSMENT in page
    grid = (out / "capability-map.html").read_text()
    assert '<a href="pages/2-profile.html">Beta &lt;&amp;&quot;&gt; Lab</a>' in grid
    assert '<a href="pages/1-aa.html">Alpha Lab</a>' in grid
    # a provider without verified items gets no minimal page
    (tmp_path / "items.jsonl").write_text(json.dumps(_row(1, "service", "Failure analysis")))
    (tmp_path / "tax.json").write_text(json.dumps({"services": {}, "sectors": {}}))
    solo = tmp_path / "solo"
    run(solo)
    assert not (solo / "pages" / "2-profile.html").exists()


# --- CAPMAP-583: services and sectors by provider count, families ----------------------------


def _col(group: str, label: str, eids: list[int]) -> cm.Column:
    return cm.Column(group, f"{group}:{label}", label, {e: cm.Cell("offers") for e in eids})


def test_services_and_sectors_kept_at_two_providers() -> None:
    assert cm.MIN_PROVIDERS == 2
    one, two = _col("services", "One", [1]), _col("services", "Two", [1, 2])
    sec = _col("sectors", "S", [3, 4])
    kept = cm.select_columns([one, two, sec], PROVIDERS)  # 2/10 = 20% < 30%, still kept
    assert [c.key for c in kept] == ["services:Two", "sectors:S"]


def test_count_groups_sorted_by_provider_count_then_label() -> None:
    cols = [_col("services", "b", [1, 2]), _col("services", "a", [1, 2]),
            _col("services", "z", [1, 2, 3])]  # fmt: skip
    assert [c.label for c in cm.select_columns(cols, PROVIDERS)] == ["z", "a", "b"]


def test_facts_and_accreditation_keep_30_percent() -> None:
    assert cm.MIN_SHARE == 0.30
    cols = [_col("facts", "f", [1, 2]), _col("accreditation", "a", [1, 2]),
            _col("facts", "g", [1, 2, 3])]  # fmt: skip
    assert [c.key for c in cm.select_columns(cols, PROVIDERS)] == ["facts:g"]


TAX = {"services": {"Calibration": ["x"], "Testing": ["y"], "Audit": ["z"]},
       "sectors": {"Energy": ["x"]}}  # fmt: skip


def test_family_prompt_uses_refs_and_validation_maps_back() -> None:
    prompt = cm.families_prompt(TAX)
    assert "s1 | service | Calibration" in prompt and "c1 | sector | Energy" in prompt
    fam = cm.validate_families(
        {"families": [{"label": "Measurement", "ids": ["s1", "s2"]},
                      {"label": " measurement ", "ids": []},
                      {"label": "Industries", "ids": ["c1"]}]},
        TAX,
    )  # fmt: skip
    assert fam == {
        "Measurement": {"services": ["Calibration", "Testing"], "sectors": []},
        "Industries": {"services": [], "sectors": ["Energy"]},
        "Other": {"services": ["Audit"], "sectors": []},
    }


@pytest.mark.parametrize(
    "reply",
    [
        {"families": [{"label": "A", "ids": ["s9"]}]},
        {"families": [{"label": "A", "ids": ["s1"]}, {"label": "B", "ids": ["s1"]}]},
        {"families": [{"label": "", "ids": ["s1"]}]},
        {"nope": []},
    ],
)
def test_family_validation_rejects(reply: object) -> None:
    with pytest.raises(cm.TaxonomyError):
        cm.validate_families(reply, TAX)


def test_assign_families_defaults_to_other() -> None:
    cols = [_col("services", "Calibration", [1, 2]), _col("services", "New", [1, 2]),
            _col("facts", "f", [1, 2, 3])]  # fmt: skip
    cm.assign_families(cols, {"M": {"services": ["Calibration"], "sectors": []}})
    assert [c.family for c in cols] == ["M", "Other", ""]


def test_map_groups_families_collapsibly_and_escapes_separator() -> None:
    cols = [
        _col("services", "A|B", [1, 2]),
        _col("services", "C", [1, 2]),
        cm.Column("facts", "facts:country", "Country", {1: cm.Cell("FI")}),
    ]
    cm.assign_families(cols, {"Fam": {"services": ["A|B"], "sectors": []}})
    page = cm.render_map(cols, PROVIDERS[:3])
    assert 'class="family"' in page and "capToggle" in page and 'data-fam="' in page
    assert "</span>Fam (1)<" in page and "</span>Other (1)<" in page
    assert 'data-service="[&quot;A|B&quot;,&quot;C&quot;]"' in page
    assert "JSON.parse" in page and "split('|')" not in page
    assert 'data-country="[&quot;FI&quot;]"' in page


def test_cli_taxonomy_families_adds_validated_mapping(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _cli_setup(monkeypatch, engine)
    out = tmp_path / "tax.json"
    out.write_text(json.dumps({"usd": 0.1, **TAX}))
    reply = {"families": [{"label": "Lab", "ids": ["s1", "s2", "c1"]}]}
    fake = FakeLLM("deepseek-v4-flash", [reply])
    monkeypatch.setattr(cli, "_make_dossier_llm", lambda s, db, named, **kw: fake)
    res = CliRunner().invoke(
        cli.app,
        ["capability-taxonomy", "--scope", str(EXAMPLE_SCOPE), "--out", str(out), "--families"],
    )
    assert res.exit_code == 0, res.output
    doc = json.loads(out.read_text())
    assert doc["services"] == TAX["services"] and doc["usd"] == 0.1
    assert doc["families"]["Other"] == {"services": ["Audit"], "sectors": []}
    assert fake.purposes == [cm.FAMILIES_PURPOSE]


def test_cli_taxonomy_families_rejects_unknown(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _cli_setup(monkeypatch, engine)
    out = tmp_path / "tax.json"
    out.write_text(json.dumps(TAX))
    fake = FakeLLM("deepseek-v4-flash", [{"families": [{"label": "X", "ids": ["s99"]}]}])
    monkeypatch.setattr(cli, "_make_dossier_llm", lambda s, db, named, **kw: fake)
    res = CliRunner().invoke(
        cli.app,
        ["capability-taxonomy", "--scope", str(EXAMPLE_SCOPE), "--out", str(out), "--families"],
    )
    assert res.exit_code == 2 and "families" not in json.loads(out.read_text())


def test_group_header_spans_visible_columns_only() -> None:
    """R585 review: hidden family count columns must not widen the group header."""
    providers = [cm.Provider(entity_id=i, name=f"P{i}", page="") for i in (1, 2)]
    cols = [
        cm.Column(group="services", key=f"s{k}", label=f"S{k}", family="Fam",
                  cells={1: cm.Cell(text="x"), 2: cm.Cell(text="x")})
        for k in (1, 2)
    ]  # fmt: skip
    page = cm.render_map(cols, providers)
    assert 'data-group="services" colspan="2"' in page
    assert "g.colSpan" in page


def test_profile_unsafe_url_renders_without_href() -> None:
    items = _items(_row(1, "service", "Risky", url="javascript:alert(1)"))
    html_ = cm.render_profile(items, 1)
    assert "href=" not in html_ and "javascript" not in html_
    assert '<span class="cite"' in html_ and 'title="quote Risky"' in html_


def _data_lines(prompt: str) -> list[str]:
    return prompt.split("\n\n", 1)[1].split("\n")


def test_taxonomy_prompt_escapes_pipes_and_newlines() -> None:
    items = _items(_row(1, "service", "a | b\nc"), _row(2, "service", "plain"))
    lines = _data_lines(cm.taxonomy_prompt(items))
    assert len(lines) == len(items)
    assert all(line.count(" | ") == 2 for line in lines)
    assert lines[0].endswith(" | a / b c")


def test_families_prompt_escapes_pipes_and_newlines() -> None:
    tax = {"services": {"x|y\r\nz": [], "Calibration": []}, "sectors": {"Energy  \t Oil": []}}
    lines = _data_lines(cm.families_prompt(tax))
    assert len(lines) == 3
    assert all(line.count(" | ") == 2 for line in lines)
    assert lines[0] == "s1 | service | x/y z" and lines[2] == "c1 | sector | Energy Oil"


_ROW = {"run_id": 7, "extractor_model": "assess-model", "rubric_version": "3"}
_RECEIPT = {
    "run_id": 1425,
    "stage": "attributes-from-register",
    "register_source": "https://avoindata.prh.fi/x?businessId=1",
    "register_fetched_utc": "2026-12-10T00:30:49+00:00",
    "register_sha256": "35aa",
}


def test_fact_with_receipt_shows_receipt_origin_not_assessment_row() -> None:
    fact = {"value": "2001-04-23", "basis": "stated", "evidence": [], "receipt": _RECEIPT}
    cell = cm._fact_value(fact, _ROW)
    assert cell is not None
    d = cell.detail
    assert d["run_id"] == 1425
    assert d["stage"] == "attributes-from-register"
    assert d["source"] == _RECEIPT["register_source"]
    assert d["fetched"] == "2026-12-10T00:30:49+00:00"
    assert d["sha256"] == "35aa"
    assert "model" not in d and "version" not in d
    assert cell.href == _RECEIPT["register_source"]


def test_fact_receipt_non_http_source_has_no_href() -> None:
    receipt = {**_RECEIPT, "register_source": "local-file.json"}
    cell = cm._fact_value({"value": "x", "receipt": receipt}, _ROW)
    assert cell is not None and cell.href == ""
    assert cell.detail["source"] == "local-file.json"


def test_fact_without_receipt_keeps_row_origin() -> None:
    cell = cm._fact_value({"value": "x"}, _ROW)
    assert cell is not None
    assert cell.detail["run_id"] == 7
    assert cell.detail["model"] == "assess-model"
    assert cell.detail["version"] == "rubric 3"


def test_fact_with_receipt_title_shows_register_sha256() -> None:
    cell = cm._fact_value({"value": "x", "receipt": _RECEIPT}, _ROW)
    assert cell is not None and cell.title == "basis: stated · register sha256: 35aa"


def test_fact_without_receipt_title_is_basis_only() -> None:
    cell = cm._fact_value({"value": "x"}, _ROW)
    assert cell is not None and cell.title == "basis: stated"


# --- SCREENMAP-684: --screen-db keeps only providers whose latest verdict is in_scope ---------


def _screen_db(path: Path, rows: list[tuple[int, str, str]]) -> Path:
    import sqlite3

    con = sqlite3.connect(path)
    con.execute("CREATE TABLE entity (id INTEGER, name TEXT, primary_domain TEXT, status TEXT)")
    con.executemany("INSERT INTO entity VALUES (?, 'x', ?, ?)", [(i, d, s) for i, d, s in rows])
    con.commit()
    con.close()
    return path


def _screen_args(tmp_path: Path) -> list[str]:
    items = _write_items(tmp_path / "items.jsonl")
    s1, s2, _ = (i.id for i in items)
    tax = {"services": {"Failure analysis": [s1, s2]}, "sectors": {}}
    (tmp_path / "tax.json").write_text(json.dumps(tax))
    export = [{"entity_id": 1, "facts": {}}, {"entity_id": 3, "facts": {}}]
    (tmp_path / "export.jsonl").write_text("\n".join(json.dumps(r) for r in export))
    return ["capability-map", "--items", str(tmp_path / "items.jsonl"), "--taxonomy",
            str(tmp_path / "tax.json"), "--export", str(tmp_path / "export.jsonl")]  # fmt: skip


def test_cli_map_screen_db_drops_providers_not_in_scope(tmp_path: Path) -> None:
    args = _screen_args(tmp_path)
    db = _screen_db(tmp_path / "s.db", [(1, "a.fi", "in_scope"), (2, "b.fi", "out_of_scope")])
    res = CliRunner().invoke(cli.app, [*args, "--out", str(tmp_path / "o"), "--screen-db", str(db)])
    assert res.exit_code == 0, res.output
    # 1 kept; 2 out_of_scope; 3 has no verdict in the store -> dropped
    assert "screen filter: kept 1 of 3 providers (not in_scope 1, no verdict 1)" in res.output
    grid = (tmp_path / "o" / "capability-map.html").read_text()
    assert "entity 1" in grid and "entity 2" not in grid and "entity 3" not in grid
    plain = CliRunner().invoke(cli.app, [*args, "--out", str(tmp_path / "p")])
    assert plain.exit_code == 0 and "screen filter" not in plain.output
    assert "entity 2" in (tmp_path / "p" / "capability-map.html").read_text()


def test_cli_map_screen_db_domain_mismatch_with_names_db_exits(monkeypatch, tmp_path: Path) -> None:
    """Cross-lineage stores join by id only when primary_domain agrees (checkable key)."""
    args = _screen_args(tmp_path)
    db = _screen_db(tmp_path / "s.db", [(1, "a.fi", "in_scope"), (2, "other.fi", "in_scope")])
    (tmp_path / "n.db").write_text("")
    names = {"1": ("A", "a.fi"), "2": ("B", "b.fi"), "3": ("C", "c.fi")}
    monkeypatch.setattr(cli, "_private_entity_names", lambda d, outs: names)
    monkeypatch.setattr(cli, "_identifiers", lambda d: {})
    res = CliRunner().invoke(
        cli.app, [*args, "--out", str(tmp_path / "o"), "--screen-db", str(db),
                  "--entity-names-db", str(tmp_path / "n.db")],
    )  # fmt: skip
    assert res.exit_code == 2 and "primary_domain differs for 1 provider" in res.output


def test_cli_map_screen_db_missing_exits(tmp_path: Path) -> None:
    args = _screen_args(tmp_path)
    res = CliRunner().invoke(
        cli.app, [*args, "--out", str(tmp_path / "o"), "--screen-db", str(tmp_path / "no.db")]
    )
    assert res.exit_code == 2 and "screen db" in res.output


# --- ROUTE-692: an unprefixed name of a configured provider's family is refused -------------------


def _taxonomy_run(monkeypatch, tmp_path: Path, engine, families: bool, model: str):  # noqa: F811
    _cli_setup(monkeypatch, engine)
    monkeypatch.setenv("DM_EXTRACTOR_MODEL", model)
    monkeypatch.setenv("DM_MODEL_FAMILIES", "alias1=deepseek")
    out = tmp_path / "tax.json"
    if families:
        out.write_text(json.dumps(TAX))
        reply: dict[str, object] = {"families": [{"label": "Lab", "ids": ["s1", "s2", "c1"]}]}
        args = ["--families"]
    else:
        _write_items(tmp_path / "items.jsonl")
        reply = {"services": [{"label": "X", "item_ids": ["n1"]}], "sectors": []}
        args = ["--items", str(tmp_path / "items.jsonl")]
    built: list[str] = []

    def make(s: object, db: object, named, **kw: object) -> FakeLLM:
        built.append(named.provider)
        return FakeLLM(named.model, [reply])

    monkeypatch.setattr(cli, "_make_dossier_llm", make)
    res = CliRunner().invoke(
        cli.app,
        ["capability-taxonomy", "--scope", str(EXAMPLE_SCOPE), "--out", str(out), *args],
    )
    return res, built, out


@pytest.mark.parametrize("families", [False, True], ids=["taxonomy", "families"])
@pytest.mark.parametrize("model", ["deepseek-v4-flash", "alias1"])
def test_cli_taxonomy_refuses_unprefixed_provider_family(
    monkeypatch, tmp_path: Path, engine, families: bool, model: str  # noqa: F811
) -> None:  # fmt: skip
    res, built, out = _taxonomy_run(monkeypatch, tmp_path, engine, families, model)
    assert res.exit_code == 2, res.output
    for text in ("DM_EXTRACTOR_MODEL", f"deepseek/{model}", f"gateway/{model}"):
        assert text in res.output
    assert built == [] and "estimate:" not in res.output and _runs(engine) == 0
    assert json.loads(out.read_text()) == TAX if families else not out.exists()


@pytest.mark.parametrize("families", [False, True], ids=["taxonomy", "families"])
@pytest.mark.parametrize(
    ("value", "provider", "model"),
    [
        ("deepseek/deepseek-v4-flash", "deepseek", "deepseek-v4-flash"),
        ("gateway/deepseek-v4-flash", "gateway", "deepseek-v4-flash"),
        ("local-model-1", "gateway", "local-model-1"),
    ],
)
def test_cli_taxonomy_shows_provider(
    monkeypatch, tmp_path: Path, engine, families, value: str, provider: str, model: str  # noqa: F811
) -> None:  # fmt: skip
    res, built, _ = _taxonomy_run(monkeypatch, tmp_path, engine, families, value)
    assert res.exit_code == 0, res.output
    assert built == [provider]
    estimate = next(x for x in res.output.splitlines() if x.startswith("estimate:"))
    assert f"model {model} on provider {provider};" in estimate
    assert "k-ds" not in res.output and "://" not in res.output


# --- TAX-693: wrong-kind service references are dropped, refused answers are kept ----------------


def _many_items(services: int) -> list[dict[str, object]]:
    """``services`` service rows (refs n1..) followed by two business-model rows."""
    return [_row(k, "service", f"Service {k}") for k in range(1, services + 1)] + [
        _row(1, "business_model", "Model A"),
        _row(2, "business_model", "Model B"),
    ]


def _answer(services: int, wrong: int) -> dict[str, object]:
    """All service refs under one label, ``wrong`` business-model refs under another."""
    return {
        "services": [
            {"label": "Testing", "item_ids": [f"n{k}" for k in range(1, services + 1)]},
            {"label": "Model", "item_ids": [f"n{services + 1 + k}" for k in range(wrong)]},
        ],
        "sectors": [{"label": "Energy", "item_ids": [f"n{services + 1}"]}],
    }


@pytest.mark.parametrize(("services", "wrong"), [(100, 1), (49, 1), (98, 2)])
def test_wrong_kind_service_refs_dropped_up_to_limit(services: int, wrong: int) -> None:
    items = _items(*_many_items(services))
    resolved = cm.resolve_refs(_answer(services, wrong), items)
    cleaned, dropped = cm.drop_wrong_kind_services(resolved, items)
    assert dropped == wrong
    tax = cm.validate_taxonomy(cleaned, items)
    assert tax["services"] == {"Testing": [i.id for i in items[:services]]}
    assert tax["sectors"] == {"Energy": [items[services].id]}  # any kind may name a sector


@pytest.mark.parametrize(("services", "wrong"), [(48, 1), (97, 2), (0, 1)])
def test_wrong_kind_service_refs_refused_above_limit(services: int, wrong: int) -> None:
    items = _items(*_many_items(services))
    with pytest.raises(cm.TaxonomyError, match=rf"{wrong} of {services + wrong} .*2%"):
        cm.drop_wrong_kind_services(cm.resolve_refs(_answer(services, wrong), items), items)


@pytest.mark.parametrize(
    ("parsed", "message"),
    [
        ([], "not an object"),
        ({"services": "x", "sectors": []}, "not a list"),
        ({"services": ["x"], "sectors": []}, "not an object"),
        ({"services": [{"label": "A"}], "sectors": []}, "needs a label"),
        ({"services": [{"label": "A", "item_ids": ["n99"]}], "sectors": []}, "unknown"),
        (
            {"services": [{"label": k, "item_ids": ["n1"]} for k in "AB"], "sectors": []},
            "more than one",
        ),
    ],
)
def test_other_defects_pass_the_drop_and_are_refused(parsed: object, message: str) -> None:
    cleaned, dropped = cm.drop_wrong_kind_services(cm.resolve_refs(parsed, ITEMS), ITEMS)
    assert dropped == 0
    with pytest.raises(cm.TaxonomyError, match=message):
        cm.validate_taxonomy(cleaned, ITEMS)


class _Tax:
    """``capability-taxonomy`` on synthetic items with counted LLM clients."""

    def __init__(self, monkeypatch, tmp_path: Path, db, rows: list[dict[str, object]]) -> None:  # noqa: ANN001
        _cli_setup(monkeypatch, db)
        self.db = db
        self.built = 0
        self.max_tokens: list[object] = []
        self.reply: dict[str, object] = {}
        self.items = tmp_path / "items.jsonl"
        self.write(rows)
        self.out = tmp_path / "new" / "tax.json"
        monkeypatch.setattr(cli, "_make_dossier_llm", self._make)

    def write(self, rows: list[dict[str, object]]) -> None:
        self.items.write_text("\n".join(json.dumps(r) for r in rows) + "\n")

    def _make(self, s: object, db: object, named, **kw: object) -> FakeLLM:  # noqa: ANN001
        self.built += 1
        self.max_tokens.append(kw["max_tokens"])
        return FakeLLM(named.model, [self.reply])

    def run(self, *extra: str):  # noqa: ANN201
        args = ["capability-taxonomy", "--scope", str(EXAMPLE_SCOPE), "--out", str(self.out)]
        return CliRunner().invoke(cli.app, [*args, "--items", str(self.items), *extra])

    def rejected(self) -> list[Path]:
        return sorted(self.out.parent.glob("tax.rejected-*.json"))

    def refuse(self) -> Path:
        """One paid call refused for an unknown reference; returns the saved answer."""
        self.reply = {"services": [{"label": "X", "item_ids": ["n1", "n99"]}], "sectors": []}
        res = self.run()
        assert res.exit_code == 2 and "unknown" in res.output, res.output
        (path,) = self.rejected()
        assert str(path) in res.output.replace("\n", "")
        return path


@pytest.fixture
def tax_cli(monkeypatch, tmp_path: Path, engine) -> _Tax:  # noqa: F811
    return _Tax(monkeypatch, tmp_path, engine, _many_items(60))


def test_cli_taxonomy_counts_dropped_refs(tax_cli: _Tax) -> None:
    tax_cli.reply = _answer(60, 1)
    res = tax_cli.run()
    assert res.exit_code == 0, res.output
    doc = json.loads(tax_cli.out.read_text())
    assert doc["service_refs_dropped"] == 1 and doc["service_items_assigned"] == 60
    assert list(doc["services"]) == ["Testing"] and list(doc["sectors"]) == ["Energy"]
    assert "dropped=1" in res.output.splitlines()[-1]
    assert tax_cli.rejected() == []


def test_cli_taxonomy_zero_dropped_is_stated(tax_cli: _Tax) -> None:
    tax_cli.reply = _answer(60, 0)
    res = tax_cli.run()
    assert json.loads(tax_cli.out.read_text())["service_refs_dropped"] == 0
    assert "dropped=0" in res.output.splitlines()[-1]


def test_cli_taxonomy_refused_answer_is_kept(tax_cli: _Tax) -> None:
    path = tax_cli.refuse()
    assert not tax_cli.out.exists()
    doc = json.loads(path.read_text())
    ids = [i.id for i in cm.load_items(tax_cli.items.read_text().splitlines())]
    assert doc == {
        "prompt_version": cm.PROMPT_VERSION,
        "model": "deepseek-v4-flash",
        "usd": 0.01,
        "items": 62,
        "items_sha256": hashlib.sha256("\n".join(ids).encode()).hexdigest(),
        "answer": tax_cli.reply,
    }


def test_cli_taxonomy_refusal_overwrites_nothing(tax_cli: _Tax) -> None:
    tax_cli.out.parent.mkdir()
    tax_cli.out.write_text("old")
    taken = tax_cli.out.with_name("tax.rejected-1.json")  # run ids restart in another store
    taken.write_text("earlier answer")
    tax_cli.reply = _answer(60, 2)  # 2 of 62 is above the limit
    res = tax_cli.run()
    assert res.exit_code == 2 and "2 of 62" in res.output
    assert tax_cli.out.read_text() == "old" and taken.read_text() == "earlier answer"
    (new,) = [p for p in tax_cli.rejected() if p != taken]
    assert json.loads(new.read_text())["answer"] == tax_cli.reply


def test_cli_taxonomy_from_raw_costs_nothing(tax_cli: _Tax) -> None:
    path = tax_cli.refuse()
    saved = json.loads(path.read_text())
    path.write_text(json.dumps({**saved, "answer": _answer(60, 1), "usd": 0.25, "model": "m-x"}))
    res = tax_cli.run("--from-raw", str(path))
    assert res.exit_code == 0, res.output
    doc = json.loads(tax_cli.out.read_text())
    assert (doc["model"], doc["usd"], doc["items"]) == ("m-x", 0.25, 62)
    assert doc["service_refs_dropped"] == 1 and doc["service_items_assigned"] == 60
    assert "dropped=1" in res.output.splitlines()[-1]
    assert tax_cli.built == 1 and _runs(tax_cli.db) == 1  # only the refused paid call


def test_cli_taxonomy_from_raw_refused_again_writes_nothing(tax_cli: _Tax) -> None:
    path = tax_cli.refuse()
    before = path.read_bytes()
    res = tax_cli.run("--from-raw", str(path))
    assert res.exit_code == 2 and "unknown" in res.output
    assert tax_cli.rejected() == [path] and path.read_bytes() == before
    assert not tax_cli.out.exists() and tax_cli.built == 1 and _runs(tax_cli.db) == 1


def test_cli_taxonomy_from_raw_refuses_other_items(tax_cli: _Tax) -> None:
    path = tax_cli.refuse()
    tax_cli.write(list(reversed(_many_items(60))))  # same items, other refs
    res = tax_cli.run("--from-raw", str(path))
    assert res.exit_code == 2 and "items" in res.output and "unknown" not in res.output
    assert not tax_cli.out.exists()


def test_cli_taxonomy_from_raw_refuses_other_prompt_version(tax_cli: _Tax) -> None:
    path = tax_cli.refuse()
    path.write_text(json.dumps({**json.loads(path.read_text()), "prompt_version": "v0"}))
    res = tax_cli.run("--from-raw", str(path))
    assert res.exit_code == 2 and "prompt version" in res.output


@pytest.mark.parametrize(
    "change",
    [
        None,
        b"{not json",
        b"\xff\xfe",
        b"[]",
        {"answer": ...},
        {"model": 3},
        {"usd": "0.1"},
        {"usd": True},
        {"usd": float("nan")},
        {"items_sha256": ...},
    ],
)
def test_cli_taxonomy_from_raw_refuses_malformed_file(tax_cli: _Tax, change: object) -> None:
    path = tax_cli.refuse()
    if change is None:
        path.unlink()
    elif isinstance(change, bytes):
        path.write_bytes(change)
    else:
        assert isinstance(change, dict)
        doc = {**json.loads(path.read_text()), **change}
        path.write_text(json.dumps({k: v for k, v in doc.items() if v is not ...}))
    res = tax_cli.run("--from-raw", str(path))
    assert res.exit_code == 2 and "error: --from-raw" in res.output, res.output
    assert isinstance(res.exception, SystemExit) and not tax_cli.out.exists()


def test_cli_taxonomy_from_raw_refuses_families_and_own_output(tax_cli: _Tax) -> None:
    path = tax_cli.refuse()
    before = path.read_bytes()
    res = tax_cli.run("--from-raw", str(path), "--families")
    assert res.exit_code == 2 and "--families" in res.output
    tax_cli.out = path
    res = tax_cli.run("--from-raw", str(path))
    assert res.exit_code == 2 and "--out" in res.output
    assert path.read_bytes() == before and tax_cli.built == 1


def test_cli_map_still_refuses_wrong_kind_service_ref(tmp_path: Path) -> None:
    rows = _many_items(60)
    items = _items(*rows)
    (tmp_path / "items.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    (tmp_path / "tax.json").write_text(
        json.dumps({"services": {"Testing": [i.id for i in items[:61]]}, "sectors": {}})
    )
    (tmp_path / "export.jsonl").write_text("")
    args = ["capability-map", "--out", str(tmp_path / "o")]
    for name, file in (("items", "items.jsonl"), ("taxonomy", "tax.json")):
        args += [f"--{name}", str(tmp_path / file)]
    res = CliRunner().invoke(cli.app, [*args, "--export", str(tmp_path / "export.jsonl")])
    assert res.exit_code == 2 and "taxonomy does not match items" in res.output


# --- TAX-697: a service item under several service labels gets none of them ---------------------


def _two_labels(services: int, twice: int) -> dict[str, object]:
    """All ``services`` refs under one label, the first ``twice`` of them under another too."""
    doc = _answer(services, 0)
    doc["services"][1] = {"label": "Audit", "item_ids": [f"n{k}" for k in range(1, twice + 1)]}  # type: ignore[index]
    return doc


def _entries(*labels: tuple[str, list[str]]) -> dict[str, object]:
    return {"services": [{"label": k, "item_ids": v} for k, v in labels], "sectors": []}


@pytest.mark.parametrize(("services", "twice"), [(100, 1), (50, 1), (100, 2)])
def test_ambiguous_service_items_lose_every_label_up_to_limit(services: int, twice: int) -> None:
    items = _items(*_many_items(services))
    answer = _two_labels(services, twice)
    answer["sectors"] = [{"label": "Energy", "item_ids": ["n1"]}]
    cleaned, ambiguous = cm.drop_ambiguous_services(cm.resolve_refs(answer, items), items)
    assert ambiguous == twice
    tax = cm.validate_taxonomy(cleaned, items)
    assert tax["services"] == {"Testing": [i.id for i in items[twice:services]]}
    assert tax["sectors"] == {"Energy": [items[0].id]}  # the sector assignment is kept


@pytest.mark.parametrize(("services", "twice"), [(49, 1), (99, 2), (1, 1)])
def test_ambiguous_service_items_refused_above_limit(services: int, twice: int) -> None:
    items = _items(*_many_items(services))
    resolved = cm.resolve_refs(_two_labels(services, twice), items)
    with pytest.raises(cm.TaxonomyError, match=rf"{twice} of {services} .*2%"):
        cm.drop_ambiguous_services(resolved, items)


def test_item_under_three_labels_counts_once() -> None:
    items = _items(*_many_items(50))
    refs = [f"n{k}" for k in range(1, 51)]
    parsed = cm.resolve_refs(_entries(("A", refs), ("B", ["n7"]), ("C", ["n7"])), items)
    cleaned, ambiguous = cm.drop_ambiguous_services(parsed, items)
    assert ambiguous == 1
    want = [i.id for i in items[:50] if i.id != items[6].id]
    assert cm.validate_taxonomy(cleaned, items)["services"] == {"A": want}


def test_repeat_inside_one_label_is_not_ambiguous() -> None:
    items = _items(*_many_items(2))
    parsed = cm.resolve_refs(_entries(("Lab work", ["n1", "n1"]), (" lab  WORK", ["n1"])), items)
    cleaned, ambiguous = cm.drop_ambiguous_services(parsed, items)
    assert ambiguous == 0
    assert cm.validate_taxonomy(cleaned, items)["services"] == {"Lab work": [items[0].id]}


@pytest.mark.parametrize(
    ("parsed", "message"),
    [
        ([], "not an object"),
        ({"services": "x", "sectors": []}, "not a list"),
        ({"services": ["x"], "sectors": []}, "not an object"),
        ({"services": [{"label": "A"}], "sectors": []}, "needs a label"),
        (_entries(("A", ["n99"]), ("B", ["n99"])), "unknown"),
    ],
)
def test_other_defects_pass_the_ambiguity_rule_and_are_refused(
    parsed: object, message: str
) -> None:
    cleaned, ambiguous = cm.drop_ambiguous_services(cm.resolve_refs(parsed, ITEMS), ITEMS)
    assert ambiguous == 0
    with pytest.raises(cm.TaxonomyError, match=message):
        cm.validate_taxonomy(cleaned, ITEMS)


def test_cli_taxonomy_counts_ambiguous_items(tax_cli: _Tax) -> None:
    tax_cli.reply = _two_labels(60, 1)
    res = tax_cli.run()
    assert res.exit_code == 0, res.output
    doc = json.loads(tax_cli.out.read_text())
    ids = [i.id for i in _items(*_many_items(60))]
    assert doc["service_items_ambiguous"] == 1 and doc["service_items_assigned"] == 59
    assert doc["services"] == {"Testing": ids[1:60]}
    assert doc["considered"] == ids  # --extend does not ask the ambiguous item again
    assert "dropped=0 ambiguous=1 " in res.output.splitlines()[-1]
    assert tax_cli.rejected() == []


def test_cli_taxonomy_wrong_kind_and_ambiguous_have_separate_limits(tax_cli: _Tax) -> None:
    answer = _two_labels(60, 1)
    answer["services"].append({"label": "Model", "item_ids": ["n61"]})  # type: ignore[attr-defined]
    answer["services"][0]["item_ids"].append("n61")  # type: ignore[index]
    tax_cli.reply = answer
    res = tax_cli.run()  # 2 of 63 references are of the wrong kind
    assert res.exit_code == 2 and "2 of 63 references" in res.output
    answer["services"].pop()  # type: ignore[attr-defined]
    res = tax_cli.run()  # 1 of 62 references and 1 of 60 items: each within its own limit
    assert res.exit_code == 0, res.output
    doc = json.loads(tax_cli.out.read_text())
    assert (doc["service_refs_dropped"], doc["service_items_ambiguous"]) == (1, 1)
    assert "dropped=1 ambiguous=1 " in res.output.splitlines()[-1]


def test_wrong_kind_item_under_two_labels_is_dropped_not_ambiguous() -> None:
    items = _items(*_many_items(100))
    refs = [f"n{k}" for k in range(1, 102)]
    parsed = cm.resolve_refs(_entries(("A", refs), ("B", ["n101"])), items)
    cleaned, dropped = cm.drop_wrong_kind_services(parsed, items)
    assert dropped == 2 and cm.drop_ambiguous_services(cleaned, items) == (cleaned, 0)


def test_cli_taxonomy_ambiguous_above_limit_is_refused_and_kept(tax_cli: _Tax) -> None:
    tax_cli.reply = _two_labels(60, 2)
    res = tax_cli.run()
    assert res.exit_code == 2 and "2 of 60" in res.output
    (path,) = tax_cli.rejected()
    assert json.loads(path.read_text())["answer"] == tax_cli.reply and not tax_cli.out.exists()


def test_cli_taxonomy_from_raw_accepts_ambiguous_and_map_loads_it(
    tax_cli: _Tax, tmp_path: Path
) -> None:
    path = tax_cli.refuse()
    saved = json.loads(path.read_text())
    path.write_text(json.dumps({**saved, "answer": _two_labels(60, 1)}))
    res = tax_cli.run("--from-raw", str(path))
    assert res.exit_code == 0, res.output
    assert "ambiguous=1 " in res.output.splitlines()[-1] and tax_cli.built == 1
    doc = json.loads(tax_cli.out.read_text())
    assert doc["service_items_ambiguous"] == 1
    groups = {
        g: [{"label": k, "item_ids": v} for k, v in doc[g].items()] for g in ("services", "sectors")
    }
    assert cm.validate_taxonomy(groups, _items(*_many_items(60)))["services"] == doc["services"]


# --- TAX-695: the output limit fits the number of items ------------------------------------------


@pytest.mark.parametrize(("items", "limit"), [(0, 20_000), (375, 35_000), (1_563, 82_520)])
def test_taxonomy_max_tokens_grows_with_items(items: int, limit: int) -> None:
    assert cm.taxonomy_max_tokens(items) == limit


def _estimate(res) -> tuple[float, str]:  # noqa: ANN001
    """USD figure and whole text of the printed estimate line."""
    line = next(x for x in res.stdout.splitlines() if x.startswith("estimate:"))
    return float(line.split("up to ")[1].split(" USD")[0]), line


def test_cli_taxonomy_default_limit_reaches_client_and_estimate(tax_cli: _Tax) -> None:
    tax_cli.reply = _answer(60, 0)
    res = tax_cli.run()
    assert res.exit_code == 0, res.output
    assert tax_cli.max_tokens == [20_000 + 40 * 62]
    usd, line = _estimate(res)
    assert "output limit 22480 tokens" in line
    assert "warning" not in res.stderr
    same_usd, same_line = _estimate(tax_cli.run("--max-tokens", "22480"))
    assert (usd, line) == (same_usd, same_line)
    assert usd > _estimate(tax_cli.run("--max-tokens", "16000"))[0]


@pytest.mark.parametrize(
    ("value", "low"), [(256, True), (22_479, True), (22_480, False), (90_000, False)]
)
def test_cli_taxonomy_explicit_limit_is_used_unchanged(
    tax_cli: _Tax, value: int, low: bool
) -> None:
    tax_cli.reply = _answer(60, 0)
    res = tax_cli.run("--max-tokens", str(value))
    assert res.exit_code == 0, res.output
    assert tax_cli.max_tokens == [value]
    assert f"output limit {value} tokens" in _estimate(res)[1]
    warnings = [x for x in res.stderr.splitlines() if x.startswith("warning:")]
    assert len(warnings) == (1 if low else 0)
    if low:
        assert str(value) in warnings[0] and "22480" in warnings[0]


def test_cli_taxonomy_default_limit_above_cap_is_refused(tax_cli: _Tax) -> None:
    tax_cli.reply = _answer(60, 0)
    low = _estimate(tax_cli.run("--max-tokens", "16000"))[0]
    high = _estimate(tax_cli.run())[0]
    built, runs = tax_cli.built, _runs(tax_cli.db)
    assert low < high
    res = tax_cli.run("--max-usd", str((low + high) / 2))  # the old fixed limit would pass
    assert res.exit_code == 2 and "exceeds --max-usd" in res.stderr
    assert tax_cli.built == built and _runs(tax_cli.db) == runs


@pytest.mark.parametrize(("extra", "limit"), [([], 16_000), (["--max-tokens", "9000"], 9_000)])
def test_cli_taxonomy_families_limit(tax_cli: _Tax, extra: list[str], limit: int) -> None:
    tax_cli.out.parent.mkdir()
    a = cm.load_items(tax_cli.items.read_text().splitlines())[0].id
    labels = {g: dict.fromkeys(TAX[g], [a]) for g in TAX}  # --items is given, so items are checked
    tax_cli.out.write_text(json.dumps(labels))
    tax_cli.reply = {"families": [{"label": "Lab", "ids": ["s1", "s2", "c1"]}]}
    res = tax_cli.run("--families", *extra)
    assert res.exit_code == 0, res.output
    assert tax_cli.max_tokens == [limit] and "warning" not in res.stderr


# --- COLUMNS-732A1: unclear state, parent-group mark, custom groups, row filter ---------------


def test_unclear_state_square_kind_and_fill_counts() -> None:
    assert cm.UNCLEAR == "unclear"
    unclear_cell = cm.Cell("mentioned", state=cm.UNCLEAR)
    assert cm.square_state(unclear_cell) == "unclear"
    col = cm.Column(
        "services",
        "services:a",
        "Service A",
        {1: cm.Cell("yes", state="value"), 2: unclear_cell},
    )
    providers = [
        cm.Provider(1, "Alpha", domain="a.example"),
        cm.Provider(2, "Beta"),
        cm.Provider(3, "Gamma"),
    ]
    assert cm.cell_kind(col, 2, "b.example", ()) == "unclear"
    counts = cm.fill_counts([col], providers)
    assert counts == {"value_or_listed": 1, "checked_not_listed": 0, "blank": 1, "unclear": 1}
    # Legacy map without unclear cells omits "unclear" key
    legacy_col = cm.Column("services", "services:b", "Service B", {1: cm.Cell("yes")})
    legacy_counts = cm.fill_counts([legacy_col], providers)
    assert "unclear" not in legacy_counts
    assert legacy_counts == {"value_or_listed": 1, "checked_not_listed": 0, "blank": 2}


def test_parent_group_helpers_and_render_map_mark() -> None:
    assert cm.PARENT_GROUP_DETAIL == "parent_group"
    pg_cell = cm.Cell("yes", title="From parent", detail={cm.PARENT_GROUP_DETAIL: True})
    plain_cell = cm.Cell("yes", title="Direct")
    assert cm.is_parent_group(pg_cell) is True
    assert cm.is_parent_group(plain_cell) is False
    cols = [cm.Column("services", "services:a", "AlphaSvc", {1: pg_cell, 2: plain_cell})]
    providers = [cm.Provider(1, "Alpha"), cm.Provider(2, "Beta")]
    assert cm.has_parent_group(cols) is True
    assert cm.has_parent_group(cols, entity_id=1) is True
    assert cm.has_parent_group(cols, entity_id=2) is False

    page = cm.render_map(cols, providers)
    assert cm.PARENT_GROUP_MARK in page
    assert "Evidence from a parent group" in page
    assert ".pg{" in page

    plain_cols = [cm.Column("services", "services:a", "AlphaSvc", {2: plain_cell})]
    plain_page = cm.render_map(plain_cols, providers)
    assert cm.PARENT_GROUP_MARK not in plain_page
    assert ".pg{" not in plain_page


def test_custom_groups_in_render_map_and_fill() -> None:
    cols = [
        cm.Column("topic_z", "topic_z:c1", "Topic Z1", {1: cm.Cell("yes")}, family="Custom Z"),
        cm.Column("services", "services:s1", "Svc 1", {1: cm.Cell("yes")}),
        cm.Column("topic_a", "topic_a:c2", "Topic A1", {2: cm.Cell("yes")}),
    ]
    providers = [cm.Provider(1, "Alpha"), cm.Provider(2, "Beta")]

    page = cm.render_map(cols, providers, group_labels={"topic_a": "Alpha <Group>"})
    # Legacy GROUPS first ("services"), then extra groups in first-appearance order ("topic_z", "topic_a")
    pos_svc = page.index('data-group="services"')
    pos_z = page.index('data-group="topic_z"')
    pos_a = page.index('data-group="topic_a"')
    assert pos_svc < pos_z < pos_a
    assert ">Custom Z</th>" in page
    assert ">Alpha &lt;Group&gt;</th>" in page
    assert "<Group>" not in page

    # Fallback to group id when no group_labels and no family
    page_fallback = cm.render_map(cols, providers)
    assert ">topic_a</th>" in page_fallback

    f = cm.fill(cols, providers)
    groups = f["groups"]
    assert isinstance(groups, dict)
    assert list(groups.keys()) == [*cm.GROUPS, "topic_z", "topic_a"]
    assert groups["topic_z"]["value_or_listed"] == 1
    assert groups["topic_a"]["value_or_listed"] == 1

    # Legacy-only columns keep exact GROUPS keys
    f_legacy = cm.fill([cols[1]], providers)
    assert list(f_legacy["groups"].keys()) == list(cm.GROUPS)  # type: ignore[union-attr]


def test_render_map_row_filter_key() -> None:
    cols = [
        cm.Column(
            "topic_g",
            "topic_g:gate",
            "Has <Gate>",
            {
                1: cm.Cell("yes", state="value"),
                2: cm.Cell("maybe", state=cm.UNCLEAR),
                3: cm.Cell("yes", state=cm.OPERATOR),
                4: cm.Cell("no", state=cm.NOT_OFFERED),
            },
        ),
    ]
    providers = [cm.Provider(i, f"P{i}") for i in range(1, 6)]
    page = cm.render_map(cols, providers, row_filter_key="topic_g:gate")
    assert 'id="rs-topic-filter"' in page
    assert "All providers" in page
    assert "Only: Has &lt;Gate&gt;" in page
    assert "<Gate>" not in page
    # P1 (value) -> 1, P2 (unclear) -> 0, P3 (operator) -> 1, P4 (not_offered) -> 0, P5 (blank) -> 0
    rows = [line for line in page.splitlines() if line.startswith('<tr class="provider"')]
    gates = [line.split('data-gate="')[1].split('"')[0] for line in rows]
    assert gates == ["1", "0", "1", "0", "0"]

    # Empty or unknown key adds no control or attribute
    no_filter = cm.render_map(cols, providers)
    assert "rs-topic-filter" not in no_filter and "data-gate=" not in no_filter
    unknown_filter = cm.render_map(cols, providers, row_filter_key="topic_g:missing")
    assert "rs-topic-filter" not in unknown_filter and "data-gate=" not in unknown_filter
