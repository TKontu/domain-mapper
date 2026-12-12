"""UNIT-702: a unit named only in repeated text does not count; declared inflected forms do."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from app import cli
from core import unit_rows
from core.unit_rows import UnitRow, UnitRowsError, repeated_blocks
from tests.test_unit_assessments import _ev, _run
from tests.test_unit_assessments import _row as _criterion
from tests.test_unit_compare import _compare
from tests.test_unit_rows import _row as _item

TEASER = "Acme Oy opens a new hall - read more"
SITE = "https://acme.example"


@pytest.fixture(autouse=True)
def _ignored(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli, "_git_ignored", lambda p: True)


def _unit(*pages: str, checked: tuple[str, ...] = (), names: tuple[str, ...] = ("Acme Oy",)) -> Any:
    """A unit whose stored pages are ``pages``."""
    repeated = repeated_blocks([p] for p in pages)
    return UnitRow(names, frozenset(map(unit_rows.url_key, checked)), repeated=repeated)


# --- repeated blocks --------------------------------------------------------------------------


def test_name_in_a_block_of_three_pages_does_not_count() -> None:
    pages = [f"About group service {n}\n\n{TEASER}" for n in range(3)]
    unit = _unit(*pages)
    assert [unit.counts(f"{SITE}/{n}", lambda t=p: t) for n, p in enumerate(pages)] == [False] * 3


def test_name_on_two_pages_counts_as_an_article_and_its_listing_do() -> None:
    unit = _unit(TEASER, f"News\n{TEASER}", "Group")
    assert unit.counts(f"{SITE}/news", lambda: TEASER) is True


def test_name_outside_the_repeated_block_counts() -> None:
    page = f"Acme Oy prints books.\n{TEASER}"
    unit = _unit(page, f"a\n{TEASER}", f"b\n{TEASER}")
    assert unit.counts(f"{SITE}/print", lambda: page) is True


def test_checked_page_counts_also_when_its_only_mention_repeats() -> None:
    url = f"{SITE}/hall"
    unit = _unit(TEASER, f"a\n{TEASER}", f"b\n{TEASER}", checked=(url,))
    assert unit.counts(url, lambda: TEASER) is True
    assert unit.counts(f"{SITE}/b", lambda: f"b\n{TEASER}") is False


def test_case_and_spacing_do_not_hide_a_repeat() -> None:
    unit = _unit(TEASER, TEASER.upper(), TEASER.replace(" ", "  "))
    assert unit.counts(SITE, lambda: TEASER) is False


def test_versions_of_one_page_are_one_page() -> None:
    assert repeated_blocks([[TEASER, TEASER, TEASER], [TEASER]]) == frozenset()
    assert len(repeated_blocks([[TEASER, TEASER], [TEASER], [f"{TEASER}\n{TEASER}"]])) == 1


def test_removed_block_does_not_join_its_neighbours_into_a_name() -> None:
    page = "Acme\nmenu\nOy"
    unit = _unit(page, "a\nmenu", "b\nmenu")
    assert unit.counts(SITE, lambda: page) is False
    assert unit.counts(SITE, lambda: "Acme\nOy") is True  # a wrapped name still counts


def test_only_digests_are_kept() -> None:
    (block,) = repeated_blocks([[TEASER]] * 3)
    assert isinstance(block, bytes) and len(block) == 16


# --- inflected forms --------------------------------------------------------------------------


def _load(**entry: Any) -> UnitRow:
    return unit_rows.load_unit_rows(json.dumps({"7": entry}), {7})[7]


def test_declared_form_matches_as_whole_words_only() -> None:
    unit = _load(names=["Acme Widgets"], forms=["Acme  Widgetsin", "Acme Widgetsilla"])
    assert unit.names == ("Acme Widgets",)
    assert unit.named_in("ACME Widgetsin tuotteet") and unit.named_in("Acme Widgetsilla on")
    for other in ("Acme Widgetsinia Oy", "Acme Widgetsille", "Acme Widgetshop", "Acme Widget"):
        assert not unit.named_in(other)


def test_no_undeclared_ending_matches() -> None:
    unit = _load(names=["Acme Widgets", "Acme Widgets Oy"])
    assert not unit.named_in("Acme Widgetsin")
    assert unit.named_in("Acme Widgets Oy:n tuotteet")  # an ending after a colon is a new word


@pytest.mark.parametrize(
    ("name", "form"),
    [("Acme Tekniikka", "Acme Tekniikan"), ("Acme Services", "Acme Servicesista")],
)
def test_form_may_change_the_end_of_the_last_word(name: str, form: str) -> None:
    assert _load(names=[name], forms=[form]).named_in(f"x {form} y")


@pytest.mark.parametrize(
    "form",
    [
        "Acme Widgets",  # the name itself
        "Acme Widgets Group",  # another word
        "Acme Widgetsworks",  # more than an ending
        "Beta Widgetsin",  # another first word
        "Acme Gadgetsin",  # another last word
        "Acme Widgets2",  # not letters
        "Widgetsin",
        "Acme Widgets Oyj",  # a legal form is too short to carry an ending
    ],
)
def test_form_that_is_not_a_declared_name_with_an_ending_is_refused(form: str) -> None:
    with pytest.raises(UnitRowsError, match="form"):
        _load(names=["Acme Widgets", "Acme Widgets Oy"], forms=[form])


def test_forms_must_be_a_list_of_strings() -> None:
    for bad in ("Acme Widgetsin", [""], [1]):
        with pytest.raises(UnitRowsError, match="forms"):
            _load(names=["Acme Widgets"], forms=bad)


# --- digest -----------------------------------------------------------------------------------


def test_digest_differs_from_the_one_of_the_earlier_rule_and_follows_the_forms() -> None:
    unit = _load(names=["Acme Widgets"])
    old = json.dumps({"7": [["acme widgets"], []]}, sort_keys=True, ensure_ascii=False)
    digest = unit_rows.declaration_digest({7: unit})
    assert digest != hashlib.sha256(old.encode()).hexdigest()
    with_form = _load(names=["Acme Widgets"], forms=["Acme Widgetsin"])
    assert unit_rows.declaration_digest({7: with_form}) != digest
    same = _load(names=["Acme Widgets"], forms=["ACME  widgetsin"])
    assert unit_rows.declaration_digest({7: same}) == unit_rows.declaration_digest({7: with_form})


def test_digest_does_not_depend_on_the_store() -> None:
    plain, stored = _unit(), _unit(TEASER, f"a\n{TEASER}", f"b\n{TEASER}")
    assert stored.repeated and not plain.repeated
    assert unit_rows.declaration_digest({1: plain}) == unit_rows.declaration_digest({1: stored})


# --- the three commands -----------------------------------------------------------------------

OWN = f"{SITE}/own"
PAGES = {1: f"{SITE}/a", 2: f"{SITE}/b", 3: f"{SITE}/c", 4: OWN}


def _store(path: Path, chunks: list[tuple[int, int, str, int, int]] | None = None) -> None:
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE entity (id INTEGER, name TEXT, primary_domain TEXT);"
        "CREATE TABLE snapshot (id INTEGER, entity_id INTEGER, url TEXT, final_url TEXT,"
        " sha256 TEXT);"
        "CREATE TABLE chunk (snapshot_id INTEGER, seq INTEGER, text TEXT, page INTEGER,"
        " char_start INTEGER, char_end INTEGER);"
        "INSERT INTO entity VALUES (1, 'Acme Oy', 'acme.example'), (2, 'Beta', 'beta.example');"
    )
    for sid, url in PAGES.items():
        con.execute("INSERT INTO snapshot VALUES (?, 1, ?, ?, ?)", (sid, url, url, f"s{sid}"))
    if chunks is None:
        texts = {n: f"Group page {n}\n\n{TEASER}" for n in (1, 2, 3)}
        texts[4] = f"Acme Oy prints.\n\n{TEASER}"
        chunks = [(sid, 0, text, 0, len(text)) for sid, text in texts.items()]
    con.executemany("INSERT INTO chunk VALUES (?, ?, ?, NULL, ?, ?)", chunks)
    con.commit()
    con.close()


def _map(tmp_path: Path) -> Any:
    rows = [_item(1, "service", f"Service {n}", url, f"s{n}") for n, url in PAGES.items()]
    (tmp_path / "items.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    (tmp_path / "tax.json").write_text(json.dumps({"services": {}, "sectors": {}}))
    (tmp_path / "x.jsonl").write_text('{"entity_id": 1}\n{"entity_id": 2}\n')
    (tmp_path / "units.json").write_text('{"1": {"names": ["Acme Oy"]}}')
    args = ["capability-map", "--items", tmp_path / "items.jsonl", "--taxonomy",
            tmp_path / "tax.json", "--export", tmp_path / "x.jsonl", "--out", tmp_path / "o",
            "--entity-names-db", tmp_path / "s.db", "--unit-rows", tmp_path / "units.json"]  # fmt: skip
    return CliRunner().invoke(cli.app, [str(a) for a in args])


def test_capability_map_drops_items_of_pages_with_only_the_teaser(tmp_path: Path) -> None:
    _store(tmp_path / "s.db")
    res = _map(tmp_path)
    assert res.exit_code == 0, res.output
    assert "unit row 1: excluded 3 of 4 items and 3 of 4 pages" in res.output


def test_mosaic_and_compare_drop_evidence_of_pages_with_only_the_teaser(tmp_path: Path) -> None:
    _store(tmp_path / "s.db")
    (tmp_path / "units.json").write_text('{"1": {"names": ["Acme Oy"]}}')
    rows = [_criterion(1, "public_terms", _ev(PAGES[1], 1)),
            _criterion(1, "iso17100", _ev(OWN, 4))]  # fmt: skip
    mosaic = _run(tmp_path, rows, "--out", str(tmp_path / "m.html"))
    for res in (mosaic, _compare(tmp_path)):
        assert res.exit_code == 0, res.output
        assert "unit row 1: excluded 1 of 2 criteria and 1 of 2 evidence rows" in res.output


def test_overlapping_chunks_do_not_leave_a_cut_teaser_behind(tmp_path: Path) -> None:
    """The second chunk repeats the end of the first, from the middle of the teaser's line."""
    chunks = []
    for sid in PAGES:
        text = f"Group page {sid}\n\nNews: {TEASER}\n\nEnd of page {sid}"
        start, stop = text.index("Acme"), text.index(" - read") - sid  # cut at another place
        chunks += [(sid, 0, text[:stop], 0, stop), (sid, 1, text[start:], start, len(text))]
    _store(tmp_path / "s.db", chunks)
    res = _map(tmp_path)
    assert "unit row 1: excluded 4 of 4 items and 4 of 4 pages" in res.output
