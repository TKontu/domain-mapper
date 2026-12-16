"""NS-01: docs/new-scope.md stays in step with the scope-pack models and the CLI."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from app.cli import app
from core.scope_pack import load_scope_pack, scope_pack_json_schemas

_ROOT = Path(__file__).resolve().parents[1]
_GUIDE = _ROOT / "docs" / "new-scope.md"
_BLOCK = re.compile(r"^```yaml ([\w.]+\.yaml)\n(.*?)^```", re.MULTILINE | re.DOTALL)
_REQUIRED_PACK_FILES = frozenset({"scope.yaml", "rubric.yaml"})
_OPTIONAL_SECTION = re.compile(
    r"^### Optional files\s*\n(.*?)(?=^#{1,6}\s|\Z)", re.MULTILINE | re.DOTALL
)
_BULLET = re.compile(r"^- `([\w.]+\.yaml)`(.*?)(?=^- |\n\n|\Z)", re.MULTILINE | re.DOTALL)
_ENUM_GROUP = re.compile(r"\((`[^`]+`(?:\s*\|\s*`[^`]+`)+)\)")
_BACKTICK = re.compile(r"`([^`]+)`")


def _blocks() -> dict[str, str]:
    return {name: body for name, body in _BLOCK.findall(_GUIDE.read_text(encoding="utf-8"))}


def test_guide_minimal_pack_validates(tmp_path: Path) -> None:
    blocks = _blocks()
    assert {"scope.yaml", "rubric.yaml"} <= set(blocks)
    for name, body in blocks.items():
        (tmp_path / name).write_text(body, encoding="utf-8")
    load_scope_pack(tmp_path)
    result = CliRunner().invoke(app, ["validate", "--scope", str(tmp_path)])
    assert result.exit_code == 0, result.output


def test_guide_names_only_real_files_and_commands() -> None:
    text = _GUIDE.read_text(encoding="utf-8")
    example = _ROOT / "scopes" / "_example"
    for name in set(re.findall(r"`(\w+\.yaml)`", text)):
        assert (example / name).is_file() or name in scope_pack_json_schemas(), name
    assert (example / "seed").is_dir()
    commands = {c.name for c in app.registered_commands}
    for cmd in set(re.findall(r"landscape ([a-z][\w-]*)", text)):
        assert cmd in commands, cmd


def test_guide_is_domain_neutral_and_linked() -> None:
    text = _GUIDE.read_text(encoding="utf-8").lower()
    for word in ("translat", "iso 17100", "agency"):
        assert word not in text, word
    assert "docs/new-scope.md" in (_ROOT / "README.md").read_text(encoding="utf-8")
    assert "../docs/new-scope.md" in (_ROOT / "scopes" / "README.md").read_text(encoding="utf-8")


def _schema_fields(schema: dict[str, Any]) -> tuple[set[str], set[str], set[str]]:
    """Collect (properties, required, enum_values) from a JSON schema and its $defs."""
    properties: set[str] = set()
    required: set[str] = set()
    enum_values: set[str] = set()

    def _walk(node: Any) -> None:
        if not isinstance(node, dict):
            return
        props = node.get("properties")
        if isinstance(props, dict):
            for prop_name, prop_schema in props.items():
                properties.add(prop_name)
                _walk(prop_schema)
        req = node.get("required")
        if isinstance(req, list):
            required.update(r for r in req if isinstance(r, str))
        enum = node.get("enum")
        if isinstance(enum, list):
            enum_values.update(str(v) for v in enum)
        defs = node.get("$defs")
        if isinstance(defs, dict):
            for def_schema in defs.values():
                _walk(def_schema)
        for key in ("items", "additionalProperties"):
            if isinstance(node.get(key), dict):
                _walk(node[key])
        for key in ("anyOf", "oneOf", "allOf"):
            branch = node.get(key)
            if isinstance(branch, list):
                for item in branch:
                    _walk(item)

    _walk(schema)
    return properties, required, enum_values


def _parse_optional_file_bullets(guide_text: str) -> dict[str, tuple[set[str], set[str]]] | None:
    """Return {filename: (field_names, enum_values)} from '### Optional files', or None."""
    section = _OPTIONAL_SECTION.search(guide_text)
    if section is None:
        return None
    bullets: dict[str, tuple[set[str], set[str]]] = {}
    for filename, body in _BULLET.findall(section.group(1)):
        enum_values: set[str] = set()
        for group in _ENUM_GROUP.findall(body):
            enum_values.update(_BACKTICK.findall(group))
        body_without_enums = _ENUM_GROUP.sub("", body)
        fields = set(_BACKTICK.findall(body_without_enums))
        bullets[filename] = (fields, enum_values)
    return bullets


def _validate_optional_files_section(
    guide_text: str,
    schemas: dict[str, dict[str, Any]],
    *,
    required_files: frozenset[str] = _REQUIRED_PACK_FILES,
) -> list[str]:
    """Validate '### Optional files' bullets against optional pack JSON schemas."""
    bullets = _parse_optional_file_bullets(guide_text)
    if bullets is None:
        return ["missing '### Optional files' section"]

    optional_schemas = {k: v for k, v in schemas.items() if k not in required_files}
    errors: list[str] = []

    for missing_file in sorted(set(optional_schemas) - set(bullets)):
        errors.append(f"undocumented optional file schema: {missing_file}")
    for extra_file in sorted(set(bullets) - set(optional_schemas)):
        errors.append(f"unknown optional file in guide: {extra_file}")

    for filename in sorted(set(optional_schemas) & set(bullets)):
        valid_fields, required_fields, valid_enums = _schema_fields(optional_schemas[filename])
        doc_fields, doc_enums = bullets[filename]
        unknown_fields = sorted(doc_fields - valid_fields)
        if unknown_fields:
            errors.append(f"{filename}: unknown field(s): {', '.join(unknown_fields)}")
        unknown_enums = sorted(doc_enums - valid_enums)
        if unknown_enums:
            errors.append(f"{filename}: unknown enum value(s): {', '.join(unknown_enums)}")
        missing_required = sorted(required_fields - doc_fields)
        if missing_required:
            errors.append(f"{filename}: missing required field(s): {', '.join(missing_required)}")

    return errors


def test_guide_optional_files_match_schemas() -> None:
    errors = _validate_optional_files_section(
        _GUIDE.read_text(encoding="utf-8"),
        scope_pack_json_schemas(),
    )
    assert errors == [], "\n".join(errors)


def test_optional_files_validator_rejects_unknown_field() -> None:
    guide = (
        "### Optional files\n\n"
        "- `vocabulary.yaml` — `entries`: each `id`, `terms`, optional `bogus_field`.\n"
    )
    schemas = {"vocabulary.yaml": scope_pack_json_schemas()["vocabulary.yaml"]}
    errors = _validate_optional_files_section(guide, schemas)
    assert any("vocabulary.yaml" in e and "bogus_field" in e for e in errors), errors


def test_optional_files_validator_rejects_missing_required_field() -> None:
    guide = (
        "### Optional files\n\n- `vocabulary.yaml` — `entries`: each `id`, optional `segments`.\n"
    )
    schemas = {"vocabulary.yaml": scope_pack_json_schemas()["vocabulary.yaml"]}
    errors = _validate_optional_files_section(guide, schemas)
    assert any("vocabulary.yaml" in e and "terms" in e for e in errors), errors


def test_optional_files_validator_rejects_undocumented_optional_schema() -> None:
    guide = (
        "### Optional files\n\n"
        "- `vocabulary.yaml` — `entries`: each `id`, `terms`, optional `segments`.\n"
    )
    schemas = {
        "vocabulary.yaml": scope_pack_json_schemas()["vocabulary.yaml"],
        "offerings.yaml": {
            "type": "object",
            "properties": {"offerings": {"type": "array"}},
        },
    }
    errors = _validate_optional_files_section(guide, schemas)
    assert any("offerings.yaml" in e for e in errors), errors


def test_optional_files_validator_rejects_unknown_enum_value() -> None:
    guide = (
        "### Optional files\n\n"
        "- `sources.yaml` — `sources`: each `id`, `role` (`discovery` | `bogus_role`), "
        "`adapter`, `tender_query` (`cpv`).\n"
    )
    schemas = {"sources.yaml": scope_pack_json_schemas()["sources.yaml"]}
    errors = _validate_optional_files_section(guide, schemas)
    assert any("sources.yaml" in e and "bogus_role" in e for e in errors), errors
