"""SA-08: scores-export lists cells whose stored criterion text differs from the pack's."""

from __future__ import annotations

import csv
import json
from pathlib import Path

from core.assess import Extraction, Quote
from core.assessment_store import current_assessments, record_assessment
from core.scope_pack import load_scope_pack
from core.verify import Route
from tests.test_cli_scores_export import (
    EXAMPLE_SCOPE,
    VERSION,
    add_entity,
    add_run,
    add_screen,
    engine,  # noqa: F401
    export,
)


def _criterion(cid: str):
    pack = load_scope_pack(Path(EXAMPLE_SCOPE))
    return next(c for t in pack.rubric.topics for c in t.criteria if c.id == cid)


def _add(eng, rid, eid, cid, sha) -> None:
    record_assessment(
        eng,
        entity_id=eid,
        criterion_id=cid,
        extraction=Extraction(
            status="standard",
            quotes=(Quote(1, "q", True, "exact", (0, 1)),),
            rationale="x",
            checks_passed=True,
            failures=(),
        ),
        route=Route("accept", None, "r"),
        rubric_version=VERSION,
        extractor_model="e",
        verifier_model="v",
        run_id=rid,
        criterion_sha256=sha,
    )


def _seed(eng):  # noqa: F811
    rid = add_run(eng)
    a = add_entity(eng, "alpha")
    add_screen(eng, rid, a, ["agency"])
    edited = _criterion("iso17100").model_copy(update={"question": "An older wording?"})
    _add(eng, rid, a, "iso17100", edited.canonical_sha256())  # assessed under edited text
    _add(eng, rid, a, "public_terms", _criterion("public_terms").canonical_sha256())
    return a


def test_record_stores_criterion_sha(engine) -> None:  # noqa: F811
    a = _seed(engine)
    rows = {r.criterion_id: r for r in current_assessments(engine, entity_id=a)}
    assert rows["public_terms"].criterion_sha256 == _criterion("public_terms").canonical_sha256()


def test_jsonl_lists_only_edited_criterion(engine, tmp_path) -> None:  # noqa: F811
    _seed(engine)
    out = tmp_path / "s.jsonl"
    assert export(out).exit_code == 0
    assert json.loads(out.read_text())["stale_criteria"] == ["iso17100"]


def test_csv_stale_column(engine, tmp_path) -> None:  # noqa: F811
    from app import cli
    from typer.testing import CliRunner

    _seed(engine)
    out = tmp_path / "s.csv"
    args = ["scores-export", "--scope", EXAMPLE_SCOPE, "--out", str(out), "--format", "csv"]
    assert CliRunner().invoke(cli.app, args).exit_code == 0
    rows = list(csv.reader(out.read_text().splitlines()))
    assert rows[0][-1] == "stale_criteria"
    assert rows[1][-1] == "iso17100"


def test_unrecorded_hash_is_not_stale(engine, tmp_path) -> None:  # noqa: F811
    rid = add_run(engine)
    a = add_entity(engine, "alpha")
    add_screen(engine, rid, a, ["agency"])
    _add(engine, rid, a, "iso17100", None)
    out = tmp_path / "s.jsonl"
    assert export(out).exit_code == 0
    assert json.loads(out.read_text())["stale_criteria"] == []
