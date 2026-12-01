"""PV-03: optional rubric.yaml ``version`` joins the assess unit hash (round 372/A1)."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from app import cli
from core.scope_pack import Rubric, ScopePack, load_scope_pack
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


def _versioned(pack: ScopePack, version: str | None) -> ScopePack:
    rubric = pack.rubric.model_copy(update={"version": version})
    return pack.model_copy(update={"rubric": rubric})


def _patch_version(monkeypatch, version: str | None) -> None:
    real = cli.load_scope_pack
    monkeypatch.setattr(cli, "load_scope_pack", lambda scope: _versioned(real(scope), version))


def test_example_pack_has_no_rubric_version() -> None:
    assert load_scope_pack(EXAMPLE_SCOPE).rubric.version is None
    raw = yaml.safe_load((Path(EXAMPLE_SCOPE) / "rubric.yaml").read_text())
    assert "version" not in raw


def test_unset_version_hash_equals_pre_change_formula(engine) -> None:
    eid, _ = seed(engine, "acme", [TEXT])
    pack = load_scope_pack(EXAMPLE_SCOPE)
    criterion = cli._find_criterion(pack.rubric, CRIT)
    chunks = cli._chunk_fingerprints(engine, [eid])[eid]
    digest, _ = cli._assess_unit_hash(engine, pack, criterion, eid, 5, 20, None, None)
    pre = json.dumps([pack.scope.id, criterion.canonical_json(), 5, 20, None, None, chunks])
    assert digest == hashlib.sha256(pre.encode()).hexdigest()


def test_version_changes_hash_and_bump_changes_again(engine) -> None:
    eid, _ = seed(engine, "acme", [TEXT])
    pack = load_scope_pack(EXAMPLE_SCOPE)
    criterion = cli._find_criterion(pack.rubric, CRIT)

    def h(p: ScopePack) -> str:
        return cli._assess_unit_hash(engine, p, criterion, eid, 5, 20, None, None)[0]

    base, v1, v2 = h(pack), h(_versioned(pack, "1")), h(_versioned(pack, "2"))
    assert len({base, v1, v2}) == 3
    assert v1 == h(_versioned(pack, "1"))


def test_loader_accepts_string_version(tmp_path) -> None:
    dest = tmp_path / "pack"
    shutil.copytree(EXAMPLE_SCOPE, dest)
    path = dest / "rubric.yaml"
    raw = yaml.safe_load(path.read_text())
    path.write_text(yaml.safe_dump({"version": "2026-12", **raw}))
    assert load_scope_pack(dest).rubric.version == "2026-12"
    with pytest.raises(ValidationError):
        Rubric.model_validate({**raw, "version": ["not", "a", "string"]})


def test_setting_version_reruns_assess_once_then_skips(engine, monkeypatch) -> None:
    eid, ids = seed(engine, "acme", [TEXT])
    args = ("--entity", str(eid), "--criterion", CRIT)
    assert invoke(FakeLLM(_grounded(ids)), *args).exit_code == 0
    assert invoke(FakeLLM(_grounded(ids)), *args).output.splitlines() == ["skipped 1 unchanged"]

    _patch_version(monkeypatch, "2")
    llm = FakeLLM(_grounded(ids))
    bumped = invoke(llm, *args)
    assert bumped.exit_code == 0, bumped.output
    assert "skipped 1" not in bumped.output
    assert len(llm.prompts) == 1

    llm = FakeLLM(_grounded(ids))
    again = invoke(llm, *args)
    assert again.output.splitlines() == ["skipped 1 unchanged"]
    assert llm.prompts == []
