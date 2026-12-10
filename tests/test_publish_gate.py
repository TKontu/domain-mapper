"""Tests for ``landscape export --publish-gate`` (RD-00 precision-first publish gate)."""

from __future__ import annotations

import csv
import io
import json

import pytest

from core.assess import Extraction, Quote
from core.assessment_store import record_assessment
from core.support_check import (
    CLOUD_INTERIM,
    model_family,
    publish_decision,
)
from core.verify import Route
from tests.test_cli_export_csv import add_chunk, add_run, engine, invoke  # noqa: F401
from tests.test_export_support import answer


def cell(
    engine, rid, ent, *, status="moderate", grounded=(True,), extractor="alpha-7b", chunk=1
) -> int:  # noqa: E501, F811
    quotes = tuple(Quote(chunk, f"q{i}", g, "exact", (0, 1)) for i, g in enumerate(grounded))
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
        ("", ""),
    ],
)
def test_model_family(model, family) -> None:
    assert model_family(model) == family


def test_publish_decision_rules() -> None:
    d = publish_decision
    assert d("moderate", None, True, "confirmed", ("beta-1",), "alpha-1") == ("published", None)
    assert d("silent", None, None, "unchecked", (), "a") == ("n/a", None)
    assert d("na", None, None, "unchecked", (), "a") == ("n/a", None)
    assert d("moderate", None, False, "confirmed", ("b",), "a") == ("unverified", "not_grounded")
    assert d("moderate", None, True, "refuted", (), "a") == ("unverified", "refuted")
    assert d("moderate", None, True, "unsure", (), "a") == ("unverified", "unsure")
    assert d("moderate", None, None, "unchecked", (), "a") == ("unverified", "unchecked")
    assert d("moderate", None, True, "confirmed", ("alpha-2",), "alpha-1") == (
        "unverified", "same_family_judge")  # fmt: skip
    assert d("moderate", None, True, "confirmed", ("b",), None) == ("unverified", "judge_unknown")


def test_strong_needs_second_judge() -> None:
    d = publish_decision
    assert d("strong", None, True, "confirmed", ("beta-1",), "alpha-1") == (
        "unverified", "needs_second_judge")  # fmt: skip
    # a second judge of the extractor's family does not count
    assert d("strong", None, True, "confirmed", ("beta-1", "alpha-9"), "alpha-1") == (
        "unverified", "needs_second_judge")  # fmt: skip
    assert d("moderate", "red_flag", True, "confirmed", ("beta-1",), "alpha-1") == (
        "unverified", "needs_second_judge")  # fmt: skip


def test_red_flag_two_independent_judges_published() -> None:
    assert publish_decision(
        "red_flag", None, True, "confirmed", ("beta-1", "gamma:7b"), "alpha-1"
    ) == ("published", None)


def test_cloud_interim_judge_withheld() -> None:
    judge = f"{CLOUD_INTERIM}:prov/beta-3"
    assert publish_decision("moderate", None, True, "confirmed", (judge,), "alpha-1") == (
        "unverified", "interim_judge")  # fmt: skip


def setup(engine) -> dict[str, int]:  # noqa: F811
    rid = add_run(engine)
    assert add_chunk(engine) == 1  # cells cite chunk 1, so they have an origin
    ids = {
        "pub": cell(engine, rid, 1),
        "ref": cell(engine, rid, 2),
        "uns": cell(engine, rid, 3),
        "unch": cell(engine, rid, 4),
        "same": cell(engine, rid, 5),
        "unk": cell(engine, rid, 6, extractor=""),
        "ung": cell(engine, rid, 7, grounded=(False,)),
        "sil": cell(engine, rid, 8, status="silent", grounded=()),
        "one": cell(engine, rid, 9, status="strong"),
        "two": cell(engine, rid, 10, status="red_flag"),
        "cld": cell(engine, rid, 11),
    }
    answer(engine, ids["pub"], 1, "yes", "yes", model="prov/beta-3")
    answer(engine, ids["ref"], 1, "no", "yes", model="prov/beta-3")
    answer(engine, ids["uns"], 1, "unsure", "yes", model="prov/beta-3")
    answer(engine, ids["same"], 1, "yes", "yes", model="Alpha:big")
    answer(engine, ids["unk"], 1, "yes", "yes", model="prov/beta-3")
    answer(engine, ids["ung"], 1, "yes", "yes", model="prov/beta-3")
    answer(engine, ids["one"], 1, "yes", "yes", model="prov/beta-3")
    answer(engine, ids["two"], 1, "yes", "yes", model="prov/beta-3")
    answer(engine, ids["two"], 1, "yes", "yes", model="gamma:7b")
    answer(engine, ids["cld"], 1, "yes", "yes", model="beta-x", decided_by=CLOUD_INTERIM)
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
    for key, status in [("pub", "moderate"), ("two", "red_flag")]:
        r = rows[ids[key]]
        assert (r["publish"], r["status"], r["withheld_reason"] in empty) == (
            "published", status, True), key  # fmt: skip
    for key, reason in [("ref", "refuted"), ("uns", "unsure"), ("unch", "unchecked"),
                        ("same", "same_family_judge"), ("unk", "judge_unknown"),
                        ("ung", "not_grounded"), ("one", "needs_second_judge"),
                        ("cld", "interim_judge")]:  # fmt: skip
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
        "published": 2,
        "withheld": {
            "refuted": 1,
            "unsure": 1,
            "unchecked": 1,
            "judge_disagreement": 0,
            "same_family_judge": 1,
            "judge_unknown": 1,
            "needs_second_judge": 1,
            "interim_judge": 1,
            "not_grounded": 1,
            "no_origin": 0,
        },  # fmt: skip
        "not_applicable": 1,
        "confirmed": 7,
        "refuted": 1,
        "precision": 0.875,
        "basis": f"LLM-built, judge Alpha:big, {CLOUD_INTERIM}:beta-x, gamma:7b, prov/beta-3",
    }
    for res in (jres, cres):
        assert res.exit_code == 0
        assert "publish gate: published 2" in res.stderr
        assert "precision 0.875" in res.stderr
        assert "judge Alpha:big, cloud_interim:beta-x, gamma:7b, prov/beta-3" in res.stderr


def test_cell_supports_lists_confirming_judges(engine) -> None:  # noqa: F811
    from core.support_check import cell_supports

    ids = setup(engine)
    with engine.connect() as conn:
        got = cell_supports(conn, [ids["two"], ids["ref"]])
    assert got[ids["two"]] == ("confirmed", "gamma:7b", ("prov/beta-3", "gamma:7b"))
    assert got[ids["ref"]] == ("refuted", "prov/beta-3", ())


def test_judge_disagreement_withheld(engine, tmp_path) -> None:  # noqa: F811
    from core.support_check import cell_supports

    rid = add_run(engine)
    assert add_chunk(engine) == 1
    dis = cell(engine, rid, 1, status="strong")
    two = cell(engine, rid, 2, status="strong")
    ref = cell(engine, rid, 3)
    allref = cell(engine, rid, 4)
    answer(engine, dis, 1, "no", "yes", model="prov/beta-3")
    answer(engine, dis, 1, "yes", "yes", model="gamma:7b")
    answer(engine, dis, 1, "yes", "yes", model="delta-1")
    answer(engine, two, 1, "yes", "yes", model="prov/beta-3")
    answer(engine, two, 1, "yes", "yes", model="gamma:7b")
    answer(engine, ref, 1, "no", "yes", model="prov/beta-3")
    answer(engine, allref, 1, "no", "yes", model="prov/beta-3")
    answer(engine, allref, 1, "yes", "no", model="gamma:7b")
    with engine.connect() as conn:
        got = cell_supports(conn, [dis, two, ref, allref])
    assert got[dis] == ("judge_disagreement", "delta-1", ("gamma:7b", "delta-1"))
    assert got[two][0] == "confirmed"
    assert got[ref] == ("refuted", "prov/beta-3", ())
    assert got[allref][0] == "refuted"
    out = tmp_path / "o.json"
    res = invoke(out, "json", "--publish-gate")
    assert res.exit_code == 0, res.output
    rows, summary = rows_of(out, "json")
    assert (rows[dis]["publish"], rows[dis]["withheld_reason"]) == (
        "unverified", "judge_disagreement")  # fmt: skip
    assert rows[two]["publish"] == "published"
    assert rows[ref]["withheld_reason"] == "refuted"
    assert summary is not None
    assert summary["withheld"]["judge_disagreement"] == 1
    assert summary["withheld"]["refuted"] == 2


def test_second_judge_unsure_withholds(engine, tmp_path) -> None:  # noqa: F811
    """r512: confirm by one judge plus unsure by another is never published (reason unsure)."""
    from core.support_check import cell_supports

    rid = add_run(engine)
    assert add_chunk(engine) == 1
    uns = cell(engine, rid, 1, status="moderate")
    two = cell(engine, rid, 2, status="strong")
    one = cell(engine, rid, 3, status="moderate")
    late = cell(engine, rid, 4, status="moderate")
    answer(engine, uns, 1, "yes", "yes", model="prov/beta-3")
    answer(engine, uns, 1, "unsure", "yes", model="gamma:7b")
    answer(engine, late, 1, "unsure", "yes", model="gamma:7b")
    answer(engine, late, 1, "yes", "yes", model="prov/beta-3")
    answer(engine, two, 1, "yes", "yes", model="prov/beta-3")
    answer(engine, two, 1, "yes", "yes", model="gamma:7b")
    answer(engine, one, 1, "yes", "yes", model="prov/beta-3")
    with engine.connect() as conn:
        got = cell_supports(conn, [uns, two, one, late])
    assert got[uns] == ("unsure", "gamma:7b", ("prov/beta-3",))
    assert got[late] == ("unsure", "prov/beta-3", ("prov/beta-3",))
    assert got[two][0] == "confirmed"
    assert got[one] == ("confirmed", "prov/beta-3", ("prov/beta-3",))
    out = tmp_path / "o.json"
    res = invoke(out, "json", "--publish-gate")
    assert res.exit_code == 0, res.output
    rows, summary = rows_of(out, "json")
    assert (rows[uns]["publish"], rows[uns]["withheld_reason"]) == ("unverified", "unsure")
    assert rows[two]["publish"] == "published"
    assert rows[one]["publish"] == "published"
    assert rows[late]["withheld_reason"] == "unsure"
    assert summary is not None and summary["withheld"]["unsure"] == 2


def test_presence_not_stated_is_not_applicable() -> None:
    """PA-01: a presence ``not_stated`` cell carries no claim, so the gate treats it like
    silent (n/a), not as a withheld unchecked claim; ``stated`` still needs a confirmed judge."""
    d = publish_decision
    assert d("not_stated", None, None, "unchecked", (), "a") == ("n/a", None)
    assert d("stated", None, True, "unchecked", (), "a") == ("unverified", "unchecked")
    assert d("stated", None, True, "confirmed", ("beta-1",), "alpha-1") == ("published", None)
