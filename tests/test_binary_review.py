"""Tests for BR-01 binary review rows, report and page (``core/app.binary_review``); SQLite only."""

from __future__ import annotations

import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app import binary_review as app_br
from app import review_server as rs
from core import binary_review as br
from core.assessment_store import AssessmentRow, EvidenceRow
from core.runs import Run
from tests.test_review_server import _req
from tests.test_understand import engine, seed  # noqa: F401


def _row(rid: str, stratum: str, cell: str = "1:k", **kw: object) -> br.Row:
    return br.Row(
        id=rid,
        stratum=stratum,
        entity="e",
        criterion_id="k",
        question="q?",
        status="silent",
        cell=cell,
        **kw,  # type: ignore[arg-type]
    )


def test_hint_present_is_whole_token() -> None:
    normed = br.norm("We publish General-Terms and certificates.")
    assert br.hint_present(["general terms", "certificate", "terms"], normed) == [
        "general terms",
        "terms",
    ]


def test_gated_reason_labelled_question_not_asked() -> None:
    assert br.silent_label("not_in_inventory") == br.QUESTION_NOT_ASKED
    assert br.silent_label("not_addressed") == br.SEARCHED_NOT_FOUND


def test_upper95_rule_of_three_and_exact() -> None:
    assert br.upper95(0, 15) == pytest.approx(0.2)
    assert br.upper95(0, 0) is None
    assert br.upper95(1, 10) == pytest.approx(0.3942, abs=1e-3)  # Clopper-Pearson one-sided
    assert br.upper95(10, 10) == 1.0


def test_sample_strata_is_seeded_and_bounded() -> None:
    present = [_row(f"c{i}", "present") for i in range(27)]
    absent = [_row(f"c{100 + i}", "absent") for i in range(100)]
    a = br.sample_strata(present, list(reversed(absent)), 7)
    b = br.sample_strata(list(reversed(present)), absent, 7)
    assert [r.id for r in a] == [r.id for r in b]
    assert sum(r.stratum == "present" for r in a) == 27
    assert sum(r.human for r in a) == br.N_HUMAN
    assert sum(r.stratum == "absent" for r in a) == br.N_ABSENT
    c = br.sample_strata(present, absent, 8)
    assert {r.id for r in a if r.stratum == "absent"} != {r.id for r in c if r.stratum == "absent"}


def test_report_counts_errors_per_stratum_and_cell() -> None:
    rows = [
        _row("s1", "support", "1:a"),
        _row("s2", "support", "1:a"),
        _row("s3", "support", "2:a"),
        _row("s4", "support", "3:a"),
        _row("c1", "present", human=True),
        _row("c2", "present"),
        _row("c3", "absent", label=br.QUESTION_NOT_ASKED),
    ]
    answers = {
        "rows": {
            "s1": {"a": "no"},
            "s2": {"a": "yes"},
            "s3": {"a": "no"},
            "s4": {"a": "unsure"},
            "c1": {"a": "yes", "url": "https://x.example/"},
            "c2": {"a": "no"},
            "c3": {"a": "bogus"},
        }
    }
    got = br.report(rows, answers)
    assert got["support_quotes"]["errors"] == 2 and got["support_quotes"]["n"] == 3
    oc = got["over_claim_cells"]
    assert (oc["cells"], oc["confirmed"], oc["over_claimed"], oc["open"]) == (3, 1, 1, 1)
    assert got["false_silence_present"]["errors"] == 1
    assert got["false_silence_present_human"]["n"] == 1
    fa = got["false_silence_absent"]
    assert fa["unanswered"] == 1 and fa["n"] == 0 and fa["upper95"] is None
    assert fa["question_not_asked"] == 1


def _assess(engine, eid: int, crit: str, status: str, reason: str | None) -> int:  # noqa: F811
    with Session(engine) as session, session.begin():
        run = Run(stage="assess", status="finished")
        session.add(run)
        session.flush()
        row = AssessmentRow(
            entity_id=eid,
            criterion_id=crit,
            status=status,
            rationale="r",
            rubric_version="v",
            extractor_model="m",
            verifier_model="m",
            route_kind="silent" if status == "silent" else "accept",
            abstain_reason=reason,
            pipeline="staged",
            run_id=run.id,
        )
        session.add(row)
        session.flush()
        return row.id


def test_build_rows_and_served_report(engine, tmp_path: Path) -> None:  # noqa: F811
    eid, chunks = seed(engine, "acme", {"/terms": ["Our terms are public."], "/x": ["Hello."]})
    old = _assess(engine, eid, "terms", "silent", "not_addressed")
    aid = _assess(engine, eid, "terms", "strong", None)
    with Session(engine) as session, session.begin():
        session.add(
            EvidenceRow(assessment_id=aid, chunk_id=chunks["/terms"][0], quote="terms", grounded=1)
        )
    _assess(engine, eid, "certification", "silent", "not_in_inventory")
    _assess(engine, eid, "other", "silent", "not_addressed")
    cells = [(eid, "terms"), (eid, "certification"), (eid, "other")]
    hints = {"terms": ["terms"], "certification": ["certified"], "other": ["hello"]}
    rows = app_br.build_rows(engine, {"terms": "Terms?"}, hints, cells, min_id=old)
    by = {r.criterion_id: r for r in rows}
    assert by["terms"].stratum == "support" and by["terms"].quote == "terms"
    assert by["terms"].url == "https://acme.example/terms" and by["terms"].question == "Terms?"
    assert by["certification"].stratum == "absent"
    assert by["certification"].label == br.QUESTION_NOT_ASKED
    assert by["other"].stratum == "present" and by["other"].urls == ["https://acme.example/x"]

    root = tmp_path / "root"
    (root / "pages").mkdir(parents=True)
    (root / "binary").mkdir()
    (root / "pages" / "br.html").write_text(br.render_page("br", "t", rows), encoding="utf-8")
    (root / "binary" / "br.json").write_text(br.rows_to_json(rows), encoding="utf-8")
    (root / "pages.json").write_text(json.dumps({"br": "t"}), encoding="utf-8")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), rs._make_handler(root))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        port = srv.server_address[1]
        sid = by["terms"].id
        body = json.dumps({"rows": {sid: {"a": "no"}}}).encode()
        assert _req(port, "POST", "/api/answer/br", body)[0] == 200
        status, data = _req(port, "GET", "/api/report/br")
        assert status == 200
        assert json.loads(data)["over_claim_cells"]["over_claimed"] == 1
        assert _req(port, "GET", "/api/report/nope")[0] == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_presence_not_stated_is_not_a_support_row(engine) -> None:  # noqa: F811
    """PA-01: a presence ``not_stated`` cell states no claim: sampled like silent, no support row."""
    eid, chunks = seed(engine, "acme", {"/x": ["Hello."]})
    aid = _assess(engine, eid, "svc", "not_stated", None)
    with Session(engine) as session, session.begin():
        session.add(
            EvidenceRow(assessment_id=aid, chunk_id=chunks["/x"][0], quote="Hello", grounded=1)
        )
    (row,) = app_br.build_rows(engine, {}, {"svc": ["hello"]}, [(eid, "svc")], min_id=aid - 1)
    assert row.stratum == "present"
