"""Tests for the cumulative cloud-spend ledger and cap guard (CS-01); fake transport, no network."""

from __future__ import annotations

import dataclasses
import json
import os
import signal
import subprocess
import sys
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


def totals(path: Path) -> tuple[int, float]:
    """Summed ``calls`` and ``cost_usd`` of every ``run`` line: each call must be in exactly one."""
    runs = [entry for entry in lines(path) if entry["kind"] == "run"]
    return sum(int(str(e["calls"])) for e in runs), sum(float(str(e["cost_usd"])) for e in runs)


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


def test_allowed_run_appends_one_line_per_paid_call(engine: Engine, tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    llm = build_llm(
        settings(ledger), "cloud", db=engine, transport=FakeTransport(1_000_000, 500_000)
    )
    llm.complete(PROMPT, purpose="screen", run_id=7)
    llm.complete(PROMPT, purpose="screen", run_id=7)
    _flush_cloud_spend()
    _flush_cloud_spend()  # idempotent: nothing pending
    entries = lines(ledger)
    assert len(entries) == 2
    for entry in entries:
        assert entry["kind"] == "run"
        assert entry["calls"] == 1
        assert entry["cost_usd"] == pytest.approx(1.5)
        assert (entry["run_id"], entry["run_ids"]) == (7, [7])
        assert entry["model"] == "cloud-model"
        assert entry["db"] == "sqlite://"
        assert str(entry["ts"]).endswith("+00:00")
    assert totals(ledger) == (2, pytest.approx(3.0))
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
def test_paid_local_route_is_in_the_ledger(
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
    assert {(e["run_id"], e["model"]) for e in lines(ledger)} == {(7, "small-model")}
    assert totals(ledger) == (2, pytest.approx(4.0))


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
    assert totals(ledger) == (2, pytest.approx(2.0))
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


# --- SPEND-734: a paid call is in the ledger as soon as its answer has arrived ----------------

CHILD = """
import json, sys
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool
from adapters.llm import HttpResponse, build_llm
from core.config import Settings
from core.runs import create_all

ledger, calls, then = sys.argv[1], int(sys.argv[2]), sys.argv[3]
engine = create_engine(
    "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
)
create_all(engine)
reply = {
    "content": [{"type": "text", "text": "ok"}],
    "stop_reason": "end_turn",
    "usage": {"input_tokens": 1000000, "output_tokens": 500000},
}
llm = build_llm(
    Settings(
        cloud_api_key="test-key",
        cloud_cost_per_mtok_in=1.0,
        cloud_cost_per_mtok_out=1.0,
        cloud_spend_ledger=ledger,
    ),
    "cloud",
    db=engine,
    transport=lambda url, **kw: HttpResponse(200, json.dumps(reply).encode()),
)
for _ in range(calls):
    llm.complete("neutral widget page", purpose="screen", run_id=7)
print("answered", flush=True)
if then == "wait":
    sys.stdin.read()
"""


def _child(ledger: Path, calls: int, then: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-c", CHILD, str(ledger), str(calls), then],
        cwd=Path(__file__).resolve().parents[1],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )


@pytest.mark.parametrize("sig", [signal.SIGKILL, signal.SIGTERM], ids=["kill", "term"])
def test_killed_process_leaves_its_paid_call_in_the_ledger(
    tmp_path: Path, sig: signal.Signals
) -> None:
    ledger = tmp_path / "ledger.jsonl"
    with _child(ledger, 1, "wait") as child:
        try:
            assert child.stdout is not None
            assert child.stdout.readline() == "answered\n"  # the child now waits on stdin
            child.send_signal(sig)
            assert child.wait(timeout=30) == -sig
        finally:
            child.kill()
    assert ledger.exists(), "the paid call of the killed process is not in the ledger"
    assert totals(ledger) == (1, pytest.approx(1.5))


@pytest.mark.parametrize("calls", [0, 2])
def test_process_that_ends_by_itself_counts_each_call_once(tmp_path: Path, calls: int) -> None:
    """Line plus exit hook: no call twice; without a paid call still one line of 0 at exit."""
    ledger = tmp_path / "ledger.jsonl"
    with _child(ledger, calls, "exit") as child:
        child.communicate(timeout=60)
    assert child.returncode == 0
    assert totals(ledger) == (calls, pytest.approx(1.5 * calls))
    assert len(lines(ledger)) == max(calls, 1)
    assert {e["model"] for e in lines(ledger)} == {"cloud-model"}


def test_raised_paid_call_is_in_the_ledger_at_once(engine: Engine, tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    llm = build_llm(
        local_settings(ledger, 1.0, 0.0),
        "local",
        db=engine,
        transport=LocalTransport(1_000_000, 0, "not json"),
    )
    with pytest.raises(LlmError):
        llm.complete(PROMPT, purpose="verify", run_id=3, json_schema={"type": "object"})
    assert totals(ledger) == (1, pytest.approx(1.0))


def test_calls_of_cost_0_wait_for_one_line_at_exit(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    recorder = llm_mod._CloudSpendRecorder()
    first = recorder.open(str(ledger), "model-a", "db")
    recorder.open(str(ledger), "model-b", "db")
    first(0.0, 1)
    first(0.0, 2)
    assert not ledger.exists()
    recorder.flush()
    recorder.flush()
    [entry] = lines(ledger)
    assert (entry["calls"], entry["cost_usd"], entry["run_id"]) == (2, 0.0, None)
    assert (entry["run_ids"], entry["model"]) == ([1, 2], "model-a,model-b")


def test_line_names_the_model_that_was_called_and_covers_calls_since_the_last(
    tmp_path: Path,
) -> None:
    ledger = tmp_path / "ledger.jsonl"
    recorder = llm_mod._CloudSpendRecorder()
    first = recorder.open(str(ledger), "model-a", "db")
    second = recorder.open(str(ledger), "model-b", "db")
    first(1.0, 1)
    first(0.0, 1)
    second(2.0, 2)
    recorder.open(str(ledger), "model-c", "db")  # opened, never called: no line of its own
    recorder.flush()
    assert [(e["model"], e["run_ids"], e["calls"], e["cost_usd"]) for e in lines(ledger)] == [
        ("model-a", [1], 1, 1.0),
        ("model-a,model-b", [1, 2], 2, 2.0),
    ]


def test_threads_count_each_call_once(tmp_path: Path) -> None:
    """Appends, the guard's total and a concurrent flush: the total never falls or overshoots."""
    ledger = tmp_path / "ledger.jsonl"
    recorder = llm_mod._CloudSpendRecorder()
    on_cost = recorder.open(str(ledger), "model-a", "db")
    done = threading.Event()
    seen: list[float] = []

    def pay() -> None:
        for _ in range(25):
            on_cost(1.0, 1)

    def watch() -> None:
        last = False
        while not last:
            last = done.is_set()  # one more look after the last payment
            seen.append(recorder.total(str(ledger)))
            recorder.flush()

    payers = [threading.Thread(target=pay) for _ in range(8)]
    watcher = threading.Thread(target=watch)
    for t in [watcher, *payers]:
        t.start()
    for t in payers:
        t.join()
    done.set()
    watcher.join()
    recorder.flush()
    assert totals(ledger) == (200, 200.0)
    assert seen == sorted(seen) and seen[-1:] == [200.0]
    assert recorder.in_process_cost(str(ledger)) == 0.0


def test_failed_append_keeps_the_answer_and_the_spend(engine: Engine, tmp_path: Path) -> None:
    ledger = tmp_path / "late" / "ledger.jsonl"  # its directory is missing: every append fails
    s = settings(ledger, cloud_cumulative_cap_usd=5.0)
    llm = build_llm(s, "cloud", db=engine, transport=FakeTransport(1_000_000, 0))
    assert llm.complete(PROMPT, purpose="screen", run_id=7).text == "ok"
    assert llm.complete(PROMPT, purpose="screen", run_id=7).text == "ok"
    with pytest.raises(CloudSpendRefused, match="spend 2.0000 USD"):  # the guard still sees it
        build_llm(s, "cloud", db=engine, transport=FakeTransport(1, 1), budget_usd=4.0)
    with pytest.raises(OSError):
        _flush_cloud_spend()
    ledger.parent.mkdir()
    llm.complete(PROMPT, purpose="screen", run_id=7)  # the next call writes all three
    assert [e["calls"] for e in lines(ledger)] == [3]
    _flush_cloud_spend()
    assert totals(ledger) == (3, pytest.approx(3.0))


def test_failed_append_is_tried_again_at_exit_with_the_same_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger = tmp_path / "late" / "ledger.jsonl"
    recorder = llm_mod._CloudSpendRecorder()
    recorder.open(str(ledger), "model-a", "db")(1.0, 1)
    assert capsys.readouterr().err == ""
    recorder._flush_at_exit()
    message = "error: cloud spend ledger append failed: No such file or directory\n"
    assert capsys.readouterr().err == message
    ledger.parent.mkdir()
    recorder._flush_at_exit()
    assert capsys.readouterr().err == ""
    assert totals(ledger) == (1, 1.0)


def test_failure_on_one_ledger_does_not_touch_another(tmp_path: Path) -> None:
    bad, good = tmp_path / "late" / "ledger.jsonl", tmp_path / "ledger.jsonl"
    recorder = llm_mod._CloudSpendRecorder()
    recorder.open(str(bad), "model-a", "db")(1.0, 1)
    on_good = recorder.open(str(good), "model-b", "db")
    on_good(2.0, 2)
    on_good(0.0, 2)  # pending until the flush, behind the failing ledger
    for _ in range(2):
        with pytest.raises(OSError):
            recorder.flush()
    assert totals(good) == (2, 2.0)
    assert len(lines(good)) == 2
    bad.parent.mkdir()
    recorder.flush()
    assert totals(bad) == (1, 1.0)
    assert totals(good) == (2, 2.0)


def test_failed_fsync_does_not_repeat_a_written_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger = tmp_path / "ledger.jsonl"
    recorder = llm_mod._CloudSpendRecorder()
    on_cost = recorder.open(str(ledger), "model-a", "db")

    def broken(fd: int) -> None:
        raise OSError(5, "Input/output error")

    with monkeypatch.context() as mp:
        mp.setattr(os, "fsync", broken)
        on_cost(1.0, 1)
    recorder.flush()
    on_cost(2.0, 1)
    assert totals(ledger) == (2, 3.0)
