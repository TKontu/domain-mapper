"""``rechunk --keep-answers`` (REPARSE-722): citations move, unchanged chunks stay. Offline.

SQLite by default; ``TEST_DATABASE_URL`` names an empty scratch database of another kind.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from typer.testing import CliRunner

import core.attribute_store  # noqa: F401 - registers attribute_value for create_all
from adapters.blob_store import FilesystemBlobStore
from app import cli
from core.assessment_store import AssessmentRetrievalRow, AssessmentRow, EvidenceRow
from core.brief_store import EntityBriefRow, OfferingRow
from core.chunk_store import ChunkRow
from core.chunking import Chunk
from core.digest import build_digest
from core.entity_store import Entity
from core.presence_store import MarketPresenceRow
from core.rechunk import RechunkResult, rechunk_keeping_answers
from core.runs import Base, Run, create_all
from core.snapshot_store import SnapshotRow

SCOPE = Path(__file__).resolve().parents[1] / "scopes" / "_example"
MODEL = "invented-model"
Parse = list[tuple[str, tuple[str, ...]]]


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    eng = create_engine(os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path}/dm.sqlite")
    Base.metadata.drop_all(eng)
    create_all(eng)
    with Session(eng) as session, session.begin():
        session.add(Run(id=1, stage="assess", status="finished"))
        for entity_id in (1, 2):
            session.add(
                Entity(
                    id=entity_id,
                    scope_id="example",
                    name=f"E{entity_id}",
                    primary_domain=f"e{entity_id}.test",
                    status="unscreened",
                )
            )
        session.flush()
        session.add(
            AssessmentRow(
                id=1,
                entity_id=1,
                criterion_id="c",
                status="silent",
                rationale="",
                rubric_version="1",
                extractor_model="m",
                verifier_model="m",
                decided_by="auto",
                route_kind="accept",
                run_id=1,
            )
        )
    yield eng
    eng.dispose()


def add_page(
    engine: Engine, path: str, texts: Parse, *, entity_id: int = 1, vectors: bool = True
) -> tuple[int, list[int]]:
    """One stored snapshot (its digest is its path) with these chunks; its id and chunk ids."""
    url = f"https://e{entity_id}.test{path}"
    with Session(engine) as session, session.begin():
        snap = SnapshotRow(
            entity_id=entity_id,
            url=url,
            final_url=url,
            content_type="text/html",
            sha256=path,
            fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
            source_kind="web",
        )
        session.add(snap)
        session.flush()
        rows = [
            ChunkRow(
                snapshot_id=snap.id,
                seq=i,
                text=text,
                heading_path=list(heading),
                char_start=0,
                char_end=len(text),
                embedding=[float(i), 1.0] if vectors else None,
                embedding_model=MODEL if vectors else None,
            )
            for i, (text, heading) in enumerate(texts)
        ]
        session.add_all(rows)
        session.flush()
        return snap.id, [r.id for r in rows]


def cite(engine: Engine, chunk_id: int, quote: str) -> int:
    with Session(engine) as session, session.begin():
        row = EvidenceRow(assessment_id=1, chunk_id=chunk_id, quote=quote, grounded=True)
        session.add(row)
        session.flush()
        return row.id


def retrieve(engine: Engine, *chunk_ids: int) -> None:
    with Session(engine) as session, session.begin():
        for rank, chunk_id in enumerate(chunk_ids):
            session.add(AssessmentRetrievalRow(assessment_id=1, rank=rank, chunk_id=chunk_id))


def reparse(
    engine: Engine, parses: dict[str, Parse | None], *, entity_id: int = 1, dry_run: bool = False
) -> RechunkResult:
    """Run with ``parses`` as the new parse per page; ``None`` is a body the parser rejects."""

    def chunk(body: bytes, content_type: str, url: str) -> Iterator[Chunk] | None:
        parse = parses[body.decode()]
        if parse is None:
            return None
        return (Chunk(i, t, None, h, i, i + len(t)) for i, (t, h) in enumerate(parse))

    return rechunk_keeping_answers(
        engine,
        entity_id,
        read_raw=lambda digest: digest.encode() if digest in parses else None,
        chunk=chunk,
        dry_run=dry_run,
    )


def dump(engine: Engine) -> dict[str, list[Any]]:
    with engine.connect() as conn:
        return {
            t.name: [
                tuple(map(str, r)) for r in conn.execute(sa.select(t).order_by(*t.primary_key))
            ]
            for t in Base.metadata.sorted_tables
        }


def chunks(engine: Engine, snapshot_id: int) -> list[tuple[int, int, str]]:
    stmt = (
        sa.select(ChunkRow.seq, ChunkRow.id, ChunkRow.text)
        .where(ChunkRow.snapshot_id == snapshot_id)
        .order_by(ChunkRow.seq)
    )
    with engine.connect() as conn:
        return [(s, i, t) for s, i, t in conn.execute(stmt)]


def cited(engine: Engine, evidence_id: int) -> tuple[int, str]:
    """The chunk (id, text) that the evidence row points to; fails when it is gone."""
    with Session(engine) as session:
        chunk_id = session.get_one(EvidenceRow, evidence_id).chunk_id
        return chunk_id, session.get_one(ChunkRow, chunk_id).text


def test_unchanged_chunk_keeps_row_vector_and_references(engine: Engine) -> None:
    """Only the text is embedded, so a new heading path or place keeps the vector too."""
    sid, (a, b) = add_page(engine, "/", [("Alpha text.", ("Old",)), ("Beta text.", ())])
    evidence = cite(engine, b, "Beta")
    retrieve(engine, b, a)
    r = reparse(engine, {"/": [("Intro.", ()), ("Beta text.", ("New",)), ("Alpha text.", ())]})
    assert [(s, t) for s, _, t in chunks(engine, sid)] == [
        (0, "Intro."),
        (1, "Beta text."),
        (2, "Alpha text."),
    ]
    assert [i for _, i, _ in chunks(engine, sid)][1:] == [b, a]
    assert cited(engine, evidence) == (b, "Beta text.")
    with Session(engine) as session:
        row = session.get_one(ChunkRow, b)
        assert (row.embedding, row.embedding_model) == ([1.0, 1.0], MODEL)
        assert (row.heading_path, row.char_start) == (["New"], 1)
        assert session.get_one(SnapshotRow, sid).parsed_chunks == 3
    assert (r.unchanged, r.vectors_reused, r.to_embed) == (2, 2, 1)
    assert (r.citations_in_place, r.citations_moved, r.citations_kept) == (1, 0, [])
    assert (r.retrieval_in_place, r.retrieval_moved, r.retrieval_kept) == (2, 0, 0)


def test_equal_texts_are_matched_by_heading_then_order(engine: Engine) -> None:
    sid, (a, b) = add_page(engine, "/", [("Same.", ("One",)), ("Same.", ("Two",))])
    reparse(engine, {"/": [("Same.", ("Two",)), ("Same.", ("Three",))]})
    assert [i for _, i, _ in chunks(engine, sid)] == [b, a]


def test_citation_moves_to_the_chunk_with_its_quote(engine: Engine) -> None:
    sid, (old,) = add_page(engine, "/", [("We lease tools. We repair mowers.", ("Services",))])
    one, two = cite(engine, old, "We lease tools."), cite(engine, old, "We repair mowers.")
    r = reparse(engine, {"/": [("We lease tools.", ()), ("We repair mowers. Daily.", ())]})
    assert cited(engine, one)[1] == "We lease tools."
    assert cited(engine, two)[1] == "We repair mowers. Daily."
    assert len(chunks(engine, sid)) == 2  # nothing needs the old chunk any more
    assert (r.citations_moved, r.kept_chunks, r.vectors_reused, r.to_embed) == (2, 0, 0, 2)


def test_more_than_one_chunk_with_the_quote(engine: Engine) -> None:
    """The first with the old heading path, else the first in page order; only on its own page."""
    add_page(engine, "/other", [("Spare parts.", ("Parts",))])
    sid, (a, b) = add_page(
        engine, "/", [("Parts: spare parts and oil.", ("Parts",)), ("Menu, oil, fuel.", ("X",))]
    )
    heading, order = cite(engine, a, "oil"), cite(engine, b, "oil")
    new: Parse = [("No.", ()), ("oil 1", ("A",)), ("oil 2", ("Parts",)), ("oil 3", ("Parts",))]
    reparse(engine, {"/": new, "/other": [("oil 0", ("Parts",))]})
    assert cited(engine, heading)[1] == "oil 2"
    assert cited(engine, order)[1] == "oil 1"


def test_citation_without_a_new_chunk_stays_on_the_old_one(engine: Engine) -> None:
    sid, (a, b) = add_page(engine, "/", [("Gone sentence. Rest.", ()), ("Beta.", ())])
    evidence, empty = cite(engine, a, "Gone sentence."), cite(engine, a, "")
    r = reparse(engine, {"/": [("Rest.", ()), ("Beta.", ())]})
    assert cited(engine, evidence) == (a, "Gone sentence. Rest.")
    assert chunks(engine, sid)[2] == (2, a, "Gone sentence. Rest.")  # behind the new parse
    assert r.citations_kept == [f"evidence {evidence} chunk {a}", f"evidence {empty} chunk {a}"]
    assert (r.chunks_after, r.kept_chunks, r.to_embed) == (3, 1, 1)
    assert "Gone" not in build_digest(engine, 1).text
    # A later parse that gives the text again makes it a present chunk again.
    reparse(engine, {"/": [("Gone sentence. Rest.", ()), ("Beta.", ())]})
    assert [i for _, i, _ in chunks(engine, sid)] == [a, b]
    assert "Gone" in build_digest(engine, 1).text


def test_kept_chunk_goes_when_nothing_needs_it(engine: Engine) -> None:
    sid, (a,) = add_page(engine, "/", [("Gone.", ())])
    cite(engine, a, "Gone.")
    reparse(engine, {"/": [("New.", ())]})
    with Session(engine) as session, session.begin():
        session.execute(sa.delete(EvidenceRow))
    reparse(engine, {"/": [("New.", ())]})
    assert [t for _, _, t in chunks(engine, sid)] == ["New."]


def test_retrieval_row_moves_only_to_the_same_text(engine: Engine) -> None:
    """It says what the model was shown, so a longer chunk with that text is not the same."""
    sid, (a, b, c) = add_page(engine, "/", [("Same.", ()), ("Same.", ()), ("Short.", ())])
    retrieve(engine, a, b, c)
    r = reparse(engine, {"/": [("Same.", ()), ("Short. And more.", ())]})
    with Session(engine) as session:
        held = session.scalars(
            sa.select(AssessmentRetrievalRow.chunk_id).order_by(AssessmentRetrievalRow.rank)
        ).all()
    assert held == [a, a, c]
    assert [i for _, i, _ in chunks(engine, sid)][2:] == [c]
    assert (r.retrieval_in_place, r.retrieval_moved, r.retrieval_kept) == (1, 1, 1)


def add_profile(engine: Engine, entity_id: int, quotes: list[dict[str, Any]]) -> None:
    with Session(engine) as session, session.begin():
        brief = EntityBriefRow(
            entity_id=entity_id,
            digest_sha256="d",
            summary="s",
            roles_json=json.dumps([{"role": "lessor", "method": "exact"} | quotes[0]]),
            coverage_json="{}",
            path="long",
            model="m",
            prompt_version="1",
            run_id=1,
        )
        session.add(brief)
        session.flush()
        session.add(
            OfferingRow(
                entity_brief_id=brief.id,
                entity_id=entity_id,
                offering_id="o",
                label="Länge",
                relation="unclear",
                confidence="low",
                markers_json=json.dumps(quotes),
                verifier_json=json.dumps([q | {"verdict": "self"} for q in quotes]),
            )
        )


def profile(engine: Engine) -> list[Any]:
    with Session(engine) as session:
        roles = [json.loads(x) for x in session.scalars(sa.select(EntityBriefRow.roles_json))]
        rows = session.execute(sa.select(OfferingRow.markers_json, OfferingRow.verifier_json))
        return roles + [json.loads(x) for row in rows for x in row]


def test_profile_citations_move_and_nothing_else_changes(engine: Engine) -> None:
    sid, (a, b) = add_page(engine, "/", [("Leasing: käyttö. Rest.", ()), ("Beta.", ())])
    moves = {"chunk_id": a, "quote": "käyttö.", "markers": ["x"]}
    stays = {"chunk_id": a, "quote": "Leasing: käyttö. R", "markers": []}
    foreign = {"chunk_id": 999, "quote": "Beta.", "markers": []}
    add_profile(engine, 1, [moves, stays, foreign])
    before = profile(engine)
    r = reparse(engine, {"/": [("Leasing.", ()), ("käyttö. Rest.", ()), ("Beta.", ())]})
    new = chunks(engine, sid)[1][1]
    after = profile(engine)
    assert new not in (a, b) and after != before
    text = json.dumps(before)
    wanted = json.loads(text)
    for citation in (wanted[0][0], wanted[1][0], wanted[2][0]):
        citation["chunk_id"] = new
    assert after == wanted
    assert (r.citations_moved, len(r.citations_kept)) == (3, 2)
    assert chunks(engine, sid)[3][1] == a
    assert r.citations_kept[0].startswith("offering.markers_json ")


def test_profile_of_a_merged_entity_moves_with_the_pages(engine: Engine) -> None:
    """A merge moves the pages to the target; the old profile stays on the source."""
    sid, (a,) = add_page(engine, "/", [("Alpha. Beta.", ())])
    add_profile(engine, 2, [{"chunk_id": a, "quote": "Beta."}])
    with Session(engine) as session, session.begin():
        session.get_one(Entity, 2).merged_into = 1
    reparse(engine, {"/": [("Alpha.", ()), ("Beta.", ())]})
    assert profile(engine)[0][0]["chunk_id"] == chunks(engine, sid)[1][1]


def test_presence_row_follows_the_rule_without_a_quote(engine: Engine) -> None:
    _, (a, b, c) = add_page(engine, "/", [("Same.", ()), ("Same.", ()), ("In Finland.", ())])
    with Session(engine) as session, session.begin():
        for country, chunk_id in (("SE", b), ("FI", c)):
            session.add(
                MarketPresenceRow(
                    entity_id=1, country=country, presence_type="offers_in", evidence_id=chunk_id
                )
            )
    r = reparse(engine, {"/": [("Same.", ()), ("We work in Finland.", ())]})
    with Session(engine) as session:
        held = {
            row.country: row.evidence_id for row in session.scalars(sa.select(MarketPresenceRow))
        }
    assert held == {"SE": a, "FI": c}
    assert (r.citations_moved, len(r.citations_kept)) == (1, 1)


NOTICE = "We use cookies on this site."


def test_boilerplate_removal_spares_cited_chunks(engine: Engine) -> None:
    """The repeat goes from each page but the first and the pages where something cites it."""
    old = {p: add_page(engine, p, [(f"{NOTICE} Page {p}.", ())]) for p in ("/a", "/b", "/c", "/d")}
    evidence = cite(engine, old["/b"][1][0], NOTICE)
    add_profile(engine, 1, [{"chunk_id": old["/c"][1][0], "quote": NOTICE}])
    r = reparse(engine, {p: [(NOTICE, ()), (f"Page {p}.", ())] for p in old})
    left = {p: [t for _, _, t in chunks(engine, old[p][0])] for p in old}
    assert [NOTICE in left[p] for p in old] == [True, True, True, False]
    assert cited(engine, evidence)[1] == NOTICE
    assert profile(engine)[0][0]["chunk_id"] == chunks(engine, old["/c"][0])[0][1]
    assert r.stripped == 1


def test_kept_old_chunk_is_not_the_copy_that_stays(engine: Engine) -> None:
    """The strip keeps the lowest id of a repeat; a kept old chunk has one, but no search reads it."""
    notice = f"{NOTICE} " * 5  # long: its heading path is not looked at
    _, (a,) = add_page(engine, "/a", [(notice, ())])
    others = [add_page(engine, p, [("Old.", ())])[0] for p in ("/b", "/c")]
    cite(engine, a, f"{NOTICE}  {NOTICE}")  # two spaces: the same text to the strip, not a quote
    spaced = notice.replace(" We", "  We")
    with Session(engine) as session, session.begin():
        session.get_one(ChunkRow, a).text = spaced
    reparse(engine, {p: [(notice, ()), (f"Page {p}.", ())] for p in ("/a", "/b", "/c")})
    assert notice in build_digest(engine, 1).text
    assert all(len(chunks(engine, sid)) == 1 for sid in others)


def world(engine: Engine) -> dict[str, Parse | None]:
    """Three pages with every kind of reference, and their new parse."""
    _, (a, b) = add_page(engine, "/a", [(f"{NOTICE} Alpha. Gone.", ("H",)), ("Same a.", ())])
    _, (c, _) = add_page(engine, "/b", [(f"{NOTICE} Beta.", ()), ("Same b.", ())])
    _, (d,) = add_page(engine, "/c", [("Gamma. Delta.", ())])
    _, (e,) = add_page(engine, "/pdf", [("Rejected body.", ())])
    for chunk_id, quote in ((a, "Alpha."), (a, "Gone."), (b, "Same"), (c, "Beta."), (d, "Delta.")):
        cite(engine, chunk_id, quote)
    cite(engine, e, "Rejected")
    retrieve(engine, a, b, d)
    add_profile(engine, 1, [{"chunk_id": a, "quote": "Alpha."}, {"chunk_id": d, "quote": "Gamma."}])
    return {
        "/a": [(NOTICE, ()), ("Alpha.", ("H",)), ("Same a.", ("H",))],
        "/b": [(NOTICE, ()), ("Beta.", ()), ("Same b.", ())],
        "/c": [(NOTICE, ()), ("Gamma.", ()), ("Delta.", ())],
        "/pdf": None,
    }


def test_second_run_changes_nothing(engine: Engine) -> None:
    parses = world(engine)
    first = reparse(engine, parses)
    assert first.citations_moved and first.citations_kept and first.stripped
    before = dump(engine)
    second = reparse(engine, parses)
    assert dump(engine) == before
    assert second.citations_moved == second.retrieval_moved == 0
    assert second.citations_kept == first.citations_kept


def test_dry_run_gives_the_counts_of_the_run_and_writes_nothing(engine: Engine) -> None:
    parses = world(engine)
    before = dump(engine)
    planned = reparse(engine, parses, dry_run=True)
    assert dump(engine) == before
    assert reparse(engine, parses) == planned


def test_a_stop_in_the_middle_leaves_the_store_as_it_was(engine: Engine) -> None:
    parses = world(engine)
    before = dump(engine)

    def broken(path: str) -> bytes | None:
        if path == "/c":
            raise KeyboardInterrupt
        return path.encode()

    with pytest.raises(KeyboardInterrupt):
        rechunk_keeping_answers(
            engine,
            1,
            read_raw=broken,
            chunk=lambda body, _type, _url: iter([Chunk(0, body.decode(), None, (), 0, 2)]),
        )
    assert dump(engine) == before
    reparse(engine, parses)
    assert "Alpha." in {t for _, _, t in chunks(engine, 1)}


def test_no_reference_is_left_to_an_id_that_can_come_back(engine: Engine) -> None:
    """SQLite gives the id of a deleted last row to the next new row."""
    sid, (a, b) = add_page(engine, "/", [("Alpha.", ()), ("Beta. Gamma.", ())])
    evidence = cite(engine, b, "Gamma.")
    add_profile(engine, 1, [{"chunk_id": b, "quote": "Beta."}])
    reparse(engine, {"/": [("Alpha. Beta. Gamma.", ())]})
    ((_, new, _),) = chunks(engine, sid)
    assert new > b
    _, later = add_page(engine, "/later", [(f"Other {i}.", ()) for i in range(3)], entity_id=2)
    assert cited(engine, evidence) == (new, "Alpha. Beta. Gamma.")
    assert profile(engine)[0][0]["chunk_id"] == new and new not in later


def test_page_that_parses_to_nothing_keeps_what_is_cited(engine: Engine) -> None:
    sid, (a, _) = add_page(engine, "/", [("Alpha.", ()), ("Beta.", ())])
    evidence = cite(engine, a, "Alpha.")
    reparse(engine, {"/": []})
    assert chunks(engine, sid) == [(0, a, "Alpha.")]
    assert cited(engine, evidence)[0] == a
    assert "Alpha" not in build_digest(engine, 1).text


HTML = (
    b"<html><body><h1>Tools</h1><p>" + b"We lease garden tools to towns. " * 40 + b"</p>"
    b"<h2>Repair</h2><p>" + b"Our crews repair mowers in spring. " * 40 + b"</p></body></html>"
)


def test_command_moves_citations_only_with_the_option(
    engine: Engine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DM_DATABASE_URL", engine.url.render_as_string(hide_password=False))
    monkeypatch.setenv("RAW_STORE_DIR", str(tmp_path / "raw"))
    monkeypatch.delenv("MINERU_URL", raising=False)
    digest = FilesystemBlobStore(tmp_path / "raw").put(HTML)
    sid, (a, b) = add_page(engine, "/", [("We lease garden tools", ()), ("Lost words.", ())])
    with Session(engine) as session, session.begin():
        session.get_one(SnapshotRow, sid).sha256 = digest
    moved, kept = cite(engine, a, "lease garden tools"), cite(engine, b, "Lost words.")

    def run(*args: str) -> Any:
        command = ["rechunk", "--scope", str(SCOPE), "--entity", "1", *args]
        return CliRunner().invoke(cli.app, command)

    before = dump(engine)
    refused = run()
    assert refused.exit_code == 1 and "entity 1 refused: 2 referenced chunks" in refused.output
    dry = run("--keep-answers", "--dry-run")
    assert dump(engine) == before
    result = run("--keep-answers")
    assert result.exit_code == 0, result.output
    assert dry.output == "dry-run: no writes\n" + result.output
    assert cited(engine, moved)[0] != a and cited(engine, kept)[0] == b
    assert f"entity 1 citation kept on old chunk: evidence {kept} chunk {b}" in result.output
    counts = "citations_in_place 0 citations_moved 1 citations_kept 1 retrieval_in_place 0"
    assert f"entity 1 {counts}" in result.output and f"total {counts}" in result.output
