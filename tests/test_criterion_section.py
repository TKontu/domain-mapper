"""CE-02 (LM r530 ruling (4)): criteria grouped in named sections (``Criterion.section``)."""

from __future__ import annotations

import csv
import io
import json
import re
import shutil
from pathlib import Path

from typer.testing import CliRunner

from app import cli
from app.mosaic import render_entity_page, render_mosaic
from core.scope_pack import Criterion, ScopePack, load_scope_pack
from tests.test_cli_export_csv import add, add_run, engine  # noqa: F401

EXAMPLE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
SCORES = [{"entity_id": 7, "segments": ["agency"], "topics": []}]
EXPORT = [{"entity_id": 7, "criterion_id": "iso17100", "status": "strong", "evidence": []}]


def _sectioned() -> ScopePack:
    """Example pack whose first topic has an unsectioned criterion after a sectioned one."""
    pack = load_scope_pack(EXAMPLE)
    topic = pack.rubric.topics[0]
    first = topic.criteria[0].model_copy(update={"section": "Automation"})
    plain = topic.criteria[0].model_copy(update={"id": "iso_plain"})
    topics = [topic.model_copy(update={"criteria": [first, plain]}), *pack.rubric.topics[1:]]
    rubric = pack.rubric.model_copy(update={"topics": topics})
    return pack.model_copy(update={"rubric": rubric})


def test_unset_section_leaves_canonical_json_unchanged() -> None:
    crit = load_scope_pack(EXAMPLE).rubric.topics[0].criteria[0]
    assert crit.section is None
    assert "section" not in crit.canonical_json()
    sectioned = crit.model_copy(update={"section": "Automation"})
    assert json.loads(sectioned.canonical_json())["section"] == "Automation"


def test_section_must_be_nonempty_string() -> None:
    data = load_scope_pack(EXAMPLE).rubric.topics[0].criteria[0].model_dump()
    data["section"] = ""
    try:
        Criterion.model_validate(data)
    except ValueError:
        return
    raise AssertionError("empty section accepted")


def test_unsectioned_pages_have_no_section_markup() -> None:
    pack = load_scope_pack(EXAMPLE)
    page = render_mosaic(pack, iter(SCORES), iter(EXPORT))
    entity = render_entity_page(pack, SCORES[0], {"iso17100": EXPORT[0]}, "index.html")
    assert "data-section" not in page and "data-section" not in entity


def test_mosaic_groups_unsectioned_first_then_section_heading() -> None:
    page = render_mosaic(_sectioned(), iter(SCORES), iter(EXPORT))
    assert re.findall(r'data-criterion="([^"]+)"', page)[:2] == ["iso_plain", "iso17100"]
    head = re.search(r'<th class="section"[^>]*data-section="Automation"[^>]*>([^<]*)', page)
    assert head is not None and head.group(1).startswith("Automation")
    assert 'rowspan="3">entity' in page
    # per-section disclosed n/N (the one sectioned cell is stated: 1/1)
    assert re.search(r'data-section="Automation"[^>]*data-disclosed="1" data-applicable="1"', page)


def test_entity_page_groups_with_section_heading_row() -> None:
    page = render_entity_page(_sectioned(), SCORES[0], {"iso17100": EXPORT[0]}, "index.html")
    order = re.findall(r'data-(?:criterion|section)="([^"]+)"', page)
    assert order[:3] == ["iso_plain", "Automation", "iso17100"]
    assert re.search(
        r'data-section="Automation"><th[^>]*data-disclosed="1" data-applicable="1"', page
    )


def _scope_with_section(tmp_path: Path) -> Path:
    scope = tmp_path / "scope"
    shutil.copytree(EXAMPLE, scope)
    rubric = scope / "rubric.yaml"
    text = rubric.read_text(encoding="utf-8")
    marker = "        verify_with: certification_register\n"
    assert marker in text
    rubric.write_text(text.replace(marker, marker + "        section: Automation\n"), "utf-8")
    return scope


def _export(scope: Path, out: Path, fmt: str):
    return CliRunner().invoke(
        cli.app, ["export", "--scope", str(scope), "--format", fmt, "--out", str(out)]
    )


def test_export_carries_section_only_when_rubric_has_sections(engine, tmp_path) -> None:  # noqa: F811
    rid = add_run(engine)
    add(engine, rid, 1, criterion="iso17100")
    add(engine, rid, 1, criterion="public_terms")
    scope = _scope_with_section(tmp_path)

    out = tmp_path / "e.csv"
    assert _export(scope, out, "csv").exit_code == 0
    rows = list(csv.reader(io.StringIO(out.read_text(encoding="utf-8"), newline="")))
    col = rows[0].index("section")
    assert {r[2]: r[col] for r in rows[1:]} == {"iso17100": "Automation", "public_terms": ""}

    out = tmp_path / "e.jsonl"
    assert _export(scope, out, "json").exit_code == 0
    objs = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert {o["criterion_id"]: o["section"] for o in objs} == {
        "iso17100": "Automation",
        "public_terms": None,
    }

    plain = tmp_path / "p.csv"
    assert _export(EXAMPLE, plain, "csv").exit_code == 0
    assert "section" not in plain.read_text(encoding="utf-8").splitlines()[0].split(",")
