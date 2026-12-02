"""CV-10 calibration: opt-in ``--calibrate-weak`` rule at the silent/weak boundary.

Offline only (fake model clients). The default prompts and unit hashes must stay byte-identical
to the pre-flag base; the golden digests below were computed at base e2be39c.
"""

from __future__ import annotations

import hashlib
import re

import sqlalchemy as sa
from sqlalchemy.orm import Session

from core import assess_staged
from core.runs import WorkUnit
from tests.test_assess_staged import (
    ISO,
    RUBRIC,
    TERMS,
    FakeLLM,
    brief,
    invoke,
    item,
    offering,
    store_brief,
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


SINGLE_GOLDEN = "e1d685604c1182ab39ddde2a47721a95bfaffe924bfb3aa69249f99bb76fad5a"
BATCH_GOLDEN = "2c6386ecffa43ba3090dbd2e00d740c8d066933b75d5106160644e7116386cba"


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _single(**kw: bool) -> str:
    it = item()
    return assess_staged.build_staged_prompt(RUBRIC, ISO, [(1, "Text.")], brief(it), [it], **kw)


def _batch(**kw: bool) -> str:
    it = item()
    units = [
        (assess_staged.BatchUnit(ISO, ((1, "Text."),), (it,)), [(1, "Text.")]),
        (assess_staged.BatchUnit(TERMS, ((2, "Terms."),), ()), [(2, "Terms.")]),
    ]
    return assess_staged.build_batch_prompt(RUBRIC, units, brief(it), **kw)


def test_default_prompts_identical_to_base() -> None:
    assert _sha(_single()) == SINGLE_GOLDEN
    assert _sha(_batch()) == BATCH_GOLDEN
    assert _sha(_single(calibrate_weak=False)) == SINGLE_GOLDEN
    assert assess_staged.CALIBRATE_WEAK not in _single()


def test_flag_adds_rule_exactly_once_after_discipline() -> None:
    for prompt, default in ((_single(calibrate_weak=True), _single()),
                            (_batch(calibrate_weak=True), _batch())):  # fmt: skip
        assert prompt.count(assess_staged.CALIBRATE_WEAK) == 1
        assert prompt.count(assess_staged.DISCIPLINE) == 1
        assert prompt.index(assess_staged.CALIBRATE_WEAK) == prompt.index(
            assess_staged.DISCIPLINE
        ) + len(assess_staged.DISCIPLINE)
        assert prompt.replace(assess_staged.CALIBRATE_WEAK, "", 1) == default


def test_rule_text_is_neutral() -> None:
    text = assess_staged.CALIBRATE_WEAK.lower()
    words = set(re.findall(r"[a-z]+", text))
    banned = {"iso", "translation", "certified", "certification", "terms", "language"}
    assert not words & banned
    assert not re.search(r"\d", text)
    assert "silent" in text and "own pages" in text


def test_cli_calibrate_weak_needs_staged(engine) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", ["Text."])
    result = invoke(
        FakeLLM({}), FakeLLM({}), "--entity", str(eid), "--criterion", "iso17100",
        "--no-staged", "--calibrate-weak",
    )  # fmt: skip
    assert result.exit_code == 2
    assert "--calibrate-weak needs --staged" in result.output
    assert assessments(engine) == []


def test_cli_calibrate_weak_changes_prompt_and_hash(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", ["We deliver certified translation under ISO 17100 ourselves."])
    store_brief(engine, eid, [offering(ids[0])])
    args = ("--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED)
    answer = {"status": "silent", "quotes": [], "rationale": "No."}
    llm = FakeLLM(answer)
    first = invoke(llm, FakeLLM({}), *args)
    assert first.exit_code == 0, first.output
    again = invoke(llm, FakeLLM({}), *args)
    assert "skipped 1" in again.output
    calibrated = invoke(llm, FakeLLM({}), *args, "--calibrate-weak")
    assert calibrated.exit_code == 0, calibrated.output
    assert "skipped 1" not in calibrated.output
    assert len(llm.prompts) == 2
    assert assess_staged.CALIBRATE_WEAK not in llm.prompts[0]
    assert llm.prompts[1].count(assess_staged.CALIBRATE_WEAK) == 1
    with Session(engine) as session:
        hashes = [u.input_hash for u in session.scalars(sa.select(WorkUnit))]
    assert len(set(hashes)) == 2


def test_cli_batch_calibrate_weak_reaches_batch_prompt(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", ["We deliver certified translation under ISO 17100 ourselves."])
    store_brief(engine, eid, [offering(ids[0])])
    llm = FakeLLM({"answers": []}, {"status": "silent", "quotes": [], "rationale": "No."})
    result = invoke(
        llm, FakeLLM({}), "--entity", str(eid), *BARE_STAGED, "--batch", "--calibrate-weak"
    )
    assert llm.prompts, result.output
    assert all(p.count(assess_staged.CALIBRATE_WEAK) == 1 for p in llm.prompts)
