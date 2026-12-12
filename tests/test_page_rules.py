"""PDF-705 / EXPORT-706: one document rule, fact reader and unit rule for mosaic, compare and map."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from app import cli
from app.mosaic import entity_slug
from core import document_owner as owner
from core import unit_rows
from core.document_owner import provider_names
from tests.test_document_owner import FOREIGN, GONE, HTML, NO_TEXT, OWN, PLAIN
from tests.test_document_owner import _store as _pdf_store
from tests.test_unit_assessments import REGISTER, _ev, _row
from tests.test_unit_rows import _add_facts, _fact
from tests.test_unit_rows import _args as _map_args
from tests.test_unit_rows import _render as _render_map

EXAMPLE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
# snapshot ids of the store: 1 OWN, 2 FOREIGN, 3 PLAIN (foreign), 4 HTML, 5 NO_TEXT (no text)
FOREIGN_WORDS = "the stored evidence is from a document that does not name the provider"
PARTLY_WORDS = "some stored evidence is from a document that does not name the provider"
WITHHELD = "not shown: based on a document that does not name the provider"

PAGES: dict[int, tuple[str, str, str | None]] = {
    1: (OWN, "application/pdf", "Acme Oy: our services"),
    2: (FOREIGN, "application/pdf", "Maker Gears"),
    4: (HTML, "text/html", "We do things"),
    5: (NO_TEXT, "application/pdf", None),
}


# --- rule -------------------------------------------------------------------------------------


def _filter(
    *rows: dict[str, Any], accepted: dict[int, frozenset[str]] | None = None, named: bool = True
) -> tuple[Any, Any, Any, list[str]]:
    asked: list[str] = []

    def text(url: str, sha256: str | None, snapshot: int | None) -> str | None:
        asked.append(url)
        return PAGES[snapshot or 0][2]

    names = {1: provider_names("Acme Oy", "acme.example", [])} if named else {}
    out, counts, hit = owner.filter_assessments(
        rows,
        {1},
        names,
        accepted or {},
        lambda url, sha256, snapshot: {PAGES[snapshot][1]} if snapshot in PAGES else set(),
        text,
        {"offers"},
    )
    return out, counts, hit, asked


def test_criterion_on_a_foreign_document_becomes_not_stated() -> None:
    row = _row(1, "public_terms", _ev(FOREIGN, 2), publish="published", receipt={"text": "r"})
    before = json.dumps(row)
    (out,), counts, hit, _ = _filter(row)
    assert (out["status"], out["abstain_reason"]) == ("silent", owner.DOCUMENT_EVIDENCE)
    assert out["evidence"] == [] and out["origin"] is None and out["receipt"] is None
    assert "why 1" not in json.dumps(out) and FOREIGN not in json.dumps(out)
    assert "publish" not in out and json.dumps(row) == before
    assert hit == {1: {"public_terms"}}
    assert counts[1] == {
        "pdfs": 1, "pdfs_held": 1, "items_on_pdfs": 1, "items_held": 1,
        "items_accepted_by_declaration": 0, "items_not_checked": 0,
        "criteria_excluded": 1, "criteria_partly": 0,
    }  # fmt: skip
    (out,), _, _, _ = _filter(_row(1, "offers", _ev(FOREIGN, 2), status="stated"))
    assert out["status"] == "not_stated"


def test_mixed_evidence_keeps_the_status_with_a_reservation() -> None:
    (out,), counts, hit, _ = _filter(_row(1, "public_terms", _ev(FOREIGN, 2), _ev(HTML, 4)))
    assert out["status"] == "strong" and out["unit_reason"] == owner.PARTLY_DOCUMENT_EVIDENCE
    for evidence in (out["evidence"], out["origin"]["evidence"]):
        assert [e["url"] for e in evidence] == [HTML]
    assert out["confidence"] is None and "why 1" not in json.dumps(out)
    assert counts[1]["criteria_partly"] == 1 and hit == {1: {"public_terms"}}


@pytest.mark.parametrize(
    ("evidence", "unchecked"),
    [
        ([_ev(OWN, 1)], 0),
        ([_ev(HTML, 4)], None),
        ([_ev(NO_TEXT, 5)], 1),
        ([_ev(GONE, 9)], 1),
        ([_ev(REGISTER, 2, "registry")], None),  # a register's document is not the provider's
        ([], None),  # a status without evidence is not this rule's matter
    ],
)
def test_what_counts_or_cannot_be_checked_stays(
    evidence: list[dict[str, Any]], unchecked: int | None
) -> None:
    row = _row(1, "public_terms", *evidence)
    out, counts, hit, _ = _filter(row)
    assert out == [row] and not hit
    assert (counts[1]["items_not_checked"] if counts else None) == unchecked


def test_provider_without_a_name_is_counted_as_not_checked() -> None:
    row = _row(1, "public_terms", _ev(FOREIGN, 2))
    out, counts, _, asked = _filter(row, named=False)
    assert out == [row] and counts[1]["items_not_checked"] == 1 and asked == []


def test_accepted_document_counts_and_each_version_is_read_once() -> None:
    rows = [_row(1, c, _ev(FOREIGN, 2)) for c in ("public_terms", "iso17100")]
    out, counts, _, asked = _filter(*rows, accepted={1: frozenset({FOREIGN})})
    assert out == rows and asked == [] and counts[1]["items_accepted_by_declaration"] == 2
    assert _filter(*rows)[3] == [FOREIGN]


def test_rows_of_other_entities_pass_unread() -> None:
    rows = [_row(2, "public_terms", _ev(FOREIGN, 2)), {"publish_summary": {}}]
    out, counts, hit, asked = _filter(*rows)
    assert out == rows and asked == [] and not counts and not hit


@pytest.mark.parametrize(
    ("evidence", "reason"),
    [([], owner.GROUP_AND_DOCUMENT), ([_ev(OWN, 1)], owner.PARTLY_GROUP_AND_DOCUMENT)],
)
def test_a_cell_that_lost_evidence_to_both_rules_says_so(
    evidence: list[dict[str, Any]], reason: str
) -> None:
    row = _row(1, "public_terms", _ev(FOREIGN, 2), *evidence)
    (out,), _, _, _ = _filter({**row, "unit_reason": unit_rows.PARTLY_GROUP_EVIDENCE})
    assert out["unit_reason" if evidence else "abstain_reason"] == reason
    assert evidence or "unit_reason" not in out


def test_a_topic_withheld_by_both_rules_keeps_both_marks() -> None:
    lines = [{"entity_id": 1, "topics": [{"topic_id": "terms", "score": 3.0}]}]
    of = {"public_terms": "terms"}
    for key in ("unit_withheld", "document_withheld"):
        lines = unit_rows.withhold_scores(lines, {1: {"public_terms"}}, of, key)  # type: ignore[assignment]
    assert lines[0]["topics"] == [
        {"topic_id": "terms", "unit_withheld": True, "document_withheld": True}
    ]


def test_unit_rule_keeps_register_facts_only() -> None:
    facts = {"founded": {"value": "1990", "source_tier": "registry"}, "sites": {"value": "X"}}
    rows = [{"entity_id": e, "facts": facts} for e in (1, 1, 2)]
    out, left_out = unit_rows.filter_facts(rows, {1})
    assert [list(r["facts"]) for r in out] == [["founded"], ["founded"], ["founded", "sites"]]
    assert left_out == {1: 1} and len(facts) == 2


# --- mosaic and compare -----------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_git_ignored", lambda p: True)


def _inputs(tmp_path: Path, rows: list[dict[str, Any]]) -> list[str]:
    topic = {"score": 2.75, "coverage": 1.0, "applicable": 1, "scored": 1}
    scores = [
        {"entity_id": e, "segments": ["agency"], "entity_status": "in_scope",
         "topics": [{"topic_id": t, **topic} for t in ("certification", "terms")]}
        for e in (1, 2)
    ]  # fmt: skip
    for name, lines in (("scores", scores), ("export", rows)):
        (tmp_path / f"{name}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in lines))
    if not (tmp_path / "s.db").exists():
        _pdf_store(tmp_path / "s.db")
    return ["--scope", str(EXAMPLE), "--scores", str(tmp_path / "scores.jsonl"),
            "--export", str(tmp_path / "export.jsonl")]  # fmt: skip


def _run(tmp_path: Path, command: str, rows: list[dict[str, Any]], *extra: str) -> Any:
    """``command`` with the store; the page is ``<command>.html``, entity pages ``pages/``."""
    args = [command, *_inputs(tmp_path, rows), "--out", str(tmp_path / f"{command}.html")]
    if command == "compare":
        args += ["--entity", "1", "--entity", "2"]
    else:
        args += ["--entity-dir", str(tmp_path / "pages")]
    return CliRunner().invoke(cli.app, [*args, "--entity-names-db", str(tmp_path / "s.db"), *extra])


def _texts(tmp_path: Path, command: str) -> list[str]:
    files = [tmp_path / f"{command}.html"]
    if command == "mosaic":
        files.append(tmp_path / "pages" / f"{entity_slug('1')}.html")
    return [f.read_text() for f in files]


COMMANDS = pytest.mark.parametrize("command", ["mosaic", "compare"])


@COMMANDS
def test_page_holds_back_evidence_from_a_foreign_document(tmp_path: Path, command: str) -> None:
    rows = [
        _row(1, "public_terms", _ev(FOREIGN, 2)),
        _row(1, "iso17100", _ev(OWN, 1), _ev(NO_TEXT, 5)),
        _row(2, "public_terms", _ev(HTML, 4)),
    ]
    res = _run(tmp_path, command, rows)
    assert res.exit_code == 0, res.output
    assert (
        "documents of entity 1: held back 1 of 3 PDFs and 1 of 3 evidence rows on PDFs (text does"
        " not name the provider); accepted by declaration: 0 evidence rows; not checked: 1"
        " evidence rows; 1 criteria left without evidence, 0 with part of it" in res.stderr
    )
    for text in _texts(tmp_path, command):
        assert FOREIGN not in text and "why 1 public_terms" not in text
        assert FOREIGN_WORDS in text and WITHHELD in text and "the group" not in text
        assert f"quote {OWN} 1" in text and f"quote {NO_TEXT} 5" in text
        assert "why 1 iso17100" in text


@COMMANDS
def test_page_marks_a_status_that_lost_part_of_its_evidence(tmp_path: Path, command: str) -> None:
    rows = [_row(1, "public_terms", _ev(PLAIN, 3), _ev(HTML, 4))]
    assert _run(tmp_path, command, rows).exit_code == 0
    for text in _texts(tmp_path, command):
        assert PARTLY_WORDS in text and PLAIN not in text and 'data-status="strong"' in text


@COMMANDS
def test_page_accepts_declared_documents(tmp_path: Path, command: str) -> None:
    doc = {"1": {"accept": {FOREIGN: "read: own", f"{OWN}?old": "read: own"}}}
    (tmp_path / "docs.json").write_text(json.dumps(doc))
    accept = ["--accepted-documents", str(tmp_path / "docs.json")]
    rows = [_row(1, "public_terms", _ev(FOREIGN, 2)), _row(1, "iso17100", _ev(PLAIN, 3))]
    res = _run(tmp_path, command, rows, *accept)
    assert res.exit_code == 0 and "accepted by declaration: 1 evidence rows" in res.stderr
    assert "entity 1: 1 accepted document(s) cited by no evidence row" in res.stderr
    for text in _texts(tmp_path, command):
        assert FOREIGN in text and PLAIN not in text


@COMMANDS
@pytest.mark.parametrize("doc", ['{"5": {"accept": {"https://a.example": "r"}}}', "{", None])
def test_bad_document_declaration_exits_before_writing(
    tmp_path: Path, command: str, doc: str | None
) -> None:
    if doc is not None:
        (tmp_path / "docs.json").write_text(doc)
    res = _run(tmp_path, command, [], "--accepted-documents", str(tmp_path / "docs.json"))
    assert res.exit_code == 2 and "accepted documents" in res.output
    assert not (tmp_path / f"{command}.html").exists() and not (tmp_path / "pages").exists()


@COMMANDS
def test_accepted_documents_need_the_store(tmp_path: Path, command: str) -> None:
    args = [command, *_inputs(tmp_path, []), "--out", str(tmp_path / "x.html")]
    res = CliRunner().invoke(cli.app, [*args, "--accepted-documents", str(tmp_path / "d.json")])
    assert res.exit_code == 2 and "--accepted-documents needs --entity-names-db" in res.output


@COMMANDS
def test_both_rules_count_an_evidence_row_once(tmp_path: Path, command: str) -> None:
    """HTML and NO_TEXT go by the unit rule; PLAIN is a checked page, yet a foreign PDF."""
    (tmp_path / "units.json").write_text(
        json.dumps({"1": {"names": ["Acme Oy"], "pages": [PLAIN]}})
    )
    rows = [
        _row(1, "public_terms", _ev(HTML, 4), _ev(PLAIN, 3)),
        _row(1, "iso17100", _ev(OWN, 1), _ev(NO_TEXT, 5)),
    ]
    res = _run(tmp_path, command, rows, "--unit-rows", str(tmp_path / "units.json"))
    assert res.exit_code == 0, res.output
    assert "unit row 1: excluded 0 of 2 criteria and 2 of 4 evidence rows" in res.stderr
    assert "held back 1 of 2 PDFs and 1 of 2 evidence rows on PDFs" in res.stderr
    for text in _texts(tmp_path, command):
        assert "partly about the group, not the unit" in text and PLAIN not in text
        assert "based on evidence not tied to the unit and a document that does not name" in text


@COMMANDS
def test_store_without_page_tables_checks_nothing_and_says_so(tmp_path: Path, command: str) -> None:
    rows = [_row(1, "public_terms", _ev(FOREIGN, 2))]
    _inputs(tmp_path, rows)
    con = sqlite3.connect(tmp_path / "s.db")
    con.execute("DROP TABLE snapshot")
    con.commit()
    con.close()
    res = _run(tmp_path, command, rows)
    assert res.exit_code == 0 and "1 evidence rows are not checked" in res.stderr
    assert FOREIGN in _texts(tmp_path, command)[0]


def test_compare_column_heads_stay_neutral(tmp_path: Path) -> None:
    assert _run(tmp_path, "compare", [_row(1, "public_terms", _ev(OWN, 1))]).exit_code == 0
    heads = _texts(tmp_path, "compare")[0].split("</thead>")[0]
    assert '<th data-entity="1">1</th>' in heads and "Acme" not in heads


def test_neutral_mosaic_follows_the_rule(tmp_path: Path) -> None:
    res = _run(tmp_path, "mosaic", [_row(1, "public_terms", _ev(FOREIGN, 2))], "--neutral-ids")
    assert res.exit_code == 0 and FOREIGN not in _texts(tmp_path, "mosaic")[0]


def test_kept_page_of_an_entity_with_a_held_document_gives_a_warning(tmp_path: Path) -> None:
    args = ["mosaic", *_inputs(tmp_path, [_row(1, "public_terms", _ev(FOREIGN, 2))])]
    args += ["--review-root", str(tmp_path / "root")]
    assert CliRunner().invoke(cli.app, args).exit_code == 0
    args += ["--entity-names-db", str(tmp_path / "s.db")]
    assert "entity 1: existing page kept" in CliRunner().invoke(cli.app, args).stderr
    res = CliRunner().invoke(cli.app, [*args, "--refresh-own"])
    assert res.exit_code == 0 and "existing page kept" not in res.stderr


# --- facts ------------------------------------------------------------------------------------


def test_mosaic_shows_stored_facts_and_no_assessment_for_them(tmp_path: Path) -> None:
    """Entity 2 has an export row without facts, entity 1 has facts there."""
    facts = {"owner_name": {"value": "Owner A", "source_tier": "registry", "evidence": []}}
    rows = [
        _row(1, "public_terms", _ev(OWN, 1), facts=facts),
        _row(2, "public_terms", status="silent", abstain_reason="not_addressed", facts={}),
    ]
    _inputs(tmp_path, rows)
    assert _run(tmp_path, "mosaic", rows).exit_code == 0
    files = [tmp_path / "mosaic.html", tmp_path / "pages" / f"{entity_slug('2')}.html"]
    before = [f.read_text() for f in files]
    _add_facts(
        tmp_path / "s.db",
        {1: [_fact("owner_name", "Owner B")], 2: [_fact("owner_name", "Owner C")]},
    )
    res = _run(tmp_path, "mosaic", rows)
    assert res.exit_code == 0, res.output
    assert "stored facts: 1 added for 1 provider(s) without facts in the export" in res.stderr
    assert "stored facts of 1 provider(s) differ from the export" in res.stderr
    after = [f.read_text() for f in files]
    for old, new in zip(before, after, strict=True):
        assert "Owner C" in new and "Owner B" not in new
        # statuses, reasons, scores, disclosure and legend are the same: only the fact changed
        assert new.replace(">Owner C<", ">not stated<") == old


def test_fact_rows_count_for_fact_columns_only(tmp_path: Path) -> None:
    rows = [_row(1, "public_terms", _ev(OWN, 1))]
    _inputs(tmp_path, rows)
    _add_facts(tmp_path / "s.db", {2: [_fact("owner_name", "Owner C")]})
    res = _run(tmp_path, "mosaic", rows, "--knowable-only")
    assert res.exit_code == 0, res.output
    report = json.loads((tmp_path / "mosaic.html.knowable.json").read_text())
    assert report["excluded_criteria"] == ["iso17100"] and report["criteria_shown"] == 1


def test_mosaic_adds_only_register_facts_to_a_unit_row(tmp_path: Path) -> None:
    (tmp_path / "units.json").write_text(json.dumps({"1": {"names": ["Acme Oy"]}}))
    _inputs(tmp_path, [])
    _add_facts(
        tmp_path / "s.db",
        {1: [_fact("owner_name", "Owner C"), _fact("pricing_model", "SITETOWN", tier=None)]},
    )
    args = ["--unit-rows", str(tmp_path / "units.json")]
    assert _run(tmp_path, "mosaic", [], *args).exit_code == 0
    for text in _texts(tmp_path, "mosaic"):
        assert "Owner C" in text and "SITETOWN" not in text


def test_map_filters_export_facts_of_a_unit_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _map_args(tmp_path, monkeypatch)
    facts = {
        "founded": {"value": "1990", "source_tier": "registry"},
        "sites": {"value": "SITETOWN", "basis": "asserted"},
    }
    lines = [json.dumps({"entity_id": e, "facts": facts}) for e in (1, 1)]
    (tmp_path / "export.jsonl").write_text("\n".join(lines))
    assert _render_map(tmp_path, args, "plain")[2] == 2
    units = ["--unit-rows", str(tmp_path / "units.json")]
    files, output, filled = _render_map(tmp_path, [*args, *units], "units")
    grid = files["capability-map.html"].decode()
    assert filled == 1 and "1990" in grid and "SITETOWN" not in grid
    assert "unit row 1: 1 fact(s) of the export left out (not from a register)" in output
