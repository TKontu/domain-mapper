"""BO-05: ``landscape bakeoff --why-silent`` breaks silent gold pairs down by stored cause.

Offline: temp SQLite variants, neutral ``scopes/_example`` fixtures (D-003).
"""

from __future__ import annotations

from test_bakeoff_bo01 import entity, gold, label, make_db, new_run, run

from core.assess import Extraction
from core.assessment_store import record_assessment
from core.silent_breakdown import classify
from core.verify import Route

C1, C2 = "iso17100", "public_terms"


def silent(engine, eid, crit, reason, pipeline="staged", chunks=(1,)) -> None:
    record_assessment(
        engine,
        entity_id=eid,
        criterion_id=crit,
        extraction=Extraction("silent", (), "x", True, ()),
        route=Route("silent", None, "x"),
        rubric_version="1",
        extractor_model="e",
        verifier_model="v",
        run_id=new_run(engine),
        retrieved_chunk_ids=chunks,
        pipeline=pipeline,
        abstain_reason=reason,
    )


def test_classify_causes() -> None:
    assert classify("staged", "not_in_inventory", 0) == "no_evidence"
    assert classify("staged", "no_pages", 3) == "no_evidence"
    assert classify("staged", "not_addressed", 0) == "no_evidence"
    assert classify("staged", "not_addressed", 4) == "no_claim"
    assert classify("staged", "verifier_downgrade", 4) == "verifier"
    assert classify("staged", "subject_not_direct", 4) == "verifier"
    assert classify("flat", None, 0) == "no_evidence"
    assert classify("flat", None, 5) == "unknown"
    assert classify(None, None, 0) == "unknown"  # pre-CV-07 row: retrieval not recorded


def test_why_silent_breakdown_and_miss_rate(tmp_path) -> None:
    urls = []
    for name in ("a", "b"):
        url, eng = make_db(tmp_path, name)
        urls.append(f"{name}={url}")
        e = [entity(eng, f"d{i}.example") for i in range(4)]
        silent(eng, e[0], C1, "not_in_inventory", chunks=())  # no_evidence, gold strong: miss
        silent(eng, e[0], C2, "not_addressed")  # no_claim, gold silent: abstain
        silent(eng, e[1], C1, "verifier_downgrade")  # verifier, gold weak: miss
        silent(eng, e[1], C2, None, pipeline="flat", chunks=(2,))  # unknown, gold na: abstain
        silent(eng, e[2], C1, "not_addressed")  # no_claim, gold strong: miss
        eng.dispose()
    labels = gold(
        tmp_path,
        [
            label("d0.example", C1, "strong"),
            label("d0.example", C2, "silent"),
            label("d1.example", C1, "weak"),
            label("d1.example", C2, "na"),
            label("d2.example", C1, "strong"),
        ],
    )
    args = ["--gold", labels, "--variant", urls[0], "--variant", urls[1]]
    result = run(*args, "--why-silent")
    assert result.exit_code == 0, result.output
    out = result.output.splitlines()
    assert any(" silent_rate 1.000 miss_rate 0.600 " in ln for ln in out)
    for name in ("a", "b"):
        assert f"silent {name} n 5 miss 3 abstain 2" in out
        assert f"silent {name} cause no_evidence miss 1 abstain 0" in out
        assert f"silent {name} cause no_claim miss 1 abstain 1" in out
        assert f"silent {name} cause verifier miss 1 abstain 0" in out
        assert f"silent {name} cause unknown miss 0 abstain 1" in out
    plain = run(*args)
    assert plain.exit_code == 0
    assert not any(ln.startswith("silent ") for ln in plain.output.splitlines())
