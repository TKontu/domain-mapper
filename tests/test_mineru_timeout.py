"""LR-04: the MinerU client timeout is a setting (``MINERU_TIMEOUT_S``) and the start script exists."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from app import cli

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "mineru_serve.sh"


def test_default_timeout_is_600(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MINERU_TIMEOUT_S", raising=False)
    assert cli._mineru_timeout_s() == 600.0


def test_env_override_honoured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINERU_TIMEOUT_S", "1800")
    assert cli._mineru_timeout_s() == 1800.0


def test_parser_uses_configured_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, float] = {}

    def fake_transport(*, max_bytes: int, timeout_s: float) -> object:
        seen["timeout_s"] = timeout_s
        return object()

    monkeypatch.setenv("MINERU_TIMEOUT_S", "42.5")
    monkeypatch.setenv("MINERU_URL", "http://127.0.0.1:1")
    monkeypatch.setattr(cli, "make_post_transport", fake_transport)
    cli._make_document_parser()
    assert seen["timeout_s"] == 42.5


@pytest.mark.parametrize("value", ["", "abc", "0", "-5", "nan", "inf"])
def test_invalid_value_refused(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("MINERU_TIMEOUT_S", value)
    monkeypatch.setenv("MINERU_URL", "http://secret-host.invalid:9")
    with pytest.raises(ValueError) as info:
        cli._mineru_timeout_s()
    message = str(info.value)
    assert "MINERU_TIMEOUT_S" in message
    assert "secret-host" not in message


def test_invalid_value_refused_by_parser_factory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MINERU_TIMEOUT_S", "soon")
    monkeypatch.setenv("MINERU_URL", "http://secret-host.invalid:9")
    with pytest.raises(ValueError, match="MINERU_TIMEOUT_S"):
        cli._make_document_parser()


def test_serve_script_exists_executable_and_parses() -> None:
    assert _SCRIPT.is_file()
    assert os.access(_SCRIPT, os.X_OK)
    subprocess.run(["bash", "-n", str(_SCRIPT)], check=True)
    text = _SCRIPT.read_text()
    assert "mineru[core]==3.4.5" in text
    assert "127.0.0.1" in text
