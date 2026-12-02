"""Tests for FE-08: ``landscape compare`` (side-by-side page of 2 to 4 entities); offline."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from app import cli

EXAMPLE_SCOPE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
HOSTILE = "<script>alert('x')</script>"


def _score(entity: object, cert: float | None, terms: float | None) -> dict:
    return {
        "entity_id": entity,
        "topics": [
            {"topic_id": "certification", "score": cert, "coverage": 1.0},
            {"topic_id": "terms", "score": terms, "coverage": 0.25},
        ],
    }


def _row(entity: object, criterion: str, status: str, evidence: list[dict] | None = None) -> dict:
    return {
        "entity_id": entity,
        "criterion_id": criterion,
        "status": status,
        "confidence": 0.9,
        "rationale": f"why {HOSTILE}",
        "evidence": evidence or [],
    }


SCORES = [_score(i, i / 10, None) for i in range(1, 6)] + [_score(HOSTILE, 0.0, 0.0)]
EXPORT = [
    _row(
        1,
        "iso17100",
        "strong",
        [
            {"quote": f"q {HOSTILE}", "url": "https://example.org/c", "fetched_at": "2026-01-02"},
            {"quote": "bad link", "url": "javascript:alert(1)", "fetched_at": "2026-01-03"},
        ],
    ),
    _row(2, "iso17100", "strong"),
    _row(3, "iso17100", "silent"),
    _row(1, "public_terms", "silent"),
    _row(2, "public_terms", "silent"),
    _row(5, "public_terms", "red_flag"),
    _row(HOSTILE, "public_terms", "na"),
]


def _jsonl(path: Path, rows: list[dict]) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


def _args(tmp_path: Path, *entities: object) -> list[str]:
    scores = _jsonl(tmp_path / "s.jsonl", SCORES)
    export = _jsonl(tmp_path / "e.jsonl", EXPORT)
    args = ["compare", "--scope", str(EXAMPLE_SCOPE), "--scores", str(scores)]
    args += ["--export", str(export), "--out", str(tmp_path / "page.html")]
    for entity in entities:
        args += ["--entity", str(entity)]
    return args


def _gate(tmp_path: Path, **criteria: str) -> list[str]:
    report = {
        "version": 1,
        "overall": "fail",
        "criteria": {c: {"release": r, "reasons": []} for c, r in criteria.items()},
    }
    path = tmp_path / "gate.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    return ["--gate-report", str(path)]


def _page(tmp_path: Path, args: list[str]) -> str:
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    return (tmp_path / "page.html").read_text(encoding="utf-8")


def _criterion_row(page: str, criterion: str) -> str:
    (row,) = [r for r in page.split("<tr") if f'data-criterion="{criterion}"' in r]
    return row


def _differs(page: str) -> dict[str, str]:
    return {
        c: re.findall(r'data-differs="([^"]+)"', _criterion_row(page, c))[0]
        for c in re.findall(r'data-criterion="([^"]+)"', page)
    }


def test_columns_follow_argument_order_and_rows_rubric_order(tmp_path: Path) -> None:
    page = _page(tmp_path, _args(tmp_path, 3, 1, 2))
    assert re.findall(r'<th data-entity="([^"]+)"', page) == ["3", "1", "2"]
    assert re.findall(r'data-(?:topic|criterion)="([^"]+)"', page) == [
        "certification",
        "iso17100",
        "terms",
        "public_terms",
    ]
    cells = re.findall(r'data-status="([^"]+)"', _criterion_row(page, "iso17100"))
    assert cells == ["silent", "strong", "strong"]


def test_topic_row_shows_each_entity_score_and_coverage(tmp_path: Path) -> None:
    page = _page(tmp_path, _args(tmp_path, 3, 1))
    values = re.findall(r'<td class="topic">([^<]*)</td>', page)
    assert values == ["0.30 / 1.00", "0.10 / 1.00", "- / 0.25", "- / 0.25"]


def test_cell_has_label_colour_evidence_and_visible_question(tmp_path: Path) -> None:
    row = _criterion_row(_page(tmp_path, _args(tmp_path, 1, 3)), "iso17100")
    assert "<summary>Strong</summary>" in row and 'data-color="green"' in row
    assert "<summary>Not stated</summary>" in row and 'data-color="white"' in row
    assert "confidence: 0.9" in row and "fetched 2026-01-02" in row
    assert '<a href="https://example.org/c"' in row
    visible = re.sub(r"<[^>]*>", "", row.split("</th>")[0])
    assert "iso17100" in visible
    assert "Is the provider certified to ISO 17100" in visible


def test_missing_line_is_not_assessed_and_not_silent(tmp_path: Path) -> None:
    page = _page(tmp_path, _args(tmp_path, 3, 4))
    row = _criterion_row(page, "iso17100")
    assert row.count("not assessed") == 1
    assert re.findall(r'data-status="([^"]+)"', row) == ["silent"]
    assert _criterion_row(page, "public_terms").count("not assessed") == 2
    assert _differs(page) == {"iso17100": "true", "public_terms": "false"}


def test_differs_flag_and_only_differences(tmp_path: Path) -> None:
    args = _args(tmp_path, 1, 2)
    assert _differs(_page(tmp_path, args)) == {"iso17100": "false", "public_terms": "false"}
    page = _page(tmp_path, [*args, "--only-differences"])
    assert _differs(page) == {}
    assert re.findall(r'data-topic="([^"]+)"', page) == ["certification", "terms"]
    page = _page(tmp_path, [*_args(tmp_path, 1, 2, 3), "--only-differences"])
    # entity 3 has no public_terms line: missing differs from silent
    assert _differs(page) == {"iso17100": "true", "public_terms": "true"}
    page = _page(tmp_path, [*_args(tmp_path, 3, 4), "--only-differences"])
    assert _differs(page) == {"iso17100": "true"}


def test_hostile_text_is_escaped_and_only_http_is_linked(tmp_path: Path) -> None:
    page = _page(tmp_path, _args(tmp_path, HOSTILE, 1))
    assert "<script" not in page and "<link" not in page
    assert "q &lt;script&gt;" in page and "why &lt;script&gt;" in page
    assert 'data-entity="&lt;script&gt;' in page
    assert "javascript:alert(1)" in page
    assert re.findall(r'href="([^"]+)"', page) == ["https://example.org/c"]


def test_gate_report_labels_and_hides(tmp_path: Path) -> None:
    args = _args(tmp_path, 1, 2)
    plain = _page(tmp_path, args)
    assert "data-release" not in plain and "data-hidden-criteria" not in plain
    args += _gate(tmp_path, public_terms="experimental")
    page = _page(tmp_path, args)
    assert re.findall(r'data-criterion="([^"]+)" data-release="([^"]+)"', page) == [
        ("iso17100", "ungated"),
        ("public_terms", "experimental"),
    ]
    assert "public_terms (experimental)" in page
    hidden = _page(tmp_path, [*args, "--hide-experimental"])
    assert "public_terms" not in hidden and 'data-topic="terms"' in hidden
    assert hidden.count('data-hidden-criteria="1"') == 2
    assert hidden.count("- / 0.25 *</td>") == 2


def _fails(tmp_path: Path, args: list[str], code: int, *needles: str) -> None:
    out = tmp_path / "page.html"
    for before in (None, "previous page"):
        if before is not None:
            out.write_text(before, encoding="utf-8")
        result = CliRunner().invoke(cli.app, args)
        assert result.exit_code == code, result.output
        (line,) = result.output.strip().splitlines()
        assert line.startswith("error:")
        for needle in needles:
            assert needle in line
        assert (out.read_text(encoding="utf-8") if out.exists() else None) == before
        assert not Path(f"{out}.tmp").exists()


@pytest.mark.parametrize(
    ("entities", "needle"),
    [
        ([], "2 to 4"),
        ([1], "2 to 4"),
        ([1, 2, 3, 4, 5], "2 to 4"),
        ([1, 2, 1], "repeated entity id: 1"),
        ([1, 1], "repeated entity id: 1"),
        ([1, 99], "99"),
    ],
)
def test_bad_entity_selection_exits_2(tmp_path: Path, entities: list[int], needle: str) -> None:
    _fails(tmp_path, _args(tmp_path, *entities), 2, needle)


@pytest.mark.parametrize("option", ["--scores", "--export", "--scope", "--gate-report"])
def test_missing_input_exits_2(tmp_path: Path, option: str) -> None:
    args = [*_args(tmp_path, 1, 2), *_gate(tmp_path, iso17100="release")]
    args[args.index(option) + 1] = str(tmp_path / "nope")
    _fails(tmp_path, args, 2, "nope")


def test_bad_pack_exits_2(tmp_path: Path) -> None:
    args = _args(tmp_path, 1, 2)
    bad = tmp_path / "badscope"
    bad.mkdir()
    args[args.index("--scope") + 1] = str(bad)
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 2 and "error:" in result.output
    assert not (tmp_path / "page.html").exists()


def test_hide_experimental_without_report_exits_2(tmp_path: Path) -> None:
    _fails(tmp_path, [*_args(tmp_path, 1, 2), "--hide-experimental"], 2, "--gate-report")


@pytest.mark.parametrize("name", ["s.jsonl", "e.jsonl"])
@pytest.mark.parametrize("bad", ["{not json", "[1]"])
def test_malformed_line_exits_1(tmp_path: Path, name: str, bad: str) -> None:
    args = _args(tmp_path, 1, 2)
    with (tmp_path / name).open("a", encoding="utf-8") as handle:
        handle.write(bad + "\n")
    _fails(tmp_path, args, 1)
