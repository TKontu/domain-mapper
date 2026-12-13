"""SITE-721: ``screen``, ``understand`` and ``assess`` use the stored pages of an excluded domain.

The example pack excludes ``barred.example`` from crawls; ``plain`` is the same pack without that.
:func:`left_out` stands for a run that did not read those pages: made under the rule of SITE-708
or after the purge of SITE-719. It gives the same unit hashes and digests as that code did."""

from __future__ import annotations

import contextlib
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
from core.digest import build_digest
from core.entity_store import Entity
from core.runs import DONE, WorkUnit
from core.screen_store import load_entity_text
from core.snapshot_store import SnapshotRow
from tests import test_assess_staged as staged
from tests import test_screen_cli as screening
from tests.test_refetch_assess import before_sd04
from tests.test_refetch_fingerprint import fetch
from tests.test_refetch_understand import SVC, Confirming, chunk_id, site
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


@pytest.fixture(autouse=True)
def _new_process() -> Iterator[None]:
    cli._STALE_WARNED.clear()
    yield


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

        assert "excluded" not in self.err and "barred" not in self.out + self.err

    def read(self) -> bool:
        """Whether a model was sent text of the barred page."""
        return any(SECRET in p for p in self.prompts)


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


@contextlib.contextmanager
def left_out(db: sa.Engine, eid: int) -> Iterator[None]:
    with db.begin() as conn:
        barred = sa.and_(SnapshotRow.entity_id == eid, SnapshotRow.url == BARRED)
        ids = list(conn.scalars(sa.select(SnapshotRow.id).where(barred)))
        conn.execute(sa.update(SnapshotRow).where(SnapshotRow.id.in_(ids)).values(entity_id=None))
    assert ids
    yield
    with db.begin() as conn:
        conn.execute(sa.update(SnapshotRow).where(SnapshotRow.id.in_(ids)).values(entity_id=eid))


# --- keys --------------------------------------------------------------------------------------


def test_hash_inputs_are_those_of_before_this_change(engine) -> None:  # noqa: F811
    """Values taken from base 4dd9da3, before any page was left out."""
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
    """Units of before the exclusion are current under it, also after an option was set back."""
    barring = plain.with_name("barring")
    shutil.copytree(plain, barring)
    entry = {"domain": "barred.example", "reason": "r", "since": "2099-01-01"}
    with (barring / "scope.yaml").open("a", encoding="utf-8") as scope:
        scope.write(yaml.safe_dump({"excluded_domains": [entry]}))
    eid = site(engine)
    bar(engine, eid)
    assert understand(engine, eid, scope=plain).prompts
    assert one(eid, *BARE, scope=plain).prompts
    assert one(eid, SINGLE, scope=plain).prompts
    before = units(engine, "understand"), units(engine, "assess")
    for run in (
        understand(engine, eid, scope=barring),
        one(eid, *BARE, scope=barring),
        one(eid, SINGLE, scope=barring),
    ):
        assert run.code == 0 and run.prompts == []
        assert "skipped 1" in run.out
    assert (units(engine, "understand"), units(engine, "assess")) == before


# --- understand -------------------------------------------------------------------------------


@pytest.mark.parametrize("path", [(), ("--path", "map-reduce")], ids=["long", "map-reduce"])
def test_understand_reads_barred_pages(engine, path: tuple[str, ...]) -> None:  # noqa: F811
    eid = site(engine)
    bar(engine, eid)
    assert understand(engine, eid, *path).read()
    assert understand(engine, eid, *path).prompts == []
    # a brief made without the page is current only as long as the page is not read
    with left_out(engine, eid):
        run = understand(engine, eid, *path)
        assert "brief" in run.out and not run.read()
        assert understand(engine, eid, *path).prompts == []
    assert "brief" in understand(engine, eid, *path).out
    assert understand(engine, eid, *path).prompts == []
    with Session(engine) as s:
        digests = list(
            s.scalars(sa.select(EntityBriefRow.digest_sha256).order_by(EntityBriefRow.id))
        )
    assert digests[0] == digests[2] != digests[1]


def test_understand_all_reads_an_entity_with_barred_pages_only(engine) -> None:  # noqa: F811
    gone, eid = only_barred(engine), site(engine)
    run = Run("understand", "--all", response([]))
    assert run.code == 0 and run.read()
    assert {k for k, _ in units(engine, "understand")} == {str(eid), str(gone)}


# --- assess -----------------------------------------------------------------------------------


MODES = {
    "single": ("--criterion", CRITERION, SINGLE),
    "neighbours": ("--criterion", CRITERION, SINGLE, "--neighbours"),
    "staged": ("--criterion", CRITERION, *BARE),
    "staged-default": ("--criterion", CRITERION, "--staged"),
    "batch": ("--batch", *BARE),
}


@pytest.mark.parametrize("mode", MODES)
def test_assess_reads_barred_pages(engine, mode: str) -> None:  # noqa: F811
    eid = site(engine)
    bar(engine, eid)
    understand(engine, eid)
    run = assess(eid, *MODES[mode])
    assert run.code == 0 and run.read(), run.out
    assert assess(eid, *MODES[mode]).prompts == []  # its unit is done


def test_assess_all_reads_barred_pages(engine) -> None:  # noqa: F811
    eid = site(engine)
    bar(engine, eid)
    understand(engine, eid)
    run = Run("assess", "--all", "--batch", *BARE)
    assert run.code == 0 and run.read() and f"entity {eid} criteria" in run.out


@pytest.mark.parametrize("mode", MODES)
def test_assessment_made_without_the_page_is_not_reused(engine, mode: str) -> None:  # noqa: F811
    eid = site(engine)
    bar(engine, eid)
    with left_out(engine, eid):
        understand(engine, eid)
        run = assess(eid, *MODES[mode])
        assert run.prompts and not run.read()
    understand(engine, eid)
    assert assess(eid, *MODES[mode]).read()


def test_brief_made_without_the_page_counts_as_stale(engine) -> None:  # noqa: F811
    eid = site(engine)
    bar(engine, eid)
    with left_out(engine, eid):
        understand(engine, eid)
        assert "stale" not in one(eid, *BARE).err
    cli._STALE_WARNED.clear()
    assert "is stale (digest mismatch" in one(eid, *BARE).err


@pytest.mark.parametrize("mode", ["single", "staged", "batch"])
def test_assessment_of_before_the_purge_is_current(engine, mode: str) -> None:  # noqa: F811
    """Nothing was assessed while the page was away: the old unit stands for the same input."""
    eid = site(engine)
    bar(engine, eid)
    understand(engine, eid)
    assert assess(eid, *MODES[mode]).prompts
    rows = count(engine, AssessmentRow)
    with left_out(engine, eid):
        pass
    assert understand(engine, eid).prompts == [] == assess(eid, *MODES[mode]).prompts
    assert count(engine, AssessmentRow) == rows


@pytest.mark.parametrize("listed", ["excluded_domains", "no_crawl_domains"])
def test_verdict_given_while_the_page_was_away_is_replaced(
    engine,  # noqa: F811
    plain: Path,
    listed: str,
) -> None:
    """Read, left out, read again: the first unit is done for the same hash, but the latest verdict
    rests on fewer pages. The pages have their old dates, so only their domain shows it."""
    path = plain / "scope.yaml"
    entry = {"domain": "barred.example", "reason": "r", "since": "2026-12-12"}
    data = yaml.safe_load(path.read_text(encoding="utf-8")) | {listed: [entry]}
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    eid = site(engine)
    bar(engine, eid)
    assert one(eid, SINGLE, scope=plain).read()
    with left_out(engine, eid):
        run = one(eid, SINGLE, scope=plain)
        assert run.prompts and not run.read()
    assert one(eid, SINGLE, scope=plain).read()
    assert one(eid, SINGLE, scope=plain).prompts == []


def test_option_set_back_still_skips_without_such_a_page(engine) -> None:  # noqa: F811
    eid = site(engine)
    assert one(eid, SINGLE).prompts and one(eid, SINGLE, "--neighbours").prompts
    assert one(eid, SINGLE).prompts == []


def test_unit_done_before_sd04_with_a_barred_page_is_reused(engine) -> None:  # noqa: F811
    eid = site(engine)
    bar(engine, eid)
    with before_sd04(engine):
        assert one(eid, SINGLE).read()
    assert one(eid, SINGLE).prompts == []


# --- screen -----------------------------------------------------------------------------------


class ScreenLLM(screening.FakeLLM):
    def __init__(self) -> None:
        super().__init__({"acme": screening.answer(), "gone": screening.answer()})


def screen(monkeypatch: pytest.MonkeyPatch, *args: str) -> list[str]:
    llm = ScreenLLM()
    screening.use_llm(monkeypatch, llm)
    result = CliRunner().invoke(cli.app, ["screen", "--scope", str(EXAMPLE_SCOPE), *args])
    assert result.exit_code == 0, result.output
    assert "barred" not in result.output and "excluded domains" not in result.output
    return [c["prompt"] for c in llm.calls]


@pytest.mark.parametrize("jobs", ["1", "3"])
def test_screen_reads_barred_pages(
    engine,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    jobs: str,
) -> None:
    eid, _ = site(engine), only_barred(engine)
    bar(engine, eid)
    with Session(engine) as s, s.begin():
        s.execute(sa.update(Entity).values(status="unscreened"))
    prompts = screen(monkeypatch, "--jobs", jobs)
    assert len(prompts) == 2 and all(SECRET in p for p in prompts)
    again = ("--rescreen-changed", "--jobs", jobs)
    assert screen(monkeypatch, *again) == []
    with left_out(engine, eid):
        (prompt,) = screen(monkeypatch, *again)
        assert SECRET not in prompt
    (prompt,) = screen(monkeypatch, *again)  # its latest verdict was given without the page
    assert SECRET in prompt
