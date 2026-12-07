"""LL-05: a read timeout names the model and the limit, never the URL or key."""

from __future__ import annotations

import socket
import urllib.error
from typing import Any
from unittest import mock

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from adapters.llm import LlmError, LlmTimeout, OpenAICompatibleLLM, urllib_transport
from core.runs import create_all

URL = "http://gw.invalid/v1"


@pytest.mark.parametrize(
    "exc", [TimeoutError("timed out"), socket.timeout(), urllib.error.URLError(TimeoutError())]
)
def test_transport_maps_timeouts_to_llm_timeout(exc: BaseException) -> None:
    with mock.patch("urllib.request.urlopen", side_effect=exc):
        with pytest.raises(LlmTimeout, match=r"timed out after 7.5 s"):
            urllib_transport(URL, headers={}, body=b"{}", timeout=7.5)


def test_other_transport_errors_stay_generic() -> None:
    with mock.patch("urllib.request.urlopen", side_effect=ConnectionRefusedError()):
        with pytest.raises(LlmError) as caught:
            urllib_transport(URL, headers={}, body=b"{}", timeout=5)
    assert not isinstance(caught.value, LlmTimeout)
    assert "ConnectionRefusedError" in str(caught.value)


def test_complete_timeout_names_model_and_limit_not_secrets() -> None:
    engine = create_engine("sqlite://", poolclass=StaticPool)
    create_all(engine)
    calls: list[str] = []

    def hanging(url: str, *, timeout: float, **_: Any) -> Any:
        calls.append(url)
        raise LlmTimeout(f"timed out after {timeout:g} s")

    llm = OpenAICompatibleLLM(
        URL, "some-model", db=engine, api_key="sk-fake", transport=hanging, timeout=42
    )
    with pytest.raises(LlmTimeout) as caught:
        llm.complete("p", purpose="screen", run_id=None)
    message = str(caught.value)
    assert "some-model" in message and "42 s" in message and "DM_LLM_TIMEOUT_S" in message
    assert "gw.invalid" not in message and "sk-fake" not in message
    assert len(calls) == 1
