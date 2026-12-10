"""CAPMAP-PAGE-594: capability map registered as a review-server page (synthetic fixture)."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from app import cli, review_server
from core import capability_map as cm
from tests.test_capability_map import REG_OK, _write_items


def _example_root(tmp_path: Path) -> Path:
    """A review root shaped like a rendered ``_example`` review: mosaic + two entity pages."""
    root = tmp_path / "review"
    pages = root / "pages"
    pages.mkdir(parents=True)
    (pages / "mosaic.html").write_text("<html><body><h1>mosaic</h1></body></html>")
    for eid in (1, 2):
        (pages / f"{eid}-ab.html").write_text(f"<html><body><h1>entity {eid}</h1></body></html>")
    index = {"1-ab": "entity 1", "2-ab": "entity 2", "mosaic": "mosaic"}
    (root / "pages.json").write_text(json.dumps(index))
    return root


def _run(tmp_path: Path, root: Path) -> None:
    items = _write_items(tmp_path / "items.jsonl")
    s1, s2, _ = (i.id for i in items)
    (tmp_path / "tax.json").write_text(json.dumps({"services": {"Failure analysis": [s1, s2]}}))
    rows = [{"entity_id": 1, "criterion_id": "c1", "facts": {}, "register": REG_OK}]
    (tmp_path / "export.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    res = CliRunner().invoke(
        cli.app, ["capability-map", "--items", str(tmp_path / "items.jsonl"),
                  "--taxonomy", str(tmp_path / "tax.json"), "--export",
                  str(tmp_path / "export.jsonl"), "--out", str(root),
                  "--entity-pages", str(root / "pages")],
    )  # fmt: skip
    assert res.exit_code == 0, res.output


def test_map_registered_first_with_title(tmp_path: Path) -> None:
    root = _example_root(tmp_path)
    _run(tmp_path, root)
    _run(tmp_path, root)  # idempotent
    index = json.loads((root / "pages.json").read_text())
    assert list(index)[0] == "capability-map" and index["capability-map"] == "Capability map"
    assert list(index)[1:] == ["1-ab", "2-ab", "mosaic", "capability-matrix", "compare", "method"]
    page = (root / "pages" / "capability-map.html").read_text()
    assert "Capability map" in page
    assert 'href="1-ab"' in page  # served as /p/<id>: sibling ids
    assert "capability-map" in review_server._registered(root)


def test_mosaic_and_entity_pages_link_to_map(tmp_path: Path) -> None:
    root = _example_root(tmp_path)
    _run(tmp_path, root)
    _run(tmp_path, root)
    for name in ("mosaic.html", "1-ab.html", "2-ab.html"):
        text = (root / "pages" / name).read_text()
        assert text.count('<a href="capability-map">Capability map</a>') == 1, name


def test_index_lists_map_first() -> None:
    items = [("1-ab", "e"), ("a", "anchor · x"), ("capability-map", cm.MAP_TITLE)]
    assert sorted(items, key=review_server._index_key)[0][0] == "capability-map"


def test_register_map_keeps_order() -> None:
    assert list(cm.register_map({"b": 1, "capability-map": "x", "a": 2})) == [
        "capability-map",
        "b",
        "a",
    ]
