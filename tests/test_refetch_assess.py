"""SD-07: assess units done before SD-04 (chunk ids in their key) skip an identical re-crawl."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Any
from unittest import mock

import sqlalchemy as sa

from app import cli
from core.assess import SILENT
from core.chunk_store import ChunkRow
from core.snapshot_store import SnapshotRow
from tests import test_assess_staged as staged
from tests.test_refetch_understand import Models, assess, crawl, site
from tests.test_understand import engine  # noqa: F401 - engine is a fixture


def old_fingerprints(
    db: sa.Engine, entity_ids: list[int], *, as_of: datetime | None = None
) -> dict[int, str]:
    """The fingerprint of before SD-04: every chunk of the entity by id and text."""
    stmt = (
        sa.select(SnapshotRow.entity_id, ChunkRow.id, ChunkRow.text)
        .join(ChunkRow, ChunkRow.snapshot_id == SnapshotRow.id)
        .where(SnapshotRow.entity_id.in_(entity_ids))
        .order_by(SnapshotRow.entity_id, ChunkRow.id)
    )
    digests: dict[int, Any] = {}
    with db.connect() as conn:
        for eid, chunk_id, text in conn.execute(stmt):
            h = digests.setdefault(eid, hashlib.sha256())
            body = (text or "").encode()
            h.update(f"{chunk_id}\0{len(body)}\0".encode())
            h.update(body)
    return {eid: h.hexdigest() for eid, h in digests.items()}


@contextmanager
def before_sd04(db: sa.Engine) -> Iterator[None]:
    """Run as the code of before SD-04 did: old fingerprint, no formal documents in the key."""
    with (
        mock.patch.object(
            cli, "_chunk_fingerprints", lambda e, ids, **kw: old_fingerprints(db, ids)
        ),
        mock.patch.object(cli, "_entity_formal_documents", return_value=[]),
    ):
        yield


def done_before_sd04(db: sa.Engine) -> int:
    eid = site(db)
    Models(db).understand(eid)
    with before_sd04(db):
        assert len(assess(eid)[1]) == 1
    return eid


def test_identical_recrawl_reuses_a_unit_done_before_sd04(engine) -> None:  # noqa: F811
    eid = done_before_sd04(engine)
    crawl(engine, eid)
    assert "skipped 1" in Models(engine).understand(eid)
    output, prompts = assess(eid)
    assert prompts == [] and "skipped 1" in output and "stale" not in output
    crawl(engine, eid)
    assert assess(eid)[1] == []


def test_same_text_not_crawled_again_reuses_it_too(engine) -> None:  # noqa: F811
    eid = done_before_sd04(engine)
    assert assess(eid)[1] == []


def test_changed_text_still_reopens_a_unit_done_before_sd04(engine) -> None:  # noqa: F811
    eid = done_before_sd04(engine)
    crawl(engine, eid, about=["A larger team."])
    assert len(assess(eid)[1]) == 1


def test_another_option_still_runs_again(engine) -> None:  # noqa: F811
    eid = done_before_sd04(engine)
    crawl(engine, eid)
    assert len(assess(eid, "--k", "40")[1]) == 1



def batch(eid: int) -> list[str]:
    llm = staged.FakeLLM({"status": SILENT, "quotes": [], "rationale": "None."})
    flags = ("--entity", str(eid), "--batch", *staged.BARE_STAGED)
    result = staged.invoke(llm, staged.FakeLLM({}), *flags)
    assert result.exit_code == 0, result.output
    return list(llm.prompts)


def test_batch_reuses_a_unit_done_before_sd04(engine) -> None:  # noqa: F811
    eid = site(engine)
    Models(engine).understand(eid)
    with before_sd04(engine):
        assert batch(eid)
    crawl(engine, eid)
    assert batch(eid) == []
    crawl(engine, eid, about=["A larger team."])
    assert batch(eid)


def test_a_formal_document_today_reopens_it(engine) -> None:  # noqa: F811
    """Before SO-06 no formal document shaped retrieval; one today must not reuse that unit."""
    eid = done_before_sd04(engine)
    with mock.patch.object(cli, "_entity_formal_documents", return_value=["https://x/terms.pdf"]):
        assert len(assess(eid)[1]) == 1
