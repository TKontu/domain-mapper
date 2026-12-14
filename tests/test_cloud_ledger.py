"""Tests for the cumulative cloud-spend ledger and cap guard (CS-01); fake transport, no network."""

from __future__ import annotations

import dataclasses
import json
import threading
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine
from sqlalchemy.pool import StaticPool
from typer.testing import CliRunner

from adapters import llm as llm_mod
from adapters.llm import (
    CloudSpendRefused,
    HttpResponse,
    LlmError,
    RunSpend,
    append_ledger_entry,
    build_llm,
    _flush_cloud_spend,
    read_ledger_total,
)
from app import cli
from core.config import Settings, load_settings
from core.runs import create_all

PROMPT = "classify the neutral widget page"


class FakeTransport:
    def __init__(self, tokens_in: int, tokens_out: int) -> None:
        self.calls = 0
        self.body = json.dumps(
            {
                "content": [{"type": "text", "text": "ok"}],
                "stop_reason": "end_turn",
                "usage": {"input_tokens": tokens_in, "output_tokens": tokens_out},
            }
        ).encode()

    def __call__(
        self, url: str, *, headers: Mapping[str, str], body: bytes, timeout: float
    ) -> HttpResponse:
        self.calls += 1
        return HttpResponse(200, self.body)


@pytest.fixture
def engine() -> Iterator[Engine]:
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    create_all(engine)
    yield engine
    engine.dispose()


def settings(ledger: Path | None, **kw: object) -> Settings:
    return Settings(
        cloud_api_key="test-key",
        cloud_cost_per_mtok_in=1.0,
        cloud_cost_per_mtok_out=1.0,
        cloud_spend_ledger=None if ledger is None else str(ledger),
        **kw,  # type: ignore[arg-type]
    )


def lines(path: Path) -> list[dict[str, object]]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def test_refuses_when_ledger_unset(engine: Engine) -> None:
    transport = FakeTransport(1, 1)
    with pytest.raises(CloudSpendRefused, match="DM_CLOUD_SPEND_LEDGER"):
        build_llm(settings(None), "cloud", db=engine, transport=transport)
    assert transport.calls == 0


def test_local_backend_needs_no_ledger(engine: Engine) -> None:
    build_llm(Settings(), "local", db=engine, transport=FakeTransport(1, 1))


def test_refuses_when_total_plus_estimate_exceeds_cap(engine: Engine, tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    append_ledger_entry(ledger, {"kind": "baseline", "cost_usd": 20.0})
    transport = FakeTransport(1, 1)
    with pytest.raises(CloudSpendRefused, match="cap.*DM_CLOUD_TOTAL_BUDGET_USD"):
        build_llm(
            settings(ledger, cloud_cumulative_cap_usd=25.0),
            "cloud",
            db=engine,
            transport=transport,
            budget_usd=6.0,
        )
    assert transport.calls == 0
    assert len(lines(ledger)) == 1


def test_run_estimate_overrides_budget(engine: Engine, tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    append_ledger_entry(ledger, {"kind": "baseline", "cost_usd": 20.0})
    s = settings(ledger, cloud_run_estimate_usd=1.0)
    build_llm(s, "cloud", db=engine, transport=FakeTransport(1, 1), budget_usd=6.0)
    _flush_cloud_spend()
    s = settings(ledger, cloud_run_estimate_usd=5.5)
    with pytest.raises(CloudSpendRefused):
        build_llm(s, "cloud", db=engine, transport=FakeTransport(1, 1), budget_usd=0.0)


def test_allowed_run_appends_one_line_with_summed_cost(engine: Engine, tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    llm = build_llm(
        settings(ledger), "cloud", db=engine, transport=FakeTransport(1_000_000, 500_000)
    )
    llm.complete(PROMPT, purpose="screen", run_id=7)
    llm.complete(PROMPT, purpose="screen", run_id=7)
    _flush_cloud_spend()
    _flush_cloud_spend()  # idempotent: nothing pending
    entries = lines(ledger)
    assert len(entries) == 1
    entry = entries[0]
    assert entry["kind"] == "run"
    assert entry["calls"] == 2
    assert entry["cost_usd"] == pytest.approx(3.0)
    assert entry["run_id"] == 7
    assert entry["model"] == "cloud-model"
    assert entry["db"] == "sqlite://"
    assert str(entry["ts"]).endswith("+00:00")
    assert read_ledger_total(ledger).total_usd == pytest.approx(3.0)


def test_db_url_credentials_are_stripped(tmp_path: Path) -> None:
    assert llm_mod._public_db_url("postgresql+psycopg://u:secret@h:5432/d") == (
        "postgresql+psycopg://h:5432/d"
    )


def test_baseline_line_is_counted(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    append_ledger_entry(ledger, {"kind": "baseline", "cost_usd": 29.33})
    append_ledger_entry(ledger, {"kind": "run", "cost_usd": 0.5})
    summary = read_ledger_total(ledger)
    assert summary.total_usd == pytest.approx(29.83)
    assert summary.entries == 2


def test_missing_ledger_file_is_zero(tmp_path: Path) -> None:
    assert read_ledger_total(tmp_path / "none.jsonl").total_usd == 0.0


def test_malformed_line_fails_closed_with_line_number(engine: Engine, tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text('{"kind": "baseline", "cost_usd": 1}\nnot json\n')
    with pytest.raises(CloudSpendRefused, match="line 2"):
        build_llm(settings(ledger), "cloud", db=engine, transport=FakeTransport(1, 1))
    ledger.write_text('{"kind": "run", "cost_usd": -1}\n')
    with pytest.raises(CloudSpendRefused, match="line 1"):
        read_ledger_total(ledger)


def test_concurrent_appends_keep_lines_intact(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    pad = "x" * 4000

    def worker(i: int) -> None:
        for j in range(25):
            append_ledger_entry(ledger, {"kind": "run", "cost_usd": 0.01, "note": f"{i}-{j}{pad}"})

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    entries = lines(ledger)
    assert len(entries) == 200
    assert read_ledger_total(ledger).total_usd == pytest.approx(2.0)


def test_settings_read_ledger_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("DM_CLOUD_SPEND_LEDGER", str(tmp_path / "l.jsonl"))
    monkeypatch.delenv("DM_CLOUD_TOTAL_BUDGET_USD", raising=False)
    monkeypatch.setenv("DM_CLOUD_CUMULATIVE_CAP_USD", "30")
    monkeypatch.setenv("DM_CLOUD_RUN_ESTIMATE_USD", "2.5")
    s = load_settings(tmp_path / "missing.env")
    assert s.cloud_spend_ledger == str(tmp_path / "l.jsonl")
    assert s.cloud_cumulative_cap_usd == 30.0
    assert s.cloud_run_estimate_usd == 2.5
    monkeypatch.delenv("DM_CLOUD_CUMULATIVE_CAP_USD")
    monkeypatch.delenv("DM_CLOUD_RUN_ESTIMATE_USD")
    s = load_settings(tmp_path / "missing.env")
    assert s.cloud_cumulative_cap_usd == 25.0
    assert s.cloud_run_estimate_usd is None


@pytest.fixture
def no_cap_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    monkeypatch.delenv("DM_CLOUD_TOTAL_BUDGET_USD", raising=False)
    monkeypatch.delenv("DM_CLOUD_CUMULATIVE_CAP_USD", raising=False)
    return monkeypatch


def test_total_budget_sets_cap(no_cap_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    no_cap_env.setenv("DM_CLOUD_TOTAL_BUDGET_USD", "50")
    assert load_settings(tmp_path / "missing.env").cloud_cumulative_cap_usd == 50.0


def test_total_budget_wins_over_legacy(no_cap_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    no_cap_env.setenv("DM_CLOUD_TOTAL_BUDGET_USD", "50")
    no_cap_env.setenv("DM_CLOUD_CUMULATIVE_CAP_USD", "30")
    assert load_settings(tmp_path / "missing.env").cloud_cumulative_cap_usd == 50.0


def test_legacy_cap_alone_still_works(no_cap_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    no_cap_env.setenv("DM_CLOUD_CUMULATIVE_CAP_USD", "30")
    assert load_settings(tmp_path / "missing.env").cloud_cumulative_cap_usd == 30.0


def test_no_cap_env_defaults_to_25(no_cap_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    assert load_settings(tmp_path / "missing.env").cloud_cumulative_cap_usd == 25.0


def test_malformed_total_budget_raises(no_cap_env: pytest.MonkeyPatch, tmp_path: Path) -> None:
    no_cap_env.setenv("DM_CLOUD_TOTAL_BUDGET_USD", "lots")
    no_cap_env.setenv("DM_CLOUD_CUMULATIVE_CAP_USD", "30")
    with pytest.raises(ValueError, match="DM_CLOUD_TOTAL_BUDGET_USD"):
        load_settings(tmp_path / "missing.env")


def _cli(args: list[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> object:
    monkeypatch.chdir(tmp_path)
    return CliRunner().invoke(cli.app, ["cloud-spend", *args])


def test_cloud_spend_text_and_json(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    append_ledger_entry(ledger, {"kind": "baseline", "cost_usd": 20.0})
    append_ledger_entry(ledger, {"kind": "run", "cost_usd": 1.5})
    monkeypatch.setenv("DM_CLOUD_SPEND_LEDGER", str(ledger))
    monkeypatch.delenv("DM_CLOUD_CUMULATIVE_CAP_USD", raising=False)
    monkeypatch.delenv("DM_CLOUD_TOTAL_BUDGET_USD", raising=False)
    result = _cli([], monkeypatch, tmp_path)
    assert result.exit_code == 0, result.output  # type: ignore[attr-defined]
    out = result.output  # type: ignore[attr-defined]
    assert "total 21.5000 USD" in out
    assert "cap 25.0000 USD" in out
    assert "headroom 3.5000 USD" in out
    assert "entries 2" in out
    result = _cli(["--format", "json"], monkeypatch, tmp_path)
    data = json.loads(result.output)  # type: ignore[attr-defined]
    assert data == {"total_usd": 21.5, "cap_usd": 25.0, "headroom_usd": 3.5, "entries": 2}


def test_cloud_spend_unset_and_malformed_exit_2(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("DM_CLOUD_SPEND_LEDGER", raising=False)
    unset = _cli([], monkeypatch, tmp_path)
    assert unset.exit_code == 2  # type: ignore[attr-defined]
    assert "DM_CLOUD_SPEND_LEDGER" in unset.output  # type: ignore[attr-defined]
    ledger = tmp_path / "ledger.jsonl"
    ledger.write_text("{bad\n")
    monkeypatch.setenv("DM_CLOUD_SPEND_LEDGER", str(ledger))
    result = _cli([], monkeypatch, tmp_path)
    assert result.exit_code == 2  # type: ignore[attr-defined]
    assert "line 1" in result.output  # type: ignore[attr-defined]


# --- SCREEN-717: a local route with a rate is a paid route -----------------------------------


class LocalTransport(FakeTransport):
    """A gateway reply of ``tokens_in``/``tokens_out``; ``content`` is the message text."""

    def __init__(self, tokens_in: int, tokens_out: int, content: str = "{}") -> None:
        super().__init__(tokens_in, tokens_out)
        self.body = json.dumps(
            {
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": tokens_in, "completion_tokens": tokens_out},
            }
        ).encode()


def local_settings(ledger: Path | None, rate_in: float, rate_out: float, **kw: object) -> Settings:
    return Settings(
        local_model="small-model",
        local_cost_per_mtok_in=rate_in,
        local_cost_per_mtok_out=rate_out,
        cloud_spend_ledger=None if ledger is None else str(ledger),
        **kw,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize("rates", [(1.0, 0.0), (0.0, 1.0)], ids=["in", "out"])
def test_paid_local_route_is_refused_before_any_call(
    engine: Engine, tmp_path: Path, rates: tuple[float, float]
) -> None:
    transport = LocalTransport(1, 1)
    with pytest.raises(CloudSpendRefused, match="DM_CLOUD_SPEND_LEDGER"):
        build_llm(local_settings(None, *rates), "local", db=engine, transport=transport)
    ledger = tmp_path / "ledger.jsonl"
    append_ledger_entry(ledger, {"kind": "baseline", "cost_usd": 20.0})
    with pytest.raises(CloudSpendRefused, match="cap.*DM_CLOUD_TOTAL_BUDGET_USD"):
        build_llm(
            local_settings(ledger, *rates), "local", db=engine, transport=transport, budget_usd=6.0
        )
    assert transport.calls == 0


@pytest.mark.parametrize("budget", [None, 10.0], ids=["plain", "budgeted"])
def test_paid_local_route_leaves_one_ledger_line(
    engine: Engine, tmp_path: Path, budget: float | None
) -> None:
    ledger = tmp_path / "ledger.jsonl"
    llm = build_llm(
        local_settings(ledger, 1.0, 2.0),
        "local",
        db=engine,
        transport=LocalTransport(1_000_000, 500_000),
        budget_usd=budget,
    )
    llm.complete(PROMPT, purpose="screen", run_id=7)
    llm.complete(PROMPT, purpose="screen", run_id=7)
    _flush_cloud_spend()
    [entry] = lines(ledger)
    assert (entry["calls"], entry["run_id"], entry["model"]) == (2, 7, "small-model")
    assert entry["cost_usd"] == pytest.approx(4.0)


def test_free_local_route_writes_no_ledger_line(engine: Engine, tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    append_ledger_entry(ledger, {"kind": "baseline", "cost_usd": 99.0})  # over the cap
    llm = build_llm(
        local_settings(ledger, 0.0, 0.0), "local", db=engine, transport=LocalTransport(9, 9)
    )
    llm.complete(PROMPT, purpose="screen", run_id=1)
    _flush_cloud_spend()
    assert len(lines(ledger)) == 1


def test_paid_local_calls_count_once_with_a_shared_counter(engine: Engine, tmp_path: Path) -> None:
    """Two wrappers on one counter, one of them raising a billed error: every call counts once."""
    ledger = tmp_path / "ledger.jsonl"
    s = local_settings(ledger, 1.0, 0.0)
    spend = RunSpend()
    good, bad = (
        build_llm(
            s,
            "local",
            db=engine,
            transport=LocalTransport(1_000_000, 0, content),
            budget_usd=10.0,
            spend=spend,
        )
        for content in ("{}", "not json")
    )
    schema: dict[str, object] = {"type": "object"}
    good.complete(PROMPT, purpose="assess", run_id=1, json_schema=schema)
    with pytest.raises(LlmError):
        bad.complete(PROMPT, purpose="verify", run_id=1, json_schema=schema)
    _flush_cloud_spend()
    [entry] = lines(ledger)
    assert entry["calls"] == 2
    assert entry["cost_usd"] == pytest.approx(2.0)
    assert spend.total == pytest.approx(2.0)


LOCAL_SEAMS: list[Callable[..., object]] = [
    cli._make_screen_llm,
    cli._make_assess_llm,
    cli._make_verify_llm,
    cli._make_recall_llm,
    cli._make_support_check_llm,
]


@pytest.mark.parametrize("seam", LOCAL_SEAMS, ids=lambda f: f.__name__)
def test_every_local_cli_seam_passes_its_run_budget_to_the_guard(
    engine: Engine, tmp_path: Path, seam: Callable[..., object]
) -> None:
    s = local_settings(
        tmp_path / "ledger.jsonl", 1.0, 1.0, cloud_cumulative_cap_usd=5.0, llm_budget_usd=5.0
    )
    seam(s, engine)
    with pytest.raises(CloudSpendRefused, match="6.0000 USD exceeds cap"):
        seam(dataclasses.replace(s, llm_budget_usd=6.0), engine)
