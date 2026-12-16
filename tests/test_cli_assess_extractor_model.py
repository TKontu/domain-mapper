"""Tests for ``landscape assess --extractor-model`` (ASSESS-753).

Offline only: temp SQLite, fake HTTP transport and fake verifier LLM, ``scopes/_example`` only.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from adapters import llm as llm_module
from adapters.llm import HttpResponse, RunSpend
from app import cli
from core import model_routing
from core.config import load_settings
from core.llm_calls import LlmCall
from core.runs import FAILED, Run
from core.scope_pack import load_scope_pack
from tests.test_assess_staged import offering, store_brief
from tests.test_assess_staged_batch import BARE_STAGED, ISO_TEXT, TERMS_TEXT, VERDICT, answer
from tests.test_cli_assess import (  # noqa: F401  (engine fixture)
    AGREE,
    CRIT,
    EXAMPLE_SCOPE,
    FakeLLM,
    _grounded,
    assessments,
    engine,
    invoke,
    runs,
    seed,
)

NAMED_MODEL = "deepseek-v4-flash"
NAMED_SPEC = f"deepseek/{NAMED_MODEL}"
NAMED_URL = "https://ds.example/v1/chat/completions"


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


def _ok_response(payload: object) -> HttpResponse:
    reply = {
        "choices": [{"message": {"content": json.dumps(payload)}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 50, "completion_tokens": 20},
    }
    return HttpResponse(status=200, body=json.dumps(reply).encode())


def _assess_cli(*args: str) -> Any:
    return CliRunner().invoke(cli.app, ["assess", "--scope", EXAMPLE_SCOPE, *args])


def _run_count(engine: sa.Engine, stage: str | None = None) -> int:  # noqa: F811
    stmt = sa.select(sa.func.count()).select_from(Run)
    if stage is not None:
        stmt = stmt.where(Run.stage == stage)
    with Session(engine) as session:
        return int(session.scalar(stmt) or 0)


# --- Acceptance 2: mutual exclusion with --cloud --------------------------------------------


def test_extractor_model_mutually_exclusive_with_cloud(engine, monkeypatch) -> None:  # noqa: F811
    _named_env(monkeypatch)
    with (
        mock.patch.object(cli, "_open_engine") as open_db,
        mock.patch.object(cli, "build_named_llm") as named,
    ):
        result = _assess_cli(
            "--no-staged", "--entity", "1", "--criterion", CRIT, "--cloud", "--extractor-model"
        )
    assert result.exit_code == 2, result.output
    assert "error:" in result.output
    assert "--cloud" in result.output and "--extractor-model" in result.output
    assert not open_db.called and not named.called
    assert _run_count(engine) == 0


# --- Acceptance 7: --temperature contract with --extractor-model ----------------------------


def test_extractor_model_rejects_temperature_before_db_or_run(engine, monkeypatch) -> None:  # noqa: F811
    _named_env(monkeypatch)
    with (
        mock.patch.object(cli, "_open_engine") as open_db,
        mock.patch.object(cli, "build_named_llm") as named,
    ):
        result = _assess_cli(
            "--no-staged",
            "--entity",
            "1",
            "--criterion",
            CRIT,
            "--extractor-model",
            "--temperature",
            "0.2",
        )
    assert result.exit_code == 2, result.output
    assert "error:" in result.output
    assert "--temperature" in result.output and "--extractor-model" in result.output
    assert not open_db.called and not named.called
    assert _run_count(engine) == 0


def test_make_assess_llm_rejects_temperature_with_named(engine, monkeypatch) -> None:  # noqa: F811
    _named_env(monkeypatch)
    settings = load_settings(Path(EXAMPLE_SCOPE))
    named = model_routing.resolve(settings, model_routing.EXTRACTOR)
    with pytest.raises(ValueError, match="temperature"):
        cli._make_assess_llm(settings, engine, named=named, temperature=0.2)


# --- Acceptance 3: resolution & non-zero rate validation ------------------------------------


@pytest.mark.parametrize(
    ("extra", "expected_token"),
    [
        ({"DM_LLM_BUDGET_USD": "0"}, "DM_LLM_BUDGET_USD"),  # zero budget
        ({"DM_EXTRACTOR_MODEL": "", "DM_CLOUD_LLM_MODEL": ""}, "DM_EXTRACTOR_MODEL"),  # unset
        ({"DM_EXTRACTOR_MODEL": "deepseek/"}, "DM_EXTRACTOR_MODEL"),  # no model after prefix
        ({"DM_EXTRACTOR_MODEL": NAMED_MODEL}, "DM_EXTRACTOR_MODEL"),  # unprefixed (ROUTE-692)
        ({"DM_MODEL_RATES": "other=1/1"}, "DM_EXTRACTOR_MODEL"),  # missing rate -> 0/0
        ({"DM_MODEL_RATES": f"{NAMED_MODEL}=0/1.2"}, "DM_EXTRACTOR_MODEL"),  # zero input rate
        ({"DM_MODEL_RATES": f"{NAMED_MODEL}=0.3/0"}, "DM_EXTRACTOR_MODEL"),  # zero output rate
    ],
    ids=[
        "zero-budget",
        "unset",
        "empty-model",
        "unprefixed-family",
        "missing-rate",
        "zero-in",
        "zero-out",
    ],
)
def test_extractor_model_refuses_bad_config_before_run_or_call(
    engine,  # noqa: F811
    monkeypatch,
    extra: dict[str, str],
    expected_token: str,
) -> None:
    eid, _ = seed(engine, "acme", [TERMS_TEXT])
    _named_env(monkeypatch, **extra)
    posts: list[str] = []
    monkeypatch.setattr(
        llm_module,
        "urllib_transport",
        lambda url, **kw: posts.append(url),  # type: ignore[func-returns-value]
    )
    result = _assess_cli(
        "--no-staged", "--entity", str(eid), "--criterion", CRIT, "--extractor-model"
    )
    assert result.exit_code == 2, result.output
    assert "error:" in result.output and expected_token in result.output
    assert posts == []
    assert _run_count(engine) == 0


# --- Acceptance 4: endpoint preflight & --dry-run -------------------------------------------


def test_dry_run_makes_no_preflight_or_llm_call(engine, monkeypatch) -> None:  # noqa: F811
    _named_env(monkeypatch)
    posts: list[str] = []
    monkeypatch.setattr(
        llm_module,
        "urllib_transport",
        lambda url, **kw: posts.append(url),  # type: ignore[func-returns-value]
    )
    with mock.patch.object(cli, "build_named_llm") as named:
        result = _assess_cli(
            "--no-staged", "--entity", "1", "--criterion", CRIT, "--extractor-model", "--dry-run"
        )
    assert result.exit_code == 0, result.output
    assert posts == [] and not named.called
    assert _run_count(engine) == 0


def test_preflight_failure_exits_2_with_no_assess_run(engine, monkeypatch) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", [TERMS_TEXT])
    _named_env(monkeypatch)

    def fail_transport(url, *, headers, body, timeout) -> HttpResponse:
        return HttpResponse(status=503, body=b'{"error":"down"}')

    monkeypatch.setattr(llm_module, "urllib_transport", fail_transport)
    with mock.patch.object(cli, "_make_verify_llm", return_value=FakeLLM(AGREE)):
        result = _assess_cli(
            "--no-staged", "--entity", str(eid), "--criterion", CRIT, "--extractor-model"
        )
    assert result.exit_code == 2, result.output
    assert "error: preflight failed" in result.output
    assert _run_count(engine, stage="assess") == 0
    assert runs(engine) == [("preflight", FAILED)]
    assert assessments(engine) == []


# --- Acceptance 5: single-pair, --batch, --all routing & shared RunSpend --------------------


def test_single_pair_routes_through_named_llm_with_shared_spend(engine, monkeypatch) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", [TERMS_TEXT])
    _named_env(monkeypatch)
    urls: list[str] = []
    models: list[str] = []
    calls = 0

    def transport(url, *, headers, body, timeout) -> HttpResponse:
        nonlocal calls
        calls += 1
        urls.append(url)
        models.append(json.loads(body)["model"])
        if calls == 1:  # preflight
            return _ok_response({"ok": True})
        return _ok_response(_grounded(ids))

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    real_named = cli.build_named_llm
    named_spends: list[Any] = []
    verify_spends: list[Any] = []

    def spy_named(settings, named, **kw):
        named_spends.append((named.model, named.rate_in, named.rate_out, kw["spend"]))
        return real_named(settings, named, **kw)

    def spy_verify(settings, db, **kw):
        verify_spends.append(kw["spend"])
        return FakeLLM(AGREE)

    with (
        mock.patch.object(cli, "build_named_llm", side_effect=spy_named),
        mock.patch.object(cli, "_make_verify_llm", side_effect=spy_verify),
    ):
        result = _assess_cli(
            "--no-staged", "--entity", str(eid), "--criterion", CRIT, "--extractor-model"
        )
    assert result.exit_code == 0, result.output
    assert f"preflight ok: DM_EXTRACTOR_MODEL {NAMED_MODEL}" in result.output
    assert urls == [NAMED_URL, NAMED_URL]
    assert models == [NAMED_MODEL, NAMED_MODEL]
    assert len(verify_spends) == 1 and isinstance(verify_spends[0], RunSpend)
    assert all(entry[3] is verify_spends[0] for entry in named_spends)
    assert any(entry[:3] == (NAMED_MODEL, 0.3, 1.2) for entry in named_spends)
    [row] = assessments(engine)
    assert row.extractor_model == NAMED_MODEL
    with Session(engine) as session:
        logged = session.scalars(
            sa.select(LlmCall.model).where(LlmCall.purpose == "assess_extract")
        ).all()
    assert logged == [NAMED_MODEL]


def test_batch_mode_routes_through_named_llm_with_shared_spend(engine, monkeypatch) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", [ISO_TEXT, TERMS_TEXT])
    store_brief(engine, eid, [offering(ids[0], relation="self_delivered")])
    _named_env(monkeypatch)
    batch_payload = {
        "answers": [
            answer("iso17100", "standard", ids[0], "certified translation under ISO 17100"),
            answer("public_terms", "standard", ids[1], "general terms and conditions"),
        ]
    }
    calls = 0

    def transport(url, *, headers, body, timeout) -> HttpResponse:
        nonlocal calls
        calls += 1
        return _ok_response({"ok": True} if calls == 1 else batch_payload)

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    real_named = cli.build_named_llm
    named_spends: list[RunSpend | None] = []
    verify_spends: list[RunSpend | None] = []

    def spy_named(settings, named, **kw):
        named_spends.append(kw["spend"])
        return real_named(settings, named, **kw)

    def spy_verify(settings, db, **kw):
        verify_spends.append(kw["spend"])
        return FakeLLM(VERDICT)

    with (
        mock.patch.object(cli, "build_named_llm", side_effect=spy_named),
        mock.patch.object(cli, "_make_verify_llm", side_effect=spy_verify),
    ):
        result = _assess_cli("--entity", str(eid), *BARE_STAGED, "--batch", "--extractor-model")
    assert result.exit_code == 0, result.output
    assert len(verify_spends) == 1 and isinstance(verify_spends[0], RunSpend)
    assert all(s is verify_spends[0] for s in named_spends)
    rows = assessments(engine)
    assert len(rows) == 2
    assert {r.extractor_model for r in rows} == {NAMED_MODEL}


def test_all_mode_routes_through_named_llm_with_shared_spend(engine, monkeypatch) -> None:  # noqa: F811
    e1, ids1 = seed(engine, "acme", [ISO_TEXT, TERMS_TEXT])
    store_brief(engine, e1, [offering(ids1[0], relation="self_delivered")])
    e2, ids2 = seed(engine, "beta", [ISO_TEXT, TERMS_TEXT])
    store_brief(engine, e2, [offering(ids2[0], relation="self_delivered")])
    _named_env(monkeypatch)
    payloads = [
        {"ok": True},  # preflight
        {
            "answers": [
                answer("iso17100", "standard", ids1[0], "certified translation under ISO 17100"),
                answer("public_terms", "standard", ids1[1], "general terms and conditions"),
            ]
        },
        {
            "answers": [
                answer("iso17100", "standard", ids2[0], "certified translation under ISO 17100"),
                answer("public_terms", "standard", ids2[1], "general terms and conditions"),
            ]
        },
    ]

    def transport(url, *, headers, body, timeout) -> HttpResponse:
        return _ok_response(payloads.pop(0))

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    real_named = cli.build_named_llm
    named_spends: list[RunSpend | None] = []
    verify_spends: list[RunSpend | None] = []

    def spy_named(settings, named, **kw):
        named_spends.append(kw["spend"])
        return real_named(settings, named, **kw)

    def spy_verify(settings, db, **kw):
        verify_spends.append(kw["spend"])
        return FakeLLM(VERDICT)

    with (
        mock.patch.object(cli, "build_named_llm", side_effect=spy_named),
        mock.patch.object(cli, "_make_verify_llm", side_effect=spy_verify),
    ):
        result = _assess_cli(*BARE_STAGED, "--batch", "--all", "--extractor-model")
    assert result.exit_code == 0, result.output
    assert len(verify_spends) == 1 and isinstance(verify_spends[0], RunSpend)
    assert all(s is verify_spends[0] for s in named_spends)
    rows = assessments(engine)
    assert len(rows) == 4
    assert {r.extractor_model for r in rows} == {NAMED_MODEL}


# --- Acceptance 6: unit hash regression & named-extractor cache separation ------------------


def test_assess_unit_hash_unchanged_when_extractor_model_off(engine) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", [TERMS_TEXT])
    pack = load_scope_pack(EXAMPLE_SCOPE)
    criterion = cli._find_criterion(pack.rubric, CRIT)
    chunks = cli._chunk_fingerprints(engine, [eid])[eid]
    pre = json.dumps([pack.scope.id, criterion.canonical_json(), 5, 20, None, None, chunks])
    expected = hashlib.sha256(pre.encode()).hexdigest()

    default_h, _ = cli._assess_unit_hash(engine, pack, criterion, eid, 5, 20, None, None)
    explicit_none_h, _ = cli._assess_unit_hash(
        engine, pack, criterion, eid, 5, 20, None, None, named_extractor=None
    )
    assert default_h == expected
    assert explicit_none_h == expected

    # Even when extractor_model equals default_models[0], named_extractor distinguishes the hash.
    named_h, _ = cli._assess_unit_hash(
        engine,
        pack,
        criterion,
        eid,
        5,
        20,
        None,
        None,
        extractor_model="local-x",
        verifier_model="verifier-y",
        default_models=("local-x", "verifier-y"),
        named_extractor="deepseek/local-x",
    )
    other_provider_h, _ = cli._assess_unit_hash(
        engine,
        pack,
        criterion,
        eid,
        5,
        20,
        None,
        None,
        extractor_model="local-x",
        verifier_model="verifier-y",
        default_models=("local-x", "verifier-y"),
        named_extractor="openrouter/local-x",
    )
    assert named_h != expected
    assert other_provider_h != named_h


def test_named_extractor_reruns_after_default_and_skips_when_unchanged(
    engine,
    monkeypatch,  # noqa: F811
) -> None:
    eid, ids = seed(engine, "acme", [TERMS_TEXT])
    # 1) Default local run completes and caches under default hash.
    first = invoke(FakeLLM(_grounded(ids)), "--entity", str(eid), "--criterion", CRIT)
    assert first.exit_code == 0, first.output

    # 2) Same entity+criterion with --extractor-model is NOT skipped; runs named extractor.
    _named_env(monkeypatch)
    calls = 0

    def transport(url, *, headers, body, timeout) -> HttpResponse:
        nonlocal calls
        calls += 1
        # Call 1: preflight; Call 2: assess extraction; Call 3: second run preflight only.
        return _ok_response(_grounded(ids) if calls == 2 else {"ok": True})

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    with mock.patch.object(cli, "_make_verify_llm", return_value=FakeLLM(AGREE)):
        second = _assess_cli(
            "--no-staged", "--entity", str(eid), "--criterion", CRIT, "--extractor-model"
        )
        third = _assess_cli(
            "--no-staged", "--entity", str(eid), "--criterion", CRIT, "--extractor-model"
        )
    assert second.exit_code == 0, second.output
    assert "skipped 1" not in second.output
    assert third.exit_code == 0, third.output
    assert "skipped 1 unchanged" in third.output
    assert calls == 3  # preflight + extract on second run, preflight only on third run
