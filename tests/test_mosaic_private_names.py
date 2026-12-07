"""RD-00 private review: ``landscape mosaic --entity-names-db`` shows names only on ignored paths."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

from typer.testing import CliRunner

from app import cli
from app import review_server as rs
from app.mosaic import entity_slug

EXAMPLE_SCOPE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
SCORES = [{"entity_id": 1, "segments": [], "entity_status": "in_scope", "topics": []}]
EXPORT = [
    {"entity_id": 1, "criterion_id": "public_terms", "status": "strong", "publish": "published"}
]


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / ".gitignore").write_text("private/\n", encoding="utf-8")
    db = tmp_path / "names.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE entity (id INTEGER, name TEXT, primary_domain TEXT)")
    con.execute("INSERT INTO entity VALUES (1, 'Acme <Co>', 'acme.example')")
    con.commit()
    con.close()
    (repo / "scores.jsonl").write_text(json.dumps(SCORES[0]) + "\n", encoding="utf-8")
    (repo / "export.jsonl").write_text(json.dumps(EXPORT[0]) + "\n", encoding="utf-8")
    return repo


def _run(repo: Path, root: Path, *extra: str) -> object:
    args = ["mosaic", "--scope", str(EXAMPLE_SCOPE), "--scores", str(repo / "scores.jsonl")]
    args += ["--export", str(repo / "export.jsonl"), "--review-root", str(root)]
    return CliRunner().invoke(cli.app, [*args, *extra])


def test_names_on_ignored_root(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    root = repo / "private" / "root"
    db = str(tmp_path / "names.sqlite")
    result = _run(repo, root, "--entity-names-db", db, "--flag-action", "/api/flag")
    assert result.exit_code == 0, result.output
    slug = entity_slug("1")
    assert rs._registered(root)[slug] == "Acme <Co>"
    mosaic = (root / "pages" / "mosaic.html").read_text(encoding="utf-8")
    assert "Acme &lt;Co&gt;" in mosaic and 'href="https://acme.example"' in mosaic
    assert 'data-entity="1"' in mosaic and f'href="{slug}"' in mosaic
    page = (root / "pages" / f"{slug}.html").read_text(encoding="utf-8")
    assert "<title>Entity Acme &lt;Co&gt;</title>" in page
    assert 'href="https://acme.example"' in page and 'data-entity="1"' in page
    assert 'name="entity" value="1"' in page


def test_names_refused_on_tracked_root(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    root = repo / "public" / "root"
    result = _run(repo, root, "--entity-names-db", str(tmp_path / "names.sqlite"))
    assert result.exit_code == 2
    assert not root.exists()


def test_neutral_ids_override(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    root = repo / "private" / "root"
    db = str(tmp_path / "names.sqlite")
    result = _run(repo, root, "--entity-names-db", db, "--neutral-ids")
    assert result.exit_code == 0, result.output
    mosaic = (root / "pages" / "mosaic.html").read_text(encoding="utf-8")
    assert "Acme" not in mosaic
    assert rs._registered(root)[entity_slug("1")] == "entity 1"
