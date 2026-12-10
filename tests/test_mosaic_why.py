"""Tests for XP-307: mosaic and entity pages say why a cell has no status; offline."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from app import cli
from app.compare import render_compare
from app.mosaic import ABSTAIN_WORDS, entity_slug, render_entity_page, render_mosaic
from core import assess_staged
from core.scope_pack import load_scope_pack

EXAMPLE_SCOPE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
HOSTILE = '"><script>alert(1)</script>'


def _score(entity: int, status: str | None, *segments: str, layers: tuple[str, ...] = ()) -> dict:
    line = {"entity_id": entity, "segments": list(segments), "layers": list(layers), "topics": []}
    return line if status is None else {**line, "entity_status": status}


def _row(entity: int, criterion: str, status: str, **extra: object) -> dict:
    return {"entity_id": entity, "criterion_id": criterion, "status": status, **extra}


# Criteria of the example pack: iso17100 (agency only), public_terms (both segments).
SCORES = [
    _score(1, "in_scope", "agency", layers=("home",)),
    _score(2, "in_scope", "freelancer_network", layers=("home",)),
    _score(3, "out_of_scope", "agency"),
    _score(4, "in_scope", "agency"),
    _score(5, "in_scope", "agency"),
]
EXPORT = [
    _row(1, "iso17100", "strong", abstain_reason=None),
    _row(1, "public_terms", "silent", abstain_reason="not_addressed"),
    _row(4, "iso17100", "silent", abstain_reason=None),
    _row(4, "public_terms", "silent", abstain_reason="later_reason"),
    # a gate ceiling keeps its reason on a row that has a status: not a silent cell
    _row(5, "iso17100", "weak", abstain_reason="not_in_inventory"),
]
# (entity, criterion) -> (data-why, data-abstain-reason, visible text)
EXPECTED = {
    ("1", "iso17100"): ("assessed", None, "Strong"),
    ("1", "public_terms"): ("silent", "not_addressed", ABSTAIN_WORDS["not_addressed"]),
    ("2", "iso17100"): ("not_applicable", None, "criterion not applicable"),
    ("2", "public_terms"): ("not_run", None, "not run"),
    ("3", "iso17100"): ("out_of_scope", None, "entity out of scope"),
    ("3", "public_terms"): ("out_of_scope", None, "entity out of scope"),
    ("4", "iso17100"): ("silent_not_recorded", None, "reason not recorded"),
    ("4", "public_terms"): ("silent", "later_reason", "later_reason"),
    ("5", "iso17100"): ("assessed", None, "Weak"),
    ("5", "public_terms"): ("not_run", None, "not run"),
}
CRITERIA = ["iso17100", "public_terms"]


def _cells(html: str) -> list[tuple[str, str | None, str]]:
    """(data-why, data-abstain-reason, text visible without opening the cell) per cell."""
    found = []
    for attrs, body in re.findall(r'<td( class="cell[^>]*)>(.*?)</td>', html, re.S):
        why = re.search(r'data-why="([^"]*)"', attrs)
        reason = re.search(r'data-abstain-reason="([^"]*)"', attrs)
        assert why is not None, attrs
        summary = re.search(r"<summary>(.*?)</summary>", body, re.S)
        text = re.sub(r"<[^>]+>", " ", summary.group(1) if summary else body).strip()
        found.append((why.group(1), reason.group(1) if reason else None, text))
    return found


def _by_entity(page: str) -> dict[tuple[str, str], tuple[str, str | None, str]]:
    got = {}
    for part in page.split('<tr data-entity="')[1:]:
        entity = part.split('"')[0]
        got.update({(entity, c): x for c, x in zip(CRITERIA, _cells(part), strict=True)})
    return got


def _legend(page: str) -> dict[tuple[str, str | None], int]:
    out: dict[tuple[str, str | None], int] = {}
    for kind, reason, count, text in re.findall(
        r'<li data-legend="([^"]+)"(?: data-legend-reason="([^"]*)")? data-count="(\d+)">(.*?)</li>',
        page,
    ):
        assert text.endswith(f": {count}")
        out[(kind, reason or None)] = int(count)
    return out


def _counted(cells: list[tuple[str, str | None, str]]) -> dict[tuple[str, str | None], int]:
    out: dict[tuple[str, str | None], int] = {}
    for why, reason, _ in cells:
        out[(why, reason)] = out.get((why, reason), 0) + 1
    return out


def _assert_matches(got: dict, expected: dict) -> None:
    assert got.keys() == expected.keys()
    for key, (why, reason, text) in expected.items():
        assert got[key][:2] == (why, reason), key
        assert text in got[key][2], key


def test_every_class_is_told_apart_by_attribute_and_text() -> None:
    page = render_mosaic(load_scope_pack(EXAMPLE_SCOPE), iter(SCORES), iter(EXPORT))
    got = _by_entity(page)
    _assert_matches(got, EXPECTED)
    texts = {}
    for why, reason, text in got.values():
        if why != "assessed":
            texts.setdefault((why, reason), set()).add(text)
    assert all(len(t) == 1 for t in texts.values())
    assert len({next(iter(t)) for t in texts.values()}) == len(texts) == 6


def test_legend_counts_each_class() -> None:
    page = render_mosaic(load_scope_pack(EXAMPLE_SCOPE), iter(SCORES), iter(EXPORT))
    assert _legend(page) == {
        ("assessed", None): 2,
        ("silent", "later_reason"): 1,
        ("silent", "not_addressed"): 1,
        ("silent_not_recorded", None): 1,
        ("out_of_scope", None): 2,
        ("not_applicable", None): 1,
        ("not_run", None): 2,
    }


@pytest.mark.parametrize("line", SCORES, ids=lambda s: str(s["entity_id"]))
def test_entity_page_shows_the_same_classes_and_its_own_legend(line: dict) -> None:
    entity = str(line["entity_id"])
    rows = {r["criterion_id"]: r for r in EXPORT if str(r["entity_id"]) == entity}
    page = render_entity_page(load_scope_pack(EXAMPLE_SCOPE), line, rows, "../p.html")
    cells = _cells(page)
    _assert_matches(
        {(entity, c): x for c, x in zip(CRITERIA, cells, strict=True)},
        {k: v for k, v in EXPECTED.items() if k[0] == entity},
    )
    assert _legend(page) == _counted(cells)


def test_old_files_say_not_recorded_and_never_out_of_scope() -> None:
    pack = load_scope_pack(EXAMPLE_SCOPE)
    scores = [{k: v for k, v in s.items() if k != "entity_status"} for s in SCORES]
    export = [{k: v for k, v in r.items() if k != "abstain_reason"} for r in EXPORT]
    pages = [render_mosaic(pack, scores, export)]
    for s in scores:
        rows = {r["criterion_id"]: r for r in export if r["entity_id"] == s["entity_id"]}
        pages.append(render_entity_page(pack, s, rows, "../p.html"))
    for page in pages:
        assert "out of scope" not in page and "out_of_scope" not in page
        for why, reason, text in _cells(page):
            assert why in {"assessed", "silent_not_recorded", "unassessed_not_recorded"}
            assert reason is None
            assert why == "assessed" or "reason not recorded" in text
    assert _legend(pages[0]) == {
        ("assessed", None): 2,
        ("silent_not_recorded", None): 3,
        ("unassessed_not_recorded", None): 5,
    }


def test_scores_line_without_segments_is_not_called_not_applicable() -> None:
    line = {"entity_id": 1, "entity_status": "in_scope", "topics": []}
    page = render_mosaic(load_scope_pack(EXAMPLE_SCOPE), [line], [])
    assert {c[0] for c in _cells(page)} == {"unassessed_not_recorded"}


def test_hostile_reason_is_escaped() -> None:
    pack = load_scope_pack(EXAMPLE_SCOPE)
    row = _row(1, "iso17100", "silent", abstain_reason=HOSTILE)
    for page in (
        render_mosaic(pack, SCORES[:1], [row]),
        render_entity_page(pack, SCORES[0], {"iso17100": row}, "../p.html"),
    ):
        assert "<script" not in page
        escaped = "&quot;&gt;&lt;script&gt;alert(1)&lt;/script&gt;"
        assert f'data-abstain-reason="{escaped}"' in page
        assert f'data-legend-reason="{escaped}"' in page


def test_every_stored_reason_has_words() -> None:
    stored = {
        assess_staged.NO_PAGES,
        assess_staged.NOT_A_PROVIDER,
        assess_staged.NOT_IN_INVENTORY,
        assess_staged.NOT_SELF_DELIVERED,
        assess_staged.WEAK_DELIVERY_EVIDENCE,
        assess_staged.NOT_ADDRESSED,
        assess_staged.VERIFIER_DOWNGRADE,
        assess_staged.SUBJECT_NOT_DIRECT,
    }
    assert set(ABSTAIN_WORDS) == stored
    assert len(set(ABSTAIN_WORDS.values())) == len(stored)


def test_compare_page_is_not_changed() -> None:
    page = render_compare(load_scope_pack(EXAMPLE_SCOPE), ["1", "4"], SCORES, EXPORT)
    assert "data-why" not in page and "data-legend" not in page


@pytest.mark.parametrize(
    ("flags", "entities", "criteria"),
    [
        (["--segment", "freelancer_network"], ["2"], CRITERIA),
        (["--layer", "home"], ["1", "2"], CRITERIA),
        (["--hide-experimental"], ["1", "2", "3", "4", "5"], ["iso17100"]),
        (["--hide-experimental", "--layer", "home"], ["1", "2"], ["iso17100"]),
    ],
)
def test_filters_and_hidden_criteria_limit_the_legend(
    tmp_path: Path, flags: list[str], entities: list[str], criteria: list[str]
) -> None:
    scores, export, gate = (tmp_path / n for n in ("s.jsonl", "e.jsonl", "g.json"))
    scores.write_text("".join(json.dumps(r) + "\n" for r in SCORES), encoding="utf-8")
    export.write_text("".join(json.dumps(r) + "\n" for r in EXPORT), encoding="utf-8")
    releases = {"iso17100": "release", "public_terms": "experimental"}
    gate.write_text(
        json.dumps(
            {
                "version": 1,
                "overall": "fail",
                "criteria": {c: {"release": r, "reasons": []} for c, r in releases.items()},
            }
        ),
        encoding="utf-8",
    )
    out, ents = tmp_path / "page.html", tmp_path / "ents"
    args = ["mosaic", "--scope", str(EXAMPLE_SCOPE), "--scores", str(scores)]
    args += ["--export", str(export), "--out", str(out), "--entity-dir", str(ents)]
    result = CliRunner().invoke(cli.app, [*args, "--gate-report", str(gate), *flags])
    assert result.exit_code == 0, result.output
    page = out.read_text(encoding="utf-8")
    want = [EXPECTED[(e, c)] for e in entities for c in criteria]
    assert [c[:2] for c in _cells(page)] == [w[:2] for w in want]
    assert _legend(page) == _counted(want)
    assert sorted(p.name for p in ents.iterdir()) == sorted(
        f"{entity_slug(e)}.html" for e in entities
    )
    for e in entities:
        text = (ents / f"{entity_slug(e)}.html").read_text(encoding="utf-8")
        assert _legend(text) == _counted([EXPECTED[(e, c)] for c in criteria])


def test_not_in_inventory_says_question_not_asked() -> None:
    words = ABSTAIN_WORDS[assess_staged.NOT_IN_INVENTORY]
    assert words.startswith("question not asked")
    assert "not found" not in words


def test_presence_not_stated_cell_is_silent_not_evidenced() -> None:
    """PA-01: a presence ``not_stated`` row renders as a no-claim cell, never ``evidenced``."""
    from tests.presence_pack import presence_pack

    rows = [
        _row(1, "offers_certified_translation", "not_stated", abstain_reason="not_addressed"),
        _row(4, "offers_certified_translation", "stated", abstain_reason=None),
    ]
    page = render_mosaic(presence_pack(), iter(SCORES), iter(rows))
    cells = re.findall(r'<td class="cell[^>]*data-status="(\w+)"[^>]*>', page)
    tags = {
        m.group(1): m.group(0)
        for m in re.finditer(r'<td class="cell[^>]*data-status="(\w+)"[^>]*>', page)
    }
    assert set(cells) >= {"not_stated", "stated"}
    assert 'data-why="silent"' in tags["not_stated"]
    assert 'data-cell-state="not_stated"' in tags["not_stated"]
    assert 'data-cell-state="evidenced"' in tags["stated"]
