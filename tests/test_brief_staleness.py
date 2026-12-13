"""BO-10, BO-15, ASSESS-719: a stale brief neither closes nor opens an inventory question.

The pair is deferred: no model call, no answer row, until ``landscape understand`` rebuilt it."""

from __future__ import annotations

import json
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app import cli
from core import assess_staged
from core.assess import SILENT
from core.digest import DEFAULT_CAP, build_digest
from core.brief_store import BriefInput, record_entity_brief
from core.runs import WorkUnit
from core.understand import offering_hash
from tests.test_assess_staged import (
    BARE_STAGED,
    ISO,
    PACK,
    TERMS,
    FakeLLM,
    brief,
    invoke,
    item,
    offering,
)
from tests.test_cli_assess import assessments, engine, seed  # noqa: F401

CURRENT = offering_hash(PACK.rubric.offerings)
DEFERRED = "deferred: profile is stale, rebuild it with landscape understand"


def _store(
    db: sa.Engine,
    eid: int,
    items: list[Any],
    offer_hash: str | None,
    digest: str | None = None,
    digest_cap: int | None = None,
) -> int:
    from core.runs import Run

    if digest is None:
        digest = build_digest(db, eid, cap=digest_cap or DEFAULT_CAP).sha256
    with Session(db) as session, session.begin():
        run = Run(stage="understand", status="finished")
        session.add(run)
        session.flush()
        rid = run.id
    b = BriefInput(
        eid, digest, "A provider.", json.dumps([{"role": "performer"}]), None, "own_site",
        "{}", "long", "fake", "cv05-v1", rid, offering_hash=offer_hash, digest_cap=digest_cap,
    )  # fmt: skip
    with Session(db) as session:
        return record_entity_brief(session, b, items)


def test_brief_stale_states() -> None:
    assert assess_staged.brief_stale(brief(), CURRENT) is None
    fresh = brief().__class__(**{**brief().__dict__, "offering_hash": CURRENT})
    stale = brief().__class__(**{**brief().__dict__, "offering_hash": "f" * 64})
    assert assess_staged.brief_stale(fresh, CURRENT) is False
    assert assess_staged.brief_stale(stale, CURRENT) is True


def test_gate_stale_defers_missing_offering_only() -> None:
    deferred = assess_staged.gate(ISO, brief(), stale=True)
    assert deferred == assess_staged.GateResult(None, deferred=True)
    assert assess_staged.gate_ceiling(PACK.rubric, ISO, brief(), deferred) is None
    assert assess_staged.gate(ISO, brief()) == assess_staged.GateResult("not_in_inventory")
    weak = brief(item(confidence="low"))
    assert assess_staged.gate(ISO, weak, stale=True).reason == "weak_delivery_evidence"
    assert assess_staged.gate(ISO, brief(item()), stale=True).items == (item(),)
    assert assess_staged.gate(TERMS, brief(), stale=True) == assess_staged.GateResult(None)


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


def _units(db: sa.Engine) -> int:
    with Session(db) as session:
        return session.scalar(sa.select(sa.func.count()).select_from(WorkUnit)) or 0


def test_cli_stale_brief_defers_and_warns_once(engine) -> None:  # noqa: F811
    result, prompts = _run_cli(engine, "f" * 64)
    assert prompts == [] and assessments(engine) == [] and _units(engine) == 0
    assert result.output.count("warning: entity") == 1
    assert f"{DEFERRED} 1" in result.output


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


def test_cli_digest_stale_brief_defers_and_warns_once(engine) -> None:  # noqa: F811
    # brief built on digest X; current chunks give digest Y
    result, prompts = _run_cli(engine, CURRENT, "d" * 64)
    assert prompts == [] and assessments(engine) == [] and _units(engine) == 0
    assert result.output.count("digest mismatch") == 1
    assert result.output.count("warning: entity") == 1
    assert f"{DEFERRED} 1" in result.output


def test_cli_deferred_keeps_the_earlier_answer_and_asks_after_rebuild(engine) -> None:  # noqa: F811
    """The gate ceiling would ask a closed question, so it must not ask a deferred one either."""
    from tests.test_assess_staged import offering as delivered

    cli._STALE_WARNED.clear()
    cli._DIGEST_SHA.clear()
    eid, ids = seed(engine, "acme", ["We deliver certified translation under ISO 17100 ourselves."])
    llm = FakeLLM({"status": SILENT, "quotes": [], "rationale": "None."})
    ver = FakeLLM({"status": SILENT, "self_quotes": [], "reason": "None."})
    args = ("--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED, "--gate-ceiling")
    _store(engine, eid, [], CURRENT)
    assert invoke(llm, ver, *args).exit_code == 0
    [earlier] = assessments(engine)
    asked, units = len(llm.prompts), _units(engine)

    _store(engine, eid, [], "f" * 64)
    result = invoke(llm, ver, *args)
    assert result.exit_code == 0 and f"{DEFERRED} 1" in result.output
    assert len(llm.prompts) == asked and _units(engine) == units
    assert [r.id for r in assessments(engine)] == [earlier.id]

    _store(engine, eid, [delivered(ids[0])], CURRENT)  # landscape understand
    result = invoke(llm, ver, *args)
    assert result.exit_code == 0 and DEFERRED not in result.output
    assert len(llm.prompts) == asked + 1
    assert len(assessments(engine)) == 2


@pytest.mark.parametrize("scope", ["entity", "all"])
def test_cli_batch_defers_and_counts(engine, scope) -> None:  # noqa: F811
    cli._STALE_WARNED.clear()
    cli._DIGEST_SHA.clear()
    eid, _ = seed(engine, "acme", ["We deliver certified translation under ISO 17100 ourselves."])
    _store(engine, eid, [], "f" * 64)
    silent = {"status": SILENT, "quotes": [], "rationale": "None."}
    llm = FakeLLM({"results": []}, silent)  # the batch falls back to a single call
    which = ("--entity", str(eid)) if scope == "entity" else ("--all",)
    result = invoke(llm, FakeLLM({"status": SILENT}), *which, "--batch", *BARE_STAGED)
    assert f"criterion iso17100 {DEFERRED}" in result.output
    assert not [p for p in llm.prompts if "iso17100" in p]
    assert "iso17100" not in {r.criterion_id for r in assessments(engine)}
    stored = {c.id for t in PACK.rubric.topics for c in t.criteria if not c.requires}
    assert {r.criterion_id for r in assessments(engine)} == stored
    deferred = sum(1 for t in PACK.rubric.topics for c in t.criteria if c.requires)
    assert f"skipped 0 deferred {deferred}" in result.output
    if scope == "all":
        assert f"entities 1 failed 0 adjudicated 0 deferred {deferred}" in result.output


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


def _add_page(db: sa.Engine, eid: int, name: str, text: str) -> None:
    """A second page for ``eid`` so a smaller digest cap drops whole pages."""
    from datetime import UTC, datetime

    from core.chunk_store import ChunkRow
    from core.snapshot_store import SnapshotRow

    with Session(db) as session, session.begin():
        snap = SnapshotRow(
            entity_id=eid,
            url=f"https://{name}.example/zz-about",
            final_url=f"https://{name}.example/zz-about",
            content_type="text/html",
            sha256="1" * 64,
            fetched_at=datetime.now(UTC),
            source_kind="web",
        )
        session.add(snap)
        session.flush()
        session.add(
            ChunkRow(
                snapshot_id=snap.id, seq=0, text=text, page=None, heading_path=["S"],
                char_start=0, char_end=len(text),
            )
        )  # fmt: skip


def _capped_seed(db: sa.Engine) -> tuple[int, int]:
    """Entity with two pages and a non-default cap that keeps only the first one."""
    cli._STALE_WARNED.clear()
    cli._DIGEST_SHA.clear()
    eid, _ = seed(db, "acme", ["We deliver certified translation under ISO 17100 ourselves."])
    _add_page(db, eid, "acme", "About us: a team of linguists.")
    full = build_digest(db, eid)
    cap = full.chars - 1
    assert cap != DEFAULT_CAP
    small = build_digest(db, eid, cap=cap)
    assert small.pages_included == 1 and small.sha256 != full.sha256
    return eid, cap


def _invoke_assess(eid: int) -> tuple[Any, list[str]]:
    llm = FakeLLM({"status": SILENT, "quotes": [], "rationale": "None."})
    ver = FakeLLM({"status": SILENT, "self_quotes": [], "reason": "None."})
    result = invoke(llm, ver, "--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED)
    assert result.exit_code == 0, result.output
    return result, llm.prompts


def test_cli_non_default_cap_brief_not_stale(engine) -> None:  # noqa: F811
    eid, cap = _capped_seed(engine)
    _store(engine, eid, [], CURRENT, digest_cap=cap)
    result, prompts = _invoke_assess(eid)
    assert prompts == []  # gate kept
    [row] = assessments(engine)
    assert row.abstain_reason == "not_in_inventory"
    assert "warning: entity" not in result.output


def test_cli_non_default_cap_brief_edited_chunks_stale(engine) -> None:  # noqa: F811
    from core.chunk_store import ChunkRow

    eid, cap = _capped_seed(engine)
    _store(engine, eid, [], CURRENT, digest_cap=cap)
    with Session(engine) as session, session.begin():
        session.execute(sa.update(ChunkRow).values(text="Changed page text."))
    result, _ = _invoke_assess(eid)
    assert result.output.count("digest mismatch") == 1


def test_cli_null_cap_brief_checked_at_default_cap(engine) -> None:  # noqa: F811
    eid, cap = _capped_seed(engine)
    # digest built at a smaller cap but no cap recorded: compared at the default cap
    _store(engine, eid, [], CURRENT, digest=build_digest(engine, eid, cap=cap).sha256)
    result, _ = _invoke_assess(eid)
    assert result.output.count("digest mismatch") == 1


def test_current_digest_sha_cached_per_cap(engine, monkeypatch) -> None:  # noqa: F811
    eid, cap = _capped_seed(engine)
    calls: list[tuple[int, int]] = []
    real = cli.build_digest
    monkeypatch.setattr(
        cli,
        "build_digest",
        lambda e, i, cap=DEFAULT_CAP: calls.append((i, cap)) or real(e, i, cap=cap),
    )
    a = cli._current_digest_sha(engine, eid, cap)
    b = cli._current_digest_sha(engine, eid, DEFAULT_CAP)
    assert cli._current_digest_sha(engine, eid, cap) == a and a != b
    assert calls == [(eid, cap), (eid, DEFAULT_CAP)]
