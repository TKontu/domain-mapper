"""Tests for ``landscape recall --extractor-model`` (RECALL-755).

Offline only: temp SQLite, fake HTTP transport, ``scopes/_example`` only.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
import typer
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from adapters import llm as llm_module
from adapters.llm import HttpResponse, RunSpend
from app import cli
from core import model_routing
from core.candidate_store import Candidate
from core.config import GATEWAY_PROVIDER, load_settings
from core.llm_calls import LlmCall
from core.runs import FAILED, FINISHED, Run, create_all

EXAMPLE_SCOPE = str(Path(__file__).resolve().parent.parent / "scopes" / "_example")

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


def _ok_response(
    payload: object, *, prompt_tokens: int = 50, completion_tokens: int = 20
) -> HttpResponse:
    reply = {
        "choices": [{"message": {"content": json.dumps(payload)}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
    }
    return HttpResponse(status=200, body=json.dumps(reply).encode())


def _proposals(*pairs: tuple[str, str]) -> dict[str, object]:
    return {"candidates": [{"name": n, "url": u} for n, u in pairs]}


def _recall_cli(*args: str) -> Any:
    return CliRunner().invoke(
        cli.app,
        ["recall", "--scope", EXAMPLE_SCOPE, "--segment", "agency", "--country", "XA", *args],
    )


def _runs(engine: sa.Engine) -> list[tuple[str, str]]:
    with Session(engine) as session:
        rows = session.execute(sa.select(Run.stage, Run.status).order_by(Run.id)).all()
        return [(stage, status) for stage, status in rows]


def _candidates(engine: sa.Engine) -> list[Candidate]:
    with Session(engine) as session:
        return list(session.scalars(sa.select(Candidate).order_by(Candidate.id)))


# --- 1. Mutual exclusion with --cloud --------------------------------------------------------


def test_extractor_model_mutually_exclusive_with_cloud(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch)
    with (
        mock.patch.object(cli, "_open_engine") as open_db,
        mock.patch.object(cli, "build_named_llm") as named,
    ):
        result = _recall_cli("--cloud", "--extractor-model")
    assert result.exit_code == 2, result.output
    assert "error: --cloud and --extractor-model cannot be combined" in result.output
    assert not open_db.called and not named.called
    assert _runs(engine) == []


# --- 2. Routing, budget & non-zero rate validation -------------------------------------------


@pytest.mark.parametrize(
    ("extra", "expected_token"),
    [
        ({"DM_LLM_BUDGET_USD": "0"}, "DM_LLM_BUDGET_USD"),
        ({"DM_EXTRACTOR_MODEL": "", "DM_CLOUD_LLM_MODEL": ""}, "DM_EXTRACTOR_MODEL"),
        ({"DM_EXTRACTOR_MODEL": "deepseek/"}, "DM_EXTRACTOR_MODEL"),
        ({"DM_EXTRACTOR_MODEL": NAMED_MODEL}, "DM_EXTRACTOR_MODEL"),
        ({"DM_MODEL_RATES": "other=1/1"}, "DM_EXTRACTOR_MODEL"),
        ({"DM_MODEL_RATES": f"{NAMED_MODEL}=0/1.2"}, "DM_EXTRACTOR_MODEL"),
        ({"DM_MODEL_RATES": f"{NAMED_MODEL}=0.3/0"}, "DM_EXTRACTOR_MODEL"),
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
def test_extractor_model_refuses_bad_config_before_db_or_call(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
    extra: dict[str, str],
    expected_token: str,
) -> None:
    _named_env(monkeypatch, **extra)
    posts: list[str] = []
    monkeypatch.setattr(
        llm_module,
        "urllib_transport",
        lambda url, **kw: posts.append(url),  # type: ignore[func-returns-value]
    )
    with mock.patch.object(cli, "_open_engine") as open_db:
        result = _recall_cli("--extractor-model")
    assert result.exit_code == 2, result.output
    assert "error:" in result.output and expected_token in result.output
    assert not open_db.called
    assert posts == []
    assert _runs(engine) == []


# --- 3. Preflight failure --------------------------------------------------------------------


def test_preflight_failure_exits_2_with_no_recall_run(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch)

    def fail_transport(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        return HttpResponse(status=503, body=b'{"error":"down"}')

    monkeypatch.setattr(llm_module, "urllib_transport", fail_transport)
    result = _recall_cli("--extractor-model", "--save")
    assert result.exit_code == 2, result.output
    assert "error: preflight failed" in result.output
    assert _runs(engine) == [("preflight", FAILED)]
    assert _candidates(engine) == []


# --- 4. Named LLM routing, shared RunSpend & DM_CLOUD_LLM_MODEL fallback ---------------------


def test_recall_routes_through_named_llm_with_shared_spend(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch)
    urls: list[str] = []
    bodies: list[dict[str, Any]] = []
    calls = 0

    def transport(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        nonlocal calls
        calls += 1
        urls.append(url)
        bodies.append(json.loads(body))
        if calls == 1:
            return _ok_response({"ok": True})
        return _ok_response(
            _proposals(("Acme", "https://acme.example/"), ("Beta", "https://beta.example"))
        )

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    real_named = cli.build_named_llm
    spends: list[RunSpend | None] = []

    def spy_named(settings: Any, named: Any, **kw: Any) -> Any:
        spends.append(kw.get("spend"))
        return real_named(settings, named, **kw)

    with mock.patch.object(cli, "build_named_llm", side_effect=spy_named):
        result = _recall_cli("--extractor-model", "--save")

    assert result.exit_code == 0, result.output
    assert f"preflight ok: DM_EXTRACTOR_MODEL {NAMED_MODEL}" in result.output
    assert "Acme\thttps://acme.example/" in result.stdout
    assert "Beta\thttps://beta.example" in result.stdout
    assert "saved 2 candidates" in result.stdout
    assert urls == [NAMED_URL, NAMED_URL]
    assert [b["model"] for b in bodies] == [NAMED_MODEL, NAMED_MODEL]
    # One shared RunSpend across _make_recall_named_llm and _preflight_named.
    assert len(spends) == 2
    assert isinstance(spends[0], RunSpend) and spends[0] is spends[1]
    assert [c.name for c in _candidates(engine)] == ["Acme", "Beta"]
    assert _runs(engine) == [("preflight", FINISHED), ("recall", FINISHED)]
    with Session(engine) as session:
        logged = session.scalars(sa.select(LlmCall.model).where(LlmCall.purpose == "recall")).all()
    assert logged == [NAMED_MODEL]


def test_recall_extractor_model_falls_back_to_cloud_llm_model(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch, DM_EXTRACTOR_MODEL="", DM_CLOUD_LLM_MODEL=NAMED_SPEC)
    calls = 0

    def transport(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        nonlocal calls
        calls += 1
        if calls == 1:
            return _ok_response({"ok": True})
        return _ok_response(_proposals(("Acme", "https://acme.example/")))

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    result = _recall_cli("--extractor-model")
    assert result.exit_code == 0, result.output
    assert f"preflight ok: DM_EXTRACTOR_MODEL {NAMED_MODEL}" in result.output
    assert "Acme\thttps://acme.example/" in result.stdout
    assert _runs(engine) == [("preflight", FINISHED), ("recall", FINISHED)]


# --- 5. Shared RunSpend budget cap stop ------------------------------------------------------


def test_extractor_model_shared_spend_cap_blocks_recall_call(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Rate 1000/1000 USD per Mtok -> 50+20 tokens = 0.07 USD per call.
    # Budget 0.05 USD: preflight spends 0.07 >= 0.05, so recall is refused before any HTTP call.
    _named_env(
        monkeypatch,
        DM_MODEL_RATES=f"{NAMED_MODEL}=1000/1000",
        DM_LLM_BUDGET_USD="0.05",
    )
    calls = 0

    def transport(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        nonlocal calls
        calls += 1
        return _ok_response({"ok": True})

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    result = _recall_cli("--extractor-model", "--save")
    assert result.exit_code == 1, result.output
    assert calls == 1  # preflight only; recall refused before HTTP call
    assert "LlmBudgetExceeded" in result.stderr
    assert _candidates(engine) == []
    assert _runs(engine) == [("preflight", FINISHED), ("recall", FAILED)]


# --- 6. --max-tokens and provider-aware default (RECALL-760) ---------------------------------


def test_recall_extractor_model_forwards_max_tokens(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch)
    bodies: list[dict[str, Any]] = []
    calls = 0

    def transport(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        nonlocal calls
        calls += 1
        bodies.append(json.loads(body))
        if calls == 1:
            return _ok_response({"ok": True})
        return _ok_response(_proposals(("Acme", "https://acme.example/")))

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    real_named = cli.build_named_llm
    seen_max_tokens: list[int | None] = []

    def spy_named(settings: Any, named: Any, **kw: Any) -> Any:
        seen_max_tokens.append(kw.get("max_tokens"))
        return real_named(settings, named, **kw)

    with mock.patch.object(cli, "build_named_llm", side_effect=spy_named):
        result = _recall_cli("--extractor-model", "--max-tokens", "4096")

    assert result.exit_code == 0, result.output
    assert seen_max_tokens[0] == 4096
    assert bodies[1]["max_tokens"] == 4096


def test_make_recall_named_llm_provider_aware_default_max_tokens(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch, DM_LOCAL_MAX_TOKENS="777", DM_CLOUD_MAX_TOKENS="2048")
    settings = load_settings()

    cloud_named = model_routing.NamedModel(
        role="extractor",
        setting="DM_EXTRACTOR_MODEL",
        provider="deepseek",
        model=NAMED_MODEL,
        family="deepseek",
        base_url="https://ds.example/v1",
        api_key="k-ds",
        rate_in=0.3,
        rate_out=1.2,
        prefixed=True,
    )
    local_named = model_routing.NamedModel(
        role="extractor",
        setting="DM_EXTRACTOR_MODEL",
        provider=GATEWAY_PROVIDER,
        model="local-model",
        family="local",
        base_url="http://127.0.0.1:8000/v1",
        api_key=None,
        rate_in=0.0,
        rate_out=0.0,
        prefixed=True,
    )

    real_named = cli.build_named_llm
    passed: list[tuple[str, int | None]] = []

    def spy_named(s: Any, n: Any, **kw: Any) -> Any:
        passed.append((n.provider, kw.get("max_tokens")))
        return real_named(s, n, **kw)

    with mock.patch.object(cli, "build_named_llm", side_effect=spy_named):
        cloud_llm = cli._make_recall_named_llm(settings, cloud_named, engine)
        local_llm = cli._make_recall_named_llm(settings, local_named, engine)

    assert passed == [("deepseek", None), (GATEWAY_PROVIDER, 777)]
    # Underlying OpenAICompatibleLLM resolved max_tokens from cloud_max_tokens vs local_max_tokens.
    assert cloud_llm.inner.inner._max_tokens == 2048  # type: ignore[attr-defined]
    assert local_llm.inner._max_tokens == 777  # type: ignore[attr-defined]


GATEWAY_SPEC = f"{GATEWAY_PROVIDER}/{NAMED_MODEL}"
GATEWAY_BASE_URL = "http://gateway.example/v1"


@pytest.mark.parametrize(
    ("env", "args", "expected"),
    [
        ({"DM_EXTRACTOR_MODEL": GATEWAY_SPEC, "DM_LOCAL_MAX_TOKENS": "777"}, (), 777),
        ({"DM_EXTRACTOR_MODEL": GATEWAY_SPEC}, (), 2048),
        ({"DM_EXTRACTOR_MODEL": NAMED_SPEC, "DM_LOCAL_MAX_TOKENS": "777"}, (), 2048),
        (
            {"DM_EXTRACTOR_MODEL": GATEWAY_SPEC, "DM_LOCAL_MAX_TOKENS": "777"},
            ("--max-tokens", "4096"),
            4096,
        ),
        (
            {"DM_EXTRACTOR_MODEL": NAMED_SPEC, "DM_LOCAL_MAX_TOKENS": "777"},
            ("--max-tokens", "4096"),
            4096,
        ),
    ],
    ids=[
        "gateway-local-limit",
        "gateway-local-limit-unset",
        "other-provider-cloud-limit",
        "gateway-explicit-wins",
        "other-provider-explicit-wins",
    ],
)
def test_recall_extractor_model_request_max_tokens(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
    env: dict[str, str],
    args: tuple[str, ...],
    expected: int,
) -> None:
    """RECALL-779: the limit in the request body, for a provider named by the resolver."""
    _named_env(monkeypatch, DM_LLM_GATEWAY_URL=GATEWAY_BASE_URL, DM_CLOUD_MAX_TOKENS="2048", **env)
    sent: list[tuple[str, dict[str, Any]]] = []

    def transport(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        sent.append((url, json.loads(body)))
        if len(sent) == 1:
            return _ok_response({"ok": True})
        return _ok_response(_proposals(("Acme", "https://acme.example/")))

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    result = _recall_cli("--extractor-model", *args)

    assert result.exit_code == 0, result.output
    assert len(sent) == 2  # preflight, then recall
    url, body = sent[1]
    on_gateway = env["DM_EXTRACTOR_MODEL"] == GATEWAY_SPEC
    assert url.startswith(GATEWAY_BASE_URL if on_gateway else "https://ds.example/v1")
    assert body["max_tokens"] == expected


# --- 7. --reasoning (RECALL-761) -------------------------------------------------------------


@pytest.mark.parametrize(
    ("flag_value", "expected_thinking"),
    [
        ("off", {"type": "disabled"}),
        ("on", {"type": "enabled"}),
    ],
)
def test_recall_extractor_model_reasoning_deepseek(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
    flag_value: str,
    expected_thinking: dict[str, str],
) -> None:
    _named_env(monkeypatch)
    bodies: list[dict[str, Any]] = []
    calls = 0

    def transport(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        nonlocal calls
        calls += 1
        bodies.append(json.loads(body))
        if calls == 1:
            return _ok_response({"ok": True})
        return _ok_response(_proposals(("Acme", "https://acme.example/")))

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    result = _recall_cli("--extractor-model", "--reasoning", flag_value)

    assert result.exit_code == 0, result.output
    assert len(bodies) == 2
    assert "thinking" not in bodies[0]
    assert bodies[1]["thinking"] == expected_thinking


def test_recall_extractor_model_reasoning_low_minimax(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(
        monkeypatch,
        DM_MINIMAX_BASE_URL="https://mm.example/v1",
        DM_MINIMAX_API_KEY="k-mm",
        DM_EXTRACTOR_MODEL="minimax/mm-model",
        DM_MODEL_RATES="mm-model=0.3/1.2",
    )
    bodies: list[dict[str, Any]] = []
    calls = 0

    def transport(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        nonlocal calls
        calls += 1
        bodies.append(json.loads(body))
        if calls == 1:
            return _ok_response({"ok": True})
        return _ok_response(_proposals(("Acme", "https://acme.example/")))

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    result = _recall_cli("--extractor-model", "--reasoning", "low")

    assert result.exit_code == 0, result.output
    assert len(bodies) == 2
    assert "reasoning_effort" not in bodies[0]
    assert bodies[1]["reasoning_effort"] == "low"


def test_recall_extractor_model_reasoning_unsupported_for_provider_exits_2(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch)
    posts: list[str] = []
    monkeypatch.setattr(
        llm_module,
        "urllib_transport",
        lambda url, **kw: posts.append(url),  # type: ignore[func-returns-value]
    )
    result = _recall_cli("--extractor-model", "--reasoning", "low")

    assert result.exit_code == 2, result.output
    assert "error:" in result.output
    assert posts == []
    assert _runs(engine) == []


@pytest.mark.parametrize(
    "extra_args",
    [
        ("--reasoning", "off"),
        ("--cloud", "--reasoning", "off"),
    ],
    ids=["default-local", "cloud"],
)
def test_recall_reasoning_requires_extractor_model(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
    extra_args: tuple[str, ...],
) -> None:
    _named_env(monkeypatch)
    posts: list[str] = []
    monkeypatch.setattr(
        llm_module,
        "urllib_transport",
        lambda url, **kw: posts.append(url),  # type: ignore[func-returns-value]
    )
    with mock.patch.object(cli, "_open_engine") as open_db:
        result = _recall_cli(*extra_args)

    assert result.exit_code == 2, result.output
    assert "error: --reasoning requires --extractor-model" in result.output
    assert not open_db.called
    assert posts == []
    assert _runs(engine) == []


def test_recall_reasoning_invalid_value_cli_exits_2(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch)
    posts: list[str] = []
    monkeypatch.setattr(
        llm_module,
        "urllib_transport",
        lambda url, **kw: posts.append(url),  # type: ignore[func-returns-value]
    )
    with mock.patch.object(cli, "_open_engine") as open_db:
        result = _recall_cli("--extractor-model", "--reasoning", "invalid")

    assert result.exit_code == 2, result.output
    assert "Invalid value" in result.output and "--reasoning" in result.output
    assert not open_db.called
    assert posts == []
    assert _runs(engine) == []


def test_run_recall_reasoning_invalid_value_direct_exits_2(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch)
    posts: list[str] = []
    monkeypatch.setattr(
        llm_module,
        "urllib_transport",
        lambda url, **kw: posts.append(url),  # type: ignore[func-returns-value]
    )
    with (
        mock.patch.object(cli, "_open_engine") as open_db,
        pytest.raises(typer.Exit) as exc_info,
    ):
        cli.run_recall(
            Path(EXAMPLE_SCOPE),
            "agency",
            "XA",
            20,
            False,
            extractor_model=True,
            reasoning="invalid",  # type: ignore[arg-type]
        )

    assert exc_info.value.exit_code == 2
    assert not open_db.called
    assert posts == []
    assert _runs(engine) == []


def test_recall_extractor_model_default_omits_reasoning_fields(
    engine: sa.Engine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _named_env(monkeypatch)
    bodies: list[dict[str, Any]] = []
    calls = 0

    def transport(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        nonlocal calls
        calls += 1
        bodies.append(json.loads(body))
        if calls == 1:
            return _ok_response({"ok": True})
        return _ok_response(_proposals(("Acme", "https://acme.example/")))

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    result = _recall_cli("--extractor-model")

    assert result.exit_code == 0, result.output
    assert len(bodies) == 2
    for body in bodies:
        assert "thinking" not in body
        assert "reasoning_effort" not in body


# --- 8. Help text ----------------------------------------------------------------------------


def test_cli_help_lists_extractor_model() -> None:
    result = CliRunner().invoke(cli.app, ["recall", "--help"], env={"COLUMNS": "200"})
    assert result.exit_code == 0
    assert "--extractor-model" in result.output
    assert "--max-tokens" in result.output
    assert "--reasoning" in result.output
