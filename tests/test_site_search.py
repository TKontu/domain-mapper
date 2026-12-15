"""GRID-716: the recorded two-pass search and the state 'not disclosed' (invented data)."""

from __future__ import annotations

import contextlib
import copy
import html
import json
import sqlite3
import time
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from adapters.blob_store import FilesystemBlobStore
from app import cli
from core import capability_map as cm
from core import review_site, unit_rows
from core import site_columns as sc
from core.dossier_extract import BundlePage
from tests.test_cli_assess import engine  # noqa: F401  (engine fixture)
from tests.test_dossier_extract import EXAMPLE_SCOPE, FakeLLM, _cli_setup
from tests.test_site_columns import TEXT, _row, _verdicts
from tests.test_unit_rows import LISTED, OTHER, _args

EMPTY: dict[str, object] = {"turnaround": [], "price": []}
PRICE: dict[str, object] = {
    "turnaround": [],
    "price": [{"value": "90 €", "applies_to": "Test", "quote": "test costs 90 €", "passage": 1}],
}
DAY = "2026-02-03"


def _page(text: str, url: str = "https://acme.example/p") -> BundlePage:
    return BundlePage(url, "2026-01-01", "a1", text)


class _Error(Exception):
    pass


class _Cap(_Error):
    pass


# --- one provider -----------------------------------------------------------------------------


def _search(extract: list[Any], confirm: list[Any], judge: list[Any]) -> Any:
    class Llm(FakeLLM):
        def complete(self, prompt: str, **kw: Any) -> Any:
            if isinstance(self.replies[0], Exception):
                raise self.replies.pop(0)
            return super().complete(prompt, **kw)

    groups = [[_page(TEXT)], [_page("About us")]]
    return sc.search_provider(
        1, groups, groups, extractor=Llm("e", extract), confirmer=Llm("c", confirm),
        judge=Llm("j", judge), run_id=1, catch=(_Error,), stop=(_Cap,), workers=1,
    )  # fmt: skip


def test_both_models_read_every_passage_and_are_counted_apart() -> None:
    out, passes = _search([EMPTY, EMPTY], [PRICE, EMPTY], [_verdicts("reject")])
    assert out.error is None and out.accepted == 0
    chars = len(TEXT) + len("About us")
    assert [(p.role, p.model, p.calls, p.answered, p.chars) for p in passes] == [
        ("extractor", "e", 2, 2, chars),
        ("confirmer", "c", 2, 2, chars),
    ]
    none = {"proposed": 0, "unchecked": 0, "rejected": 0, "accepted": 0}
    assert passes[0].columns == {"turnaround": none, "price": none}
    assert passes[1].columns["price"] == {**none, "proposed": 1, "rejected": 1}


def test_an_unchecked_entry_and_a_failed_call_are_no_empty_answer() -> None:
    odd = {"turnaround": ["x"], "price": [{"value": "9 €", "applies_to": "T", "quote": "no",
                                           "passage": 1}]}  # fmt: skip
    out, passes = _search([odd, _Error("x")], [EMPTY, EMPTY], [])
    assert "extractor call 2/2" in str(out.error)
    assert (passes[0].calls, passes[0].answered, passes[0].chars) == (2, 1, len(TEXT))
    assert [passes[0].columns[c]["unchecked"] for c in ("turnaround", "price")] == [1, 1]
    out, passes = _search([EMPTY, EMPTY], [_Cap("full")], [])
    assert out.stopped and passes[1].answered == 0


def test_an_answer_without_its_lists_is_asked_again(tmp_path: Path) -> None:
    _, passes = _search([{"price": []}, EMPTY], [EMPTY, EMPTY], [])
    assert (passes[0].answered, passes[0].chars) == (1, len("About us"))
    half = {"verdicts": [{"id": 1, "verdict": "accept", "reason": ""}]}
    statements = [s for s, _ in sc.parse_statements(
        {"turnaround": [], "price": PRICE["price"] * 2},  # type: ignore[operator]
        [_page(TEXT)], entity_id=1, model="e")[0]]  # fmt: skip
    asked = [(sc.extract_prompt([_page(TEXT)]), "x"),
             (sc.judge_prompt(statements), sc.JUDGE_PURPOSE)]  # fmt: skip
    with (tmp_path / "a").open("ab") as log:
        llm = FakeLLM("e", [{"price": []}, EMPTY, half, _verdicts("accept", "reject")])
        wrapped = sc.AnswerLog(log, {}).wrap(llm)
        for prompt, purpose in asked:
            for _ in range(3):  # the incomplete answer, the complete one, the stored one
                last = wrapped.complete(prompt, purpose=purpose, run_id=1)
    assert llm.replies == [] and last.parsed == _verdicts("accept", "reject")
    assert len((tmp_path / "a").read_text().splitlines()) == 2


# --- the state --------------------------------------------------------------------------------


def _missing(pages: int = 0, **more: Any) -> dict[str, Any]:
    return {"pages": pages, "more": False, "naming": [], "said": [], "entries": [], **more}


def _record(**more: Any) -> dict[str, Any]:
    count = {"proposed": 1, "unchecked": 0, "rejected": 1, "accepted": 0}
    one = {"calls": 2, "answered": 2, "chars": 50, **count}
    return {
        "entity_id": 1, "kind": "price", "searched_utc": f"{DAY}T10:00:00+00:00",
        "prompt_version": "v2", "judge_model": "j", "chars": 50, "text_sha256": "t",
        "pages": [{"url": OTHER, "sha256": "b1", "retrieved_utc": "2026-01-01", "read": True, "own_site": True,
                   "text_check": "ok"}],
        "passes": [{"role": "extractor", "model": "e", **one},
                   {"role": "confirmer", "model": "c", **one}],
        "unit_rule": {"declaration": None, "pages": None},
        "missing_links": _missing(), **more,
    }  # fmt: skip


NOW = {(unit_rows.url_key(OTHER), "b1")}


def test_a_complete_record_gives_the_state() -> None:
    assert sc.search_gap(_record(), pages_now=NOW, text_now="t", declaration=None) == ""
    unit = _record(unit_rule={"declaration": "d", "pages": 1})
    assert sc.search_gap(unit, pages_now=NOW, text_now="t", declaration="d") == ""


@pytest.mark.parametrize(
    ("path", "value"),
    [
        (("searched_utc",), None), (("searched_utc",), "soon"), (("judge_model",), ""),
        (("pages",), []), (("pages", 0, "retrieved_utc"), ""), (("pages", 0, "sha256"), None),
        (("pages", 0, "read"), False),
        (("pages", 0, "own_site"), False), (("pages", 0, "own_site"), None), (("chars",), 0), (("chars",), None),
        (("text_sha256",), None),
        (("passes", 1), None), (("passes", 1, "model"), "e"), (("passes", 1, "model"), ""),
        (("passes", 1, "role"), "extractor"), (("passes", 0, "answered"), 1),
        (("passes", 0, "calls"), 0), (("passes", 1, "chars"), 49),
        (("passes", 0, "accepted"), 1), (("passes", 1, "unchecked"), 1),
        (("passes", 1, "rejected"), 0), (("passes", 1, "accepted"), None),
        (("unit_rule",), None), (("unit_rule",), {}),
        (("unit_rule",), {"declaration": "d", "pages": 1}),
    ],
)  # fmt: skip
def test_a_record_with_a_part_missing_gives_no_state(path: tuple[Any, ...], value: object) -> None:
    record = copy.deepcopy(_record())
    at: Any = record
    for key in path[:-1]:
        at = at[key]
    at[path[-1]] = value
    assert sc.search_gap(record, pages_now=NOW, text_now="t", declaration=None)
    if len(path) == 1:
        del record[path[0]]
        assert sc.search_gap(record, pages_now=NOW, text_now="t", declaration=None)


def test_newer_pages_and_another_unit_declaration_give_no_state() -> None:
    newer = {*NOW, (unit_rows.url_key(LISTED), "a3")}
    assert "newer" in sc.search_gap(_record(), pages_now=newer, text_now="t", declaration=None)
    changed = {(unit_rows.url_key(OTHER), "b2")}
    assert "newer" in sc.search_gap(_record(), pages_now=changed, text_now="t", declaration=None)
    assert "unit" in sc.search_gap(_record(), pages_now=NOW, text_now="t", declaration="d")
    assert "stored text" in sc.search_gap(  # the same page, parsed again
        _record(), pages_now=NOW, text_now="u", declaration=None
    )
    none_read = _record(unit_rule={"declaration": "d", "pages": 0})
    assert "unit" in sc.search_gap(none_read, pages_now=NOW, text_now="t", declaration="d")


# --- the stored text against the raw page (GRID-720) -------------------------------------------

MENU = "<nav><a href='/a'>Our laboratory services for industry</a></nav>"
COOKIES = (
    "We use cookies to personalise content and ads, to provide social media features and to analyse"
    " our traffic. We share information with our advertising partners. You can accept or reject"
    " these cookies in the settings."
)
LONG = " ".join(f"Sentence {n} tells what the laboratory does for customer number {n}."
                for n in range(8))  # fmt: skip


def _checked(**pages: tuple[str, str]) -> dict[str, dict[str, Any]]:
    """Name: (raw body, stored text) to the checked pages, by name."""
    rows: list[dict[str, Any]] = [{"url": n, "sha256": n, "own_site": True} for n in pages]
    text = [BundlePage(n, "2026-01-01", n, t) for n, (_, t) in pages.items() if t]
    sc.check_pages(
        rows, text, lambda url, _: (f"<html><body>{MENU}{pages[url][0]}</body></html>", "")
    )
    return {r["url"]: r for r in rows}


def test_visible_text_leaves_out_what_no_reader_sees() -> None:
    hidden = "".join(f"<{t}>hidden {t}</{t}>" for t in ("script", "style", "noscript", "template"))
    raw = (
        f"<html><head><title>Title</title></head><body>{hidden}<svg><text>hidden</text></svg>"
        "<!-- hidden --><p>One <b>bold</b>\n word</p><footer>Foot &amp; note</footer>"
        "<div><svg><path></div><p>after an open svg</p></body></html>"
    )
    assert sc.visible_blocks(raw) == ["One bold word", "Foot & note", "after an open svg"]


def test_a_page_with_its_own_text_stored_is_ok_without_its_menu() -> None:
    got = _checked(a=(f"<h1>Tests</h1><p>{LONG}</p>", f"# Tests\n\n{LONG}"),
                   b=("<p>About us, see <a href='/x'>the list</a>.</p>",
                      "About us, see [the list](/x)."))  # fmt: skip
    assert [p["text_check"] for p in got.values()] == ["ok", "ok"]
    assert [p["lost_chars"] for p in got.values()] == [0, 0]
    assert got["b"]["own_chars"] == len("about us see the list")


def test_a_page_stored_as_its_notice_only() -> None:
    raw = f"<div>{COOKIES}</div><form><p>{LONG}</p></form>"
    got = _checked(a=(raw, COOKIES), b=(f"<p>{LONG[:80]}</p>", LONG[:80]))
    assert got["a"]["text_check"] == "notice only" and got["b"]["text_check"] == "ok"
    # the same page under a second address must not excuse the first
    twice = _checked(a=(raw, COOKIES), b=(raw, COOKIES), c=("<p>About us</p>", "About us"))
    assert [p["text_check"] for p in twice.values()] == ["notice only", "notice only", "ok"]
    # a site built by script: the raw page has no text but the notice and the menu
    shell = _checked(a=(f"<p>{COOKIES}</p>", COOKIES), b=("<p>About us</p>", "About us"))
    assert shell["a"]["text_check"] == "notice only"
    # a notice stored with every page is no fault when the page's own text is there
    both = _checked(a=(f"<p>{COOKIES}</p><p>We test oil.</p>", f"{COOKIES}\n\nWe test oil."),
                    b=("<p>About us</p>", "About us"))  # fmt: skip
    assert both["a"]["text_check"] == "ok"


def test_a_page_stored_far_shorter_than_its_raw_page() -> None:
    other = ("<p>About us</p>", "About us")
    lost = _checked(a=(f"<h1>Tests</h1><aside>{LONG}</aside>", "# Tests"), b=other)
    assert lost["a"]["text_check"] == "far shorter than the raw page"
    assert lost["a"]["lost_chars"] >= sc.MIN_LOST_CHARS
    little = _checked(a=("<h1>Tests</h1><aside>Call us on a weekday</aside>", "# Tests"), b=other)
    assert little["a"]["text_check"] == "ok"  # under the least size
    half = _checked(a=(f"<p>{LONG.replace('Sentence', 'Stored')} {LONG}</p><p>{LONG[:150]} x</p>",
                       LONG.replace("Sentence", "Stored") + " " + LONG), b=other)  # fmt: skip
    assert half["a"]["text_check"] == "ok"  # most is stored
    # lost here, but stored with another page: it was searched
    kept = _checked(a=(f"<aside>{LONG}</aside>", ""), b=(f"<p>{LONG}</p><p>B</p>", f"{LONG}\n\nB"))
    assert kept["a"]["text_check"] == "ok"
    # on both pages and stored with neither: a menu or footer
    foot = f"<footer>{LONG}</footer>"
    shared = _checked(a=(f"<p>{LONG[::-1]}</p>{foot}", LONG[::-1]), b=(f"<p>B</p>{foot}", "B"))
    assert [p["text_check"] for p in shared.values()] == ["ok", "ok"]


@pytest.mark.parametrize(
    ("check", "told"),
    [
        ("notice only", "notice only"), ("far shorter than the raw page", "far shorter"),
        (None, "--check-pages"), ("fine", "--check-pages"), ("", "--check-pages"),
    ],
)  # fmt: skip
def test_the_state_is_refused_when_a_page_is_not_stored_as_it_is(check: object, told: str) -> None:
    record = _record()
    record["pages"].append({**record["pages"][0], "url": LISTED, "text_check": check})
    assert told in sc.search_gap(record, pages_now=NOW, text_now="t", declaration=None)
    if check is None:
        del record["pages"][1]["text_check"]  # as a record of before the check
        assert told in sc.search_gap(record, pages_now=NOW, text_now="t", declaration=None)


def test_pages_that_cannot_be_compared_are_told_but_do_not_refuse_alone() -> None:
    record = _record()
    page = record["pages"][0]
    plain = sc.not_disclosed_cell(record).title
    assert "could not be compared" not in plain
    record["pages"] += [{**page, "text_check": c} for c in
                        ("raw file missing", "not checkable", "not checkable")]  # fmt: skip
    assert sc.search_gap(record, pages_now=NOW, text_now="t", declaration=None) == ""
    cell = sc.not_disclosed_cell(record)
    assert (
        "3 of them could not be compared with the raw page (1 without a raw file, 2" in cell.title
    )
    assert "3 of them could not be compared" in str(cell.detail)
    # but when none of the provider's own site was compared, nothing is known about the text
    for left in (record["pages"][1:], [{**page, "own_site": False}, *record["pages"][1:]]):
        gap = sc.search_gap({**record, "pages": left}, pages_now=(), text_now="t", declaration=None)
        assert "own site could be checked" in gap


# --- linked pages that are not stored (TEXT-723) -----------------------------------------------


def _links(*pages: str, stored: tuple[str, ...] = ()) -> sc.MissingLinks:
    """The links of raw ``pages`` of acme.example, each under /p0, /p1 ..."""
    urls = [f"https://acme.example/p{n}" for n in range(len(pages))]
    found = sc.MissingLinks("acme.example", [*urls, *stored])
    for url, raw in zip(urls, pages, strict=True):
        found.add(url, raw)
    return found


def test_a_linked_own_page_that_is_not_stored_is_counted_once() -> None:
    found = _links(
        "<a href='/about'>About</a><a href='about/#team'>Team</a><a href='/p1'>stored</a>"
        "<a href='//www.acme.example/about'>About</a><a href='https://lab.acme.example/'>Lab</a>"
        "<a href='https://other.example/x'>x</a><a href='https://notacme.example/x'>x</a>",
        "<a href='/about'>About</a><iframe src='/frame'></iframe><map><area href='/area'></map>"
        "<a href='/moved'>asked for, led to a stored page</a>",
        stored=("http://www.acme.example/moved/",),
    )
    assert found.record("price") == _missing(4)


def test_what_is_no_page_or_document_is_not_counted() -> None:
    found = _links(
        "<link rel='stylesheet' href='/a.css'><script src='/a.js'></script><img src='/a.png'>"
        + "".join(
            f"<a href='{u}'>Prices</a>"
            for u in ("/a.JPG", "/a.mp4", "/feed/", "/x?feed=rss2", "/a.xml", "#prices", "",
                      "mailto:a@acme.example", "tel:+1", "javascript:void(0)", "http://[bad",
                      "/cdn-cgi/l/email-protection")
        )
    )  # fmt: skip
    assert found.record("price") == _missing()


def test_a_base_address_moves_the_links_of_a_page() -> None:
    found = _links("<base href='https://acme.example/en/'><a href='fees'>x</a>")
    assert found.record("price")["naming"] == [{"url": "https://acme.example/en/fees", "text": "x"}]


@pytest.mark.parametrize(
    ("link", "price", "turnaround"),
    [
        ("<a href='/price-list.pdf'>Download</a>", True, False),
        ("<a href='/d/1'>Our <b>hourly</b> rates</a>", True, False),
        ("<a href='/d/1'><img alt='Service brochure'></a>", True, False),
        ("<a href='/d/1' title='Tuition fees'>More</a>", True, False),
        ("<a href='/d/1'><div>Prices</div><div>2026</div></a>", True, False),
        ("<a href='/d/1'><h3>Read our</h3>Fees<br>now</a>", True, False),
        ("<a href='/d?cat=Brochures'>All</a>", True, False),
        ("<a href='/hinnasto'>Lataa</a>", True, False),
        ("<a href='/d/1'>Våra priser</a>", True, False),
        ("<a href='/d/1'>Gebühren</a>", True, False),
        ("<a href='/d/1'>Terms of quotation</a>", True, False),
        ("<a href='/d/1'>Training catalogue</a>", True, False),
        ("<a href='/lead-times'>More</a>", False, True),
        ("<a href='/d/1'>Läpimenoaika</a>", False, True),
        ("<a href='/l%C3%A4pimenoajat'>Lue</a>", False, True),
        ("<a href='/d/1'>D&eacute;lais de livraison</a>", False, True),
        ("<a href='/d/1'>Lieferzeiten</a>", False, True),
        # parts of words and other senses
        ("<a href='/heart-rate'>Heart rate monitors, animal feed</a>", False, False),
        ("<a href='/low-cost'>Low-cost device, enterprise</a>", False, False),
        ("<a href='/d/1'>Development and delivery of a model</a>", False, False),
        # a form to ask for a price, and general terms, are no price document
        ("<a href='/request-quotation'>Get a quote</a>", False, False),
        ("<a href='/contact'>Contact us</a>", False, False),
        ("<a href='/terms-and-conditions'>Terms</a>", False, False),
    ],
)
def test_a_missing_link_names_the_subject_of_a_column(
    link: str, price: bool, turnaround: bool
) -> None:
    found = _links(link)
    assert (bool(found.record("price")["naming"]), bool(found.record("turnaround")["naming"])) == (
        price, turnaround)  # fmt: skip
    assert found.record("price")["pages"] == 1


def test_every_link_text_of_an_address_counts_and_a_stored_one_never() -> None:
    twice = _links("<a href='/d/1'>More</a><a href='/d/1'>Prices</a>")
    assert twice.record("price")["naming"] == [
        {"url": "https://acme.example/d/1", "text": "Prices"}
    ]
    open_link = _links("<a href='/d/1'>More<a href='/p0'>Prices</a> and fees")
    assert open_link.record("price")["naming"] == []


def test_the_links_kept_are_bounded_but_a_naming_one_is_never_missed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sc, "MAX_MISSING_LINKS", 2)
    monkeypatch.setattr(sc, "MAX_NAMING_LINKS", 2)
    found = _links("".join(f"<a href='/d/{n}'>x</a>" for n in range(5))
                   + "".join(f"<a href='/fees/{n}'>x</a>" for n in range(5)))  # fmt: skip
    got = found.record("price")
    assert (got["pages"], got["more"], len(got["naming"])) == (2, True, 2)


def test_a_missing_linked_page_that_names_the_subject_refuses_the_state() -> None:
    def gap(**more: Any) -> str:
        return sc.search_gap(_record(**more), pages_now=NOW, text_now="t", declaration=None)

    other = _missing(3)
    assert gap(missing_links=other) == ""
    named = {**other, "naming": [{"url": "https://acme.example/fees", "text": "Fees"}]}
    assert "1 linked page or document that is not stored names a price" in gap(missing_links=named)
    both = {**other, "naming": named["naming"] * 2}
    assert "2 linked pages or documents that are not stored name a turnaround time" in gap(
        missing_links=both, kind="turnaround"
    )


@pytest.mark.parametrize(
    "block",
    [None, {}, {"pages": 3}, _missing(naming="x"), {**_missing(), "pages": None},
     {"pages": 1, "more": False, "naming": []},  # TEXT-725: of before the words and the listings
     {"pages": 1, "more": False, "naming": [], "said": []},
     _missing(entries=[{}]), _missing(entries=["x"]), _missing(entries=[{"missing": "3"}])],
)  # fmt: skip
def test_a_record_without_the_link_check_gives_no_state(block: object) -> None:
    record = _record(missing_links=block)
    assert "--check-pages" in sc.search_gap(record, pages_now=NOW, text_now="t", declaration=None)
    del record["missing_links"]  # as a record of before the check
    assert "--check-pages" in sc.search_gap(record, pages_now=NOW, text_now="t", declaration=None)


def test_the_cell_tells_how_many_linked_pages_were_not_read() -> None:
    assert "not stored" not in sc.not_disclosed_cell(_record()).title
    one = sc.not_disclosed_cell(_record(missing_links=_missing(1)))
    assert (
        "1 other page or document of its own site is linked but not stored, so it was not read"
        in one.title
    )
    many = sc.not_disclosed_cell(_record(missing_links=_missing(9, more=True)))
    told = "at least 9 other pages or documents of its own site are linked but not stored, so they"
    assert told in many.title and told in str(many.detail)


# --- what a page says is behind a link, and listings without their entries (TEXT-725) -----------

SHOP = "https://shop.example/order"


def _said(page: str, column: str = "price", **kw: Any) -> list[str]:
    said: Any = _links(page, **kw).record(column)["said"]
    return [x["url"] for x in said]


@pytest.mark.parametrize(
    "page",
    [
        f"<a href='{SHOP}'>Price list</a>",
        f"<a href='{SHOP}'><img alt='Our prices'></a>",
        f"<p>You find all prices in <a href='{SHOP}'>the shop</a>.</p>",
        f"<p>We print. Prices are listed <a href='{SHOP}'>here</a>.</p>",
        f"<li>Katso hinnat <a href='{SHOP}'>verkkokaupasta</a></li>",
        f"<p>Prices excl.  tax are <a href='{SHOP}'>here</a></p>",
        # the next thing on the page is the link, with or without elements between
        "<div><p>With the button below you find prices and terms.</p></div><section>"
        f"<a href='{SHOP}'><button><span>Order</span></button></a></section>",
        f"<p>Via knappen nedan finns priser.</p><a href='{SHOP}'>Best\u00e4ll</a>",
        f"<p>Prices are behind this link. <a href='{SHOP}'>Order</a></p>",
        f"<p>Prices: see below</p><p> </p><iframe src='{SHOP}'></iframe>",
    ],
)
def test_a_page_that_says_that_prices_are_behind_a_link_to_another_domain(page: str) -> None:
    found = _links(page).record("price")
    assert [x["url"] for x in found["said"]] == [SHOP]  # type: ignore[attr-defined]
    assert found["pages"] == 0 and found["naming"] == []  # it is no page of the own site
    assert _said(page, "turnaround") == []
    assert _said(page, stored=(SHOP,)) == []


@pytest.mark.parametrize(
    "page",
    [
        f"<a href='{SHOP}'>Follow us</a>",
        "<a href='https://shop.example/prices'>Our partner</a>",  # only its address has the word
        f"<p>The price depends on the size.</p><a href='{SHOP}'>Partner</a>",  # no pointing word
        f"<p>The price is set by <a href='{SHOP}'>the authority</a>.</p>",
        f"<p>Find our prices in the hall.</p><p>We print.</p><a href='{SHOP}'>x</a>",
        f"<p>See the prices below.</p><p>Test 10</p><a href='{SHOP}'>x</a>",  # text between
        f"<p>See the prices below.</p><p>Partner: <a href='{SHOP}'>x</a></p>",
        f"<p>See our prices. We work with <a href='{SHOP}'>a partner</a>.</p>",  # other sentence
        "<p>For prices click <a href='https://forms.example/contact'>here</a></p>",  # a form
        f"<p>Find prices here: <a href='{SHOP}'>Request a quote</a></p>",
        f"<script>'prices below'</script><a href='{SHOP}'>x</a>",
        "<p>Prices: see below</p><a href='mailto:a@shop.example'>Mail</a>",
        "<p>Prices: see below</p><a href='#prices'>Down</a>",
    ],
)  # fmt: skip
def test_a_link_to_another_domain_without_such_words_is_ignored(page: str) -> None:
    assert _said(page) == []


def test_such_words_count_for_a_time_and_for_an_own_page_too() -> None:
    page = "<p>Delivery times are found <a href='/order'>here</a>.</p>"
    assert _said(page, "turnaround") == ["https://acme.example/order"] and _said(page) == []
    assert _said("<p>L\u00e4pimenoajat n\u00e4et t\u00e4\u00e4lt\u00e4: "
                 f"<a href='{SHOP}'>tilaus</a></p>", "turnaround") == [SHOP]  # fmt: skip


@pytest.mark.parametrize(
    "page",
    [
        "<h2>Prices</h2><a href='https://shop.other.example/order'>Order online</a>",
        "<h2>Prices</h2><p><a href='https://shop.other.example/order'>Order online</a></p>",
        "<h2>Prices</h2><a href='https://shop.other.example/order'><button>Order online</button></a>",
        "<h2>Prices</h2><button><a href='https://shop.other.example/order'>Order online</a></button>",
    ],
)
def test_a_heading_followed_only_by_an_external_button_refuses_not_disclosed(page: str) -> None:
    url = "https://shop.other.example/order"
    record = _links(page).record(sc.PRICE)
    said: Any = record["said"]
    assert [x["url"] for x in said] == [url]
    assert said[0]["words"] == "Prices"
    assert all(ord(c) >= 32 for c in said[0]["words"])
    assert _said(page, sc.TURNAROUND) == []
    assert _said(page, sc.PRICE, stored=(url,)) == []
    gap = sc.search_gap(
        _record(missing_links=record), pages_now=NOW, text_now="t", declaration=None
    )
    assert "behind a link" in gap


def test_a_turnaround_heading_followed_only_by_an_external_button_refuses_not_disclosed() -> None:
    url = "https://portal.other.example/"
    page = f"<h3>Turnaround time</h3><a href='{url}'>Check portal</a>"
    record = _links(page).record(sc.TURNAROUND)
    said: Any = record["said"]
    assert [x["url"] for x in said] == [url]
    assert said[0]["words"] == "Turnaround time"
    assert _said(page, sc.PRICE) == []
    gap = sc.search_gap(
        _record(kind=sc.TURNAROUND, missing_links=record),
        pages_now=NOW,
        text_now="t",
        declaration=None,
    )
    assert "behind a link" in gap


@pytest.mark.parametrize(
    "page",
    [
        "<h2>Prices</h2><p>Contact us for custom work.</p><a href='https://other.example/x'>Open</a>",
        "<h2>Prices</h2><p>We do not publish prices. <a href='https://other.example/x'>Learn more</a></p>",
        "<h2>Prices</h2><a href='https://other.example/contact'>Request a quote</a>",
        "<p>\x04Prices</p><a href='https://other.example/x'>Open</a>",
    ],
)
def test_a_heading_does_not_fire_with_prose_contact_or_forged_marker(page: str) -> None:
    assert _said(page, sc.PRICE) == []


MENU_LINKS = "".join(f"<div><a href='/menu/{n}'>Menu {n}</a></div>" for n in range(9))


def _courses(n: int, at: str = "/course/") -> str:
    return "".join(f"<div><h3>Course {i}</h3><a href='{at}{i}'>More</a></div>" for i in range(n))


@pytest.mark.parametrize(
    "head",
    ["<title>Course catalogue | Acme</title>", "<h1> </h1><h1>Our <b>price list</b></h1>",
     "<title>Hinnasto</title>"],
)  # fmt: skip
def test_a_stored_listing_whose_entries_are_not_stored(head: str) -> None:
    other = f"<title>Home</title>{MENU_LINKS}"
    found = _links(other, head + MENU_LINKS + _courses(4) + "<a href='/p0'>Home</a>")
    (entry,) = found.record("price")["entries"]  # type: ignore[attr-defined]
    assert entry["page"] == "https://acme.example/p1" and entry["missing"] == 4
    assert entry["links"][0] == {"url": "https://acme.example/course/0", "text": "More"}
    assert found.record("turnaround")["entries"] == []
    stored = tuple(f"https://acme.example/course/{i}" for i in range(2))
    few = _links(other, head + MENU_LINKS + _courses(4), stored=stored)
    assert few.record("price")["entries"] == []  # two links may be of the page, not entries


def test_the_address_of_a_page_can_name_the_listing_and_a_listing_is_no_other_page() -> None:
    found = sc.MissingLinks("acme.example", [])
    found.add("https://acme.example/catalogue/printing", _courses(3))
    found.add("https://acme.example/catalogue", _courses(3))
    assert len(found.record("price")["entries"]) == 2  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "links",
    [
        f"<nav>{_courses(5)}</nav>",
        f"<footer><ul>{_courses(5)}</ul></footer>",
        _courses(5, "https://shop.example/"),
        _courses(5, "/image.jpg?"),
        MENU_LINKS,
    ],
)
def test_the_menu_and_footer_of_a_listing_are_no_entries(links: str) -> None:
    before_and_after = (f"<p>Home</p>{MENU_LINKS}", f"<h1>Prices</h1>{links}", MENU_LINKS)
    assert _links(*before_and_after).record("price")["entries"] == []
    assert _links(*before_and_after[1:]).record("price")["entries"] == []


def test_a_page_that_is_no_listing_is_not_asked_for_its_entries() -> None:
    assert (
        _links("<h1>Our work</h1><p>Prices vary.</p>" + _courses(9)).record("price")["entries"]
        == []
    )


def test_the_new_links_kept_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sc, "MAX_MISSING_LINKS", 6)
    monkeypatch.setattr(sc, "MAX_NAMING_LINKS", 2)
    page = "<h1>Prices</h1>" + _courses(9) + "".join(
        f"<a href='https://shop.example/{n}'>Prices</a>" for n in range(9)
    )  # fmt: skip
    got: dict[str, Any] = _links(page).record("price")
    assert len(got["said"]) == 2
    assert got["entries"][0]["missing"] == 6 and len(got["entries"][0]["links"]) == 2


def test_a_large_page_with_unclosed_tags_is_read_in_linear_time() -> None:
    def seconds(n: int) -> float:
        page = ("<h1>Prices</h1>" + "<div><p>See prices below. " * n + "</section>" * n
                + f"<a href='{SHOP}'>x" * n + "<p>Prices here. " * n)  # fmt: skip
        start = time.process_time()
        _links(page)
        return time.process_time() - start

    def seconds_of_one_sentence(n: int) -> float:  # every link of it is behind the same words
        links = "".join(f"<a href='/q{i}'>x</a> " for i in range(n))
        start = time.process_time()
        assert len(_said("<p>Prices see " + links)) == sc.MAX_NAMING_LINKS
        return time.process_time() - start

    small = min(seconds_of_one_sentence(2_500) for _ in range(3))
    assert seconds_of_one_sentence(20_000) < 24 * small
    seconds(500)
    small, large = min(seconds(4_000) for _ in range(3)), seconds(32_000)
    assert large < 24 * small  # 8 times the size; 64 times the work if quadratic


def test_the_new_links_refuse_the_state_with_their_reason() -> None:
    def gap(kind: str = "price", **more: Any) -> str:
        record = _record(kind=kind, missing_links=_missing(3, **more))
        return sc.search_gap(record, pages_now=NOW, text_now="t", declaration=None)

    said = [{"url": SHOP, "text": "Order", "page": OTHER, "words": "Prices below"}]
    entries = [{"page": OTHER, "missing": 26, "links": []}]
    assert gap() == ""
    assert "a stored page says that a price is behind a link that is not stored" in gap(said=said)
    assert "a stored page says that a turnaround time is" in gap("turnaround", said=said)
    assert "26 entries of a stored price list or catalogue are not stored" in gap(entries=entries)
    both = gap(said=said, entries=entries * 2)
    assert "behind a link" in both and "26 entries of a stored" in both


def test_a_reason_that_has_no_place_on_a_page_is_counted() -> None:
    cell = '<td class="blank k" data-k="3:1" data-r="facts" data-s="not_stated"></td>'
    data = '<script type="application/json" id="cap-data">{"cells":{}}</script>'
    why = {"3:1": "x <!-- </script>"}
    page, lost = sc.with_blank_reasons(cell + data, why, grid=True, data=True)
    assert lost == 0 and "&lt;!--" in page.split("<script")[0]
    raw = page.split('id="cap-data">')[1]
    assert "<!--" not in raw and raw.count("</script>") == 1
    told = json.loads(raw.removesuffix("</script>"))["cells"]["3:1"]["t"]
    assert told.endswith(why["3:1"])
    assert sc.with_blank_reasons(cell, why, grid=True, data=True)[1] == 1  # no data to add to
    assert sc.with_blank_reasons(data, why, grid=True, data=True)[1] == 1  # no such grid cell
    assert sc.with_blank_reasons(cell, why, grid=True, data=False)[1] == 0
    assert sc.with_blank_reasons("", {}, grid=True, data=True) == ("", 0)


# --- counts and pages -------------------------------------------------------------------------


def test_not_disclosed_is_counted_in_blank_and_named() -> None:
    column = cm.Column("facts", cm.PRICE_KEY, "Service price", {1: cm.Cell("90 €")})
    providers = [cm.Provider(n, f"P{n}") for n in (1, 2, 3)]
    before = cm.fill([column], providers)["overall"]
    assert "not_disclosed" not in before and "not disclosed" not in review_site.render_method(
        [column], providers, {}
    )  # fmt: skip
    column.cells[2] = sc.not_disclosed_cell(_record())
    assert cm.fill([column], providers)["overall"] == {**before, "not_disclosed": 1}
    assert cm.keep_by_count(column, providers) is False  # an empty answer is no value
    told = "2 are blank, 1 of them marked 'not disclosed'"
    for page in (review_site.render_cards([column], providers),
                 review_site.render_method([column], providers, {})):  # fmt: skip
        assert told in html.unescape(page)
    grid = cm.render_map([column], providers)
    assert f'<td class="blank k" data-k="2:0" data-r="facts" data-s="not_stated" title="{DAY}' in (
        grid.replace("searched ", "")
    )
    assert f">not disclosed (searched {DAY})</td>" in grid
    section = review_site.capabilities_section([column], 2)
    assert f"not disclosed (searched {DAY})" in section and "Not stated: Service" not in section


# --- capability-map ---------------------------------------------------------------------------


def _dated(store: Path) -> None:
    con = sqlite3.connect(store)
    con.execute("ALTER TABLE snapshot ADD COLUMN fetched_at TEXT DEFAULT '2026-01-01'")
    con.execute("ALTER TABLE snapshot ADD COLUMN source_kind TEXT DEFAULT 'web'")
    con.execute("INSERT INTO entity VALUES (3, 'Cee Oy', 'cee.example')")
    con.executemany(
        "INSERT INTO snapshot (id, url, sha256, entity_id) VALUES (?, ?, ?, ?)",
        [(10, OTHER, "b1", 2), (11, "https://cee.example/", "c1", 3)],
    )
    con.execute("INSERT INTO chunk (snapshot_id, seq, text) VALUES (11, 0, 'We  print')")
    con.commit()
    con.close()


def _cee(**more: object) -> dict[str, Any]:
    page = {"url": "https://cee.example/", "sha256": "c1", "retrieved_utc": "2026-01-01",
            "read": True, "own_site": True, "text_check": "ok"}  # fmt: skip
    text = sc.text_digest([_page("We print")])
    return _record(**{"entity_id": 3, "text_sha256": text, "pages": [page], **more})


def test_cli_map_shows_the_state_only_for_a_searched_empty_cell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    args = _args(tmp_path, monkeypatch)
    _dated(tmp_path / "s.db")
    with (tmp_path / "export.jsonl").open("a") as export:
        export.write('\n{"entity_id": 3}')
    rows = [_row(1, "price", "10 €", LISTED, "a3"), _row(2, "price", "20 €", OTHER, "b1")]
    (tmp_path / "st.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    (tmp_path / "units.json").write_text(json.dumps({"3": {"names": ["Cee Oy"]}}))
    said: list[str] = []  # on stderr, per map

    def render(name: str, *extra: str, records: list[dict[str, Any]] | None = None) -> Path:
        out = tmp_path / name
        if records is not None:
            (tmp_path / "se.jsonl").write_text("\n".join(json.dumps(r) for r in records))
            extra = (*extra, "--site-search", str(tmp_path / "se.jsonl"))
        res = CliRunner().invoke(
            cli.app, [*args, "--out", str(out), "--site-columns", str(tmp_path / "st.jsonl"),
                      *extra],
        )  # fmt: skip
        assert res.exit_code == 0, res.output
        said.append(res.stderr)
        return out

    def fill(out: Path) -> dict[str, Any]:
        got: dict[str, Any] = json.loads((out / "fill.json").read_text())
        return got

    plain = render("plain")
    assert "not disclosed" not in (plain / "capability-map.html").read_text()
    shown = render("shown", records=[_record(entity_id=2), _cee()])  # 2 has a value: it wins
    overall, before = fill(shown)["after"]["overall"], fill(plain)["after"]["overall"]
    assert overall == {**before, "not_disclosed": 1}
    grid = (shown / "capability-map.html").read_text()
    assert grid.count(f">not disclosed (searched {DAY})</td>") == 1 and ">20 €</a>" in grid
    report = fill(shown)["site_columns"]["search"]
    assert report == {"records": 2, "value_kept": 1, "not_disclosed": {"facts:site_price": 1},
                      "left_blank": {}}  # fmt: skip
    for name, record, extra in (
        ("stale", _cee(pages=[]), ()),
        ("unit", _cee(), ("--unit-rows", str(tmp_path / "units.json"))),
    ):
        out = render(name, *extra, records=[record])
        assert "not disclosed" not in (out / "capability-map.html").read_text()
        assert list(fill(out)["site_columns"]["search"]["left_blank"]) == ["3:price"]
    # TEXT-725: a refused cell tells why, and is blank and not 'not disclosed' in every count
    named = _missing(1, naming=[{"url": "https://cee.example/fees", "text": "Fees"}])
    why = render("why", records=[_cee(missing_links=named)])
    assert "could not be shown" not in said[-1]
    with monkeypatch.context() as patch:  # a page that is drawn in another way
        patch.setattr(review_site, "render_compare", lambda *a, **k: "<html></html>")
        render("other", records=[_cee(missing_links=named)])
    told = "warning: 1 of 1 reasons for blank cells could not be shown on pages/compare.html"
    assert told in said[-1]
    assert "on capability-map.html" not in said[-1]
    assert fill(why)["after"] == fill(plain)["after"]
    told = "1 linked page or document that is not stored names a price"
    grid = (why / "capability-map.html").read_text()
    (cell,) = [x for x in grid.split("<td ") if told in x]
    assert cell.startswith('class="blank k"') and 'data-k="3:' in cell and "></td>" in cell
    for page in ("capability-map", review_site.MATRIX_ID, review_site.COMPARE_ID):
        text = (why / "pages" / f"{page}.html").read_text()
        data = json.loads(text.split('id="cap-data">')[1].split("</script>")[0])
        ((key, shown_cell),) = [(k, c) for k, c in data["cells"].items() if told in c["t"]]
        assert data["cols"][int(key.split(":")[1])]["key"] == cm.PRICE_KEY
        assert (shown_cell["s"], shown_cell["v"]) == ("not_stated", "")
        assert told in shown_cell["d"]["why"]
        assert "marked 'not disclosed'" not in html.unescape(text)
    con = sqlite3.connect(tmp_path / "s.db")  # a page stored after the search
    con.execute(
        "INSERT INTO snapshot (id, url, sha256, entity_id) VALUES (12, 'https://cee.example/n',"
        " 'c2', 3)"
    )
    con.commit()
    con.close()
    out = render("newer", records=[_cee()])
    assert "newer" in fill(out)["site_columns"]["search"]["left_blank"]["3:price"]
    empty = render("empty", records=[])
    for page in ("capability-map.html", "pages/method.html", "pages/capability-map.html"):
        assert (empty / page).read_bytes() == (plain / page).read_bytes()


def test_cli_map_refuses_a_search_file_without_its_columns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "se.jsonl").write_text("[]")
    args = [*_args(tmp_path, monkeypatch), "--out", str(tmp_path / "o"), "--site-search",
            str(tmp_path / "se.jsonl")]  # fmt: skip
    res = CliRunner().invoke(cli.app, args)
    assert res.exit_code == 2 and "needs --site-columns" in res.output
    _dated(tmp_path / "s.db")
    (tmp_path / "st.jsonl").write_text("")
    res = CliRunner().invoke(cli.app, [*args, "--site-columns", str(tmp_path / "st.jsonl")])
    assert res.exit_code == 2 and "line 1: not a search record" in res.output


# --- site-columns --search --------------------------------------------------------------------


def _store(path: Path) -> Path:
    con = sqlite3.connect(path)
    con.executescript(
        "CREATE TABLE entity (id INTEGER, name TEXT, primary_domain TEXT);"
        "CREATE TABLE snapshot (id INTEGER, entity_id INTEGER, url TEXT, final_url TEXT,"
        " sha256 TEXT, fetched_at TEXT, source_kind TEXT, content_type TEXT);"
        "CREATE TABLE chunk (snapshot_id INTEGER, seq INTEGER, text TEXT, page INTEGER,"
        " char_start INTEGER DEFAULT 0, char_end INTEGER DEFAULT 0);"
    )
    con.executemany(
        "INSERT INTO entity VALUES (?, ?, ?)",
        [(1, "Acme Oy", "acme.example"), (2, "Beta Oy", "beta.example")],
    )
    a, b = "https://acme.example/p", "https://beta.example/p"
    con.executemany(
        "INSERT INTO snapshot VALUES (?, ?, ?, ?, ?, '2026-01-01', 'web', 'text/html')",
        [(1, 1, a, a, "a1"), (2, 1, a + "/2", None, "a2"), (3, 2, b, b, "b1"),
         (4, 2, b + "/scan", None, "b2")],
    )  # fmt: skip
    con.executemany(
        "INSERT INTO chunk (snapshot_id, seq, text) VALUES (?, ?, ?)",
        [(1, 0, TEXT), (1, 1, "About Acme Oy"), (2, 0, "About  Acme Oy"), (3, 0, "Beta")],
    )  # fmt: skip
    con.commit()
    con.close()
    return path


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fakes: dict[str, FakeLLM], *extra: str):  # type: ignore[no-untyped-def]
    monkeypatch.setattr(cli, "_git_ignored", lambda p: True)
    monkeypatch.setattr(cli, "_make_dossier_llm", lambda s, db, named, **kw: fakes[named.model])
    monkeypatch.setenv("DM_VERIFIER_MODEL", "gateway/c0.qwen3.8-27b")
    monkeypatch.setenv("DM_MODEL_FAMILIES", "c0.qwen3.8-27b=qwen")
    monkeypatch.setattr(sc, "SEARCH_WORKERS", 1)
    monkeypatch.setenv("RAW_STORE_DIR", str(tmp_path / "raw"))
    store = tmp_path / "s.db"
    if not store.exists():
        _store(store)
    return CliRunner().invoke(
        cli.app, ["site-columns", "--scope", str(EXAMPLE_SCOPE), "--store", str(store),
                  "--out", str(tmp_path / "o"), "--search", *extra],
    )  # fmt: skip


def _fakes(extract: list[Any], confirm: list[Any], judge: list[Any]) -> dict[str, FakeLLM]:
    return {"deepseek-v4-flash": FakeLLM("deepseek-v4-flash", extract),
            "c0.qwen3.8-27b": FakeLLM("c0.qwen3.8-27b", confirm),
            "kimi-k2": FakeLLM("kimi-k2", judge)}  # fmt: skip


def test_cli_search_asks_all_text_once_and_writes_the_record(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    _cli_setup(monkeypatch, engine)
    (tmp_path / "u.json").write_text(json.dumps({"1": {"names": ["Acme Oy"]}}))
    units = ("--unit-rows", str(tmp_path / "u.json"))
    res = _run(tmp_path, monkeypatch, {}, *units)
    assert res.exit_code == 0, res.output
    assert "2 confirmer calls" in res.output and not (tmp_path / "o").exists()
    fakes = _fakes([EMPTY, EMPTY], [PRICE, EMPTY], [_verdicts("reject")])
    sha = FilesystemBlobStore(tmp_path / "raw").put(
        f"<p>{TEXT}</p><p>About Acme Oy</p><a href='/p/2'>2</a><a href='/new'>New</a>".encode()
    )
    con = sqlite3.connect(tmp_path / "s.db")
    con.execute("UPDATE snapshot SET sha256 = ? WHERE id = 1", (sha,))
    con.commit()
    con.close()
    res = _run(tmp_path, monkeypatch, fakes, "--live", *units)
    assert res.exit_code == 0, res.output
    assert fakes["deepseek-v4-flash"].prompts[0].count("Acme Oy") == 1  # the repeat is not sent
    rows = [json.loads(x) for x in (tmp_path / "o" / "search.jsonl").read_text().splitlines()]
    assert [(r["entity_id"], r["kind"]) for r in rows] == [
        (1, "turnaround"), (1, "price"), (2, "turnaround"), (2, "price")]  # fmt: skip
    one = rows[1]
    assert one["chars"] == len(TEXT) + len("About Acme Oy")
    assert [p["model"] for p in one["passes"]] == ["deepseek-v4-flash", "c0.qwen3.8-27b"]
    assert one["passes"][1]["rejected"] == 1 and one["judge_model"] == "kimi-k2"
    assert one["unit_rule"]["pages"] == 2 and len(one["pages"]) == 2
    assert one["page_checks"] == {"ok": 1, "raw file missing": 1}
    assert one["missing_links"] == _missing(1)
    now = {(unit_rows.url_key(p["url"]), p["sha256"]) for p in one["pages"]}
    declaration = one["unit_rule"]["declaration"]
    text = sc.text_digest([_page("About Acme Oy"), _page(TEXT)])
    assert sc.search_gap(one, pages_now=now, text_now=text, declaration=declaration) == ""
    # the second provider has a page without stored text, so not all its text was read
    assert "not read" in sc.search_gap(
        rows[3], pages_now={(unit_rows.url_key(p["url"]), p["sha256"]) for p in rows[3]["pages"]},
        text_now=sc.text_digest([_page("Beta")]), declaration=None,
    )  # fmt: skip


def test_cli_search_reads_a_page_that_only_repeats_a_searched_one_if_declared(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    _cli_setup(monkeypatch, engine)

    def ask(name: str, body: str | None, *extra: str) -> dict[str, Any]:
        run = tmp_path / name
        run.mkdir()
        blobs = FilesystemBlobStore(run / "raw")  # where _run points RAW_STORE_DIR
        start = blobs.put(b"<p>Beta prints maps.</p>")
        sha = "gone" if body is None else blobs.put(body.encode())
        con = sqlite3.connect(_store(run / "s.db"))
        con.execute("UPDATE snapshot SET sha256 = ? WHERE id = 4", (sha,))
        con.execute("UPDATE snapshot SET sha256 = ? WHERE id = 3", (start,))
        con.execute("UPDATE chunk SET text = 'Beta prints maps.' WHERE snapshot_id = 3")
        con.commit()
        con.close()
        fakes = _fakes([EMPTY], [EMPTY], [])
        res = _run(run, monkeypatch, fakes, "--live", "--entity", "2", *extra)
        assert res.exit_code == 0, res.output
        rows = (run / "o" / "search.jsonl").read_text().splitlines()
        row: dict[str, Any] = json.loads(rows[0])
        return row

    def gap(row: dict[str, Any]) -> str:
        now = {(unit_rows.url_key(p["url"]), p["sha256"]) for p in row["pages"]}
        return sc.search_gap(row, pages_now=now, text_now=row["text_sha256"], declaration=None)

    repeat = "<html><body><p>Beta prints maps.</p></body></html>"
    more = "<html><body><p>Beta prints maps.</p><p>Ready in 5 days.</p></body></html>"
    declared = ("--repeat-pages", "2")
    read = ask("repeat", repeat, *declared)
    assert gap(read) == "" and [p.get("repeats") for p in read["pages"]] == [None, True]
    assert "not read" in gap(ask("undeclared", repeat))
    assert "not read" in gap(ask("more", more, *declared))  # text stored nowhere else
    assert "not read" in gap(ask("empty", "<html><body></body></html>", *declared))
    assert "not read" in gap(ask("gone", None, *declared))


def test_cli_check_pages_adds_the_check_to_stored_records_without_a_model(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    _cli_setup(monkeypatch, engine)
    monkeypatch.setattr(cli, "_git_ignored", lambda p: True)
    monkeypatch.setattr(cli, "_make_dossier_llm", None)  # any model call fails
    monkeypatch.setenv("RAW_STORE_DIR", str(tmp_path / "raw"))
    blobs = FilesystemBlobStore(tmp_path / "raw")
    shas = [blobs.put(f"<form><p>{LONG}</p></form><p>{COOKIES}</p>"
                      "<a href='/fees'>Fees</a><a href='/p/2'>2</a><a href='/asked'>x</a>"
                      .encode()),
            blobs.put(b"<p>About Acme Oy</p>"), blobs.put(b"%PDF-1.7"), "0" * 64]  # fmt: skip
    con = sqlite3.connect(_store(tmp_path / "s.db"))
    con.executemany("UPDATE snapshot SET sha256 = ? WHERE id = ?", zip(shas, (1, 2, 3, 4)))
    con.execute("UPDATE snapshot SET entity_id = 1")
    con.execute("UPDATE snapshot SET final_url = url, url = 'https://acme.example/asked'"
                " WHERE id = 2")  # fmt: skip
    con.execute("UPDATE snapshot SET content_type = 'application/pdf' WHERE id = 3")
    con.execute("DELETE FROM chunk WHERE snapshot_id = 1")
    con.execute("INSERT INTO chunk (snapshot_id, seq, text) VALUES (1, 0, ?)", (COOKIES,))
    con.commit()
    pages = cli._own_pages(con, 1)
    text = sc.text_digest(cli._page_passages(con, 1, cli.Counter()))
    con.close()
    old = [_record(pages=pages, text_sha256=text), _record(kind="turnaround", pages=pages)]
    source = tmp_path / "old.jsonl"
    source.write_text("\n".join(map(json.dumps, old)))
    before = source.read_bytes()

    def check(out: str, *extra: str) -> Any:
        return CliRunner().invoke(
            cli.app, ["site-columns", "--scope", str(EXAMPLE_SCOPE), "--store",
                      str(tmp_path / "s.db"), "--out", str(tmp_path / out), "--check-pages",
                      str(source), *extra],
        )  # fmt: skip

    res = check("new")
    assert res.exit_code == 0, res.output
    price, stale = [
        json.loads(x) for x in (tmp_path / "new" / "search.jsonl").read_text().splitlines()
    ]
    got = {p["url"]: p["text_check"] for p in price["pages"]}
    assert got == {"https://acme.example/p": "notice only", "https://acme.example/p/2": "ok",
                   "https://beta.example/p": "not checkable",
                   "https://beta.example/p/scan": "raw file missing"}  # fmt: skip
    assert price["page_checks"] == {v: 1 for v in got.values()}
    for key in ("passes", "searched_utc", "text_sha256", "chars", "unit_rule"):
        assert price[key] == old[0][key]
    fees = {"url": "https://acme.example/fees", "text": "Fees"}
    assert price["missing_links"] == _missing(1, naming=[fees])
    # a record of another text than the store has now stays unchecked
    assert stale["missing_links"] is None
    assert stale["page_checks"] == {} and "text_check" not in stale["pages"][0]
    assert "changed since the search" in res.output
    assert source.read_bytes() == before
    assert check("new").exit_code == 2  # it is not written over
    assert check("other", "--live").exit_code == 2 and not (tmp_path / "other").exists()


def test_cli_search_tells_the_own_site_from_pages_about_the_provider(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    _cli_setup(monkeypatch, engine)
    con = sqlite3.connect(_store(tmp_path / "s.db"))
    con.execute("UPDATE snapshot SET url = 'https://www.acme.example/p', final_url = NULL"
                " WHERE id = 1")  # fmt: skip
    con.execute("UPDATE snapshot SET url = 'https://register.example/acme.example' WHERE id = 2")
    con.commit()
    con.close()
    (tmp_path / "u.json").write_text(json.dumps({"1": {"names": ["About Acme Oy"]}}))
    fakes = _fakes([EMPTY], [EMPTY], [])
    res = _run(tmp_path, monkeypatch, fakes, "--live", "--entity", "1", "--unit-rows",
               str(tmp_path / "u.json"))  # fmt: skip
    assert res.exit_code == 0, res.output
    row = json.loads((tmp_path / "o" / "search.jsonl").read_text().splitlines()[0])
    own = {p["url"]: p["own_site"] for p in row["pages"]}
    assert own == {"https://www.acme.example/p": True,
                   "https://register.example/acme.example": False}  # fmt: skip
    assert row["unit_rule"]["pages"] == 1  # the register page names the unit too, but is not its


def test_cli_search_keeps_every_paid_answer_after_a_stop(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    _cli_setup(monkeypatch, engine)

    class Killed(FakeLLM):
        def complete(self, prompt: str, **kw: Any) -> Any:
            raise KeyboardInterrupt

    fakes = _fakes([EMPTY], [], [])
    fakes["c0.qwen3.8-27b"] = Killed("c0.qwen3.8-27b", [])
    assert _run(tmp_path, monkeypatch, fakes, "--live", "--entity", "1").exit_code != 0
    log = tmp_path / "o" / "answers.jsonl"
    with log.open("a") as torn:
        torn.write('{"key": "torn')
    fakes = _fakes([], [EMPTY], [])  # the extractor has no reply left to give
    res = _run(tmp_path, monkeypatch, fakes, "--live", "--entity", "1", "--resume")
    assert res.exit_code == 0, res.output
    assert fakes["deepseek-v4-flash"].prompts == []
    assert len(log.read_text().splitlines()) == 2
    report = json.loads((tmp_path / "o" / "report.json").read_text())
    assert report["confirmer"] == "gateway/c0.qwen3.8-27b" and report["answers_usd"] == 0.02
    res = _run(tmp_path, monkeypatch, {}, "--live", "--entity", "1", "--resume")
    assert res.exit_code == 0, res.output  # nothing left to ask, the record stays
    assert len((tmp_path / "o" / "search.jsonl").read_text().splitlines()) == 2


def test_cli_search_files_agree_after_a_resume_of_one_provider(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    _cli_setup(monkeypatch, engine)
    out = tmp_path / "o"

    def lines(name: str) -> list[dict[str, Any]]:
        return [json.loads(x) for x in (out / name).read_text().splitlines()]

    with contextlib.closing(sqlite3.connect(_store(tmp_path / "s.db"))) as con:
        con.execute("UPDATE chunk SET text = ? WHERE snapshot_id = 3", (TEXT,))
        con.commit()
    for eid, more in (("1", ()), ("2", ("--resume",))):
        fakes = _fakes([PRICE], [EMPTY], [_verdicts("accept")])
        res = _run(tmp_path, monkeypatch, fakes, "--live", "--entity", eid, *more)
        assert res.exit_code == 0, res.output
    assert {r["entity_id"] for r in lines("statements.jsonl")} == {1, 2}
    assert [r["entity_id"] for r in lines("search.jsonl")] == [1, 1, 2, 2]
    assert len(lines("answers.jsonl")) == 6  # three models, two providers
    # a stop between the records and the outcome of provider 1: no record without statements
    log = out / "outcomes.jsonl"
    log.write_bytes(log.read_bytes().splitlines(keepends=True)[1])
    res = _run(tmp_path, monkeypatch, {}, "--live", "--entity", "2", "--resume")
    assert res.exit_code == 0, res.output
    assert {r["entity_id"] for r in lines("statements.jsonl")} == {2}
    assert [r["entity_id"] for r in lines("search.jsonl")] == [2, 2]
    fakes = _fakes([], [], [])  # its paid answers are still there
    res = _run(tmp_path, monkeypatch, fakes, "--live", "--entity", "1", "--resume")
    assert res.exit_code == 0, res.output
    assert {r["entity_id"] for r in lines("statements.jsonl")} == {1, 2}
    assert [r["entity_id"] for r in lines("search.jsonl")] == [2, 2, 1, 1]
    assert len(lines("answers.jsonl")) == 6


def test_cli_search_refuses_a_confirmer_of_the_judge_family(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    _cli_setup(monkeypatch, engine)
    monkeypatch.setattr(cli, "_git_ignored", lambda p: True)
    monkeypatch.setenv("DM_VERIFIER_MODEL", "kimi/kimi-k3")
    res = CliRunner().invoke(
        cli.app, ["site-columns", "--scope", str(EXAMPLE_SCOPE), "--store",
                  str(_store(tmp_path / "s.db")), "--out", str(tmp_path / "o"), "--search"],
    )  # fmt: skip
    assert res.exit_code == 2 and "family" in res.output
