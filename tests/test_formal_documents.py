"""SO-06: an own-site PDF that the pack's terms identify is a ``formal_document``; offline fakes."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
import yaml
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from adapters.fetcher import FetchResult
from adapters.mineru import MineruParser
from app import cli
from core.assessment_store import EvidenceRow
from core.brief_store import OfferingRow
from core.chunk_store import ChunkRow
from core.ingest import ingest_page
from core.runs import WorkUnit
from core.source_tier import chunk_sources
from tests import test_assess_staged as staged
from tests.test_assess_staged_batch import VERDICT, answer
from tests.test_refetch_understand import Confirming
from tests.test_understand import (  # noqa: F401 - engine is a fixture
    EXAMPLE_SCOPE,
    FakeLLM,
    engine,
    item,
    response,
    seed,
)
from tests.test_understand_mapreduce import MRFake

SITE = "https://acme.example"
TERMS = ["price list", "general terms", "certif*", "précis"]
BODY = "We deliver certified translation under ISO 17100 ourselves, on our general terms."
FORMAL = ("formal_document", None)
MARKETING = ("marketing_page", None)
MR = ("--path", "map-reduce")

# A block is (heading level or 0, text) or a page break.
Block = tuple[int, str] | None
PLAIN: list[Block] = [(0, BODY)]


@pytest.fixture(autouse=True)
def _new_process() -> None:
    cli._STALE_WARNED.clear()
    cli._DIGEST_SHA.clear()


def pdf(
    db: sa.Engine,
    eid: int,
    path: str,
    blocks: list[Block] = PLAIN,
    *,
    content_type: str = "application/pdf",
    source_kind: str = "web",
    asked: str | None = None,
) -> list[int]:
    """Store one PDF as the crawl does, with the real MinerU adapter; return its chunk ids."""
    entries: list[dict[str, Any]] = []
    page = 0
    for block in blocks:
        if block is None:
            page += 1
            continue
        level, text = block
        entry: dict[str, Any] = {"type": "text", "text": text, "page_idx": page}
        entries.append(entry | ({"text_level": level} if level else {}))
    reply = {"results": {"document": {"content_list": json.dumps(entries)}}}
    parser = MineruParser("http://mineru.invalid", lambda *_: (200, json.dumps(reply).encode()))
    result = FetchResult(SITE + path, 200, content_type, b"%PDF-1.7 " + path.encode())
    stored = ingest_page(
        db,
        fetcher=mock.Mock(fetch=mock.Mock(return_value=result)),
        parser=parser,
        url=asked or SITE + path,
        entity_id=eid,
        source_kind=source_kind,
    )
    with Session(db) as session:
        ids = list(
            session.scalars(
                sa.select(ChunkRow.id)
                .where(ChunkRow.snapshot_id == stored.snapshot_id)
                .order_by(ChunkRow.seq)
            )
        )
    assert ids
    return ids


LONG_TEXT = " ".join(["word"] * 320) + "."


@pytest.mark.parametrize(
    ("path", "blocks", "expected"),
    [
        ("/files/general-terms-2024.pdf", PLAIN, FORMAL),
        ("/files/Price_List.PDF", PLAIN, FORMAL),
        ("/files/price%20list.pdf", PLAIN, FORMAL),
        ("/files/Pr%C3%A9cis.pdf", PLAIN, FORMAL),
        ("/files/precis.pdf", PLAIN, FORMAL),
        ("/files/certificate.pdf", PLAIN, FORMAL),
        ("/about/general-terms.pdf", PLAIN, FORMAL),  # no page kind for a formal document
        ("/files/a1.pdf", [(1, "General Terms of sale"), (0, BODY)], FORMAL),
        ("/files/a1.pdf", [(1, "PRÉCIS"), (0, BODY)], FORMAL),
        ("/files/a1.pdf", [(1, "Price list"), (2, "Scope"), (0, LONG_TEXT)], FORMAL),
        ("/files/brochure.pdf", [(1, "Our story"), (0, BODY)], MARKETING),
        ("/files/a1.pdf", PLAIN, MARKETING),
        # a directory says nothing about the document, encoded or not
        ("/general-terms/brochure.pdf", PLAIN, MARKETING),
        ("/files/general-terms%2Fbrochure.pdf", PLAIN, MARKETING),
        ("/services/brochure.pdf", PLAIN, ("marketing_page", "dedicated")),  # kind as before
        # a heading that is not the first one of the document
        ("/a.pdf", [(1, "Our story"), (0, LONG_TEXT), (1, "Price list"), (0, BODY)], MARKETING),
        ("/a.pdf", [(1, "Our story"), (2, "Price list"), (0, LONG_TEXT)], MARKETING),
        ("/a.pdf", [(1, "Our story"), (1, "Price list"), (0, BODY)], MARKETING),
        ("/a.pdf", [(1, "X"), (1, "Price list"), (0, BODY)], MARKETING),
        ("/a.pdf", [(0, BODY), (1, "Price list"), (0, BODY)], MARKETING),
        # merged short sections: the chunk starts at the line of "A", so the title is known to be first
        ("/a.pdf", [(1, "Price list"), (2, "A"), (0, BODY), (2, "B"), (0, BODY)], FORMAL),
        ("/a.pdf", [None, (1, "Price list"), (0, BODY)], MARKETING),  # first text is on page 2
        ("/a.pdf", [(0, "Price list"), (0, BODY)], MARKETING),  # body text, not a heading
    ],
)
def test_label_of_a_pdf(engine, path, blocks, expected) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", {})
    ids = pdf(engine, eid, path, blocks)
    assert chunk_sources(engine, ids, TERMS) == dict.fromkeys(ids, expected)
    without = chunk_sources(engine, ids, [])
    assert {tier for tier, _ in without.values()} == {"marketing_page"}


def test_every_chunk_of_a_formal_document_is_formal(engine) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", {})
    blocks: list[Block] = [(1, "General terms"), (0, LONG_TEXT), None, (1, "Footer"), (0, BODY)]
    ids = pdf(engine, eid, "/a.pdf", blocks)
    assert len(ids) == 2
    assert chunk_sources(engine, ids[1:], TERMS) == {ids[1]: FORMAL}


def test_content_type_source_kind_and_final_url_decide(engine) -> None:  # noqa: F811
    eid, pages = seed(engine, "acme", {"/general-terms": [BODY]})
    html = pages["/general-terms"][0]
    param = pdf(engine, eid, "/price-list.pdf", content_type="Application/PDF; charset=binary")[0]
    other = pdf(engine, eid, "/general-terms.pdf", source_kind="register")[0]
    moved = pdf(engine, eid, "/brochure.pdf", asked=f"{SITE}/price-list.pdf")[0]
    assert chunk_sources(engine, [html, param, other, moved], TERMS) == {
        html: MARKETING,
        param: FORMAL,
        other: (None, None),
        moved: MARKETING,
    }


def test_lookups_only_with_terms_and_only_for_pdfs(engine) -> None:  # noqa: F811
    eid, pages = seed(engine, "acme", {"/general-terms": [BODY]})
    html = pages["/general-terms"]
    doc = pdf(engine, eid, "/a.pdf")
    seen: list[str] = []
    sa.event.listen(engine, "before_cursor_execute", lambda *a: seen.append(a[2]))

    def statements(ids: list[int], terms: list[str]) -> int:
        seen.clear()
        chunk_sources(engine, ids, terms)
        return len(seen)

    assert statements(doc, []) == 1
    assert statements(html, TERMS) == 1
    assert statements(doc, TERMS) == 2


# --- the real commands ------------------------------------------------------------------------


def scope(tmp_path: Path, terms: list[str]) -> Path:
    """The example pack with these ``formal_documents``; none leaves the field out."""
    target = tmp_path / "pack"
    shutil.copytree(EXAMPLE_SCOPE, target, dirs_exist_ok=True)
    data = yaml.safe_load((EXAMPLE_SCOPE / "scope.yaml").read_text(encoding="utf-8"))
    data.pop("formal_documents", None)
    if terms:
        data["formal_documents"] = terms
    (target / "scope.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")
    return target


class Run:
    """The commands over one database; every model answer quotes the chunk ``quoted``."""

    def __init__(self, tmp_path: Path, quoted: int) -> None:
        self.tmp_path = tmp_path
        self.quoted = quoted
        self.terms: list[str] = []

    def understand(self, eid: int, *args: str) -> str:
        reply = response([item([(self.quoted, BODY, ["first_person_action"])])])
        llm: Any = MRFake(reply) if "map-reduce" in args else FakeLLM(reply)
        with (
            mock.patch.object(cli, "_make_understand_llm", return_value=llm),
            mock.patch.object(cli, "_make_verify_llm", return_value=Confirming("self")),
        ):
            return self._cli("understand", "--entity", str(eid), *args)

    def assess(self, eid: int, *args: str) -> str:
        """Flat and for one criterion, unless ``args`` say otherwise."""
        one = answer("public_terms", "standard", self.quoted, BODY)
        single = {k: v for k, v in one.items() if k != "criterion_id"}
        both = {"answers": [one, answer("iso17100", "standard", self.quoted, BODY)]}
        batch = "--batch" in args
        check = VERDICT if "--staged" in args else {"agree": True, "reason": "Supported."}
        flags = args if batch else (*(args or ("--no-staged",)), "--criterion", "public_terms")
        with (
            mock.patch.object(
                cli, "_make_assess_llm", return_value=staged.FakeLLM(both if batch else single)
            ),
            mock.patch.object(cli, "_make_verify_llm", return_value=staged.FakeLLM(check)),
        ):
            return self._cli("assess", "--entity", str(eid), *flags)

    def _cli(self, command: str, *args: str) -> str:
        cli._DIGEST_SHA.clear()  # a new process
        pack = scope(self.tmp_path, self.terms)
        result = CliRunner().invoke(cli.app, [command, "--scope", str(pack), *args])
        assert result.exit_code == 0, result.output
        return result.output


def brief_quotes(db: sa.Engine) -> list[tuple[str, str | None, str | None]]:
    """``(item confidence, tier, page kind)`` per inventory quote, oldest first."""
    with Session(db) as session:
        rows = list(session.scalars(sa.select(OfferingRow).order_by(OfferingRow.id)))
    return [
        (row.confidence, q["source_tier"], q["page_kind"])
        for row in rows
        for q in json.loads(row.markers_json)
    ]


def evidence(db: sa.Engine) -> list[tuple[str | None, str | None]]:
    with Session(db) as session:
        rows = session.scalars(sa.select(EvidenceRow).order_by(EvidenceRow.id))
        return [(row.source_tier, row.page_kind) for row in rows]


def hashes(db: sa.Engine, stage: str) -> list[str]:
    with Session(db) as session:
        stmt = sa.select(WorkUnit.input_hash).where(WorkUnit.stage == stage)
        return list(session.scalars(stmt.order_by(WorkUnit.id)))


@pytest.mark.parametrize(
    ("path", "confidence"), [((), "high"), (MR, "medium")], ids=["long", "map-reduce"]
)
def test_understand_stores_the_tier(engine, tmp_path, path, confidence) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", {"/": ["Welcome."]})
    run = Run(tmp_path, pdf(engine, eid, "/price-list.pdf")[0])
    run.understand(eid, *path)
    run.terms = TERMS
    run.understand(eid, *path)
    assert brief_quotes(engine) == [("low", *MARKETING), (confidence, *FORMAL)]


@pytest.mark.parametrize(
    "flags",
    [(), staged.BARE_STAGED, (*staged.BARE_STAGED, "--batch")],
    ids=["flat", "staged", "batch"],
)
def test_assess_stores_the_tier(engine, tmp_path, flags) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", {"/": ["Welcome."]})
    run = Run(tmp_path, pdf(engine, eid, "/general-terms.pdf")[0])
    run.terms = TERMS
    run.understand(eid)
    run.assess(eid, *flags)
    assert evidence(engine) == [FORMAL] * (2 if "--batch" in flags else 1)


def no_formal_document(db: sa.Engine) -> tuple[int, int]:
    """An entity with a page and a brochure, both under names that match only as directories."""
    eid, _ = seed(db, "acme", {"/general-terms": ["Our general terms are published here."]})
    return eid, pdf(db, eid, "/price-list/brochure.pdf", [(1, "Our story"), (0, BODY)])[0]


# Computed with the code of the base commit 15b3af8 (they also hold the example pack's rubric).
BASE_HASHES = {
    "understand": [  # long, map-reduce
        "7ccebc4cc155e5ec7eca7f1a7ad922c195dd507585f576b5421a902c5611e776",
        "40b376224b6cb9dec1530d3c0bc3630d5766654a2bc365475e94e7ac6db2de7e",
    ],
    "assess": [  # flat, staged, two batch criteria
        "36d18601bdfbc8a2aabdb1559d8d2659a4c74ae326a258b722d3b89d9d1f57db",
        "2002c59c2442dfa4717c873b1ff3ca5bcf108820af266cbb57637b7104c734c7",
        "e90ea0f6dfff91f1aa0b4d816a91d73bc45d17dea4d25d87e130ce25935473e9",
        "4d0cf87ebe9ae12eaaddf804b1a3c582fb0704f9ab7eecc46375206921b8781f",
    ],
}


def all_hashes(db: sa.Engine, run: Run, eid: int) -> dict[str, list[str]]:
    run.understand(eid)
    run.understand(eid, *MR)
    run.assess(eid)
    run.assess(eid, *staged.BARE_STAGED)
    run.assess(eid, *staged.BARE_STAGED, "--batch")
    return {stage: hashes(db, stage) for stage in ("understand", "assess")}


@pytest.mark.parametrize("terms", [[], TERMS], ids=["no-terms", "terms"])
def test_hashes_without_a_formal_document_are_those_of_the_base(
    engine,  # noqa: F811
    tmp_path,
    terms,
    monkeypatch,
) -> None:
    monkeypatch.setenv("DM_LOCAL_MODEL", "fake")  # SA-10: fakes run the settings default
    monkeypatch.setenv("DM_VERIFIER_MODEL", "fake")
    eid, quoted = no_formal_document(engine)
    run = Run(tmp_path, quoted)
    run.terms = terms
    assert all_hashes(engine, run, eid) == BASE_HASHES


def test_a_new_label_reopens_only_the_entity_it_affects(engine, tmp_path) -> None:  # noqa: F811
    plain, quoted = no_formal_document(engine)
    eid, _ = seed(engine, "other", {"/": ["Welcome."]})
    runs = {
        plain: Run(tmp_path, quoted),
        eid: Run(tmp_path, pdf(engine, eid, "/price-list.pdf")[0]),
    }

    def skipped() -> dict[int, list[bool]]:
        return {
            e: ["skipped 1" in out for out in (r.understand(e), r.understand(e, *MR), r.assess(e))]
            for e, r in runs.items()
        }

    assert skipped() == {plain: [False] * 3, eid: [False] * 3}
    for run in runs.values():
        run.terms = TERMS
    assert skipped() == {plain: [True] * 3, eid: [False] * 3}
    assert skipped() == {plain: [True] * 3, eid: [True] * 3}
    for run in runs.values():
        run.terms = [*TERMS, "annual report"]  # another list, the same labels
    assert skipped() == {plain: [True] * 3, eid: [True] * 3}


@pytest.mark.parametrize("path", [(), MR], ids=["long", "map-reduce"])
def test_a_label_taken_back_reopens_understand(engine, tmp_path, path) -> None:  # noqa: F811
    """The unit without the label is done, but the current brief was stored with it."""
    eid, _ = seed(engine, "acme", {"/": ["Welcome."]})
    run = Run(tmp_path, pdf(engine, eid, "/price-list.pdf")[0])
    tiers = []
    for terms in ([], TERMS, [], TERMS):
        run.terms = terms
        assert "understood 1" in run.understand(eid, *path)
        assert "skipped 1" in run.understand(eid, *path)
        tiers.append(brief_quotes(engine)[-1][1:])
    assert tiers == [MARKETING, FORMAL, MARKETING, FORMAL]


@pytest.mark.parametrize("flags", [(), (*staged.BARE_STAGED, "--batch")], ids=["flat", "batch"])
def test_a_label_taken_back_reopens_assess(engine, tmp_path, flags) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", {"/": ["Welcome."]})
    run = Run(tmp_path, pdf(engine, eid, "/price-list.pdf")[0])
    run.terms = TERMS  # with it the brief's item passes the gate, so both criteria have a quote
    run.understand(eid)
    count = 2 if flags else 1
    tiers = []
    for terms in ([], TERMS, [], TERMS):
        run.terms = terms  # the brief stays, so only the label differs
        assert f"skipped {count}" not in run.assess(eid, *flags)
        assert f"skipped {count}" in run.assess(eid, *flags)
        tiers.append(evidence(engine)[-count:])
    assert tiers == [[t] * count for t in (MARKETING, FORMAL, MARKETING, FORMAL)]


def test_a_document_the_digest_leaves_out_reopens_no_brief(engine, tmp_path) -> None:  # noqa: F811
    eid, pages = seed(engine, "acme", {"/": [BODY]})
    pdf(engine, eid, "/price-list.pdf", [(0, LONG_TEXT)])
    run = Run(tmp_path, pages["/"][0])
    assert "understood 1" in run.understand(eid, "--cap", "500")
    run.terms = TERMS
    assert "skipped 1" in run.understand(eid, "--cap", "500")
    assert "understood 1" in run.understand(eid)


def test_an_identical_refetch_of_a_formal_document_skips(engine, tmp_path) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", {"/": ["Welcome."]})
    run = Run(tmp_path, pdf(engine, eid, "/price-list.pdf")[0])
    run.terms = TERMS
    run.understand(eid)
    run.assess(eid)
    pdf(engine, eid, "/price-list.pdf")
    assert "skipped 1" in run.understand(eid)
    assert "skipped 1" in run.assess(eid)
