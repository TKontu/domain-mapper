"""Tests for SO-04: ``landscape export`` names the source tier and page kind of the evidence."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest
import sqlalchemy as sa
from typer.testing import CliRunner

from app import cli
from app.compare import render_compare
from app.method import render_method
from app.mosaic import render_mosaic
from core.assess import Extraction, Quote
from core.assessment_store import iter_current_assessments, record_assessment
from core.publish import build_bundle
from core.scope_pack import load_scope_pack
from core.verify import Route
from tests.test_cli_export import EXAMPLE_SCOPE, add_run, engine  # noqa: F401  (fixture)

Source = tuple[str | None, str | None]
MARKETING: Source = ("marketing_page", "dedicated")
UNKNOWN: Source = (None, None)


def _add(engine, *sources: Source, entity_id: int = 1) -> None:  # noqa: ANN001, F811
    """One assessment with one quote per ``(source_tier, page_kind)``."""
    record_assessment(
        engine,
        entity_id=entity_id,
        criterion_id="iso17100",
        extraction=Extraction(
            "strong",
            tuple(Quote(i, f"q{i}", True, "exact", (0, 2)) for i in range(len(sources))),
            "r",
            True,
            (),
        ),
        route=Route("accept", None, "r"),
        rubric_version="1",
        extractor_model="e",
        verifier_model="v",
        run_id=add_run(engine),
        evidence_sources=dict(enumerate(sources)),
    )


def _export(out: Path, fmt: str, *args: str) -> str:
    result = CliRunner().invoke(
        cli.app, ["export", "--scope", EXAMPLE_SCOPE, "--format", fmt, "--out", str(out), *args]
    )
    assert result.exit_code == 0, result.output
    return out.read_text(encoding="utf-8")


def _gate(tmp_path: Path) -> Path:
    path = tmp_path / "gate.json"
    criteria = {"iso17100": {"release": "release", "reasons": []}}
    path.write_text(json.dumps({"version": 1, "overall": "pass", "criteria": criteria}))
    return path


def test_json_evidence_has_stored_tier_and_null(engine, tmp_path) -> None:  # noqa: F811
    _add(engine, MARKETING, ("marketing_page", None), UNKNOWN)
    evidence = json.loads(_export(tmp_path / "e.jsonl", "json"))["evidence"]
    assert [(e["source_tier"], e["page_kind"]) for e in evidence] == [
        MARKETING,
        ("marketing_page", None),
        UNKNOWN,
    ]
    assert list(evidence[0]) == [
        "chunk_id",
        "quote",
        "grounded",
        "snapshot_id",
        "url",
        "fetched_at",
        "source_tier",
        "page_kind",
    ]  # earlier keys keep their order


@pytest.mark.parametrize(
    ("sources", "expected"),
    [
        ([MARKETING, MARKETING], "marketing_page"),
        ([("third_party", None), MARKETING, ("registry", None)],
         "registry;marketing_page;third_party"),
        ([UNKNOWN, UNKNOWN], "unknown"),
        ([UNKNOWN, MARKETING], "marketing_page;unknown"),
        ([], ""),
    ],
    ids=["one", "several", "unknown", "known-and-unknown", "no-evidence"],
)  # fmt: skip
def test_csv_column_summarises_tiers(engine, tmp_path, sources, expected) -> None:  # noqa: F811
    _add(engine, *sources)
    [row] = csv.DictReader(_export(tmp_path / "e.csv", "csv").splitlines())
    assert row["evidence_tiers"] == expected
    assert row["evidence_count"] == str(len(sources))


def test_release_precedes_only_the_origin_csv_columns(engine, tmp_path) -> None:  # noqa: F811
    _add(engine, MARKETING)
    text = _export(tmp_path / "e.csv", "csv", "--gate-report", str(_gate(tmp_path)))
    header, row = csv.reader(text.splitlines())
    n = (
        len(cli.EXPORT_ORIGIN_HEADER) + 1
    )  # SA-08 criterion_stale last; RD-00 origin columns follow release
    assert header[-13 - n : -n] == [
        "abstain_reason",
        "evidence_tiers",
        "basis",
        "cell_state",
        "pages_read",
        "hint_present",
        "question_asked",
        "support",
        "support_judge",
        "own_abstain_reason",
        "quotes_not_judged",
        "vote_statuses",
        "release",
    ]
    assert row[-13 - n : -n] == [
        "", "marketing_page", "", "evidenced", "", "", "", "unchecked", "", "", "", "", "release"
    ]  # fmt: skip


def test_read_model_adds_no_query(engine) -> None:  # noqa: F811
    for entity_id in (1, 2, 3):
        _add(engine, MARKETING, UNKNOWN, entity_id=entity_id)
    statements: list[str] = []
    sa.event.listen(
        engine, "before_cursor_execute", lambda c, cur, stmt, *rest: statements.append(stmt)
    )
    rows = list(iter_current_assessments(engine))
    assert [[(e.source_tier, e.page_kind) for e in r.evidence] for r in rows] == [
        [MARKETING, UNKNOWN]
    ] * 3
    assert len(statements) == 2  # one batch of rows plus its evidence, as before


def test_consumers_read_files_with_and_without_the_new_keys(engine, tmp_path) -> None:  # noqa: F811
    _add(engine, MARKETING, UNKNOWN)
    gate = _gate(tmp_path)
    new_file = tmp_path / "new.jsonl"
    new = [json.loads(_export(new_file, "json", "--gate-report", str(gate)))]
    old = json.loads(json.dumps(new))
    for ev in old[0]["evidence"]:
        del ev["source_tier"], ev["page_kind"]
    old_file = tmp_path / "old.jsonl"
    old_file.write_text(json.dumps(old[0]) + "\n", encoding="utf-8")

    pack = load_scope_pack(Path(EXAMPLE_SCOPE))
    scores = [{"entity_id": n, "segments": [], "topics": []} for n in (1, 2)]
    assert "q1" in render_mosaic(pack, scores, new)
    assert render_mosaic(pack, scores, new) == render_mosaic(pack, scores, old)
    pair = ["1", "2"]
    assert "q1" in render_compare(pack, pair, scores, new)
    assert render_compare(pack, pair, scores, new) == render_compare(pack, pair, scores, old)
    assert render_method(pack, export=new) == render_method(pack, export=old)
    for path, rows in ((new_file, new), (old_file, old)):
        bundle = build_bundle(path, gate, purpose="test", hide_experimental=False)
        assert bundle["rows"] == [{**rows[0], "experimental": False}]
