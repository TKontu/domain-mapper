"""Tests for ``landscape export --publish-gate`` (RD-00 precision-first publish gate)."""

from __future__ import annotations

import csv
import io
import json

import pytest

from core.assess import Extraction, Quote
from core.assessment_store import record_assessment
from core.verify import Route
from core.support_check import (
    CLOUD_INTERIM,
    model_family,
    publish_decision,
)
from tests.test_cli_export_csv import add_run, engine, invoke  # noqa: F401
from tests.test_export_support import answer


def cell(engine, rid, ent, *, status="strong", grounded=(True,), extractor="alpha-7b") -> int:
    quotes = tuple(Quote(1, f"q{i}", g, "exact", (0, 1)) for i, g in enumerate(grounded))
    return record_assessment(
        engine, entity_id=ent, criterion_id="c1",
        extraction=Extraction(status=status, quotes=quotes, rationale="x", checks_passed=True,
                              failures=()),
        route=Route("accept", None, "r"), rubric_version="1", extractor_model=extractor,
        verifier_model="v", run_id=rid,
    )  # fmt: skip


@pytest.mark.parametrize(
    ("model", "family"),
    [
        ("alpha-7b", "alpha"),
        ("Alpha:latest", "alpha"),
        ("prov/Beta-2", "beta"),
        ("a/b/gamma:1-x", "gamma"),
        (f"{CLOUD_INTERIM}:prov/alpha-9", "alpha"),
        ("", None),
        (None, None),
    ],
)
def test_model_family(model, family) -> None:
    assert model_family(model) == family


def test_publish_decision_rules() -> None:
    d = publish_decision
    assert d("strong", None, True, "confirmed", "beta-1", "alpha-1") == ("published", None)
    assert d("silent", None, None, "unchecked", None, "a") == ("n/a", None)
    assert d("na", None, None, "unchecked", None, "a") == ("n/a", None)
    assert d("strong", None, False, "confirmed", "b", "a") == ("unverified", "not_grounded")
    assert d("strong", None, True, "refuted", "b", "a") == ("unverified", "refuted")
    assert d("strong", None, True, "unsure", "b", "a") == ("unverified", "unsure")
    assert d("strong", None, None, "unchecked", None, "a") == ("unverified", "unchecked")
    assert d("strong", None, True, "confirmed", "alpha-2", "alpha-1") == (
        "unverified", "same_family_judge")  # fmt: skip
    assert d("strong", None, True, "confirmed", "b", None) == ("unverified", "judge_unknown")


def setup(engine) -> dict[str, int]:
    rid = add_run(engine)
    ids = {
        "pub": cell(engine, rid, 1),
        "ref": cell(engine, rid, 2),
        "uns": cell(engine, rid, 3),
        "unch": cell(engine, rid, 4),
        "same": cell(engine, rid, 5),
        "unk": cell(engine, rid, 6, extractor=""),
        "ung": cell(engine, rid, 7, grounded=(False,)),
        "sil": cell(engine, rid, 8, status="silent", grounded=()),
    }
    answer(engine, ids["pub"], 1, "yes", "yes", model="prov/beta-3")
    answer(engine, ids["ref"], 1, "no", "yes", model="prov/beta-3")
    answer(engine, ids["uns"], 1, "unsure", "yes", model="prov/beta-3")
    answer(engine, ids["same"], 1, "yes", "yes", model="Alpha:big")
    answer(engine, ids["unk"], 1, "yes", "yes", model="prov/beta-3")
    answer(engine, ids["ung"], 1, "yes", "yes", model="prov/beta-3")
    return ids


def rows_of(out, fmt) -> tuple[dict[int, dict], dict | None]:
    text = out.read_text(encoding="utf-8")
    if fmt == "csv":
        return {int(r["id"]): r for r in csv.DictReader(io.StringIO(text, newline=""))}, None
    objs = [json.loads(line) for line in text.splitlines()]
    summary = [o["publish_summary"] for o in objs if "publish_summary" in o]
    return {o["id"]: o for o in objs if "id" in o}, (summary[0] if summary else None)


@pytest.mark.parametrize("fmt", ["json", "csv"])
def test_flag_off_unchanged(engine, tmp_path, fmt) -> None:  # noqa: F811
    setup(engine)
    out = tmp_path / f"o.{fmt}"
    result = invoke(out, fmt)
    assert result.exit_code == 0, result.output
    text = out.read_text(encoding="utf-8")
    assert "publish" not in text and "withheld_reason" not in text


@pytest.mark.parametrize("fmt", ["json", "csv"])
def test_publish_gate_columns(engine, tmp_path, fmt) -> None:  # noqa: F811
    ids = setup(engine)
    out = tmp_path / f"o.{fmt}"
    result = invoke(out, fmt, "--publish-gate")
    assert result.exit_code == 0, result.output
    rows, _ = rows_of(out, fmt)
    empty = ("", None)
    pub = rows[ids["pub"]]
    assert (pub["publish"], pub["status"], pub["withheld_reason"] in empty) == (
        "published", "strong", True)  # fmt: skip
    for key, reason in [("ref", "refuted"), ("uns", "unsure"), ("unch", "unchecked"),
                        ("same", "same_family_judge"), ("unk", "judge_unknown"),
                        ("ung", "not_grounded")]:  # fmt: skip
        r = rows[ids[key]]
        assert (r["publish"], r["withheld_reason"]) == ("unverified", reason), key
        assert r["status"] in empty, key
    sil = rows[ids["sil"]]
    assert (sil["publish"], sil["status"], sil["cell_state"]) == ("n/a", "silent", "not_stated")


def test_publish_summary_and_formats_agree(engine, tmp_path) -> None:  # noqa: F811
    setup(engine)
    jout, cout = tmp_path / "o.json", tmp_path / "o.csv"
    jres = invoke(jout, "json", "--publish-gate")
    cres = invoke(cout, "csv", "--publish-gate")
    jrows, summary = rows_of(jout, "json")
    crows, _ = rows_of(cout, "csv")
    for i, j in jrows.items():
        c = crows[i]
        assert (c["publish"], c["withheld_reason"] or None, c["status"] or None) == (
            j["publish"], j["withheld_reason"], j["status"])  # fmt: skip
    assert summary == {
        "published": 1,
        "withheld": {"refuted": 1, "unsure": 1, "unchecked": 1, "same_family_judge": 1,
                     "judge_unknown": 1, "not_grounded": 1},  # fmt: skip
        "not_applicable": 1,
        "confirmed": 4,
        "refuted": 1,
        "precision": 0.8,
        "basis": "LLM-built, judge Alpha:big, prov/beta-3",
    }
    for res in (jres, cres):
        assert res.exit_code == 0
        assert "publish gate: published 1" in res.stderr
        assert "precision 0.800" in res.stderr
        assert "LLM-built, judge Alpha:big, prov/beta-3" in res.stderr
