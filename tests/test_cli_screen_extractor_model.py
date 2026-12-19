"""Tests for ``landscape screen --extractor-model`` (SCREEN-754).

Offline only: temp SQLite, fake HTTP transport, ``scopes/_example`` only.
"""

from __future__ import annotations

import hashlib
import json
import threading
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
from core import screen as screen_mod
from core.entity_store import STATUS_UNSCREENED, Entity
from core.llm_calls import LlmCall
from core.runs import FAILED, FINISHED, Run
from core.screen_store import STATUS_IN_SCOPE
from tests.test_screen_cli import (  # noqa: F401  (fixtures)
    EXAMPLE_SCOPE,
    FakeLLM,
    answer,
    db_url,
    engine,
    seed_entity,
    use_llm,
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


def _ok_response(
    payload: object, *, prompt_tokens: int = 50, completion_tokens: int = 20
) -> HttpResponse:
    reply = {
        "choices": [{"message": {"content": json.dumps(payload)}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
    }
    return HttpResponse(status=200, body=json.dumps(reply).encode())


def _screen_cli(*args: str) -> Any:
    return CliRunner().invoke(cli.app, ["screen", "--scope", EXAMPLE_SCOPE, *args])


def _run_count(engine: sa.Engine, stage: str | None = None) -> int:  # noqa: F811
    stmt = sa.select(sa.func.count()).select_from(Run)
    if stage is not None:
        stmt = stmt.where(Run.stage == stage)
    with Session(engine) as session:
        return int(session.scalar(stmt) or 0)


def _runs(engine: sa.Engine) -> list[tuple[str, str]]:  # noqa: F811
    with Session(engine) as session:
        rows = session.execute(sa.select(Run.stage, Run.status).order_by(Run.id)).all()
        return [(stage, status) for stage, status in rows]


def _entity_status(engine: sa.Engine, entity_id: int) -> str:  # noqa: F811
    with Session(engine) as session:
        entity = session.get(Entity, entity_id)
        assert entity is not None
        return entity.status


# --- 1. Mutual exclusion with --cloud --------------------------------------------------------


@pytest.mark.parametrize("extra_args", [(), ("--dry-run",)], ids=["normal", "dry-run"])
def test_extractor_model_mutually_exclusive_with_cloud(
    engine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    extra_args: tuple[str, ...],
) -> None:
    _named_env(monkeypatch)
    with (
        mock.patch.object(cli, "_open_engine") as open_db,
        mock.patch.object(cli, "build_named_llm") as named,
    ):
        result = _screen_cli("--cloud", "--extractor-model", *extra_args)
    assert result.exit_code == 2, result.output
    assert "error:" in result.output
    assert "--cloud" in result.output and "--extractor-model" in result.output
    assert not open_db.called and not named.called
    assert _run_count(engine) == 0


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
    engine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    extra: dict[str, str],
    expected_token: str,
) -> None:
    seed_entity(engine, "Acme", [[(0, "We are a translation agency.")]])
    _named_env(monkeypatch, **extra)
    posts: list[str] = []
    monkeypatch.setattr(
        llm_module,
        "urllib_transport",
        lambda url, **kw: posts.append(url),  # type: ignore[func-returns-value]
    )
    with mock.patch.object(cli, "_open_engine") as open_db:
        result = _screen_cli("--extractor-model")
    assert result.exit_code == 2, result.output
    assert "error:" in result.output and expected_token in result.output
    assert not open_db.called
    assert posts == []
    assert _run_count(engine) == 0


# --- 3. Dry-run & preflight ------------------------------------------------------------------


def test_dry_run_makes_no_db_open_preflight_or_llm_call(
    engine,  # noqa: F811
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
        mock.patch.object(cli, "build_named_llm") as named,
    ):
        result = _screen_cli("--extractor-model", "--dry-run")
    assert result.exit_code == 0, result.output
    assert not open_db.called and not named.called
    assert posts == []
    assert _run_count(engine) == 0


def test_preflight_failure_exits_2_with_no_screen_run(
    engine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    eid = seed_entity(engine, "Acme", [[(0, "We are a translation agency.")]])
    _named_env(monkeypatch)

    def fail_transport(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        return HttpResponse(status=503, body=b'{"error":"down"}')

    monkeypatch.setattr(llm_module, "urllib_transport", fail_transport)
    result = _screen_cli("--extractor-model")
    assert result.exit_code == 2, result.output
    assert "error: preflight failed" in result.output
    assert _run_count(engine, stage="screen") == 0
    assert _runs(engine) == [("preflight", FAILED)]
    assert _entity_status(engine, eid) == STATUS_UNSCREENED


# --- 4. Named LLM routing, shared RunSpend & --jobs > 1 --------------------------------------


def test_screen_routes_through_named_llm_with_shared_spend(
    engine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    e1 = seed_entity(engine, "Acme", [[(0, "We are a translation agency.")]])
    e2 = seed_entity(engine, "Beta", [[(0, "We provide language services.")]])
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
        return _ok_response(answer())

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    real_named = cli.build_named_llm
    spends: list[RunSpend | None] = []

    def spy_named(settings: Any, named: Any, **kw: Any) -> Any:
        spends.append(kw.get("spend"))
        return real_named(settings, named, **kw)

    with mock.patch.object(cli, "build_named_llm", side_effect=spy_named):
        result = _screen_cli("--extractor-model")

    assert result.exit_code == 0, result.output
    assert f"preflight ok: DM_EXTRACTOR_MODEL {NAMED_MODEL}" in result.output
    assert "screened 2 skipped 0 errors 0" in result.output
    assert urls == [NAMED_URL, NAMED_URL, NAMED_URL]
    assert [b["model"] for b in bodies] == [NAMED_MODEL, NAMED_MODEL, NAMED_MODEL]
    assert all("temperature" not in b for b in bodies)
    # One shared RunSpend across _make_screen_named_llm and _preflight_named.
    assert len(spends) == 2
    assert isinstance(spends[0], RunSpend) and spends[0] is spends[1]
    assert _entity_status(engine, e1) == STATUS_IN_SCOPE
    assert _entity_status(engine, e2) == STATUS_IN_SCOPE
    assert _runs(engine) == [("preflight", FINISHED), ("screen", FINISHED)]
    with Session(engine) as session:
        logged = session.scalars(sa.select(LlmCall.model).where(LlmCall.purpose == "screen")).all()
    assert logged == [NAMED_MODEL, NAMED_MODEL]


def test_screen_extractor_model_concurrent_jobs(
    engine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    e1 = seed_entity(engine, "Acme", [[(0, "Translation agency one.")]])
    e2 = seed_entity(engine, "Beta", [[(0, "Translation agency two.")]])
    e3 = seed_entity(engine, "Gamma", [[(0, "Translation agency three.")]])
    _named_env(monkeypatch)
    lock = threading.Lock()
    call_count = 0

    def transport(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        nonlocal call_count
        with lock:
            call_count += 1
            idx = call_count
        return _ok_response({"ok": True} if idx == 1 else answer())

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    result = _screen_cli("--extractor-model", "--jobs", "2")
    assert result.exit_code == 0, result.output
    assert "screened 3 skipped 0 errors 0" in result.output
    assert call_count == 4  # 1 preflight + 3 screen calls
    assert all(_entity_status(engine, eid) == STATUS_IN_SCOPE for eid in (e1, e2, e3))


# --- 5. Cache-separated unit digest ----------------------------------------------------------


def test_screen_unit_digest_unchanged_when_named_extractor_none() -> None:
    text = "Example company text."
    prompt_suffix = "" if screen_mod.PROMPT_VERSION == "v1" else f"\0{screen_mod.PROMPT_VERSION}"
    expected_local = hashlib.sha256(
        f"example\0{text}\0temperature={screen_mod.SCREEN_TEMPERATURE}{prompt_suffix}".encode()
    ).hexdigest()
    expected_cloud = hashlib.sha256(
        f"example\0{text}\0temperature=None{prompt_suffix}".encode()
    ).hexdigest()

    assert cli._screen_unit_digest("example", text) == expected_local
    assert cli._screen_unit_digest("example", text, named_extractor=None) == expected_local
    assert cli._screen_unit_digest("example", text, cloud=True) == expected_cloud
    assert (
        cli._screen_unit_digest("example", text, cloud=True, named_extractor=None) == expected_cloud
    )


def test_screen_unit_digest_separates_named_extractor() -> None:
    text = "Example company text."
    prompt_suffix = "" if screen_mod.PROMPT_VERSION == "v1" else f"\0{screen_mod.PROMPT_VERSION}"
    expected_named = hashlib.sha256(
        f"example\0{text}\0temperature=None{prompt_suffix}\0extractor={NAMED_SPEC}".encode()
    ).hexdigest()

    local_d = cli._screen_unit_digest("example", text)
    cloud_d = cli._screen_unit_digest("example", text, cloud=True)
    named_d = cli._screen_unit_digest("example", text, named_extractor=NAMED_SPEC)
    other_d = cli._screen_unit_digest("example", text, named_extractor=f"openrouter/{NAMED_MODEL}")

    assert named_d == expected_named
    assert named_d != local_d
    assert named_d != cloud_d
    assert named_d != other_d


def test_named_extractor_rescreen_changed_reruns_after_default_and_skips_unchanged(
    engine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seed_entity(engine, "Acme", [[(0, "We are a translation agency.")]])
    # 1) Default local screen caches verdict under local digest.
    use_llm(monkeypatch, FakeLLM({"Acme": answer()}))
    first = _screen_cli()
    assert first.exit_code == 0, first.output
    assert "screened 1 skipped 0 errors 0" in first.output

    # 2) --extractor-model --rescreen-changed is NOT skipped; runs named extractor.
    # 3) Second --extractor-model --rescreen-changed skips as unchanged (preflight only).
    _named_env(monkeypatch)
    calls = 0

    def transport(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        nonlocal calls
        calls += 1
        # Call 1: preflight (run 2); Call 2: screen (run 2); Call 3: preflight (run 3).
        return _ok_response(answer() if calls == 2 else {"ok": True})

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    second = _screen_cli("--extractor-model", "--rescreen-changed")
    third = _screen_cli("--extractor-model", "--rescreen-changed")

    assert second.exit_code == 0, second.output
    assert "unchanged 0" in second.output and "screened 1 skipped 0 errors 0" in second.output
    assert third.exit_code == 0, third.output
    assert "unchanged 1" in third.output and "screened 0 skipped 0 errors 0" in third.output
    assert calls == 3


# --- 6. CAP-701 spend-cap stop ---------------------------------------------------------------


def test_extractor_model_cap_stop_exits_1_and_marks_run_failed(
    engine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    e1 = seed_entity(engine, "Acme", [[(0, "Translation agency one.")]])
    e2 = seed_entity(engine, "Beta", [[(0, "Translation agency two.")]])
    # Rate 1000/1000 USD per Mtok -> 50+20 tokens = 0.07 USD per call.
    # Budget 0.10 USD: preflight (0.07) + e1 (0.07 -> total 0.14 >= 0.10) -> e2 hits cap stop.
    _named_env(
        monkeypatch,
        DM_MODEL_RATES=f"{NAMED_MODEL}=1000/1000",
        DM_LLM_BUDGET_USD="0.10",
    )
    calls = 0

    def transport(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        nonlocal calls
        calls += 1
        return _ok_response({"ok": True} if calls == 1 else answer())

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    result = _screen_cli("--extractor-model")
    assert result.exit_code == 1, result.output
    assert calls == 2  # preflight + e1 only; e2 refused before HTTP call
    assert "screened 1 skipped 0 errors 0" in result.stdout
    assert "not_done 1" in result.stdout
    assert "stopped by the spend cap" in result.stderr
    assert _entity_status(engine, e1) == STATUS_IN_SCOPE
    assert _entity_status(engine, e2) == STATUS_UNSCREENED
    assert _runs(engine) == [("preflight", FINISHED), ("screen", FAILED)]


# --- 7. SCREENCUT-783: output limit of the paid routes ---------------------------------------

PAID_ROUTES = pytest.mark.parametrize("route", ["--extractor-model", "--cloud"])
LIMITS = pytest.mark.parametrize(
    ("setting", "expected"),
    [(None, 4096), ("512", 4096), ("9000", 9000)],
    ids=["default", "smaller", "larger"],
)


def _paid_env(monkeypatch: pytest.MonkeyPatch, setting: str | None = None) -> None:
    _named_env(monkeypatch, DM_CLOUD_LLM_API_KEY="k-cloud")
    if setting is None:
        monkeypatch.delenv("DM_CLOUD_MAX_TOKENS", raising=False)
    else:
        monkeypatch.setenv("DM_CLOUD_MAX_TOKENS", setting)


def _record_limits(monkeypatch: pytest.MonkeyPatch, *, needs: int = 1) -> list[int]:
    """Fake both paid endpoints; return the output limit of every screen request (no preflight).

    A request with a limit under ``needs`` gets a reply cut at that limit.
    """
    limits: list[int] = []

    def transport(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        request = json.loads(body)
        limit = request["max_tokens"]
        if limit == cli.PREFLIGHT_MAX_TOKENS:
            return _ok_response({"ok": True})
        limits.append(limit)
        cut = limit < needs
        if url == NAMED_URL:
            text = json.dumps(answer())
            choice = {
                "message": {"content": text[:20] if cut else text},
                "finish_reason": "length" if cut else "stop",
            }
            usage = {"prompt_tokens": 50, "completion_tokens": 20}
            reply: dict[str, Any] = {"choices": [choice], "usage": usage}
        else:
            block = {
                "type": "tool_use",
                "id": "t1",
                "name": llm_module.RESULT_TOOL_NAME,
                "input": {} if cut else answer(),
            }
            reply = {
                "content": [block],
                "stop_reason": "max_tokens" if cut else "tool_use",
                "usage": {"input_tokens": 50, "output_tokens": 20},
            }
        return HttpResponse(status=200, body=json.dumps(reply).encode())

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    return limits


@PAID_ROUTES
@LIMITS
def test_paid_screen_request_has_the_output_floor(
    engine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    setting: str | None,
    expected: int,
) -> None:
    seed_entity(engine, "Acme", [[(0, "We are a translation agency.")]])
    _paid_env(monkeypatch, setting)
    limits = _record_limits(monkeypatch)
    result = _screen_cli(route)
    assert result.exit_code == 0, result.output
    assert limits == [expected]


@PAID_ROUTES
def test_reply_longer_than_the_general_limit_is_screened_in_one_call(
    engine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    eid = seed_entity(engine, "Acme", [[(0, "We are a translation agency.")]])
    _paid_env(monkeypatch)
    limits = _record_limits(monkeypatch, needs=2000)
    result = _screen_cli(route)
    assert result.exit_code == 0, result.output
    assert _entity_status(engine, eid) == STATUS_IN_SCOPE
    assert len(limits) == 1


@PAID_ROUTES
@LIMITS
def test_dry_run_names_the_output_limit_of_the_call(
    engine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    route: str,
    setting: str | None,
    expected: int,
) -> None:
    _paid_env(monkeypatch, setting)
    result = _screen_cli(route, "--dry-run")
    assert result.exit_code == 0, result.output
    assert f"output limit per call: {expected} tokens" in result.output.splitlines()


@pytest.mark.parametrize("limit", [None, "777"], ids=["unset", "set"])
def test_local_screen_output_limit_is_unchanged(
    engine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    limit: str | None,
) -> None:
    seed_entity(engine, "Acme", [[(0, "We are a translation agency.")]])
    if limit is not None:
        monkeypatch.setenv("DM_LOCAL_MAX_TOKENS", limit)
    bodies: list[dict[str, Any]] = []

    def transport(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        bodies.append(json.loads(body))
        return _ok_response(answer())

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    result = _screen_cli()
    assert result.exit_code == 0, result.output
    assert [body.get("max_tokens") for body in bodies] == [None if limit is None else int(limit)]
    assert "output limit per call" not in _screen_cli("--dry-run").output


@PAID_ROUTES
def test_verdict_under_the_old_limit_is_not_asked_again(
    engine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    route: str,
) -> None:
    seed_entity(engine, "Acme", [[(0, "We are a translation agency.")]])
    _paid_env(monkeypatch)
    limits = _record_limits(monkeypatch)
    with mock.patch.object(cli, "SCREEN_PAID_MIN_MAX_TOKENS", 1):  # the limit before the floor
        before = _screen_cli(route)
    after = _screen_cli(route, "--rescreen-changed")
    assert before.exit_code == 0, before.output
    assert after.exit_code == 0, after.output
    assert "unchanged 1" in after.output.splitlines()
    assert limits == [1024]
