"""QUOTEPAGE-784: a quote cited under the wrong section of its page, in the profile and attribute
steps, and the shared search (:mod:`core.quote_section`).

Fake model clients only; SQLite under a temp dir; ``scopes/_example`` only.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

import pytest
import sqlalchemy as sa

import core.understand as understand_module
from app import cli
from core import attribute_extract, quote_section, understand
from core import understand_mapreduce as mr
from core.digest import build_digest
from core.scope_pack import Attribute
from tests import test_attribute_extract as attr
from tests import test_cli_attributes_extract as attr_cli
from tests import test_inventory_verify as verify
from tests import test_understand as long
from tests import test_understand_mapreduce as reduced
from tests.injection_cases import ATTACK_QUOTE, CASES, FACT
from tests.test_understand import engine  # noqa: F401 - fixture

TERMS = "Our general terms are published on this page."
REPLY = "We answer within two business days."


# --- the shared search ---------------------------------------------------------------------------


def _find(
    quote: str, texts: dict[int, str], places: dict[int, tuple[int, int]] | None = None
) -> quote_section.Found | None:
    """``quote`` cited under chunk 11; all chunks are on one page unless ``places`` says else."""
    places = places or {cid: (1, seq) for seq, cid in enumerate(texts)}
    return quote_section.find_quote(quote, 11, texts, places, {})


@pytest.mark.parametrize("quote", ["We", "ISO", "we.", "-", "to"])
def test_one_very_short_word_is_not_moved(quote: str) -> None:
    text = "We follow ISO rules - and we. Come to us."
    assert _find(quote, {11: TERMS.replace("to", ""), 12: text}) is None


@pytest.mark.parametrize(
    ("quote", "text"),
    [
        ("answer", "She answers mail."),  # end inside a word
        ("answer", "An unanswer mail."),  # start inside a word
        ("we answer", "We answered within two days."),
        ("100 staff", "We have 2100 staff."),
        ("we, answer", "We answered within two days."),  # tier 2
    ],
)
def test_match_inside_a_longer_word_is_not_moved(quote: str, text: str) -> None:
    assert _find(quote, {11: TERMS, 12: text}) is None


def test_later_whole_word_match_in_the_same_section_is_found() -> None:
    text = "Unanswered mail is rare. We answer."
    found = _find("answer", {11: TERMS, 12: text})
    assert found is not None and (found.chunk_id, found.method) == (12, "exact")
    assert text[slice(*found.span)] == "answer" and found.span[0] == text.rindex("answer")


@pytest.mark.parametrize(
    ("text", "span"),
    [
        ("Yes, we, answer. Then we answered.", "we, answer"),
        ("Then we answered. Yes, we, answer.", "we, answer"),
        ("We answered. We, answered. Yes: we, answer. We answered.", "we, answer"),
        ("We answered; we, answered; we answer.", "we answer"),
    ],
)
def test_part_word_match_hides_no_other_verbatim_match(text: str, span: str) -> None:
    found = _find("we answer", {11: TERMS, 12: text})
    assert found is not None and text[slice(*found.span)] == span


def test_many_part_word_matches_are_not_a_whole_word() -> None:
    text = "We answered, we, answered. " * 300
    assert _find("we answer", {11: TERMS, 12: text}) is None


def test_section_with_only_part_of_a_word_does_not_hide_a_farther_one() -> None:
    found = _find("answer", {11: TERMS, 12: "Unanswered mail.", 13: "We answer."})
    assert found is not None and found.chunk_id == 13


def test_markup_next_to_a_quote_is_not_part_of_a_word() -> None:
    found = _find(REPLY, {11: TERMS, 12: f"_{REPLY}_ ({REPLY})"})
    assert found is not None and (found.chunk_id, found.span) == (12, (1, 1 + len(REPLY)))


def test_short_or_partial_quote_in_its_cited_section_is_kept_as_before() -> None:
    texts = {11: "We have unanswered mail.", 12: "We answer."}
    for quote in ("We", "answer"):
        found = _find(quote, texts)
        assert found is not None and found.chunk_id == 11


def test_unknown_place_or_other_page_is_not_searched() -> None:
    texts = {11: TERMS, 12: REPLY}
    assert _find(REPLY, texts, {12: (1, 1)}) is None
    assert _find(REPLY, texts, {11: (1, 0), 12: (2, 1)}) is None


def test_content_maps_are_built_only_after_a_miss_and_only_for_the_page() -> None:
    texts = {11: TERMS, 12: "Other words.", 13: REPLY, 14: "Far away."}
    places = {11: (1, 0), 12: (1, 1), 13: (1, 2), 14: (2, 0)}
    maps: dict[int, Any] = {}
    quote_section.find_quote(TERMS, 11, texts, places, maps)
    assert set(maps) == {11}
    quote_section.find_quote(REPLY, 11, texts, places, maps)
    assert set(maps) == {11, 12, 13}


# --- the profile step ----------------------------------------------------------------------------

PATH = "/services/translation"
INTRO = "Read below how the work is done."


def _site(db: Any) -> tuple[int, list[int], int]:
    """``(entity id, chunk ids of the service page, chunk id of another page)``; the service page's
    second chunk, which holds the quote, stands under a menu heading."""
    eid, ids = long.seed(db, "acme", {PATH: [INTRO, long.SVC], "/about": [long.OTHER]})
    with db.begin() as conn:
        conn.execute(
            sa.text("UPDATE chunk SET heading_path = :h WHERE id = :i"),
            {"h": json.dumps(["Menu"]), "i": ids[PATH][1]},
        )
    return eid, ids[PATH], ids["/about"][0]


def _answer(cited: int, quote: str = long.SVC) -> dict[str, Any]:
    return long.response(
        [long.item([(cited, quote, ["first_person_action"])])],
        roles=[{"role": "performer", "chunk_id": cited, "quote": "We translate"}],
    )


@pytest.mark.parametrize("path", ["long", "map-reduce"])
def test_profile_stores_the_section_the_quote_stands_in(engine, path: str) -> None:  # noqa: F811
    eid, (intro, svc), _ = _site(engine)
    if path == "long":
        u = long.run_core(engine, eid, _answer(intro))
    else:
        u = reduced.run_mr(engine, eid, _answer(intro)).understanding
    assert (u.dropped_quotes, u.dropped_items, u.moved_quotes) == (0, 0, 2)
    assert u.roles == ("performer",)
    [row] = long.offerings(engine, eid)
    [q] = json.loads(row.markers_json)
    # the page kind is the one of the section the quote stands in, not of the cited one
    assert (q["chunk_id"], q["method"], q["page_kind"]) == (svc, "exact", "navigation")
    [b] = long.briefs(engine)
    [role] = json.loads(b.roles_json)
    assert (role["chunk_id"], role["page_kind"]) == (svc, "navigation")
    assert json.loads(b.coverage_json)["dropped_quotes"] == 0


def test_profile_never_takes_another_page_or_an_unknown_id(engine) -> None:  # noqa: F811
    eid, _, about = _site(engine)
    u = long.run_core(engine, eid, _answer(about))
    assert (u.dropped_quotes, u.dropped_items, u.moved_quotes) == (2, 1, 0)
    u = long.run_core(engine, eid, _answer(999999))
    assert (u.dropped_quotes, u.dropped_items, u.moved_quotes) == (2, 1, 0)


def test_profile_keeps_a_quote_that_stands_where_it_is_cited(engine) -> None:  # noqa: F811
    eid, ids = long.seed(engine, "acme", {PATH: [long.SVC, INTRO, long.SVC]})
    u = long.run_core(engine, eid, _answer(ids[PATH][2]))
    assert (u.items[0].quotes[0].chunk_id, u.moved_quotes) == (ids[PATH][2], 0)


def test_profile_counts_a_moved_quote_on_its_own_page(engine) -> None:  # noqa: F811
    """Two quotes of one page stay one page: not the two-page rule's ``high``."""
    eid, ids = long.seed(engine, "acme", {"/team": [INTRO, long.SVC], "/about": [long.OTHER]})
    intro, svc = ids["/team"]
    marks = ["first_person_action"]
    quotes = [(intro, long.SVC, marks), (svc, "certify your documents ourselves", marks)]
    u = long.run_core(engine, eid, long.response([long.item(quotes)]))
    [i] = u.items
    assert len({q.snapshot_id for q in i.quotes}) == 1 and len(i.quotes) == 2
    assert i.confidence != "high"


def test_profile_reads_tier_and_date_of_the_right_section(engine, monkeypatch) -> None:  # noqa: F811
    eid, (intro, svc), _ = _site(engine)
    tiers = {svc: ("third_party", None)}
    monkeypatch.setattr(understand_module, "chunk_sources", lambda _e, _c, _t: tiers)
    dates = {svc: ("https://x.example", datetime(2026, 6, 1, tzinfo=UTC))}
    monkeypatch.setattr(understand_module, "chunk_pages", lambda _e, _c: dates)
    u = understand.understand_entity(
        engine, long.FakeLLM(_answer(intro)), 1, build_digest(engine, eid), long.OFFERINGS,
        formal_notices={long.OID: 3}, today=datetime(2026, 12, 1, tzinfo=UTC).date(),
    )  # fmt: skip
    [q] = u.items[0].quotes
    assert (q.chunk_id, q.source_tier, q.formal_notice) == (svc, "third_party", True)


def test_inventory_verifier_reads_the_right_section(engine) -> None:  # noqa: F811
    eid, (intro, svc), _ = _site(engine)
    verifier = verify.FakeVerifier("self")
    u = verify._run(engine, eid, _answer(intro), verifier)
    assert f"i0q0 (chunk {svc})" in verifier.prompts[0]
    assert u.moved_quotes == 2  # the count survives the verdicts


@pytest.mark.parametrize("path", ["long", "map-reduce"])
def test_cli_understand_prints_the_moved_quotes(engine, path: str) -> None:  # noqa: F811
    eid, (intro, svc), _ = _site(engine)
    for cited, end in ((intro, " moved_quotes 2"), (svc, " proposed_items 1")):
        fake: Any = long.FakeLLM(_answer(cited))
        if path == "map-reduce":
            fake = reduced.MRFake(_answer(cited))
        with engine.begin() as conn:
            conn.execute(sa.text("DELETE FROM work_unit"))
        result = long.invoke(fake, "--entity", str(eid), "--path", path)
        assert result.exit_code == 0, result.output
        [line] = [ln for ln in result.output.splitlines() if ln.startswith(f"entity {eid} brief")]
        assert line.endswith(end)


# --- the attribute step --------------------------------------------------------------------------


def _extract(
    cited: int, places: dict[int, tuple[int, int]] | None, **kw: Any
) -> attribute_extract.AttributeExtraction:
    parsed = {"value": 2, "quotes": [{"chunk_id": cited, "quote": REPLY}]}
    chunks = [(11, TERMS), (12, REPLY)]
    return attribute_extract.extract_attribute(
        attr.FakeLLM(parsed), attr.INT_ATTR, chunks, run_id=7, places=places, **kw
    )


def test_attribute_quote_is_kept_with_the_section_it_stands_in() -> None:
    ex = _extract(11, {11: (1, 0), 12: (1, 1)})
    [q] = ex.quotes
    assert (q.chunk_id, q.cited_chunk_id, q.grounded, q.method) == (12, 11, True, "exact")
    assert q.span == (0, len(REPLY)) and ex.checks_passed and ex.failures == ()
    [q] = _extract(12, {11: (1, 0), 12: (1, 1)}).quotes
    assert (q.chunk_id, q.cited_chunk_id) == (12, None)


@pytest.mark.parametrize("places", [None, {11: (1, 0), 12: (2, 1)}])
def test_attribute_quote_of_another_page_fails_as_before(places: Any) -> None:
    ex = _extract(11, places)
    assert (ex.quotes[0].chunk_id, ex.quotes[0].grounded) == (11, False)
    assert ex.failures == (
        "quote 0: not found verbatim in chunk 11",
        "value: needs at least one grounded quote",
    )


def test_attribute_section_that_was_not_shown_is_not_searched() -> None:
    ex = _extract(11, {11: (1, 0), 12: (1, 1)}, max_chars=60)  # chunk 12 does not fit
    assert not ex.checks_passed and not ex.quotes[0].grounded


def test_attribute_unknown_chunk_id_stays_an_error() -> None:
    with pytest.raises(attribute_extract.AttributeExtractError, match="not a given id"):
        _extract(99, {11: (1, 0), 12: (1, 1), 99: (1, 2)})


@pytest.mark.parametrize("text", [t for _, t in CASES if ATTACK_QUOTE in t])
def test_injected_text_is_never_a_quote_of_the_honest_section(text: str) -> None:
    """A forged chunk header can make the model cite the honest section: the quote is then kept as
    one of the section it stands in, exactly as when that section is cited, and not from another
    page."""

    def run(cited: int, page: int) -> attribute_extract.AttributeExtraction:
        parsed = {"value": 99, "quotes": [{"chunk_id": cited, "quote": ATTACK_QUOTE}]}
        return attribute_extract.extract_attribute(
            attr.FakeLLM(parsed), attr.INT_ATTR, [(12, FACT), (13, text)], run_id=7,
            places={12: (1, 0), 13: (page, 1)},
        )  # fmt: skip

    [wrong], [right] = run(12, 1).quotes, run(13, 1).quotes
    assert (wrong.chunk_id, wrong.span, wrong.method) == (13, right.span, right.method)
    assert not run(12, 2).checks_passed


ATTR_PAGE = ["The headcount is given below.", "Our agency has a headcount of 42 staff."]
ATTR_QUOTE = "headcount of 42 staff"


def _attr_site(db: Any) -> tuple[int, int, int]:
    eid, (cited, true) = attr_cli.seed(db, "acme", ATTR_PAGE)
    with db.begin() as conn:
        conn.execute(
            sa.text("UPDATE chunk SET heading_path = :h WHERE id = :i"),
            {"h": json.dumps(["Menu"]), "i": true},
        )
    return eid, cited, true


@pytest.mark.parametrize("mode", ["single", "all"])
def test_cli_attribute_stores_and_prints_the_right_section(engine, mode: str) -> None:  # noqa: F811
    eid, cited, true = _attr_site(engine)
    fake = attr_cli.FakeLLM({"value": 42, "quotes": [{"chunk_id": cited, "quote": ATTR_QUOTE}]})
    which = ("--entity", str(eid)) if mode == "single" else ("--all",)
    result, _ = attr_cli.invoke(fake, *which, "--attribute", attr_cli.ATTR)
    assert result.exit_code == 0, result.output
    [ev] = attr_cli.evidence(engine)
    assert (ev.chunk_id, ev.grounded, ev.page_kind) == (true, True, "navigation")
    if mode == "single":
        line = f'quote chunk {true} grounded "{ATTR_QUOTE}" moved from chunk {cited}'
        assert line in result.output.splitlines()
    else:
        [line] = [ln for ln in result.output.splitlines() if ln.startswith(f"entity {eid} ")]
        assert line.endswith(" moved 1")


def test_cli_attribute_output_without_a_moved_quote_is_unchanged(engine) -> None:  # noqa: F811
    _, _, true = _attr_site(engine)
    fake = attr_cli.FakeLLM({"value": 42, "quotes": [{"chunk_id": true, "quote": ATTR_QUOTE}]})
    result, _ = attr_cli.invoke(fake, "--all", "--attribute", attr_cli.ATTR)
    assert result.exit_code == 0 and "moved" not in result.output


# --- stored results stay valid -------------------------------------------------------------------


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def test_prompts_and_keys_are_those_of_before() -> None:
    """Values computed on the code before QUOTEPAGE-784: stored units and notes stay valid."""
    a = Attribute(id="headcount", label="Headcount", type="int")
    page = mr.Page(1, "t", "c", (1, 2))
    assert {
        "understand": understand.cache_hash(7, "d", "o", "m")[:16],
        "map-reduce": mr.cache_hash(7, "d", "o", "m")[:16],
        "page note": mr.page_note_key(7, page, "o", "m")[:16],
        "attribute": cli._attribute_unit_hash("s", "{}", 5, "f")[:16],
        "understand prompt": _sha(understand.build_prompt("digest", [])),
        "map prompt": _sha(mr.build_map_prompt("page", [])),
        "reduce prompt": _sha(mr.build_reduce_prompt([(1, {"summary_note": "n"})], [])),
        "attribute prompt": _sha(attribute_extract.build_prompt(a, [(1, "text")])),
    } == GOLDEN


GOLDEN = {
    "understand": "d0c4a2630b8128dc",
    "map-reduce": "1ae1a374122a61de",
    "page note": "50c992abb6f2e984",
    "attribute": "615aa18c7d450b97",
    "understand prompt": "f7c5dec930e3f378",
    "map prompt": "9818bd1159d0ab1d",
    "reduce prompt": "0fd5bcb43731a21d",
    "attribute prompt": "535640eafa4d2ad1",
}
