"""BO-10: a brief built against a different pack offering list does not silently gate pairs."""

from __future__ import annotations

import json
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Session

from app import cli
from core import assess_staged
from core.assess import SILENT
from core.digest import build_digest
from core.brief_store import BriefInput, record_entity_brief
from core.understand import offering_hash
from tests.test_assess_staged import (
    BARE_STAGED,
    ISO,
    PACK,
    FakeLLM,
    brief,
    invoke,
    item,
    offering,
)
from tests.test_cli_assess import assessments, engine, seed  # noqa: F401

CURRENT = offering_hash(PACK.rubric.offerings)


def _store(
    db: sa.Engine, eid: int, items: list[Any], offer_hash: str | None, digest: str | None = None
) -> int:
    from core.runs import Run

    digest = build_digest(db, eid).sha256 if digest is None else digest
    with Session(db) as session, session.begin():
        run = Run(stage="understand", status="finished")
        session.add(run)
        session.flush()
        rid = run.id
    b = BriefInput(
        eid, digest, "A provider.", json.dumps([{"role": "performer"}]), None, "own_site",
        "{}", "long", "fake", "cv05-v1", rid, offering_hash=offer_hash,
    )  # fmt: skip
    with Session(db) as session:
        return record_entity_brief(session, b, items)


def test_brief_stale_states() -> None:
    assert assess_staged.brief_stale(brief(), CURRENT) is None
    fresh = brief().__class__(**{**brief().__dict__, "offering_hash": CURRENT})
    stale = brief().__class__(**{**brief().__dict__, "offering_hash": "f" * 64})
    assert assess_staged.brief_stale(fresh, CURRENT) is False
    assert assess_staged.brief_stale(stale, CURRENT) is True


def test_gate_stale_skips_not_in_inventory_only() -> None:
    assert assess_staged.gate(ISO, brief(), stale=True) == assess_staged.GateResult(None)
    assert assess_staged.gate(ISO, brief()) == assess_staged.GateResult("not_in_inventory")
    weak = brief(item(confidence="low"))
    assert assess_staged.gate(ISO, weak, stale=True).reason == "weak_delivery_evidence"


def _run_cli(
    db: sa.Engine, offer_hash: str | None, digest: str | None = None
) -> tuple[Any, list[str]]:
    cli._STALE_WARNED.clear()
    cli._DIGEST_SHA.clear()
    eid, ids = seed(db, "acme", ["We deliver certified translation under ISO 17100 ourselves."])
    _store(db, eid, [], offer_hash, digest)  # empty inventory
    llm = FakeLLM({"status": SILENT, "quotes": [], "rationale": "None."})
    ver = FakeLLM({"status": SILENT, "self_quotes": [], "reason": "None."})
    result = invoke(llm, ver, "--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED)
    assert result.exit_code == 0, result.output
    return result, llm.prompts


def test_cli_stale_brief_not_gated_and_warns_once(engine) -> None:  # noqa: F811
    cli._STALE_WARNED.clear()
    result, prompts = _run_cli(engine, "f" * 64)
    assert len(prompts) == 1  # not gated: the model is asked
    [row] = assessments(engine)
    assert row.abstain_reason != "not_in_inventory"
    assert result.output.count("stale") == 1
    assert "landscape understand" in result.output


def test_cli_fresh_brief_gate_unchanged(engine) -> None:  # noqa: F811
    cli._STALE_WARNED.clear()
    result, prompts = _run_cli(engine, CURRENT)
    assert prompts == []
    [row] = assessments(engine)
    assert row.abstain_reason == "not_in_inventory"
    assert "stale" not in result.output


def test_cli_unknown_brief_warns_and_gate_unchanged(engine) -> None:  # noqa: F811
    cli._STALE_WARNED.clear()
    result, prompts = _run_cli(engine, None)
    assert prompts == []
    [row] = assessments(engine)
    assert row.abstain_reason == "not_in_inventory"
    assert result.output.count("no stored offering hash") == 1


def test_digest_stale_states() -> None:
    b = brief()
    assert assess_staged.digest_stale(b, b.digest_sha256) is False
    assert assess_staged.digest_stale(b, "e" * 64) is True
    fresh = b.__class__(**{**b.__dict__, "offering_hash": CURRENT})
    assert assess_staged.brief_stale(fresh, CURRENT, b.digest_sha256) is False
    assert assess_staged.brief_stale(fresh, CURRENT, "e" * 64) is True
    assert assess_staged.brief_stale(b, CURRENT, "e" * 64) is True  # mismatch beats unknown


def test_cli_digest_stale_brief_not_gated_and_warns_once(engine) -> None:  # noqa: F811
    # brief built on digest X; current chunks give digest Y
    result, prompts = _run_cli(engine, CURRENT, "d" * 64)
    assert len(prompts) == 1  # not gated: the model is asked
    [row] = assessments(engine)
    assert row.abstain_reason != "not_in_inventory"
    assert result.output.count("digest mismatch") == 1
    assert result.output.count("warning: entity") == 1
    assert "landscape understand" in result.output


def test_cli_digest_changed_chunks_detected(engine, monkeypatch) -> None:  # noqa: F811
    cli._STALE_WARNED.clear()
    cli._DIGEST_SHA.clear()
    eid, _ = seed(engine, "acme", ["We deliver certified translation under ISO 17100 ourselves."])
    _store(engine, eid, [], CURRENT)  # matches current digest
    from core.chunk_store import ChunkRow

    with Session(engine) as session, session.begin():
        session.execute(sa.update(ChunkRow).values(text="Changed page text."))
    calls: list[int] = []
    real = cli.build_digest
    monkeypatch.setattr(cli, "build_digest", lambda e, i, **kw: calls.append(i) or real(e, i))
    llm = FakeLLM({"status": SILENT, "quotes": [], "rationale": "None."})
    ver = FakeLLM({"status": SILENT, "self_quotes": [], "reason": "None."})
    result = invoke(llm, ver, "--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED)
    assert result.exit_code == 0, result.output
    assert result.output.count("digest mismatch") == 1
    assert calls == [eid]  # built once per entity per process


def test_cli_matching_digest_gate_unchanged(engine) -> None:  # noqa: F811
    result, prompts = _run_cli(engine, CURRENT)
    assert prompts == []
    [row] = assessments(engine)
    assert row.abstain_reason == "not_in_inventory"
    assert "warning: entity" not in result.output
