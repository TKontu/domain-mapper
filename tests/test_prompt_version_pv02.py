"""PV-02: screen/verify PROMPT_VERSION joins the screen digest / assess unit hash (round 370/A1)."""

from __future__ import annotations

import hashlib
import json

from app import cli
from core import screen, verify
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

TEXT = "Our general terms and conditions are published here."


def test_prompt_version_constants() -> None:
    assert screen.PROMPT_VERSION == "v2"  # SC-06: the prompt asks for enough_text
    assert verify.PROMPT_VERSION == "v1"


def test_screen_digest_v1_omits_the_version_and_bump_changes_it(monkeypatch) -> None:
    # SC-08: the temperature always joins; "v1" itself still does not.
    pre = hashlib.sha256(b"example\x00some text\x00temperature=0.0").hexdigest()
    assert cli._screen_unit_digest("example", "some text") != pre  # the current version (v2)
    monkeypatch.setattr(screen, "PROMPT_VERSION", "v1")
    assert cli._screen_unit_digest("example", "some text") == pre
    monkeypatch.setattr(screen, "PROMPT_VERSION", "v2")
    bumped = cli._screen_unit_digest("example", "some text")
    assert bumped != pre
    assert bumped == cli._screen_unit_digest("example", "some text")


def test_assess_hash_v1_equals_pre_change_formula(engine) -> None:
    eid, _ = seed(engine, "acme", [TEXT])
    pack = load_scope_pack(EXAMPLE_SCOPE)
    criterion = cli._find_criterion(pack.rubric, CRIT)
    chunks = cli._chunk_fingerprints(engine, [eid])[eid]
    digest, _ = cli._assess_unit_hash(engine, pack, criterion, eid, 5, 20, None, None)
    pre = json.dumps([pack.scope.id, criterion.canonical_json(), 5, 20, None, None, chunks])
    assert digest == hashlib.sha256(pre.encode()).hexdigest()


def test_verify_bump_reruns_assess_once_then_skips(engine, monkeypatch) -> None:
    eid, ids = seed(engine, "acme", [TEXT])
    args = ("--entity", str(eid), "--criterion", CRIT)
    assert invoke(FakeLLM(_grounded(ids)), *args).exit_code == 0
    assert invoke(FakeLLM(_grounded(ids)), *args).output.splitlines() == ["skipped 1 unchanged"]

    monkeypatch.setattr(verify, "PROMPT_VERSION", "v2")
    llm = FakeLLM(_grounded(ids))
    bumped = invoke(llm, *args)
    assert bumped.exit_code == 0, bumped.output
    assert "skipped 1" not in bumped.output
    assert len(llm.prompts) == 1

    llm = FakeLLM(_grounded(ids))
    again = invoke(llm, *args)
    assert again.output.splitlines() == ["skipped 1 unchanged"]
    assert llm.prompts == []
