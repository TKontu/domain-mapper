"""Tests for AG-07: topic cells show ``scored/applicable`` beside score / coverage."""

from __future__ import annotations

import json
from pathlib import Path

from tests.test_mosaic_release import EXAMPLE_SCOPE, EXPORT, _run


def _render(tmp_path: Path, topics: list[dict]) -> tuple[str, str]:
    scores = tmp_path / "s.jsonl"
    export = tmp_path / "e.jsonl"
    scores.write_text(json.dumps({"entity_id": 7, "topics": topics}) + "\n", encoding="utf-8")
    export.write_text("".join(json.dumps(r) + "\n" for r in EXPORT), encoding="utf-8")
    ents = tmp_path / "ents"
    args = ["mosaic", "--scope", str(EXAMPLE_SCOPE), "--scores", str(scores)]
    args += ["--export", str(export), "--out", str(tmp_path / "page.html")]
    args += ["--entity-dir", str(ents)]
    rc, out = _run(args)
    assert rc == 0, out
    (entity_page,) = list(ents.glob("*.html"))
    return (tmp_path / "page.html").read_text("utf-8"), entity_page.read_text("utf-8")


def test_counts_shown_in_mosaic_and_entity_page(tmp_path: Path) -> None:
    topics = [
        {"topic_id": "certification", "score": 1.0, "coverage": 0.5, "scored": 1, "applicable": 3},
        {"topic_id": "terms", "score": 0.5, "coverage": 1.0},
    ]
    page, entity = _render(tmp_path, topics)
    assert '<td class="topic">1.00 / 0.50 (1/3)</td>' in page
    assert '<td class="topic">0.50 / 1.00</td>' in page
    assert '<th class="topic">score / coverage (scored/applicable)</th>' in page
    assert "1.00 / 0.50 (1/3)</th>" in entity
    assert "0.50 / 1.00</th>" in entity
    assert entity.count(" (1/3)") == 1


def test_no_counts_no_parentheses(tmp_path: Path) -> None:
    topics = [
        {"topic_id": "certification", "score": 1.0, "coverage": 1.0, "scored": 1},
        {"topic_id": "terms", "score": 0.5, "coverage": 1.0},
    ]
    page, entity = _render(tmp_path, topics)
    assert '<td class="topic">1.00 / 1.00</td>' in page
    assert "1.00 / 1.00</th>" in entity
    assert " (1/" not in page and " (1/" not in entity
