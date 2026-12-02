"""BO-13: opt-in ``--partial-support`` extraction-prompt addendum (staged assess).

Offline only (fake model clients). Default prompts stay byte-identical to the base goldens.
"""

from __future__ import annotations

import re

import sqlalchemy as sa
from sqlalchemy.orm import Session

from core import assess_staged
from core.runs import WorkUnit
from tests.test_assess_calibrate_weak import BATCH_GOLDEN, SINGLE_GOLDEN, _batch, _sha, _single
from tests.test_assess_staged import FakeLLM, invoke, offering, store_brief
from tests.test_cli_assess import assessments, engine, seed  # noqa: F401

PS = assess_staged.PARTIAL_SUPPORT if hasattr(assess_staged, "PARTIAL_SUPPORT") else "\0"


def test_default_prompts_unchanged() -> None:
    assert _sha(_single()) == SINGLE_GOLDEN
    assert _sha(_batch()) == BATCH_GOLDEN
    assert _sha(_single(partial_support=False)) == SINGLE_GOLDEN
    assert _sha(_batch(partial_support=False)) == BATCH_GOLDEN


def test_flag_adds_text_once_after_discipline() -> None:
    for prompt, default in ((_single(partial_support=True), _single()),
                            (_batch(partial_support=True), _batch())):  # fmt: skip
        assert prompt.count(PS) == 1
        d = assess_staged.DISCIPLINE
        assert prompt.index(PS) == prompt.index(d) + len(d)
        assert prompt.replace(PS, "", 1) == default


def test_flag_follows_calibrate_weak_when_both() -> None:
    prompt = _single(partial_support=True, calibrate_weak=True)
    cw = assess_staged.CALIBRATE_WEAK
    assert prompt.index(PS) == prompt.index(cw) + len(cw)


def test_text_is_neutral_and_versioned() -> None:
    assert assess_staged.PARTIAL_SUPPORT_VERSION == "bo13-ps-v1"
    text = PS.lower()
    words = set(re.findall(r"[a-z]+", text))
    assert not words & {"iso", "translation", "certified", "certification", "terms", "language"}
    assert not re.search(r"\d", text)
    assert "silent" in text and "partial" in text and "own pages" in text


def test_cli_partial_support_needs_staged(engine) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", ["Text."])
    result = invoke(
        FakeLLM({}), FakeLLM({}), "--entity", str(eid), "--criterion", "iso17100",
        "--no-staged", "--partial-support",
    )  # fmt: skip
    assert result.exit_code == 2
    assert "--partial-support needs --staged" in result.output
    assert assessments(engine) == []


def test_cli_partial_support_changes_prompt_and_hash(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", ["We deliver certified translation under ISO 17100 ourselves."])
    store_brief(engine, eid, [offering(ids[0])])
    args = ("--entity", str(eid), "--criterion", "iso17100", "--no-subject-match",
            "--no-gate-ceiling", "--no-conjunct-cap", "--quote-vote", "1")  # fmt: skip
    llm = FakeLLM({"status": "silent", "quotes": [], "rationale": "No."})
    first = invoke(llm, FakeLLM({}), *args)
    assert first.exit_code == 0, first.output
    flagged = invoke(llm, FakeLLM({}), *args, "--partial-support")
    assert flagged.exit_code == 0, flagged.output
    assert "skipped 1" not in flagged.output
    assert len(llm.prompts) == 2
    assert PS not in llm.prompts[0]
    assert llm.prompts[1].count(PS) == 1
    with Session(engine) as session:
        hashes = [u.input_hash for u in session.scalars(sa.select(WorkUnit))]
    assert len(set(hashes)) == 2


def test_cli_batch_partial_support_reaches_batch_prompt(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", ["We deliver certified translation under ISO 17100 ourselves."])
    store_brief(engine, eid, [offering(ids[0])])
    llm = FakeLLM({"answers": []}, {"status": "silent", "quotes": [], "rationale": "No."})
    result = invoke(
        llm, FakeLLM({}), "--entity", str(eid), "--staged", "--batch", "--partial-support"
    )
    assert llm.prompts, result.output
    assert all(p.count(PS) == 1 for p in llm.prompts)
