"""Tests for scripts/devlog_metrics.py (DEVLOG-743)."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from scripts import devlog_metrics as dm

ROOT = Path(__file__).resolve().parents[1]
NORTH_STAR_PATH = ROOT / "docs" / "metrics" / "north-star.json"
TODO_PATH = ROOT / "todo.md"


def _valid_north_star_payload() -> dict[str, object]:
    return {
        "metric": "Verified grounded map-cell fill %",
        "target_pct": 70,
        "basis": "LLM-built, no expert",
        "updated": "2026-12-15",
        "coverage": {
            "entities_total": 23,
            "core_entities": 8,
            "entities_with_known_cell": 17,
        },
        "slices": [
            {
                "id": "delivered_overall",
                "label": "Delivered map (overall)",
                "filled": 346,
                "total": 1541,
                "entities": 23,
                "source_ref": "docs/runs/M1-CLOSE-2.md",
            },
            {
                "id": "delivered_core",
                "label": "Delivered map (core)",
                "filled": 172,
                "total": 536,
                "entities": 8,
                "source_ref": "docs/runs/COLUMNS-731.md",
            },
        ],
    }


class TestLoadNorthStar:
    def test_loads_tracked_north_star_json(self) -> None:
        data = dm.load_north_star(NORTH_STAR_PATH)
        assert data.target_pct == 70
        assert "LLM-built, no expert" in data.basis
        assert data.coverage.entities_total == 23
        assert data.coverage.core_entities == 8
        assert data.coverage.entities_with_known_cell == 17
        by_label = {s.label: (s.filled, s.total, s.source_ref) for s in data.slices}
        assert by_label == {
            "Delivered map (overall)": (346, 1541, "docs/runs/M1-CLOSE-2.md"),
            "Delivered map (core)": (172, 536, "docs/runs/COLUMNS-731.md"),
            "Proposed columns (overall)": (99, 437, "docs/runs/COLUMNS-731.md"),
            "Proposed columns (core)": (61, 152, "docs/runs/COLUMNS-731.md"),
        }

    @pytest.mark.parametrize(
        "mutator",
        [
            lambda d: d.pop("target_pct"),
            lambda d: d.pop("basis"),
            lambda d: d.pop("coverage"),
            lambda d: d.pop("slices"),
            lambda d: d.__setitem__("target_pct", 0),
            lambda d: d.__setitem__("target_pct", 101),
            lambda d: d.__setitem__("target_pct", True),
            lambda d: d.__setitem__("slices", []),
            lambda d: d["slices"][0].__setitem__("filled", -1),
            lambda d: d["slices"][0].__setitem__("total", 0),
            lambda d: d["slices"][0].__setitem__("filled", 2000),
            lambda d: d["slices"][0].__setitem__("entities", 0),
            lambda d: d["coverage"].__setitem__("entities_total", 0),
            lambda d: d["coverage"].__setitem__("core_entities", -1),
            lambda d: d["coverage"].__setitem__("core_entities", 24),
            lambda d: d["coverage"].__setitem__("entities_with_known_cell", 24),
        ],
    )
    def test_rejects_invalid_payloads(self, tmp_path: Path, mutator: object) -> None:
        payload = _valid_north_star_payload()
        assert callable(mutator)
        mutator(payload)
        path = tmp_path / "bad.json"
        path.write_text(json.dumps(payload), encoding="utf-8")
        with pytest.raises(ValueError):
            dm.load_north_star(path)


class TestTodoParsingAndHistory:
    def test_parse_todo_counts_and_keys(self) -> None:
        md = "\n".join(
            [
                "# TODO",
                "- [x] **CRAWL-742** Redirect probe done",
                "- [X] **LG-742** Leak check done",
                "- [ ] **DEVLOG-743** Devlog metrics open",
                "- [ ] **(D)** Operator decision item",
                "- [x] Plain checklist item without id",
                "```markdown",
                "- [ ] Ignored checkbox inside code fence",
                "```",
            ]
        )
        counts = dm.parse_todo_counts(md)
        assert counts == dm.TodoCounts(open=2, closed=3, total=5)
        items = dm.parse_todo_items(md)
        assert items["CRAWL-742"] is True
        assert items["LG-742"] is True
        assert items["DEVLOG-743"] is False
        assert len(items) == 5

    def test_collect_todo_history_computes_deltas(self, tmp_path: Path) -> None:
        day1 = "\n".join(
            [
                "- [x] **AA-01** Done day 1",
                "- [ ] **AA-02** Open day 1",
                "- [ ] **AA-03** Open day 1",
            ]
        )
        day2 = "\n".join(
            [
                "- [x] **AA-01** Done day 1",
                "- [x] **AA-02** Closed on day 2",
                "- [ ] **AA-03** Still open",
                "- [ ] **AA-04** Added open on day 2",
            ]
        )
        day3 = "\n".join(
            [
                "- [x] **AA-01** Done day 1",
                "- [x] **AA-02** Closed on day 2",
                "- [x] **AA-03** Closed on day 3",
                "- [ ] **AA-04** Still open",
                "- [x] **AA-05** Added and closed on day 3",
                "- [ ] **AA-06** Added open on day 3",
            ]
        )

        def fake_reader(repo: Path, todo_rel: str, max_snapshots: int) -> list[tuple[str, str]]:
            assert repo == tmp_path
            assert todo_rel == "todo.md"
            assert max_snapshots == 3
            return [
                ("2026-12-13", day1),
                ("2026-12-14", day2),
                ("2026-12-15", day3),
            ]

        history = dm.collect_todo_history(tmp_path, max_periods=2, snapshot_reader=fake_reader)
        assert history == [
            dm.PeriodDelta(
                period="2026-12-14",
                open=2,
                closed=2,
                total=4,
                added=1,
                newly_closed=1,
            ),
            dm.PeriodDelta(
                period="2026-12-15",
                open=2,
                closed=4,
                total=6,
                added=2,
                newly_closed=2,
            ),
        ]

    def test_collect_todo_history_degrades_on_single_and_empty(self, tmp_path: Path) -> None:
        empty = dm.collect_todo_history(tmp_path, snapshot_reader=lambda *_: [])
        assert empty == []

        single = dm.collect_todo_history(
            tmp_path,
            snapshot_reader=lambda *_: [("2026-12-15", "- [ ] **A-01** Open\n- [x] **A-02** Done")],
        )
        assert single == [
            dm.PeriodDelta(
                period="2026-12-15",
                open=1,
                closed=1,
                total=2,
                added=0,
                newly_closed=0,
            )
        ]

    def test_collect_todo_history_degrades_outside_git_repo(self, tmp_path: Path) -> None:
        assert dm.collect_todo_history(tmp_path) == []


class TestSvgAndSectionRendering:
    def test_north_star_svg_is_valid_xml_with_target_and_basis(self) -> None:
        data = dm.load_north_star(NORTH_STAR_PATH)
        svg = dm.render_north_star_svg(data)
        root = ET.fromstring(svg)
        assert root.tag == "svg"
        assert root.attrib.get("role") == "img"
        assert "70%" in svg
        assert "22.5% (346/1,541)" in svg
        assert "32.1% (172/536)" in svg
        assert "22.7% (99/437)" in svg
        assert "40.1% (61/152)" in svg
        assert "17/23" in svg
        assert "8 core" in svg
        assert "LLM-built, no expert" in svg

    def test_backlog_svg_is_valid_xml_with_counts_and_periods(self) -> None:
        current = dm.TodoCounts(open=42, closed=158, total=200)
        history = [
            dm.PeriodDelta("2026-12-14", open=45, closed=153, total=198, added=3, newly_closed=4),
            dm.PeriodDelta("2026-12-15", open=42, closed=158, total=200, added=2, newly_closed=5),
        ]
        svg = dm.render_backlog_svg(current, history)
        root = ET.fromstring(svg)
        assert root.tag == "svg"
        assert root.attrib.get("role") == "img"
        assert "42 open" in svg
        assert "158 closed" in svg
        assert "200 total" in svg
        assert "12-14" in svg
        assert "12-15" in svg

    def test_backlog_svg_handles_empty_history(self) -> None:
        svg = dm.render_backlog_svg(dm.TodoCounts(open=1, closed=2, total=3), [])
        root = ET.fromstring(svg)
        assert root.tag == "svg"

    def test_metrics_section_has_no_external_urls_scripts_or_forbidden_metrics(self) -> None:
        data = dm.load_north_star(NORTH_STAR_PATH)
        current = dm.TodoCounts(open=42, closed=158, total=200)
        history = [
            dm.PeriodDelta("2026-12-15", open=42, closed=158, total=200, added=2, newly_closed=5),
        ]
        section = dm.render_metrics_section(
            data, current, history, updated_utc="2026-12-15 17:00 UTC"
        )
        assert section.startswith(dm.METRICS_START)
        assert section.endswith(dm.METRICS_END)
        assert 'id="devlog-metrics"' in section
        assert "prefers-color-scheme: dark" in section
        assert "2026-12-15 17:00 UTC" in section

        # Zero external URLs (no CDN) and zero <script>
        lowered = section.lower()
        assert "http://" not in lowered
        assert "https://" not in lowered
        assert "//" not in section
        assert "<script" not in lowered

        # Strictly NO CI/PR/commit/test-count metrics
        forbidden = [
            r"\bci\b",
            r"\bpr\b",
            r"\bprs\b",
            r"pull request",
            r"\bcommit",
            r"\bpytest\b",
            r"test count",
            r"tests? passed",
        ]
        for pattern in forbidden:
            assert not re.search(pattern, lowered), f"Forbidden metric term matched: {pattern}"


class TestUpdateDevlogHtml:
    def test_inserts_before_first_article_and_updates_idempotently(self) -> None:
        original = (
            "<!doctype html><html><body><main>\n"
            "  <h1>domain-mapper</h1>\n"
            "  <p>Intro</p>\n"
            '  <article id="r742"><h2>Entry</h2></article>\n'
            "</main></body></html>\n"
        )
        sec1 = f'{dm.METRICS_START}\n<section id="devlog-metrics">v1</section>\n{dm.METRICS_END}'
        updated1 = dm.update_devlog_html(original, sec1)
        assert updated1.index(dm.METRICS_START) < updated1.index('<article id="r742">')
        assert '<article id="r742"><h2>Entry</h2></article>' in updated1
        assert updated1.count(dm.METRICS_START) == 1

        sec2 = f'{dm.METRICS_START}\n<section id="devlog-metrics">v2</section>\n{dm.METRICS_END}'
        updated2 = dm.update_devlog_html(updated1, sec2)
        assert "v2" in updated2
        assert "v1" not in updated2
        assert updated2.count(dm.METRICS_START) == 1
        assert updated2.count(dm.METRICS_END) == 1
        assert '<article id="r742"><h2>Entry</h2></article>' in updated2

        # Exact idempotence on repeat update with identical section
        assert dm.update_devlog_html(updated2, sec2) == updated2

    def test_inserts_before_closing_main_when_no_article(self) -> None:
        original = "<html><body><main><h1>Log</h1></main></body></html>"
        sec = f'{dm.METRICS_START}\n<section id="devlog-metrics">ok</section>\n{dm.METRICS_END}'
        updated = dm.update_devlog_html(original, sec)
        assert updated.index(dm.METRICS_START) < updated.index("</main>")

    def test_raises_on_missing_insertion_point(self) -> None:
        sec = f'{dm.METRICS_START}\n<section id="devlog-metrics">ok</section>\n{dm.METRICS_END}'
        with pytest.raises(ValueError):
            dm.update_devlog_html("<html><body><div>No main</div></body></html>", sec)


class TestCliSmoke:
    def test_cli_updates_temp_html_from_real_repo_files(self, tmp_path: Path) -> None:
        target = tmp_path / "index.html"
        target.write_text(
            "<!doctype html><html><body><main>\n"
            "  <h1>domain-mapper</h1>\n"
            '  <article id="first"><p>Keep me</p></article>\n'
            "</main></body></html>\n",
            encoding="utf-8",
        )
        rc = dm.main(
            [
                "--repo",
                str(ROOT),
                "--north-star",
                str(NORTH_STAR_PATH),
                "--todo",
                str(TODO_PATH),
                "--periods",
                "5",
                "--update-html",
                str(target),
                "--updated-utc",
                "2026-12-15 17:30 UTC",
            ]
        )
        assert rc == 0
        out = target.read_text(encoding="utf-8")
        assert dm.METRICS_START in out
        assert dm.METRICS_END in out
        assert '<article id="first"><p>Keep me</p></article>' in out
        assert "70%" in out
        assert "LLM-built, no expert" in out
        assert "2026-12-15 17:30 UTC" in out
