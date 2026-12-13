"""GRID-716: the recorded two-pass search and the state 'not disclosed' (invented data)."""

from __future__ import annotations

import copy
import html
import json
import sqlite3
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
from tests.test_unit_rows import GROUP, LISTED, OTHER, _args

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


def _record(**more: Any) -> dict[str, Any]:
    count = {"proposed": 1, "unchecked": 0, "rejected": 1, "accepted": 0}
    one = {"calls": 2, "answered": 2, "chars": 50, **count}
    return {
        "entity_id": 1, "kind": "price", "searched_utc": f"{DAY}T10:00:00+00:00",
        "prompt_version": "v2", "judge_model": "j", "chars": 50, "text_sha256": "t",
        "pages": [{"url": OTHER, "sha256": "b1", "retrieved_utc": "2026-01-01", "read": True, "own_site": True}],
        "passes": [{"role": "extractor", "model": "e", **one},
                   {"role": "confirmer", "model": "c", **one}],
        "unit_rule": {"declaration": None, "pages": None}, **more,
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
            "read": True, "own_site": True}  # fmt: skip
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
    monkeypatch.setenv("RAW_STORE_DIR", str(tmp_path / "raw"))
    blobs = FilesystemBlobStore(tmp_path / "raw")

    def ask(name: str, body: str | None, *extra: str) -> dict[str, Any]:
        run = tmp_path / name
        run.mkdir()
        sha = "gone" if body is None else blobs.put(body.encode())
        con = sqlite3.connect(_store(run / "s.db"))
        con.execute("UPDATE snapshot SET sha256 = ? WHERE id = 4", (sha,))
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
