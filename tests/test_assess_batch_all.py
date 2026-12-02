"""CV-07-ALL: ``landscape assess --staged --batch --all [--limit N]``.

Fake model clients only; SQLite under a temp dir; ``scopes/_example`` only.
"""

from __future__ import annotations

from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from core import assess_staged
from core.runs import FAILED, FINISHED, Run
from tests.test_assess_staged import FakeLLM, invoke, offering, store_brief
from tests.test_assess_staged_batch import (
    ISO_TEXT,
    TERMS_TEXT,
    VERDICT,
    FailingLLM,
    answer,
)
from tests.test_cli_assess import assessments, engine, seed  # noqa: F401

# CV-15: staged is the CLI default; these tests pin the pre-CV-15 bare staged chain.
BARE_STAGED = (
    "--staged",
    "--no-gate-ceiling",
    "--no-subject-match",
    "--no-conjunct-cap",
    "--quote-vote",
    "1",
)


def good(ids: list[int]) -> dict[str, Any]:
    return {
        "answers": [
            answer("iso17100", "standard", ids[0], "certified translation under ISO 17100"),
            answer("public_terms", "standard", ids[1], "general terms and conditions"),
        ]
    }


def runs(db: sa.Engine) -> list[Run]:
    with Session(db) as session:
        return list(session.scalars(sa.select(Run).where(Run.stage == "assess")))


def pages(db: sa.Engine, name: str) -> tuple[int, list[int]]:
    eid, ids = seed(db, name, [ISO_TEXT, TERMS_TEXT])
    store_brief(db, eid, [offering(ids[0])])
    return eid, ids


def population(db: sa.Engine) -> tuple[tuple[int, list[int]], tuple[int, list[int]], int, int]:
    a = pages(db, "alpha")
    b = pages(db, "beta")
    no_brief, _ = seed(db, "nobrief", [ISO_TEXT, TERMS_TEXT])
    no_chunks, _ = seed(db, "nochunks", [])
    store_brief(db, no_chunks, [])
    return a, b, no_brief, no_chunks


class Combo(FakeLLM):
    """Batch calls go to ``batch``, single calls to ``single``."""

    def __init__(self, batch: FakeLLM, single: FakeLLM) -> None:
        super().__init__({})
        self.batch, self.single = batch, single

    def complete(self, prompt: str, *, purpose: str, **kw: Any) -> Any:
        target = self.batch if purpose == assess_staged.BATCH_PURPOSE else self.single
        return target.complete(prompt, purpose=purpose, **kw)


def test_all_streams_entities_with_briefs_one_run(engine) -> None:  # noqa: F811
    (ea, ia), (eb, ib), no_brief, no_chunks = population(engine)
    llm, ver = FakeLLM(good(ia), good(ib)), FakeLLM(VERDICT)
    result = invoke(llm, ver, *BARE_STAGED, "--batch", "--all")
    assert result.exit_code == 0, result.output
    assert f"entity {ea} criteria 2 failed 0 adjudicated 0" in result.output
    assert f"entity {eb} criteria 2 failed 0 adjudicated 0" in result.output
    assert f"entity {no_chunks} skipped no-chunks" in result.output
    assert f"entity {no_brief} " not in result.output
    assert "entities 2 failed 0 adjudicated 0" in result.output
    assert result.output.rstrip().endswith("entities without brief 1")
    assert llm.purposes == [assess_staged.BATCH_PURPOSE] * 2
    assert {(r.entity_id, r.criterion_id) for r in assessments(engine)} == {
        (e, c) for e in (ea, eb) for c in ("iso17100", "public_terms")
    }
    [run] = runs(engine)
    assert run.status == FINISHED
    again = invoke(llm, ver, *BARE_STAGED, "--batch", "--all")
    assert again.exit_code == 0, again.output
    assert len(llm.prompts) == 2  # unit hashes unchanged: done units skipped


def test_all_adjudicated_exits_1_after_every_entity(engine) -> None:  # noqa: F811
    (ea, ia), (eb, ib), _, _ = population(engine)
    bad = good(ia)
    bad["answers"][0] = answer("iso17100", "standard", ia[0], "words that are on no page")
    result = invoke(FakeLLM(bad, good(ib)), FakeLLM(VERDICT), *BARE_STAGED, "--batch", "--all")
    assert result.exit_code == 1, result.output
    assert f"entity {ea} criteria 2 failed 0 adjudicated 1" in result.output
    assert f"entity {eb} criteria 2 failed 0 adjudicated 0" in result.output
    assert "entities 2 failed 0 adjudicated 1" in result.output
    [run] = runs(engine)
    assert run.status == FINISHED


def test_all_failed_unit_closes_run_failed(engine) -> None:  # noqa: F811
    (ea, _), (eb, ib), _, _ = population(engine)
    # first entity: the batch call and every single fallback fail; second entity succeeds
    llm = Combo(
        FailingLLM(assess_staged.BATCH_PURPOSE, 1, good(ib)),
        FailingLLM(assess_staged.PURPOSE, 0, {}),
    )
    result = invoke(llm, FakeLLM(VERDICT), *BARE_STAGED, "--batch", "--all")
    assert result.exit_code == 1, result.output
    assert f"entity {ea} criteria 2 failed 2 adjudicated 0" in result.output
    assert f"entity {eb} criteria 2 failed 0 adjudicated 0" in result.output
    assert "entities 2 failed 2 adjudicated 0" in result.output
    [run] = runs(engine)
    assert run.status == FAILED


def test_all_limit_caps_entities(engine) -> None:  # noqa: F811
    (ea, ia), (eb, _), _, _ = population(engine)
    result = invoke(
        FakeLLM(good(ia)), FakeLLM(VERDICT), *BARE_STAGED, "--batch", "--all", "--limit", "1"
    )
    assert result.exit_code == 0, result.output
    assert f"entity {ea} criteria 2" in result.output
    assert f"entity {eb} " not in result.output
    assert "entities 1 failed 0 adjudicated 0" in result.output


@pytest.mark.parametrize(
    "args",
    [
        (*BARE_STAGED, "--batch", "--all", "--entity", "1"),
        ("--all",),
        (*BARE_STAGED, "--all"),
        ("--no-staged", "--batch", "--all"),
        (*BARE_STAGED, "--batch", "--all", "--criterion", "iso17100"),
        (*BARE_STAGED, "--batch", "--entity", "1", "--limit", "1"),
        (*BARE_STAGED, "--batch", "--all", "--limit", "0"),
    ],
)
def test_invalid_all_flags_exit_2_no_run(engine, args: tuple[str, ...]) -> None:  # noqa: F811
    result = invoke(FakeLLM({}), FakeLLM({}), *args)
    assert result.exit_code == 2, result.output
    assert "No such option" not in result.output
    assert "error: " in result.output and "--all" in result.output
    assert runs(engine) == []


def test_all_no_brief_line_absent_when_every_entity_has_brief(engine) -> None:  # noqa: F811
    (_, ia), (_, ib) = pages(engine, "alpha"), pages(engine, "beta")
    result = invoke(FakeLLM(good(ia), good(ib)), FakeLLM(VERDICT), *BARE_STAGED, "--batch", "--all")
    assert result.exit_code == 0, result.output
    assert "without brief" not in result.output
