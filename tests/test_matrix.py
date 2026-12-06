"""Tests for FE-09 ``landscape matrix`` (entities x offerings heatmap); offline, tmp_path only."""

from __future__ import annotations

import json
import re
import shutil
from html import escape
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from app import cli
from core.brief_store import RELATIONS

EXAMPLE_SCOPE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
HOSTILE = "<script>alert('x')</script>"
CT = "certified_translation"


def _item(relation: str = "self_delivered", offering_id: str = CT, **kw: object) -> dict:
    return {
        "offering_id": offering_id,
        "label": "item label",
        "relation": relation,
        "confidence": "medium",
        "verified": False,
        "evidence": [],
        **kw,
    }


def _line(entity: object, *items: dict, brief: int | None = 1) -> dict:
    return {"entity_id": entity, "brief_id": brief, "offerings": list(items)}


def _pack(tmp_path: Path, offerings: list[dict] | None) -> Path:
    """Copy the example pack with other offerings; ``None`` removes them and their uses."""
    scope = tmp_path / "pack"
    shutil.copytree(EXAMPLE_SCOPE, scope)
    path = scope / "rubric.yaml"
    rubric = yaml.safe_load(path.read_text(encoding="utf-8"))
    for topic in rubric["topics"]:
        for criterion in topic["criteria"]:
            criterion.pop("requires", None)
    rubric.pop("offerings")
    if offerings is not None:
        rubric["offerings"] = offerings
    path.write_text(yaml.safe_dump(rubric), encoding="utf-8")
    return scope


def _run(tmp_path: Path, lines: list[dict] | str, scope: Path = EXAMPLE_SCOPE):
    src = tmp_path / "o.jsonl"
    text = lines if isinstance(lines, str) else "".join(json.dumps(x) + "\n" for x in lines)
    src.write_text(text, encoding="utf-8")
    args = ["matrix", "--scope", str(scope), "--offerings", str(src)]
    return CliRunner().invoke(cli.app, [*args, "--out", str(tmp_path / "m.html")])


def _page(tmp_path: Path, lines: list[dict], scope: Path = EXAMPLE_SCOPE) -> str:
    result = _run(tmp_path, lines, scope)
    assert result.exit_code == 0, result.output
    return (tmp_path / "m.html").read_text(encoding="utf-8")


def _cells(page: str) -> list[str]:
    return re.findall(r'<td class="cell.*?</td>', page, flags=re.S)


def test_colour_map_covers_every_relation_with_distinct_colours() -> None:
    from app.matrix import RELATION_COLORS

    assert tuple(RELATION_COLORS) == RELATIONS
    assert len(set(RELATION_COLORS.values())) == len(RELATIONS)


@pytest.mark.parametrize("relation", RELATIONS)
def test_each_relation_is_visible_text_coloured_and_in_legend(tmp_path, relation) -> None:
    from app.matrix import RELATION_COLORS

    page = _page(tmp_path, [_line(1, _item(relation))])
    (cell,) = _cells(page)
    assert f'data-relation="{relation}"' in cell
    assert f"background:{RELATION_COLORS[relation]}" in cell
    assert f"<summary>{relation}</summary>" in cell
    legend = page[page.index('class="legend"') : page.index("<table")]
    for name in RELATIONS:
        assert f"background:{RELATION_COLORS[name]}" in legend
        assert name in legend


def test_rows_in_file_order_columns_in_pack_order(tmp_path) -> None:
    offerings = [
        {"id": "zeta", "label": "Zeta & co", "definition": 'does "z"'},
        {"id": "alpha", "label": "Alpha", "definition": "does a"},
    ]
    scope = _pack(tmp_path, offerings)
    page = _page(tmp_path, [_line(9, _item("resold", "alpha")), _line(2)], scope)
    assert re.findall(r'<tr data-entity="([^"]+)"', page) == ["9", "2"]
    head = page[page.index("<thead") : page.index("</thead>")]
    assert re.findall(r'data-offering="([^"]+)"', head) == ["zeta", "alpha"]
    assert 'title="does &quot;z&quot;"' in head
    assert "Zeta &amp; co" in head
    first = _cells(page)[:2]
    assert "not listed" in first[0]
    assert 'data-relation="resold"' in first[1]


def test_not_listed_and_not_inventoried_are_distinct(tmp_path) -> None:
    page = _page(tmp_path, [_line(1), _line(2, brief=None)])
    listed, inventoried = _cells(page)
    assert "not listed" in listed and "not inventoried" not in listed
    assert "not inventoried" in inventoried and "not listed" not in inventoried
    assert "data-relation" not in listed + inventoried
    assert "does not offer" not in page


def test_several_items_take_first_relation_and_list_all(tmp_path) -> None:
    items = [_item("unclear", label="one"), _item("resold", label="two")]
    (cell,) = _cells(_page(tmp_path, [_line(1, *items)]))
    assert re.findall(r'data-relation="([^"]+)"', cell) == ["resold"]
    assert "<summary>resold" in cell
    assert cell.index("one") < cell.index("two")
    assert "relation: unclear" in cell and "relation: resold" in cell


def test_summary_counts_self_delivered_over_inventoried(tmp_path) -> None:
    page = _page(
        tmp_path,
        [
            _line(1, _item(), _item("unclear")),
            _line(2, _item("resold")),
            _line(3),
            _line(4, brief=None),
        ],
    )
    summary = page[page.index('<tr class="summary"') :]
    assert "1 / 3" in summary


def test_undeclared_offerings_are_counted_not_drawn(tmp_path) -> None:
    items = [_item(offering_id="gone"), _item(offering_id="gone"), _item()]
    page = _page(tmp_path, [_line(1, *items), _line(2, _item(offering_id="other"))])
    assert "gone" not in page
    assert 'data-left-out="3"' in page
    assert len(_cells(page)) == 2


def test_popup_evidence_verifier_state_and_links(tmp_path) -> None:
    evidence = [
        {"quote": "q1", "url": "https://example.org/a", "fetched_at": "2026-01-02"},
        {"quote": "q2", "url": "javascript:alert(1)", "fetched_at": None},
        {"quote": "q3", "url": None, "fetched_at": None},
    ]
    page = _page(
        tmp_path,
        [_line(1, _item(evidence=evidence)), _line(2, _item(verified=True))],
    )
    unverified, verified = _cells(page)
    assert "<details>" in unverified
    assert "item label" in unverified and "confidence: medium" in unverified
    assert '<a href="https://example.org/a"' in unverified and "2026-01-02" in unverified
    assert unverified.count("<li>") == 3
    assert "href=" not in unverified.split("q2")[1]
    assert "verifier not run" in unverified
    assert "verifier not run" not in verified


def test_hostile_text_is_escaped_and_page_is_self_contained(tmp_path) -> None:
    evidence = [{"quote": HOSTILE, "url": f"https://e.org/{HOSTILE}", "fetched_at": HOSTILE}]
    item = _item(label=HOSTILE, confidence=HOSTILE, evidence=evidence)
    page = _page(tmp_path, [_line(HOSTILE, item)])
    assert "<script" not in page
    assert escape(HOSTILE, quote=True) in page
    assert "<link" not in page and "src=" not in page


def test_empty_input_draws_header_and_zero_summary(tmp_path) -> None:
    page = _page(tmp_path, [])
    assert _cells(page) == []
    assert "0 / 0" in page


def _assert_failed(tmp_path: Path, result, code: int) -> None:
    assert result.exit_code == code, result.output
    assert result.stderr.startswith("error: ")
    assert len(result.stderr.splitlines()) == 1
    assert (tmp_path / "m.html").read_text(encoding="utf-8") == "old"
    assert not (tmp_path / "m.html.tmp").exists()


@pytest.mark.parametrize(
    "text",
    [
        '{"entity_id": 1',
        "[1]",
        '{"entity_id": 1}',
        json.dumps(_line(1, _item("no_such_relation"))),
        json.dumps({"entity_id": 1, "brief_id": 1, "offerings": ["x"]}),
        json.dumps(_line(1, _item(evidence=["x"]))),
        json.dumps(_line(1, _item(), brief=None)),
    ],
)
def test_malformed_line_exits_1_and_keeps_output(tmp_path, text) -> None:
    (tmp_path / "m.html").write_text("old", encoding="utf-8")
    good = json.dumps(_line(1, _item())) + "\n"
    _assert_failed(tmp_path, _run(tmp_path, good + text + "\n"), 1)


def test_pack_without_offerings_bad_pack_and_missing_scope_exit_2(tmp_path) -> None:
    (tmp_path / "m.html").write_text("old", encoding="utf-8")
    bad = tmp_path / "bad"
    bad.mkdir()
    for scope in (_pack(tmp_path, None), bad, tmp_path / "none"):
        _assert_failed(tmp_path, _run(tmp_path, [_line(1)], scope), 2)


def test_missing_input_exits_2(tmp_path) -> None:
    (tmp_path / "m.html").write_text("old", encoding="utf-8")
    args = ["matrix", "--scope", str(EXAMPLE_SCOPE), "--offerings", str(tmp_path / "none")]
    result = CliRunner().invoke(cli.app, [*args, "--out", str(tmp_path / "m.html")])
    _assert_failed(tmp_path, result, 2)


def test_unwritable_output_exits_2(tmp_path) -> None:
    src = tmp_path / "o.jsonl"
    src.write_text("", encoding="utf-8")
    out = tmp_path / "missing" / "m.html"
    args = ["matrix", "--scope", str(EXAMPLE_SCOPE), "--offerings", str(src), "--out", str(out)]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 2
    assert "cannot write" in result.stderr
    assert not out.exists()


def test_matrix_reads_no_settings_or_database(tmp_path, monkeypatch) -> None:
    def forbidden(*args, **kwargs):
        raise AssertionError("matrix must stay offline")

    monkeypatch.setattr(cli, "load_settings", forbidden)
    monkeypatch.setattr(cli, "_open_engine", forbidden)
    _page(tmp_path, [_line(1, _item())])


def test_header_shows_disclosure_rate_listed_over_inventoried(tmp_path) -> None:
    # CE-01: entity 1 and 2 list CT, entity 3 does not, entity 4 has no inventory (left out)
    page = _page(
        tmp_path,
        [_line(1, _item()), _line(2, _item("resold")), _line(3), _line(4, brief=None)],
    )
    rates = re.findall(
        r'<th data-offering="([^"]+)"[^>]*>[^<]*\s*<br><span data-disclosure="([^"]+)"', page
    )
    assert dict(rates)[CT] == "0.67"
    assert all(rate == "0.00" for offering, rate in rates if offering != CT)


def test_header_rate_without_inventories_is_dash(tmp_path) -> None:
    page = _page(tmp_path, [_line(1, brief=None)])
    assert 'data-disclosure="-"' in page
