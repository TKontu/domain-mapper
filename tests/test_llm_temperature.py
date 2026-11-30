"""CV-10-DT: optional sampling temperature in both adapters, build_llm and ``assess``."""

from __future__ import annotations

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


@pytest.mark.parametrize("factory", [_openai, _anthropic], ids=["openai", "anthropic"])
@pytest.mark.parametrize("schema", [None, {"type": "object"}], ids=["text", "schema"])
def test_payload_temperature_only_when_set(factory: Any, schema: Any) -> None:
    assert "temperature" not in factory()._payload("p", schema)
    assert factory(temperature=None)._payload("p", schema) == factory()._payload("p", schema)
    assert factory(temperature=0.0)._payload("p", schema)["temperature"] == 0.0
    assert factory(temperature=0.7)._payload("p", schema)["temperature"] == 0.7


@pytest.mark.parametrize("factory", [_openai, _anthropic], ids=["openai", "anthropic"])
@pytest.mark.parametrize("bad", [-0.1, 1.5, float("nan")])
def test_adapter_rejects_out_of_range_temperature(factory: Any, bad: float) -> None:
    with pytest.raises(ValueError, match="temperature"):
        factory(temperature=bad)


@pytest.mark.parametrize("backend", ["local", "cloud"])
@pytest.mark.parametrize("temperature", [None, 0.0])
def test_build_llm_passes_temperature(backend: str, temperature: float | None) -> None:
    settings = Settings(cloud_api_key="fake-key")
    llm = build_llm(settings, backend, db="sqlite://", temperature=temperature)
    payload = llm._payload("p", None)  # type: ignore[attr-defined]
    if temperature is None:
        assert "temperature" not in payload
    else:
        assert payload["temperature"] == temperature


@pytest.mark.parametrize("cloud", [False, True], ids=["local", "cloud"])
@pytest.mark.parametrize(
    "seam", [cli._make_assess_llm, cli._make_verify_llm], ids=lambda f: f.__name__
)
def test_assess_seams_pass_temperature(seam: Any, cloud: bool) -> None:
    settings = Settings(verifier_model="fake-verifier")
    with mock.patch.object(cli, "build_llm") as spy:
        seam(settings, "sqlite://", cloud=cloud, temperature=0.0)
    assert spy.call_args.kwargs["temperature"] == 0.0
    with mock.patch.object(cli, "build_llm") as spy:
        seam(settings, "sqlite://", cloud=cloud)
    assert spy.call_args.kwargs.get("temperature") is None


@pytest.mark.parametrize("bad", ["-0.1", "1.01"])
def test_assess_rejects_out_of_range_temperature(bad: str) -> None:
    result = CliRunner().invoke(
        cli.app, ["assess", "--scope", EXAMPLE_SCOPE, "--temperature", bad, "--dry-run"]
    )
    assert result.exit_code == 2
    assert "temperature" in result.output.lower()
