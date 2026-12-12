"""UNIT-701: ``compare`` under the unit-row rule, and the marker ``capability-map`` checks."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from app import cli
from app.mosaic import entity_slug
from core import unit_rows
from tests.test_unit_assessments import GONE, GROUP, LISTED, OWN, _ev, _row, _run
from tests.test_unit_rows import _args as _map_args

NAMES = {"1": {"names": ["Acme Oy"], "pages": [LISTED]}}


@pytest.fixture(autouse=True)
def _ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_git_ignored", lambda p: True)


def _mosaic(tmp_path: Path, rows: list[dict[str, Any]], *extra: str, **kw: Any) -> str:
    res = _run(tmp_path, rows, "--out", str(tmp_path / "m.html"), *extra, **kw)
    assert res.exit_code == 0, res.output
    return (tmp_path / "m.html").read_text()


def _compare(tmp_path: Path, *extra: str, declare: bool = True, pair: str = "12") -> Any:
    """``compare`` of the inputs that the last :func:`_mosaic` call wrote."""
    args = ["compare", "--scope", str(EXAMPLE), "--scores", str(tmp_path / "scores.jsonl"),
            "--export", str(tmp_path / "export.jsonl"), "--out", str(tmp_path / "c.html")]  # fmt: skip
    for entity in pair:
        args += ["--entity", entity]
    if declare:
        args += ["--unit-rows", str(tmp_path / "units.json")]
        args += ["--entity-names-db", str(tmp_path / "s.db")]
    return CliRunner().invoke(cli.app, [*args, *extra])


EXAMPLE = Path(__file__).resolve().parent.parent / "scopes" / "_example"


def _page(tmp_path: Path, *extra: str, **kw: Any) -> str:
    res = _compare(tmp_path, *extra, **kw)
    assert res.exit_code == 0, res.output
    return (tmp_path / "c.html").read_text()


def _tds(html: str) -> list[str]:
    return re.findall(r"<td.*?</td>", html, re.S)


def _column(page: str, n: int) -> list[str]:
    """Column ``n`` of a comparison page, top to bottom: topic, criterion, topic, criterion."""
    return [_tds(tr)[n] for tr in page.split("<tr")[2:]]


def _mosaic_row(page: str, entity: int) -> list[str]:
    cells = _tds(page.split(f'<tr data-entity="{entity}">')[1].split("</tr>")[0])
    return [c for c in cells if "data-attribute" not in c]


def _topic_text(cell: str) -> str:
    """A topic cell without the scored/applicable count, which ``compare`` never shows."""
    return re.sub(r" \(\d+/\d+\)", "", cell)


# --- compare ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "rows",
    [
        [_row(1, "public_terms", _ev(GROUP, 1)), _row(1, "iso17100", _ev(OWN, 2))],
        [_row(1, "public_terms", _ev(GROUP, 1), _ev(OWN, 2))],  # partly; iso17100 has no row
        [_row(1, "public_terms", _ev(GONE, 9)), _row(1, "iso17100")],
        [_row(1, "public_terms", status="silent", abstain_reason="not_addressed")],
        [_row(1, "iso17100", _ev(GROUP, 1), register={"outcome": "not_found"})],
    ],
)
def test_declared_row_shows_the_same_cells_as_in_the_mosaic(
    tmp_path: Path, rows: list[dict[str, Any]]
) -> None:
    mosaic = _mosaic(tmp_path, [*rows, _row(2, "public_terms", _ev(GROUP, 1))])
    column = _column(_page(tmp_path), 0)
    assert len(column) == 4
    assert column == [_topic_text(c) for c in _mosaic_row(mosaic, 1)]


def test_group_status_quote_and_score_are_gone_and_the_other_row_is_unchanged(
    tmp_path: Path,
) -> None:
    rows = [_row(e, "public_terms", _ev(GROUP, 1)) for e in (1, 2)]
    _mosaic(tmp_path, rows)
    plain = _page(tmp_path, declare=False)
    res = _compare(tmp_path)
    page = (tmp_path / "c.html").read_text()
    assert "unit row 1: excluded 1 of 1 criteria and 1 of 1 evidence rows" in res.output
    own = "".join(_column(page, 0))
    assert GROUP not in own and "why 1" not in own and 'data-status="strong"' not in own
    assert "the stored evidence is about the group, not the unit" in own
    assert own.count("2.75") == 1 and own.count("not shown: based on evidence") == 1
    assert _column(page, 1) == _column(plain, 1)
    assert GROUP in "".join(_column(page, 1))


def test_only_differences_uses_the_filtered_statuses(tmp_path: Path) -> None:
    rows = [_row(e, "public_terms", _ev(GROUP, 1)) for e in (1, 2)]
    rows += [_row(1, "iso17100", _ev(GROUP, 1)), _row(2, "iso17100", status="silent")]
    _mosaic(tmp_path, rows)
    shown = r'data-criterion="(\w+)"'
    plain = _page(tmp_path, "--only-differences", declare=False)
    assert re.findall(shown, plain) == ["iso17100"]
    assert re.findall(shown, _page(tmp_path, "--only-differences")) == ["public_terms"]


def test_declared_row_that_is_not_selected_is_not_read_or_reported(tmp_path: Path) -> None:
    _mosaic(tmp_path, [_row(e, "public_terms", _ev(GROUP, 1)) for e in (1, 2)])
    for name in ("scores", "export"):
        path = tmp_path / f"{name}.jsonl"
        line = json.loads(path.read_text().splitlines()[1])
        path.write_text(path.read_text() + json.dumps({**line, "entity_id": 3}) + "\n")
    plain = _page(tmp_path, declare=False, pair="23")
    res = _compare(tmp_path, pair="23")
    assert res.exit_code == 0 and "unit row" not in res.output
    page = (tmp_path / "c.html").read_text()
    assert [_column(page, n) for n in (0, 1)] == [_column(plain, n) for n in (0, 1)]


@pytest.mark.parametrize(
    ("doc", "message"),
    [('{"5": {"names": ["X"]}}', "not in the map"), ('{"1": {"names": []}}', "name"), ("{", "JSON")],
)
def test_bad_declaration_fails_as_in_the_mosaic(tmp_path: Path, doc: str, message: str) -> None:
    rows = [_row(1, "public_terms", _ev(GROUP, 1))]
    _mosaic(tmp_path, rows)
    (tmp_path / "units.json").write_text(doc)
    other = _run(tmp_path, rows, "--out", str(tmp_path / "m2.html"))
    res = _compare(tmp_path)
    assert message in res.output and not (tmp_path / "c.html").exists()
    assert (res.exit_code, res.output) == (other.exit_code, other.output)
    assert res.exit_code == 2


def test_missing_store_or_file_exits_2(tmp_path: Path) -> None:
    _mosaic(tmp_path, [_row(1, "public_terms", _ev(GROUP, 1))])
    units, db = ["--unit-rows", str(tmp_path / "units.json")], ["--entity-names-db"]
    for extra, message in (
        (units, "--entity-names-db"),
        ([*units, *db, str(tmp_path / "no.db")], "cannot read page text"),
        ([*db, str(tmp_path / "s.db"), "--unit-rows", str(tmp_path / "no.json")], "unit rows"),
        ([*db, str(tmp_path / "s.db")], "--unit-rows"),
    ):
        res = _compare(tmp_path, *extra, declare=False)
        assert res.exit_code == 2 and message in res.output
        assert not (tmp_path / "c.html").exists()


def test_malformed_line_still_exits_1_with_the_option(tmp_path: Path) -> None:
    _mosaic(tmp_path, [_row(1, "public_terms", _ev(GROUP, 1))])
    with (tmp_path / "export.jsonl").open("a") as handle:
        handle.write("{not json\n")
    assert _compare(tmp_path).exit_code == 1


# --- marker -----------------------------------------------------------------------------------


def _units(doc: dict[str, Any]) -> dict[int, unit_rows.UnitRow]:
    return unit_rows.load_unit_rows(json.dumps(doc), {1, 2})


def test_digest_follows_the_meaning_of_the_declaration() -> None:
    base = unit_rows.declaration_digest(_units({"1": {"names": ["Acme Oy", "Acme"]}}))
    same = {"1": {"pages": [], "names": ["ACME", "acme  oy"]}}
    assert unit_rows.declaration_digest(_units(same)) == base
    for doc in (
        {"1": {"names": ["Acme Oy"]}},
        {"1": {"names": ["Acme Oy", "Acme"], "pages": [LISTED]}},
        {"2": {"names": ["Acme Oy", "Acme"]}},
        {"1": {"names": ["Acme Oy", "Acme"]}, "2": {"names": ["Beta"]}},
    ):
        assert unit_rows.declaration_digest(_units(doc)) != base


def test_marker_round_trip_and_only_from_the_head() -> None:
    digest = unit_rows.declaration_digest(_units(NAMES))
    tag = unit_rows.page_marker(digest)
    assert unit_rows.marked_digest(f"<html><head>{tag}</head><body></body></html>") == digest
    assert unit_rows.marked_digest(f"<html><head></head><body>{tag}</body></html>") is None
    assert "acme" not in tag.casefold()


def test_mosaic_marks_its_page_and_the_pages_of_declared_rows_only(tmp_path: Path) -> None:
    rows = [_row(e, "public_terms", _ev(GROUP, 1)) for e in (1, 2)]
    pages = tmp_path / "pages"
    digest = unit_rows.declaration_digest(_units(NAMES))
    mosaic = _mosaic(tmp_path, rows, "--entity-dir", str(pages))
    read = [(pages / f"{entity_slug(e)}.html").read_text() for e in ("1", "2")]
    assert [unit_rows.marked_digest(t) for t in (mosaic, *read)] == [digest, digest, None]
    plain = _mosaic(tmp_path, rows, "--entity-dir", str(pages), declare=False)
    assert "unit-rows" not in plain + (pages / f"{entity_slug('1')}.html").read_text()


# --- capability-map ---------------------------------------------------------------------------


def _src(tmp_path: Path, doc: dict[str, Any] | None) -> Path:
    """Entity pages and a mosaic as ``mosaic`` writes them, under ``doc`` or without the rule."""
    work = tmp_path / "mosaic"
    work.mkdir(exist_ok=True)
    if doc is not None:
        (work / "units.json").write_text(json.dumps(doc))
    rows = [_row(e, "public_terms", _ev(GROUP, 1)) for e in (1, 2)]
    root = ["--review-root", str(work / "root"), "--refresh-own"]
    res = _run(work, rows, *root, declare=doc is not None)
    assert res.exit_code == 0, res.output
    return work / "root" / "pages"


def _map(tmp_path: Path, args: list[str], src: Path, out: str = "o", units: bool = True) -> Any:
    extra = ["--unit-rows", str(tmp_path / "units.json")] if units else []
    args = [*args, "--out", str(tmp_path / out), "--entity-pages", str(src), *extra]
    res = CliRunner().invoke(cli.app, args)
    assert res.exit_code == 0, res.output
    return res


def _warnings(res: Any) -> list[str]:
    return [x for x in res.stderr.splitlines() if x.startswith("warning: unit rows")]


def test_map_is_silent_for_pages_made_with_the_same_declaration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _map_args(tmp_path, monkeypatch)
    assert _warnings(_map(tmp_path, args, _src(tmp_path, NAMES))) == []
    # its own output keeps the markers, so it can be read again
    assert _warnings(_map(tmp_path, args, tmp_path / "o" / "pages", "o2")) == []


@pytest.mark.parametrize(
    ("doc", "word", "pages"),
    [
        (None, "without the unit-row rule", ["1"]),
        ({"1": {"names": ["Acme"]}}, "with a different declaration", ["1"]),
        ({**NAMES, "2": {"names": ["Beta"]}}, "with a different declaration", ["1", "2"]),
    ],
)
def test_map_warns_about_pages_made_otherwise(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    doc: dict[str, Any] | None,
    word: str,
    pages: list[str],
) -> None:
    args = _map_args(tmp_path, monkeypatch)
    found = _warnings(_map(tmp_path, args, _src(tmp_path, doc)))
    assert len(found) == len(pages) + 1 and all(word in w for w in found)
    for eid, line in zip(pages, found, strict=False):
        assert f"the page of entity {eid} " in line
    assert "the mosaic " in found[-1]
    assert "Acme" not in "".join(found) and "http" not in "".join(found)


def test_map_warning_changes_no_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    args = _map_args(tmp_path, monkeypatch)
    src = _src(tmp_path, None)
    assert _warnings(_map(tmp_path, args, src))
    with monkeypatch.context() as m:
        m.setattr(cli, "_unit_page_warning", lambda *a, **k: None)
        assert not _warnings(_map(tmp_path, args, src, "quiet"))
    one, two = (
        {p.relative_to(d): p.read_bytes() for p in d.rglob("*") if p.is_file()}
        for d in (tmp_path / "o", tmp_path / "quiet")
    )
    assert one == two


def test_map_without_the_option_does_not_warn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _map_args(tmp_path, monkeypatch)
    for doc in (NAMES, None):
        assert _warnings(_map(tmp_path, args, _src(tmp_path, doc), units=False)) == []
