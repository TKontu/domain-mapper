"""CV-10-DT: optional sampling temperature in both adapters, build_llm and ``assess``."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
from typer.testing import CliRunner

from adapters.llm import AnthropicLLM, OpenAICompatibleLLM, build_llm
from app import cli
from core.config import Settings

EXAMPLE_SCOPE = str(Path(__file__).resolve().parent.parent / "scopes" / "_example")


def _openai(**kwargs: Any) -> OpenAICompatibleLLM:
    return OpenAICompatibleLLM("http://gw/v1", "m", db="sqlite://", **kwargs)


def _anthropic(**kwargs: Any) -> AnthropicLLM:
    return AnthropicLLM("https://a.test", "m", api_key="fake-key", db="sqlite://", **kwargs)


@pytest.mark.parametrize("schema", [None, {"type": "object"}], ids=["text", "schema"])
def test_openai_payload_temperature_only_when_set(schema: Any) -> None:
    assert "temperature" not in _openai()._payload("p", schema)
    assert _openai(temperature=None)._payload("p", schema) == _openai()._payload("p", schema)
    assert _openai(temperature=0.0)._payload("p", schema)["temperature"] == 0.0
    assert _openai(temperature=0.7)._payload("p", schema)["temperature"] == 0.7


@pytest.mark.parametrize("schema", [None, {"type": "object"}], ids=["text", "schema"])
def test_anthropic_never_sends_temperature(schema: Any) -> None:
    """r322: the cloud model rejects sampling parameters (HTTP 400); the adapter has no knob."""
    assert "temperature" not in _anthropic()._payload("p", schema)
    with pytest.raises(TypeError):
        _anthropic(temperature=0.0)


@pytest.mark.parametrize("bad", [-0.1, 1.5, float("nan")])
def test_adapter_rejects_out_of_range_temperature(bad: float) -> None:
    with pytest.raises(ValueError, match="temperature"):
        _openai(temperature=bad)


@pytest.mark.parametrize("temperature", [None, 0.0])
def test_build_llm_local_passes_temperature(temperature: float | None) -> None:
    llm = build_llm(Settings(), "local", db="sqlite://", temperature=temperature)
    payload = llm._payload("p", None)  # type: ignore[attr-defined]
    if temperature is None:
        assert "temperature" not in payload
    else:
        assert payload["temperature"] == temperature


@pytest.mark.parametrize("backend", ["cloud", "anthropic", "claude"])
def test_build_llm_cloud_rejects_temperature(backend: str) -> None:
    settings = Settings(cloud_api_key="fake-key", cloud_spend_ledger=os.devnull)
    with pytest.raises(ValueError, match="local-only"):
        build_llm(settings, backend, db="sqlite://", temperature=0.0)
    payload = build_llm(settings, backend, db="sqlite://")._payload("p", None)  # type: ignore[attr-defined]
    assert "temperature" not in payload


def test_assess_cloud_temperature_exits_2_before_llm() -> None:
    with (
        mock.patch.object(cli, "_make_assess_llm") as a,
        mock.patch.object(cli, "_make_verify_llm") as v,
        mock.patch.object(cli, "_open_engine") as eng,
    ):
        result = CliRunner().invoke(
            cli.app,
            [
                "assess",
                "--scope",
                EXAMPLE_SCOPE,
                "--entity",
                "1",
                "--criterion",
                "x",
                "--cloud",
                "--temperature",
                "0",
            ],
        )
    assert result.exit_code == 2
    assert "--temperature is local-only" in result.output
    a.assert_not_called()
    v.assert_not_called()
    eng.assert_not_called()


@pytest.mark.parametrize(
    "seam", [cli._make_assess_llm, cli._make_verify_llm], ids=lambda f: f.__name__
)
def test_assess_seams_pass_temperature_locally(seam: Any) -> None:
    settings = Settings(verifier_model="fake-verifier")
    with mock.patch.object(cli, "build_llm") as spy:
        seam(settings, "sqlite://", temperature=0.0)
    assert spy.call_args.kwargs["temperature"] == 0.0
    with mock.patch.object(cli, "build_llm") as spy:
        seam(settings, "sqlite://")
    assert spy.call_args.kwargs.get("temperature") is None


@pytest.mark.parametrize("bad", ["-0.1", "1.01"])
def test_assess_rejects_out_of_range_temperature(bad: str) -> None:
    result = CliRunner().invoke(
        cli.app, ["assess", "--scope", EXAMPLE_SCOPE, "--temperature", bad, "--dry-run"]
    )
    assert result.exit_code == 2
    assert "temperature" in result.output.lower()
