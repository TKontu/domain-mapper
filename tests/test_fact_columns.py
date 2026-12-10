"""CE-03 (LM r530 rubric ruling (5)): pack attributes as plain fact columns beside the criteria."""

from __future__ import annotations

import csv
import io
import json
import re
import shutil
from pathlib import Path

from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from app.mosaic import render_entity_page, render_mosaic
from core.attribute_store import record_attribute_value
from core.scope_pack import ScopePack, load_scope_pack
from tests.test_cli_attributes_export import add_entity
from tests.test_cli_export_csv import add, add_run, engine  # noqa: F401

EXAMPLE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
SCORES = [{"entity_id": 7, "segments": ["agency"], "topics": []}]
FACTS = {
    "language_pairs": {
        "value": 12,
        "unit": "pairs",
        "basis": None,
        "evidence": [{"chunk_id": 3, "quote": "twelve pairs", "grounded": True}],
    }
}
EXPORT = [
    {"entity_id": 7, "criterion_id": "iso17100", "status": "strong", "evidence": [], "facts": FACTS}
]


def _no_attributes() -> ScopePack:
    pack = load_scope_pack(EXAMPLE)
    return pack.model_copy(
        update={"attributes": pack.attributes.model_copy(update={"attributes": []})}
    )


def test_mosaic_has_facts_group_after_criteria_in_pack_order() -> None:
    pack = load_scope_pack(EXAMPLE)
    page = render_mosaic(pack, iter(SCORES), iter(EXPORT))
    assert re.search(r'<th class="facts" colspan="6"[^>]*>Facts</th>', page)
    heads = re.findall(r'<th data-attribute="([^"]+)"[^>]*>([^<]*)', page)
    assert [h[0] for h in heads] == [a.id for a in pack.attributes.attributes]
    assert ("language_pairs", "Language pairs offered (pairs)") in heads
    assert page.index("data-attribute=") > page.rindex('<th data-criterion="')
    cell = re.search(r'<td data-attribute="language_pairs"([^>]*)>([^<]*)', page)
    assert cell is not None and cell.group(2) == "12 pairs"
    assert 'data-grounded="true"' in cell.group(1) and 'title="twelve pairs"' in cell.group(1)
    missing = re.search(r'<td data-attribute="headcount"([^>]*)>([^<]*)', page)
    assert missing is not None and missing.group(2) == "not stated"
    assert 'data-grounded="false"' in missing.group(1)


def test_facts_are_not_counted_in_disclosure() -> None:
    pack = load_scope_pack(EXAMPLE)
    with_facts = render_mosaic(pack, iter(SCORES), iter(EXPORT))
    plain = [{k: v for k, v in EXPORT[0].items() if k != "facts"}]
    without = render_mosaic(pack, iter(SCORES), iter(plain))
    disclosed = re.compile(r'data-disclosed="\d+" data-applicable="\d+"')
    assert disclosed.findall(with_facts) == disclosed.findall(without)


def test_entity_page_has_facts_table_with_quote() -> None:
    pack = load_scope_pack(EXAMPLE)
    page = render_entity_page(pack, SCORES[0], {"iso17100": EXPORT[0]}, "index.html")
    assert '<section class="facts"><h2>Facts</h2>' in page
    row = re.search(r'<tr data-attribute="language_pairs"[^>]*>(.*?)</tr>', page)
    assert row is not None and "12 pairs" in row.group(1) and "twelve pairs" in row.group(1)
    assert re.search(r'<tr data-attribute="headcount"[^>]*>.*not stated', page)
    assert "Questions to ask" not in page or "Headcount" not in page.split("Questions to ask")[1]


def test_pack_without_attributes_is_byte_identical() -> None:
    pack = _no_attributes()
    plain = [{k: v for k, v in EXPORT[0].items() if k != "facts"}]
    assert render_mosaic(pack, iter(SCORES), iter(EXPORT)) == render_mosaic(
        pack, iter(SCORES), iter(plain)
    )
    assert render_entity_page(pack, SCORES[0], {"iso17100": EXPORT[0]}, "i.html") == (
        render_entity_page(pack, SCORES[0], {"iso17100": plain[0]}, "i.html")
    )
    assert "data-attribute" not in render_mosaic(pack, iter(SCORES), iter(EXPORT))


def _export(scope: Path, out: Path, fmt: str):
    return CliRunner().invoke(
        cli.app, ["export", "--scope", str(scope), "--format", fmt, "--out", str(out)]
    )


def _seed(engine) -> int:  # noqa: F811
    entity = add_entity(engine, "alpha")
    rid = add_run(engine)
    add(engine, rid, entity, criterion="iso17100")
    pack = load_scope_pack(EXAMPLE)
    pairs = next(a for a in pack.attributes.attributes if a.id == "language_pairs")
    with Session(engine) as session, session.begin():
        record_attribute_value(session, entity, pairs, 12, evidence=[(1, "=twelve pairs", True)])
    return entity


def test_export_json_and_csv_carry_facts(engine, tmp_path) -> None:  # noqa: F811
    _seed(engine)
    out = tmp_path / "e.jsonl"
    assert _export(EXAMPLE, out, "json").exit_code == 0
    obj = json.loads(out.read_text(encoding="utf-8").splitlines()[0])
    fact = obj["facts"]["language_pairs"]
    assert (fact["value"], fact["unit"]) == (12, "pairs")
    assert fact["evidence"][0]["quote"] == "=twelve pairs" and fact["evidence"][0]["grounded"]
    assert "headcount" not in obj["facts"]

    out = tmp_path / "e.csv"
    assert _export(EXAMPLE, out, "csv").exit_code == 0
    rows = list(csv.reader(io.StringIO(out.read_text(encoding="utf-8"), newline="")))
    head = rows[0]
    assert head[-9:-5] == [
        "fact.ultimate_owner.value",
        "fact.ultimate_owner.unit",
        "fact.ultimate_owner.evidence_count",
        "fact.ultimate_owner.grounded_count",
    ]
    assert rows[1][head.index("fact.language_pairs.value")] == "12"
    assert rows[1][head.index("fact.language_pairs.grounded_count")] == "1"
    assert rows[1][head.index("fact.headcount.value")] == ""


def test_export_without_attributes_is_unchanged(engine, tmp_path) -> None:  # noqa: F811
    _seed(engine)
    scope = tmp_path / "scope"
    shutil.copytree(EXAMPLE, scope)
    (scope / "attributes.yaml").write_text("attributes: []\n", encoding="utf-8")
    out = tmp_path / "e.jsonl"
    assert _export(scope, out, "json").exit_code == 0
    assert "facts" not in json.loads(out.read_text(encoding="utf-8").splitlines()[0])
    out = tmp_path / "e.csv"
    assert _export(scope, out, "csv").exit_code == 0
    assert "fact." not in out.read_text(encoding="utf-8")


def test_export_carries_register_tier_and_receipt(engine, tmp_path) -> None:  # noqa: F811
    """REGTIER-569: a register value exports its tier and a receipt naming the writing run."""
    entity = _seed(engine)
    pack = load_scope_pack(EXAMPLE)
    head = next(a for a in pack.attributes.attributes if a.id == "headcount")
    rid = add_run(engine)
    with Session(engine) as session, session.begin():
        record_attribute_value(
            session, entity, head, 40, run_id=rid, basis="stated", source_tier="registry"
        )
    out = tmp_path / "e.jsonl"
    assert _export(EXAMPLE, out, "json").exit_code == 0
    facts = json.loads(out.read_text(encoding="utf-8").splitlines()[0])["facts"]
    fact = facts["headcount"]
    assert fact["source_tier"] == "registry" and fact["evidence"] == []
    assert fact["receipt"]["run_id"] == rid
    assert fact["receipt"]["stage"] and fact["receipt"]["recorded_utc"]
    assert "source_tier" not in facts["language_pairs"]  # chunk-evidenced value unchanged
