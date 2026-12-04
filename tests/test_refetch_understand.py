"""SD-06: an identical re-crawl does not run ``landscape understand`` again."""

from __future__ import annotations

import json
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core import understand, understand_mapreduce
from core.assess import SILENT
from core.brief_store import EntityBriefRow
from core.chunk_store import ChunkRow, store_chunks
from core.chunking import Chunk
from core.digest import build_digest
from core.runs import WorkUnit
from core.snapshot_store import SnapshotRow
from tests import test_assess_staged as staged
from tests.test_refetch_fingerprint import fetch
from tests.test_understand import (  # noqa: F401 - engine is a fixture
    EXAMPLE_SCOPE,
    OFFERINGS,
    FakeLLM,
    briefs,
    engine,
    item,
    offerings,
    response,
    seed,
)
from tests.test_understand_mapreduce import MRFake, MRVerifier, note

PAGES = {
    "/": ["Welcome to the firm."],
    "/services/translation": [
        "Our price list is below.",
        "We translate and certify your documents ourselves.",
    ],
    "/about": ["Our sworn translators certify every page."],
}
SVC = PAGES["/services/translation"][1]
LONG: tuple[str, ...] = ()
MR = ("--path", "map-reduce")
PATHS = pytest.mark.parametrize("path", [LONG, MR], ids=["long", "map-reduce"])
VERIFY = pytest.mark.parametrize("verify", [True, False], ids=["verify", "no-verify"])


@pytest.fixture(autouse=True)
def _new_process() -> None:
    cli._STALE_WARNED.clear()
    cli._DIGEST_SHA.clear()


def url(path: str) -> str:
    return f"https://acme.example{path}"


def crawl(db: sa.Engine, eid: int, **changed: list[str]) -> None:
    """Every page fetched again, in the other order, so ids do not follow pages."""
    for path, texts in reversed(PAGES.items()):
        fetch(db, eid, url(path), changed.get(path.strip("/") or "home", texts))
    cli._DIGEST_SHA.clear()  # a later process


def site(db: sa.Engine) -> int:
    eid, _ = seed(db, "acme", {})
    crawl(db, eid)
    return eid


def chunk_id(db: sa.Engine, text: str) -> int:
    """The newest chunk with ``text``: the one of the current snapshot."""
    with Session(db) as session:
        cid = session.scalar(sa.select(sa.func.max(ChunkRow.id)).where(ChunkRow.text == text))
    assert cid is not None
    return int(cid)


class Confirming(MRVerifier):
    """Confirms every quote with a delivery marker, so the item passes the staged gate."""

    def complete(self, prompt: str, **kw: Any) -> Any:
        result = super().complete(prompt, **kw)
        for quote in result.parsed["quotes"]:
            quote["markers"] = ["first_person_action"]
        return result


class Models:
    """The extractor and verifier of one test; the extractor quotes the current ``SVC`` chunk."""

    def __init__(self, db: sa.Engine) -> None:
        self.db = db
        self.llm: Any = None
        self.prompts: list[str] = []

    def understand(self, eid: int, *args: str, verify: bool = True) -> str:
        answer = response([item([(chunk_id(self.db, SVC), SVC, ["first_person_action"])])])
        llm: Any = MRFake(answer) if "map-reduce" in args else FakeLLM(answer)
        verifier = Confirming("self")
        flags = args if verify else (*args, "--no-verify")
        with (
            mock.patch.object(cli, "_make_understand_llm", return_value=llm),
            mock.patch.object(cli, "_make_verify_llm", return_value=verifier),
        ):
            result = CliRunner().invoke(
                cli.app,
                ["understand", "--scope", str(EXAMPLE_SCOPE), "--entity", str(eid), *flags],
            )
        assert result.exit_code == 0, result.output
        self.llm = llm
        self.prompts = [
            *(llm.map_prompts + llm.reduce_prompts if "map-reduce" in args else llm.prompts),
            *verifier.prompts,
        ]
        return result.output


def assess(eid: int, *args: str) -> tuple[str, list[str]]:
    llm = staged.FakeLLM({"status": SILENT, "quotes": [], "rationale": "None."})
    flags = ("--entity", str(eid), "--criterion", "iso17100", *staged.BARE_STAGED, *args)
    result = staged.invoke(llm, staged.FakeLLM({}), *flags)
    assert result.exit_code == 0, result.output
    return result.output, llm.prompts


def to_old_key(db: sa.Engine, eid: int, path: tuple[str, ...], verify: bool) -> None:
    """Store the done unit as a database from before SD-06 has it: digest ``sha256`` in the key."""
    old = (understand_mapreduce if path else understand).cache_hash(
        eid,
        build_digest(db, eid).sha256,
        understand.offering_hash(OFFERINGS),
        FakeLLM.model,
        verifier_model=MRVerifier.model if verify else None,
    )
    with Session(db) as session, session.begin():
        session.execute(
            sa.update(WorkUnit).where(WorkUnit.stage == understand.STAGE).values(input_hash=old)
        )


@PATHS
@VERIFY
def test_identical_refetch_makes_no_call(engine, path, verify) -> None:  # noqa: F811
    eid = site(engine)
    models = Models(engine)
    models.understand(eid, *path, verify=verify)
    assert len(models.prompts) == (4 if path else 1) + verify
    assert len(assess(eid)[1]) == 1
    crawl(engine, eid)
    again = models.understand(eid, *path, verify=verify)
    assert models.prompts == [] and "understood 0 skipped 1" in again
    assert "cost planned 0.0000 USD" in again
    assert len(briefs(engine)) == 1
    output, prompts = assess(eid)
    assert prompts == [] and "skipped 1" in output and "stale" not in output


@PATHS
def test_changed_text_makes_the_calls_again(engine, path) -> None:  # noqa: F811
    eid = site(engine)
    models = Models(engine)
    models.understand(eid, *path)
    crawl(engine, eid, about=["A larger team."])
    assert "understood 1 skipped 0" in models.understand(eid, *path)
    assert len(briefs(engine)) == 2
    # map-reduce: one changed page, the merge and the verifier; the other notes are reused
    assert len(models.prompts) == (3 if path else 2)


@PATHS
@VERIFY
def test_old_database_with_the_same_text_makes_no_call(engine, path, verify) -> None:  # noqa: F811
    eid = site(engine)
    models = Models(engine)
    models.understand(eid, *path, verify=verify)
    to_old_key(engine, eid, path, verify)
    for _ in range(3):  # not crawled since, then crawled once and twice
        assert "skipped 1" in models.understand(eid, *path, verify=verify)
        assert models.prompts == []
        crawl(engine, eid)
    assert len(briefs(engine)) == 1
    models.understand(eid, *path, verify=not verify)
    assert models.prompts  # the done unit stands for its own options only


def test_old_database_with_changed_text_makes_the_call(engine) -> None:  # noqa: F811
    eid = site(engine)
    models = Models(engine)
    models.understand(eid)
    to_old_key(engine, eid, LONG, True)
    crawl(engine, eid, about=["A larger team."])
    assert "understood 1" in models.understand(eid)


@PATHS
@pytest.mark.parametrize("old", [False, True], ids=["new-key", "old-key"])
def test_text_that_went_back_runs_again_once(engine, path, old) -> None:  # noqa: F811
    """A, B, A: the unit of A is done, but the stored brief is from B."""
    eid = site(engine)
    models = Models(engine)
    models.understand(eid, *path)
    if old:
        to_old_key(engine, eid, path, True)
    crawl(engine, eid, about=["A larger team."])
    models.understand(eid, *path)
    crawl(engine, eid)
    assert "understood 1 skipped 0" in models.understand(eid, *path)
    assert [b.digest_sha256 for b in briefs(engine)][2:] == [build_digest(engine, eid).sha256]
    crawl(engine, eid)
    assert "skipped 1" in models.understand(eid, *path)
    assert len(briefs(engine)) == 3


def test_budget_refusal_leaves_the_reverted_unit_owed(engine, monkeypatch) -> None:  # noqa: F811
    """The pre-flight prices the call a reverted text owes, and writes nothing."""
    eid = site(engine)
    models = Models(engine)
    models.understand(eid)
    crawl(engine, eid, about=["A larger team."])
    models.understand(eid)
    crawl(engine, eid)
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "0.0001")
    with pytest.raises(AssertionError, match="budget"):
        models.understand(eid)
    with Session(engine) as session:
        assert set(session.scalars(sa.select(WorkUnit.status))) == {"done"}
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "5")
    assert "understood 1" in models.understand(eid)


@pytest.mark.parametrize("other", [("--no-verify",), ("--cap", "150")], ids=["verifier", "cap"])
def test_an_option_set_back_still_skips(engine, other) -> None:  # noqa: F811
    eid = site(engine)
    models = Models(engine)
    models.understand(eid)
    models.understand(eid, *other)
    assert len(briefs(engine)) == 2
    crawl(engine, eid)
    assert "skipped 1" in models.understand(eid)
    assert "skipped 1" in models.understand(eid, *other)


def test_same_text_chunked_again_in_place_runs_again(engine) -> None:  # noqa: F811
    """The chunks the brief quotes are gone and assess calls it stale, so it is built again."""
    eid = site(engine)
    models = Models(engine)
    models.understand(eid)
    with Session(engine) as session:
        snaps = session.execute(sa.select(SnapshotRow.id, SnapshotRow.final_url)).all()
    filler = fetch(engine, seed(engine, "other", {})[0], "https://other.example/", ["Other."])
    assert filler  # takes the next ids, so SQLite does not hand the old ones out again
    for sid, final_url in snaps:
        texts = PAGES[final_url.removeprefix("https://acme.example")]
        store_chunks(
            engine, sid, [Chunk(i, t, None, ("S",), 0, len(t)) for i, t in enumerate(texts)]
        )
    assert "understood 1" in models.understand(eid)
    assert "skipped 1" in models.understand(eid)


def test_at_most_one_more_digest_per_entity(engine) -> None:  # noqa: F811
    eid = site(engine)
    models = Models(engine)
    models.understand(eid)
    crawl(engine, eid)
    with (
        mock.patch.object(cli, "build_digest", wraps=cli.build_digest) as today,
        mock.patch("core.digest.build_digest", wraps=build_digest) as then,
    ):
        models.understand(eid)
    assert (today.call_count, then.call_count) == (2, 1)  # pre-flight and run, as before; one more


@PATHS
def test_quotes_of_a_kept_brief_still_resolve(engine, path) -> None:  # noqa: F811
    eid = site(engine)
    models = Models(engine)
    models.understand(eid, *path)
    quoted = chunk_id(engine, SVC)
    crawl(engine, eid)
    models.understand(eid, *path)
    assert chunk_id(engine, SVC) != quoted
    [row] = offerings(engine, eid)
    [quote] = json.loads(row.markers_json)
    with Session(engine) as session:
        chunk = session.get(ChunkRow, quote["chunk_id"])
        assert chunk is not None and chunk.id == quoted and quote["quote"] in chunk.text
        assert session.scalar(sa.select(sa.func.count()).select_from(EntityBriefRow)) == 1
    # A unit not done yet still gets the inventory quote's chunk, first and once.
    _, [prompt] = assess(eid)
    assert f"[chunk {quoted}]" in prompt and prompt.count(SVC) == 1
    assert prompt.index("[chunk ") == prompt.index(f"[chunk {quoted}]")


def test_reused_page_notes_cite_the_current_chunks(engine) -> None:  # noqa: F811
    """Notes hold a chunk's place in its page; the merge call sees the ids of today."""

    class Noting(MRFake):
        def complete(self, prompt: str, **kw: Any) -> Any:
            result = super().complete(prompt, **kw)
            if prompt.startswith("Read one page") and SVC in prompt:
                cand = item([(chunk_id(engine, SVC), SVC, []), (999999, "Made up.", [])])
                return mock.Mock(parsed=note([cand]))
            return result

    eid = site(engine)

    def run(llm: MRFake) -> Any:
        d = build_digest(engine, eid)
        return understand_mapreduce.understand_entity_mapreduce(
            engine, llm, 1, d, OFFERINGS, "o", llm.model
        )

    run(Noting(response([])))
    old = chunk_id(engine, SVC)
    crawl(engine, eid, about=["A larger team."])
    second = Noting(response([]))
    result = run(second)
    assert (result.map_calls, result.cached_pages) == (1, 2)
    [merge] = second.reduce_prompts
    assert f'"chunk_id": {chunk_id(engine, SVC)},' in merge
    assert f'"chunk_id": {old},' not in merge and '"chunk_id": -1,' in merge


def test_content_hash_changes_with_text_page_and_order(engine) -> None:  # noqa: F811
    eid = site(engine)
    seen = [build_digest(engine, eid).content_sha256]
    crawl(engine, eid)
    assert build_digest(engine, eid).content_sha256 == seen[0]
    svc = PAGES["/services/translation"]
    crawl(engine, eid, about=["A larger team."])
    seen.append(build_digest(engine, eid).content_sha256)
    crawl(engine, eid, **{"services/translation": svc[::-1]})  # chunk order
    seen.append(build_digest(engine, eid).content_sha256)
    crawl(engine, eid, home=PAGES["/about"], about=PAGES["/"])  # two pages swap their text
    seen.append(build_digest(engine, eid).content_sha256)
    crawl(engine, eid)
    fetch(engine, eid, url("/new"), ["A new page."])
    seen.append(build_digest(engine, eid).content_sha256)
    assert len(set(seen)) == len(seen)
