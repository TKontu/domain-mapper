"""The topic map with the conditions of a cell's rule (PARTLY-781) and its data script."""

from __future__ import annotations

import hashlib
import html
import json
import re
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from app.cli import app
from core import capability_map as cm
from core import review_site as rs
from core import topic_map as tm
from tests.test_review_site_topic_meta import _run_drawer_js

PROVIDER = cm.Provider(1, "Alpha Ltd", "entity-1.html", "alpha.example")
TOPICS = [
    {"id": "crit_a", "label": "Topic A", "category": "g", "rule": "named and certified"},
    {"id": "crit_b", "label": "Topic B", "category": "g"},
]
TEXTS = ("The standard is named.", "The provider is certified to it.")
ALL = "all conditions proven"
SOME = "some conditions proven"
WHOLE = "words for every condition"
PART = "words for 1 of 2 conditions"
ABOUT = "The judge also answers whether each quote is about this provider"


def _quote(text: str, *words: str | None, texts: tuple[str, ...] = TEXTS) -> dict[str, object]:
    """One evidence entry of the export; `words» per condition, None for an unmet one."""
    entry: dict[str, object] = {
        "quote": text, "grounded": True, "url": "https://alpha.example/a",
        "fetched_at": "2026-12-01T00:00:00", "source_tier": "marketing_page",
    }  # fmt: skip
    if words:
        entry["conditions"] = [
            {"condition": n, "text": t, "answer": "yes" if w else "no", "words": w or ""}
            for n, (t, w) in enumerate(zip(texts, words, strict=True), 1)
        ]
    return entry


def _row(
    *evidence: dict[str, object], held: str | None = None, **more: object
) -> dict[str, object]:
    return {
        "entity_id": 1, "criterion_id": "crit_a", "status": "" if held else "standard",
        "basis": "stated", "support": held or "confirmed", "support_judge": "judge-m",
        "publish": "unverified" if held else "published", "withheld_reason": held,
        "evidence": list(evidence), **more,
    }  # fmt: skip


def _site(tmp_path: Path, rows: list[dict[str, object]], *extra: str) -> dict[str, str]:
    """The files that `landscape topic-map» writes for `rows», by name."""
    topics, data, out = tmp_path / "topics.json", tmp_path / "rows.jsonl", tmp_path / "out"
    topics.write_text(json.dumps(TOPICS), encoding="utf-8")
    data.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    args = ["topic-map", "--topics-json", str(topics), "--rows-json", str(data), "--out", str(out)]
    result = CliRunner().invoke(app, [*args, *extra])
    assert result.exit_code == 0, result.output
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(out.iterdir())}


def _page_data(page: str) -> dict[str, Any]:
    """The JSON that the script of `page» parses when it opens."""
    found = re.search(r'id="cap-data">(.*?)</script>', page, re.S)
    assert found
    return dict(json.loads(found[1]))


def _opened(tmp_path: Path, page: str, key: str = "1:0") -> dict[str, str]:
    """Tip and drawer of one cell, made by the script and the data that `page» carries."""
    script = re.findall(r"<script>(.*?)</script>", page, re.S)[-1]
    return _run_drawer_js(tmp_path, "page.js", script, _page_data(page), [key])[key]


def _visible(page: str) -> str:
    """A page without its scripts, which name every state whether or not a cell has it."""
    return re.sub(r"<script.*?</script>", "", page, flags=re.S)


@pytest.mark.parametrize("text", ["a <!-- b", "a <!--<script> b", "a </script> b", "a <\\!-- b"])
def test_a_quote_with_markup_leaves_the_data_of_the_page_readable(text: str) -> None:
    """MAPSCRIPT-783: the opening of a comment was written with an escape that JSON lacks."""
    cell = cm.Cell("yes", text, detail={"quotes": [{"quote": text, "url": ""}]})
    column = cm.Column("g", "topic:a", "Topic A", {1: cell})

    page = rs.render_cards([column], [PROVIDER])

    cells = _page_data(page)["cells"]
    assert isinstance(cells, dict)
    assert cells["1:0"]["d"]["quotes"][0]["quote"] == text
    raw = page.split('id="cap-data">')[1].split("</script>")[0]
    assert "<!--" not in raw and "</" not in raw


def test_a_published_cell_lists_its_conditions_under_the_quote(tmp_path: Path) -> None:
    rows = [
        _row(_quote("We like Q9.", "Q9", None), _quote("Certified to Q9.", "to Q9", "Certified"))
    ]
    site = _site(tmp_path, rows)

    pages = {"entity": _visible(site["entity-1.html"])}
    for name in ("capability-map.html", "capability-matrix.html", "compare.html"):
        pages[name] = _opened(tmp_path, site[name])["drawer"]
    for name, shown in pages.items():
        first, second = shown.index("We like Q9."), shown.index("Certified to Q9.")
        assert first < shown.index(PART) < second < shown.index(WHOLE), name
        assert shown.count(f"{ALL[1:]}. {ABOUT}") == 1, name
        for n, (text, words) in enumerate(zip(TEXTS, ("to Q9", "Certified"), strict=True), 1):
            assert f"{n}. {text} <q>{words}</q>" in shown[second:], name
        assert SOME not in shown.lower(), name
    assert "no expert" in site["method.html"]


def test_no_quote_of_a_published_cell_is_called_proof_about_the_provider(tmp_path: Path) -> None:
    """The judge refused the second quote as one about another organisation; the export does not say
    so, hence the page says what it does not know."""
    own, other = "We are certified to Q9.", "Beta Ltd is certified to Q9."
    site = _site(tmp_path, [_row(*(_quote(q, "Q9", "certified") for q in (own, other)))])
    for shown in (
        _visible(site["entity-1.html"]),
        _opened(tmp_path, site["capability-map.html"])["drawer"],
    ):
        assert re.findall(r'<div class="cond"><b>(.*?)</b>', shown) == [WHOLE, WHOLE]
        assert shown.lower().count(ALL) == 1
        assert (
            f"All conditions proven. {ABOUT}: at least one quote of this cell passed both, and this"
            " page does not show which."
        ) in shown
    assert "at least one quote of a published cell passed both" in site["method.html"]


def test_an_unclear_answer_is_not_called_proven(tmp_path: Path) -> None:
    site = _site(tmp_path, [_row(_quote("Certified Q9.", "Q9", "Certified"), status="unclear")])
    shown = _visible(site["entity-1.html"])
    assert WHOLE in shown and ALL not in shown.lower()
    assert "Every condition has words in one quote, but the answer is unclear." in shown


@pytest.mark.parametrize(
    "entry",
    [
        _quote("Certified."),
        _quote("Certified.", None, None),
        {**_quote("Certified."), "conditions": "yes"},
        {**_quote("Certified."), "conditions": [{"condition": 2, "answer": "yes", "words": "C"}]},
        {**_quote("Certified."), "conditions": [{"condition": 1, "answer": "yes", "words": ""}]},
        {**_quote("Certified."), "conditions": [{"condition": 1, "answer": "yes", "words": ["C"]}]},
    ],
    ids=["no answers", "none met", "not a list", "a number missing", "no words", "words no text"],
)
def test_a_cell_without_proven_conditions_says_nothing_about_them(
    tmp_path: Path, entry: dict[str, object]
) -> None:
    site = _site(tmp_path, [_row(entry)], "--show-some-proven")
    assert "Certified." in site["entity-1.html"]
    for name, page in site.items():
        assert "conditions proven" not in page.lower(), name
    assert "onditions" not in _opened(tmp_path, site["capability-map.html"])["drawer"]


def test_withheld_cells_stay_off_the_map_by_default(tmp_path: Path) -> None:
    site = _site(tmp_path, [_row(_quote("We like Q9.", "Q9", None), held="refuted")])
    for name, page in site.items():
        assert "We like Q9." not in page and "onditions proven" not in page, name
    assert "some_conditions_proven" not in site["fill.json"]


def test_on_request_a_withheld_cell_shows_what_is_proven_and_what_is_open(tmp_path: Path) -> None:
    rows = [
        _row(
            _quote("No word of it.", None, None), _quote("We like Q9.", "Q9", None), held="refuted"
        ),
        _row(_quote("Nothing here.", None, None), held="refuted", criterion_id="crit_b"),
        _row(_quote("Nothing here.", None, None), held="refuted", entity_id=2),
        _row(_quote("Full proof.", "Full", "proof"), entity_id=3),
    ]
    extra = ("--row-filter-topic", "crit_a")
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    off, on = (
        _site(tmp_path / "a", rows, *extra),
        _site(tmp_path / "b", rows, *extra, "--show-some-proven"),
    )

    drawer = _opened(tmp_path, on["capability-map.html"])
    for shown in (_visible(on["entity-1.html"]), drawer["drawer"]):
        assert SOME in shown and ALL not in shown.lower()
        assert f"{ABOUT}; this page does not show that answer." in shown
        assert "Held back (refuted), not counted as filled." in shown
        assert f"Open: 2. {TEXTS[1]}" in shown
        assert f"1. {TEXTS[0]} <q>Q9</q>" in shown
        assert "No word of it." not in shown
    assert "Held back: some conditions proven" in drawer["tip"]
    assert 'data-k="1:0" data-r="r0" data-c="some_proven"' in on["capability-map.html"]
    assert "Nothing here." not in "".join(on.values())

    # not filled, not published, not in a filter or a search: only its own count is new
    before, after = json.loads(off["fill.json"]), json.loads(on["fill.json"])
    assert after["fill"]["overall"].pop("some_conditions_proven") == 1
    assert after["fill"]["groups"]["g"].pop("some_conditions_proven") == 1
    assert after == before
    for name in ("capability-map.html", "capability-matrix.html"):
        row = r'<tr class="prov(?:ider)?" [^>]*>'
        assert re.findall(row, on[name]) == re.findall(row, off[name]), name
    assert re.search(
        r'data-val="some_proven".*?<span class="n">1</span>', on["capability-map.html"]
    )
    blank = re.search(r'data-val="blank".*?<span class="n">(\d+)</span>', on["capability-map.html"])
    assert blank
    assert f"{blank[1]} are blank. 1 more is held back" in on["capability-map.html"]


@pytest.mark.parametrize("held", [None, "refuted"])
def test_conditions_met_by_different_quotes_do_not_prove_the_rule(
    tmp_path: Path, held: str | None
) -> None:
    rows = [
        _row(_quote("We like Q9.", "Q9", None), _quote("Certified.", None, "Certified"), held=held)
    ]
    site = _site(tmp_path, rows, "--show-some-proven")
    for shown in (
        _visible(site["entity-1.html"]),
        _opened(tmp_path, site["capability-map.html"])["drawer"],
    ):
        first, second = shown.index("We like Q9."), shown.index("Certified.")
        assert first < shown.index(f"1. {TEXTS[0]} <q>Q9</q>") < second
        assert second < shown.index(f"2. {TEXTS[1]} <q>Certified</q>")
        assert shown.count(PART) == 2
        assert "No single quote has words for every condition." in shown
        assert ALL not in shown.lower()


NOT_CONFIRMED = (
    "Every condition has words in one quote, but the judge did not confirm the cell, for example"
    " because the quote speaks of another organisation."
)
ONLY_HELD = (
    "Every condition has words in one quote and the judge confirmed the cell; it is held back only"
    " for the reason given."
)


@pytest.mark.parametrize(
    ("row", "why"),
    [
        ({"held": "refuted"}, NOT_CONFIRMED),
        ({"support": "refuted", "publish": None}, NOT_CONFIRMED),
        ({"held": "same_family_judge", "support": "confirmed"}, ONLY_HELD),
    ],
    ids=["refuted", "not gated", "held for another reason"],
)
def test_one_quote_with_every_condition_does_not_settle_an_unpublished_cell(
    tmp_path: Path, row: dict[str, Any], why: str
) -> None:
    site = _site(
        tmp_path, [_row(_quote("Certified Q9.", "Q9", "Certified"), **row)], "--show-some-proven"
    )
    for shown in (
        _visible(site["entity-1.html"]),
        _opened(tmp_path, site["capability-map.html"])["drawer"],
    ):
        assert WHOLE in shown and why in shown
        assert ALL not in shown.lower()


def test_the_proving_quote_is_shown_when_a_cell_has_too_many() -> None:
    quotes = [_quote(f"Quote {n}.", None, None) for n in range(cm.MAX_QUOTES + 2)]
    quotes.append(_quote("Certified Q9.", "Q9", "Certified"))
    cols, _ = tm.rubric_topic_columns(tm.load_topic_specs(TOPICS), [_row(*quotes)])
    shown = cols[0].cells[1].detail["quotes"]
    assert isinstance(shown, list)
    assert [q["quote"] for q in shown] == [*(f"Quote {n}." for n in range(4)), "Certified Q9."]
    assert shown[-1]["proof"]["head"] == WHOLE


@pytest.mark.parametrize("order", [1, -1])
def test_a_withheld_row_never_replaces_a_published_cell(order: int) -> None:
    rows = [_row(_quote("Certified.")), _row(_quote("We like Q9.", "Q9", None), held="refuted")]
    specs = tm.load_topic_specs(TOPICS)
    cols, _ = tm.rubric_topic_columns(specs, rows[::order], some_proven=True)
    assert cols[0].cells[1].text == "standard"


def test_conditions_and_words_are_escaped_on_every_page(tmp_path: Path) -> None:
    texts = ("<b>named</b> <!--", "</script><img src=x onerror=alert(1)>")
    words = ("<i>Q9</i> <!--<script>", '"><svg onload=alert(2)>')
    rows = [
        _row(_quote("One.", *words, texts=texts)),
        _row(_quote("Two.", words[0], None, texts=texts), held="unsure<u>", entity_id=2),
    ]
    site = _site(tmp_path, rows, "--show-some-proven")
    shown = [_visible(site["entity-1.html"]), _visible(site["entity-2.html"])]
    for name in ("capability-map.html", "capability-matrix.html", "compare.html"):
        assert "<svg" not in site[name].split('id="cap-data">')[0]
        shown += [_opened(tmp_path, site[name], key)["drawer"] for key in ("1:0", "2:0")]
    for page in shown:
        for raw in ("<b>named", "<img ", "<i>Q9", "<svg", "unsure<u>", "<!--<script>"):
            assert raw not in page
        assert html.escape(texts[0]) in page and html.escape(words[0]) in page
        assert html.escape(texts[1]) in page  # proven on the one, open on the other


def test_the_option_needs_rows(tmp_path: Path) -> None:
    args = ["topic-map", "--fill-jsonl", "x", "--topics-json", "y", "--out", str(tmp_path / "o")]
    result = CliRunner().invoke(app, [*args, "--show-some-proven"])
    assert result.exit_code == 2
    assert "--show-some-proven needs --rows-json" in result.output


# The site of these rows at 3704a49, before conditions were shown. An intended change of the pages
# of every map changes it too: then record the new value.
WITHOUT_CONDITIONS = "46ce08676b642656245db867710f575df52c0c82dd5d93b7acc899f59e886446"


@pytest.mark.parametrize("extra", [(), ("--show-some-proven",)])
def test_without_conditions_the_pages_are_unchanged(tmp_path: Path, extra: tuple[str, ...]) -> None:
    rows = [
        _row(_quote("Certified.")),
        _row(_quote("We like Q9."), held="refuted", criterion_id="crit_b"),
        _row(_quote("Perhaps."), entity_id=2, status="unclear"),
        _row(entity_id=2, criterion_id="crit_b", status="operator", statement="They do."),
        _row(_quote("From the group."), entity_id=3, level="group page"),
    ]
    digest = hashlib.sha256(json.dumps(_site(tmp_path, rows, *extra)).encode()).hexdigest()
    assert digest == WITHOUT_CONDITIONS
