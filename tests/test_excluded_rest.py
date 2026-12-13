"""SITE-721: the other commands that read stored pages use those of an excluded domain too.

The example pack excludes ``barred.example`` from crawls; ``plain`` is the pack without that."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from adapters.blob_store import FilesystemBlobStore
from app import cli
from core import support_check as sc
from core.assessment_store import AssessmentRow, EvidenceRow
from core.attribute_store import AttributeValueRow
from core.chunk_store import ChunkRow
from core.entity_store import Entity
from core.presence_store import MarketPresenceRow
from core.runs import Run
from core.snapshot_store import SnapshotRow
from tests.test_embed_store import FakeEmbedder
from tests.test_excluded_stored import (  # noqa: F401 - fixtures
    BARRED,
    _new_process,
    count,
    left_out,
    plain,
    units,
)
from tests.test_refetch_fingerprint import fetch
from tests.test_understand import EXAMPLE_SCOPE, FakeLLM, engine, seed  # noqa: F401

OWN = "Acme employs 40 staff in Avalor. Our general terms are published on the terms page."
SECRET = "Barred employs 900 staff in Calvessa. Barred general terms are published on this page."
CRITERION = "public_terms"
YES = {sc.SUPPORTS: "yes", sc.ABOUT: "yes"}
NO = {sc.SUPPORTS: "no", sc.ABOUT: "no"}


def run(command: str, *args: object, scope: Path = EXAMPLE_SCOPE, code: int = 0) -> Any:
    result = CliRunner().invoke(cli.app, [command, "--scope", str(scope), *map(str, args)])
    assert result.exit_code == code, (result.output, result.exception)
    assert "arred" not in result.stderr and "excluded" not in result.stderr
    return result


def asked(
    maker: str, parsed: object, command: str, *args: object, **kw: Any
) -> tuple[Any, list[str]]:
    """Run ``command`` with one fake model in place of ``maker``; return its prompts too."""
    llm = FakeLLM(parsed)  # type: ignore[arg-type]
    with mock.patch.object(cli, maker, return_value=llm):
        result = run(command, *args, **kw)
    return result, llm.prompts


def bar(db: sa.Engine, eid: int) -> int:
    """Store the barred page for ``eid``; return its chunk id."""
    sid = fetch(db, eid, BARRED, [SECRET])
    with Session(db) as s:
        return s.scalars(sa.select(ChunkRow.id).where(ChunkRow.snapshot_id == sid)).one()


def mixed(db: sa.Engine) -> tuple[int, int, int]:
    """An entity with an own and a barred page: its id and the two chunk ids."""
    eid, chunks = seed(db, "acme", {"/": [OWN]})
    return eid, chunks["/"][0], bar(db, eid)


def only(db: sa.Engine) -> tuple[int, int]:
    eid, _ = seed(db, "gone", {})
    return eid, bar(db, eid)


def cell(db: sa.Engine, eid: int, *chunks: int, criterion: str = CRITERION) -> int:
    """One current assessment quoting ``chunks``, or a silent one without any."""
    with Session(db) as s, s.begin():
        if s.get(Run, 1) is None:
            s.add(Run(id=1, stage="assess", status="finished"))
            s.flush()
        row = AssessmentRow(
            entity_id=eid,
            criterion_id=criterion,
            status="strong" if chunks else "silent",
            rationale="r",
            rubric_version="v",
            extractor_model="m",
            verifier_model="m",
            route_kind="accept" if chunks else "silent",
            abstain_reason=None if chunks else "not_addressed",
            run_id=1,
        )
        s.add(row)
        s.flush()
        for cid in chunks:
            quote = s.get_one(ChunkRow, cid).text
            s.add(EvidenceRow(assessment_id=row.id, chunk_id=cid, quote=quote, grounded=True))
        return row.id


# --- silent-audit -----------------------------------------------------------------------------


def test_silent_audit(engine) -> None:  # noqa: F811
    for eid in (mixed(engine)[0], only(engine)[0]):
        cell(engine, eid)
    answer = {"found": False, "chunk_id": None, "quote": ""}
    result, prompts = asked("_make_silent_audit_llm", answer, "silent-audit", "--run", 1)
    assert len(prompts) == 2 and all(SECRET in p for p in prompts)
    assert "sampled 2 yes 0 no 2" in result.stdout


# --- attributes -------------------------------------------------------------------------------

ATTRIBUTE = ("--attribute", "headcount")


@pytest.mark.parametrize("mode", ["single", "all"])
def test_attributes_extract(engine, mode: str) -> None:  # noqa: F811
    eid, gone = mixed(engine)[0], only(engine)[0]
    null: dict[str, object] = {"value": None, "quotes": []}

    def extract() -> list[str]:
        targets = [("--all",)] if mode == "all" else [("--entity", eid), ("--entity", gone)]
        runs = [
            asked("_make_assess_llm", null, "attributes-extract", *target, *ATTRIBUTE)
            for target in targets
        ]
        return [prompt for _, sent in runs for prompt in sent]

    prompts = extract()
    assert len(prompts) == 2 and all(SECRET in p for p in prompts)
    assert {k for k, _ in units(engine, "attributes_extract")} == {
        f"{eid}:headcount",
        f"{gone}:headcount",
    }
    assert extract() == []


@pytest.mark.parametrize("target", ["single", "all"])
def test_attribute_extracted_while_the_page_was_away_is_replaced(
    engine,  # noqa: F811
    target: str,
) -> None:
    """Read, left out, read again: the first unit is done, but the current value is the second."""
    eid, own, barred = mixed(engine)
    chosen = ("--all",) if target == "all" else ("--entity", eid)
    args = ("attributes-extract", *chosen, *ATTRIBUTE)

    def value(n: int, cid: int, quote: str) -> dict[str, object]:
        return {"value": n, "quotes": [{"chunk_id": cid, "quote": quote}]}

    full = value(900, barred, "Barred employs 900 staff")
    assert asked("_make_assess_llm", full, *args)[1]
    with left_out(engine, eid):
        (prompt,) = asked("_make_assess_llm", value(40, own, "Acme employs 40 staff"), *args)[1]
        assert SECRET not in prompt
    (prompt,) = asked("_make_assess_llm", full, *args)[1]
    assert SECRET in prompt and asked("_make_assess_llm", full, *args)[1] == []
    with Session(engine) as s:
        stmt = sa.select(AttributeValueRow.value_json).order_by(AttributeValueRow.id)
        assert list(s.scalars(stmt)) == [900, 40, 900]


def test_attributes_candidates(engine) -> None:  # noqa: F811
    mixed(engine)
    gone, barred = only(engine)
    result = run("attributes-candidates", *ATTRIBUTE)
    assert f"entity {gone} " in result.stdout and f"chunk {barred}" in result.stdout
    assert "entities 2" in result.stdout


# --- presence-extract, entity-names -----------------------------------------------------------

PRESENCE = ("presence-extract", "--type", "site")


def test_presence_extract(engine) -> None:  # noqa: F811
    eid, own, barred = mixed(engine)
    gone, other = only(engine)
    found = [
        f"entity {eid} country XA chunk {own}",
        f"entity {eid} country XC chunk {barred}",
        f"entity {gone} country XC chunk {other}",
        "extracted 3 incidental_skipped 0",
    ]
    assert run(*PRESENCE, "--dry-run").stdout.splitlines() == found
    with left_out(engine, eid):
        assert f"chunk {barred}" not in run(*PRESENCE, "--entity", eid).stdout
    assert run(*PRESENCE).stdout.splitlines() == found  # the unit of the run without it is not used
    with Session(engine) as s:
        rows = s.execute(sa.select(MarketPresenceRow.entity_id, MarketPresenceRow.country)).all()
    assert {tuple(x) for x in rows} == {(eid, "XA"), (eid, "XC"), (gone, "XC")}
    assert "skipped 2" in run(*PRESENCE).stdout


@pytest.fixture
def raw(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FilesystemBlobStore:
    monkeypatch.setenv("RAW_STORE_DIR", str(tmp_path / "raw"))
    return FilesystemBlobStore(tmp_path / "raw")


def put(db: sa.Engine, raw: FilesystemBlobStore, eid: int, url: str, body: bytes) -> int:
    raw.put(body)
    sid = fetch(db, eid, url, [OWN])
    with Session(db) as s, s.begin():
        s.get_one(SnapshotRow, sid).sha256 = hashlib.sha256(body).hexdigest()
    return sid


def named(name: str) -> bytes:
    return f'<html><head><meta property="og:site_name" content="{name}"></head></html>'.encode()


def test_entity_names(engine, raw: FilesystemBlobStore) -> None:  # noqa: F811
    gone, _ = seed(engine, "gone", {})
    with Session(engine) as s, s.begin():
        s.get_one(Entity, gone).name = "Home | Services"
    put(engine, raw, gone, BARRED, named("Barred Ltd"))
    assert f"entity {gone} renamed" in run("entity-names", "--apply").stdout
    with Session(engine) as s:
        assert s.get_one(Entity, gone).name == "Barred Ltd"


# --- index, rechunk ---------------------------------------------------------------------------


def embed(*args: object, **kw: Any) -> tuple[Any, list[str]]:
    fake = FakeEmbedder()
    with mock.patch.object(cli, "_make_embedder", return_value=fake):
        result = run("index", "--model", "m1", *args, **kw)
    return result, [text for call in fake.calls for text in call]


def test_index_embeds_barred_chunks(engine) -> None:  # noqa: F811
    mixed(engine)
    with Session(engine) as s, s.begin():  # embedded by a run that left the page out
        own = sa.update(ChunkRow).where(ChunkRow.text == OWN)
        s.execute(own.values(embedding_model="m1", embedding=[1]))
    result, texts = embed()
    assert texts == [SECRET] and "embedded 1 batches 1" in result.stdout
    assert embed()[1] == []


def test_index_embeds_only_the_scope_it_is_given(engine, plain: Path) -> None:  # noqa: F811
    mixed(engine)
    other, _ = seed(engine, "other", {"/": ["Text of the other scope."]})
    unowned = fetch(engine, None, "https://unowned.example/", ["Text of no entity."])
    with Session(engine) as s, s.begin():
        s.get_one(Entity, other).scope_id = "elsewhere"

    def index(scope: Path = EXAMPLE_SCOPE) -> tuple[str, list[str]]:
        result, texts = embed(scope=scope)
        return result.stderr, texts

    err, texts = index()
    assert texts == [OWN, SECRET, "Text of no entity."] and unowned
    assert "1 chunk(s) of other scopes not embedded" in err
    assert index()[1] == []
    scope = plain / "scope.yaml"
    text = scope.read_text(encoding="utf-8")
    scope.write_text(re.sub(r"(?m)^id: .*$", "id: elsewhere", text), encoding="utf-8")
    assert index(plain) == ("", ["Text of the other scope."])


def test_index_without_scope_is_refused(engine) -> None:  # noqa: F811
    mixed(engine)
    with mock.patch.object(cli, "_make_embedder", side_effect=AssertionError):
        result = CliRunner().invoke(cli.app, ["index", "--model", "m1"])
    assert result.exit_code == 2 and count(engine, Run) == 0


def test_rechunk_parses_barred_pages(engine, raw: FilesystemBlobStore) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", {})
    put(engine, raw, eid, "https://acme.example/", b"own")
    put(engine, raw, eid, BARRED, b"barred")
    sent: list[bytes] = []

    def parse(body: bytes, **_: object) -> Any:
        sent.append(body)
        return iter(())

    with mock.patch.object(cli, "parse_and_chunk", parse):
        result = run("rechunk", "--dry-run")
    assert sent == [b"own", b"barred"] and "snapshots 2 chunks_before 2" in result.stdout


# --- site-columns -----------------------------------------------------------------------------


def test_site_columns_reads_barred_pages(engine) -> None:  # noqa: F811
    eid, _, _ = mixed(engine)
    with Session(engine) as s, s.begin():
        s.execute(sa.update(SnapshotRow).values(source_kind=cli._SOURCE_KIND))
    seen: Counter[str] = Counter()
    with contextlib.closing(sqlite3.connect(str(engine.url.database))) as con:
        assert {p.text for p in cli._page_passages(con, eid, seen)} == {OWN, SECRET}
        assert {str(p["url"]): p["read"] for p in cli._own_pages(con, eid)}[BARRED] is True
    assert seen["pages"] == 2


# --- readers of stored verdicts ---------------------------------------------------------------


def judge(answer: object, *args: object, **kw: Any) -> tuple[Any, list[str]]:
    return asked("_make_support_check_llm", answer, "support-check", *args, **kw)


def test_support_check(engine, tmp_path: Path) -> None:  # noqa: F811
    eid, own, barred = mixed(engine)
    clean = cell(engine, eid, own)
    both = cell(engine, eid, own, barred, criterion="iso17100")
    out = tmp_path / "out.json"
    result, prompts = judge(NO, "--out", out)
    assert len(prompts) == 3 and sum(SECRET in p for p in prompts) == 1
    assert "cells 2 confirmed 0 refuted 2" in result.stdout
    assert all(f"refuted assessment {i} " in result.stdout for i in (clean, both))
    assert json.loads(out.read_text())["cells"] == 2
    assert judge(NO, "--cell", both)[1] == []  # known, and answered


def test_support_check_cloud_judge_estimate(engine) -> None:  # noqa: F811
    eid, own, barred = mixed(engine)
    cell(engine, eid, own)
    cell(engine, eid, barred, criterion="iso17100")
    result, prompts = asked(
        "_make_support_check_cloud_llm", YES, "support-check", "--judge", "cloud", "--max-usd", 5
    )
    assert "estimate: 2 calls" in result.stdout and len(prompts) == 2


@pytest.mark.parametrize("clean", [True, False])
def test_gold_pick(engine, tmp_path: Path, clean: bool) -> None:  # noqa: F811
    eid, _, barred = mixed(engine)
    cell(engine, eid, barred)
    args = ("gold-pick", "--out", tmp_path / "gold", "--clean" if clean else "--no-clean")
    _, prompts = asked("build_llm", {"accept": True, "passages": []}, *args)
    assert any(SECRET in p for p in prompts) is clean
    assert SECRET in (tmp_path / "gold" / "cells.jsonl").read_text(encoding="utf-8")


def test_support_review_and_evidence_audit(engine, tmp_path: Path) -> None:  # noqa: F811
    eid, _, barred = mixed(engine)
    cell(engine, eid, barred)
    assert len(judge(NO)[1]) == 1
    sheet, report, frames = (tmp_path / n for n in ("sheet.md", "audit.json", "frames.jsonl"))
    run("support-review", "--out", sheet)
    assert SECRET in sheet.read_text(encoding="utf-8")
    with Session(engine) as s, s.begin():
        version = cli.load_scope_pack(EXAMPLE_SCOPE).scope.version
        s.execute(sa.update(AssessmentRow).values(rubric_version=version))
    run("evidence-audit", "--out", report, "--sample", 5, "--seed", 1, "--frames", frames)
    assert SECRET in frames.read_text(encoding="utf-8")


# --- keys --------------------------------------------------------------------------------------


def test_presence_key_is_that_of_before_this_change(engine) -> None:  # noqa: F811
    """Value of base dde1db3: one entity, one chunk, the example pack."""
    seed(engine, "acme", {"/": [OWN]})
    run(*PRESENCE)
    assert units(engine, "presence-extract") == {("1:site", PINNED)}


PINNED = "9ca0189e20c2113e0d0cb617b8be77ef8dd94a095f51635568ee1aabd4966c34"
