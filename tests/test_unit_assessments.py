"""UNIT-699: stored assessments of a unit row count only evidence from the unit's pages."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from app import cli
from app.mosaic import entity_slug
from core import unit_rows
from core.unit_rows import UnitRow
from tests._small_example import small_example

EXAMPLE_SCOPE = small_example()
GROUP = "https://acme.example/services"
OWN = "https://acme.example/fi"
LISTED = "https://acme.example/north/"
GONE = "https://acme.example/gone"
REGISTER = "https://register.example/1"
UNITS = {1: UnitRow(("Acme Oy",), frozenset({unit_rows.url_key(LISTED)}))}
TEXTS = {1: "The Acme group", 2: "Acme Oy prints"}
TOPICS = {"iso17100": "certification", "public_terms": "terms"}


def _ev(url: str, snapshot: int | None, tier: str = "marketing_page") -> dict[str, Any]:
    return {"quote": f"quote {url} {snapshot}", "url": url, "snapshot_id": snapshot,
            "source_tier": tier, "grounded": True, "chunk_id": 1, "fetched_at": "2026"}  # fmt: skip


def _row(eid: int, criterion: str, *evidence: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {
        "entity_id": eid, "criterion_id": criterion, "status": "strong", "confidence": 0.91,
        "rationale": f"why {eid} {criterion}", "basis": "stated", "evidence": list(evidence),
        "origin": {"evidence": list(evidence), "model": "m", "run_id": 1}, "receipt": None,
        "abstain_reason": None, **more,
    }  # fmt: skip


def _text(url: str, snapshot: int | None) -> str | None:
    return TEXTS.get(snapshot or 0)


def _filter(
    *rows: dict[str, Any], presence: Iterable[str] = ()
) -> tuple[list[dict[str, Any]], dict[int, dict[str, int]], dict[int, set[str]]]:
    return unit_rows.filter_assessments(rows, UNITS, _text, frozenset(presence))


# --- rule -------------------------------------------------------------------------------------


def test_criterion_on_group_evidence_becomes_not_stated() -> None:
    row = _row(1, "public_terms", _ev(GROUP, 1), publish="published", confidence=0.91)
    before = json.dumps(row)
    (out,), counts, hit = _filter(row)
    assert (out["status"], out["abstain_reason"]) == ("silent", unit_rows.GROUP_EVIDENCE)
    assert out["evidence"] == [] and out["origin"] is None and out["confidence"] is None
    assert "why 1" not in json.dumps(out) and "publish" not in out
    assert json.dumps(row) == before  # the input row is not changed
    assert hit == {1: {"public_terms"}}
    assert counts[1] == {
        "criteria": 1, "criteria_excluded": 1, "criteria_partly": 0, "criteria_without_text": 0,
        "evidence": 1, "evidence_excluded": 1, "evidence_without_text": 0, "facts_excluded": 0,
    }  # fmt: skip


def test_presence_criterion_takes_its_own_not_stated_status() -> None:
    (out,), _, _ = _filter(_row(1, "offers", _ev(GROUP, 1), status="stated"), presence=["offers"])
    assert out["status"] == "not_stated"


@pytest.mark.parametrize(
    "evidence", [_ev(OWN, 2), _ev(LISTED, 1), _ev(REGISTER, None, "registry")]
)
def test_unit_page_checked_page_and_register_evidence_count(evidence: dict[str, Any]) -> None:
    row = _row(1, "public_terms", evidence)
    assert _filter(row)[0] == [row]


def test_mixed_evidence_keeps_status_and_only_the_unit_quote() -> None:
    (out,), counts, hit = _filter(_row(1, "public_terms", _ev(GROUP, 1), _ev(OWN, 2)))
    assert out["status"] == "strong" and out["unit_reason"] == unit_rows.PARTLY_GROUP_EVIDENCE
    for evidence in (out["evidence"], out["origin"]["evidence"]):
        assert [e["url"] for e in evidence] == [OWN]
    assert "why 1" not in json.dumps(out) and out["confidence"] is None
    assert counts[1]["criteria_partly"] == 1 and counts[1]["criteria_excluded"] == 0
    assert hit == {1: {"public_terms"}}  # its topic score may rest on the removed quote


def test_evidence_without_page_text_is_excluded_with_its_own_reason() -> None:
    (out,), counts, _ = _filter(_row(1, "public_terms", _ev(GONE, 9)))
    assert (out["status"], out["abstain_reason"]) == ("silent", unit_rows.NO_PAGE_TEXT)
    assert counts[1]["criteria_without_text"] == counts[1]["evidence_without_text"] == 1


def test_silent_row_loses_the_rationale_and_receipt_written_from_unchecked_pages() -> None:
    receipt = {"text": "Searched 13 pages; only the entity's own pages were read."}
    row = _row(1, "public_terms", status="silent", abstain_reason="not_addressed", receipt=receipt)
    (out,), counts, hit = _filter(row)
    assert (out["status"], out["abstain_reason"]) == ("silent", "not_addressed")
    assert out["receipt"] is None and "why 1" not in out["rationale"]
    assert counts[1]["criteria_excluded"] == 0 and not hit[1]


def test_status_without_any_evidence_does_not_count() -> None:
    (out,), _, hit = _filter(_row(1, "public_terms"))
    assert out["status"] == "silent" and hit == {1: {"public_terms"}}


def test_only_register_facts_stay() -> None:
    facts = {
        "founded": {"value": "1990", "source_tier": "registry", "evidence": []},
        "headcount": {"value": 4000, "evidence": [{"quote": "4000 people", "grounded": True}]},
    }
    (out,), counts, _ = _filter(_row(1, "public_terms", _ev(OWN, 2), facts=facts))
    assert list(out["facts"]) == ["founded"] and counts[1]["facts_excluded"] == 1


def test_other_rows_and_lines_without_entity_pass_unread() -> None:
    rows = [_row(2, "public_terms", _ev(GROUP, 1)), {"publish_summary": {}}]
    asked: list[str] = []
    out, _, _ = unit_rows.filter_assessments(
        rows, UNITS, lambda u, s: asked.append(u) or None, frozenset()
    )
    assert out == rows and asked == []


def test_topic_scores_of_hit_criteria_are_withheld() -> None:
    topics = [
        {"topic_id": t, "score": 3.0, "coverage": 1.0, "applicable": 1, "scored": 1}
        for t in ("certification", "terms")
    ]
    lines = [{"entity_id": e, "topics": topics} for e in (1, 2)]
    one, two = unit_rows.withhold_scores(lines, {1: {"public_terms"}}, TOPICS)
    assert two == lines[1]
    assert one["topics"] == [topics[0], {"topic_id": "terms", "unit_withheld": True}]


# --- CLI --------------------------------------------------------------------------------------


def _store(path: Path) -> Path:
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE entity (id INTEGER, name TEXT, primary_domain TEXT);"
        "CREATE TABLE snapshot (id INTEGER, url TEXT, final_url TEXT, sha256 TEXT,"
        " entity_id INTEGER DEFAULT 1);"
        "CREATE TABLE chunk (snapshot_id INTEGER, seq INTEGER, text TEXT, page INTEGER,"
        " char_start INTEGER DEFAULT 0, char_end INTEGER DEFAULT 0);"
        "INSERT INTO entity VALUES (1, 'Acme Oy', 'acme.example'), (2, 'Beta', 'beta.example');"
    )
    con.executemany(
        "INSERT INTO snapshot (id, url, final_url, sha256) VALUES (?, ?, ?, ?)",
        [(1, GROUP, GROUP, "a"), (2, OWN, OWN, "b"), (3, OWN, OWN, "b"), (4, OWN, OWN, "c")],
    )
    con.executemany(  # snapshot 3 has no text of its own, 2 is identical; 4 is an older version
        "INSERT INTO chunk (snapshot_id, seq, text) VALUES (?, ?, ?)",
        [(1, 0, "The Acme group"), (2, 1, "Oy prints"), (2, 0, "Acme"), (4, 0, "The group")],
    )
    con.commit()
    con.close()
    return path


def _run(tmp_path: Path, rows: list[dict[str, Any]], *extra: str, declare: bool = True) -> Any:
    topic = {"score": 2.75, "coverage": 1.0, "applicable": 1, "scored": 1}
    scores = [
        {"entity_id": e, "segments": ["agency"], "entity_status": "in_scope",
         "topics": [{"topic_id": t, **topic} for t in ("certification", "terms")]}
        for e in (1, 2)
    ]  # fmt: skip
    for name, lines in (("scores", scores), ("export", rows)):
        (tmp_path / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in lines))
    units = tmp_path / "units.json"
    if not units.exists():
        units.write_text(json.dumps({"1": {"names": ["Acme Oy"], "pages": [LISTED]}}))
    if not (tmp_path / "s.db").exists():
        _store(tmp_path / "s.db")
    args = ["mosaic", "--scope", str(EXAMPLE_SCOPE), "--scores", str(tmp_path / "scores.jsonl"),
            "--export", str(tmp_path / "export.jsonl")]  # fmt: skip
    if declare:
        args += ["--unit-rows", str(units), "--entity-names-db", str(tmp_path / "s.db")]
    return CliRunner().invoke(cli.app, [*args, *extra])


@pytest.fixture(autouse=True)
def _ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_git_ignored", lambda p: True)


def _out(tmp_path: Path) -> list[str]:
    return ["--out", str(tmp_path / "m.html"), "--entity-dir", str(tmp_path / "pages")]


def test_pages_drop_group_evidence_and_everything_derived_from_it(tmp_path: Path) -> None:
    rows = [
        _row(1, "public_terms", _ev(GROUP, 1), receipt={"text": "Searched 13 pages"}),
        _row(1, "iso17100", _ev(OWN, 2), register=None),
        _row(2, "public_terms", _ev(GROUP, 1)),
    ]
    res = _run(tmp_path, rows, *_out(tmp_path))
    assert res.exit_code == 0, res.output
    assert (
        "unit row 1: excluded 1 of 2 criteria and 1 of 2 evidence rows"
        " (no stored page text: 0 criteria, 0 evidence rows)" in res.output
    )
    entity = (tmp_path / "pages" / f"{entity_slug('1')}.html").read_text()
    mosaic = (tmp_path / "m.html").read_text()
    row = mosaic.split('<tr data-entity="1">')[1].split("</tr>")[0]
    for text in (entity, row):
        for gone in (GROUP, "why 1 public_terms", "Searched 13 pages"):
            assert gone not in text
        assert "the stored evidence is about the group, not the unit" in text
        assert f"quote {OWN} 2" in text and "why 1 iso17100" in text
        assert text.count("2.75") == 1  # the score of the untouched topic only
        assert "not shown" in text
    assert 'data-disclosed="1" data-applicable="2"' in entity and "disclosed 1/2" in row
    assert f"quote {GROUP} 1" in mosaic  # the other row keeps its evidence


def test_partly_removed_evidence_is_marked_in_the_cell(tmp_path: Path) -> None:
    rows = [_row(1, "public_terms", _ev(GROUP, 1), _ev(OWN, 2))]
    assert _run(tmp_path, rows, *_out(tmp_path)).exit_code == 0
    for page in (tmp_path / "m.html", tmp_path / "pages" / f"{entity_slug('1')}.html"):
        text = page.read_text()
        assert "the status may rest on it" in text and 'data-status="strong"' in text
        assert GROUP not in text and "2.75" in text


@pytest.mark.parametrize(("snapshot", "kept"), [(2, True), (3, True), (4, False), (1, False)])
def test_text_is_that_of_the_cited_snapshot(tmp_path: Path, snapshot: int, kept: bool) -> None:
    """3 falls back to an identical snapshot; 4 is another version; 1 is another page."""
    res = _run(tmp_path, [_row(1, "public_terms", _ev(OWN, snapshot))], *_out(tmp_path))
    assert res.exit_code == 0, res.output
    assert (f"quote {OWN} {snapshot}" in (tmp_path / "m.html").read_text()) is kept
    assert ("no stored page text: 1 criteria" in res.output) is (snapshot == 1)


def test_knowable_only_drops_a_column_known_only_from_group_evidence(tmp_path: Path) -> None:
    rows = [_row(1, "public_terms", _ev(GROUP, 1)), _row(2, "iso17100", _ev(GROUP, 1))]
    for declare, excluded in ((False, []), (True, ["public_terms"])):
        res = _run(tmp_path, rows, *_out(tmp_path), "--knowable-only", declare=declare)
        assert res.exit_code == 0, res.output
        report = json.loads((tmp_path / "m.html.knowable.json").read_text())
        assert report["excluded_criteria"] == excluded


def test_register_outcome_of_an_excluded_criterion_stays(tmp_path: Path) -> None:
    register = {"outcome": "not_found", "check_date": "2026-01-01"}
    rows = [_row(1, "iso17100", _ev(GROUP, 1), register=register)]
    assert _run(tmp_path, rows, *_out(tmp_path)).exit_code == 0
    page = (tmp_path / "pages" / f"{entity_slug('1')}.html").read_text()
    assert 'data-cell-state="register_not_listed"' in page and GROUP not in page
    assert "the stored evidence is about the group, not the unit" in page


def test_review_root_warns_when_an_old_page_of_a_unit_row_is_kept(tmp_path: Path) -> None:
    rows = [_row(1, "public_terms", _ev(GROUP, 1))]
    root = ["--review-root", str(tmp_path / "root")]
    assert _run(tmp_path, rows, *root, declare=False).exit_code == 0
    assert "unit row 1: existing page kept" in _run(tmp_path, rows, *root).output
    res = _run(tmp_path, rows, *root, "--refresh-own")
    assert res.exit_code == 0 and "existing page kept" not in res.output
    assert GROUP not in (tmp_path / "root" / "pages" / f"{entity_slug('1')}.html").read_text()


@pytest.mark.parametrize(
    ("doc", "message"),
    [('{"5": {"names": ["X"]}}', "not in the map"), ('{"1": {"names": []}}', "name"), ("{", "JSON")],
)
def test_bad_declaration_exits_2_before_writing(tmp_path: Path, doc: str, message: str) -> None:
    (tmp_path / "units.json").write_text(doc)
    res = _run(tmp_path, [_row(1, "public_terms", _ev(GROUP, 1))], *_out(tmp_path))
    assert res.exit_code == 2 and message in res.output
    assert not (tmp_path / "m.html").exists() and not (tmp_path / "pages").exists()


def test_needs_a_store_and_a_readable_file(tmp_path: Path) -> None:
    rows = [_row(1, "public_terms", _ev(GROUP, 1))]
    units = ["--unit-rows", str(tmp_path / "units.json")]
    _run(tmp_path, rows, *_out(tmp_path))  # writes the declaration
    res = _run(tmp_path, rows, *_out(tmp_path), *units, declare=False)
    assert res.exit_code == 2 and "--entity-names-db" in res.output
    res = _run(tmp_path, rows, *_out(tmp_path), "--unit-rows", str(tmp_path / "no.json"))
    assert res.exit_code == 2 and "unit rows" in res.output
    (tmp_path / "s.db").write_text("not a database, only a text file of some length")
    res = _run(tmp_path, rows, *_out(tmp_path), "--neutral-ids")
    assert res.exit_code == 2 and "cannot read page text" in res.output


def test_without_the_option_nothing_changes(tmp_path: Path) -> None:
    rows = [_row(1, "public_terms", _ev(GROUP, 1))]
    res = _run(tmp_path, rows, *_out(tmp_path), declare=False)
    assert res.exit_code == 0 and "unit row" not in res.output
    text = (tmp_path / "m.html").read_text()
    assert GROUP in text and "why 1" in text and "not shown" not in text
