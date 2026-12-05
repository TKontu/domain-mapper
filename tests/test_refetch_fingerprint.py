"""SD-04: an identical re-crawl does not re-run assess or attributes-extract units."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app import cli
from core.assess import SILENT
from core.chunk_store import ChunkRow, store_chunks
from core.chunking import Chunk
from core.digest import build_digest
from core.runs import WorkUnit
from core.snapshot_store import SnapshotRow
from tests import test_cli_assess as flat
from tests import test_cli_attributes_extract as attrs
from tests.test_assess_staged import BARE_STAGED, FakeLLM, invoke, offering
from tests.test_brief_staleness import CURRENT, _store
from tests.test_cli_assess import assessments, engine, seed  # noqa: F401

HOME = "https://acme.example/"
ABOUT = "https://acme.example/about"
TEXTS = ["Our general terms and conditions are published here.", "We translate documents."]
ABOUT_TEXTS = ["About us: a team of linguists."]


@pytest.fixture(autouse=True)
def _no_warned_briefs() -> None:
    """One warning per brief id and process; ids repeat across test databases."""
    cli._STALE_WARNED.clear()


def fetch(
    db: sa.Engine,
    eid: int,
    url: str,
    texts: Sequence[str],
    *,
    heading: str = "S",
    at: datetime | None = None,
) -> int:
    """One more snapshot of ``url`` with another raw body, as a re-crawl stores it."""
    with Session(db) as session, session.begin():
        snap = SnapshotRow(
            entity_id=eid,
            url=url,
            final_url=url,
            content_type="text/html",
            sha256="2" * 64,
            fetched_at=at or datetime.now(UTC),
            source_kind="web",
        )
        session.add(snap)
        session.flush()
        sid = snap.id
    store_chunks(
        db,
        sid,
        [Chunk(i, t, None, (heading,), 0, len(t)) for i, t in enumerate(texts)],
    )
    return sid


def site(db: sa.Engine) -> int:
    eid, _ = seed(db, "acme", TEXTS)
    fetch(db, eid, ABOUT, ABOUT_TEXTS)
    return eid


def refetch(db: sa.Engine, eid: int) -> None:
    """Every page again with the same text, in the other order, so ids do not follow pages."""
    fetch(db, eid, ABOUT, ABOUT_TEXTS)
    fetch(db, eid, HOME, TEXTS)
    cli._DIGEST_SHA.clear()  # a later process


def fingerprint(db: sa.Engine, eid: int) -> str | None:
    return cli._chunk_fingerprints(db, [eid]).get(eid)


def test_identical_refetch_keeps_the_fingerprint(engine) -> None:  # noqa: F811
    eid = site(engine)
    before = fingerprint(engine, eid)
    refetch(engine, eid)
    assert before and fingerprint(engine, eid) == before


def test_changed_content_changes_the_fingerprint(engine) -> None:  # noqa: F811
    eid = site(engine)
    seen = [fingerprint(engine, eid)]
    fetch(engine, eid, ABOUT, ["About us: a larger team."])  # changed text
    seen.append(fingerprint(engine, eid))
    fetch(engine, eid, "https://acme.example/new", ["A new page."])  # added page
    seen.append(fingerprint(engine, eid))
    fetch(engine, eid, HOME, TEXTS[:1])  # removed chunk
    seen.append(fingerprint(engine, eid))
    fetch(engine, eid, HOME, TEXTS[:1], heading="Other")  # the heading is shown to the model
    seen.append(fingerprint(engine, eid))
    assert len(set(seen)) == len(seen)


def test_two_pages_that_swap_their_text_change_the_fingerprint(engine) -> None:  # noqa: F811
    eid = site(engine)
    before = fingerprint(engine, eid)
    fetch(engine, eid, HOME, ABOUT_TEXTS)
    fetch(engine, eid, ABOUT, TEXTS)
    assert fingerprint(engine, eid) != before


def test_superseded_snapshot_with_other_text_does_not_count(engine) -> None:  # noqa: F811
    eid = site(engine)
    before = fingerprint(engine, eid)
    fetch(engine, eid, HOME, ["Old words."], at=datetime.now(UTC) - timedelta(days=30))
    assert fingerprint(engine, eid) == before


def test_text_edited_in_place_changes_the_fingerprint(engine) -> None:  # noqa: F811
    eid = site(engine)
    before = fingerprint(engine, eid)
    with Session(engine) as session, session.begin():
        session.execute(
            sa.update(ChunkRow).where(ChunkRow.text == TEXTS[1]).values(text="We edit documents.")
        )
    assert fingerprint(engine, eid) != before


def test_entity_without_current_chunks_is_absent(engine) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", TEXTS)
    other, _ = seed(engine, "other", ["Other text."])
    sid = fetch(engine, eid, HOME, ["Repeated footer."])
    with Session(engine) as session, session.begin():  # the boilerplate strip emptied the page
        session.execute(sa.delete(ChunkRow).where(ChunkRow.snapshot_id == sid))
    assert set(cli._chunk_fingerprints(engine, [eid, other])) == {other}


def test_flat_assess_skips_after_identical_refetch(engine) -> None:  # noqa: F811
    eid = site(engine)
    llm = flat.FakeLLM({"status": SILENT, "quotes": [], "rationale": "None."})
    args = ("--entity", str(eid), "--criterion", flat.CRIT)
    assert flat.invoke(llm, *args).exit_code == 0
    calls = len(llm.prompts)
    refetch(engine, eid)
    again = flat.invoke(llm, *args)
    assert again.exit_code == 0 and "skipped 1" in again.output
    assert calls == 1 and len(llm.prompts) == calls
    assert len(assessments(engine)) == 1


@pytest.mark.parametrize("in_inventory", [True, False])
def test_staged_assess_skips_after_identical_refetch(engine, in_inventory) -> None:  # noqa: F811
    """Without the offering in the inventory, a brief read as stale would open the gate."""
    eid = site(engine)
    with Session(engine) as session:
        cid = session.scalar(sa.select(sa.func.min(ChunkRow.id)))
    _store(engine, eid, [offering(cid)] if in_inventory else [], CURRENT)
    llm = FakeLLM({"status": SILENT, "quotes": [], "rationale": "None."})
    args = ("--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED)
    assert invoke(llm, FakeLLM({}), *args).exit_code == 0
    calls = len(llm.prompts)
    assert calls == int(in_inventory)
    refetch(engine, eid)
    again = invoke(llm, FakeLLM({}), *args)
    assert again.exit_code == 0 and "skipped 1" in again.output
    assert len(llm.prompts) == calls
    assert "digest mismatch" not in again.output


def test_staged_batch_skips_after_identical_refetch(engine) -> None:  # noqa: F811
    eid = site(engine)
    _store(engine, eid, [], CURRENT)
    args = ("--entity", str(eid), "--batch", *BARE_STAGED)
    llm = FakeLLM({"results": []})
    assert "criterion iso17100 status silent" in invoke(llm, FakeLLM({}), *args).output
    with Session(engine) as session:
        before = {(u.unit_key, u.input_hash) for u in session.scalars(sa.select(WorkUnit))}
    refetch(engine, eid)
    assert "criterion iso17100 skipped" in invoke(llm, FakeLLM({}), *args).output
    with Session(engine) as session:
        after = {(u.unit_key, u.input_hash) for u in session.scalars(sa.select(WorkUnit))}
    assert before and after == before


@pytest.mark.parametrize("url", [HOME, ABOUT])
def test_brief_is_stale_after_a_refetch_with_other_text(engine, url) -> None:  # noqa: F811
    eid = site(engine)
    _store(engine, eid, [], CURRENT)
    refetch(engine, eid)
    fetch(engine, eid, url, ["Changed words."])
    llm = FakeLLM({"status": SILENT, "quotes": [], "rationale": "None."})
    args = ("--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED)
    result = invoke(llm, FakeLLM({}), *args)
    assert result.exit_code == 0, result.output
    assert result.output.count("digest mismatch") == 1


def test_digest_as_of_a_time_is_the_digest_of_that_time(engine) -> None:  # noqa: F811
    eid = site(engine)
    then = build_digest(engine, eid)
    at = datetime.now(UTC)
    refetch(engine, eid)
    now = build_digest(engine, eid)
    assert now.sha256 != then.sha256  # chunk ids are in the text shown to the model
    assert now.content_sha256 == then.content_sha256
    assert build_digest(engine, eid, as_of=at) == then


def test_attributes_extract_skips_after_identical_refetch(engine) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", [attrs.TEXT])
    fake = attrs.FakeLLM({"value": None, "quotes": []})
    args = ("--entity", str(eid), "--attribute", attrs.ATTR)
    first, _ = attrs.invoke(fake, *args)
    assert first.exit_code == 0 and len(fake.prompts) == 1
    fetch(engine, eid, HOME, [attrs.TEXT])
    again, _ = attrs.invoke(fake, *args)
    assert again.exit_code == 0 and "skipped 1" in again.output
    batch, _ = attrs.invoke(fake, "--all", "--attribute", attrs.ATTR)
    assert batch.exit_code == 0, batch.output
    assert len(fake.prompts) == 1


def test_assess_runs_again_when_the_text_went_back(engine) -> None:  # noqa: F811
    """A, B, A: the unit of A is done, but the latest verdict was given on B."""
    eid = site(engine)
    llm = flat.FakeLLM({"status": SILENT, "quotes": [], "rationale": "None."})
    args = ("--entity", str(eid), "--criterion", flat.CRIT)
    flat.invoke(llm, *args)
    fetch(engine, eid, HOME, ["Other terms and conditions."])
    flat.invoke(llm, *args)
    refetch(engine, eid)
    flat.invoke(llm, *args)
    assert len(llm.prompts) == len(assessments(engine)) == 3
    assert "skipped 1" in flat.invoke(llm, *args).output
    refetch(engine, eid)
    assert "skipped 1" in flat.invoke(llm, *args).output


def test_staged_batch_runs_again_when_the_text_went_back(engine) -> None:  # noqa: F811
    eid = site(engine)
    _store(engine, eid, [], CURRENT)
    args = ("--entity", str(eid), "--batch", *BARE_STAGED)
    silent = {"status": SILENT, "quotes": [], "rationale": "None."}
    llm = FakeLLM({"results": [{"criterion_id": "iso17100", **silent}]})
    invoke(llm, FakeLLM({}), *args)
    fetch(engine, eid, HOME, ["Other terms and conditions."])
    invoke(llm, FakeLLM({}), *args)
    refetch(engine, eid)
    back = invoke(llm, FakeLLM({}), *args)
    assert "criterion iso17100 status silent" in back.output
    assert "criterion iso17100 skipped" in invoke(llm, FakeLLM({}), *args).output


def test_attributes_extract_runs_again_when_the_text_went_back(engine) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", [attrs.TEXT])
    fake = attrs.FakeLLM({"value": None, "quotes": []})
    args = ("--entity", str(eid), "--attribute", attrs.ATTR)
    attrs.invoke(fake, *args)
    fetch(engine, eid, HOME, ["Our headcount is 7."])
    attrs.invoke(fake, *args)
    fetch(engine, eid, HOME, [attrs.TEXT])
    attrs.invoke(fake, "--all", "--attribute", attrs.ATTR)
    assert len(fake.prompts) == 3
    attrs.invoke(fake, *args)
    assert len(fake.prompts) == 3


def test_an_option_set_back_still_skips(engine) -> None:  # noqa: F811
    eid = site(engine)
    llm = flat.FakeLLM({"status": SILENT, "quotes": [], "rationale": "None."})
    args = ("--entity", str(eid), "--criterion", flat.CRIT)
    flat.invoke(llm, *args)
    flat.invoke(llm, *args, "--n", "3")
    refetch(engine, eid)
    assert "skipped 1" in flat.invoke(llm, *args).output
    assert len(llm.prompts) == 2
