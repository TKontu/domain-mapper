"""AD-16: the local adapter sends each caller schema unchanged; only the cloud one normalises.

Offline: both adapters run against the recording fake transport.
"""

from __future__ import annotations

import copy
import json
from typing import Any

import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from adapters.llm import AnthropicLLM, OpenAICompatibleLLM, _strict_schema
from core.runs import Run, create_all
from tests.test_llm_adapter import (
    FakeTransport,
    anthropic_payload,
    json_response,
    memory_engine,
    openai_payload,
)
from tests.test_llm_strict_schema import UNSUPPORTED, _caller_schemas, _walk, assert_strict

SYNTHETIC: dict[str, Any] = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "minLength": 1, "maxLength": 40},
        "score": {"type": "integer", "minimum": 0, "maximum": 10},
        "ratio": {"type": "number", "exclusiveMinimum": 0, "multipleOf": 0.5},
        "note": {"type": "string"},
        "nested": {"type": "object", "properties": {"k": {"type": "string", "maxLength": 5}}},
    },
    "required": ["name"],
}

SCHEMAS = {"synthetic": SYNTHETIC, **_caller_schemas()}


@pytest.fixture
def engine() -> Engine:
    eng = memory_engine()
    create_all(eng)
    with Session(eng) as session, session.begin():
        session.add(Run(stage="assess"))
    return eng


def _local_body(engine: Engine, schema: dict[str, Any], mode: str) -> dict[str, Any]:
    transport = FakeTransport(json_response(openai_payload("{}")))
    llm = OpenAICompatibleLLM(
        "http://gateway:8000/v1",
        "local-small",
        db=engine,
        transport=transport,
        schema_mode=mode,  # type: ignore[arg-type]
    )
    llm.complete("p", purpose="classify", run_id=1, json_schema=schema)
    body: dict[str, Any] = json.loads(transport.calls[0].body)
    return body


def _cloud_body(engine: Engine, schema: dict[str, Any]) -> dict[str, Any]:
    tool = {"type": "tool_use", "id": "t1", "name": "emit_result", "input": {}}
    transport = FakeTransport(json_response(anthropic_payload([tool])))
    llm = AnthropicLLM(
        "https://api.anthropic.test",
        "cloud-large",
        api_key="sk-ant-test",
        db=engine,
        transport=transport,
    )
    llm.complete("p", purpose="classify", run_id=1, json_schema=schema)
    body: dict[str, Any] = json.loads(transport.calls[0].body)
    return body


@pytest.mark.parametrize("name", sorted(SCHEMAS))
def test_local_payload_keeps_caller_schema_and_cloud_normalises(engine: Engine, name: str) -> None:
    schema = SCHEMAS[name]
    before = copy.deepcopy(schema)

    rf = _local_body(engine, schema, "response_format")
    assert rf["response_format"]["json_schema"]["schema"] == before
    guided = _local_body(engine, schema, "guided_json")
    assert guided["guided_json"] == before
    assert schema == before

    cloud = _cloud_body(engine, schema)["tools"][0]["input_schema"]
    assert schema == before
    assert cloud == _strict_schema(before)
    assert_strict(cloud)


def test_synthetic_schema_differs_between_paths(engine: Engine) -> None:
    local = _local_body(engine, SYNTHETIC, "response_format")
    local_schema = local["response_format"]["json_schema"]["schema"]
    assert local_schema["required"] == ["name"]
    assert "additionalProperties" not in local_schema
    assert any(UNSUPPORTED & node.keys() for node in _walk(local_schema))

    cloud = _cloud_body(engine, SYNTHETIC)["tools"][0]["input_schema"]
    assert sorted(cloud["required"]) == sorted(SYNTHETIC["properties"])
    assert cloud["properties"]["note"]["type"] == ["string", "null"]
    assert not any(UNSUPPORTED & node.keys() for node in _walk(cloud))
