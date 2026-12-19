"""STATUS-778: ``--status`` on ``understand --all`` and ``assess --batch --all``; SQLite, fake LLMs."""

from __future__ import annotations

from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa

from app import cli
from core import assess_staged
from core.digest import iter_digests
from core.entity_store import STATUS_UNSCREENED
from core.runs import WorkUnit
from core.screen_store import SCREENED_STATUSES, STATUS_BORDERLINE, STATUS_IN_SCOPE
from tests.test_assess_batch_all import BARE_STAGED, assess_cli, good, pages, script
from tests.test_assess_staged import FakeLLM as AssessLLM
from tests.test_assess_staged import invoke as assess
from tests.test_assess_staged import store_brief
from tests.test_assess_staged_batch import ISO_TEXT, VERDICT
from tests.test_cli_assess import assessments
from tests.test_cli_assess import seed as seed_assess
from tests.test_understand import (  # noqa: F401 - engine is a fixture
    HOME,
    FakeLLM,
    _billed,
    _cloud_env,
    _cost_line,
    _runs,
    _understand,
    briefs,
    engine,
    invoke,
    response,
    seed,
)
from tests.test_understand_mapreduce import MRFake

ALL = (*BARE_STAGED, "--batch", "--all")
PATHS = pytest.mark.parametrize("path", ["long", "map-reduce"])


def set_status(db: sa.Engine, eid: int, status: str, merged_into: int | None = None) -> None:
    with db.begin() as conn:
        conn.execute(
            sa.text("UPDATE entity SET status = :s, merged_into = :m WHERE id = :e"),
            {"s": status, "m": merged_into, "e": eid},
        )


def units(db: sa.Engine) -> set[tuple[str, str]]:
    with db.connect() as conn:
        return {(k, h) for k, h in conn.execute(sa.select(WorkUnit.unit_key, WorkUnit.input_hash))}


def site(db: sa.Engine, name: str, status: str, merged_into: int | None = None) -> int:
    eid, _ = seed(db, name, {"/": [HOME]})
    set_status(db, eid, status, merged_into)
    return eid


def assess_site(
    db: sa.Engine, name: str, status: str, merged_into: int | None = None
) -> tuple[int, list[int]]:
    eid, ids = pages(db, name)
    set_status(db, eid, status, merged_into)
    return eid, ids


# --- understand --------------------------------------------------------------------------------


@PATHS
def test_understand_calls_only_for_the_chosen_status(engine, path: str) -> None:  # noqa: F811
    site(engine, "a", STATUS_BORDERLINE)
    keep = site(engine, "b", STATUS_IN_SCOPE)
    site(engine, "c", "merged", keep)
    site(engine, "d", STATUS_IN_SCOPE, keep)  # a merge wins over the status
    fake: Any = (MRFake if path == "map-reduce" else FakeLLM)(response([]))
    result = invoke(fake, "--all", "--status", STATUS_IN_SCOPE, "--path", path)
    assert result.exit_code == 0, result.output
    assert "understood 1 skipped 0 failed 0" in result.output
    assert [b.entity_id for b in briefs(engine)] == [keep]


def test_understand_preflight_counts_the_chosen_status_only(
    engine,  # noqa: F811
    monkeypatch,
) -> None:
    a = site(engine, "a", STATUS_BORDERLINE)
    site(engine, "b", STATUS_BORDERLINE)
    keep = site(engine, "c", STATUS_IN_SCOPE)
    one, _ = _cost_line(invoke(FakeLLM(response([])), "--entity", str(a)).output)
    assert one > 0
    monkeypatch.setenv("DM_LLM_BUDGET_USD", str(one * 1.5))
    fake = FakeLLM(response([]))
    refused = invoke(fake, "--all")  # b and c are owed
    assert refused.exit_code == 2 and fake.prompts == []
    result = invoke(fake, "--all", "--status", STATUS_IN_SCOPE)
    assert result.exit_code == 0, result.output
    assert _cost_line(result.output)[0] == pytest.approx(one, abs=1e-3)
    assert len(fake.prompts) == 1
    assert {b.entity_id for b in briefs(engine)} == {a, keep}


def test_understand_cap_stop_names_the_chosen_status_only(
    engine,  # noqa: F811
    monkeypatch,
) -> None:
    for i in range(8):
        site(engine, f"site{i}", STATUS_BORDERLINE if i % 2 else STATUS_IN_SCOPE)
    posts = _cloud_env(monkeypatch, lambda n: _billed("max_tokens", response([])))
    result = _understand("--status", STATUS_IN_SCOPE)
    assert result.exit_code == 1, result.output
    assert "understood 0 skipped 0 failed 3 not_done 1" in result.output
    assert len(posts) == 3


def test_understand_status_is_not_in_the_unit_hash(engine) -> None:  # noqa: F811
    site(engine, "a", STATUS_IN_SCOPE)
    site(engine, "b", STATUS_BORDERLINE)
    fake = FakeLLM(response([]))
    assert invoke(fake, "--all", "--status", STATUS_IN_SCOPE).exit_code == 0
    filtered = units(engine)
    assert len(filtered) == 1
    everything = invoke(fake, "--all")
    assert "understood 1 skipped 1" in everything.output
    done = units(engine)
    assert filtered < done and len(done) == 2
    again = invoke(fake, "--all", "--status", STATUS_BORDERLINE)  # done without the option
    assert "understood 0 skipped 1" in again.output
    assert units(engine) == done and len(fake.prompts) == 2


def test_understand_without_the_option_takes_every_entity(engine) -> None:  # noqa: F811
    keep = site(engine, "a", STATUS_IN_SCOPE)
    others = [site(engine, "b", STATUS_BORDERLINE), site(engine, "c", "merged", keep)]
    result = invoke(FakeLLM(response([])), "--all")
    assert "understood 3 skipped 0 failed 0" in result.output
    assert {b.entity_id for b in briefs(engine)} == {keep, *others}


def test_iter_digests_filters_across_pages(engine) -> None:  # noqa: F811
    chosen = (STATUS_BORDERLINE, STATUS_IN_SCOPE)
    ids = [site(engine, f"s{i}", chosen[i % 2]) for i in range(6)]
    got = [d.entity_id for d in iter_digests(engine, batch_size=2, status=STATUS_IN_SCOPE)]
    assert got == ids[1::2]


# --- assess ------------------------------------------------------------------------------------


def test_assess_calls_only_for_the_chosen_status_and_limit_counts_after_it(
    engine,  # noqa: F811
    monkeypatch,
) -> None:
    monkeypatch.setattr(cli, "ASSESS_ALL_PAGE", 1)
    assess_site(engine, "a", STATUS_BORDERLINE)
    first, ids1 = assess_site(engine, "b", STATUS_IN_SCOPE)
    assess_site(engine, "c", "merged", first)
    assess_site(engine, "d", STATUS_IN_SCOPE, first)  # a merge wins over the status
    second, ids2 = assess_site(engine, "e", STATUS_IN_SCOPE)
    llm, ver = AssessLLM(good(ids1), good(ids2)), AssessLLM(VERDICT)
    limited = assess(llm, ver, *ALL, "--status", STATUS_IN_SCOPE, "--limit", "1")
    assert limited.exit_code == 0, limited.output
    assert "entities 1 failed 0 adjudicated 0" in limited.output
    assert {r.entity_id for r in assessments(engine)} == {first}
    full = assess(llm, ver, *ALL, "--status", STATUS_IN_SCOPE)
    assert full.exit_code == 0, full.output
    assert "entities 2 failed 0 adjudicated 0" in full.output
    assert {r.entity_id for r in assessments(engine)} == {first, second}
    assert llm.purposes == [assess_staged.BATCH_PURPOSE] * 2


def test_assess_without_brief_line_counts_the_chosen_status(engine) -> None:  # noqa: F811
    keep, ids = assess_site(engine, "a", STATUS_IN_SCOPE)
    for name, status, merged in (
        ("b", STATUS_IN_SCOPE, None),
        ("c", STATUS_BORDERLINE, None),
        ("d", STATUS_BORDERLINE, None),
        ("e", STATUS_IN_SCOPE, keep),
    ):
        eid, _ = seed_assess(engine, name, [ISO_TEXT])
        set_status(engine, eid, status, merged)
    llm, ver = AssessLLM(good(ids)), AssessLLM(VERDICT)
    chosen = assess(llm, ver, *ALL, "--status", STATUS_IN_SCOPE)
    assert chosen.output.rstrip().endswith("entities without brief 1")
    none_left = assess(llm, ver, *ALL, "--status", STATUS_UNSCREENED)
    assert none_left.exit_code == 0 and "without brief" not in none_left.output
    assert assess(llm, ver, *ALL).output.rstrip().endswith("entities without brief 3")


def test_assess_no_chunks_line_is_for_the_chosen_status(engine) -> None:  # noqa: F811
    eid, _ = seed_assess(engine, "a", [])
    store_brief(engine, eid, [])
    set_status(engine, eid, STATUS_BORDERLINE)
    llm = AssessLLM({})
    chosen = assess(llm, llm, *ALL, "--status", STATUS_IN_SCOPE)
    assert chosen.exit_code == 0 and "no-chunks" not in chosen.output
    assert f"entity {eid} skipped no-chunks" in assess(llm, llm, *ALL).output


def test_assess_cap_stop_counts_the_chosen_status_only(engine, monkeypatch) -> None:  # noqa: F811
    seeded = [
        assess_site(engine, f"site{i}", STATUS_BORDERLINE if i % 2 else STATUS_IN_SCOPE)
        for i in range(6)
    ]
    verdict = _billed("tool_use", VERDICT)
    first = _billed("tool_use", good(seeded[0][1]))
    posts = _cloud_env(monkeypatch, script(first, verdict, verdict))
    result = assess_cli(*ALL, "--cloud", "--status", STATUS_IN_SCOPE)
    assert result.exit_code == 1, result.output
    assert len(posts) == 3
    # site2 is refused its call, site4 is only read: two criteria each; no borderline site.
    assert "entities 2 failed 0 adjudicated 0 not_done 4" in result.output


def test_assess_status_is_not_in_the_unit_hash(engine) -> None:  # noqa: F811
    _, ids1 = assess_site(engine, "a", STATUS_IN_SCOPE)
    _, ids2 = assess_site(engine, "b", STATUS_BORDERLINE)
    llm, ver = AssessLLM(good(ids1), good(ids2)), AssessLLM(VERDICT)
    assert assess(llm, ver, *ALL, "--status", STATUS_IN_SCOPE).exit_code == 0
    filtered = units(engine)
    assert len(filtered) == 2 and len(llm.prompts) == 1
    assert "entities 2 failed 0" in assess(llm, ver, *ALL).output
    done = units(engine)
    assert filtered < done and len(done) == 4 and len(llm.prompts) == 2
    assert assess(llm, ver, *ALL, "--status", STATUS_BORDERLINE).exit_code == 0
    assert units(engine) == done and len(llm.prompts) == 2


# --- both: refused options ---------------------------------------------------------------------


def run_either(command: str, *args: str) -> Any:
    if command == "understand":
        return invoke(FakeLLM(response([])), *args)
    return assess(AssessLLM({}), AssessLLM({}), *BARE_STAGED, "--batch", *args)


@pytest.mark.parametrize("command", ["understand", "assess"])
def test_status_needs_all(engine, command: str) -> None:  # noqa: F811
    eid, _ = assess_site(engine, "a", STATUS_IN_SCOPE)
    with mock.patch.object(cli, "_open_engine", side_effect=AssertionError("DB opened")):
        result = run_either(command, "--entity", str(eid), "--status", STATUS_IN_SCOPE)
    assert result.exit_code == 2, result.output
    assert "error: --status needs --all" in result.output
    assert _runs(engine) == 1  # the seeded brief's run


@pytest.mark.parametrize("command", ["understand", "assess"])
@pytest.mark.parametrize("bad", ["bogus", "merged", "", " "])
def test_invalid_status_exits_2_as_crawl_does(engine, command: str, bad: str) -> None:  # noqa: F811
    with mock.patch.object(cli, "_open_engine", side_effect=AssertionError("DB opened")):
        result = run_either(command, "--all", "--status", bad)
    assert result.exit_code == 2, result.output
    valid = ", ".join(sorted({*SCREENED_STATUSES, STATUS_UNSCREENED}))
    assert f"error: invalid --status {bad!r}; valid statuses: {valid}" in result.output
    assert _runs(engine) == 0
