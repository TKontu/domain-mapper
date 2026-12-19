"""Tests for ``landscape attributes-extract --extractor-model`` (ATTR-756).

Offline only: temp SQLite, fake HTTP transport, ``scopes/_example`` only.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from adapters import llm as llm_module
from adapters.llm import HttpResponse, LlmResult, RunSpend
from app import cli
from core.attribute_store import AttributeValueRow
from core.chunk_store import store_chunks
from core.chunking import Chunk
from core.entity_store import Entity
from core.llm_calls import LlmCall
from core.runs import FAILED, FINISHED, Run, create_all
from core.snapshot_store import SnapshotRow

EXAMPLE_SCOPE = str(Path(__file__).resolve().parent.parent / "scopes" / "_example")
ATTR = "headcount"
TEXT = "Our agency has a headcount of 42 staff translators."

NAMED_MODEL = "deepseek-v4-flash"
NAMED_SPEC = f"deepseek/{NAMED_MODEL}"
NAMED_URL = "https://ds.example/v1/chat/completions"


@pytest.fixture
def db_url(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    for key in list(os.environ):
        if key.startswith("DM_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)  # no stray .env
    url = f"sqlite:///{tmp_path}/dm.sqlite"
    monkeypatch.setenv("DM_DATABASE_URL", url)
    return url


@pytest.fixture
def engine(db_url: str):
    eng = sa.create_engine(db_url)
    create_all(eng)
    try:
        yield eng
    finally:
        eng.dispose()


def _named_env(monkeypatch: pytest.MonkeyPatch, **extra: str) -> None:
    env = {
        "DM_DEEPSEEK_BASE_URL": "https://ds.example/v1",
        "DM_DEEPSEEK_API_KEY": "k-ds",
        "DM_EXTRACTOR_MODEL": NAMED_SPEC,
        "DM_MODEL_RATES": f"{NAMED_MODEL}=0.3/1.2",
        "DM_LLM_BUDGET_USD": "5.0",
        "DM_CLOUD_TOTAL_BUDGET_USD": "1000",
        "DM_CLOUD_SPEND_LEDGER": str(Path.cwd() / "ledger.jsonl"),
    }
    env.update(extra)
    for key, value in env.items():
        monkeypatch.setenv(key, value)


def _seed(engine: sa.Engine, name: str, texts: list[str]) -> tuple[int, list[int]]:
    with Session(engine) as session, session.begin():
        entity = Entity(
            scope_id="example", name=name, primary_domain=f"{name}.example", status="in_scope"
        )
        session.add(entity)
        session.flush()
        entity_id = entity.id
        snap = SnapshotRow(
            entity_id=entity_id,
            url=f"https://{name}.example/",
            final_url=f"https://{name}.example/",
            content_type="text/html",
            sha256="0" * 64,
            fetched_at=datetime.now(UTC),
            source_kind="web",
        )
        session.add(snap)
        session.flush()
        snap_id = snap.id
    chunks = [
        Chunk(seq=i, text=t, page=None, heading_path=("S",), char_start=0, char_end=len(t))
        for i, t in enumerate(texts)
    ]
    store_chunks(engine, snap_id, chunks)
    with engine.connect() as conn:
        ids = [
            r[0]
            for r in conn.execute(
                sa.text("SELECT id FROM chunk WHERE snapshot_id = :s ORDER BY seq"), {"s": snap_id}
            )
        ]
    return entity_id, ids


def _ok_response(
    payload: object, *, prompt_tokens: int = 50, completion_tokens: int = 20
) -> HttpResponse:
    content = payload if isinstance(payload, str) else json.dumps(payload)
    reply = {
        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
    }
    return HttpResponse(status=200, body=json.dumps(reply).encode())


def _extract_payload(
    chunk_id: int, value: int = 42, quote: str = "headcount of 42"
) -> dict[str, Any]:
    return {
        "value": value,
        "quotes": [{"chunk_id": chunk_id, "quote": quote}],
    }


def _cli(*args: str) -> Any:
    return CliRunner().invoke(
        cli.app,
        ["attributes-extract", "--scope", EXAMPLE_SCOPE, *args],
    )


def _runs(engine: sa.Engine) -> list[tuple[str, str]]:
    with Session(engine) as session:
        rows = session.execute(sa.select(Run.stage, Run.status).order_by(Run.id)).all()
        return [(stage, status) for stage, status in rows]


def _llm_calls(engine: sa.Engine) -> list[LlmCall]:
    with Session(engine) as session:
        return list(session.scalars(sa.select(LlmCall).order_by(LlmCall.id)))


def _stored_values(engine: sa.Engine) -> list[AttributeValueRow]:
    with Session(engine) as session:
        return list(session.scalars(sa.select(AttributeValueRow).order_by(AttributeValueRow.id)))


# --- 1. Mutual exclusion with --cloud --------------------------------------------------------


def test_extractor_model_mutually_exclusive_with_cloud(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch)
    with (
        mock.patch.object(cli, "_open_engine") as open_db,
        mock.patch.object(cli, "_make_assess_llm") as make_llm,
    ):
        result = _cli("--all", "--cloud", "--extractor-model")
    assert result.exit_code == 2, result.output
    assert "cannot be combined" in result.output or "not combined" in result.output
    assert not open_db.called and not make_llm.called
    assert _runs(engine) == []


# --- 2. Routing, budget & non-zero rate validation -------------------------------------------


def test_extractor_model_requires_positive_budget(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch, DM_LLM_BUDGET_USD="0")
    with mock.patch.object(cli, "_open_engine") as open_db:
        result = _cli("--all", "--extractor-model")
    assert result.exit_code == 2, result.output
    assert "DM_LLM_BUDGET_USD" in result.output
    assert not open_db.called
    assert _runs(engine) == []


def test_extractor_model_requires_explicit_provider(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch, DM_EXTRACTOR_MODEL=NAMED_MODEL)
    with mock.patch.object(cli, "_open_engine") as open_db:
        result = _cli("--all", "--extractor-model")
    assert result.exit_code == 2, result.output
    assert "provider" in result.output.lower()
    assert not open_db.called
    assert _runs(engine) == []


def test_extractor_model_requires_positive_rates(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch, DM_MODEL_RATES=f"{NAMED_MODEL}=0/1.2")
    with mock.patch.object(cli, "_open_engine") as open_db:
        result = _cli("--all", "--extractor-model")
    assert result.exit_code == 2, result.output
    assert "DM_MODEL_RATES" in result.output
    assert not open_db.called
    assert _runs(engine) == []


# --- 3. Dry-run route output -----------------------------------------------------------------


def test_extractor_model_dry_run_prints_route_without_db_or_network(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch)
    with (
        mock.patch.object(cli, "_open_engine") as open_db,
        mock.patch.object(llm_module, "urllib_transport") as post,
    ):
        result = _cli("--all", "--extractor-model", "--dry-run")
    assert result.exit_code == 0, result.output
    assert "llm route:" in result.output
    assert NAMED_MODEL in result.output
    assert "deepseek" in result.output
    assert not open_db.called
    assert not post.called
    assert _runs(engine) == []


# --- 4. Preflight failure --------------------------------------------------------------------


def test_extractor_model_preflight_failure_exits_2_no_stage_run(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch)
    eid, _ = _seed(engine, "alpha", [TEXT])

    def fail_post(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        return HttpResponse(status=500, body=b"upstream down")

    monkeypatch.setattr(llm_module, "urllib_transport", fail_post)
    result = _cli("--entity", str(eid), "--attribute", ATTR, "--extractor-model")

    assert result.exit_code == 2, result.output
    assert "preflight failed" in result.output
    assert _runs(engine) == [("preflight", FAILED)]
    assert _stored_values(engine) == []


# --- 5. Single-entity & --all success paths --------------------------------------------------


def test_extractor_model_single_entity_success(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch)
    eid, cids = _seed(engine, "alpha", [TEXT])
    seen_urls: list[str] = []

    def fake_post(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        seen_urls.append(url)
        if len(seen_urls) == 1:
            return _ok_response("ok", prompt_tokens=10, completion_tokens=2)
        return _ok_response(_extract_payload(cids[0], 42), prompt_tokens=100, completion_tokens=40)

    monkeypatch.setattr(llm_module, "urllib_transport", fake_post)
    real_named = cli.build_named_llm
    spends: list[RunSpend | None] = []

    def spy_named(settings: Any, named: Any, **kw: Any) -> Any:
        spends.append(kw.get("spend"))
        return real_named(settings, named, **kw)

    with mock.patch.object(cli, "build_named_llm", side_effect=spy_named):
        result = _cli("--entity", str(eid), "--attribute", ATTR, "--extractor-model")

    assert result.exit_code == 0, result.output
    assert "value 42 checks pass" in result.output
    assert seen_urls == [NAMED_URL, NAMED_URL]
    assert len(spends) == 2
    assert isinstance(spends[0], RunSpend) and spends[0] is spends[1]
    assert _runs(engine) == [("preflight", FINISHED), ("attributes_extract", FINISHED)]
    calls = _llm_calls(engine)
    assert len(calls) == 2
    assert all(c.model == NAMED_MODEL for c in calls)
    assert all((c.cost or 0.0) > 0 for c in calls)
    vals = _stored_values(engine)
    assert len(vals) == 1
    assert vals[0].entity_id == eid
    assert vals[0].attribute_id == ATTR


def test_extractor_model_batch_all_success(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch)
    eid1, cids1 = _seed(engine, "alpha", [TEXT])
    eid2, cids2 = _seed(engine, "beta", ["Our agency has a headcount of 75 staff translators."])
    payloads = iter(
        [
            _ok_response("ok", prompt_tokens=10, completion_tokens=2),
            _ok_response(_extract_payload(cids1[0], 42, "headcount of 42")),
            _ok_response(_extract_payload(cids2[0], 75, "headcount of 75")),
        ]
    )
    seen_urls: list[str] = []

    def fake_post(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        seen_urls.append(url)
        return next(payloads)

    monkeypatch.setattr(llm_module, "urllib_transport", fake_post)
    result = _cli("--all", "--attribute", ATTR, "--extractor-model")

    assert result.exit_code == 0, result.output
    assert "pairs 2 stored 2 null 0 failed 0 errors 0 skipped 0" in result.output
    assert len(seen_urls) == 3
    assert all(u == NAMED_URL for u in seen_urls)
    assert _runs(engine) == [("preflight", FINISHED), ("attributes_extract", FINISHED)]
    vals = _stored_values(engine)
    assert [(v.entity_id, v.attribute_id) for v in vals] == [(eid1, ATTR), (eid2, ATTR)]
    calls = _llm_calls(engine)
    assert len(calls) == 3
    assert all(c.model == NAMED_MODEL for c in calls)


# --- 6. Budget stop (LlmBudgetExceeded) ------------------------------------------------------


def test_extractor_model_batch_budget_stop(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Pricing: $1000/1M in, $1000/1M out -> 1000 tokens = $1.00.
    # Budget $0.50: preflight (10+2=12 tok -> $0.012) passes;
    # first pair (500+100=600 tok -> $0.60) pushes spend over $0.50 so second pair is refused.
    _named_env(
        monkeypatch,
        DM_MODEL_RATES=f"{NAMED_MODEL}=1000/1000",
        DM_LLM_BUDGET_USD="0.50",
    )
    eid1, cids1 = _seed(engine, "alpha", [TEXT])
    eid2, _ = _seed(engine, "beta", ["Our agency has a headcount of 75 staff translators."])
    responses = iter(
        [
            _ok_response("ok", prompt_tokens=10, completion_tokens=2),
            _ok_response(
                _extract_payload(cids1[0], 42, "headcount of 42"),
                prompt_tokens=500,
                completion_tokens=100,
            ),
        ]
    )

    def fake_post(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        return next(responses)

    monkeypatch.setattr(llm_module, "urllib_transport", fake_post)
    result = _cli("--all", "--attribute", ATTR, "--extractor-model")

    assert result.exit_code == 1, result.output
    assert "not_done 1" in result.output
    assert f"{eid2}:{ATTR}" in result.output
    assert _runs(engine) == [("preflight", FINISHED), ("attributes_extract", FAILED)]
    assert [v.entity_id for v in _stored_values(engine)] == [eid1]


# --- 7. Unit-hash stability & cache separation -----------------------------------------------


def test_attribute_unit_hash_unchanged_when_off_and_separated_when_on() -> None:
    base = cli._attribute_unit_hash("example", '{"id": "headcount"}', 6, "chunk-fp")
    explicit_none = cli._attribute_unit_hash(
        "example", '{"id": "headcount"}', 6, "chunk-fp", named_extractor=None
    )
    named_a = cli._attribute_unit_hash(
        "example",
        '{"id": "headcount"}',
        6,
        "chunk-fp",
        named_extractor="deepseek/deepseek-v4-flash",
    )
    named_b = cli._attribute_unit_hash(
        "example",
        '{"id": "headcount"}',
        6,
        "chunk-fp",
        named_extractor="openrouter/other-model",
    )
    assert base == explicit_none
    assert named_a != base
    assert named_b != base
    assert named_a != named_b


def test_extractor_model_cache_separated_from_default_model(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch)
    eid, cids = _seed(engine, "alpha", [TEXT])

    # 1. Run with default local model (fake LLM) -> marks unit done under default hash.
    class FakeLocal:
        model = "fake-local"

        def complete(self, prompt: str, **kw: Any) -> LlmResult:
            return LlmResult(
                text="{}",
                parsed=_extract_payload(cids[0], 42, "headcount of 42"),
                tokens_in=1,
                tokens_out=1,
                cost=0.0,
                cache_hit=False,
            )

    with mock.patch.object(cli, "_make_assess_llm", return_value=FakeLocal()):
        r1 = _cli("--entity", str(eid), "--attribute", ATTR)
    assert r1.exit_code == 0, r1.output
    assert "value 42 checks pass" in r1.output

    # 2. Run with --extractor-model -> must NOT be skipped by the default-model unit.
    calls_made = 0

    def fake_post(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        nonlocal calls_made
        calls_made += 1
        if calls_made == 1:
            return _ok_response("ok", prompt_tokens=10, completion_tokens=2)
        return _ok_response(_extract_payload(cids[0], 42, "headcount of 42"))

    monkeypatch.setattr(llm_module, "urllib_transport", fake_post)
    r2 = _cli("--entity", str(eid), "--attribute", ATTR, "--extractor-model")
    assert r2.exit_code == 0, r2.output
    assert "value 42 checks pass" in r2.output
    assert calls_made == 2  # preflight + extraction

    # 3. Second --extractor-model run with same model -> skipped (only preflight runs).
    calls_made = 0
    r3 = _cli("--entity", str(eid), "--attribute", ATTR, "--extractor-model")
    assert r3.exit_code == 0, r3.output
    assert "skipped 1" in r3.output
    assert calls_made == 1  # preflight only; extraction unit was skipped


# --- ASSESS-778: the assess output floor does not reach this command --------------------------


def test_extractor_model_request_keeps_the_cloud_output_limit(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch)
    eid, ids = _seed(engine, "alpha", [TEXT])
    limits: list[int] = []

    def post(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        limits.append(json.loads(body)["max_tokens"])
        return _ok_response({"ok": True} if len(limits) == 1 else _extract_payload(ids[0]))

    monkeypatch.setattr(llm_module, "urllib_transport", post)
    result = _cli("--entity", str(eid), "--attribute", ATTR, "--extractor-model")
    assert result.exit_code == 0, result.output
    assert limits == [cli.PREFLIGHT_MAX_TOKENS, 1024]
