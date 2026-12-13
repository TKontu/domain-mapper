"""SITE-711: no call sends a taxonomy label whose items are all gone (synthetic fixtures only)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from adapters.llm import LlmResult
from app import cli
from core import capability_map as cm
from tests.test_capability_map import _items, _row
from tests.test_dossier_extract import _cli_setup, _runs
from tests.test_support_check import EXAMPLE_SCOPE
from tests.test_understand import engine  # noqa: F401

ROWS = [_row(1, "service", "Tests"), _row(2, "service", "Repairs"), _row(2, "service", "New")]
KEPT, OTHER, NEW = (i.id for i in _items(*ROWS))
GONE = "e1-00000000"
MODES = ["--families", "--extend", "--fill-gaps"]
JUDGE = {"model": "judge", "prompt_version": "v2"}


class _Case:
    def __init__(self, monkeypatch, tmp_path: Path, db) -> None:  # noqa: ANN001
        _cli_setup(monkeypatch, db)
        self.db, self.dir, self.scope = db, tmp_path, EXAMPLE_SCOPE
        self.items, self.tax = tmp_path / "items.jsonl", tmp_path / "tax.json"
        self.items.write_text("\n".join(json.dumps(r) for r in ROWS) + "\n")
        self.prompts: list[str] = []
        self.answer: dict[str, object] = {"services": [], "sectors": [], "labels": {}}
        self.answer["families"] = [{"label": "Lab", "ids": ["s1"]}]
        case = self

        class Fake:
            model = "deepseek-v4-flash"

            def complete(self, prompt: str, **kw: object) -> LlmResult:
                case.prompts.append(prompt)
                return LlmResult("", case.answer, 1, 1, 0.0, False)  # type: ignore[arg-type]

        monkeypatch.setattr(cli, "_make_dossier_llm", lambda *a, **kw: Fake())

    def exclude(self, *domains: str) -> None:
        """Use a pack that excludes ``domains`` only; the example pack excludes one itself."""
        self.scope = self.dir / f"pack{len(domains)}"
        shutil.copytree(EXAMPLE_SCOPE, self.scope)
        path = self.scope / "scope.yaml"
        data = yaml.safe_load(path.read_text())
        data["excluded_domains"] = [{"domain": d, "reason": "asked", "since": "2026-01-02"} for d in domains]
        path.write_text(yaml.safe_dump(data))

    def write(self, services: object, sectors: object = None, **doc: object) -> None:
        full = {"prompt_version": "v1", "model": "deepseek-v4-flash", "judge": JUDGE, **doc}
        self.tax.write_text(json.dumps({**full, "services": services, "sectors": sectors or {}}))

    def run(self, mode: str, *, items: bool = True):  # noqa: ANN201
        args = ["capability-taxonomy", "--scope", str(self.scope), mode]
        if mode == "--families":
            args += ["--out", str(self.tax)]
        else:
            args += [str(self.tax), "--out", str(self.dir / "out.json")]
        return CliRunner().invoke(
            cli.app, args + (["--items", str(self.items)] if items else [])
        )  # fmt: skip


@pytest.fixture
def case(monkeypatch, tmp_path: Path, engine) -> _Case:  # noqa: F811
    return _Case(monkeypatch, tmp_path, engine)


@pytest.mark.parametrize("mode", MODES)
def test_label_whose_items_are_gone_is_refused_before_any_call(case: _Case, mode: str) -> None:
    case.write({"Testing": [KEPT, GONE], "Lost": [GONE]}, {"Lost sector": [GONE]})
    before = case.tax.read_text()
    res = case.run(mode)
    assert res.exit_code == 2, res.output
    assert "2 label(s)" in res.stderr and "rebuild the taxonomy" in res.stderr
    assert "'Lost'" in res.stderr and "'Lost sector'" in res.stderr
    assert "Testing" not in res.stderr and "estimate" not in res.stdout
    assert case.prompts == [] and _runs(case.db) == 0
    assert case.tax.read_text() == before and not (case.dir / "out.json").exists()


@pytest.mark.parametrize("mode", MODES)
def test_label_with_one_item_left_is_sent_as_before(case: _Case, mode: str) -> None:
    case.write({"Testing": [KEPT, GONE], "Repair": [OTHER]})
    res = case.run(mode)
    assert res.exit_code == 0, res.output
    assert case.prompts and "Testing" in case.prompts[-1]
    assert res.stderr == "" and "label(s) sent" not in res.stdout


@pytest.mark.parametrize("mode", MODES)
def test_label_that_a_judge_left_empty_is_sent_with_a_note(case: _Case, mode: str) -> None:
    case.write({"Testing": [KEPT], "Unused": []})
    res = case.run(mode)
    assert res.exit_code == 0, res.output
    assert "Unused" in case.prompts[-1]
    assert "note: 1 label(s)" in res.stdout and "'Unused'" in res.stdout and res.stderr == ""


@pytest.mark.parametrize("mode", ["--families", "--extend"])
@pytest.mark.parametrize(
    "record",
    [
        {"items": 3, "considered": [KEPT, OTHER]},
        {"items": 3, "service_items_assigned": 2, "extend_prompt_version": "v2"},
    ],
    ids=["first call", "extended"],
)
def test_label_emptied_after_the_file_was_written_is_refused(
    case: _Case, mode: str, record: dict[str, object]
) -> None:
    """``site-purge`` takes the ids out of the taxonomy too; the counts of the file stay."""
    case.write({"Testing": [KEPT], "Lost": []}, judge=None, **record)
    res = case.run(mode)
    assert res.exit_code == 2 and "1 label(s)" in res.stderr and "'Lost'" in res.stderr
    assert case.prompts == []


def test_extend_without_a_call_for_the_group_is_not_refused(case: _Case) -> None:
    case.write({"Testing": [KEPT]}, {"Lost": [GONE]}, considered=[KEPT, OTHER, NEW])
    res = case.run("--extend")
    assert res.exit_code == 0 and case.prompts == [], res.output


def test_families_needs_items_only_for_a_pack_with_excluded_domains(case: _Case) -> None:
    case.exclude()
    case.write({"Testing": [KEPT], "Lost": [GONE]})
    assert case.run("--families", items=False).exit_code == 0
    assert len(case.prompts) == 1
    case.exclude("unrelated.test")
    res = case.run("--families", items=False)
    assert res.exit_code == 2 and "--families needs --items" in res.stderr
    assert len(case.prompts) == 1
    case.write({"Testing": [KEPT]})
    assert case.run("--families").exit_code == 0 and len(case.prompts) == 2


def test_families_refuses_items_of_an_excluded_domain(case: _Case) -> None:
    case.write({"Testing": [KEPT]})
    case.exclude(str(ROWS[0]["url"]).split("/")[2])
    res = case.run("--families")
    assert res.exit_code == 2 and "excluded domain" in res.stderr and case.prompts == []


def test_labels_without_item_by_kind() -> None:
    doc = {"services": {"A": [KEPT], "B": [GONE], "C": []}, "sectors": {"D": [GONE]}}
    sent = {"services": ["A", "B", "C"]}
    assert cm.labels_without_item(doc, sent, _items(*ROWS)) == (
        [("services", "B")], [("services", "C")],
    )  # fmt: skip
