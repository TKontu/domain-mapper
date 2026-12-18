"""CE-01: five explicit cell states, never-0 silent cells, per-column disclosure rate."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.mosaic import render_entity_page, render_mosaic
from core.aggregate import TopicScore, score_topics
from core.cell_state import (
    CELL_STATES,
    EVIDENCED,
    INFERRED,
    NA,
    NOT_STATED,
    REGISTER_NOT_LISTED,
    cell_state,
    disclosure_rate,
    row_cell_state,
)
from core.scope_pack import Rubric, load_scope_pack
from tests.test_aggregate import assessment, criterion, status, topic
from tests.test_mosaic_why import EXPORT, SCORES

EXAMPLE = Path(__file__).resolve().parent.parent / "scopes" / "_example"


@pytest.mark.parametrize(
    ("status_id", "basis", "expected"),
    [
        ("strong", None, EVIDENCED),
        ("weak", "stated", EVIDENCED),
        ("red_flag", "asserted", EVIDENCED),
        ("standard", "inferred", INFERRED),
        ("silent", None, NOT_STATED),
        ("silent", "inferred", NOT_STATED),
        (None, None, NOT_STATED),
        ("na", None, NA),
    ],
)
def test_cell_state_from_stored_fields(
    status_id: str | None, basis: str | None, expected: str
) -> None:
    assert cell_state(status_id, basis) == expected
    assert row_cell_state({"status": status_id, "basis": basis}) == expected


def test_register_states_are_not_derived_from_stored_fields() -> None:
    # Register states come only from an export row's ``register`` key (test_register_cells).
    assert CELL_STATES == (
        EVIDENCED, INFERRED, "register_listed", REGISTER_NOT_LISTED, NOT_STATED, NA
    )  # fmt: skip
    derived = {
        cell_state(s, b)
        for s in (None, "strong", "weak", "red_flag", "silent", "na", "other")
        for b in (None, "stated", "inferred", "asserted")
    }
    assert REGISTER_NOT_LISTED not in derived
    assert derived == {EVIDENCED, INFERRED, NOT_STATED, NA}


def test_disclosure_rate_ignores_na() -> None:
    assert disclosure_rate({EVIDENCED: 1, INFERRED: 1, NOT_STATED: 2, NA: 5}) == 0.5
    assert disclosure_rate({REGISTER_NOT_LISTED: 1, EVIDENCED: 1}) == 0.5
    assert disclosure_rate({NA: 3}) is None


def test_silent_never_scored_even_when_pack_values_it_zero() -> None:
    r = Rubric(
        status_scale=[status("strong", 3), status("silent", 0), status("na", None)],
        topics=[topic("quality", criterion("c1"), criterion("c2"))],
    )
    (score,) = score_topics(r, [assessment("c1", "strong"), assessment("c2", "silent")], ["agency"])
    assert score == TopicScore(
        topic_id="quality", score=3.0, coverage=0.0, applicable=2, scored=1, evidenced=0
    )


def _states(page: str) -> dict[tuple[str, str], str]:
    got = {}
    for part in page.split('<tr data-entity="')[1:]:
        entity = part.split('"')[0]
        states = re.findall(r'<td class="cell[^>]*data-cell-state="([^"]+)"', part)
        keys = [(entity, "iso17100"), (entity, "public_terms")]
        got.update(dict(zip(keys, states, strict=True)))
    return got


def test_mosaic_marks_every_cell_with_its_state_and_headers_with_rate() -> None:
    inferred = {
        "entity_id": 2,
        "criterion_id": "public_terms",
        "status": "standard",
        "basis": "inferred",
    }
    page = render_mosaic(load_scope_pack(EXAMPLE), iter(SCORES), iter([*EXPORT, inferred]))
    assert _states(page) == {
        ("1", "iso17100"): EVIDENCED,
        ("1", "public_terms"): NOT_STATED,
        ("2", "iso17100"): NA,
        ("2", "public_terms"): INFERRED,
        ("3", "iso17100"): NA,
        ("3", "public_terms"): NA,
        ("4", "iso17100"): NOT_STATED,
        ("4", "public_terms"): NOT_STATED,
        ("5", "iso17100"): EVIDENCED,
        ("5", "public_terms"): NOT_STATED,
    }
    rates = re.findall(
        r'<th data-criterion="([^"]+)"[^>]*>[^<]*\s*<br><span[^>]*data-disclosure="([^"]+)"', page
    )
    # iso17100: entities 1 and 5 disclose of 1, 4, 5; public_terms: entity 2 of 1, 2, 4, 5
    assert rates == [("iso17100", "0.67"), ("public_terms", "0.25")]
    for state in CELL_STATES:
        assert f'<li data-cell-state="{state}">' in page


def test_entity_page_marks_cell_state() -> None:
    page = render_entity_page(
        load_scope_pack(EXAMPLE),
        SCORES[0],
        {"iso17100": EXPORT[0], "public_terms": EXPORT[1]},
        "index.html",
    )
    assert re.findall(r'data-cell-state="([^"]+)"', page) == [EVIDENCED, NOT_STATED]


def test_disclosure_count_shares_rate_rules() -> None:
    from app.mosaic import UNVERIFIED
    from core.cell_state import disclosure_count

    assert disclosure_count({EVIDENCED: 1, INFERRED: 1, NOT_STATED: 2, NA: 5}) == (2, 4)
    assert disclosure_count({UNVERIFIED: 1, EVIDENCED: 1}) == (1, 2)
    assert disclosure_count({NA: 3}) == (0, 0)
    assert disclosure_count({}) == (0, 0)


def test_mosaic_rows_show_disclosed_count() -> None:
    inferred = {
        "entity_id": 2,
        "criterion_id": "public_terms",
        "status": "standard",
        "basis": "inferred",
    }
    page = render_mosaic(load_scope_pack(EXAMPLE), iter(SCORES), iter([*EXPORT, inferred]))
    got = re.findall(
        r'<tr data-entity="([^"]+)"><th>[^\n]*\n<br><span[^>]*data-disclosed="(\d+)" data-applicable="(\d+)"'
        r">disclosed \2/\3</span></th>",
        page,
    )
    assert got == [
        ("1", "1", "2"),
        ("2", "1", "1"),
        ("3", "0", "0"),
        ("4", "0", "2"),
        ("5", "1", "2"),
    ]


def test_mosaic_row_count_excludes_hidden_criteria() -> None:
    page = render_mosaic(
        load_scope_pack(EXAMPLE), iter(SCORES), iter(EXPORT), hidden={"public_terms"}
    )
    assert re.findall(r'data-disclosed="(\d+)" data-applicable="(\d+)"', page)[0] == ("1", "1")


def test_entity_page_shows_count_and_rfq_total() -> None:
    page = render_entity_page(
        load_scope_pack(EXAMPLE),
        SCORES[0],
        {"iso17100": EXPORT[0], "public_terms": EXPORT[1]},
        "index.html",
    )
    assert '<p class="disclosure" data-disclosed="1" data-applicable="2">disclosed 1/2</p>' in page
    assert page.index('class="disclosure"') < page.index("<table>")
    assert "<h2>Questions to ask (not publicly stated): 1</h2>" in page


def test_presence_not_stated_status_is_not_stated_cell() -> None:
    """PA-01: a presence ``not_stated`` status is the not-stated cell, never evidenced."""
    assert cell_state("not_stated", None) == NOT_STATED
    assert cell_state("stated", None) == EVIDENCED


# --- CORE-777B: upfront input validation (ValueError, nothing touched on bad input) ---


@pytest.mark.parametrize("bad", [1, 1.5, b"x", ["a"], True])
def test_cell_state_rejects_non_str_status_or_basis(bad: object) -> None:
    with pytest.raises(ValueError, match="status"):
        cell_state(bad, None)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="basis"):
        cell_state("strong", bad)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad", [None, [], "row", 3, [("status", "strong")]])
def test_row_cell_state_rejects_non_mapping_row(bad: object) -> None:
    with pytest.raises(ValueError, match="row"):
        row_cell_state(bad)  # type: ignore[arg-type]


def test_row_cell_state_stays_tolerant_of_odd_register_and_coerces_fields() -> None:
    for register in ("x", 3, ["confirmed"], None):
        assert row_cell_state({"status": "silent", "register": register}) == NOT_STATED
    assert row_cell_state({"status": 5, "basis": 7}) == EVIDENCED  # str()-coerced as before


def test_register_note_validation_and_tolerance() -> None:
    from core.cell_state import register_note

    for tolerated in (None, "x", 3, [], ["confirmed"]):
        assert register_note(tolerated) is None  # type: ignore[arg-type]
    base = {"outcome": "confirmed", "check_date": "2026-01-01"}
    assert register_note(base) == "register: listed (checked 2026-01-01)"
    assert register_note({**base, "matches": None}) == "register: listed (checked 2026-01-01)"
    for bad in ("abc", 5, {"a": 1}):
        with pytest.raises(ValueError, match="matches"):
            register_note({**base, "matches": bad})  # type: ignore[arg-type]
    for bad_m in (["abc"], [None], [3]):
        with pytest.raises(ValueError, match="match"):
            register_note({**base, "matches": bad_m})  # type: ignore[arg-type]
    # other outcomes never read matches
    assert register_note({"outcome": "not_checkable", "matches": "abc"}) is None


_BAD_STATES = [
    None,
    [("evidenced", 1)],
    "evidenced",
    {1: 1},
    {EVIDENCED: True},
    {EVIDENCED: 1.0},
    {EVIDENCED: float("nan")},
    {EVIDENCED: float("inf")},
    {EVIDENCED: -1},
    {EVIDENCED: "1"},
    {EVIDENCED: None},
    {NA: -1},
]


@pytest.mark.parametrize("bad", _BAD_STATES)
def test_disclosure_count_and_rate_reject_bad_states(bad: object) -> None:
    from core.cell_state import disclosure_count

    with pytest.raises(ValueError, match="states"):
        disclosure_count(bad)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="states"):
        disclosure_rate(bad)  # type: ignore[arg-type]


def test_disclosure_accepts_counter_and_zero_counts() -> None:
    from collections import Counter

    from core.cell_state import disclosure_count

    assert disclosure_count(Counter({EVIDENCED: 0, NA: 0})) == (0, 0)
    assert disclosure_rate(Counter({EVIDENCED: 2, NOT_STATED: 2})) == 0.5
