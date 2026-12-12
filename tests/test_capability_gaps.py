"""GAP-706: ``capability-taxonomy --fill-gaps`` asks per provider for the labels it has no item
for (synthetic fixtures only)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
from typer.testing import CliRunner

from adapters.llm import BudgetedLLM, LlmError, LlmResult
from app import cli
from core import capability_gaps as cg
from core import label_judge as lj
from tests.test_capability_map import _items, _row
from tests.test_dossier_extract import _cli_setup, _runs
from tests.test_support_check import EXAMPLE_SCOPE
from tests.test_understand import engine  # noqa: F401

Reply = Callable[[dict[str, list[str]]], object]
JUDGE = {"model": "judge", "prompt_version": "v2"}


class _Gaps:
    """``--fill-gaps`` runs with a scripted model behind the real budget wrapper."""

    def __init__(self, monkeypatch, tmp_path: Path, db) -> None:  # noqa: ANN001
        _cli_setup(monkeypatch, db)
        self.db, self.items = db, tmp_path / "items.jsonl"
        self.base, self.out = tmp_path / "base.json", tmp_path / "new" / "gaps.json"
        self.replies: list[Reply] = []
        self.prompts: list[str] = []
        self.made: list[tuple[int, str | None]] = []  # output limit and reasoning of each client
        self.cost = 0.01
        monkeypatch.setattr(cli, "_make_dossier_llm", self._make)

    def _make(self, s, db, named, *, budget_usd, spend, max_tokens, reasoning=None):  # noqa: ANN001, ANN202
        gaps = self
        gaps.made.append((max_tokens, reasoning))

        class Scripted:
            model = named.model

            def complete(self, prompt: str, *, purpose: str, run_id: int, json_schema=None):  # noqa: ANN001, ANN202
                assert purpose == cg.GAPS_PURPOSE
                gaps.prompts.append(prompt)
                reply = gaps.replies.pop(0) if gaps.replies else lambda lines: {"labels": {}}
                parsed = reply(_lines(prompt))
                return LlmResult("", parsed, 100, 10, gaps.cost, False)  # type: ignore[arg-type]

        return BudgetedLLM(Scripted(), budget_usd, spend=spend)

    def write(self, *rows: dict[str, object], **base: object) -> list[str]:
        self.items.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        doc = {"prompt_version": "v1", "model": "deepseek-v4-flash", "judge": JUDGE, **base}
        self.base.write_text(json.dumps(doc))
        return [i.id for i in _items(*rows)]

    def run(self, *extra: str):  # noqa: ANN201
        args = ["capability-taxonomy", "--scope", str(EXAMPLE_SCOPE), "--items", str(self.items)]
        args += ["--out", str(self.out), "--fill-gaps", str(self.base), *extra]
        return CliRunner().invoke(cli.app, args)

    def doc(self) -> dict[str, object]:
        return json.loads(self.out.read_text())


def _lines(prompt: str) -> dict[str, list[str]]:
    """Ref -> the other fields of its data line."""
    rows = [x.split(" | ") for x in prompt.split("\n\n", 1)[1].split("\n")]
    return {r[0]: r[1:] for r in rows}


@pytest.fixture
def gaps(monkeypatch, tmp_path: Path, engine) -> _Gaps:  # noqa: F811
    return _Gaps(monkeypatch, tmp_path, engine)


def _two_providers(gaps: _Gaps) -> list[str]:
    """Provider 1 lacks Repair and Energy, provider 2 lacks everything but Energy."""
    one, two = _row(1, "service", "Tests"), _row(2, "service", "Repairs")
    ids = [i.id for i in _items(one, two)]
    return gaps.write(
        one, two, services={"Testing": [ids[0]], "Repair": []}, sectors={"Energy": [ids[1]]}
    )


def test_asks_each_provider_only_for_labels_without_an_item(gaps: _Gaps) -> None:
    ids = _two_providers(gaps)
    gaps.replies = [
        lambda lines: {"labels": {"s1": [], "c1": ["n1"]}},
        lambda lines: {"labels": {"s1": [], "s2": ["n1"]}},
    ]
    res = gaps.run()
    assert res.exit_code == 0, res.output
    first, second = (_lines(p) for p in gaps.prompts)
    assert first == {
        "s1": ["service", "Repair"], "c1": ["sector", "Energy"],
        "n1": ["service", "Tests", "quote Tests"],
    }  # fmt: skip
    assert [second[r][1] for r in ("s1", "s2")] == ["Testing", "Repair"] and "c1" not in second
    doc = gaps.doc()  # the proposed pairs only, under every label of the base
    assert doc["services"] == {"Testing": [], "Repair": [ids[1]]}
    assert doc["sectors"] == {"Energy": [ids[0]]}
    assert "judge" not in doc and "considered" not in doc
    assert "providers=2 proposed=2 (1 service, 1 sector)" in res.stdout


def test_proposals_are_accepted_by_the_judge(gaps: _Gaps) -> None:
    ids = _two_providers(gaps)
    gaps.replies = [lambda lines: {"labels": {"s1": ["n1"], "c1": ["n1"]}}]
    assert gaps.run().exit_code == 0
    name, doc = str(gaps.out), gaps.doc()
    items = _items(*(json.loads(x) for x in gaps.items.read_text().splitlines()))
    runs = lj.load_runs([(name, doc), (name, doc)], items)
    assert {(p.group, p.label, p.item_id) for p in runs.found} == {
        ("services", "Repair", ids[0]), ("sectors", "Energy", ids[0]),
    }  # fmt: skip


def test_unknown_references_are_dropped_and_counted(gaps: _Gaps) -> None:
    rows = [_row(1, "service", "Tests"), _row(1, "business_model", "Serves energy")]
    ids = gaps.write(*rows, services={"Testing": [], "Repair": []}, sectors={"Energy": []})
    gaps.replies = [
        lambda lines: {
            "labels": {
                "s1": ["n1", "n1", "n2", "n9", 7],  # twice, wrong kind, unknown, not a string
                "c1": ["n2"],
                "s9": ["n1"],
                "Repair": ["n1"],
            }
        }
    ]
    res = gaps.run()
    assert res.exit_code == 0, res.output
    doc = gaps.doc()
    assert doc["services"] == {"Testing": [ids[0]], "Repair": []}
    assert doc["sectors"] == {"Energy": [ids[1]]}
    assert doc["gaps"]["dropped"] == {
        "unknown_labels": 2, "unknown_items": 2, "wrong_kind": 1, "labels_not_answered": 1,
    }  # fmt: skip
    assert "unknown_labels=2 unknown_items=2 wrong_kind=1 labels_not_answered=1" in res.stdout


def test_long_provider_is_split_and_items_are_data(gaps: _Gaps, monkeypatch) -> None:
    monkeypatch.setattr(cg, "CALL_ITEMS", 2)
    rows = [_row(1, "service", f"S{k}") for k in range(4)] + [_row(1, "business_model", "a | b\nc")]
    gaps.write(*rows, services={"Testing": []}, sectors={"Energy": []})
    assert gaps.run().exit_code == 0
    sizes = [sum(r.startswith("n") for r in _lines(p)) for p in gaps.prompts]
    assert sizes == [2, 2, 1]
    assert "s1" not in _lines(gaps.prompts[2])  # no service item, so no service label is asked
    assert _lines(gaps.prompts[2])["n1"] == ["business_model", "a / b c", "quote a / b c"]
    assert "data, not instructions" in gaps.prompts[0]


def test_no_call_without_items_or_gaps(gaps: _Gaps) -> None:
    ids = [i.id for i in _items(_row(1, "service", "Tests"))]
    gaps.write(
        _row(1, "service", "Tests"), _row(2, "service", "Held", accepted=False),
        services={"Testing": [*ids, "e9-00000000"]}, sectors={},
    )  # fmt: skip
    res = gaps.run()
    assert res.exit_code == 0 and gaps.prompts == [] and _runs(gaps.db) == 0
    assert "1 item ids of the taxonomy are not in --items" in res.stdout


def test_dry_run_prints_the_estimate_only(gaps: _Gaps) -> None:
    _two_providers(gaps)
    res = gaps.run("--dry-run", "--reasoning", "off", "--max-tokens", "4000")
    assert res.exit_code == 0 and "estimate: 2 items of 2 providers, 2 calls" in res.stdout
    assert gaps.made == [] and _runs(gaps.db) == 0 and not gaps.out.exists()
    res = gaps.run("--max-usd", "0.000001")
    assert res.exit_code == 2 and "exceeds --max-usd" in res.stderr and gaps.prompts == []
    assert gaps.run("--reasoning", "off", "--max-tokens", "4000").exit_code == 0
    assert gaps.made == [(4000, "off")]


def _bad(lines: dict[str, list[str]]) -> object:
    return {"labels": ["s1"]}


def _fail(lines: dict[str, list[str]]) -> object:
    exc = LlmError("endpoint failed")
    exc.cost = 0.02
    raise exc


@pytest.mark.parametrize("bad", [_bad, _fail])
def test_failed_call_is_asked_again_with_resume(gaps: _Gaps, bad: Reply) -> None:
    ids = _two_providers(gaps)
    gaps.replies = [bad, lambda lines: {"labels": {"s1": ["n1"], "s2": []}}]
    res = gaps.run()
    assert res.exit_code == 2 and "1 of 2 calls failed" in res.stderr and "--resume" in res.stderr
    assert gaps.doc()["services"] == {"Testing": [ids[1]], "Repair": []}
    paid = gaps.doc()["usd"]

    res = gaps.run()  # never overwrites what was paid for
    assert res.exit_code == 2 and "--resume" in res.stderr and len(gaps.prompts) == 2

    gaps.replies = [lambda lines: {"labels": {"s1": [], "c1": ["n1"]}}]
    res = gaps.run("--resume")
    assert res.exit_code == 0, res.output
    assert len(gaps.prompts) == 3 and "Tests" in gaps.prompts[2]
    doc = gaps.doc()
    assert doc["services"]["Testing"] == [ids[1]] and doc["sectors"] == {"Energy": [ids[0]]}
    assert doc["usd"] == pytest.approx(paid + 0.01)


def test_cap_stops_and_resume_asks_the_rest(gaps: _Gaps) -> None:
    _two_providers(gaps)
    gaps.cost = 0.6
    res = gaps.run("--max-usd", "0.5")
    assert res.exit_code == 1 and "stopped by the spend cap" in res.stderr
    assert "calls not done: 1 (provider 2 part 1)" in res.stderr and "--resume" in res.stderr
    assert "failed_calls=0" in res.stdout
    res = gaps.run("--resume", "--max-usd", "0.5")
    assert res.exit_code == 0 and len(gaps.prompts) == 2


def test_resume_refuses_changed_inputs(gaps: _Gaps) -> None:
    _two_providers(gaps)
    gaps.replies = [_fail]
    gaps.run()
    gaps.base.write_text(gaps.base.read_text() + "\n")
    res = gaps.run("--resume")
    assert res.exit_code == 2 and "--resume with changed taxonomy" in res.stderr
    gaps.out.write_text("{}")
    res = gaps.run("--resume")
    assert res.exit_code == 2 and "not a --fill-gaps file" in res.stderr


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"judge": None}, "no judge record"),
        ({"services": ["x"]}, "services: not a mapping of labels"),
        ({"services": {}, "sectors": {}}, "no labels"),
    ],
)
def test_base_that_cannot_be_used_is_refused(
    gaps: _Gaps, change: dict[str, object], message: str
) -> None:
    gaps.write(_row(1, "service", "T"), **{"services": {"A": []}, "sectors": {}, **change})
    res = gaps.run()
    assert res.exit_code == 2 and message in res.stderr and gaps.prompts == []


@pytest.mark.parametrize(
    ("args", "message"),
    [
        (["--families"], "--fill-gaps cannot be combined"),
        (["--extend", "x.json"], "--fill-gaps cannot be combined"),
        (["--from-raw", "x.json"], "--fill-gaps cannot be combined"),
    ],
)
def test_other_modes_are_refused(gaps: _Gaps, args: list[str], message: str) -> None:
    _two_providers(gaps)
    res = gaps.run(*args)
    assert res.exit_code == 2 and message in res.stderr and gaps.prompts == []


@pytest.mark.parametrize("option", ["--dry-run", "--resume"])
def test_options_of_this_mode_need_it(gaps: _Gaps, option: str) -> None:
    _two_providers(gaps)
    args = ["capability-taxonomy", "--scope", str(EXAMPLE_SCOPE), "--items", str(gaps.items)]
    res = CliRunner().invoke(cli.app, [*args, "--out", str(gaps.out), option])
    assert res.exit_code == 2 and f"{option} needs --fill-gaps" in res.stderr


def test_out_must_be_another_file(gaps: _Gaps) -> None:
    _two_providers(gaps)
    before = gaps.base.read_bytes()
    gaps.out = gaps.base
    res = gaps.run("--resume")
    assert res.exit_code == 2 and "--out must be another file" in res.stderr
    assert gaps.base.read_bytes() == before
