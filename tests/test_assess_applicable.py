"""GAPS-782 (c): ``landscape assess --applicable-only`` leaves out criteria for other segments.

Fake model clients only; SQLite under a temp dir. In the example pack ``iso17100`` applies to
``agency`` and ``public_terms`` to both segments.
"""

from __future__ import annotations

from typing import Any

import pytest
import sqlalchemy as sa

from app import cli
from core.scope_pack import load_scope_pack
from tests.test_assess_batch_all import (
    BARE_STAGED,
    _billed,
    _cloud_env,
    assess_cli,
    good,
    pages,
    runs,
    script,
)
from tests.test_assess_staged import FakeLLM, invoke
from tests.test_assess_staged_batch import TERMS_TEXT, VERDICT, answer
from tests.test_cli_assess import EXAMPLE_SCOPE, assessments, engine, seed  # noqa: F401
from tests.test_cli_scores_export import add_run, add_screen

ONLY = "--applicable-only"
BOTH = {"iso17100", "public_terms"}


def screened(db: sa.Engine, name: str, *segments: list[str]) -> tuple[int, list[int]]:
    """An entity with two pages, a brief and one screen result per ``segments``, oldest first."""
    eid, ids = pages(db, name)
    for found in segments:
        add_screen(db, add_run(db), eid, found)
    return eid, ids


def terms_only(ids: list[int]) -> dict[str, Any]:
    return {"answers": [answer("public_terms", "standard", ids[1], "general terms and conditions")]}


def stored(db: sa.Engine, eid: int) -> set[str]:
    return {r.criterion_id for r in assessments(db) if r.entity_id == eid}


def test_batch_leaves_out_and_counts_what_does_not_apply(engine) -> None:  # noqa: F811
    # the latest screen result decides, not the older one
    eid, ids = screened(engine, "solo", ["agency"], ["freelancer_network"])
    llm = FakeLLM(terms_only(ids))
    result = invoke(llm, FakeLLM(VERDICT), *BARE_STAGED, "--batch", "--entity", str(eid), ONLY)
    assert result.exit_code == 0, result.output
    assert "skipped 0 not_applicable 1" in result.output
    assert "iso17100" not in result.output
    assert len(llm.prompts) == 1 and "accredited certification body" not in llm.prompts[0]
    assert stored(engine, eid) == {"public_terms"}


def test_without_the_option_everything_is_asked_as_before(engine) -> None:  # noqa: F811
    eid, ids = screened(engine, "solo", ["freelancer_network"])
    result = invoke(
        FakeLLM(good(ids)), FakeLLM(VERDICT), *BARE_STAGED, "--batch", "--entity", str(eid)
    )
    assert result.exit_code == 0, result.output
    assert "not_applicable" not in result.output
    assert stored(engine, eid) == BOTH


@pytest.mark.parametrize(
    "segments", [(), ([],), (["gone_from_the_pack"],), (["freelancer_network", "agency"],)]
)
def test_unknown_segment_is_asked_everything(engine, segments) -> None:  # noqa: F811
    eid, ids = screened(engine, "acme", *segments)
    result = invoke(
        FakeLLM(good(ids)), FakeLLM(VERDICT), *BARE_STAGED, "--batch", "--entity", str(eid), ONLY
    )
    assert result.exit_code == 0, result.output
    assert "not_applicable" not in result.output
    assert stored(engine, eid) == BOTH


def test_stored_answer_of_a_left_out_criterion_stays(engine) -> None:  # noqa: F811
    eid, ids = screened(engine, "solo", ["freelancer_network"])
    args = (*BARE_STAGED, "--batch", "--entity", str(eid))
    assert invoke(FakeLLM(good(ids)), FakeLLM(VERDICT), *args).exit_code == 0
    before = [(r.id, r.criterion_id, r.status) for r in assessments(engine)]
    result = invoke(FakeLLM({}), FakeLLM({}), *args, ONLY)
    assert result.exit_code == 0, result.output
    assert "skipped 1 not_applicable 1" in result.output  # the hash of the other one is unchanged
    assert [(r.id, r.criterion_id, r.status) for r in assessments(engine)] == before


def test_all_leaves_out_per_entity_with_one_segment_query(engine) -> None:  # noqa: F811
    ea, ia = screened(engine, "alpha", ["agency"])
    eb, ib = screened(engine, "beta", ["freelancer_network"])
    ec, ic = screened(engine, "gamma")
    reads: list[str] = []
    sa.event.listen(
        sa.engine.Engine,
        "before_cursor_execute",
        listener := lambda c, cur, sql, *a: reads.append(sql) if "screen_result" in sql else None,
    )
    try:
        llm = FakeLLM(good(ia), terms_only(ib), good(ic))
        result = invoke(llm, FakeLLM(VERDICT), *BARE_STAGED, "--batch", "--all", ONLY)
    finally:
        sa.event.remove(sa.engine.Engine, "before_cursor_execute", listener)
    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert f"entity {ea} criteria 2 failed 0 adjudicated 0" in lines
    assert f"entity {eb} criteria 1 failed 0 adjudicated 0 not_applicable 1" in lines
    assert f"entity {ec} criteria 2 failed 0 adjudicated 0" in lines
    assert "entities 3 failed 0 adjudicated 0 not_applicable 1" in lines
    assert [stored(engine, e) for e in (ea, eb, ec)] == [BOTH, {"public_terms"}, BOTH]
    assert sum("FROM screen_result" in sql for sql in reads) == 1


def test_cap_stop_counts_only_what_the_run_would_have_asked(engine, monkeypatch) -> None:  # noqa: F811
    segments = (["agency"], ["agency"], ["agency"], ["freelancer_network"])
    seeded = [screened(engine, f"site{i}", found) for i, found in enumerate(segments)]
    v = _billed("tool_use", VERDICT)
    _cloud_env(monkeypatch, script(_billed("tool_use", good(seeded[0][1])), v, v))
    result = assess_cli(*BARE_STAGED, "--batch", "--all", "--cloud", ONLY)
    assert result.exit_code == 1, result.output
    assert "not_done 5" in result.output  # two each for the second and third, one for the last


@pytest.mark.parametrize("chain", ["--staged", "--no-staged"])
@pytest.mark.parametrize("dry", [(), ("--dry-run",)])
def test_named_criterion_that_does_not_apply_is_refused(engine, chain, dry) -> None:  # noqa: F811
    eid, _ = screened(engine, "solo", ["freelancer_network"])
    before = len(runs(engine))
    llm = FakeLLM({})
    args = (chain, "--entity", str(eid), "--criterion", "iso17100", ONLY, *dry)
    result = invoke(llm, FakeLLM({}), *args)
    assert result.exit_code == 2, result.output
    assert "error: criterion iso17100 does not apply to entity" in result.output
    assert "freelancer_network" in result.output and ONLY in result.output
    assert llm.prompts == [] and assessments(engine) == [] and len(runs(engine)) == before


def test_named_criterion_is_asked_when_it_applies_or_without_the_option(engine) -> None:  # noqa: F811
    solo, _ = seed(engine, "solo", [TERMS_TEXT])
    add_screen(engine, add_run(engine), solo, ["freelancer_network"])
    quote = {"chunk_id": 1, "quote": "general terms"}
    reply = {"status": "standard", "quotes": [quote], "rationale": "Stated."}
    for cid, extra in (("public_terms", (ONLY,)), ("iso17100", ())):
        args = ("--no-staged", "--entity", str(solo), "--criterion", cid, *extra)
        result = invoke(FakeLLM(reply), FakeLLM({"agree": True, "reason": "r"}), *args)
        assert result.exit_code != 2, result.output
    assert stored(engine, solo) == BOTH


def test_dry_run_counts_without_a_call_or_a_run(engine) -> None:  # noqa: F811
    screened(engine, "alpha", ["agency"])
    eb, _ = screened(engine, "beta", ["freelancer_network"])
    screened(engine, "gamma", ["freelancer_network"])
    before = len(runs(engine))

    def dry(*args: str) -> str:
        result = invoke(FakeLLM({}), FakeLLM({}), *args, "--dry-run")
        assert result.exit_code == 0, result.output
        assert "stage: assess" in result.output
        return str(result.output)

    everything = ("--batch", "--all")
    assert "applicable-only: entities 3 criteria 4 not_applicable 2" in dry(*everything, ONLY)
    assert "applicable-only: entities 2 criteria 3 not_applicable 1" in dry(
        *everything, ONLY, "--limit", "2"
    )
    assert "applicable-only: entities 1 criteria 1 not_applicable 1" in dry(
        "--batch", "--entity", str(eb), ONLY
    )
    assert "applicable-only: not counted" in dry(ONLY)
    assert "applicable" not in dry(*everything)
    assert len(runs(engine)) == before and assessments(engine) == []


def test_segments_of_the_topic_count_as_for_the_scores() -> None:
    pack = load_scope_pack(EXAMPLE_SCOPE)
    terms = pack.rubric.topics[1].model_copy(update={"segments": ["agency"]})
    rubric = pack.rubric.model_copy(update={"topics": [pack.rubric.topics[0], terms]})
    narrowed = pack.model_copy(update={"rubric": rubric})
    assert [c.id for c in cli._applicable_criteria(pack, ["freelancer_network"])] == [
        "public_terms"
    ]
    assert cli._applicable_criteria(narrowed, ["freelancer_network"]) == []
    assert {c.id for c in cli._applicable_criteria(narrowed, ())} == BOTH
