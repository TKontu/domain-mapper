"""AD-16: the cloud adapter's strict-tool schema normaliser and every caller schema."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from adapters.llm import _strict_schema
from core.assess import extraction_schema
from core.attribute_extract import attribute_schema
from core.gold_pick import CLEAN_SCHEMA
from core.recall import RECALL_SCHEMA
from core.scope_pack import Attribute, load_scope_pack
from core.screen import screen_schema
from core.verify import VERIFY_SCHEMA

EXAMPLE_SCOPE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
UNSUPPORTED = {
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "minLength",
    "maxLength",
}


def _walk(node: Any) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        found.append(node)
        for value in node.values():
            found.extend(_walk(value))
    elif isinstance(node, list):
        for value in node:
            found.extend(_walk(value))
    return found


def assert_strict(schema: dict[str, Any]) -> None:
    objects = 0
    for node in _walk(schema):
        if node.get("type") == "object" or "properties" in node:
            objects += 1
            assert node.get("additionalProperties") is False
            assert sorted(node.get("required", [])) == sorted(node.get("properties", {}))
        assert not UNSUPPORTED & node.keys()
    assert objects >= 1


def _caller_schemas() -> dict[str, dict[str, Any]]:
    pack = load_scope_pack(EXAMPLE_SCOPE)
    schemas: dict[str, dict[str, Any]] = {
        "assess": extraction_schema(pack.rubric, [1, 2]),
        "screen": screen_schema(pack),
        "recall": RECALL_SCHEMA,
        "verify": VERIFY_SCHEMA,
        "gold_pick": CLEAN_SCHEMA,
    }
    for kind in ("int", "float", "enum", "bool", "date"):
        values = ["a", "b"] if kind == "enum" else []
        attr = Attribute(id=f"x_{kind}", label="X", type=kind, values=values)  # type: ignore[arg-type]
        schemas[f"attribute_{kind}"] = attribute_schema(attr, [1, 2])
    return schemas


@pytest.mark.parametrize("name", sorted(_caller_schemas()))
def test_every_caller_schema_normalises_to_strict(name: str) -> None:
    schema = _caller_schemas()[name]
    before = copy.deepcopy(schema)
    assert_strict(_strict_schema(schema))
    assert schema == before


def test_optional_properties_become_required_and_nullable() -> None:
    schema = {
        "type": "object",
        "properties": {
            "a": {"type": "string"},
            "b": {"type": "integer", "minimum": 0},
            "c": {"type": "string", "enum": ["x"]},
            "d": {"anyOf": [{"type": "string"}]},
            "e": {"type": ["number", "null"]},
            "n": {"type": "object", "properties": {"k": {"type": "string"}}},
        },
        "required": ["a"],
    }
    out = _strict_schema(schema)
    assert_strict(out)
    props = out["properties"]
    assert props["a"] == {"type": "string"}
    assert props["b"] == {"type": ["integer", "null"]}
    assert props["c"] == {"type": ["string", "null"], "enum": ["x", None]}
    assert props["d"] == {"anyOf": [{"type": "string"}, {"type": "null"}]}
    assert props["e"] == {"type": ["number", "null"]}
    assert props["n"]["type"] == ["object", "null"]
