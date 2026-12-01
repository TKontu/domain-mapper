"""PV-01: module PROMPT_VERSION joins the assess / attributes_extract unit hashes (round 367/A1)."""

from __future__ import annotations

import hashlib
import json

from app import cli
from core import assess, attribute_extract
from core.scope_pack import load_scope_pack
from tests.test_cli_assess import (  # noqa: F401  (engine fixture)
    CRIT,
    EXAMPLE_SCOPE,
    FakeLLM,
    _grounded,
    engine,
    invoke,
    seed,
)
from tests.test_cli_attributes_extract import ATTR
from tests.test_cli_attributes_extract import FakeLLM as AttrLLM
from tests.test_cli_attributes_extract import invoke as invoke_attr

TEXT = "Our general terms and conditions are published here."
ATTR_TEXT = "Our agency has a headcount of 42 staff translators."


def test_prompt_version_constants_start_at_v1() -> None:
    assert assess.PROMPT_VERSION == "v1"
    assert attribute_extract.PROMPT_VERSION == "v1"


def test_v1_hashes_equal_pre_change_formula(engine) -> None:
    eid, _ = seed(engine, "acme", [TEXT])
    pack = load_scope_pack(EXAMPLE_SCOPE)
    criterion = cli._find_criterion(pack.rubric, CRIT)
    chunks = cli._chunk_fingerprints(engine, [eid])[eid]
    digest, _ = cli._assess_unit_hash(engine, pack, criterion, eid, 5, 20, None, None)
    pre = json.dumps([pack.scope.id, criterion.canonical_json(), 5, 20, None, None, chunks])
    assert digest == hashlib.sha256(pre.encode()).hexdigest()

    attr = cli._attribute_unit_hash("example", '{"id": "x"}', 5, "c1")
    assert attr == hashlib.sha256(b'example\x00{"id": "x"}\x005\x00c1').hexdigest()


def test_assess_bump_reruns_once_then_skips(engine, monkeypatch) -> None:
    eid, ids = seed(engine, "acme", [TEXT])
    args = ("--entity", str(eid), "--criterion", CRIT)
    assert invoke(FakeLLM(_grounded(ids)), *args).exit_code == 0
    assert invoke(FakeLLM(_grounded(ids)), *args).output.splitlines() == ["skipped 1 unchanged"]

    monkeypatch.setattr(assess, "PROMPT_VERSION", "v2")
    llm = FakeLLM(_grounded(ids))
    bumped = invoke(llm, *args)
    assert bumped.exit_code == 0, bumped.output
    assert "skipped 1" not in bumped.output
    assert len(llm.prompts) == 1

    llm = FakeLLM(_grounded(ids))
    again = invoke(llm, *args)
    assert again.output.splitlines() == ["skipped 1 unchanged"]
    assert llm.prompts == []


def test_attributes_extract_bump_reruns_once_then_skips(engine, monkeypatch) -> None:
    eid, ids = seed(engine, "acme", [ATTR_TEXT])
    parsed = {"value": 42, "quotes": [{"chunk_id": ids[0], "quote": "headcount of 42"}]}
    args = ("--entity", str(eid), "--attribute", ATTR)
    assert invoke_attr(AttrLLM(parsed), *args)[0].exit_code == 0
    assert invoke_attr(AttrLLM(parsed), *args)[0].output.splitlines() == ["skipped 1"]

    monkeypatch.setattr(attribute_extract, "PROMPT_VERSION", "v2")
    fake = AttrLLM(parsed)
    bumped, _ = invoke_attr(fake, *args)
    assert bumped.exit_code == 0, bumped.output
    assert "skipped 1" not in bumped.output
    assert len(fake.prompts) == 1

    fake = AttrLLM(parsed)
    again, _ = invoke_attr(fake, *args)
    assert again.output.splitlines() == ["skipped 1"]
    assert fake.prompts == []
