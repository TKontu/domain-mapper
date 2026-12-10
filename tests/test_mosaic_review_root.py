"""RD-00 MVP step 1: ``landscape mosaic --review-root`` and ``--status``; offline."""

from __future__ import annotations

import json
import re
from pathlib import Path

from typer.testing import CliRunner

from app import cli
from app import review_server as rs
from app.mosaic import GENERATOR_MARKER, entity_slug, is_own_page, strip_marker

EXAMPLE_SCOPE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
SCORES = [
    {"entity_id": 1, "segments": ["agency"], "entity_status": "in_scope", "topics": []},
    {"entity_id": 2, "segments": [], "entity_status": "out_of_scope", "topics": []},
    {"entity_id": 3, "segments": [], "entity_status": "merged", "topics": []},
]
EXPORT = [
    {"entity_id": 1, "criterion_id": "public_terms", "status": "strong", "publish": "published"},
    {
        "entity_id": 1,
        "criterion_id": "iso17100",
        "status": None,
        "publish": "unverified",
        "withheld_reason": "refuted",
    },
]


def _run(tmp_path: Path, *extra: str) -> object:
    scores = tmp_path / "scores.jsonl"
    export = tmp_path / "export.jsonl"
    scores.write_text("".join(json.dumps(r) + "\n" for r in SCORES), encoding="utf-8")
    export.write_text("".join(json.dumps(r) + "\n" for r in EXPORT), encoding="utf-8")
    args = ["mosaic", "--scope", str(EXAMPLE_SCOPE), "--scores", str(scores)]
    return CliRunner().invoke(cli.app, [*args, "--export", str(export), *extra])


def test_review_root_writes_registered_pages_with_server_links(tmp_path: Path) -> None:
    root = tmp_path / "root"
    result = _run(tmp_path, "--review-root", str(root), "--flag-action", "/api/flag")
    assert result.exit_code == 0, result.output
    slugs = [entity_slug(str(e)) for e in (1, 2, 3)]
    registered = rs._registered(root)
    assert set(registered) == {"mosaic", *slugs}
    for page in registered:
        assert (root / "pages" / f"{page}.html").is_file()
    mosaic = (root / "pages" / "mosaic.html").read_text(encoding="utf-8")
    # served at /p/mosaic: relative links must resolve to /p/<slug>, not <slug>.html
    assert f'href="{slugs[0]}"' in mosaic and ".html" not in "".join(
        re.findall(r'href="[^"]*"', mosaic)
    )
    entity = (root / "pages" / f"{slugs[0]}.html").read_text(encoding="utf-8")
    assert 'href="mosaic"' in entity
    assert 'action="/api/flag"' in mosaic and 'action="/api/flag"' in entity


def test_review_root_keeps_other_registered_pages(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "pages").mkdir()
    (root / "pages" / "other.html").write_text("x", encoding="utf-8")
    (root / "pages.json").write_text(json.dumps({"other": "Other"}), encoding="utf-8")
    assert _run(tmp_path, "--review-root", str(root)).exit_code == 0
    assert "other" in rs._registered(root)


def test_status_filter_keeps_only_named_statuses(tmp_path: Path) -> None:
    root = tmp_path / "root"
    result = _run(tmp_path, "--review-root", str(root), "--status", "in_scope")
    assert result.exit_code == 0, result.output
    assert set(rs._registered(root)) == {"mosaic", entity_slug("1")}
    mosaic = (root / "pages" / "mosaic.html").read_text(encoding="utf-8")
    assert entity_slug("2") not in mosaic and entity_slug("3") not in mosaic


def test_unknown_status_and_missing_out_exit_2(tmp_path: Path) -> None:
    assert _run(tmp_path, "--out", str(tmp_path / "m.html"), "--status", "nope").exit_code == 2
    assert _run(tmp_path).exit_code == 2


def test_out_still_works_without_review_root(tmp_path: Path) -> None:
    out = tmp_path / "m.html"
    assert _run(tmp_path, "--out", str(out)).exit_code == 0
    assert out.is_file()


def test_rerender_without_names_keeps_served_titles(tmp_path: Path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    s1, s2 = entity_slug("1"), entity_slug("2")
    (root / "pages.json").write_text(json.dumps({s1: "Example One", s2: ""}), encoding="utf-8")
    assert _run(tmp_path, "--review-root", str(root)).exit_code == 0
    index = json.loads((root / "pages.json").read_text(encoding="utf-8"))
    assert index[s1] == "Example One"
    assert index[s2] == "entity 2"
    assert index[entity_slug("3")] == "entity 3"


def test_review_root_keeps_existing_entity_pages(tmp_path: Path) -> None:
    """CAPMAP-582: an existing (richer) entity page is never overwritten by the mosaic."""
    root = tmp_path / "root"
    (root / "pages").mkdir(parents=True)
    s1 = entity_slug("1")
    rich = "<html><body>Capability map evidence for one</body></html>\n"
    (root / "pages" / f"{s1}.html").write_text(rich, encoding="utf-8")
    (root / "pages.json").write_text(json.dumps({s1: "Example One"}), encoding="utf-8")
    result = _run(tmp_path, "--review-root", str(root))
    assert result.exit_code == 0, result.output
    assert (root / "pages" / f"{s1}.html").read_text(encoding="utf-8") == rich
    assert json.loads((root / "pages.json").read_text(encoding="utf-8"))[s1] == "Example One"
    mosaic = (root / "pages" / "mosaic.html").read_text(encoding="utf-8")
    assert f'href="{s1}"' in mosaic
    for e in ("2", "3"):
        assert 'href="mosaic"' in (root / "pages" / f"{entity_slug(e)}.html").read_text("utf-8")
    assert "kept 1 existing entity pages, refreshed 0, wrote 2" in result.output


def test_written_entity_pages_carry_generator_marker(tmp_path: Path) -> None:
    """CAPMAP-582: every entity page mosaic writes carries the stable generator marker."""
    root = tmp_path / "root"
    assert _run(tmp_path, "--review-root", str(root)).exit_code == 0
    for e in ("1", "2", "3"):
        page = (root / "pages" / f"{entity_slug(e)}.html").read_text(encoding="utf-8")
        assert GENERATOR_MARKER in page


def _own_and_foreign(root: Path) -> tuple[Path, Path, str, str]:
    (root / "pages").mkdir(parents=True)
    own = root / "pages" / f"{entity_slug('1')}.html"
    foreign = root / "pages" / f"{entity_slug('2')}.html"
    own_text = f"<html><head>{GENERATOR_MARKER}</head><body>stale mosaic page</body></html>\n"
    foreign_text = "<html><body>Capability map evidence for two</body></html>\n"
    own.write_text(own_text, encoding="utf-8")
    foreign.write_text(foreign_text, encoding="utf-8")
    return own, foreign, own_text, foreign_text


def test_without_refresh_own_marked_pages_are_kept(tmp_path: Path) -> None:
    root = tmp_path / "root"
    own, foreign, own_text, foreign_text = _own_and_foreign(root)
    result = _run(tmp_path, "--review-root", str(root))
    assert result.exit_code == 0, result.output
    assert own.read_text(encoding="utf-8") == own_text
    assert foreign.read_text(encoding="utf-8") == foreign_text
    assert "kept 2 existing entity pages, refreshed 0, wrote 1" in result.output


def test_refresh_own_rewrites_marked_page_and_keeps_foreign_page(tmp_path: Path) -> None:
    root = tmp_path / "root"
    own, foreign, own_text, foreign_text = _own_and_foreign(root)
    result = _run(tmp_path, "--review-root", str(root), "--refresh-own")
    assert result.exit_code == 0, result.output
    refreshed = own.read_text(encoding="utf-8")
    assert refreshed != own_text and "stale mosaic page" not in refreshed
    assert GENERATOR_MARKER in refreshed and 'href="mosaic"' in refreshed
    assert foreign.read_bytes() == foreign_text.encode("utf-8")
    assert "kept 1 existing entity pages, refreshed 1, wrote 1" in result.output


def test_refresh_own_needs_review_root(tmp_path: Path) -> None:
    assert _run(tmp_path, "--out", str(tmp_path / "m.html"), "--refresh-own").exit_code == 2


def test_strip_marker_makes_page_foreign() -> None:
    assert not is_own_page(strip_marker(f"<head>{GENERATOR_MARKER}</head>"))
