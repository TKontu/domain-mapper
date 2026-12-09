"""SO-02 / Op r546 (3): ``landscape infer-practices`` on the example pack; SQLite, no network.

A ``confirmed`` register check implies the practices the pack maps to the standard; they are
stored as ``inferred`` attribute values with an inference record whose premises name the claim
check and the register receipt. Other outcomes imply nothing.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import sqlalchemy as sa
import yaml
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core.attribute_store import AttributeValueRow
from core.claim_check import ClaimCheckRow
from core.inference_store import inference_many
from core.scope_pack import ScopePackError, load_scope_pack
from tests.test_cli_verify_claims import EXAMPLE, engine, pack, verify  # noqa: F401

RULE = "iso17100_documented_process"
ATTRIBUTE = "documented_quality_process"


def infer(scope: Path = EXAMPLE):
    return CliRunner().invoke(cli.app, ["infer-practices", "--scope", str(scope)])


def values(engine: Engine) -> list[AttributeValueRow]:  # noqa: F811
    with Session(engine) as session:
        return list(session.scalars(sa.select(AttributeValueRow).order_by(AttributeValueRow.id)))


def test_example_pack_declares_mapping():
    loaded = load_scope_pack(EXAMPLE)
    rule = next(r for r in loaded.attributes.implied_practices if r.id == RULE)
    assert rule.criterion == "iso17100"
    assert rule.attributes == {ATTRIBUTE: True}


def test_mapping_refs_checked(pack):  # noqa: F811
    path = pack / "attributes.yaml"
    data = yaml.safe_load(path.read_text())
    data["implied_practices"][0]["attributes"] = {"nope": True}
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ScopePackError, match="nope"):
        load_scope_pack(pack)
    data["implied_practices"][0] = {"id": "r", "criterion": "nothing", "attributes": {}}
    path.write_text(yaml.safe_dump(data))
    with pytest.raises(ScopePackError, match="nothing"):
        load_scope_pack(pack)


def test_confirmed_cell_gives_inferred_value_with_origin(engine):  # noqa: F811
    assert verify().exit_code == 0
    with Session(engine) as session:
        check = session.scalars(
            sa.select(ClaimCheckRow).where(ClaimCheckRow.outcome == "confirmed")
        ).one()
    result = infer()
    assert result.exit_code == 0, result.output
    assert result.output == "confirmed 1 other 5 stored 1 unchanged 0 kept 0\n"
    stored = values(engine)
    # Only entity 1 is confirmed; not_found / contradicted cells imply nothing.
    assert [(v.entity_id, v.attribute_id, v.value_json, v.basis) for v in stored] == [
        (1, ATTRIBUTE, True, "inferred")
    ]
    value = stored[0]
    assert value.source_tier == "registry"
    assert value.register_source == "certification_register"
    assert value.register_sha256 == check.details_json["register_sha256"]
    with Session(engine) as session:
        (record,) = inference_many(session, "attribute_value", [value.id])[value.id]
    assert record.rule_or_model == RULE
    assert record.ceiling != "high"
    assert [(p.kind, p.source_ref) for p in record.premises] == [
        ("claim_check", f"claim_check:{check.id}"),
        ("register_receipt", f"certification_register@sha256:{value.register_sha256}"),
    ]


def test_not_checkable_gives_nothing(engine, pack):  # noqa: F811
    path = pack / "sources.yaml"
    data = yaml.safe_load(path.read_text())
    entry = next(s for s in data["sources"] if s["id"] == "certification_register")
    entry["licence"] = ""  # refused source: every claim not_checkable
    path.write_text(yaml.safe_dump(data))
    assert verify(pack).exit_code == 0
    with Session(engine) as session:
        outcomes = set(session.scalars(sa.select(ClaimCheckRow.outcome)))
    assert outcomes == {"not_checkable"}
    result = infer(pack)
    assert result.exit_code == 0, result.output
    assert values(engine) == []


def test_no_checks_gives_nothing(engine):  # noqa: F811
    result = infer()
    assert result.exit_code == 0, result.output
    assert result.output == "confirmed 0 other 0 stored 0 unchanged 0 kept 0\n"
    assert values(engine) == []


def test_rerun_is_idempotent(engine):  # noqa: F811
    assert verify().exit_code == 0
    assert infer().exit_code == 0
    result = infer()
    assert result.exit_code == 0, result.output
    assert result.output == "confirmed 1 other 5 stored 0 unchanged 1 kept 0\n"
    assert len(values(engine)) == 1


def test_export_facts_show_inferred_with_origin(engine, tmp_path):  # noqa: F811
    assert verify().exit_code == 0
    assert infer().exit_code == 0
    out = tmp_path / "x.jsonl"
    result = CliRunner().invoke(
        cli.app,
        ["export", "--scope", str(EXAMPLE), "--format", "json", "--out", str(out), "--entity", "1"],
    )
    assert result.exit_code == 0, result.output
    line = next(json.loads(t) for t in out.read_text().splitlines() if '"facts"' in t)
    fact = line["facts"][ATTRIBUTE]
    assert fact["value"] is True
    assert fact["basis"] == "inferred"
    assert fact["source_tier"] == "registry"
    assert fact["receipt"]["stage"] == "infer-practices"
    assert fact["inference"]["rule"] == RULE
    assert fact["inference"]["premises"][0]["source_ref"].startswith("claim_check:")


def test_knowable_only_keeps_and_marks_inferred_fact(engine, tmp_path):  # noqa: F811
    from app.mosaic import _fact
    from core.knowable import knowable_columns

    assert verify().exit_code == 0
    assert infer().exit_code == 0
    out = tmp_path / "x.jsonl"
    args = ["export", "--scope", str(EXAMPLE), "--format", "json", "--out", str(out)]
    assert CliRunner().invoke(cli.app, [*args, "--entity", "1"]).exit_code == 0
    rows = [json.loads(t) for t in out.read_text().splitlines() if '"facts"' in t]
    split = knowable_columns([], [ATTRIBUTE], rows, {"1"})
    assert split.shown_attributes == (ATTRIBUTE,)
    text, title, grounded = _fact(rows[0]["facts"], ATTRIBUTE)
    assert text == "True (inferred)"
    assert title.startswith(f"inferred by {RULE} from claim_check:")
    assert grounded is False


def test_stated_value_is_never_superseded(engine):  # noqa: F811
    """An inference does not replace a stated value, even a contrary one."""
    from core.attribute_store import record_attribute_value

    attribute = next(a for a in load_scope_pack(EXAMPLE).attributes.attributes if a.id == ATTRIBUTE)
    with Session(engine) as session, session.begin():
        record_attribute_value(session, 1, attribute, False, basis="stated")
    assert verify().exit_code == 0
    result = infer()
    assert result.exit_code == 0, result.output
    assert result.output == "confirmed 1 other 5 stored 0 unchanged 0 kept 1\n"
    assert [(v.value_json, v.basis) for v in values(engine)] == [(False, "stated")]
