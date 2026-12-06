"""SO-09 (D-014, 1B): per-criterion formal-notice flag; offline, SQLite, fake model."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml
from sqlalchemy.orm import Session

import core.understand as understand_module
from core.digest import build_digest
from core.runs import Run
from core.scope_pack import ScopePackError, formal_notice_ages, load_scope_pack
from core.understand import GroundedQuote, _confidence, formal_notice_eligible, understand_entity
from tests.test_understand import (
    EXAMPLE_SCOPE,
    OFFERINGS,
    OID,
    SVC,
    FakeLLM,
    engine,  # noqa: F401  (fixture)
    item,
    response,
    seed,
)

TODAY = date(2026, 12, 5)


def _pack(tmp_path: Path, **criterion: object) -> Path:
    """Copy of ``scopes/_example`` whose first criterion requires ``OID`` plus ``criterion``."""
    dest = tmp_path / "pack"
    dest.mkdir()
    for f in EXAMPLE_SCOPE.glob("*.yaml"):
        (dest / f.name).write_text(f.read_text())
    rubric = yaml.safe_load((dest / "rubric.yaml").read_text())
    first = rubric["topics"][0]["criteria"][0]
    first["requires"] = [OID]
    first.update(criterion)
    (dest / "rubric.yaml").write_text(yaml.safe_dump(rubric))
    return dest


def _quote(tier: str | None, *, notice: bool = False, sid: int = 1) -> GroundedQuote:
    return GroundedQuote(1, "q", "exact", ("process_detail",), sid, tier, None, notice)


# --- pack schema -----------------------------------------------------------------------------


def test_flag_off_by_default_and_hash_unchanged(tmp_path) -> None:
    pack = load_scope_pack(EXAMPLE_SCOPE)
    for t in pack.rubric.topics:
        for c in t.criteria:
            assert not c.accepts_formal_notices and c.formal_notice_max_age_years == 5
            assert "formal_notice" not in c.canonical_json()
    assert formal_notice_ages(pack) == {}


def test_flag_parsed_and_mapped_to_required_offerings(tmp_path) -> None:
    pack = load_scope_pack(
        _pack(tmp_path, accepts_formal_notices=True, formal_notice_max_age_years=3)
    )
    c = pack.rubric.topics[0].criteria[0]
    assert c.accepts_formal_notices and c.formal_notice_max_age_years == 3
    assert '"accepts_formal_notices":true' in c.canonical_json()
    assert formal_notice_ages(pack) == {OID: 3}


@pytest.mark.parametrize(
    "bad",
    [
        {"accepts_formal_notices": "yes"},
        {"accepts_formal_notices": 1},
        {"formal_notice_max_age_years": "5"},
        {"formal_notice_max_age_years": 2.5},
        {"formal_notice_max_age_years": 0},
    ],
)
def test_bad_types_raise_pack_error(tmp_path, bad) -> None:
    with pytest.raises(ScopePackError):
        load_scope_pack(_pack(tmp_path, **bad))


# --- eligibility and confidence --------------------------------------------------------------


def test_eligibility_rules() -> None:
    fresh = datetime(2024, 1, 1, tzinfo=UTC)
    assert formal_notice_eligible("third_party", fresh, 5, TODAY)
    assert formal_notice_eligible("third_party", date(2021, 12, 5), 5, TODAY)
    assert not formal_notice_eligible("third_party", date(2021, 12, 4), 5, TODAY)  # stale
    assert not formal_notice_eligible("third_party", None, 5, TODAY)  # undated
    assert not formal_notice_eligible("third_party", fresh, None, TODAY)  # flag off
    assert not formal_notice_eligible("marketing_page", fresh, 5, TODAY)
    leap = date(2028, 2, 29)
    assert formal_notice_eligible("third_party", date(2025, 2, 28), 3, leap)
    assert not formal_notice_eligible("third_party", date(2025, 2, 27), 3, leap)


def test_confidence_third_party_medium_only_as_notice() -> None:
    assert _confidence([_quote("third_party")]) == "low"
    assert _confidence([_quote("third_party", notice=True)]) == "medium"


def test_third_party_notice_never_reaches_high() -> None:
    two = [_quote("third_party", notice=True, sid=1), _quote("third_party", notice=True, sid=2)]
    assert _confidence(two) == "medium"
    # beside a page that cannot establish on its own, still not high
    low_page = replace(_quote("marketing_page", sid=2), markers=())
    assert _confidence([_quote("third_party", notice=True), low_page]) == "medium"


# --- understand_entity -----------------------------------------------------------------------


def _run(engine, monkeypatch, notices, *, fetched: datetime | None) -> str:  # noqa: F811
    eid, ids = seed(engine, "acme", {"/services/translation": [SVC]})
    cid = ids["/services/translation"][0]
    monkeypatch.setattr(
        understand_module,
        "chunk_sources",
        lambda _e, chunks, _t: {c: ("third_party", None) for c in chunks},
    )
    pages = {cid: ("https://x.example", fetched)} if fetched is not None else {}
    monkeypatch.setattr(understand_module, "chunk_pages", lambda _e, _c: pages)
    d = build_digest(engine, eid)
    with Session(engine) as session, session.begin():
        run = Run(stage="understand", status="running")
        session.add(run)
        session.flush()
        rid = run.id
    u = understand_entity(
        engine,
        FakeLLM(response([item([(cid, SVC, ["process_detail"])])])),
        rid,
        d,
        OFFERINGS,
        formal_notices=notices,
        today=TODAY,
    )
    [it] = u.items
    return it.confidence


def test_flag_off_unchanged(engine, monkeypatch) -> None:  # noqa: F811
    assert _run(engine, monkeypatch, None, fetched=datetime(2026, 1, 1, tzinfo=UTC)) == "low"


def test_other_offering_unchanged(engine, monkeypatch) -> None:  # noqa: F811
    fresh = datetime(2026, 1, 1, tzinfo=UTC)
    assert _run(engine, monkeypatch, {"other": 5}, fetched=fresh) == "low"


def test_flag_on_fresh_is_medium(engine, monkeypatch) -> None:  # noqa: F811
    fresh = datetime(2026, 1, 1, tzinfo=UTC)
    assert _run(engine, monkeypatch, {OID: 5}, fetched=fresh) == "medium"


def test_flag_on_stale_is_low(engine, monkeypatch) -> None:  # noqa: F811
    stale = datetime(2019, 1, 1, tzinfo=UTC)
    assert _run(engine, monkeypatch, {OID: 5}, fetched=stale) == "low"


def test_flag_on_undated_is_low(engine, monkeypatch) -> None:  # noqa: F811
    assert _run(engine, monkeypatch, {OID: 5}, fetched=None) == "low"


# --- production wiring (round 476/A2): the CLI passes the pack's notice ages ------------------


@pytest.mark.parametrize("path", [(), ("--path", "map-reduce")], ids=["long", "map-reduce"])
@pytest.mark.parametrize(
    ("criterion", "expected"),
    [
        ({"accepts_formal_notices": True, "formal_notice_max_age_years": 3}, {OID: 3}),
        ({}, {}),
    ],
    ids=["flagged", "unflagged"],
)
def test_cli_understand_passes_the_pack_notice_ages(
    engine,  # noqa: F811
    tmp_path,
    monkeypatch,
    path,
    criterion,
    expected,
) -> None:
    import app.cli as cli
    import core.understand_mapreduce as mapreduce_module
    from tests import test_formal_documents as fd

    pack = _pack(tmp_path, **criterion)
    assert formal_notice_ages(load_scope_pack(pack)) == expected
    eid, _ = seed(engine, "acme", {"/": ["Welcome."]})
    run = fd.Run(tmp_path, fd.pdf(engine, eid, "/price-list.pdf")[0])
    monkeypatch.setattr(fd, "scope", lambda *_: pack)
    seen: list[object] = []

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs.get("formal_notices"))
        return understand_entity(*args, **kwargs)

    monkeypatch.setattr(cli, "understand_entity", spy)
    monkeypatch.setattr(mapreduce_module, "understand_entity", spy)
    run.understand(eid, *path)
    assert seen == [expected]
