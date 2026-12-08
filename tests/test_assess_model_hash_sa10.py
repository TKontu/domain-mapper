"""SA-10: extractor/verifier model names join the assess unit hash only when non-default."""

from __future__ import annotations

import hashlib
import json

from app import cli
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
DEFAULTS = ("local-x", "verifier-y")


def _setup(engine):  # noqa: F811
    eid, _ = seed(engine, "acme", [TEXT])
    pack = load_scope_pack(EXAMPLE_SCOPE)
    return eid, pack, cli._find_criterion(pack.rubric, CRIT)


def _hash(engine, eid, pack, criterion, ext, ver):  # noqa: F811
    return cli._assess_unit_hash(
        engine, pack, criterion, eid, 5, 20, None, None,
        extractor_model=ext, verifier_model=ver, default_models=DEFAULTS,
    )[0]  # fmt: skip


def test_default_models_give_todays_hash(engine) -> None:  # noqa: F811
    eid, pack, criterion = _setup(engine)
    chunks = cli._chunk_fingerprints(engine, [eid])[eid]
    pre = json.dumps([pack.scope.id, criterion.canonical_json(), 5, 20, None, None, chunks])
    today = hashlib.sha256(pre.encode()).hexdigest()
    assert cli._assess_unit_hash(engine, pack, criterion, eid, 5, 20, None, None)[0] == today
    assert _hash(engine, eid, pack, criterion, *DEFAULTS) == today


def test_changed_extractor_model_changes_hash(engine) -> None:  # noqa: F811
    eid, pack, criterion = _setup(engine)
    base = _hash(engine, eid, pack, criterion, *DEFAULTS)
    changed = _hash(engine, eid, pack, criterion, "other-extractor", DEFAULTS[1])
    assert changed != base
    assert changed == _hash(engine, eid, pack, criterion, "other-extractor", DEFAULTS[1])


def test_changed_verifier_model_changes_hash(engine) -> None:  # noqa: F811
    eid, pack, criterion = _setup(engine)
    base = _hash(engine, eid, pack, criterion, *DEFAULTS)
    changed = _hash(engine, eid, pack, criterion, DEFAULTS[0], "other-verifier")
    assert changed != base
    assert changed != _hash(engine, eid, pack, criterion, "other-verifier", DEFAULTS[1])


def test_model_change_reruns_done_unit_through_cli(engine, monkeypatch) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", [TEXT])
    args = ("--entity", str(eid), "--criterion", CRIT)
    assert invoke(FakeLLM(_grounded(ids)), *args).exit_code == 0
    assert invoke(FakeLLM(_grounded(ids)), *args).output.splitlines() == ["skipped 1 unchanged"]

    monkeypatch.setattr(FakeLLM, "model", "fake-local-2")
    llm = FakeLLM(_grounded(ids))
    rerun = invoke(llm, *args)
    assert rerun.exit_code == 0, rerun.output
    assert "skipped 1" not in rerun.output
    assert len(llm.prompts) == 1
