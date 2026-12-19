"""Tests for DEDUPE-778 ``core.entity_duplicates`` and ``landscape entity-duplicates``."""

from __future__ import annotations

import hashlib
import json
import math
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core import entity_duplicates as ed
from core.entity_merge import merge_entities
from core.entity_store import Entity
from core.snapshot_store import SnapshotRow
from tests.test_understand import EXAMPLE_SCOPE, engine, seed  # noqa: F401


def _texts(prefix: str, n: int) -> list[str]:
    return [f"{prefix} paragraph {i}" for i in range(n)]


def _set(engine, eid: int, **values: object) -> None:  # noqa: F811
    with engine.begin() as conn:
        conn.execute(sa.update(Entity).where(Entity.id == eid).values(**values))


def _find(engine, **kwargs: object) -> list[ed.DuplicatePair]:  # noqa: F811
    return ed.find_duplicates(engine, "example", **kwargs)  # type: ignore[arg-type]


def _ids(pairs: list[ed.DuplicatePair]) -> list[tuple[int, int]]:
    return [(p.first, p.second) for p in pairs]


def _cli(*args: str):
    return CliRunner().invoke(cli.app, ["entity-duplicates", "--scope", str(EXAMPLE_SCOPE), *args])


def test_full_overlap_found_across_pages_and_whitespace(engine) -> None:  # noqa: F811
    a, _ = seed(engine, "one", {"/": ["alpha  beta", "gamma"], "/x": ["delta\n epsilon", "  "]})
    b, _ = seed(engine, "two", {"/": [" alpha beta ", "gamma", "gamma", "delta epsilon"]})
    _set(engine, b, status="unscreened")
    seed(engine, "three", {"/": _texts("unrelated", 4)})
    (pair,) = _find(engine)
    assert pair == ed.DuplicatePair(a, b, "in_scope", "unscreened", 3, 3, 3)
    assert pair.share == 1.0


def test_share_is_of_the_smaller_entity(engine) -> None:  # noqa: F811
    common = _texts("common", 4)
    a, _ = seed(engine, "big", {"/": common + _texts("big", 16)})
    b, _ = seed(engine, "small", {"/": common + _texts("small", 1)})
    (pair,) = _find(engine)  # 4 of 5 is exactly the default share
    assert (pair.first, pair.second) == (a, b)
    assert (pair.shared, pair.first_texts, pair.second_texts) == (4, 20, 5)
    assert pair.share == 0.8
    assert (pair.source, pair.into) == (b, a)  # the side with less text is folded away


def test_below_either_threshold_not_listed(engine) -> None:  # noqa: F811
    seed(engine, "few1", {"/": _texts("few", 2)})
    seed(engine, "few2", {"/": _texts("few", 2)})
    common = _texts("common", 3)
    seed(engine, "part1", {"/": common + _texts("part1", 1)})
    seed(engine, "part2", {"/": common + _texts("part2", 1)})
    assert _find(engine) == []
    assert len(_find(engine, min_shared=2)) == 1
    assert len(_find(engine, min_share=0.75)) == 1


def test_merged_and_other_scope_left_out(engine) -> None:  # noqa: F811
    texts = _texts("same", 3)
    a, _ = seed(engine, "keep", {"/": texts})
    b, _ = seed(engine, "gone", {"/": texts})
    c, _ = seed(engine, "foreign", {"/": texts})
    _set(engine, c, scope_id="other")
    assert _ids(_find(engine)) == [(a, b)]
    merge_entities(engine, "example", b, a, apply=True)
    assert _find(engine) == []


def test_only_current_page_text_counts(engine) -> None:  # noqa: F811
    old = _texts("old", 3)
    a, _ = seed(engine, "moved", {"/": old, "/new": _texts("new", 3)})
    seed(engine, "other", {"/": old})
    assert len(_find(engine, min_share=0.5)) == 1
    with Session(engine) as session, session.begin():  # both snapshots are now one page
        snaps = session.scalars(
            sa.select(SnapshotRow).where(SnapshotRow.entity_id == a).order_by(SnapshotRow.id)
        ).all()
        snaps[0].final_url = snaps[1].final_url
        snaps[0].fetched_at = datetime.now(UTC) - timedelta(days=1)
    assert _find(engine, min_share=0.5) == []


def test_widely_shared_text_is_ignored(engine, monkeypatch) -> None:  # noqa: F811
    monkeypatch.setattr(ed, "MAX_HOLDERS", 3)
    notice = _texts("notice", 3)
    own = _texts("own", 3)
    a, _ = seed(engine, "a", {"/": notice + own})
    b, _ = seed(engine, "b", {"/": notice + own})
    seed(engine, "c", {"/": notice})
    (first, *rest) = _find(engine)
    assert len(rest) == 2 and first.shared == 6  # three holders: still counted
    seed(engine, "d", {"/": notice})
    (pair,) = _find(engine)  # four holders: in neither the shared nor the distinct counts
    assert pair == ed.DuplicatePair(a, b, "in_scope", "in_scope", 3, 3, 3)


def test_pair_work_is_bounded_by_the_constant(engine) -> None:  # noqa: F811
    for i in range(ed.MAX_HOLDERS + 1):
        seed(engine, f"e{i}", {"/": _texts("boilerplate", 3)})
    assert _find(engine, min_shared=1, min_share=0.0) == []


def test_order_is_deterministic(engine) -> None:  # noqa: F811
    two = _texts("two", 4)
    c, _ = seed(engine, "c", {"/": two})
    d, _ = seed(engine, "d", {"/": [*two[:3], "only d"]})
    three = _texts("three", 3)
    e, _ = seed(engine, "e", {"/": three})
    f, _ = seed(engine, "f", {"/": three})
    g, _ = seed(engine, "g", {"/": three})
    five = _texts("five", 5)
    h, _ = seed(engine, "h", {"/": five})
    i, _ = seed(engine, "i", {"/": five})
    expected = [(h, i), (e, f), (e, g), (f, g), (c, d)]  # share, then shared, then ids
    assert _ids(_find(engine, min_share=0.5)) == expected
    assert _ids(_find(engine, min_share=0.5, batch=1)) == expected


def test_status_filter_keeps_pairs_with_one_side(engine) -> None:  # noqa: F811
    ids = [seed(engine, f"n{i}", {"/": _texts("same", 3)})[0] for i in range(3)]
    _set(engine, ids[0], status="unscreened")
    assert _ids(_find(engine, status="unscreened")) == [(ids[0], ids[1]), (ids[0], ids[2])]
    assert len(_find(engine, status="in_scope")) == 3
    assert _find(engine, status="borderline") == []


def test_cli_output_json_and_database_unchanged(engine, tmp_path) -> None:  # noqa: F811
    a, _ = seed(engine, "one", {"/": _texts("same", 3)})
    b, _ = seed(engine, "two", {"/": _texts("same", 3)})
    engine.dispose()
    db = tmp_path / "dm.sqlite"
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    out = tmp_path / "pairs.json"
    result = _cli("--out", str(out))
    assert result.exit_code == 0, result.output
    hint = f"uv run landscape entity-merge --scope {EXAMPLE_SCOPE} --source {b} --into {a}"
    assert result.output.splitlines() == [
        f"entities {a} {b} status in_scope in_scope shared 3 distinct 3 3 share 1.000",
        f"  dry run: {hint}",
        "pairs 1",
    ]
    assert json.loads(out.read_text(encoding="utf-8")) == {
        "pairs": [
            {
                "entities": [a, b],
                "statuses": ["in_scope", "in_scope"],
                "shared": 3,
                "distinct": [3, 3],
                "share": 1.0,
                "merge_dry_run": hint,
            }
        ]
    }
    assert not (tmp_path / "pairs.json.tmp").exists()
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_cli_writes_no_schema_to_an_unprepared_database(tmp_path, monkeypatch) -> None:
    monkeypatch.chdir(tmp_path)
    db = tmp_path / "empty.sqlite"
    monkeypatch.setenv("DM_DATABASE_URL", f"sqlite:///{db}")
    missing = _cli()
    assert missing.exit_code == 2 and "database" in missing.output
    assert not db.exists()
    db.touch()
    assert _cli().exit_code == 2
    assert db.read_bytes() == b""


def test_cli_reads_a_database_opened_read_only(engine, tmp_path, monkeypatch) -> None:  # noqa: F811
    seed(engine, "one", {"/": _texts("same", 3)})
    seed(engine, "two", {"/": _texts("same", 3)})
    url = f"sqlite:///file:{tmp_path / 'dm.sqlite'}?mode=ro&uri=true"
    monkeypatch.setenv("DM_DATABASE_URL", url)
    result = _cli()
    assert result.exit_code == 0, result.output
    assert result.output.splitlines()[-1] == "pairs 1"


@pytest.mark.parametrize(
    "args",
    [
        ("--min-share", "1.1"),
        ("--min-share", "-0.1"),
        ("--min-share", "nan"),
        ("--min-share", "inf"),
        ("--min-shared", "0"),
        ("--status", "  "),
    ],
)
def test_cli_bad_arguments_exit_2_before_the_database(monkeypatch, args) -> None:
    def refuse(*_: object) -> None:
        raise AssertionError("the database must not be opened")

    monkeypatch.setattr(cli, "create_db_engine", refuse)
    result = _cli(*args)
    assert result.exit_code == 2, result.output
    assert "error" in result.output.lower()


@pytest.mark.parametrize(
    "kwargs",
    [
        {"min_shared": 0},
        {"min_shared": True},
        {"min_share": math.nan},
        {"min_share": 2},
        {"min_share": "1"},
        {"status": ""},
        {"batch": 0},
    ],
)
def test_bad_arguments_raise_before_the_database(kwargs) -> None:
    with pytest.raises(ValueError):
        ed.find_duplicates(None, "example", **kwargs)  # type: ignore[arg-type]
