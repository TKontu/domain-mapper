"""Tests for the per-cell support verdict in ``landscape export`` (RD-00 stage 2)."""

from __future__ import annotations

import csv
import io
import json

import pytest
from sqlalchemy import event
from sqlalchemy.orm import Session

from app import cli
from core.assess import Extraction, Quote
from core.assessment_store import record_assessment
from core.support_check import (
    CLOUD_INTERIM,
    DEFINED_PROMPT_VERSION,
    PROMPT_VERSION,
    SupportCheckRow,
    cell_supports,
)
from core.verify import Route
from tests.test_cli_export_csv import add, add_chunk, add_run, engine, invoke  # noqa: F401


def answer(engine, aid, eid, supports, about, *, model="local-m", decided_by="llm",
           version=PROMPT_VERSION) -> None:  # fmt: skip
    with Session(engine) as session, session.begin():
        for q, a in (("supports_value", supports), ("about_entity", about)):
            session.add(
                SupportCheckRow(
                    value_table="assessment", value_id=aid, evidence_id=eid, question=q,
                    answer=a, judge_model=model, prompt_version=version,
                    decided_by=decided_by,
                )
            )  # fmt: skip


def setup(engine) -> dict[str, int]:
    rid = add_run(engine)
    ids = {k: add(engine, rid, n) for n, k in enumerate(["conf", "ref", "unch", "cloud", "both"])}
    answer(engine, ids["conf"], 1, "yes", "yes")
    answer(engine, ids["ref"], 2, "no", "yes")
    answer(engine, ids["cloud"], 3, "yes", "yes", model="cloud-m", decided_by=CLOUD_INTERIM)
    answer(engine, ids["both"], 4, "yes", "yes", model="cloud-m", decided_by=CLOUD_INTERIM)
    answer(engine, ids["both"], 4, "no", "no")
    return ids


def by_id(out, fmt) -> dict[int, dict[str, str]]:
    text = out.read_text(encoding="utf-8")
    if fmt == "json":
        rows = [json.loads(line) for line in text.splitlines()]
    else:
        rows = list(csv.DictReader(io.StringIO(text, newline="")))
    return {int(r["id"]): r for r in rows}


@pytest.mark.parametrize("fmt", ["json", "csv"])
def test_export_support_columns(engine, tmp_path, fmt) -> None:  # noqa: F811
    ids = setup(engine)
    out = tmp_path / f"out.{fmt}"
    result = invoke(out, fmt)
    assert result.exit_code == 0, result.output
    rows = by_id(out, fmt)
    assert rows[ids["conf"]]["support"] == "confirmed"
    assert rows[ids["conf"]]["support_judge"] == "local-m"
    assert rows[ids["ref"]]["support"] == "refuted"
    assert rows[ids["unch"]]["support"] == "unchecked"
    assert rows[ids["unch"]]["support_judge"] in ("", None)
    assert rows[ids["cloud"]]["support"] == "confirmed"
    assert rows[ids["cloud"]]["support_judge"] == f"{CLOUD_INTERIM}:cloud-m"
    assert rows[ids["both"]]["support"] == "refuted"
    assert rows[ids["both"]]["support_judge"] == "local-m"


@pytest.mark.parametrize("fmt", ["json", "csv"])
def test_export_support_one_connection(engine, tmp_path, monkeypatch, fmt) -> None:  # noqa: F811
    setup(engine)
    peak = {"open": 0, "max": 0}
    real_open = cli._open_engine

    def counting_open(settings):
        eng = real_open(settings)

        @event.listens_for(eng, "checkout")
        def _out(*_):
            peak["open"] += 1
            peak["max"] = max(peak["max"], peak["open"])

        @event.listens_for(eng, "checkin")
        def _in(*_):
            peak["open"] -= 1

        return eng

    monkeypatch.setattr(cli, "_open_engine", counting_open)
    monkeypatch.setattr(cli, "RECEIPT_BATCH", 2)
    out = tmp_path / f"out.{fmt}"
    result = invoke(out, fmt)
    assert result.exit_code == 0, result.output
    assert "confirmed" in out.read_text()
    assert peak["max"] == 1


def test_cell_supports_empty(engine) -> None:  # noqa: F811
    with engine.connect() as conn:
        assert cell_supports(conn, []) == {}


@pytest.mark.parametrize("fmt", ["json", "csv"])
def test_gate_reads_only_verdicts_given_with_the_definition(engine, tmp_path, fmt) -> None:  # noqa: F811
    """ASSESS-725: the pack's ``iso17100`` has ``requires``, ``public_terms`` has not."""
    rid = add_run(engine)
    chunk = add_chunk(engine)

    def cell(entity: int, criterion: str) -> int:
        quotes = (Quote(chunk, "q", True, "exact", (0, 1)),)
        return record_assessment(
            engine, entity_id=entity, criterion_id=criterion,
            extraction=Extraction("standard", quotes, "x", True, ()),
            route=Route("accept", None, "r"), rubric_version="1", extractor_model="alpha-1",
            verifier_model="v", run_id=rid,
        )  # fmt: skip

    plain, old, new, both = (
        cell(1, "public_terms"), cell(1, "iso17100"), cell(2, "iso17100"), cell(3, "iso17100"),
    )  # fmt: skip
    for aid in (plain, old, both):
        answer(engine, aid, 1, "yes", "yes", model="beta-1")
    answer(engine, new, 1, "yes", "yes", model="beta-1", version=DEFINED_PROMPT_VERSION)
    answer(engine, both, 1, "unsure", "yes", model="beta-1", version=DEFINED_PROMPT_VERSION)
    out = tmp_path / f"out.{fmt}"
    result = invoke(out, fmt, "--publish-gate")
    assert result.exit_code == 0, result.output
    text = out.read_text(encoding="utf-8")
    rows = [json.loads(x) for x in text.splitlines()] if fmt == "json" else (
        list(csv.DictReader(io.StringIO(text, newline="")))
    )  # fmt: skip
    got = {int(r["id"]): r for r in rows if r.get("id") not in (None, "")}
    assert {k: (got[k]["support"], got[k]["publish"]) for k in (plain, old, new, both)} == {
        plain: ("confirmed", "published"),
        old: ("unchecked", "unverified"),
        new: ("confirmed", "published"),
        both: ("unsure", "unverified"),
    }
