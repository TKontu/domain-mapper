"""SO-04: attribute evidence stores source tier and page kind, and ``attributes-export`` shows them."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core.assess import Quote
from core.assessment_store import EvidenceRow
from core.attribute_extract import AttributeExtraction, store_attribute_extraction
from core.attribute_store import attribute_evidence_many, record_attribute_value
from core.scope_pack import Attribute
from tests.test_cli_attributes_extract import FakeLLM
from tests.test_formal_documents import FORMAL, TERMS, evidence, pdf, scope
from tests.test_understand import engine, seed  # noqa: F401 - engine is a fixture

HEADCOUNT = Attribute(id="headcount", label="Headcount", type="int")
DEDICATED = ("marketing_page", "dedicated")
UNKNOWN = (None, None)
TEXT = "Our headcount is 42 staff."
QUOTE = "headcount is 42"
SOURCES = {1: DEDICATED, 2: FORMAL, 3: UNKNOWN}


def test_record_stores_the_label_of_each_chunk(engine) -> None:  # noqa: F811
    quotes = [(chunk_id, "q", True) for chunk_id in (1, 2, 3, 4)]
    with Session(engine) as session, session.begin():
        record_attribute_value(session, 7, HEADCOUNT, 42, evidence=quotes, evidence_sources=SOURCES)
    assert evidence(engine) == [DEDICATED, FORMAL, UNKNOWN, UNKNOWN]  # chunk 4 is not in the map


def test_record_without_labels_stores_null(engine) -> None:  # noqa: F811
    with Session(engine) as session, session.begin():
        record_attribute_value(session, 7, HEADCOUNT, 42, evidence=[(1, "q", True)])
    assert evidence(engine) == [UNKNOWN]


@pytest.mark.parametrize(
    ("labels", "expected"),
    [({"evidence_sources": SOURCES}, [DEDICATED, FORMAL]), ({}, [UNKNOWN, UNKNOWN])],
    ids=["labels", "none"],
)
def test_store_extraction_passes_the_labels(engine, labels: Any, expected) -> None:  # noqa: F811
    quotes = tuple(Quote(i, "q", True, "exact", (0, 1)) for i in (1, 2))
    with Session(engine) as session, session.begin():
        store_attribute_extraction(
            session, 7, HEADCOUNT, AttributeExtraction(42, quotes, True, ()), **labels
        )
    assert evidence(engine) == expected


def test_evidence_many_returns_the_stored_labels(engine) -> None:  # noqa: F811
    with Session(engine) as session, session.begin():
        value_id = record_attribute_value(session, 7, HEADCOUNT, 42)
        for chunk_id, (tier, kind) in SOURCES.items():
            session.add(
                EvidenceRow(
                    attribute_value_id=value_id,
                    chunk_id=chunk_id,
                    quote="q",
                    grounded=True,
                    source_tier=tier,
                    page_kind=kind,
                )
            )
    with Session(engine) as session:
        found = attribute_evidence_many(session, [value_id])[value_id]
    assert [(e.source_tier, e.page_kind) for e in found] == [DEDICATED, FORMAL, UNKNOWN]


# --- the real commands ------------------------------------------------------------------------


def _cli(pack: Path, command: str, *args: str) -> None:
    result = CliRunner().invoke(cli.app, [command, "--scope", str(pack), *args])
    assert result.exit_code == 0, result.output


def _export(pack: Path, out: Path, *args: str) -> str:
    _cli(pack, "attributes-export", "--out", str(out), *args)
    return out.read_text(encoding="utf-8")


@pytest.mark.parametrize("batch", [False, True], ids=["single", "all"])
def test_extract_then_export_shows_the_labels(engine, tmp_path, batch) -> None:  # noqa: F811
    eid, pages = seed(engine, "acme", {"/services": [TEXT]})
    ids = [
        pages["/services"][0],
        pdf(engine, eid, "/general-terms.pdf", [(0, TEXT)])[0],
        pdf(engine, eid, "/register.pdf", [(0, TEXT)], source_kind="register")[0],
    ]
    pack = scope(tmp_path, TERMS)
    llm = FakeLLM({"value": 42, "quotes": [{"chunk_id": i, "quote": QUOTE} for i in ids]})
    target = ("--all",) if batch else ("--entity", str(eid))
    with (
        mock.patch.object(cli, "_make_assess_llm", return_value=llm),
        mock.patch.object(cli, "chunk_sources", wraps=cli.chunk_sources) as lookup,
    ):
        _cli(pack, "attributes-extract", *target, "--attribute", "headcount")
    assert lookup.call_count == 1  # per extraction, not per quote
    exported = json.loads(_export(pack, tmp_path / "a.jsonl"))["evidence"]["headcount"]
    assert exported == [
        {
            "chunk_id": chunk_id,
            "quote": QUOTE,
            "grounded": True,
            "source_tier": tier,
            "page_kind": kind,
        }
        for chunk_id, (tier, kind) in zip(ids, (DEDICATED, FORMAL, UNKNOWN), strict=True)
    ]
    assert list(exported[0])[-2:] == ["source_tier", "page_kind"]


def test_export_of_an_old_row_is_null_and_not_derived(engine, tmp_path) -> None:  # noqa: F811
    eid, pages = seed(engine, "acme", {"/services": [TEXT]})
    with Session(engine) as session, session.begin():
        value_id = record_attribute_value(session, eid, HEADCOUNT, 42)
        session.execute(
            sa.insert(EvidenceRow).values(
                attribute_value_id=value_id,
                chunk_id=pages["/services"][0],
                quote=QUOTE,
                grounded=True,
            )
        )
    (item,) = json.loads(_export(scope(tmp_path, TERMS), tmp_path / "a.jsonl"))["evidence"][
        "headcount"
    ]
    assert (item["source_tier"], item["page_kind"]) == UNKNOWN


def test_csv_is_the_same_with_and_without_labels(engine, tmp_path) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", {})
    pack = scope(tmp_path, TERMS)
    texts = []
    for labels in (None, SOURCES):
        with Session(engine) as session, session.begin():
            record_attribute_value(
                session,
                eid,
                HEADCOUNT,
                42,
                evidence=[(1, "q", True), (2, "q", False)],
                evidence_sources=labels,
            )
        texts.append(_export(pack, tmp_path / "a.csv", "--format", "csv"))
    assert texts[0] == texts[1]
    header, row = csv.reader(texts[1].splitlines())
    fields = ("value", "unit", "evidence_count", "grounded_count")
    ids = (
        "headcount",
        "language_pairs",
        "pricing_model",
        "owner_name",
        "ultimate_owner",
        "documented_quality_process",
    )
    assert header == ["entity_id", *(f"{a}.{f}" for a in ids for f in fields)]
    assert row == [str(eid), "42", "", "2", "1", *[""] * 20]


OWNER = Attribute(id="owner_name", label="Owner", type="str")


def test_a_value_without_chunk_records_its_tier(engine) -> None:  # noqa: F811
    from core.attribute_store import AttributeValueRow

    with Session(engine) as session, session.begin():
        row_id = record_attribute_value(session, 7, OWNER, "Holding", source_tier="registry")
        assert session.get(AttributeValueRow, row_id).source_tier == "registry"  # type: ignore[union-attr]
    for value, tier in (("Holding", "rumour"), ("", None), (3, None)):
        with Session(engine) as session, session.begin(), pytest.raises(ValueError):
            record_attribute_value(session, 7, OWNER, value, source_tier=tier)
