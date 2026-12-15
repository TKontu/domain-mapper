"""TENDER-MATCH (r581): pack tender_query validation and the pure award matcher."""

from __future__ import annotations

import shutil
from datetime import date
from pathlib import Path

import pytest
import yaml

from adapters.ted_notice import Bidder as TenderBidder
from adapters.ted_notice import NoticeTenders as TenderNotice
from adapters.ted_notice import Tender as NoticeTender
from core.scope_pack import ScopePackError, load_scope_pack
from core.tender_match import (
    Match,
    MatchEntity,
    award_outcome,
    in_window,
    match_award,
    normalise_supplier,
    window_start,
)

EXAMPLE = Path(__file__).resolve().parents[1] / "scopes" / "_example"


def _pack_with(tmp_path: Path, source: dict[str, object]) -> Path:
    dst = tmp_path / "pack"
    shutil.copytree(EXAMPLE, dst)
    data = yaml.safe_load((dst / "sources.yaml").read_text())
    data["sources"] = [s for s in data["sources"] if s["adapter"] != "ted_api"] + [source]
    (dst / "sources.yaml").write_text(yaml.safe_dump(data))
    return dst


def test_example_pack_declares_neutral_tender_query() -> None:
    pack = load_scope_pack(EXAMPLE)
    ted = [s for s in pack.sources.sources if s.adapter == "ted_api"]
    assert len(ted) == 1
    query = ted[0].tender_query
    assert query is not None and query.cpv == ["79530000"] and query.years == 5


@pytest.mark.parametrize(
    "query",
    [
        {"cpv": ["7953000"]},  # 7 digits
        {"cpv": ["79530000-1x"]},
        {"cpv": []},
        {"cpv": ["79530000"], "countries": ["fin"]},
        {"cpv": ["79530000"], "years": 0},
    ],
)
def test_bad_tender_query_is_refused(tmp_path: Path, query: dict[str, object]) -> None:
    src = {"id": "ted", "role": "discovery", "adapter": "ted_api", "access": "public",
           "licence": "open", "tender_query": query}  # fmt: skip
    with pytest.raises(ScopePackError):
        load_scope_pack(_pack_with(tmp_path, src))


def test_ted_source_requires_query_and_query_requires_ted(tmp_path: Path) -> None:
    src = {"id": "ted", "role": "discovery", "adapter": "ted_api"}
    with pytest.raises(ScopePackError):
        load_scope_pack(_pack_with(tmp_path, src))
    other = {"id": "x", "role": "discovery", "adapter": "web_search",
             "tender_query": {"cpv": ["79530000"]}}  # fmt: skip
    with pytest.raises(ScopePackError):
        load_scope_pack(_pack_with(tmp_path / "b", other))


def test_check_digit_is_accepted(tmp_path: Path) -> None:
    src = {"id": "ted", "role": "discovery", "adapter": "ted_api",
           "tender_query": {"cpv": ["79530000-8"], "countries": ["FI"]}}  # fmt: skip
    pack = load_scope_pack(_pack_with(tmp_path, src))
    query = next(s for s in pack.sources.sources if s.id == "ted").tender_query
    assert query is not None and query.countries == ["FI"]


ENTITIES = [
    MatchEntity(1, "Widget Works Oy", ("1234567-8",)),
    MatchEntity(2, "Gadget AB"),
    MatchEntity(3, "Twin Co Ltd"),
    MatchEntity(4, "TWIN CO GmbH"),
]


def test_identifier_match_wins_over_name() -> None:
    assert match_award("Gadget AB", ["12345678"], ENTITIES).entity_ids == (1,)
    assert match_award("Gadget AB", ["12345678"], ENTITIES).outcome == "id"


def test_name_match_with_legal_form_normalisation() -> None:
    assert normalise_supplier("WIDGET WORKS, OYJ") == "widget works"
    m = match_award("widget-works OY", [], ENTITIES)
    assert (m.outcome, m.entity_ids) == ("name", (1,))


# TENDER-716: a name is credited only when the legal forms agree.


@pytest.mark.parametrize(
    ("supplier", "entity"),
    [
        ("Gadget Ltd.", "Gadget AB"),
        ("Gadget AB", "Gadget Oy"),
        ("Gadget Oyj", "Gadget Oy"),
        ("Gadget Aktiebolag", "Gadget Oy"),
        ("AB Gadget", "Gadget Osakeyhtiö"),
        ("Gadget B.V.", "Gadget S.A."),
    ],
)
def test_another_legal_form_is_another_company(supplier: str, entity: str) -> None:
    assert match_award(supplier, [], [MatchEntity(1, entity)]).outcome == "unmatched"


@pytest.mark.parametrize(
    ("supplier", "entity"),
    [
        ("GADGET OY", "Gadget Oy"),
        ("Oy Gadget", "Gadget Oy"),
        ("Gadget, O.Y.", "Gadget Oy"),
        ("Gadget osakeyhtiö", "Oy Gadget"),
        ("Aktiebolaget Gadget", "Gadget AB (publ)"),
        ("Gadget Limited", "Gadget Ltd."),
        ("Gadget A/S", "Gadget AS"),
        ("Gadget B.V.", "Gadget BV"),
        ("Gadget Sp. z o.o.", "Gadget sp zoo"),
        ("Gadget Gesellschaft mit beschränkter Haftung", "Gadget GmbH"),
        ("Gadget GmbH & Co. KG", "Gadget GmbH & Co KG"),
        ("Gadget", "GADGET"),  # neither states a form
    ],
)
def test_one_legal_form_written_differently_matches(supplier: str, entity: str) -> None:
    for a, b in ((supplier, entity), (entity, supplier)):
        assert match_award(a, [], [MatchEntity(1, b)]) == Match("name", (1,))


@pytest.mark.parametrize(
    ("supplier", "entity"),
    [
        ("Gadget", "Gadget Oy"),
        ("Gadget (fictional)", "Gadget B.V."),
        ("Gadget GmbH", "Gadget GmbH & Co. KG"),  # some forms in common, not all
        ("Oy Gadget Ab", "Gadget AB"),
    ],
)
def test_missing_or_partly_equal_legal_form_is_ambiguous(supplier: str, entity: str) -> None:
    for a, b in ((supplier, entity), (entity, supplier)):
        assert match_award(a, [], [MatchEntity(1, b)]) == Match("ambiguous", (1,))


def test_legal_form_decides_between_entities_of_one_name() -> None:
    sisters = [MatchEntity(1, "Gadget AB"), MatchEntity(2, "Gadget Oy")]
    assert match_award("Gadget Oy", [], sisters) == Match("name", (2,))
    assert match_award("Gadget", [], sisters) == Match("ambiguous", (1, 2))
    # An entity without a form could be the same company as the exact one: not decided.
    unclear = [*sisters, MatchEntity(3, "Gadget")]
    assert match_award("Gadget Oy", [], unclear) == Match("ambiguous", (2, 3))


def test_identifier_decides_before_the_legal_form() -> None:
    assert match_award("Widget Works AB", ["1234567-8"], ENTITIES) == Match("id", (1,))


def test_initials_before_a_name_are_no_legal_form() -> None:
    assert match_award("A.B. Gadget", [], [MatchEntity(1, "Gadget AB")]).outcome == "unmatched"


def test_sister_company_winning_the_notice_is_no_win_by_name() -> None:
    def notice(winner: str) -> TenderNotice:
        bidders = (TenderBidder((winner,), ()),)
        return TenderNotice((NoticeTender(("LOT-1",), bidders, True),), True)

    entity = MatchEntity(2, "Gadget AB")
    assert award_outcome(notice("Gadget Oy"), entity, "name") == "not_known"
    assert award_outcome(notice("Gadget"), entity, "name") == "not_known"
    assert award_outcome(notice("Gadget Aktiebolag"), entity, "name") == "won"


# TENDER-717: the legal names stored with the identifiers are compared too.


def test_legal_name_matches_where_the_page_title_does_not() -> None:
    entity = MatchEntity(1, "Testing - Gadget.example", legal_names=("Gadget Oy",))
    assert match_award("Gadget osakeyhtiö", [], [entity]) == Match("name", (1,))


@pytest.mark.parametrize("names", [("Gadget Oy", "Other Oy"), ("Other Oy", "Gadget Oy")])
def test_exact_legal_name_beats_an_unclear_page_title(names: tuple[str, ...]) -> None:
    entity = MatchEntity(1, "Gadget", legal_names=names)
    assert match_award("Gadget Oy", [], [entity]) == Match("name", (1,))


def test_entities_that_agree_on_any_name_stay_ambiguous() -> None:
    titled = MatchEntity(1, "Gadget Oy")
    for other in (
        MatchEntity(2, "Home page", legal_names=("Gadget Oy",)),  # both exact
        MatchEntity(2, "Home page", legal_names=("Gadget",)),  # no form stated
        MatchEntity(2, "Gadget", legal_names=("Gadget AB",)),  # the title alone is unclear
    ):
        assert match_award("Gadget Oy", [], [titled, other]) == Match("ambiguous", (1, 2))


def test_legal_name_with_another_form_never_credits_a_sister_company() -> None:
    home = MatchEntity(1, "Home page", legal_names=("Gadget AB",))
    assert match_award("Gadget Oy", [], [home]) == Match("unmatched")
    short = MatchEntity(1, "Gadget", legal_names=("Gadget AB",))
    assert match_award("Gadget Oy", [], [short]) == Match("ambiguous", (1,))


def test_legal_name_without_a_legal_form_never_credits() -> None:
    """A group name with a country in brackets folds to the bare name any sister may use."""
    entity = MatchEntity(1, "Home page", legal_names=("Gadget (Xland)",))
    assert match_award("Gadget", [], [entity]) == Match("ambiguous", (1,))
    notice = TenderNotice((NoticeTender(("LOT-1",), (TenderBidder(("Gadget",), ()),), True),), True)
    assert award_outcome(notice, entity, "name") == "not_known"
    # The stored name keeps its behaviour, also beside such a legal name.
    stored = MatchEntity(1, "Gadget", legal_names=("Gadget (Xland)",))
    assert match_award("Gadget", [], [stored]) == Match("name", (1,))


def test_identifier_decides_before_the_legal_name() -> None:
    named = MatchEntity(5, "Home page", legal_names=("Gizmo Oy",))
    assert match_award("Gizmo Oy", ["1234567-8"], [*ENTITIES, named]) == Match("id", (1,))


def test_won_or_lost_by_name_is_judged_with_the_legal_names() -> None:
    def tender(name: str, signed: bool) -> NoticeTender:
        return NoticeTender(("LOT-1",), (TenderBidder((name,), ()),), signed)

    entity = MatchEntity(2, "Home page", legal_names=("Gadget AB",))
    for mine, other, outcome in (
        ("Gadget Aktiebolag", "Rival Oy", "won"),
        ("Rival Oy", "Gadget AB", "lost"),
        ("Gadget Oy", "Rival Oy", "not_known"),  # the sister company won
    ):
        notice = TenderNotice((tender(mine, True), tender(other, False)), True)
        assert award_outcome(notice, entity, "name") == outcome


def test_ambiguous_name_is_not_matched() -> None:
    m = match_award("Twin Co", [], ENTITIES)
    assert (m.outcome, m.entity_ids) == ("ambiguous", (3, 4))
    assert match_award("Nobody Oy", [], ENTITIES).outcome == "unmatched"
    assert match_award(None, [], ENTITIES).outcome == "unmatched"


def test_awards_older_than_window_excluded() -> None:
    today = date(2026, 12, 9)
    assert window_start(today) == date(2021, 12, 9)
    assert in_window(date(2021, 12, 9), today)
    assert not in_window(date(2021, 12, 8), today)
    assert not in_window(None, today)
    assert window_start(date(2028, 2, 29)) == date(2023, 2, 28)


@pytest.mark.parametrize("given", ["1234567-8", "12345678", "FI12345678", "fi 1234567-8"])
def test_finnish_business_id_forms_match(given: str) -> None:
    m = match_award("Nobody", [given], ENTITIES)
    assert (m.outcome, m.entity_ids) == ("id", (1,))


def test_prefixed_entity_identifier_matches_hyphenated_winner() -> None:
    entities = [MatchEntity(9, "Other", ("FI12345678",))]
    assert match_award(None, ["1234567-8"], entities).entity_ids == (9,)


# TENDER-739: match_award checks all winner_names, not only the first supplier.


def test_second_winner_name_matches_when_first_is_unrelated() -> None:
    m = match_award(
        "Unrelated Oy",
        [],
        ENTITIES,
        winner_names=("Unrelated Oy", "Gadget AB"),
    )
    assert m == Match("name", (2,))


def test_two_different_entities_matching_two_winner_names_is_ambiguous() -> None:
    m = match_award(
        "Widget Works Oy",
        [],
        ENTITIES,
        winner_names=("Widget Works Oy", "Gadget AB"),
    )
    assert m == Match("ambiguous", (1, 2))


def test_second_winner_name_without_legal_form_is_ambiguous() -> None:
    m = match_award(
        "Unrelated Oy",
        [],
        ENTITIES,
        winner_names=("Unrelated Oy", "Gadget"),
    )
    assert m == Match("ambiguous", (2,))


def test_match_award_backward_compatible_without_winner_names() -> None:
    assert match_award("Gadget AB", [], ENTITIES) == Match("name", (2,))
    assert match_award("Unrelated Oy", [], ENTITIES) == Match("unmatched")
