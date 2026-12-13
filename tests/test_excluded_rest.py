"""SITE-709: the other commands that send stored page text to a model or embedding service.

The example pack excludes ``barred.example``; ``plain`` is the same pack without exclusions."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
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
from core.entity_name import EntityNameOrigin
from core.entity_store import Entity
from core.presence_store import MarketPresenceRow
from core.runs import Run
from core.snapshot_store import SnapshotRow
from tests.test_embed_store import FakeEmbedder
from tests.test_excluded_stored import (  # noqa: F401 - fixtures
    BARRED,
    NOTE,
    _new_process,
    count,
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
    assert "arred" not in result.stderr  # counts, no names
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


def test_silent_audit(engine, plain: Path) -> None:  # noqa: F811
    for eid in (mixed(engine)[0], only(engine)[0]):
        cell(engine, eid)
    maker, answer = "_make_silent_audit_llm", {"found": False, "chunk_id": None, "quote": ""}
    _, prompts = asked(maker, answer, "silent-audit", "--run", 1, scope=plain)
    assert len(prompts) == 2 and all(SECRET in p for p in prompts)
    result, prompts = asked(maker, answer, "silent-audit", "--run", 1)
    assert len(prompts) == 1 and OWN in prompts[0] and SECRET not in prompts[0]
    # the entity without other pages was not searched, so it is not reported as "no evidence"
    assert "sampled 1 yes 0 no 1 ungrounded 0 errors 0 no_evidence 0" in result.stdout
    assert NOTE in result.stderr
    assert "1 sampled cell(s) left out" in result.stderr


# --- attributes -------------------------------------------------------------------------------

ATTRIBUTE = ("--attribute", "headcount")


@pytest.mark.parametrize("mode", ["single", "all"])
def test_attributes_extract(engine, plain: Path, mode: str) -> None:  # noqa: F811
    eid, own, _ = mixed(engine)
    gone, _ = only(engine)
    maker, command = "_make_assess_llm", "attributes-extract"
    null: dict[str, object] = {"value": None, "quotes": []}

    def extract(**kw: Any) -> tuple[str, str, list[str]]:
        out, err, prompts = "", "", []
        for target in [("--all",)] if mode == "all" else [("--entity", eid), ("--entity", gone)]:
            result, sent = asked(maker, null, command, *target, *ATTRIBUTE, **kw)
            out, err, prompts = out + result.stdout, err + result.stderr, prompts + sent
        return out, err, prompts

    assert all(SECRET in p for p in extract(scope=plain)[2])
    before = units(engine, "attributes_extract")
    assert {k for k, _ in before} == {f"{eid}:headcount", f"{gone}:headcount"}
    out, err, prompts = extract()
    assert len(prompts) == 1 and OWN in prompts[0] and SECRET not in prompts[0]
    assert f"entity {gone} skipped no-chunks" in out and "address(es) not used" in err
    assert {k for k, _ in units(engine, "attributes_extract") - before} == {f"{eid}:headcount"}
    assert extract()[2] == []  # unchanged: nothing is owed


def test_attributes_extract_redoes_a_value_read_from_the_barred_page(
    engine,  # noqa: F811
    plain: Path,
) -> None:
    """Clean, with the barred page, excluded: the first unit is done, the current value is not."""
    eid, chunks = seed(engine, "acme", {"/": [OWN]})
    args = ("attributes-extract", "--entity", eid, *ATTRIBUTE)

    def value(n: int, cid: int, quote: str) -> dict[str, object]:
        return {"value": n, "quotes": [{"chunk_id": cid, "quote": quote}]}

    clean = value(40, chunks["/"][0], "Acme employs 40 staff")
    assert asked("_make_assess_llm", clean, *args)[1]
    dirty = value(900, bar(engine, eid), "Barred employs 900 staff")
    assert asked("_make_assess_llm", dirty, *args, scope=plain)[1]
    assert len(asked("_make_assess_llm", clean, *args)[1]) == 1
    with Session(engine) as s:
        stmt = sa.select(AttributeValueRow.value_json).order_by(AttributeValueRow.id)
        assert list(s.scalars(stmt)) == [40, 900, 40]


def test_attributes_candidates(engine, plain: Path) -> None:  # noqa: F811
    eid, own, barred = mixed(engine)
    gone, _ = only(engine)
    assert f"entity {gone} " in run("attributes-candidates", *ATTRIBUTE, scope=plain).stdout
    result = run("attributes-candidates", *ATTRIBUTE)
    assert f"entity {gone} " not in result.stdout and "entities 1" in result.stdout
    assert f"entity {eid} " in result.stdout and f"chunk {own}" in result.stdout
    assert NOTE in result.stderr


# --- presence-extract, entity-names -----------------------------------------------------------

PRESENCE = ("presence-extract", "--type", "site")


def test_presence_extract(engine, plain: Path) -> None:  # noqa: F811
    eid, own, barred = mixed(engine)
    gone, _ = only(engine)
    assert f"chunk {barred}" in run(*PRESENCE, "--dry-run", scope=plain).stdout
    assert run(*PRESENCE, "--dry-run").stdout.splitlines() == [
        f"entity {eid} country XA chunk {own}",
        "extracted 1 incidental_skipped 0",
    ]
    result = run(*PRESENCE)
    assert f"entity {gone} skipped no-chunks" in result.stdout
    assert NOTE in result.stderr
    with Session(engine) as s:
        rows = s.execute(sa.select(MarketPresenceRow.entity_id, MarketPresenceRow.country)).all()
    assert [tuple(r) for r in rows] == [(eid, "XA")]
    assert {k for k, _ in units(engine, "presence-extract")} == {f"{eid}:site"}
    assert "skipped 1" in run(*PRESENCE).stdout  # unchanged
    # a pack that uses the pages is not stopped by a unit of the run without them
    assert f"entity {gone} country XC" in run(*PRESENCE, scope=plain).stdout


def test_presence_key_tells_which_pages_were_hidden(engine, plain: Path) -> None:  # noqa: F811
    """Same chunk count and greatest chunk id, but another page hidden: read again."""
    eid, _ = seed(engine, "acme", {})
    for address in ("https://one.example/", "https://two.example/", "https://acme.example/"):
        fetch(engine, eid, address, [OWN])
    scope = plain / "scope.yaml"
    text = scope.read_text(encoding="utf-8")
    for barred in ("one.example", "two.example"):
        entry = f"excluded_domains:\n- {{domain: {barred}, reason: r, since: 2026-12-12}}\n"
        scope.write_text(text + entry, encoding="utf-8")
        assert "extracted 1" in run(*PRESENCE, scope=plain).stdout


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


def test_entity_names(engine, plain: Path, raw: FilesystemBlobStore) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", {})
    gone, _ = seed(engine, "gone", {})
    with Session(engine) as s, s.begin():
        for entity in s.scalars(sa.select(Entity)):
            entity.name = "Home | Services"
    put(engine, raw, eid, "https://acme.example/", named("Acme Ltd"))
    for owner in (eid, gone):
        put(engine, raw, owner, BARRED, named("Barred Ltd"))
    assert f"entity {gone} renamed" in run("entity-names", scope=plain).stdout
    result = run("entity-names", "--apply")
    assert f"entity {gone} skipped no-pages" in result.stdout
    assert "title_form 2 renamed 1 flagged 0 missing_raw 0" in result.stdout
    assert NOTE in result.stderr
    with Session(engine) as s:
        assert s.get_one(Entity, eid).name == "Acme Ltd"
        assert s.get_one(Entity, gone).name == "Home | Services"
        assert list(s.scalars(sa.select(EntityNameOrigin.entity_id))) == [eid]


def test_name_put_back_by_the_purge_is_derived_again(
    engine,  # noqa: F811
    plain: Path,
    raw: FilesystemBlobStore,
    tmp_path: Path,
) -> None:
    """SITE-710: taken from the barred page, put back, then taken from the entity's own page."""
    eid, _ = seed(engine, "acme", {})
    with Session(engine) as s, s.begin():
        s.get_one(Entity, eid).name = "Home | Services"
    put(engine, raw, eid, BARRED, named("Barred Ltd"))

    def name() -> str:
        with Session(engine) as s:
            return s.get_one(Entity, eid).name

    run("entity-names", "--apply", scope=plain)
    assert name() == "Barred Ltd"
    put(engine, raw, eid, "https://acme.example/", named("Acme Ltd"))
    store, targets = engine.url.database, tmp_path / "targets.json"
    run("site-purge", "--list", targets, "--store", store)
    run("site-purge", "--list", targets, "--go")
    assert name() == "Home | Services"
    run("entity-names", "--apply")
    assert name() == "Acme Ltd"


# --- index, rechunk ---------------------------------------------------------------------------


def embed(*args: object, **kw: Any) -> tuple[Any, list[str]]:
    fake = FakeEmbedder()
    with mock.patch.object(cli, "_make_embedder", return_value=fake):
        result = run("index", "--model", "m1", *args, **kw)
    return result, [text for call in fake.calls for text in call]


def test_index_leaves_barred_chunks_out(engine, plain: Path) -> None:  # noqa: F811
    mixed(engine)
    result, texts = embed()
    assert texts == [OWN] and "embedded 1 batches 1" in result.stdout and NOTE in result.stderr
    assert embed()[1] == [] == embed()[1]
    # the finished unit of the run without them does not stop a pack that uses the pages
    assert embed(scope=plain)[1] == [SECRET]


def test_index_embeds_only_the_scope_it_is_given(engine, plain: Path) -> None:  # noqa: F811
    """SITE-710: another scope's pack may exclude other domains, so its chunks are left to it."""
    mixed(engine)
    other, _ = seed(engine, "other", {"/": ["Text of the other scope."]})
    unowned = fetch(engine, None, "https://unowned.example/", ["Text of no entity."])
    with Session(engine) as s, s.begin():
        s.get_one(Entity, other).scope_id = "elsewhere"
    result, texts = embed()
    assert texts == [OWN, "Text of no entity."] and unowned
    assert "1 chunk(s) of other scopes not embedded" in result.stderr
    assert embed()[1] == []
    scope = plain / "scope.yaml"
    text = scope.read_text(encoding="utf-8")
    scope.write_text(re.sub(r"(?m)^id: .*$", "id: elsewhere", text), encoding="utf-8")
    result, texts = embed(scope=plain)
    assert texts == ["Text of the other scope."]
    assert "2 chunk(s)" not in result.stderr  # the barred one, pending for the first scope
    assert "1 chunk(s) of other scopes not embedded" in result.stderr


def test_index_without_scope_is_refused(engine) -> None:  # noqa: F811
    mixed(engine)
    with mock.patch.object(cli, "_make_embedder", side_effect=AssertionError):
        result = CliRunner().invoke(cli.app, ["index", "--model", "m1"])
    assert result.exit_code == 2 and count(engine, Run) == 0


def test_rechunk_sends_no_barred_page_to_the_parser(
    engine,  # noqa: F811
    plain: Path,
    raw: FilesystemBlobStore,
) -> None:
    eid, _ = seed(engine, "acme", {})
    put(engine, raw, eid, "https://acme.example/", b"own")
    sid = put(engine, raw, eid, BARRED, b"barred")
    sent: list[bytes] = []

    def parse(body: bytes, **_: object) -> Any:
        sent.append(body)
        return iter(())

    with mock.patch.object(cli, "parse_and_chunk", parse):
        run("rechunk", "--dry-run", scope=plain)
        assert sent == [b"own", b"barred"]
        sent.clear()
        result = run("rechunk")
    assert sent == [b"own"] and NOTE in result.stderr
    assert "snapshots 1 chunks_before 1 chunks_after 0" in result.stdout
    with Session(engine) as s:  # the barred page keeps its chunks
        assert list(s.scalars(sa.select(ChunkRow.snapshot_id))) == [sid]


# --- readers of stored verdicts ---------------------------------------------------------------


def judge(answer: object, *args: object, **kw: Any) -> tuple[Any, list[str]]:
    return asked("_make_support_check_llm", answer, "support-check", *args, **kw)


def test_support_check(engine, plain: Path, tmp_path: Path) -> None:  # noqa: F811
    """A cell with a barred quote is not judged on the rest: it could be called refuted."""
    eid, own, barred = mixed(engine)
    clean = cell(engine, eid, own)
    both = cell(engine, eid, own, barred, criterion="iso17100")
    out = tmp_path / "out.json"
    result, prompts = judge(NO, "--out", out)
    assert len(prompts) == 1 and SECRET not in prompts[0]
    assert "cells 1 confirmed 0 refuted 1" in result.stdout and NOTE in result.stderr
    assert f"refuted assessment {clean} " in result.stdout
    assert f"refuted assessment {both} " not in result.stdout
    assert "1 stored verdict(s) with 1 quote(s)" in result.stderr
    assert "site-purge" in result.stderr
    assert json.loads(out.read_text())["cells_left_out"] == 1
    with Session(engine) as s:
        assert set(s.scalars(sa.select(sc.SupportCheckRow.value_id))) == {clean}
    _, prompts = judge(NO, scope=plain)
    assert len(prompts) == 2 and any(SECRET in p for p in prompts)
    # answers stored by that run are not reported once the domain is excluded
    result, prompts = judge(NO)
    assert prompts == [] and f"refuted assessment {both} " not in result.stdout
    result, prompts = judge(YES, "--cell", both, code=2)
    assert prompts == [] and "site-purge" in result.stderr


def test_support_check_named_judge_estimate(engine, monkeypatch) -> None:  # noqa: F811
    """The estimate of a paid judge counts only the quotes that are sent."""
    eid, own, barred = mixed(engine)
    cell(engine, eid, own)
    cell(engine, eid, barred, criterion="iso17100")
    result, prompts = asked(
        "_make_support_check_cloud_llm", YES, "support-check", "--judge", "cloud", "--max-usd", 5
    )
    assert "estimate: 1 calls" in result.stdout and len(prompts) == 1


@pytest.mark.parametrize("clean", [True, False])
def test_gold_pick(engine, plain: Path, tmp_path: Path, clean: bool) -> None:  # noqa: F811
    eid, own, barred = mixed(engine)
    cell(engine, eid, own)
    cell(engine, eid, own, barred, criterion="iso17100")

    def pick(**kw: Any) -> tuple[Any, list[str], str]:
        args = ("gold-pick", "--out", tmp_path / "gold", "--clean" if clean else "--no-clean")
        result, prompts = asked("build_llm", {"accept": True, "passages": []}, *args, **kw)
        return result, prompts, (tmp_path / "gold" / "cells.jsonl").read_text(encoding="utf-8")

    _, prompts, cells = pick(scope=plain)
    assert SECRET in cells and any(SECRET in p for p in prompts) is clean
    result, prompts, cells = pick()
    assert len(prompts) == clean and not any(SECRET in p for p in prompts)
    assert SECRET not in cells and len(cells.splitlines()) == 1
    assert "1 stored verdict(s) with 1 quote(s)" in result.stderr and "site-purge" in result.stderr


# --- no exclusions: nothing changes -----------------------------------------------------------


def test_packs_with_and_without_exclusions_share_output_and_units(
    engine,  # noqa: F811
    plain: Path,
    tmp_path: Path,
) -> None:
    """No barred page is stored, so the pack with the exclusion gives the same and reuses it."""
    eid, chunks = seed(engine, "acme", {"/": [OWN]})
    cell(engine, eid, chunks["/"][0])
    cell(engine, eid, criterion="iso17100")
    null: dict[str, object] = {"value": None, "quotes": []}
    silent = {"found": False, "chunk_id": None, "quote": ""}
    stages = ("attributes_extract", "presence-extract", "index")
    repeat: list[Callable[[Path], tuple[Any, list[str]]]] = [
        lambda p: asked("_make_silent_audit_llm", silent, "silent-audit", "--run", 1, scope=p),
        lambda p: (run("attributes-candidates", *ATTRIBUTE, scope=p), []),
        lambda p: (run(*PRESENCE, "--dry-run", scope=p), []),
        lambda p: (run("entity-names", scope=p), []),
        lambda p: asked(
            "build_llm", {"accept": True, "passages": []},
            "gold-pick", "--out", tmp_path / "g", "--clean", scope=p,
        ),
    ]  # fmt: skip
    for call in repeat:
        (a, sent), (b, again) = call(plain), call(EXAMPLE_SCOPE)
        assert (a.stdout, a.stderr, sent) == (b.stdout, b.stderr, again)
    once = [
        lambda p: asked("_make_assess_llm", null, "attributes-extract", "--all", scope=p),
        lambda p: (run(*PRESENCE, scope=p), []),
        lambda p: judge(YES, scope=p),
    ]
    assert [bool(call(plain)[1]) for call in once] == [True, False, True]
    assert embed(scope=plain)[1] == [OWN]
    assert embed(scope=plain)[1] == []
    before = [units(engine, stage) for stage in stages]
    for call in once:
        result, sent = call(EXAMPLE_SCOPE)
        assert sent == [] and "excluded" not in result.stderr
    assert embed()[1] == []
    assert [units(engine, stage) for stage in stages] == before


def test_presence_key_is_that_of_before_this_change(engine) -> None:  # noqa: F811
    """Value of base dde1db3: one entity, one chunk, the example pack."""
    seed(engine, "acme", {"/": [OWN]})
    run(*PRESENCE)
    assert units(engine, "presence-extract") == {("1:site", PINNED)}


PINNED = "9ca0189e20c2113e0d0cb617b8be77ef8dd94a095f51635568ee1aabd4966c34"
