"""TAX-701: ``capability-judge`` keeps only labels supported in both passes (synthetic fixtures)."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from adapters.llm import (
    BudgetedLLM,
    HttpResponse,
    LlmError,
    LlmResult,
    OpenAICompatibleLLM,
    build_named_llm,
)
from app import cli
from core import label_judge as lj
from core import model_routing as mr
from core.capability_extend import start_extension
from core.capability_map import TaxonomyError
from core.config import load_settings
from core.runs import Run
from tests.test_capability_map import _items, _row
from tests.test_dossier_extract import _cli_setup
from tests.test_named_judges import _env
from tests.test_support_check import EXAMPLE_SCOPE
from tests.test_understand import engine  # noqa: F401

Entry = tuple[str, str, str]  # group kind, label, statement
Judge = Callable[[Entry], str]
ENTRY = re.compile(r"^\[(\d+)\] (service|sector) label: (.*)\nstatement: (.*)\nquote: ", re.M)


def _answer(verdicts: dict[str, str]) -> str:
    return json.dumps({"verdicts": verdicts})


class _Cli:
    """``capability-judge`` runs with a scripted judge behind the real budget wrapper.

    ``judge`` gives the verdict of one entry; ``scripted`` maps a call number (from 1) to a raw
    answer text or an exception.
    """

    def __init__(self, monkeypatch, tmp_path: Path, db) -> None:  # noqa: ANN001
        _cli_setup(monkeypatch, db)
        monkeypatch.setenv("DM_JUDGE_MODEL", "minimax/judge-1")
        monkeypatch.setenv("DM_MINIMAX_BASE_URL", "https://mm.example/v1")
        monkeypatch.setenv("DM_MINIMAX_API_KEY", "k-mm")
        monkeypatch.setenv("DM_MODEL_RATES", "judge-1=2/10,deepseek-v4-flash=0.3/1.2")
        self.db, self.dir = db, tmp_path
        self.items, self.out = tmp_path / "items.jsonl", tmp_path / "new" / "kept.json"
        self.files = [tmp_path / "r1.json", tmp_path / "r2.json"]
        self.judge: Judge = lambda e: "supported"
        self.scripted: dict[int, str | BaseException] = {}
        self.calls: list[list[Entry]] = []
        self.prompts: list[str] = []
        self.made: list[dict[str, object]] = []
        self.cost = 0.01
        monkeypatch.setattr(cli, "_make_dossier_llm", self._make)

    def _make(self, s, db, named, *, budget_usd, spend, **kw):  # noqa: ANN001, ANN003, ANN202
        outer = self
        outer.made.append({"model": named.model, **kw})

        class Scripted:
            model = named.model

            def complete(self, prompt: str, *, purpose: str, run_id: int, json_schema=None):  # noqa: ANN001, ANN202
                found = ENTRY.findall(prompt)
                outer.prompts.append(prompt)
                outer.calls.append([(g, label, text) for _, g, label, text in found])
                text = outer.scripted.get(len(outer.calls))
                if isinstance(text, BaseException):
                    raise text
                if text is None:
                    text = _answer({n: outer.judge((g, lb, t)) for n, g, lb, t in found})
                return LlmResult(text, json.loads(text), 100, 10, outer.cost, False)

        return BudgetedLLM(Scripted(), budget_usd, spend=spend)

    def write(self, rows: list[dict[str, object]], *runs: dict[str, Any], **doc: object) -> None:
        self.items.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        for path, groups in zip(self.files, runs, strict=True):
            full = {"prompt_version": "v1", "model": "deepseek-v4-flash", **groups, **doc}
            path.write_text(json.dumps(full))

    def run(self, *extra: str):  # noqa: ANN201
        args = ["capability-judge", "--scope", str(EXAMPLE_SCOPE), "--items", str(self.items)]
        for path in self.files:
            args += ["--taxonomy", str(path)]
        return CliRunner().invoke(cli.app, [*args, "--out", str(self.out), *extra])

    def doc(self) -> dict[str, Any]:
        return json.loads(self.out.read_text())

    @property
    def log(self) -> Path:
        return Path(f"{self.out}.verdicts.jsonl")

    def statuses(self) -> list[str]:
        with self.db.connect() as conn:
            return [
                str(x)
                for x in conn.execute(sa.text("SELECT status FROM run ORDER BY id")).scalars()
            ]


@pytest.fixture
def jc(monkeypatch, tmp_path: Path, engine) -> _Cli:  # noqa: F811
    return _Cli(monkeypatch, tmp_path, engine)


def _many(jc: _Cli, n: int = 10) -> list[str]:
    """``n`` service items, all under one label in both files: ``n`` pairs."""
    rows = [_row(k, "service", f"Service {k}") for k in range(1, n + 1)]
    ids = [i.id for i in _items(*rows)]
    run = {"services": {"Testing": ids, "Other": []}, "sectors": {"Energy": []}}
    jc.write(rows, run, run)
    return ids


# --- pairs, prompt and passes --------------------------------------------------------------------


def test_union_is_judged_twice_and_only_double_support_is_kept(jc: _Cli) -> None:
    rows = [
        _row(1, "service", "alpha"),
        _row(2, "service", "beta"),
        _row(3, "business_model", "gamma"),
    ]
    a, b, g = (i.id for i in _items(*rows))
    jc.write(
        rows,
        {"services": {"Testing": [a], "Repair": []}, "sectors": {"Energy": [a, g], "Marine": []}},
        {
            "services": {"Testing": [a, b, g], "Repair": []},
            "sectors": {"Energy": [], "Marine": [b]},
        },
    )
    seen: dict[Entry, int] = {}

    def judge(e: Entry) -> str:
        seen[e] = seen.get(e, 0) + 1
        if e == ("sector", "Marine", "beta"):
            return "supported" if seen[e] == 1 else "not supported"
        return "unclear" if e == ("sector", "Energy", "gamma") else "supported"

    jc.judge = judge
    res = jc.run()
    assert res.exit_code == 0, res.output
    # g is no service item, so its service pair is neither judged nor kept
    assert seen == dict.fromkeys(
        [("service", "Testing", "alpha"), ("service", "Testing", "beta"),
         ("sector", "Energy", "alpha"), ("sector", "Energy", "gamma"),
         ("sector", "Marine", "beta")], 2,
    )  # fmt: skip
    doc = jc.doc()
    assert doc["services"] == {"Testing": [a, b], "Repair": []}
    assert doc["sectors"] == {"Energy": [a], "Marine": []}
    judged = doc["judge"]
    assert (judged["kept"], judged["rejected"], judged["unjudged"]) == (3, 2, 0)
    assert (judged["model"], judged["family"]) == ("minimax/judge-1", "judge")
    assert judged["prompt_version"] == lj.PROMPT_VERSION and judged["passes"] == 2
    assert judged["dropped_labels"] == [] and jc.statuses() == ["finished"]


def test_prompt_never_says_which_run_found_the_pair(jc: _Cli) -> None:
    _many(jc, 3)
    assert jc.run().exit_code == 0
    for prompt in jc.prompts:
        assert "r1.json" not in prompt and "deepseek" not in prompt
        assert "quote: quote Service" in prompt


def test_prompt_v2_names_what_is_no_evidence_of_a_served_sector() -> None:
    # TAX-704 tested exactly this paragraph: another text needs another PROMPT_VERSION.
    assert lj.PROMPT_VERSION == "v2"
    paragraphs = lj.judge_prompt([], {}).split("\n\n")
    assert [p for p in paragraphs if p.startswith("Label type sector:")] == [
        'Label type sector: "supported" if the statement or quote names that sector, or names'
        " customers, products or uses that plainly belong to it, as served by the provider."
        " Guessing the sector only from the type of service is not support."
        " Teaching or training about a field is not support, unless the text says that customers"
        " or participants come from that sector. The type of object that the provider examines,"
        " tests or repairs is support only if such objects are made or used specifically in that"
        " sector; an object found in many sectors is not support."
        " An activity, document or property of the provider itself, such as its own policy,"
        " publication, event or premises, is not support. A partner, member body or funder of the"
        " provider is not support either, unless the text also says that it is a customer."
    ]


def test_passes_are_independent_fixed_shuffles(jc: _Cli) -> None:
    _many(jc, 45)
    assert jc.run().exit_code == 0
    assert [len(c) for c in jc.calls] == [20, 20, 5] * 2
    first, second = ([e for c in jc.calls[k : k + 3] for e in c] for k in (0, 3))
    assert sorted(first) == sorted(second) and first != second != sorted(second)
    before, jc.calls, jc.out = jc.calls, [], jc.dir / "again.json"
    assert jc.run().exit_code == 0 and jc.calls == before
    jc.calls, jc.out = [], jc.dir / "seed.json"
    assert jc.run("--seed", "8").exit_code == 0 and jc.calls != before


# --- answers, repeats and unjudged pairs ---------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        _answer({"1": "supported"}),
        _answer({"1": "supported", "2": "supported", "3": "supported"}),
        _answer({"1": "supported", "2": "Supported"}),
        _answer({"1": "supported", "2": "maybe"}),
        '{"verdicts": {"1": "supported", "2": "supported", "2": "not supported"}}',
        '{"verdicts": {"1": "supported", "2": ["supported"]}}',
        '{"verdicts": ["supported", "supported"]}',
        "{}",
        "[]",
        "no json",
    ],
)
def test_check_answer_refuses(text: str) -> None:
    with pytest.raises(lj.LabelJudgeError):
        lj.check_answer(text, 2)


def test_check_answer_orders_by_entry_number() -> None:
    text = _answer({"2": "unclear", "1": "supported"})
    assert lj.check_answer(text, 2) == ["supported", "unclear"]


def _fenced_through_adapter(db, inner: str) -> LlmResult:  # noqa: ANN001
    """``inner`` in a code fence as the model's answer, read by the real adapter."""
    reply = {
        "choices": [{"message": {"content": f"```json\n{inner}\n```"}}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    }
    with Session(db) as session, session.begin():
        run = Run(stage=lj.JUDGE_PURPOSE)
        session.add(run)
        session.flush()
        run_id = run.id
    llm = OpenAICompatibleLLM(
        "https://judge.example/v1",
        "judge-1",
        db=db,
        transport=lambda url, **kw: HttpResponse(200, json.dumps(reply).encode()),
    )
    return llm.complete("p", purpose=lj.JUDGE_PURPOSE, run_id=run_id, json_schema=lj.ANSWER_SCHEMA)


def test_fenced_answer_reaches_the_verdicts(engine) -> None:  # noqa: ANN001, F811
    res = _fenced_through_adapter(engine, _answer({"2": "unclear", "1": "supported"}))
    assert lj.check_answer(res.text, 2) == ["supported", "unclear"]


def test_repeated_entry_inside_a_fence_is_refused(engine) -> None:  # noqa: ANN001, F811
    inner = '{"verdicts": {"1": "supported", "1": "unclear"}}'
    res = _fenced_through_adapter(engine, inner)
    with pytest.raises(lj.LabelJudgeError, match="answered twice"):
        lj.check_answer(res.text, 1)


def test_failed_batch_is_repeated_once(jc: _Cli) -> None:
    _many(jc)
    jc.scripted = {1: _answer({"1": "supported"})}
    res = jc.run("--batch-size", "5")
    assert res.exit_code == 0, res.output
    assert len(jc.calls) == 5 and jc.calls[4] == jc.calls[0]
    assert jc.doc()["judge"]["kept"] == 10


def test_batch_failing_twice_leaves_pairs_unjudged_then_resume(jc: _Cli) -> None:
    ids = _many(jc)
    jc.scripted = {1: _answer({}), 5: LlmError("truncated")}
    res = jc.run("--batch-size", "5")
    assert res.exit_code == 1 and len(jc.calls) == 5
    assert "5 pairs unjudged" in res.stderr and "--resume" in res.stderr
    judged = jc.doc()["judge"]
    assert (judged["kept"], judged["rejected"], judged["unjudged"]) == (5, 0, 5)
    left = {i for _, _, i in judged["unjudged_pairs"]}
    assert len(left) == 5 and left | set(jc.doc()["services"]["Testing"]) == set(ids)
    assert jc.statuses() == ["failed"]
    first, jc.calls, jc.scripted = jc.calls[0], [], {}
    res = jc.run("--batch-size", "5", "--resume")
    assert res.exit_code == 0, res.output
    assert jc.calls == [first]
    assert jc.doc()["judge"]["kept"] == 10 and jc.doc()["judge"]["unjudged_pairs"] == []
    assert jc.statuses() == ["failed", "finished"]
    jc.calls = []
    assert jc.run("--batch-size", "5", "--resume").exit_code == 0
    assert jc.calls == [] and len(jc.statuses()) == 2  # nothing left: only the output is rebuilt


def test_run_stops_when_every_batch_fails(jc: _Cli) -> None:
    _many(jc, 40)
    jc.scripted = {n: LlmError("HTTP 401") for n in range(1, 200)}
    res = jc.run("--batch-size", "2")
    assert res.exit_code == 1 and len(jc.calls) == lj.MAX_FAILURES_IN_ROW
    assert "in a row" in res.stderr and jc.statuses() == ["failed"]


# --- verdict file and resume ---------------------------------------------------------------------


def test_verdicts_are_on_disk_when_the_run_is_interrupted(jc: _Cli) -> None:
    _many(jc)
    jc.scripted = {3: KeyboardInterrupt()}
    assert jc.run("--batch-size", "5").exit_code != 0
    assert len(jc.log.read_text().splitlines()) == 3  # parameters and two batches
    assert not jc.out.exists() and jc.statuses() == ["failed"]
    with jc.log.open("a") as fh:
        fh.write('{"pass": 2, "ba')  # torn write
    jc.calls, jc.scripted = [], {}
    res = jc.run("--batch-size", "5", "--resume")
    assert res.exit_code == 0, res.output
    assert len(jc.calls) == 2 and jc.doc()["judge"]["kept"] == 10
    for line in jc.log.read_text().splitlines():
        json.loads(line)


def test_existing_verdicts_are_never_overwritten(jc: _Cli) -> None:
    _many(jc)
    assert jc.run().exit_code == 0
    before, jc.calls = jc.log.read_bytes(), []
    res = jc.run()
    assert res.exit_code == 2 and "--resume" in res.stderr
    assert jc.calls == [] and jc.log.read_bytes() == before


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


@pytest.mark.parametrize(
    ("change", "extra", "named"),
    [
        (lambda jc, mp: _edit(jc.items, "quote Service 1", "other"), [], "items"),
        (lambda jc, mp: _edit(jc.files[1], '"Energy": []', '"Energy": [ ]'), [], "taxonomies"),
        (lambda jc, mp: mp.setenv("DM_JUDGE_MODEL", "minimax/judge-2"), [], "judge"),
        (lambda jc, mp: mp.setattr(lj, "PROMPT_VERSION", "v1"), [], "prompt_version"),
        (lambda jc, mp: None, ["--seed", "1"], "seed"),
        (lambda jc, mp: None, ["--batch-size", "4"], "batch_size"),
        (lambda jc, mp: None, ["--drop-label", "Energy"], "dropped_labels"),
        (lambda jc, mp: None, ["--reasoning-effort", "default"], "reasoning_effort"),
    ],
)
def test_resume_refuses_changed_parameters(
    jc: _Cli, monkeypatch, change: Callable[..., None], extra: list[str], named: str
) -> None:
    _many(jc)
    monkeypatch.setenv("DM_MODEL_RATES", "judge-1=2/10,judge-2=2/10")
    assert jc.run().exit_code == 0
    jc.calls = []
    change(jc, monkeypatch)
    res = jc.run("--resume", *extra)
    assert res.exit_code == 2 and f"changed {named}" in res.stderr
    assert jc.calls == []


def test_resume_allows_another_output_limit(jc: _Cli) -> None:
    _many(jc)
    jc.scripted = {1: LlmError("cut"), 3: LlmError("cut")}
    assert jc.run().exit_code == 1
    assert jc.run("--resume", "--max-tokens", "8000").exit_code == 0
    assert [m["max_tokens"] for m in jc.made] == [lj.MAX_TOKENS, 8000]


# --- labels and inputs ---------------------------------------------------------------------------


def test_dropped_label_is_neither_judged_nor_written(jc: _Cli) -> None:
    rows = [_row(1, "service", "alpha")]
    a = _items(*rows)[0].id
    run = {"services": {"Testing": [a]}, "sectors": {"Industry": [a], "Energy": [a]}}
    jc.write(rows, run, run)
    assert jc.run("--drop-label", "Industry").exit_code == 0
    assert all("Industry" not in p for p in jc.prompts)
    doc = jc.doc()
    assert doc["sectors"] == {"Energy": [a]} and doc["judge"]["dropped_labels"] == ["Industry"]
    jc.out = jc.dir / "x.json"
    res = jc.run("--drop-label", "industry")
    assert res.exit_code == 2 and "industry" in res.stderr


def test_bad_inputs_are_refused(jc: _Cli) -> None:
    ids = _many(jc, 2)
    good = jc.files[1].read_text()

    def refused(text: str, why: str) -> None:
        jc.files[1].write_text(text)
        res = jc.run()
        assert res.exit_code == 2 and why in res.stderr, res.output
        jc.files[1].write_text(good)

    refused(good.replace("Other", "Another"), "label")
    refused(good.replace(ids[0], "e9-00000000"), "not in --items")
    refused(good.replace('"model"', '"m"'), "model")
    refused("[]", "r2.json")
    refused("{", "r2.json")
    files, jc.files = jc.files, jc.files[:1]
    assert jc.run().exit_code == 2
    jc.files, jc.out = files, files[0]
    assert jc.run().exit_code == 2 and jc.calls == [] and jc.statuses() == []


def _two_labels(jc: _Cli) -> tuple[str, str, str]:
    """Items a, b (entity 1) and c (entity 2); a has both service labels, b and c one each."""
    rows = [_row(1, "service", "alpha"), _row(1, "service", "beta"), _row(2, "service", "gamma")]
    a, b, c = (i.id for i in _items(*rows))
    jc.write(
        rows,
        {"services": {"Repair": [b], "Testing": [a, c]}, "sectors": {}},
        {"services": {"Repair": [a, c], "Testing": [b, c]}, "sectors": {}},
    )
    no = {("service", "Testing", "beta")}
    jc.judge = lambda e: "not supported" if e in no else "supported"
    return a, b, c


def _map(jc: _Cli, taxonomy: Path):  # noqa: ANN202
    (jc.dir / "export.jsonl").write_text("")
    args = ["capability-map", "--items", str(jc.items), "--taxonomy", str(taxonomy)]
    args += ["--export", str(jc.dir / "export.jsonl"), "--out", str(jc.dir / "map")]
    return CliRunner().invoke(cli.app, args)


def test_every_supported_service_label_is_written(jc: _Cli) -> None:
    """TAX-702: an item supported under two service labels is written under both."""
    a, b, c = _two_labels(jc)
    res = jc.run()
    assert res.exit_code == 0, res.output
    doc = jc.doc()
    assert doc["services"] == {"Repair": sorted([a, b]) + [c], "Testing": sorted([a, c])}
    assert (doc["judge"]["pairs"], doc["judge"]["kept"], doc["judge"]["rejected"]) == (6, 5, 1)
    assert not any("set_aside" in k for k in doc["judge"]) and "set_aside" not in res.stdout


def test_resume_on_a_complete_verdict_file_writes_without_a_call(jc: _Cli) -> None:
    _two_labels(jc)
    assert jc.run().exit_code == 0
    first, verdicts = jc.doc(), jc.log.read_bytes()
    jc.out.unlink()
    jc.calls, jc.made = [], []
    assert jc.run("--resume").exit_code == 0
    assert jc.doc() == {**first, "usd": 0.0} and jc.log.read_bytes() == verdicts
    assert jc.calls == [] and jc.made == [] and len(jc.statuses()) == 1


def test_map_shows_an_item_under_every_judged_service_label(jc: _Cli) -> None:
    """TAX-702: one cell per label and provider, however many of its items support it."""
    a, _, _ = _two_labels(jc)
    assert jc.run().exit_code == 0
    res = _map(jc, jc.out)
    assert res.exit_code == 0, res.output
    services = json.loads((jc.dir / "map" / "fill.json").read_text())["after"]["groups"]["services"]
    three = {"value_or_listed": 4, "checked_not_listed": 0, "blank": 0}  # GRID-708
    assert services == {"columns": 2, "cells": 4, **three, "filled": 4, "pct": 100.0}
    matrix = (jc.dir / "map" / "pages" / "capability-matrix.html").read_text()
    data = json.loads(matrix.split('id="cap-data">', 1)[1].split("</script>", 1)[0])
    cols = {c["label"]: n for n, c in enumerate(data["cols"])}
    quotes = {
        label: [q["quote"] for q in data["cells"][f"1:{n}"]["d"]["quotes"]]
        for label, n in cols.items()
    }
    assert sorted(quotes["Repair"]) == ["quote alpha", "quote beta"]
    assert quotes["Testing"] == ["quote alpha"]
    assert data["cells"][f"1:{cols['Testing']}"]["d"]["item"] == a


def test_several_service_labels_are_refused_without_the_judge_record(jc: _Cli) -> None:
    """An unjudged file keeps the one-label rule, and so does the base of ``--extend``."""
    _two_labels(jc)
    assert jc.run().exit_code == 0
    with pytest.raises(TaxonomyError, match="more than one"):
        start_extension(jc.doc(), _items(*map(json.loads, jc.items.read_text().splitlines())))
    doc = jc.doc()
    del doc["judge"]
    plain = jc.dir / "plain.json"
    plain.write_text(json.dumps(doc))
    res = _map(jc, plain)
    assert res.exit_code == 2 and "more than one" in res.stderr
    assert not (jc.dir / "map").exists()


def test_capability_map_accepts_the_output(jc: _Cli) -> None:
    rows = [_row(k, "service", f"Service {k}") for k in (1, 2)]
    a, b = (i.id for i in _items(*rows))
    jc.write(
        rows,
        {"services": {"Testing": [a, b], "Repair": []}, "sectors": {"Energy": [a, b]}},
        {"services": {"Testing": [b], "Repair": [a]}, "sectors": {"Energy": [a]}},
    )
    assert jc.run().exit_code == 0
    export = jc.dir / "export.jsonl"
    export.write_text("")
    out = jc.dir / "map"
    args = ["capability-map", "--items", str(jc.items), "--taxonomy", str(jc.out)]
    args += ["--export", str(export), "--out", str(out)]
    res = CliRunner().invoke(cli.app, args)
    assert res.exit_code == 0, res.output
    page = (out / "capability-map.html").read_text()
    assert "Testing" in page and "Energy" in page and "Repair" not in page


# --- cost ----------------------------------------------------------------------------------------


def test_dry_run_prints_both_figures_and_writes_nothing(jc: _Cli) -> None:
    _many(jc, 45)
    res = jc.run("--dry-run")
    assert res.exit_code == 0, res.output
    for part in ("45 pairs", "6 calls", "up to", "expected", "TAX-700", "32 output tokens"):
        assert part in res.stdout
    assert jc.calls == [] and jc.statuses() == [] and not jc.out.parent.exists()


def test_refused_on_expected_cost_not_on_upper_bound(jc: _Cli) -> None:
    _many(jc, 45)
    # expected about 6 calls x (input + 15 x 32 output tokens) = 0.03 USD, upper bound 0.5 USD
    res = jc.run("--budget-usd", "0.02")
    assert res.exit_code == 2 and "exceeds --budget-usd" in res.stderr
    assert jc.calls == [] and not jc.out.parent.exists()
    jc.cost = 0.001
    assert jc.run("--budget-usd", "0.1").exit_code == 0


def test_cap_stop_is_visible(jc: _Cli) -> None:
    _many(jc, 45)
    jc.cost = 0.05
    res = jc.run("--budget-usd", "0.1")
    assert res.exit_code == 1 and len(jc.calls) == 2  # no call after the cap
    assert len(res.stderr.strip().splitlines()) == 1
    for part in ("stopped by the spend cap", "cap 0.1000", "spent 0.1000", "45 pairs", "--resume"):
        assert part in res.stderr
    assert jc.statuses() == ["failed"]
    judged = jc.doc()["judge"]
    assert (judged["kept"], judged["rejected"], judged["unjudged"]) == (0, 0, 45)
    jc.cost = 0.001
    assert jc.run("--budget-usd", "0.1", "--resume").exit_code == 0
    assert len(jc.calls) == 6 and jc.doc()["judge"]["kept"] == 45


def test_rates_are_required(jc: _Cli, monkeypatch) -> None:
    _many(jc)
    monkeypatch.setenv("DM_MODEL_RATES", "other=1/1")
    res = jc.run("--dry-run")
    assert res.exit_code == 2 and "DM_MODEL_RATES" in res.stderr


# --- judge model ---------------------------------------------------------------------------------


def test_judge_of_the_labelling_family_is_refused(jc: _Cli, monkeypatch) -> None:
    _many(jc)
    for model in ("judge-9", "deepseek-v4-flash, judge-9"):
        doc = json.loads(jc.files[1].read_text())
        jc.files[1].write_text(json.dumps({**doc, "model": model}))
        res = jc.run("--dry-run")
        assert res.exit_code == 2 and "judge-9" in res.stderr and "family" in res.stderr
    monkeypatch.setenv("DM_EXTRACTOR_MODEL", "minimax/judge-1")
    res = jc.run("--dry-run")
    assert res.exit_code == 2 and "family" in res.stderr


def test_effort_is_refused_for_a_provider_without_a_field(jc: _Cli, monkeypatch) -> None:
    _many(jc)
    monkeypatch.setenv("DM_JUDGE_MODEL", "kimi/kimi-k2")
    monkeypatch.setenv("DM_MODEL_RATES", "kimi-k2=1/2")
    res = jc.run("--dry-run")
    assert res.exit_code == 2 and "'kimi'" in res.stderr and "default" in res.stderr
    assert jc.run("--reasoning-effort", "default").exit_code == 0
    assert [m["reasoning"] for m in jc.made] == [None]
    monkeypatch.setenv("DM_JUDGE_MODEL", "minimax/judge-1")
    monkeypatch.setenv("DM_MODEL_RATES", "judge-1=1/2")
    jc.out = jc.dir / "low.json"
    assert jc.run().exit_code == 0 and jc.made[-1]["reasoning"] == "low"


def test_low_effort_is_sent_and_recorded(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _env(
        monkeypatch, DM_CLOUD_SPEND_LEDGER=str(tmp_path / "l.jsonl"),
        DM_MINIMAX_BASE_URL="https://mm.example/v1", DM_MINIMAX_API_KEY="k",
        DM_JUDGE_MODEL="minimax/judge-1",
    )  # fmt: skip
    bodies: list[dict[str, Any]] = []

    def post(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        bodies.append(json.loads(body))
        reply = {
            "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }
        return HttpResponse(200, json.dumps(reply).encode())

    s = load_settings(tmp_path / "none.env")
    run_id = cli._open_run(engine, "t")

    def build(role: str, reasoning: Any) -> Any:
        return build_named_llm(
            s, mr.resolve(s, role), db=engine, budget_usd=1, transport=post, reasoning=reasoning
        )

    build(mr.JUDGE, "low").complete("p", purpose="t", run_id=run_id)
    assert bodies[0]["reasoning_effort"] == "low"
    with engine.connect() as conn:
        assert conn.execute(sa.text("SELECT reasoning FROM llm_call")).scalar_one() == "low"
    with pytest.raises(ValueError, match="'off'"):  # thinking cannot be switched off there
        build(mr.JUDGE, "off")
    monkeypatch.setenv("DM_EXTRACTOR_MODEL", "deepseek/deepseek-v4-flash")
    s = load_settings(tmp_path / "none.env")
    with pytest.raises(ValueError, match="'low'"):
        build(mr.EXTRACTOR, "low")


# --- sector-only mode (TAX-705) ------------------------------------------------------------------


class _Sectors:
    """A judged taxonomy as the only input of ``--rejudge-sectors``."""

    def __init__(self, jc: _Cli) -> None:
        self.jc, self.source = jc, jc.dir / "judged.json"
        rows = [_row(1, "service", "alpha"), _row(1, "service", "beta"), _row(2, "method", "gamma")]
        self.a, self.b, self.g = a, b, g = [i.id for i in _items(*rows)]
        jc.items.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        record = {"model": "minimax/judge-1", "prompt_version": "v1", "kept": 8}
        self.full: dict[str, Any] = {
            "prompt_version": "v1",
            "model": "deepseek-v4-flash",
            "merged_from": ["x", "y"],
            "services": {"Testing": [b, a], "Repair": [a], "Other": []},
            "sectors": {"Marine": [], "Energy": [g, a, b], "Food": [a]},
            "families": {"All": {"services": ["Testing", "Repair"], "sectors": ["Energy"]}},
            "families_prompt_version": "v1",
            "judge": {"merged": [record, {**record, "kept": 1}]},
        }
        self.write()

    def write(self, **change: object) -> None:
        doc = {k: v for k, v in {**self.full, **change}.items() if v is not None}
        self.source.write_text(json.dumps(doc))

    def run(self, *extra: str):  # noqa: ANN201
        args = ["capability-judge", "--scope", str(EXAMPLE_SCOPE), "--items", str(self.jc.items)]
        args += ["--rejudge-sectors", str(self.source), "--out", str(self.jc.out)]
        return CliRunner().invoke(cli.app, [*args, *extra])


@pytest.fixture
def sc(jc: _Cli) -> _Sectors:
    return _Sectors(jc)


def test_rejudge_judges_sector_pairs_only_and_keeps_the_rest(sc: _Sectors) -> None:
    jc, seen = sc.jc, dict[Entry, int]()

    def judge(e: Entry) -> str:
        seen[e] = seen.get(e, 0) + 1
        if e == ("sector", "Energy", "alpha"):
            return "supported" if seen[e] == 1 else "unclear"
        return "not supported" if e[1] == "Food" else "supported"

    jc.judge = judge
    res = sc.run()
    assert res.exit_code == 0, res.output
    assert "4 pairs (0 service, 4 sector)" in res.stdout
    energy = [("sector", "Energy", t) for t in ("alpha", "beta", "gamma")]
    assert seen == dict.fromkeys([*energy, ("sector", "Food", "alpha")], 2)
    doc, full = jc.doc(), sc.full
    # the order of the source stays, so a cell that keeps its items keeps its quotes
    assert doc["sectors"] == {"Marine": [], "Energy": [sc.g, sc.b], "Food": []}
    assert list(doc["sectors"]) == list(full["sectors"])
    assert {k: v for k, v in doc.items() if k not in ("sectors", "judge", "usd", "items")} == {
        k: v for k, v in full.items() if k not in ("sectors", "judge")
    }
    services, sectors = doc["judge"]["services"], doc["judge"]["sectors"]
    digest = hashlib.sha256(sc.source.read_bytes()).hexdigest()
    assert services == {"prompt_versions": ["v1"], "taxonomy": digest, "record": full["judge"]}
    assert sectors["prompt_version"] == lj.PROMPT_VERSION
    assert sectors["inputs"]["taxonomies"] == [digest]
    assert (sectors["pairs"], sectors["kept"], sectors["rejected"]) == (4, 2, 2)
    assert (sectors["unjudged"], sectors["unjudged_pairs"]) == (0, [])


def test_rejudged_file_is_accepted_by_the_map_and_by_another_rejudge(sc: _Sectors) -> None:
    jc = sc.jc
    assert sc.run().exit_code == 0
    res = _map(jc, jc.out)  # item a has two service labels: needs the judge object
    assert res.exit_code == 0, res.output
    first, sc.source, jc.out = jc.doc(), jc.out, jc.dir / "second.json"
    assert sc.run().exit_code == 0
    assert jc.doc()["judge"]["services"] == first["judge"]["services"]
    other = {"prompt_version": "v0"}
    sc.source, jc.out = jc.dir / "merged.json", jc.dir / "third.json"
    sc.write(judge={"merged": [first["judge"], other]})
    assert sc.run().exit_code == 0
    assert jc.doc()["judge"]["services"]["prompt_versions"] == ["v1", "v0"]


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"judge": None}, "judge record"),
        ({"judge": []}, "judge record"),
        ({"judge": {"merged": [{"prompt_version": "v1"}, {}]}}, "prompt version"),
        ({"sectors": {"Energy": []}}, "no sector pairs"),
        ({"sectors": {"Energy": ["e9-00000000"]}}, "not in --items"),
        ({"services": {"Testing": ["e9-00000000"]}}, "not in --items"),
        ({"services": None}, "services"),
        ({"model": None}, "model"),
        ({"model": "judge-9"}, "family"),
    ],
)
def test_rejudge_refuses_before_any_call(sc: _Sectors, change: dict[str, object], why: str) -> None:
    sc.write(**change)
    res = sc.run()
    assert res.exit_code == 2 and why in res.stderr, res.output
    assert sc.jc.calls == [] and sc.jc.statuses() == [] and not sc.jc.out.parent.exists()


def test_rejudge_and_taxonomy_exclude_each_other_and_one_is_needed(sc: _Sectors) -> None:
    both = sc.run("--taxonomy", str(sc.source), "--taxonomy", str(sc.source))
    assert both.exit_code == 2 and "--rejudge-sectors" in both.stderr
    sc.jc.files = []
    neither = sc.jc.run()
    assert neither.exit_code == 2 and "--rejudge-sectors" in neither.stderr
    dropped = sc.run("--drop-label", "Food")
    assert dropped.exit_code == 2 and "--drop-label" in dropped.stderr
    sc.jc.out = sc.source
    assert sc.run().exit_code == 2 and sc.jc.calls == []


def test_rejudge_dry_run_and_budget_refusal_write_nothing(sc: _Sectors) -> None:
    res = sc.run("--dry-run")
    assert res.exit_code == 0 and "4 pairs" in res.stdout and "2 calls" in res.stdout
    res = sc.run("--budget-usd", "0.0001")
    assert res.exit_code == 2 and "exceeds --budget-usd" in res.stderr
    assert sc.jc.calls == [] and not sc.jc.out.parent.exists()


def test_rejudge_leaves_unjudged_pairs_out_then_resumes(sc: _Sectors) -> None:
    jc = sc.jc
    jc.scripted = {1: LlmError("cut"), 5: LlmError("cut")}
    res = sc.run("--batch-size", "2")
    assert res.exit_code == 1 and "2 pairs unjudged" in res.stderr and "--resume" in res.stderr
    left = {(s, i) for _, s, i in jc.doc()["judge"]["sectors"]["unjudged_pairs"]}
    written = {(s, i) for s, ids in jc.doc()["sectors"].items() for i in ids}
    assert len(left) == len(written) == 2 and not left & written
    assert jc.doc()["services"] == sc.full["services"] and jc.statuses() == ["failed"]
    jc.calls, jc.scripted = [], {}
    assert sc.run("--batch-size", "2", "--resume").exit_code == 0
    assert len(jc.calls) == 1 and jc.doc()["sectors"] == sc.full["sectors"]


def test_resume_of_the_other_mode_is_refused(sc: _Sectors) -> None:
    jc = sc.jc
    assert sc.run().exit_code == 0
    assert json.loads(jc.log.read_text().splitlines()[0])["params"]["mode"] == "rejudge-sectors"
    jc.files = [sc.source, sc.source]
    jc.calls = []
    res = jc.run("--resume")
    assert res.exit_code == 2 and "mode" in res.stderr
    jc.out = jc.dir / "normal.json"
    assert jc.run().exit_code == 0
    jc.calls = []
    res = sc.run("--resume")
    assert res.exit_code == 2 and "changed mode" in res.stderr and jc.calls == []


def test_normal_mode_output_and_verdict_file_are_pinned(jc: _Cli) -> None:
    """The sector-only mode must not change what the normal mode writes."""
    ids = _many(jc, 2)
    assert jc.run().exit_code == 0
    digests = [hashlib.sha256(p.read_bytes()).hexdigest() for p in jc.files]
    items = hashlib.sha256(jc.items.read_bytes()).hexdigest()
    common = {"reasoning_effort": "low", "prompt_version": "v2", "seed": 701, "batch_size": 20}
    expected = {
        "prompt_version": "v1", "model": "deepseek-v4-flash", "usd": 0.02, "items": 2,
        "services": {"Testing": ids, "Other": []}, "sectors": {"Energy": []},
        "judge": {
            "model": "minimax/judge-1", "family": "judge", "prompt_version": "v2", "passes": 2,
            "reasoning_effort": "low", "seed": 701, "batch_size": 20, "dropped_labels": [],
            "inputs": {"items": items, "taxonomies": digests},
            "pairs": 2, "kept": 2, "rejected": 0, "unjudged": 0, "unjudged_pairs": [],
        },
    }  # fmt: skip
    assert jc.out.read_text() == json.dumps(expected, indent=2) + "\n"
    params = {"items": items, "taxonomies": digests, "judge": "minimax/judge-1", **common}
    lines = jc.log.read_text().splitlines()
    assert lines[0] == json.dumps({"params": {**params, "dropped_labels": []}})
    assert [sorted(json.loads(x)) for x in lines[1:]] == [["batch", "pass", "usd", "verdicts"]] * 2


# --- one prompt: v3 of GAP-707 was removed after GAP-708 -----------------------------------------

# sha256 of judge_prompt for the two pairs below, taken on the code before v3 existed
V2_SHA256 = "652cdb3e4a9e85f1f900cac6f1e35686da6ae9b74b165aae6c6e1f69977cc60f"


def _two_pairs() -> tuple[list[lj.Pair], dict[str, Any]]:
    service, method = _items(_row(1, "service", "alpha"), _row(2, "method", "beta"))
    pairs = [lj.Pair("services", "Testing", service.id), lj.Pair("sectors", "Energy", method.id)]
    return pairs, {i.id: i for i in (service, method)}


def test_prompt_v2_stays_byte_for_byte() -> None:
    pairs, items = _two_pairs()
    assert lj.PROMPT_VERSION == "v2"
    prompt = lj.judge_prompt(pairs, items)
    assert hashlib.sha256(prompt.encode()).hexdigest() == V2_SHA256


def test_there_is_no_prompt_version_option(jc: _Cli) -> None:
    _many(jc, 3)
    res = jc.run("--prompt-version", "v2")
    assert res.exit_code == 2 and "No such option" in res.stderr and jc.calls == []


def test_a_stored_v3_verdict_file_is_not_resumed_but_its_rejections_are_read(jc: _Cli) -> None:
    _many(jc, 3)
    jc.judge = lambda e: "not supported"
    assert jc.run().exit_code == 0
    head, *rest = jc.log.read_text().splitlines(keepends=True)
    params = json.loads(head)["params"]
    assert params["prompt_version"] == "v2"
    v3 = json.dumps({"params": {**params, "prompt_version": "v3"}}) + "\n"
    jc.log.write_text("".join([v3, *rest]))
    jc.calls = []
    res = jc.run("--resume")
    assert res.exit_code == 2 and "changed prompt_version" in res.stderr and jc.calls == []
    assert len(lj.rejected_pairs(jc.log)) == 3


# --- one --fill-gaps file, earlier rejections, adding to a judged taxonomy (GAP-707) -------------


class _Add:
    """A proposals file of ``--fill-gaps`` and the judged taxonomy that has the gaps."""

    def __init__(self, jc: _Cli) -> None:
        self.jc, self.base = jc, jc.dir / "base.json"
        rows = [_row(1, "service", "alpha"), _row(1, "service", "beta"), _row(2, "method", "gamma")]
        self.a, self.b, self.g = a, b, g = [i.id for i in _items(*rows)]
        jc.files = jc.files[:1]
        jc.write(rows, {"services": {"Testing": [b], "Repair": [a]}, "sectors": {"Energy": [g]}},
                 gaps={})  # fmt: skip
        self.full: dict[str, Any] = {
            "prompt_version": "v1",
            "model": "labeller-0",
            "usd": 9.0,
            "items": 3,
            "services": {"Testing": [a], "Repair": []},
            "sectors": {"Energy": [a]},
            "families": {"All": {"services": ["Testing"], "sectors": ["Energy"]}},
            "judge": {"services": {"prompt_versions": ["v1"]}, "sectors": {"prompt_version": "v2"}},
        }
        self.write()

    def write(self, **change: object) -> None:
        doc = {k: v for k, v in {**self.full, **change}.items() if v is not None}
        self.base.write_text(json.dumps(doc))

    def run(self, *extra: str):  # noqa: ANN201
        return self.jc.run("--add-to", str(self.base), *extra)


@pytest.fixture
def add(jc: _Cli) -> _Add:
    return _Add(jc)


def _verdict_file(path: Path, *rows: list[list[str]], tail: str = "") -> Path:
    lines = [{"params": {}}, *({"pass": 1, "batch": 1, "verdicts": r} for r in rows)]
    path.write_text("".join(json.dumps(x) + "\n" for x in lines) + tail)
    return path


def test_one_taxonomy_is_enough_if_fill_gaps_wrote_it(add: _Add) -> None:
    jc = add.jc
    assert jc.run().exit_code == 0 and jc.doc()["judge"]["kept"] == 3
    _edit(jc.files[0], '"gaps"', '"other"')
    jc.out = jc.dir / "second.json"
    res = jc.run()
    assert res.exit_code == 2 and "at least two" in res.stderr


def test_pairs_an_earlier_verdict_file_rejected_are_not_judged(add: _Add) -> None:
    jc = add.jc
    one = _verdict_file(
        jc.dir / "one.jsonl",
        [["services", "Testing", add.b, "supported"], ["sectors", "Energy", add.g, "supported"]],
        [["services", "Testing", add.b, "unclear"], ["sectors", "Energy", add.g, "supported"]],
        tail='{"pass": 2, "ba',  # torn write
    )
    two = _verdict_file(jc.dir / "two.jsonl", [["services", "Gone", add.a, "not supported"]])
    skip = ["--skip-rejected", str(one), "--skip-rejected", str(two)]
    res = jc.run(*skip, "--dry-run")
    assert res.exit_code == 0 and "2 pairs (1 service, 1 sector)" in res.stdout
    assert "skipped: 1 pairs" in res.stdout
    assert jc.run(*skip).exit_code == 0
    assert {e[2] for c in jc.calls for e in c} == {"alpha", "gamma"}
    record = jc.doc()["judge"]
    digests = [hashlib.sha256(p.read_bytes()).hexdigest() for p in (one, two)]
    assert record["skipped_rejected"] == {"files": digests, "pairs": 1}
    assert (record["pairs"], record["kept"]) == (2, 2)
    res = jc.run("--resume")
    assert res.exit_code == 2 and "changed skipped_rejected" in res.stderr


@pytest.mark.parametrize(
    "text", ["", "[1]\n", "no json\n", '{"a": 1}\n', '{"verdicts": [["x"]]}\n']
)
def test_skip_rejected_refuses_a_file_without_verdicts(add: _Add, text: str) -> None:
    path = add.jc.dir / "bad.jsonl"
    path.write_text(text)
    res = add.jc.run("--skip-rejected", str(path))
    assert res.exit_code == 2 and "bad.jsonl" in res.stderr and add.jc.calls == []


def test_supported_pairs_are_added_to_the_judged_taxonomy(add: _Add) -> None:
    jc, full = add.jc, add.full
    jc.judge = lambda e: "not supported" if e[1] == "Repair" else "supported"
    res = add.run()
    assert res.exit_code == 0, res.output
    doc = jc.doc()
    assert doc["services"] == {"Testing": [add.a, add.b], "Repair": []}
    assert doc["sectors"] == {"Energy": [add.a, add.g]}
    assert doc["model"] == "labeller-0, deepseek-v4-flash" and doc["families"] == full["families"]
    old, new = doc["judge"]["merged"]
    assert old == full["judge"] and (new["pairs"], new["kept"], new["rejected"]) == (3, 2, 1)
    digest = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in (add.base, jc.files[0])}
    assert doc["judge"]["sources"] == [
        {"taxonomy": digest[add.base]},
        {"taxonomies": [digest[jc.files[0]]]},
    ]
    assert _map(jc, jc.out).exit_code == 0


def test_items_of_the_target_that_are_not_judged_stay(add: _Add) -> None:
    # --fill-gaps gets the counted items only; the taxonomy also names items the unit rule hides
    add.write(services={"Testing": ["e9-00000000", add.a], "Repair": []})
    res = add.run()
    assert res.exit_code == 0, res.output
    assert add.jc.doc()["services"]["Testing"] == ["e9-00000000", add.a, add.b]


def test_stored_verdicts_are_added_later_without_a_call(add: _Add) -> None:
    jc = add.jc
    assert jc.run().exit_code == 0
    jc.calls = []
    assert add.run("--resume").exit_code == 0 and jc.calls == []
    assert jc.doc()["services"] == {"Testing": [add.a, add.b], "Repair": [add.a]}


@pytest.mark.parametrize(
    ("change", "why"),
    [
        ({"judge": None}, "judge record"),
        ({"judge": {"kept": 1}}, "prompt version"),
        ({"services": {"Testing": []}}, "label set"),
        ({"model": None}, "model"),
        ({"sectors": {"Energy": ["@g"]}}, "already"),
    ],
)
def test_add_to_refuses_before_any_call(add: _Add, change: dict[str, Any], why: str) -> None:
    if why == "already":
        change = {"sectors": {"Energy": [add.g]}}
    add.write(**change)
    res = add.run()
    assert res.exit_code == 2 and why in res.stderr, res.output
    assert add.jc.calls == [] and not add.jc.out.parent.exists()


def test_new_options_do_not_go_with_rejudge_sectors(sc: _Sectors) -> None:
    for option in ("--add-to", "--skip-rejected"):
        res = sc.run(option, str(sc.source))
        assert res.exit_code == 2 and option in res.stderr and sc.jc.calls == []


def test_out_is_never_one_of_the_new_inputs(add: _Add) -> None:
    add.jc.out = add.base
    before = add.base.read_bytes()
    assert add.run().exit_code == 2 and add.base.read_bytes() == before


def test_items_of_an_excluded_domain_are_refused(jc: _Cli) -> None:
    """SITE-710: nothing is asked; the pack excludes ``barred.example``."""
    _many(jc, 2)
    rows = [json.loads(x) for x in jc.items.read_text().splitlines()]
    rows.append({**rows[0], "url": "https://www.barred.example/x"})
    jc.items.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    for extra in ((), ("--dry-run",)):
        res = jc.run(*extra)
        assert res.exit_code == 2 and "1 item(s)" in res.stderr and "site-purge" in res.stderr
        assert "barred" not in res.stderr
    assert jc.prompts == [] and not jc.out.exists() and jc.statuses() == []
