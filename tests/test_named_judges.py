"""RD-00 named model settings and independent cloud judge (Op r500); offline, fake clients."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
from typer.testing import CliRunner

from adapters import llm as llm_module
from adapters.llm import (
    BudgetedLLM,
    HttpResponse,
    LlmError,
    LlmSchemaError,
    LlmTimeout,
    LlmTruncated,
    RunSpend,
    build_named_llm,
)
from app import cli
from core import model_routing as mr
from core import support_check as sc
from core.config import load_settings
from tests.test_support_check import (
    EXAMPLE_SCOPE,
    YES,
    SeqLLM,
    _answers,
    _cli_env,
    _fixture,
)
from tests.test_understand import engine  # noqa: F401


def _env(monkeypatch, **extra: str) -> None:
    base = {
        "DM_DEEPSEEK_BASE_URL": "https://ds.example/v1",
        "DM_DEEPSEEK_API_KEY": "k-ds",
        "DM_KIMI_BASE_URL": "https://kimi.example/v1",
        "DM_KIMI_API_KEY": "k-kimi",
        "DM_LLM_GATEWAY_URL": "http://gw.example/v1",
        "DM_EXTRACTOR_MODEL": "claude-x-1",
        "DM_JUDGE_MODEL": "deepseek/deepseek-v4-flash",
        "DM_MODEL_RATES": "deepseek-v4-flash=0.3/1.2,kimi-k2=0.6/2.5",
    }
    base.update(extra)
    for k, v in base.items():
        monkeypatch.setenv(k, v)


def test_named_settings_resolve_to_provider_endpoints(monkeypatch, tmp_path: Path) -> None:
    _env(monkeypatch, DM_JUDGE2_MODEL="kimi/kimi-k2", DM_VERIFIER_MODEL="gateway/deepseek-v4-flash")
    s = load_settings(tmp_path / "none.env")
    j = mr.resolve(s, mr.JUDGE)
    assert (j.provider, j.model, j.family, j.base_url) == (
        "deepseek", "deepseek-v4-flash", "deepseek", "https://ds.example/v1"
    )  # fmt: skip
    assert (j.rate_in, j.rate_out, j.schema_mode) == (0.3, 1.2, "json_object")
    assert "k-ds" not in repr(j) and "k-ds" not in repr(s)
    j2 = mr.resolve(s, mr.JUDGE2)
    assert (j2.provider, j2.base_url, j2.family) == ("kimi", "https://kimi.example/v1", "kimi")
    v = mr.resolve(s, mr.VERIFIER)
    assert (v.provider, v.base_url, v.model) == (
        "gateway",
        "http://gw.example/v1",
        "deepseek-v4-flash",
    )
    assert mr.resolve(s, mr.EXTRACTOR).family == "claude"


def test_bare_name_is_gateway_and_family_override(monkeypatch, tmp_path: Path) -> None:
    _env(monkeypatch, DM_JUDGE_MODEL="dsv4", DM_MODEL_FAMILIES="dsv4=deepseek")
    j = mr.resolve(load_settings(tmp_path / "none.env"), mr.JUDGE)
    assert (j.provider, j.model, j.family) == ("gateway", "dsv4", "deepseek")


def test_unset_judge_refuses(monkeypatch, tmp_path: Path) -> None:
    _env(monkeypatch)
    monkeypatch.delenv("DM_JUDGE_MODEL")
    with pytest.raises(mr.ModelRoutingError, match="DM_JUDGE_MODEL"):
        mr.resolve(load_settings(tmp_path / "none.env"), mr.JUDGE)


def test_same_family_refusals(monkeypatch, tmp_path: Path) -> None:
    _env(monkeypatch, DM_EXTRACTOR_MODEL="deepseek/deepseek-chat")
    with pytest.raises(mr.ModelRoutingError, match="extractor"):
        mr.check_independence(load_settings(tmp_path / "none.env"), mr.JUDGE)
    _env(monkeypatch, DM_EXTRACTOR_MODEL="claude-x-1", DM_JUDGE2_MODEL="gateway/deepseek-r9")
    with pytest.raises(mr.ModelRoutingError, match="two judges"):
        mr.check_independence(load_settings(tmp_path / "none.env"), mr.JUDGE)
    _env(monkeypatch, DM_JUDGE2_MODEL="kimi/kimi-k2")
    got = mr.check_independence(load_settings(tmp_path / "none.env"), mr.JUDGE2)
    assert [j.family for j in got] == ["kimi", "deepseek"]


def test_build_named_llm_logs_model_and_cost(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _env(monkeypatch, DM_CLOUD_SPEND_LEDGER=str(tmp_path / "ledger.jsonl"))
    s = load_settings(tmp_path / "none.env")
    seen: dict[str, Any] = {}

    def transport(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        seen["url"], seen["body"] = url, json.loads(body)
        seen["auth"] = headers.get("Authorization")
        reply = {
            "choices": [{"message": {"content": '{"a": 1}'}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1_000_000, "completion_tokens": 1_000_000},
        }
        return HttpResponse(status=200, body=json.dumps(reply).encode())

    with sa.orm.Session(engine) as session, session.begin():
        from core.runs import Run

        run = Run(stage="t", status="running")
        session.add(run)
        session.flush()
        run_id = run.id
    llm = build_named_llm(s, mr.resolve(s, mr.JUDGE), db=engine, budget_usd=5, transport=transport)
    assert isinstance(llm, BudgetedLLM)
    res = llm.complete(
        "judge this", purpose="support_check", run_id=run_id, json_schema={"type": "object"}
    )
    assert seen["url"] == "https://ds.example/v1/chat/completions"
    assert seen["body"]["model"] == "deepseek-v4-flash"
    assert seen["body"]["response_format"] == {"type": "json_object"}
    assert "JSON schema" in seen["body"]["messages"][0]["content"]
    assert seen["auth"] == "Bearer k-ds"
    assert res.cost == pytest.approx(1.5) and llm.spent == pytest.approx(1.5)
    with engine.connect() as conn:
        row = conn.execute(sa.text("SELECT model, cost FROM llm_call")).one()
    assert row[0] == "deepseek-v4-flash" and row[1] == pytest.approx(1.5)


def _named_env(monkeypatch, tmp_path: Path, engine, **extra: str) -> None:  # noqa: F811
    _cli_env(monkeypatch, tmp_path, engine)
    _env(monkeypatch, DM_LLM_BUDGET_USD="5", **extra)


def _invoke(*extra: str) -> Any:
    return CliRunner().invoke(
        cli.app,
        ["support-check", "--scope", str(EXAMPLE_SCOPE), "--judge", "model", "--max-usd", "1.5",
         *extra],
    )  # fmt: skip


def test_cli_named_judge_decided_by_and_cost(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _fixture(engine, cells=2)
    _named_env(monkeypatch, tmp_path, engine)
    out = tmp_path / "o.json"
    judge = SeqLLM([YES, YES])
    judge.model = "deepseek-v4-flash"
    pre = SeqLLM([{}])
    pre.model = "deepseek-v4-flash"
    with mock.patch.object(cli, "_make_support_check_named_llm", side_effect=[pre, judge]) as make:
        res = _invoke("--out", str(out))
    assert res.exit_code == 0, res.output
    assert "preflight ok: DM_JUDGE_MODEL deepseek-v4-flash" in res.output
    assert pre.prompts == [cli.PREFLIGHT_PROMPT]
    assert make.call_args_list[1].kwargs["budget_usd"] == 1.5
    assert "estimate: 2 calls" in res.output
    assert {r[6] for r in _answers(engine)} == {"deepseek-v4-flash"}
    record = json.loads(out.read_text())
    assert record["decided_by"] == "deepseek-v4-flash" and record["judge_family"] == "deepseek"
    assert record["estimate_usd"] > 0 and record["cap_usd"] == 1.5
    # Named answers are not interim: export's support reads them as the cell's judge.
    with engine.connect() as conn:
        ids = [r[0] for r in conn.execute(sa.text("SELECT DISTINCT value_id FROM support_check"))]
        got = sc.cell_supports(conn, ids)
    assert {v[1] for v in got.values()} == {"deepseek-v4-flash"}


def test_cli_named_judge_preflight_failure_refuses(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _fixture(engine, cells=1)
    _named_env(monkeypatch, tmp_path, engine)
    pre = SeqLLM([LlmError("HTTP 401")])
    pre.model = "deepseek-v4-flash"
    with mock.patch.object(cli, "_make_support_check_named_llm", side_effect=[pre]) as make:
        res = _invoke()
    assert res.exit_code == 2
    assert "preflight failed for DM_JUDGE_MODEL" in res.output
    assert make.call_count == 1 and _answers(engine) == []


def test_cli_preflight_cut_reply_counts_as_reachable(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _fixture(engine, cells=1)
    _named_env(monkeypatch, tmp_path, engine)
    pre, judge = _judge_pair([YES])
    pre.replies = [LlmTruncated("cut")]
    with mock.patch.object(cli, "_make_support_check_named_llm", side_effect=[pre, judge]) as make:
        res = _invoke()
    assert res.exit_code == 0, res.output
    [line] = [x for x in res.output.splitlines() if x.startswith("preflight ok")]
    assert "DM_JUDGE_MODEL deepseek-v4-flash" in line and "output limit" in line
    assert make.call_args_list[0].kwargs["max_tokens"] == 256
    assert len(_answers(engine)) > 0


@pytest.mark.parametrize("exc", [LlmError("x"), LlmTimeout("x"), LlmSchemaError("x")])
def test_cli_preflight_other_errors_still_refuse(
    monkeypatch, tmp_path: Path, engine, exc  # noqa: F811
) -> None:  # fmt: skip
    _fixture(engine, cells=1)
    _named_env(monkeypatch, tmp_path, engine)
    pre, _ = _judge_pair([])
    pre.replies = [exc]
    with mock.patch.object(cli, "_make_support_check_named_llm", side_effect=[pre]):
        res = _invoke()
    assert res.exit_code == 2 and _answers(engine) == []


@pytest.mark.parametrize(("finish", "reachable"), [("length", True), ("stop", False)])
def test_preflight_null_http_reply_is_logged_and_billed(
    monkeypatch, tmp_path: Path, engine, capsys, finish, reachable  # noqa: F811
) -> None:  # fmt: skip
    # A fake HTTP reply through the real client, budget wrapper, call log and spend ledger.
    ledger = tmp_path / "ledger.jsonl"
    _env(monkeypatch, DM_CLOUD_SPEND_LEDGER=str(ledger))
    s = load_settings(tmp_path / "none.env")
    sent: list[dict[str, Any]] = []

    def transport(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        sent.append(json.loads(body))
        reply = {
            "choices": [{"message": {"content": None}, "finish_reason": finish}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 256},
        }
        return HttpResponse(status=200, body=json.dumps(reply).encode())

    def make(settings: Any, db: Any, named: Any, **kw: Any) -> BudgetedLLM:
        return build_named_llm(settings, named, db=db, transport=transport, **kw)

    monkeypatch.setattr(cli, "_make_support_check_named_llm", make)
    spend = RunSpend()
    judges = [mr.resolve(s, mr.JUDGE)]
    if reachable:
        cli._preflight_named(s, engine, judges, budget_usd=5, spend=spend)
        assert "preflight ok" in capsys.readouterr().out
    else:
        with pytest.raises(cli.typer.Exit) as info:
            cli._preflight_named(s, engine, judges, budget_usd=5, spend=spend)
        assert info.value.exit_code == 2
    assert [b["max_tokens"] for b in sent] == [256]
    cost = (1000 * 0.3 + 256 * 1.2) / 1e6
    assert spend.total == pytest.approx(cost)
    # SPEND-734: the billed call is in the ledger at once, so nothing of it is still pending.
    [entry] = [json.loads(line) for line in ledger.read_text().splitlines()]
    assert (entry["calls"], entry["cost_usd"]) == (1, pytest.approx(cost))
    assert llm_module._RECORDER.in_process_cost(str(ledger)) == 0.0
    with engine.connect() as conn:
        row = conn.execute(
            sa.text("SELECT purpose, status, tokens_in, tokens_out, cost FROM llm_call")
        ).one()
        status = conn.execute(sa.text("SELECT status FROM run WHERE stage = 'preflight'")).scalar()
    assert tuple(row[:4]) == ("preflight", "error", 1000, 256)
    assert row[4] == pytest.approx(cost, abs=1e-6)
    assert status == (cli.FINISHED if reachable else cli.FAILED)


def test_cli_named_judge_refuses_same_family(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _named_env(monkeypatch, tmp_path, engine, DM_EXTRACTOR_MODEL="deepseek-chat")
    with mock.patch.object(cli, "_make_support_check_named_llm") as make:
        res = _invoke()
    assert res.exit_code == 2 and "family" in res.output
    make.assert_not_called()


def test_cli_named_judge_refuses_judges_same_family(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _named_env(monkeypatch, tmp_path, engine, DM_JUDGE2_MODEL="gateway/deepseek-r9")
    with mock.patch.object(cli, "_make_support_check_named_llm") as make:
        res = _invoke()
    assert res.exit_code == 2 and "two judges" in res.output
    make.assert_not_called()


def test_cli_named_judge_needs_live_rates(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _named_env(monkeypatch, tmp_path, engine, DM_MODEL_RATES="other=1/1")
    with mock.patch.object(cli, "_make_support_check_named_llm") as make:
        res = _invoke()
    assert res.exit_code == 2 and "DM_MODEL_RATES" in res.output
    make.assert_not_called()


def _set_extractors(engine, ids: list[int], models: list[str]) -> None:  # noqa: F811
    with engine.begin() as conn:
        for aid, m in zip(ids, models, strict=True):
            conn.execute(
                sa.text("UPDATE assessment SET extractor_model = :m WHERE id = :i"),
                {"m": m, "i": aid},
            )


def _judge_pair(replies: list[object]) -> tuple[SeqLLM, SeqLLM]:
    pre = SeqLLM([{}])
    pre.model = "deepseek-v4-flash"
    judge = SeqLLM(replies)
    judge.model = "deepseek-v4-flash"
    return pre, judge


def test_cli_named_judge_skips_same_family_cells(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    ids = _fixture(engine, cells=2)
    _set_extractors(engine, ids, ["deepseek/deepseek-chat", "claude-x-1"])
    _named_env(monkeypatch, tmp_path, engine)
    out = tmp_path / "o.json"
    pre, judge = _judge_pair([YES])
    with mock.patch.object(cli, "_make_support_check_named_llm", side_effect=[pre, judge]):
        res = _invoke("--out", str(out))
    assert res.exit_code == 0, res.output
    assert "estimate: 1 calls" in res.output
    assert "skipped same_family 1" in res.output
    assert len(judge.prompts) == 1
    assert {r[1] for r in _answers(engine)} == {ids[1]}
    record = json.loads(out.read_text())
    assert record["skipped_same_family"] == 1 and record["extractor_unknown"] == 0
    assert record["quotes"] == 1


def test_cli_named_judge_cell_family_honours_override(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    # DM_MODEL_FAMILIES puts a differently-prefixed extractor in the judge's family: skipped.
    ids = _fixture(engine, cells=2)
    _set_extractors(engine, ids, ["other-x-1", "claude-y-1"])
    _named_env(monkeypatch, tmp_path, engine, DM_MODEL_FAMILIES="other-x-1=deepseek")
    out = tmp_path / "o.json"
    pre, judge = _judge_pair([YES])
    with mock.patch.object(cli, "_make_support_check_named_llm", side_effect=[pre, judge]):
        res = _invoke("--out", str(out))
    assert res.exit_code == 0, res.output
    assert "estimate: 1 calls" in res.output and "skipped same_family 1" in res.output
    assert {r[1] for r in _answers(engine)} == {ids[1]}
    assert json.loads(out.read_text())["skipped_same_family"] == 1


def test_cli_named_judge_unknown_extractor_judged(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    ids = _fixture(engine, cells=2)
    _set_extractors(engine, ids, ["", "claude-x-1"])
    _named_env(monkeypatch, tmp_path, engine)
    out = tmp_path / "o.json"
    pre, judge = _judge_pair([YES, YES])
    with mock.patch.object(cli, "_make_support_check_named_llm", side_effect=[pre, judge]):
        res = _invoke("--out", str(out))
    assert res.exit_code == 0, res.output
    assert "estimate: 2 calls" in res.output and "extractor_unknown 1" in res.output
    record = json.loads(out.read_text())
    assert record["skipped_same_family"] == 0 and record["extractor_unknown"] == 1


def test_cli_named_judge_all_same_family_no_call(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    ids = _fixture(engine, cells=2)
    _set_extractors(engine, ids, ["deepseek-chat", "deepseek/deepseek-v3"])
    _named_env(monkeypatch, tmp_path, engine)
    out = tmp_path / "o.json"
    with mock.patch.object(cli, "_make_support_check_named_llm") as make:
        res = _invoke("--out", str(out))
    assert res.exit_code == 0, res.output
    make.assert_not_called()
    assert "estimate: 0 calls" in res.output and "skipped same_family 2" in res.output
    assert _answers(engine) == []
    record = json.loads(out.read_text())
    assert record["quotes"] == 0 and record["skipped_same_family"] == 2
    assert record["judge_model"] == "deepseek-v4-flash"


# --- ROUTE-692: an unprefixed name of a configured provider's family is refused -------------------


def _runs(engine) -> int:  # noqa: F811
    with engine.connect() as conn:
        return int(conn.execute(sa.text("SELECT count(*) FROM run")).scalar_one())


def test_require_explicit_provider_rules(monkeypatch, tmp_path: Path) -> None:
    def check(value: str, **extra: str) -> mr.NamedModel:
        _env(monkeypatch, DM_JUDGE_MODEL=value, **extra)
        s = load_settings(tmp_path / "none.env")
        named = mr.resolve(s, mr.JUDGE)  # resolve itself never refuses
        mr.require_explicit_provider(s, [named])
        return named

    assert check("deepseek/deepseek-v4-flash").prefixed
    assert check("DeepSeek/deepseek-v4-flash").prefixed
    assert check("gateway/deepseek-v4-flash").prefixed
    assert not check("other-model").prefixed
    assert check("minimax-m1").provider == "gateway"  # default provider without a base URL
    for bare in ("deepseek-v4-flash", "DeepSeek-V4", "vendor/deepseek-v4"):
        with pytest.raises(mr.ModelRoutingError) as err:
            check(bare)
        assert "DM_JUDGE_MODEL" in str(err.value)
        assert f"deepseek/{bare}" in str(err.value) and f"gateway/{bare}" in str(err.value)
        assert "://" not in str(err.value) and "k-ds" not in str(err.value)
    # DM_MODEL_FAMILIES decides the family, both ways
    with pytest.raises(mr.ModelRoutingError, match="deepseek/dsv4"):
        check("dsv4", DM_MODEL_FAMILIES="dsv4=deepseek")
    assert check("deepseek-local", DM_MODEL_FAMILIES="deepseek-local=homemade").prefixed is False


@pytest.mark.parametrize(
    ("judge", "env", "setting", "model", "provider"),
    [
        ("model", {"DM_JUDGE_MODEL": "deepseek-v4-flash"},
         "DM_JUDGE_MODEL", "deepseek-v4-flash", "deepseek"),
        ("model2", {"DM_JUDGE2_MODEL": "kimi-k2"}, "DM_JUDGE2_MODEL", "kimi-k2", "kimi"),
        # the other configured judge is preflighted, so it is called too
        ("model", {"DM_JUDGE2_MODEL": "kimi-k2"}, "DM_JUDGE2_MODEL", "kimi-k2", "kimi"),
        ("model", {"DM_JUDGE_MODEL": "dsv4", "DM_MODEL_FAMILIES": "dsv4=deepseek"},
         "DM_JUDGE_MODEL", "dsv4", "deepseek"),
    ],
)  # fmt: skip
def test_cli_named_judge_refuses_unprefixed_provider_family(
    monkeypatch, tmp_path: Path, engine, judge, env, setting, model, provider  # noqa: F811
) -> None:  # fmt: skip
    _fixture(engine, cells=1)
    _named_env(monkeypatch, tmp_path, engine, **env)
    before = _runs(engine)
    out = tmp_path / "o.json"
    with mock.patch.object(cli, "_make_support_check_named_llm") as make:
        res = _invoke("--judge", judge, "--out", str(out))
    assert res.exit_code == 2, res.output
    for text in (setting, f"{provider}/{model}", f"gateway/{model}"):
        assert text in res.output
    make.assert_not_called()
    assert _runs(engine) == before and not out.exists()


@pytest.mark.parametrize(
    ("value", "provider", "model"),
    [
        ("deepseek/deepseek-v4-flash", "deepseek", "deepseek-v4-flash"),
        ("gateway/deepseek-v4-flash", "gateway", "deepseek-v4-flash"),
        ("other-model", "gateway", "other-model"),
    ],
)
def test_cli_named_judge_shows_providers_before_preflight(
    monkeypatch, tmp_path: Path, engine, value, provider, model  # noqa: F811
) -> None:  # fmt: skip
    # The extractor is only compared, not called: its unprefixed provider-family name is fine.
    _fixture(engine, cells=1)
    _named_env(
        monkeypatch, tmp_path, engine, DM_JUDGE_MODEL=value, DM_JUDGE2_MODEL="kimi/kimi-k2",
        DM_MINIMAX_BASE_URL="https://mm.example/v1", DM_EXTRACTOR_MODEL="minimax-m1",
        DM_MODEL_RATES="deepseek-v4-flash=0.3/1.2,kimi-k2=0.6/2.5,other-model=1/1",
    )  # fmt: skip
    fakes = [SeqLLM([{}]), SeqLLM([{}]), SeqLLM([YES])]
    for fake, name in zip(fakes, (model, "kimi-k2", model), strict=True):
        fake.model = name
    with mock.patch.object(cli, "_make_support_check_named_llm", side_effect=fakes):
        res = _invoke()
    assert res.exit_code == 0, res.output
    estimate = next(x for x in res.output.splitlines() if x.startswith("estimate:"))
    assert f"DM_JUDGE_MODEL {model} on provider {provider}" in estimate
    assert "DM_JUDGE2_MODEL kimi-k2 on provider kimi" in estimate
    assert res.output.index("estimate:") < res.output.index("preflight ok")
    assert not any(s in res.output for s in ("k-ds", "k-kimi", "://"))


@pytest.mark.parametrize(
    ("judge_opt", "env_cap", "cli_cap", "expected"),
    [
        ("model", None, None, 4096),
        ("model", "8192", None, 8192),
        ("model", None, "512", 512),
        ("model2", None, None, 4096),
        ("model2", None, "6000", 6000),
    ],
)
def test_cli_named_judge_max_tokens_floor_override_and_preflight(
    monkeypatch, tmp_path: Path, engine, judge_opt, env_cap, cli_cap, expected  # noqa: F811
) -> None:  # fmt: skip
    _fixture(engine, cells=1)
    extra_env: dict[str, str] = {}
    if judge_opt == "model2":
        extra_env["DM_JUDGE2_MODEL"] = "kimi/kimi-k2"
        extra_env["DM_MODEL_RATES"] = "deepseek-v4-flash=0.3/1.2,kimi-k2=0.6/2.5"
    if env_cap is not None:
        extra_env["DM_CLOUD_MAX_TOKENS"] = env_cap
    _named_env(monkeypatch, tmp_path, engine, **extra_env)
    out = tmp_path / "o.json"
    model_name = "kimi-k2" if judge_opt == "model2" else "deepseek-v4-flash"
    fakes = [SeqLLM([{}]), SeqLLM([YES])]
    if judge_opt == "model2":
        # Both DM_JUDGE_MODEL and DM_JUDGE2_MODEL are preflighted when both are set.
        pre1, pre2, judge = SeqLLM([{}]), SeqLLM([{}]), SeqLLM([YES])
        pre1.model, pre2.model, judge.model = "deepseek-v4-flash", model_name, model_name
        fakes = [pre1, pre2, judge]
    else:
        for f in fakes:
            f.model = model_name
    args = [
        "support-check", "--scope", str(EXAMPLE_SCOPE), "--judge", judge_opt,
        "--max-usd", "1.5", "--out", str(out),
    ]  # fmt: skip
    if cli_cap is not None:
        args.extend(["--max-tokens", cli_cap])
    with mock.patch.object(cli, "_make_support_check_named_llm", side_effect=fakes) as make:
        res = CliRunner().invoke(cli.app, args)
    assert res.exit_code == 0, res.output
    # Every preflight call keeps PREFLIGHT_MAX_TOKENS (256), unaffected by floor or --max-tokens.
    for pre_call in make.call_args_list[:-1]:
        assert pre_call.kwargs["max_tokens"] == cli.PREFLIGHT_MAX_TOKENS == 256
    assert make.call_args_list[-1].kwargs["max_tokens"] == expected
    record = json.loads(out.read_text())
    assert record["max_tokens"] == expected


def test_cli_named_judge_estimate_reflects_max_tokens(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _fixture(engine, cells=1)
    _named_env(monkeypatch, tmp_path, engine)
    estimates: list[float] = []
    for extra in ([], ["--max-tokens", "512"]):
        out = tmp_path / f"o_{len(estimates)}.json"
        pre, judge = _judge_pair([YES])
        with mock.patch.object(cli, "_make_support_check_named_llm", side_effect=[pre, judge]):
            res = _invoke("--out", str(out), *extra)
        assert res.exit_code == 0, res.output
        estimates.append(json.loads(out.read_text())["estimate_usd"])
        with engine.begin() as conn:
            conn.execute(sa.text("DELETE FROM support_check"))
    assert estimates[0] > estimates[1]


# --- JUDGECUT-781: ``support-check --reasoning`` ----------------------------------------------------

MINIMAX = {
    "DM_MINIMAX_BASE_URL": "https://mm.example/v1",
    "DM_MINIMAX_API_KEY": "k-mm",
    "DM_JUDGE_MODEL": "minimax/judge-1",
    "DM_MODEL_RATES": "judge-1=0.3/1.2,deepseek-v4-flash=0.3/1.2,kimi-k2=0.6/2.5",
}


def _wire(monkeypatch, tmp_path: Path, engine, **extra: str) -> list[bytes]:  # noqa: F811
    """The real client, budget wrapper and call log over a fake transport; the sent bodies."""
    _named_env(
        monkeypatch, tmp_path, engine,
        **{**MINIMAX, "DM_CLOUD_SPEND_LEDGER": str(tmp_path / "l.jsonl"), **extra},
    )  # fmt: skip
    sent: list[bytes] = []

    def transport(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        sent.append(body)
        reply = {
            "choices": [{"message": {"content": json.dumps(YES)}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 10},
        }
        return HttpResponse(200, json.dumps(reply).encode())

    def make(settings: Any, db: Any, named: Any, **kw: Any) -> BudgetedLLM:
        return build_named_llm(settings, named, db=db, transport=transport, **kw)

    monkeypatch.setattr(cli, "_make_support_check_named_llm", make)
    return sent


def _judged(sent: list[bytes]) -> list[dict[str, Any]]:
    bodies = [json.loads(b) for b in sent]
    return [b for b in bodies if b["messages"][0]["content"] != cli.PREFLIGHT_PROMPT]


def _stored_reasoning(engine, run_id: int) -> list[tuple[Any, ...]]:  # noqa: F811
    """As a later reader finds it: the setting of the run that wrote each answer."""
    stmt = sa.text(
        "SELECT DISTINCT s.value_id, c.reasoning FROM support_check s JOIN llm_call c"
        " ON c.run_id = s.run_id AND c.purpose = 'support_check' WHERE s.run_id = :r ORDER BY 1"
    )
    with engine.connect() as conn:
        return [tuple(r) for r in conn.execute(stmt, {"r": run_id})]


@pytest.mark.parametrize("judge", ["model", "model2"])
def test_cli_reasoning_reaches_every_judge_call_and_the_records(
    monkeypatch, tmp_path: Path, engine, judge  # noqa: F811
) -> None:  # fmt: skip
    ids = _fixture(engine, cells=3)
    extra = {}
    if judge == "model2":
        extra = {"DM_JUDGE_MODEL": "deepseek/deepseek-v4-flash",
                 "DM_JUDGE2_MODEL": "minimax/judge-1"}  # fmt: skip
    sent = _wire(monkeypatch, tmp_path, engine, **extra)
    out = tmp_path / "o.json"
    res = _invoke("--judge", judge, "--reasoning", "low", "--out", str(out))
    assert res.exit_code == 0, res.output
    assert [b.get("reasoning_effort") for b in _judged(sent)] == ["low"] * 3
    lines = res.output.splitlines()
    assert "reasoning low" in next(x for x in lines if x.startswith("estimate:"))
    assert "reasoning low" in next(x for x in lines if x.startswith("judge:"))
    record = json.loads(out.read_text())
    assert record["reasoning"] == "low"
    stored = _stored_reasoning(engine, record["support_check_run_id"])
    assert stored == [(i, "low") for i in ids]


def test_cli_without_reasoning_the_request_is_unchanged(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    ids = _fixture(engine, cells=1)
    sent = _wire(monkeypatch, tmp_path, engine)
    out = tmp_path / "o.json"
    res = _invoke("--out", str(out))
    assert res.exit_code == 0, res.output
    [body] = _judged(sent)
    # The whole request, byte for byte: nothing beside these four fields.
    content = body["messages"][0]["content"]
    expected = {
        "model": "judge-1",
        "messages": [{"role": "user", "content": content}],
        "max_tokens": 4096,
        "response_format": {"type": "json_object"},
    }
    assert sent[-1] == json.dumps(expected, separators=(",", ":")).encode()
    assert "reasoning model default" in res.output
    record = json.loads(out.read_text())
    assert record["reasoning"] is None
    assert _stored_reasoning(engine, record["support_check_run_id"]) == [(ids[0], None)]


@pytest.mark.parametrize(
    ("args", "env", "told"),
    [
        (["--reasoning", "off"], {}, "'off' is not known for provider 'minimax'; known: low"),
        (["--reasoning", "low"], {"DM_JUDGE_MODEL": "deepseek/deepseek-v4-flash"},
         "'low' is not known for provider 'deepseek'"),
        (["--reasoning", "low"], {"DM_JUDGE_MODEL": "kimi/kimi-k2"},
         "reasoning cannot be set for provider 'kimi'"),
        # the judge that is called decides, not the other configured one
        (["--judge", "model2", "--reasoning", "low"], {"DM_JUDGE2_MODEL": "kimi/kimi-k2"},
         "reasoning cannot be set for provider 'kimi'"),
        (["--reasoning", "high"], {}, "is not one of"),
        (["--judge", "local", "--reasoning", "low"], {}, "--reasoning requires --judge model"),
        (["--judge", "cloud", "--reasoning", "low"], {}, "--reasoning requires --judge model"),
    ],
)  # fmt: skip
def test_cli_reasoning_refused_before_any_call(
    monkeypatch, tmp_path: Path, engine, args, env, told  # noqa: F811
) -> None:  # fmt: skip
    _fixture(engine, cells=1)
    sent = _wire(monkeypatch, tmp_path, engine, **env)
    before = _runs(engine)
    out = tmp_path / "o.json"
    with (
        mock.patch.object(cli, "_make_support_check_llm") as local,
        mock.patch.object(cli, "_make_support_check_cloud_llm") as cloud,
    ):
        res = _invoke(*args, "--out", str(out))
    assert res.exit_code == 2, res.output
    assert told in res.output
    local.assert_not_called()
    cloud.assert_not_called()
    assert sent == [] and _runs(engine) == before and not out.exists()


def test_cli_reasoning_leaves_stored_answers_valid(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    # The setting is no part of the resume rule: an answered quote is not asked again, and both
    # kinds of answer count alike.
    _fixture(engine, cells=2)
    sent = _wire(monkeypatch, tmp_path, engine)
    assert _invoke("--limit", "1").exit_code == 0
    res = _invoke("--reasoning", "low")
    assert res.exit_code == 0, res.output
    assert [b.get("reasoning_effort") for b in _judged(sent)] == [None, "low"]
    assert "cells 2 confirmed 2" in res.output
    calls = len(sent)
    res = _invoke("--reasoning", "low")
    assert res.exit_code == 0 and "estimate: 0 calls" in res.output
    assert len(sent) == calls


def test_cli_reasoning_estimate_uses_calls_of_the_same_setting(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    from core.llm_calls import record_llm_call

    _fixture(engine, cells=1)
    _wire(monkeypatch, tmp_path, engine)
    run_id = cli._open_run(engine, "t")

    def earlier(reasoning: str | None, tokens_out: int) -> None:
        for _ in range(30):
            record_llm_call(
                engine, run_id=run_id, model="judge-1", purpose=sc.PURPOSE, prompt="p" * 1000,
                tokens_in=300, tokens_out=tokens_out, reasoning=reasoning,
            )  # fmt: skip

    def estimate(*extra: str) -> float:
        # A cap below any estimate: the refusal shows the figure and nothing is called.
        res = _invoke("--max-usd", "0.0000001", *extra)
        assert res.exit_code == 2, res.output
        line = next(x for x in res.output.splitlines() if x.startswith("estimate:"))
        return float(line.split(" up to ")[1].split(" USD")[0])

    full = 4096 * 1.2 / 1e6  # the output part at the limit
    earlier("low", 100)
    assert estimate() > full  # cheap limited calls say nothing about unlimited ones
    assert estimate("--reasoning", "low") < full
    earlier(None, 3000)
    assert 3000 * 1.2 / 1e6 < estimate()
    assert estimate("--reasoning", "low") < full / 2
