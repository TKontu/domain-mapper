"""Offline test for scripts/llm_smoke.py: fake transport, fake key never leaks."""

from __future__ import annotations

import importlib.util
import json
import threading
import time
from collections.abc import Mapping
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from adapters.llm import CloudSpendRefused, HttpResponse
from core.runs import Run, create_all

ROOT = Path(__file__).resolve().parents[1]
FAKE_KEY = "sk-fake-smoke-key-7f3a9c"
FAKE_URL = "http://gateway.invalid:9999/v1"


def _load():
    spec = importlib.util.spec_from_file_location("llm_smoke", ROOT / "scripts" / "llm_smoke.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    for name in ("DM_LLM_GATEWAY_URL", "DM_LLM_GATEWAY_API_KEY", "DM_LOCAL_MODEL"):
        monkeypatch.delenv(name, raising=False)
    path = tmp_path / "smoke.env"
    path.write_text(
        f"DM_LLM_GATEWAY_URL={FAKE_URL}\nDM_LLM_GATEWAY_API_KEY={FAKE_KEY}\n"
        "DM_LOCAL_MODEL=fake-model\n",
        encoding="utf-8",
    )
    return path


def _ok(url: str, *, headers: Mapping[str, str], body: bytes, timeout: float) -> HttpResponse:
    assert headers.get("Authorization") == f"Bearer {FAKE_KEY}"
    assert timeout == 600.0
    payload = {
        "choices": [{"message": {"content": "ok"}}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 1},
    }
    return HttpResponse(status=200, body=json.dumps(payload).encode())


def _fail(url: str, *, headers: Mapping[str, str], body: bytes, timeout: float) -> HttpResponse:
    return HttpResponse(status=400)


def _check_no_leak(capsys, out: Path) -> str:
    captured = capsys.readouterr()
    blob = captured.out + captured.err + out.read_text(encoding="utf-8")
    assert FAKE_KEY not in blob
    assert "gateway.invalid" not in blob
    return captured.out


def test_smoke_ok_hides_secrets(env_file, tmp_path, capsys):
    out = tmp_path / "r.json"
    rc = _load().main(
        ["--env-file", str(env_file), "--db", str(tmp_path / "d.sqlite"), "--out", str(out)],
        transport=_ok,
    )
    assert rc == 0
    _check_no_leak(capsys, out)
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["status"] == "ok" and result["model"] == "fake-model"
    assert (result["tokens_in"], result["tokens_out"]) == (7, 1)
    assert set(result) == {
        "model",
        "latency_s",
        "status",
        "error_class",
        "tokens_in",
        "tokens_out",
        "max_tokens",
        "prompt",
    }
    assert result["max_tokens"] is None and result["prompt"] == "short"


def test_smoke_error_records_class(env_file, tmp_path, capsys):
    out = tmp_path / "r.json"
    rc = _load().main(["--env-file", str(env_file), "--out", str(out)], transport=_fail)
    assert rc == 1
    _check_no_leak(capsys, out)
    result = json.loads(out.read_text(encoding="utf-8"))
    assert result["status"] == "error" and result["error_class"] == "LlmError"


@pytest.mark.parametrize(
    "flags", [["--parallel", "0"], ["--parallel", "9"], ["--rounds", "0"], ["--rounds", "6"]]
)
def test_parallel_rounds_bounds_exit_2(env_file, flags):
    with pytest.raises(SystemExit) as exc:
        _load().main(["--env-file", str(env_file), *flags], transport=_ok)
    assert exc.value.code == 2


class _Slow:
    def __init__(self, delay: float, fail_on: int | None = None) -> None:
        self.delay = delay
        self.fail_on = fail_on
        self.lock = threading.Lock()
        self.active = 0
        self.peak = 0
        self.count = 0

    def __call__(
        self, url: str, *, headers: Mapping[str, str], body: bytes, timeout: float
    ) -> HttpResponse:
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.count += 1
            n = self.count
        try:
            time.sleep(self.delay)
        finally:
            with self.lock:
                self.active -= 1
        if n == self.fail_on:
            return HttpResponse(status=400)
        return _ok(url, headers=headers, body=body, timeout=timeout)


def test_parallel_runs_concurrently(env_file, tmp_path, capsys):
    out = tmp_path / "r.json"
    fake = _Slow(0.3)
    rc = _load().main(
        ["--env-file", str(env_file), "--out", str(out), "--parallel", "3", "--rounds", "2"],
        transport=fake,
    )
    assert rc == 0
    _check_no_leak(capsys, out)
    assert fake.peak == 3
    summary = json.loads(out.read_text(encoding="utf-8"))
    assert summary["parallel"] == 3 and summary["rounds"] == 2 and summary["status"] == "ok"
    assert len(summary["round_results"]) == 2
    for rnd in summary["round_results"]:
        assert len(rnd["calls"]) == 3
        lats = [c["latency_s"] for c in rnd["calls"]]
        assert rnd["wall_s"] < sum(lats)
        assert rnd["max_latency_s"] == max(lats) and rnd["min_latency_s"] == min(lats)
        for call in rnd["calls"]:
            assert set(call) >= {"latency_s", "status", "error_class", "tokens_in", "tokens_out"}


def test_parallel_one_failure_exit_1(env_file, tmp_path, capsys):
    out = tmp_path / "r.json"
    rc = _load().main(
        ["--env-file", str(env_file), "--out", str(out), "--parallel", "3"],
        transport=_Slow(0.05, fail_on=2),
    )
    assert rc == 1
    _check_no_leak(capsys, out)
    calls = json.loads(out.read_text(encoding="utf-8"))["round_results"][0]["calls"]
    assert sorted(c["status"] for c in calls) == ["error", "ok", "ok"]
    assert [c["error_class"] for c in calls if c["status"] == "error"] == ["LlmError"]


class _Recorder:
    def __init__(self) -> None:
        self.bodies: list[dict] = []
        self.lock = threading.Lock()

    def __call__(
        self, url: str, *, headers: Mapping[str, str], body: bytes, timeout: float
    ) -> HttpResponse:
        with self.lock:
            self.bodies.append(json.loads(body))
        return _ok(url, headers=headers, body=body, timeout=timeout)


def _prompt_text(body: dict) -> str:
    return " ".join(m["content"] for m in body["messages"])


def test_max_tokens_reaches_payload(env_file, tmp_path, capsys):
    out = tmp_path / "r.json"
    rec = _Recorder()
    rc = _load().main(
        ["--env-file", str(env_file), "--out", str(out), "--max-tokens", "512"], transport=rec
    )
    assert rc == 0
    _check_no_leak(capsys, out)
    assert [b["max_tokens"] for b in rec.bodies] == [512]
    assert json.loads(out.read_text(encoding="utf-8"))["max_tokens"] == 512


def test_default_has_no_max_tokens(env_file, tmp_path, capsys):
    rec = _Recorder()
    assert _load().main(["--env-file", str(env_file)], transport=rec) == 0
    assert "max_tokens" not in rec.bodies[0]


@pytest.mark.parametrize("value", ["0", "4097"])
def test_max_tokens_bounds_exit_2(env_file, value):
    with pytest.raises(SystemExit) as exc:
        _load().main(["--env-file", str(env_file), "--max-tokens", value], transport=_ok)
    assert exc.value.code == 2


def test_long_changes_prompt(env_file, tmp_path, capsys):
    mod = _load()
    short, long_ = _Recorder(), _Recorder()
    out = tmp_path / "r.json"
    assert mod.main(["--env-file", str(env_file)], transport=short) == 0
    assert (
        mod.main(["--env-file", str(env_file), "--long", "--out", str(out)], transport=long_) == 0
    )
    _check_no_leak(capsys, out)
    assert _prompt_text(short.bodies[0]) == mod.PROMPT
    assert _prompt_text(long_.bodies[0]) == mod.LONG_PROMPT != mod.PROMPT
    assert "200" in mod.LONG_PROMPT
    assert json.loads(out.read_text(encoding="utf-8"))["prompt"] == "long"


def test_warmup_extra_call_excluded_from_rounds(env_file, tmp_path, capsys):
    out = tmp_path / "r.json"
    fake = _Slow(0.01)
    rc = _load().main(
        [
            "--env-file",
            str(env_file),
            "--out",
            str(out),
            "--parallel",
            "2",
            "--rounds",
            "2",
            "--warmup",
            "--long",
            "--max-tokens",
            "300",
        ],
        transport=fake,
    )
    assert rc == 0
    _check_no_leak(capsys, out)
    assert fake.count == 5
    summary = json.loads(out.read_text(encoding="utf-8"))
    assert isinstance(summary["warmup_latency_s"], float)
    assert summary["max_tokens"] == 300 and summary["prompt"] == "long"
    assert sum(len(r["calls"]) for r in summary["round_results"]) == 4
    for rnd in summary["round_results"]:
        assert rnd["tokens_out_total"] == sum(c["tokens_out"] for c in rnd["calls"]) == 2


def test_warmup_single_call(env_file, tmp_path, capsys):
    out = tmp_path / "r.json"
    fake = _Slow(0.0)
    assert (
        _load().main(["--env-file", str(env_file), "--out", str(out), "--warmup"], transport=fake)
        == 0
    )
    assert fake.count == 2
    result = json.loads(out.read_text(encoding="utf-8"))
    assert "warmup_latency_s" in result and result["tokens_out"] == 1


def _clear_spend_env(monkeypatch) -> None:
    for name in (
        "DM_LOCAL_COST_PER_MTOK_IN",
        "DM_LOCAL_COST_PER_MTOK_OUT",
        "DM_CLOUD_SPEND_LEDGER",
        "DM_CLOUD_TOTAL_BUDGET_USD",
        "DM_CLOUD_RUN_ESTIMATE_USD",
    ):
        monkeypatch.delenv(name, raising=False)


def _run_count(db_path: Path) -> int:
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        with Session(engine) as session:
            return int(session.scalar(select(func.count(Run.id))) or 0)
    finally:
        engine.dispose()


def _init_db(db_path: Path) -> Path:
    engine = create_engine(f"sqlite:///{db_path}")
    try:
        create_all(engine)
    finally:
        engine.dispose()
    return db_path


def test_cloud_spend_refused_single_mode(env_file, tmp_path, monkeypatch, capsys):
    _clear_spend_env(monkeypatch)
    paid_env = tmp_path / "paid.env"
    paid_env.write_text(
        env_file.read_text(encoding="utf-8") + "DM_LOCAL_COST_PER_MTOK_IN=0.5\n",
        encoding="utf-8",
    )
    db_path = _init_db(tmp_path / "single.sqlite")
    out = tmp_path / "single.json"
    rec = _Recorder()
    mod = _load()

    disposed: list[bool] = []
    real_create_engine = mod.create_engine

    def _tracking_engine(*args, **kwargs):
        eng = real_create_engine(*args, **kwargs)
        orig_dispose = eng.dispose

        def _dispose():
            disposed.append(True)
            return orig_dispose()

        eng.dispose = _dispose  # type: ignore[method-assign]
        return eng

    monkeypatch.setattr(mod, "create_engine", _tracking_engine)

    with pytest.raises(CloudSpendRefused):
        mod.run_smoke(str(paid_env), 600.0, str(db_path), transport=rec)
    assert rec.bodies == []
    assert _run_count(db_path) == 0
    assert disposed == [True]

    rc = mod.main(
        ["--env-file", str(paid_env), "--db", str(db_path), "--out", str(out)],
        transport=rec,
    )
    captured = capsys.readouterr()
    assert rc == 2
    assert not out.exists()
    assert rec.bodies == []
    assert _run_count(db_path) == 0
    assert captured.out == ""
    assert "DM_CLOUD_SPEND_LEDGER" in captured.err
    assert FAKE_KEY not in captured.out + captured.err
    assert "gateway.invalid" not in captured.out + captured.err
    assert disposed == [True, True]


def test_cloud_spend_refused_parallel_mode_over_cap(env_file, tmp_path, monkeypatch, capsys):
    _clear_spend_env(monkeypatch)
    ledger = tmp_path / "spend.jsonl"
    ledger.write_text(json.dumps({"kind": "baseline", "cost_usd": 0.8}) + "\n", encoding="utf-8")
    paid_env = tmp_path / "paid_cap.env"
    paid_env.write_text(
        env_file.read_text(encoding="utf-8")
        + "DM_LOCAL_COST_PER_MTOK_IN=0.5\n"
        + f"DM_CLOUD_SPEND_LEDGER={ledger}\n"
        + "DM_CLOUD_TOTAL_BUDGET_USD=1.0\n"
        + "DM_CLOUD_RUN_ESTIMATE_USD=0.5\n",
        encoding="utf-8",
    )
    db_path = _init_db(tmp_path / "parallel.sqlite")
    out = tmp_path / "parallel.json"
    rec = _Recorder()
    mod = _load()

    def _no_pool(*args, **kwargs):
        raise AssertionError("ThreadPoolExecutor must not start on refusal")

    monkeypatch.setattr(mod, "ThreadPoolExecutor", _no_pool)

    with pytest.raises(CloudSpendRefused):
        mod.run_parallel(
            str(paid_env), 600.0, str(db_path), parallel=2, rounds=2, transport=rec, warmup=True
        )
    assert rec.bodies == []
    assert _run_count(db_path) == 0

    rc = mod.main(
        [
            "--env-file",
            str(paid_env),
            "--db",
            str(db_path),
            "--out",
            str(out),
            "--parallel",
            "2",
            "--rounds",
            "2",
            "--warmup",
        ],
        transport=rec,
    )
    captured = capsys.readouterr()
    assert rc == 2
    assert not out.exists()
    assert rec.bodies == []
    assert _run_count(db_path) == 0
    assert captured.out == ""
    assert "exceeds cap" in captured.err
    assert FAKE_KEY not in captured.out + captured.err
    assert "gateway.invalid" not in captured.out + captured.err
