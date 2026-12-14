"""GRID-708: turnaround and price read from own sites (invented providers, times and prices)."""

from __future__ import annotations

import contextlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from app import cli
from core import capability_map as cm
from core import review_site
from core import site_columns as sc
from core.dossier_extract import BundlePage
from tests.test_cli_assess import engine  # noqa: F401  (engine fixture)
from tests.test_dossier_extract import EXAMPLE_SCOPE, FakeLLM, _cli_setup
from tests.test_unit_rows import _args

NB, NNB = " ", " "


def _page(text: str, url: str = "https://acme.example/p") -> BundlePage:
    return BundlePage(url, "2026-01-01", "a1", text)


# --- candidate passages -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Results within 5 working days", "ready in two weeks", "seven (7) days", "24-hour service",
        "valmis 3-7 arkipäivässä", "1 - 3 vrk", "kahden viikon kuluessa", f"10{NB}päivää",
        "svar inom tio dagar", "5 arbetsdagar", "Ergebnis in 3 Werktagen", "in zwei Wochen",
        "sous 8 jours",
    ],
)  # fmt: skip
def test_a_number_with_a_unit_of_time_is_a_candidate(text: str) -> None:
    assert sc.TIME_RE.search(text) and not sc.PRICE_RE.search(text)
    assert list(sc.passages_with_figures([_page(text)]))


@pytest.mark.parametrize(
    "text",
    [
        "from €1,258 + VAT", "Alkaen 1 490 €", f"1{NNB}490{NB}€", "ab 1.490 EUR", "145 € / h",
        "SEK 950", "950 kr", "£40", "60 euroa", "noin 140 eurolla", "95:-",
    ],
)  # fmt: skip
def test_a_number_with_a_currency_is_a_candidate(text: str) -> None:
    assert sc.PRICE_RE.search(text) and not sc.TIME_RE.search(text)


@pytest.mark.parametrize(
    "text", ["We are fast today", "open 24/7", "founded 1990", "to day", "ISO 9001 help"]
)
def test_a_claim_without_time_or_amount_is_no_candidate(text: str) -> None:
    assert not list(sc.passages_with_figures([_page(text)]))


def test_batches_are_bounded_by_count_and_size() -> None:
    pages = [_page("x" * n) for n in (4, 4, 4, 30, 1, 1, 1)]
    got = [[len(p.text) for p in g] for g in sc.batches(pages, per_call=2, max_chars=10)]
    assert got == [[4, 4], [4], [30], [1, 1], [1]]


# --- mechanical checks ------------------------------------------------------------------------


def _statement(column: str, value: str, quote: str, text: str) -> sc.Statement:
    entry = {"value": value, "applies_to": "Widget test", "quote": quote, "passage": 1}
    found, rejected = sc.parse_statements({column: [entry]}, [_page(text)], entity_id=1, model="m")
    assert not rejected
    sc.check_statements(found)
    return found[0][0]


@pytest.mark.parametrize(
    ("value", "quote"),
    [
        ("from 1 490 €", "Alkaen 1 490 €"),
        ("from 1,490 EUR", f"Alkaen 1{NB}490 €"),
        ("277.72 €", "277,72 €"),
        ("145 €/h", "145 € / h"),
    ],
)
def test_number_formats_of_value_and_quote_agree(value: str, quote: str) -> None:
    s = _statement("price", value, quote, f"Widget test. {quote} Read more.")
    assert s.grounded and "Widget test" in s.context


@pytest.mark.parametrize(
    ("column", "value", "quote", "text", "why"),
    [
        ("price", "90 €", "costs 90 €", "costs 80 €", "not in the stored text"),
        ("price", "90 €", "a fair price", "a fair price", "no time or amount"),
        ("turnaround", "fast", "fast delivery", "fast delivery", "no time or amount"),
        ("turnaround", "3 days", "in 5 days", "in 5 days", "a number of the value"),
        ("price", "490 €", "from 1 490 €", "from 1 490 €", "a number of the value"),
    ],
)
def test_a_statement_that_fails_a_check_is_not_grounded(
    column: str, value: str, quote: str, text: str, why: str
) -> None:
    s = _statement(column, value, quote, text)
    assert not s.grounded and why in str(s.grounding_method)


@pytest.mark.parametrize(
    ("value", "quote"),
    [
        ("less than 9 minutes", "You wait 3-6 weeks today; with our app less than 9 minutes!"),
        ("12 minuuttia", "Odotat nyt 3 viikkoa, sovelluksella 12 minuuttia."),
        ("6 Minuten", "Statt 3 Wochen warten Sie mit der App nur 6 Minuten."),
    ],
)
def test_the_shown_time_itself_must_be_in_hours_days_or_weeks(value: str, quote: str) -> None:
    s = _statement("turnaround", value, quote, quote)
    assert not s.grounded and "the value states no time" in str(s.grounding_method)
    # an answer stored before this check is left out of the map as well
    rows = [_row(1, "turnaround", value, "https://a.example/", "a"),
            _row(1, "turnaround", "5 days", "https://a.example/", "a")]  # fmt: skip
    items, values = sc.load_statements(json.dumps(r) for r in rows)
    assert [values[i.id] for i in items] == ["5 days"]


@pytest.mark.parametrize(
    ("column", "value", "quote"),
    [
        ("turnaround", "about 2 weeks", "Raportti valmistuu noin 2 viikossa"),
        ("turnaround", "noin 3-7 arkipäivässä", "valmis noin 3-7 arkipäivässä"),
        ("turnaround", "usually within one week", "usually within one week"),
        ("price", "950 kronor", "kostar 950 kr"),  # the check is for times only
    ],
)
def test_a_value_with_its_own_unit_stays(column: str, value: str, quote: str) -> None:
    assert _statement(column, value, quote, quote).grounded


def test_malformed_entries_are_kept_apart_with_reasons() -> None:
    good = {"value": "5 days", "applies_to": "Report", "quote": "5 days", "passage": 1}
    parsed = {"turnaround": ["x", {**good, "value": " "}, {**good, "passage": 2}, good], "price": 3}
    found, rejected = sc.parse_statements(parsed, [_page("5 days")], entity_id=1, model="m")
    assert len(found) == 1
    assert [r.reasons for r in rejected] == [
        ("not_object",),
        ("no_value",),
        ("passage_outside_call",),
    ]


# --- one provider -----------------------------------------------------------------------------


class _Error(Exception):
    pass


class _Cap(Exception):
    pass


ANSWER: dict[str, object] = {
    "turnaround": [
        {"value": "5 days", "applies_to": "Report", "quote": "report in 5 days", "passage": 1}
    ],
    "price": [{"value": "90 €", "applies_to": "Test", "quote": "test costs 90 €", "passage": 1},
              {"value": "70 €", "applies_to": "Test", "quote": "test costs 70 €", "passage": 1}],
}  # fmt: skip
TEXT = "The report in 5 days. The test costs 90 €."


def _verdicts(*words: str) -> dict[str, object]:
    return {"verdicts": [{"id": n, "verdict": w, "reason": "r"} for n, w in enumerate(words, 1)]}


def test_provider_is_extracted_checked_and_judged_with_context() -> None:
    judge = FakeLLM("j", [_verdicts("accept", "reject")])
    out = sc.run_provider(
        1, [[_page(TEXT)]], extractor=FakeLLM("e", [ANSWER]), judge=judge, run_id=1
    )
    assert (out.proposed, out.grounded, out.accepted, out.error) == (3, 2, 1, None)
    assert "70 €" not in judge.prompts[0]  # not in the text, so never judged
    assert "context: The report in 5 days. The test costs 90 €." in judge.prompts[0]


def test_failed_calls_and_the_cap_leave_an_error() -> None:
    class Broken(FakeLLM):
        def complete(self, prompt: str, **kw: object):  # type: ignore[no-untyped-def,override]
            reply = self.replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            self.replies.insert(0, reply)
            return super().complete(prompt, **kw)  # type: ignore[arg-type]

    def run(extract: list[object], judge: list[object]) -> sc.EntityOutcome:
        return sc.run_provider(
            1, [[_page(TEXT)]] * len(extract), run_id=1, catch=(_Error,), stop=(_Cap,),
            extractor=Broken("e", extract), judge=Broken("j", judge),  # type: ignore[arg-type]
        )  # fmt: skip

    out = run([_Error("x"), ANSWER], [_Error("y"), _verdicts("accept"), _verdicts("accept")])
    assert out.accepted == 2 and out.judge_failures == 1 and "extract call 1/2" in str(out.error)
    out = run([ANSWER], [_verdicts("accept")])  # the judge skipped one
    assert "1 grounded statement(s) without a verdict" in str(out.error)
    out = run([ANSWER, ANSWER], [_Cap("full")])
    assert out.stopped and out.accepted == 0 and out.grounded == 4


# --- producer command -------------------------------------------------------------------------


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
        "INSERT INTO snapshot VALUES (?, ?, ?, ?, ?, ?, ?, 'text/html')",
        [
            (1, 1, a, a, "old", "2025-01-01", "web"),  # superseded
            (2, 1, a, a + "/", "new", "2025-06-01", "web"),
            (3, 1, a, a + "/", "new", "2026-01-01", "web"),  # identical, stored without text
            (4, 1, a + "/r", a + "/r", "reg", "2026-01-01", "register"),
            (5, 2, b, b, "b1", "2026-01-01", "web"),
        ],
    )
    con.executemany(
        "INSERT INTO chunk (snapshot_id, seq, text) VALUES (?, ?, ?)",
        [(1, 0, "The test costs 80 €."), (2, 0, TEXT), (2, 1, "About us"), (4, 0, "fee 10 €"),
         (5, 0, TEXT)],
    )  # fmt: skip
    con.commit()
    con.close()
    return path


def _run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fakes: dict[str, FakeLLM], *extra: str):  # type: ignore[no-untyped-def]
    monkeypatch.setattr(cli, "_git_ignored", lambda p: True)
    monkeypatch.setattr(cli, "_make_dossier_llm", lambda s, db, named, **kw: fakes[named.model])
    store = tmp_path / "s.db"
    if not store.exists():
        _store(store)
    return CliRunner().invoke(
        cli.app, ["site-columns", "--scope", str(EXAMPLE_SCOPE), "--store", str(store),
                  "--out", str(tmp_path / "o"), *extra],
    )  # fmt: skip


def _fakes(extract: list[dict[str, object]], judge: list[dict[str, object]]) -> dict[str, FakeLLM]:
    return {"deepseek-v4-flash": FakeLLM("deepseek-v4-flash", extract),
            "kimi-k2": FakeLLM("kimi-k2", judge)}  # fmt: skip


def test_cli_is_a_dry_run_by_default(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _cli_setup(monkeypatch, engine)
    res = _run(tmp_path, monkeypatch, {})
    assert res.exit_code == 0, res.output
    assert "2 providers, 2 pages, 3 passages" in res.output
    assert "2 passages with a time or an amount, 2 extractor calls" in res.output
    assert not (tmp_path / "o").exists()


def test_cli_reads_the_newest_text_and_resumes_unpaid(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    _cli_setup(monkeypatch, engine)
    fakes = _fakes([ANSWER, ANSWER], [_verdicts("accept", "accept"), _verdicts("accept")])
    res = _run(tmp_path, monkeypatch, fakes, "--live")
    assert res.exit_code == 1 and "not done: entity 2" in res.output, res.output
    assert "80 €" not in fakes["deepseek-v4-flash"].prompts[0]
    assert "fee 10" not in fakes["deepseek-v4-flash"].prompts[0]
    assert _run(tmp_path, monkeypatch, {}, "--live").exit_code == 2  # needs --resume
    fakes = _fakes([ANSWER], [_verdicts("accept", "reject")])
    res = _run(tmp_path, monkeypatch, fakes, "--live", "--resume")
    assert res.exit_code == 0, res.output
    assert len(fakes["deepseek-v4-flash"].prompts) == 1  # entity 1 kept
    rows = [json.loads(x) for x in (tmp_path / "o" / "statements.jsonl").read_text().splitlines()]
    assert [(r["entity_id"], r["kind"], r["value"], r["accepted"]) for r in rows] == [
        (1, "turnaround", "5 days", True), (1, "price", "90 €", True), (1, "price", "70 €", False),
        (2, "turnaround", "5 days", True), (2, "price", "90 €", False), (2, "price", "70 €", False),
    ]  # fmt: skip
    first = rows[0]
    assert first["quote"] == "report in 5 days" and first["url"] == "https://acme.example/p/"
    assert first["retrieved_utc"] == "2026-01-01" and first["sha256"] == "new"
    assert (first["model"], first["judge_model"]) == ("deepseek-v4-flash", "kimi-k2")


def _out(tmp_path: Path) -> tuple[list[int], dict[str, Any]]:
    """Provider of each statement, and the report."""
    rows = [json.loads(x) for x in (tmp_path / "o" / "statements.jsonl").read_text().splitlines()]
    return [r["entity_id"] for r in rows], json.loads((tmp_path / "o" / "report.json").read_text())


def test_cli_resume_of_one_provider_keeps_the_statements_of_the_others(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    _cli_setup(monkeypatch, engine)
    one = _fakes([ANSWER], [_verdicts("accept", "accept")])
    res = _run(tmp_path, monkeypatch, one, "--live", "--entity", "1")
    assert res.exit_code == 0 and "resume" not in _out(tmp_path)[1], res.output
    two = _fakes([ANSWER], [_verdicts("accept", "reject")])
    res = _run(tmp_path, monkeypatch, two, "--live", "--resume", "--entity", "2")
    assert res.exit_code == 0, res.output
    found, report = _out(tmp_path)
    assert found == [1, 1, 1, 2, 2, 2]
    assert (report["providers"], report["proposed"], report["accepted"]) == (2, 6, 3)
    told = {"selected": 1, "ran": 1, "kept": 1, "kept_text_changed": [], "kept_in_error": []}
    assert report["resume"] == told and '"kept": 1' in res.output
    # nothing left to ask: both files are rebuilt, no model is made
    (tmp_path / "o" / "statements.jsonl").unlink()
    res = _run(tmp_path, monkeypatch, {}, "--live", "--resume", "--entity", "2")
    assert res.exit_code == 0, res.output
    found, report = _out(tmp_path)
    assert found == [1, 1, 1, 2, 2, 2] and report["spend_usd"] == 0
    assert report["resume"] == told | {"ran": 0, "kept": 2}


def test_cli_resume_tells_which_kept_provider_has_other_text_or_an_error(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    _cli_setup(monkeypatch, engine)
    fakes = _fakes([ANSWER, ANSWER], [_verdicts("accept", "accept"), _verdicts("accept")])
    assert _run(tmp_path, monkeypatch, fakes, "--live").exit_code == 1  # 2 lacks a verdict
    res = _run(tmp_path, monkeypatch, {}, "--live", "--resume", "--entity", "1")
    assert res.exit_code == 0, res.output
    found, report = _out(tmp_path)
    assert found == [1, 1, 1, 2, 2, 2] and report["not_done"] == []
    assert report["resume"]["kept_text_changed"] == []
    assert report["resume"]["kept_in_error"] == [2]
    assert "kept with an error: entity 2" in res.output
    with contextlib.closing(sqlite3.connect(tmp_path / "s.db")) as con:
        con.execute("UPDATE chunk SET text = 'The test costs 95 €.' WHERE snapshot_id = 2")
        con.commit()
    fakes = _fakes([ANSWER], [_verdicts("accept", "accept")])
    res = _run(tmp_path, monkeypatch, fakes, "--live", "--resume", "--entity", "2")
    assert res.exit_code == 0, res.output
    found, report = _out(tmp_path)
    assert found == [1, 1, 1, 2, 2, 2]
    assert report["resume"]["kept_text_changed"] == [1]
    assert report["resume"]["kept_in_error"] == []
    assert "stored text has changed since: entity 1" in res.output


def test_cli_refuses_a_cost_above_the_cap(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _cli_setup(monkeypatch, engine)
    res = _run(tmp_path, monkeypatch, {}, "--live", "--max-usd", "0.000001")
    assert res.exit_code == 2 and "exceeds --max-usd" in res.output


# --- map --------------------------------------------------------------------------------------


def _row(eid: int, kind: str, value: str, url: str, sha: str, **more: object) -> dict[str, object]:
    return {"entity_id": eid, "kind": kind, "value": value, "applies_to": "Test",
            "text": f"Test: {value}", "quote": f"q {value}", "url": url, "sha256": sha,
            "retrieved_utc": "2026-01-01", "model": "e", "judge_model": "j", "verdict": "accept",
            "accepted": True, "grounded": True, "grounding_method": "exact", **more}  # fmt: skip


def test_columns_need_two_providers_and_show_value_quote_and_link() -> None:
    rows = [_row(1, "price", "from 90 €", "https://a.example/", "a"),
            _row(1, "price", "70 €/h", "https://a.example/", "a"),
            _row(2, "price", "80 €", "https://b.example/", "b"),
            _row(3, "price", "1 €", "https://c.example/", "c", accepted=False),
            _row(1, "turnaround", "5 days", "https://a.example/", "a")]  # fmt: skip
    columns = sc.site_columns(*sc.load_statements(json.dumps(r) for r in rows))
    providers = [cm.Provider(n, f"P{n}") for n in range(1, 11)]
    kept = cm.select_columns(columns, providers)  # 2 of 10 is below the 30% rule of other facts
    assert [c.label for c in kept] == ["Service price"]
    cell = kept[0].cells[1]
    assert (cell.text, cell.href) == ("from 90 €", "https://a.example/")
    assert "q from 90 €" in cell.title and cell.detail["statements"] == "2 statements"
    assert set(kept[0].cells) == {1, 2}


@pytest.mark.parametrize("line", ["[]", '{"kind": "service", "value": "x"}', '{"kind": "price"}'])
def test_another_file_is_refused(line: str) -> None:
    with pytest.raises(ValueError, match="line 1"):
        sc.load_statements([line])


def test_cli_map_applies_the_unit_rule_and_adds_nothing_without_the_option(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_unit_rows import GROUP, LISTED, OTHER

    args = [*_args(tmp_path, monkeypatch), "--unit-rows", str(tmp_path / "units.json")]
    rows = [_row(1, "price", "10 €", GROUP, "a1"), _row(1, "turnaround", "5 days", LISTED, "a3"),
            _row(2, "price", "20 €", OTHER, "b1"), _row(2, "turnaround", "6 days", OTHER, "b1"),
            _row(9, "price", "30 €", OTHER, "b1")]  # fmt: skip
    (tmp_path / "st.jsonl").write_text("\n".join(json.dumps(r) for r in rows))

    def render(name: str, *extra: str) -> tuple[dict, str, str]:  # type: ignore[type-arg]
        out = tmp_path / name
        res = CliRunner().invoke(cli.app, [*args, "--out", str(out), *extra])
        assert res.exit_code == 0, res.output
        return (
            json.loads((out / "fill.json").read_text()),
            (out / "capability-map.html").read_text(),
            (out / "pages" / "method.html").read_text(),
        )

    fill, page, method = render("without")
    assert "site_columns" not in fill and "Turnaround" not in page + method
    fill, page, method = render("with", "--site-columns", str(tmp_path / "st.jsonl"))
    assert "Turnaround time" in page and ">5 days</a>" in page and ">6 days</a>" in page
    assert "Service price" not in page  # the group page does not count, so one provider is left
    assert fill["site_columns"]["accepted"] == 4 and fill["site_columns"]["counted"] == 3
    assert "turnaround time/service price &gt;= 2 providers" in method
    assert review_site.SITE_COLUMNS_NOTE.split("'")[0] in method


# --- three counts -----------------------------------------------------------------------------


def test_fill_is_told_as_three_counts_with_the_earlier_figure_kept() -> None:
    reg = cm.Column("accreditation", "accreditation:x", "x")
    reg.cells = {1: cm.Cell("listed: r", state="listed"), 2: cm.register_absent_cell({})}
    fact = cm.Column("facts", "facts:y", "y", {1: cm.Cell("v", state="inferred")})
    providers = [cm.Provider(n, f"P{n}") for n in (1, 2, 3)]
    overall = cm.fill([reg, fact], providers)["overall"]
    assert overall == {"columns": 2, "cells": 6, "value_or_listed": 2, "checked_not_listed": 1,
                       "blank": 3, "filled": 3, "pct": 50.0}  # fmt: skip
    told = "Of 6 cells, 2 show a value or a register listing, 1 say"
    assert told in review_site.render_cards([reg, fact], providers)
    assert told in review_site.render_method([reg, fact], providers, {})
