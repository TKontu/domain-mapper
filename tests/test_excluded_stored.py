"""SITE-708: stored pages of a domain the pack excludes reach no prompt, retrieval or verdict.

The example pack excludes ``barred.example``; ``PLAIN`` is the same pack without exclusions."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
import yaml
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core.assess import SILENT
from core.assessment_store import AssessmentRow
from core.brief_store import EntityBriefRow
from core.chunk_store import ChunkRow
from core.digest import build_digest, iter_digests
from core.entity_store import Entity
from core.retrieve import retrieve_evidence
from core.runs import DONE, WorkUnit
from core.screen_store import load_entity_text
from core.snapshot_store import (
    SnapshotRow,
    excluded_snapshots,
    hide_snapshots,
    latest_snapshot_ids,
)
from core.understand_mapreduce import PageNoteRow
from tests import test_assess_staged as staged
from tests import test_screen_cli as screening
from tests.test_embed_store import FakeEmbedder
from tests.test_refetch_assess import before_sd04
from tests.test_refetch_fingerprint import fetch
from tests.test_refetch_understand import SVC, Confirming, chunk_id, crawl, site
from tests.test_understand import (  # noqa: F401 - engine is a fixture
    EXAMPLE_SCOPE,
    FakeLLM,
    engine,
    item,
    response,
    seed,
)
from tests.test_understand_mapreduce import MRFake

BARRED = "https://www.barred.example/services"
SECRET = "Barred words: we translate and certify sworn documents under ISO 17100."
CRITERION = "iso17100"
NOTE = "excluded domains: 1 address(es) not used"


@pytest.fixture(autouse=True)
def _new_process() -> Iterator[None]:
    cli._STALE_WARNED.clear()
    yield
    assert latest_is_open()  # no command leaves pages hidden


def latest_is_open() -> bool:
    return " NOT IN " not in str(latest_snapshot_ids(1))


@pytest.fixture
def plain(tmp_path: Path) -> Path:
    root = tmp_path / "plain"
    shutil.copytree(EXAMPLE_SCOPE, root)
    data = yaml.safe_load((root / "scope.yaml").read_text(encoding="utf-8"))
    del data["excluded_domains"]
    (root / "scope.yaml").write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return root


class Run:
    """One command with fake models; ``prompts`` has every prompt any of them was sent."""

    def __init__(self, command: str, *args: object, scope: Path = EXAMPLE_SCOPE) -> None:
        cli._DIGEST_SHA.clear()  # a new process
        quiet = {"status": SILENT, "quotes": [], "rationale": "None.", "subject_match": "none"}
        assess = staged.FakeLLM(quiet)
        verify: Any = Confirming("self") if command == "understand" else staged.FakeLLM({})
        self.answer: Any = None
        for a in args:
            if isinstance(a, dict):
                self.answer = a
        flags = [str(a) for a in args if not isinstance(a, dict)]
        read: Any = (MRFake if "map-reduce" in flags else FakeLLM)(self.answer or response([]))
        with (
            mock.patch.object(cli, "_make_assess_llm", return_value=assess),
            mock.patch.object(cli, "_make_understand_llm", return_value=read),
            mock.patch.object(cli, "_make_verify_llm", return_value=verify),
        ):
            result = CliRunner().invoke(cli.app, [command, "--scope", str(scope), *flags])
        assert result.exception is None or isinstance(result.exception, SystemExit), result.output
        self.code, self.out, self.err = result.exit_code, result.stdout, result.stderr
        mapped = getattr(read, "map_prompts", []) + getattr(read, "reduce_prompts", [])
        self.prompts: list[str] = [
            *assess.prompts, *(mapped or getattr(read, "prompts", [])), *verify.prompts
        ]  # fmt: skip

    def clean(self) -> bool:
        return not any("arred" in p for p in self.prompts) and "barred" not in self.out + self.err


def understand(db: sa.Engine, eid: int, *args: object, scope: Path = EXAMPLE_SCOPE) -> Run:
    answer = response([item([(chunk_id(db, SVC), SVC, ["first_person_action"])])])
    run = Run("understand", "--entity", eid, *args, answer, scope=scope)
    assert run.code == 0, run.out + run.err
    return run


def assess(eid: int, *args: object, scope: Path = EXAMPLE_SCOPE) -> Run:
    return Run("assess", "--entity", eid, *args, scope=scope)


def one(eid: int, *args: object, scope: Path = EXAMPLE_SCOPE) -> Run:
    return assess(eid, "--criterion", CRITERION, *args, scope=scope)


BARE = staged.BARE_STAGED
SINGLE = "--no-staged"


def units(db: sa.Engine, stage: str) -> set[tuple[str, str]]:
    with Session(db) as s:
        rows = s.execute(
            sa.select(WorkUnit.unit_key, WorkUnit.input_hash).where(
                WorkUnit.stage == stage, WorkUnit.status == DONE
            )
        )
        return {(k, h) for k, h in rows}


def count(db: sa.Engine, table: Any) -> int:
    with Session(db) as s:
        return s.scalar(sa.select(sa.func.count()).select_from(table)) or 0


def bar(db: sa.Engine, eid: int) -> int:
    return fetch(db, eid, BARRED, [SECRET])


def only_barred(db: sa.Engine, name: str = "gone") -> int:
    eid, _ = seed(db, name, {})
    bar(db, eid)
    return eid


def hidden(db: sa.Engine, entity_id: int | None = None) -> Any:
    ids = excluded_snapshots(db, lambda url: "barred.example" in url, entity_id)
    return hide_snapshots(ids)


# --- the shared seam --------------------------------------------------------------------------


def test_hidden_pages_read_as_if_they_were_not_stored(engine) -> None:  # noqa: F811
    """Also when only one of ``url`` and ``final_url`` is excluded, and for the page it covers."""
    eid = site(engine)
    before = datetime.now(UTC)
    with Session(engine) as s:
        want = set(s.scalars(latest_snapshot_ids(eid)))
    digest, text = build_digest(engine, eid), load_entity_text(engine, eid)
    prints = cli._chunk_fingerprints(engine, [eid])
    over = fetch(engine, eid, "https://acme.example/about", [SECRET])  # newer, asked elsewhere
    with Session(engine) as s, s.begin():
        s.get_one(SnapshotRow, over).url = BARRED
    bar(engine, eid)
    assert build_digest(engine, eid) != digest
    for scope in (None, eid):
        with hidden(engine, scope), Session(engine) as s:
            assert set(s.scalars(latest_snapshot_ids(eid))) == want
            assert set(s.scalars(latest_snapshot_ids())) == want
            assert set(s.scalars(latest_snapshot_ids(eid, as_of=before))) == want
            assert build_digest(engine, eid) == digest == next(iter_digests(engine))
            assert load_entity_text(engine, eid) == text
            assert cli._chunk_fingerprints(engine, [eid]) == prints
    assert build_digest(engine, eid) != digest


def test_retrieval_keyword_and_vector_leave_hidden_chunks_out(engine) -> None:  # noqa: F811
    eid = site(engine)
    sid = bar(engine, eid)
    criterion = cli._find_criterion(staged.PACK.rubric, CRITERION)
    assert criterion is not None
    embedder = FakeEmbedder()
    cli.embed_pending_chunks(engine, embedder, model=embedder.model, batch_size=8)
    with Session(engine) as s:
        (cid,) = s.scalars(sa.select(ChunkRow.id).where(ChunkRow.snapshot_id == sid))
    for kw in ({}, {"embedder": embedder}):
        assert cid in dict(retrieve_evidence(engine, criterion, entity_id=eid, **kw))
        with hidden(engine, eid):
            found = dict(retrieve_evidence(engine, criterion, entity_id=eid, **kw))
            assert found and cid not in found


def test_many_hidden_snapshots_pass_the_parameter_limit(engine) -> None:  # noqa: F811
    eid = site(engine)
    with Session(engine) as s:
        want = set(s.scalars(latest_snapshot_ids(eid)))
        with hide_snapshots({eid: frozenset(range(10**6, 10**6 + 35_000))}):
            assert set(s.scalars(latest_snapshot_ids(eid))) == want


# --- no exclusions: nothing changes -----------------------------------------------------------


def test_hash_inputs_are_those_of_before_this_change(engine) -> None:  # noqa: F811
    """Values taken from base 4dd9da3, with a barred page stored and nothing excluded."""
    at = datetime(2026, 1, 1, tzinfo=UTC)
    eid, _ = seed(engine, "acme", {})
    fetch(engine, eid, "https://acme.example/", ["Welcome."], at=at)
    fetch(engine, eid, BARRED, [SECRET], at=at)
    digest = build_digest(engine, eid)
    assert [
        cli._chunk_fingerprints(engine, [eid])[eid],
        cli._chunk_fingerprint_before_sd04(engine, eid, at),
        digest.sha256,
        digest.content_sha256,
        cli._screen_unit_digest("example", load_entity_text(engine, eid)),
    ] == PINNED


PINNED = [
    "dc3b21769ccf26c04cd45f56979f4f23626b2214d38facded47b73fc8dcfde86",
    "ed18cad72bc990994f4e14d3e505e5a6416a8e79cc62579c5b0e0b04a88f3f3b",
    "88fc2fd3fd62fb0cab06bd54c01913a1deed2da904f16abf38fc7903e7594ed8",
    "a2b115caa64563adbf085c318a62bfb3548312e07facc7e05034deea8bc9b254",
    "a7dbde415a8c54e5907fa94d4bfbd06305001a3fe849bc24cf98005818bf4bcc",
]


def test_units_are_shared_by_packs_with_and_without_exclusions(
    engine,  # noqa: F811
    plain: Path,
) -> None:
    eid = site(engine)
    assert understand(engine, eid, scope=plain).prompts
    assert one(eid, *BARE, scope=plain).prompts
    assert one(eid, SINGLE, scope=plain).prompts
    before = units(engine, "understand"), units(engine, "assess")
    for run in (understand(engine, eid), one(eid, *BARE), one(eid, SINGLE)):
        assert run.code == 0 and run.prompts == [] and "excluded" not in run.err
        assert "skipped 1" in run.out
    assert (units(engine, "understand"), units(engine, "assess")) == before


# --- understand -------------------------------------------------------------------------------


@pytest.mark.parametrize("path", [(), ("--path", "map-reduce")], ids=["long", "map-reduce"])
def test_understand_leaves_barred_pages_out(
    engine,  # noqa: F811
    plain: Path,
    path: tuple[str, ...],
) -> None:
    eid = site(engine)
    bar(engine, eid)
    assert not understand(engine, eid, *path, scope=plain).clean()  # it reads them without
    run = understand(engine, eid, *path)
    assert run.prompts and run.clean() and NOTE in run.err
    assert understand(engine, eid, *path).prompts == []
    # back to a pack without the exclusion and to this one again: neither reuses the other's brief
    assert "brief" in understand(engine, eid, *path, scope=plain).out
    again = understand(engine, eid, *path)
    assert "brief" in again.out and again.clean()


def test_understand_all_passes_over_an_entity_with_barred_pages_only(engine) -> None:  # noqa: F811
    gone, eid = only_barred(engine), site(engine)
    answer = response([item([(chunk_id(engine, SVC), SVC, ["first_person_action"])])])
    run = Run("understand", "--all", answer)
    assert run.code == 0 and run.clean() and f"entity {gone} no_pages" in run.out
    assert "understood 1 skipped 1 failed 0" in run.out
    assert {k for k, _ in units(engine, "understand")} == {str(eid)}
    assert count(engine, EntityBriefRow) == 1
    assert count(engine, PageNoteRow) == 0


# --- assess -----------------------------------------------------------------------------------


MODES = {
    "single": ("--criterion", CRITERION, SINGLE),
    "neighbours": ("--criterion", CRITERION, SINGLE, "--neighbours"),
    "staged": ("--criterion", CRITERION, *BARE),
    "staged-default": ("--criterion", CRITERION, "--staged"),
    "batch": ("--batch", *BARE),
}


@pytest.mark.parametrize("mode", MODES)
def test_assess_leaves_barred_pages_out_and_does_not_reuse(
    engine,  # noqa: F811
    plain: Path,
    mode: str,
) -> None:
    eid = site(engine)
    bar(engine, eid)
    understand(engine, eid, scope=plain)
    assert not assess(eid, *MODES[mode], scope=plain).clean()
    understand(engine, eid)
    run = assess(eid, *MODES[mode])
    assert run.code == 0 and run.prompts and run.clean() and NOTE in run.err, run.out
    assert assess(eid, *MODES[mode]).prompts == []


def test_assess_all_leaves_barred_pages_out(engine, plain: Path) -> None:  # noqa: F811
    eid, gone = site(engine), only_barred(engine)
    bar(engine, eid)
    understand(engine, eid)
    Run("understand", "--entity", gone, response([]), scope=plain)  # a brief from barred text
    rows = count(engine, AssessmentRow)
    run = Run("assess", "--all", "--batch", *BARE)
    assert run.prompts and run.clean()
    assert f"entity {gone} skipped no-chunks" in run.out
    with Session(engine) as s:
        assert set(s.scalars(sa.select(AssessmentRow.entity_id))) == {eid}
    assert count(engine, AssessmentRow) > rows


def test_brief_built_with_barred_pages_is_not_used(engine, plain: Path) -> None:  # noqa: F811
    """Its summary would carry the barred text into the prompt; a rebuilt brief is used again."""
    eid = site(engine)
    bar(engine, eid)
    understand(engine, eid, scope=plain)
    for run in (one(eid, *BARE), assess(eid, "--batch", *BARE)):
        assert run.code == 2 and run.prompts == [] and "run landscape understand" in run.err
    run = Run("assess", "--all", "--batch", *BARE)
    assert run.prompts == [] and f"entity {eid} skipped brief-with-excluded-pages" in run.out
    assert count(engine, AssessmentRow) == 0 and units(engine, "assess") == set()
    understand(engine, eid)
    assert one(eid, *BARE).prompts


def test_brief_older_than_the_barred_page_stays_in_use(engine) -> None:  # noqa: F811
    eid = site(engine)
    understand(engine, eid)
    one(eid, *BARE)
    bar(engine, eid)
    assert understand(engine, eid).prompts == []
    run = one(eid, *BARE)
    assert run.code == 0 and run.prompts == [] and "skipped 1" in run.out
    assert "stale" not in run.err


@pytest.mark.parametrize("mode", MODES)
def test_entity_with_barred_pages_only_gets_no_row_and_no_unit(
    engine,  # noqa: F811
    plain: Path,
    mode: str,
) -> None:
    gone = only_barred(engine)
    run = assess(gone, *MODES[mode])
    assert run.code == 0 and run.prompts == [] and f"entity {gone} skipped no-chunks" in run.out
    assert NOTE in run.err and count(engine, AssessmentRow) == 0
    assert units(engine, "assess") == set()
    crawl(engine, gone)  # later pages of its own are read
    understand(engine, gone)
    assert assess(gone, *MODES[mode]).prompts


def test_result_done_between_two_clean_ones_is_not_kept(engine, plain: Path) -> None:  # noqa: F811
    """Clean, then with the barred page, then excluded: the first unit is done for the same hash,
    but the current verdict rests on the barred page."""
    eid = site(engine)
    assert one(eid, SINGLE, scope=plain).prompts
    bar(engine, eid)
    assert not one(eid, SINGLE, scope=plain).clean()
    run = one(eid, SINGLE)
    assert run.prompts and run.clean()
    assert one(eid, SINGLE).prompts == []


def test_unit_done_before_sd04_with_a_barred_page_is_not_reused(
    engine,  # noqa: F811
    plain: Path,
) -> None:
    eid = site(engine)
    bar(engine, eid)
    with before_sd04(engine):
        assert not one(eid, SINGLE, scope=plain).clean()
    assert one(eid, SINGLE, scope=plain).prompts == []  # the same pack reuses it
    run = one(eid, SINGLE)
    assert run.prompts and run.clean()


# --- screen -----------------------------------------------------------------------------------


class ScreenLLM(screening.FakeLLM):
    def __init__(self) -> None:
        super().__init__({"acme": screening.answer(), "gone": screening.answer()})


def screen(monkeypatch: pytest.MonkeyPatch, *args: str, scope: Path = EXAMPLE_SCOPE) -> Any:
    llm = ScreenLLM()
    screening.use_llm(monkeypatch, llm)
    result = CliRunner().invoke(cli.app, ["screen", "--scope", str(scope), *args])
    assert result.exit_code == 0, result.output
    assert "barred" not in result.output
    return result, [c["prompt"] for c in llm.calls]


def unscreen(db: sa.Engine) -> None:
    with Session(db) as s, s.begin():
        s.execute(sa.update(Entity).values(status="unscreened"))


@pytest.mark.parametrize("jobs", ["1", "3"])
def test_screen_leaves_barred_pages_out(
    engine,  # noqa: F811
    plain: Path,
    monkeypatch: pytest.MonkeyPatch,
    jobs: str,
) -> None:
    eid, gone = site(engine), only_barred(engine)
    bar(engine, eid)
    unscreen(engine)
    result, prompts = screen(monkeypatch, "--jobs", jobs)
    assert len(prompts) == 1 and SECRET not in prompts[0] and SVC in prompts[0]
    assert f"skipped {gone} no-text" in result.stdout and NOTE in result.stderr
    assert {k for k, _ in units(engine, "screen")} == {str(eid)}
    # without the exclusion both are owed; with it again the first is, and the other has no text
    result, prompts = screen(monkeypatch, "--rescreen-changed", "--jobs", jobs, scope=plain)
    assert len(prompts) == 2 and all(SECRET in p for p in prompts)
    result, prompts = screen(monkeypatch, "--rescreen-changed", "--jobs", jobs)
    assert len(prompts) == 1 and SECRET not in prompts[0]
    assert screen(monkeypatch, "--rescreen-changed", "--jobs", jobs)[1] == []
