"""FAM-697 / FAM-746 / FAM-748: ``capability-taxonomy`` and ``dossier-extract`` refuse Anthropic."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from app import cli
from core import model_routing as mr
from tests.test_capability_map import TAX, FakeLLM, _write_items
from tests.test_dossier_extract import _cli_setup, _runs
from tests.test_support_check import EXAMPLE_SCOPE
from tests.test_understand import engine  # noqa: F401

PATHS = ["normal", "extend", "families"]
DOSSIER_FLAGS: list[list[str]] = [[], ["--dry-run"], ["--resume"]]
BASE = {"services": {"Testing": []}, "sectors": {}, "prompt_version": "v1", "model": "model-a"}
ANTHROPIC_VALUES = [
    "claude-x-1",
    "gateway/claude-x-1",
    "gateway/Claude-X-1",
    "deepseek/claude-x-1",
    "gateway/alias1",  # family override "anthropic"
    "gateway/alias2",  # family override "Claude"
    "anthropic/alias3",  # provider wins over the override "other"
    "claude/alias3",
    "gateway/anthropic/alias3",  # vendor prefix kept in the model name
    "anthropic.claude-x",
    "gateway/anthropic.claude-x",
    "gateway/us.anthropic.claude-3-5-sonnet-20241022-v2:0",
    "bedrock/anthropic.claude-3-5",
    "deepseek/us.anthropic.claude-x",
    "gateway/anthropic.alias3",  # dotted vendor wins over the override "other"
    "gateway/claude.v2",
]
OTHER_VALUES = [
    "deepseek/deepseek-v4-flash",
    "gateway/alias3",
    "gateway/vendor/alias3",
    "gateway/vendor.other-1",
    "gateway/myclaude-1",
    "gateway/anthropicx.model-1",
    "gateway/qwen2.5-72b",
]


def _run(monkeypatch, tmp_path: Path, db, path: str, value: str):  # noqa: ANN001, ANN202
    """Run one path with extractor setting ``value``; returns result, models built and --out."""
    _cli_setup(monkeypatch, db)
    monkeypatch.setenv("DM_EXTRACTOR_MODEL", value)
    monkeypatch.setenv("DM_PROVIDERS", "deepseek,kimi,anthropic,claude,bedrock")
    monkeypatch.setenv("DM_ANTHROPIC_BASE_URL", "https://a.test/v1")
    if value.startswith("claude/"):
        monkeypatch.setenv("DM_CLAUDE_BASE_URL", "https://c.test/v1")
    if value.startswith("bedrock/"):
        monkeypatch.setenv("DM_BEDROCK_BASE_URL", "https://b.test/v1")
    monkeypatch.setenv(
        "DM_MODEL_FAMILIES",
        "alias1=anthropic,alias2=Claude,alias3=other,vendor/alias3=other,"
        "anthropic/alias3=other,anthropic.alias3=other",
    )
    out = tmp_path / "tax.json"
    _write_items(tmp_path / "items.jsonl")
    args = ["--items", str(tmp_path / "items.jsonl")]
    reply: dict[str, object] = {"services": [{"label": "X", "item_ids": ["n1"]}], "sectors": []}
    if path == "extend":
        (tmp_path / "base.json").write_text(json.dumps(BASE))
        args += ["--extend", str(tmp_path / "base.json")]
        reply = {"services": [{"label": "s1", "item_ids": ["n1"]}], "sectors": []}
    elif path == "families":
        out.write_text(json.dumps(TAX))
        args = ["--families"]
        reply = {"families": [{"label": "Lab", "ids": ["s1", "s2", "c1"]}]}
    built: list[str] = []

    def make(s: object, db: object, named, **kw: object) -> FakeLLM:  # noqa: ANN001
        built.append(named.model)
        return FakeLLM(named.model, [reply])

    monkeypatch.setattr(cli, "_make_dossier_llm", make)
    res = CliRunner().invoke(
        cli.app,
        ["capability-taxonomy", "--scope", str(EXAMPLE_SCOPE), "--out", str(out), *args],
    )
    return res, built, out


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("value", ANTHROPIC_VALUES)
def test_anthropic_extractor_is_refused(
    monkeypatch, tmp_path: Path, engine, path: str, value: str  # noqa: F811
) -> None:  # fmt: skip
    res, built, out = _run(monkeypatch, tmp_path, engine, path, value)
    assert res.exit_code == 2, res.output
    assert "needs a non-Anthropic extractor model" in res.stderr
    assert built == [] and "estimate:" not in res.output and _runs(engine) == 0
    assert json.loads(out.read_text()) == TAX if path == "families" else not out.exists()


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("value", OTHER_VALUES)
def test_other_extractor_still_runs(
    monkeypatch, tmp_path: Path, engine, path: str, value: str  # noqa: F811
) -> None:  # fmt: skip
    res, built, out = _run(monkeypatch, tmp_path, engine, path, value)
    assert res.exit_code == 0, res.output
    assert built == [value.partition("/")[2]] and _runs(engine) == 1 and out.exists()


def _run_dossier(monkeypatch, tmp_path: Path, db, flag: list[str], value: str):  # noqa: ANN001, ANN202
    """Run ``dossier-extract`` with extractor ``value``; returns result, models built and --out."""
    _cli_setup(monkeypatch, db)
    monkeypatch.setenv("DM_EXTRACTOR_MODEL", value)
    monkeypatch.setenv("DM_PROVIDERS", "deepseek,kimi,anthropic,claude,bedrock")
    monkeypatch.setenv("DM_ANTHROPIC_BASE_URL", "https://a.test/v1")
    if value.startswith("claude/"):
        monkeypatch.setenv("DM_CLAUDE_BASE_URL", "https://c.test/v1")
    if value.startswith("bedrock/"):
        monkeypatch.setenv("DM_BEDROCK_BASE_URL", "https://b.test/v1")
    monkeypatch.setenv(
        "DM_MODEL_FAMILIES",
        "alias1=anthropic,alias2=Claude,alias3=other,vendor/alias3=other,"
        "anthropic/alias3=other,anthropic.alias3=other",
    )
    prefix, sep, rest = value.partition("/")
    model_name = (
        rest
        if sep and prefix in ("deepseek", "kimi", "anthropic", "claude", "bedrock", "gateway")
        else value
    )
    monkeypatch.setenv(
        "DM_MODEL_RATES", f"kimi-k2=0.6/2.5,deepseek-v4-flash=0.3/1.2,{model_name}=1/1"
    )
    bundles = tmp_path / "bundles"
    (bundles / "1").mkdir(parents=True)
    row = {
        "url": "https://a.example/1",
        "retrieved_utc": "t",
        "sha256": "s",
        "text": "Entity offers testing.",
    }
    (bundles / "1" / "pages.jsonl").write_text(json.dumps(row) + "\n")
    out = tmp_path / "out"
    built: list[str] = []

    def make(s: object, db: object, named, **kw: object) -> FakeLLM:  # noqa: ANN001
        built.append(named.model)
        if named.role == mr.EXTRACTOR:
            reply: dict[str, object] = {
                "business_model": [],
                "service": [{"text": "Testing", "quote": "Entity offers testing.", "page": 1}],
            }
        else:
            reply = {"verdicts": [{"id": 1, "verdict": "accept", "reason": "ok"}]}
        return FakeLLM(named.model, [reply])

    monkeypatch.setattr(cli, "_make_dossier_llm", make)
    res = CliRunner().invoke(
        cli.app,
        [
            "dossier-extract",
            "--scope",
            str(EXAMPLE_SCOPE),
            "--bundles",
            str(bundles),
            "--out",
            str(out),
            *flag,
        ],
    )
    return res, built, out


@pytest.mark.parametrize("flag", DOSSIER_FLAGS, ids=["run", "dry", "resume"])
@pytest.mark.parametrize("value", ANTHROPIC_VALUES)
def test_dossier_extract_anthropic_extractor_is_refused(
    monkeypatch, tmp_path: Path, engine, flag: list[str], value: str  # noqa: F811
) -> None:  # fmt: skip
    res, built, out = _run_dossier(monkeypatch, tmp_path, engine, flag, value)
    assert res.exit_code == 2, res.output
    assert "error: dossier-extract needs a non-Anthropic extractor model" in res.stderr
    assert built == [] and "estimate:" not in res.output and _runs(engine) == 0
    assert not out.exists()


@pytest.mark.parametrize("value", [*OTHER_VALUES, "llama-x-1"])
def test_dossier_extract_other_extractor_still_runs(
    monkeypatch, tmp_path: Path, engine, value: str  # noqa: F811
) -> None:  # fmt: skip
    res, built, out = _run_dossier(monkeypatch, tmp_path, engine, [], value)
    assert res.exit_code == 0, res.output
    expected = value.partition("/")[2] if "/" in value else value
    assert expected in built and _runs(engine) == 1 and out.exists()


@pytest.mark.parametrize(
    ("model", "family", "expected"),
    [
        ("anthropic.claude-x", "anthropic.claude", True),
        ("us.anthropic.claude-3-5-sonnet-20241022-v2:0", "us.anthropic.claude", True),
        ("us.anthropic.claude-x", "other", True),
        ("anthropic.alias3", "other", True),
        ("claude.v2", "claude.v2", True),
        ("us.claude-3-5:0", "us.claude", True),
        ("US.Anthropic.Claude-3-5", "other", True),
        ("us.anthropic/alias3", "other", True),
        ("vendor.claude:latest", "other", True),
        ("deepseek-v4-flash", "deepseek", False),
        ("vendor.other-1", "vendor.other", False),
        ("myclaude-1", "myclaude", False),
        ("anthropicx.model-1", "anthropicx.model", False),
        ("qwen2.5-72b", "qwen2.5", False),
    ],
)
def test_is_anthropic_dotted_names(model: str, family: str, expected: bool) -> None:
    named = mr.NamedModel(
        role=mr.EXTRACTOR,
        setting="DM_EXTRACTOR_MODEL",
        provider="gateway",
        model=model,
        family=family,
        base_url="https://gw.test/v1",
    )
    assert mr.is_anthropic(named) is expected
