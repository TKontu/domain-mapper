"""Tests for FE-10 ``landscape method`` (static method page); offline, tmp_path only."""

from __future__ import annotations

import json
import re
import shutil
from collections.abc import Callable
from html import escape
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from app import cli
from tests._small_example import small_example

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_SCOPE = small_example()
HOSTILE = "<script>alert('x')</script>"
BASIS = "LLM-built silver labels"
SECTIONS = [
    "scope",
    "statuses",
    "rubric",
    "evaluation",
    "sources",
    "pipeline",
    "versions",
    "limitations",
]


def _row(**kw: object) -> dict[str, object]:
    return {
        "rubric_version": "0.0.1",
        "extractor_model": "model-a",
        "verifier_model": "model-b",
        "decided_by": "auto",
        "status": "strong",
        "created_at": "2026-01-02T00:00:00+00:00",
        **kw,
    }


def _brief(**kw: object) -> dict[str, object]:
    return {"entity_id": 1, "brief_id": 1, "model": "model-c", "prompt_version": "p1", **kw}


def _gate(overall: str = "fail", **criteria: tuple[str, list[str]]) -> dict[str, object]:
    return {
        "version": 1,
        "overall": overall,
        "criteria": {c: {"release": r, "reasons": why} for c, (r, why) in criteria.items()},
    }


def _pack(tmp_path: Path, file: str, change: Callable[[dict[str, Any]], object]) -> Path:
    """Copy the example pack and apply ``change`` to the parsed ``file``."""
    scope = tmp_path / "pack"
    if not scope.exists():
        shutil.copytree(EXAMPLE_SCOPE, scope)
    path = scope / file
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(data)
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return scope


def _run(
    tmp_path: Path,
    scope: Path = EXAMPLE_SCOPE,
    *,
    export: list[dict[str, object]] | str | None = None,
    offerings: list[dict[str, object]] | str | None = None,
    gate: dict[str, object] | str | None = None,
    basis: str | None = None,
):
    args = ["method", "--scope", str(scope), "--out", str(tmp_path / "m.html")]
    for name, lines in (("export", export), ("offerings", offerings)):
        if lines is not None:
            path = tmp_path / f"{name}.jsonl"
            text = lines if isinstance(lines, str) else "".join(json.dumps(x) + "\n" for x in lines)
            path.write_text(text, encoding="utf-8")
            args += [f"--{name}", str(path)]
    if gate is not None:
        path = tmp_path / "gate.json"
        path.write_text(gate if isinstance(gate, str) else json.dumps(gate), encoding="utf-8")
        args += ["--gate-report", str(path)]
    if basis is not None:
        args += ["--gate-basis", basis]
    return CliRunner().invoke(cli.app, args)


def _page(tmp_path: Path, scope: Path = EXAMPLE_SCOPE, **kw: Any) -> str:
    result = _run(tmp_path, scope, **kw)
    assert result.exit_code == 0, result.output
    return (tmp_path / "m.html").read_text(encoding="utf-8")


def _section(page: str, name: str) -> str:
    match = re.search(rf'<section id="{name}">.*?</section>', page, flags=re.S)
    assert match is not None, name
    return match.group(0)


def _criterion(page: str, criterion: str) -> str:
    text = _section(page, "rubric")
    match = re.search(rf'<div data-criterion="{criterion}".*?</div>', text, flags=re.S)
    assert match is not None
    return match.group(0)


def test_sections_in_order_and_page_is_self_contained(tmp_path) -> None:
    page = _page(tmp_path)
    assert re.findall(r'<section id="([^"]+)"', page) == SECTIONS
    for token in ("<script", "<link", "src=", "href=", "url(", "http://", "https://"):
        assert token not in page


def test_scope_section(tmp_path) -> None:
    text = _section(_page(tmp_path), "scope")
    for value in (
        "example",
        "0.0.1",
        "Translation agency landscape (illustrative)",
        "internal_evaluation",
        "Organisation buying certified translation",
        "Freelancer networks",
        "Platforms or cooperatives brokering",
        "Home market",
        "XA, XB, XC",
        "near_exhaustive",
        "core",
    ):
        assert value in text
    assert "not declared" not in text


def test_absent_purpose_and_layer_label(tmp_path) -> None:
    def change(data: dict[str, Any]) -> None:
        data.pop("purpose")
        data["layers"][0].pop("label")

    text = _section(_page(tmp_path, _pack(tmp_path, "scope.yaml", change)), "scope")
    assert "not declared" in text
    assert "<td>home</td>" in text


def test_statuses_in_pack_order_with_value_colour_and_meaning(tmp_path) -> None:
    text = _section(_page(tmp_path), "statuses")
    rows = re.findall(r'<tr data-status="([^"]+)">(.*?)</tr>', text, flags=re.S)
    assert [r[0] for r in rows] == ["strong", "standard", "weak", "red_flag", "silent", "na"]
    by_id = dict(rows)
    assert "<td>3</td>" in by_id["strong"]
    assert "background:green" in by_id["strong"] and ">green<" in by_id["strong"]
    assert "<td>0</td>" in by_id["red_flag"]
    assert "no value" in by_id["silent"] and "no value" in by_id["na"]
    assert 'class="swatch hatched"' in by_id["na"] and ">hatched<" in by_id["na"]
    assert "no evidence was found" in text
    assert "not evidence of absence" in text
    assert "mean" in text and "coverage" in text and "grounded" in text


def test_unsafe_colour_is_text_only(tmp_path) -> None:
    colour = "red;background:url(//x.example/a)"
    scope = _pack(
        tmp_path, "rubric.yaml", lambda d: d["status_scale"][0].__setitem__("color", colour)
    )
    page = _page(tmp_path, scope)
    assert f">{colour}<" in page
    assert f"background:{colour}" not in page


def test_rubric_in_pack_order_with_details(tmp_path) -> None:
    page = _page(tmp_path)
    text = _section(page, "rubric")
    assert re.findall(r'data-topic="([^"]+)"', text) == ["certification", "terms"]
    assert re.findall(r'data-criterion="([^"]+)"', text) == ["iso17100", "public_terms"]
    first, second = _criterion(page, "iso17100"), _criterion(page, "public_terms")
    assert "Is the provider certified to ISO 17100" in first
    assert "Agencies" in first and "Freelancer networks" not in first
    assert "Agencies, Freelancer networks" in second
    assert "Minimum evidence items: 1" in first
    assert "Core criterion: no" in first
    assert "certified_translation" in first and "self_delivered" in first
    assert "Required offerings: none" in second
    assert "Release label: ungated" in first
    assert 'data-offering="certified_translation"' in text
    assert "certifying the translation for official use" in text


def test_status_definitions_follow_the_scale_and_core_and_relations(tmp_path) -> None:
    def change(data: dict[str, Any]) -> None:
        criterion = data["topics"][0]["criteria"][0]
        criterion["statuses"] = dict(reversed(criterion["statuses"].items()))
        criterion.update(core=True, evidence_min=3, delivery=["resold", "brokered"])

    text = _criterion(_page(tmp_path, _pack(tmp_path, "rubric.yaml", change)), "iso17100")
    found = re.findall(r'<li data-status="([^"]+)"', text)
    assert found == ["strong", "standard", "weak", "red_flag"]
    assert "Core criterion: yes" in text
    assert "Minimum evidence items: 3" in text
    assert "resold, brokered" in text


def test_pack_without_offerings_has_no_offering_table(tmp_path) -> None:
    def change(data: dict[str, Any]) -> None:
        data.pop("offerings")
        data["topics"][0]["criteria"][0].pop("requires")

    assert "data-offering=" not in _page(tmp_path, _pack(tmp_path, "rubric.yaml", change))


def test_evaluation_without_report(tmp_path) -> None:
    text = _section(_page(tmp_path), "evaluation")
    assert "No evaluation report was supplied, so no criterion is shown as released." in text
    assert "data-release" not in text


def test_evaluation_with_report_ungated_and_undeclared(tmp_path) -> None:
    gate = _gate(iso17100=("experimental", ["n<30", "kappa=none"]), gone=("release", []))
    page = _page(tmp_path, gate=gate, basis=BASIS)
    text = _section(page, "evaluation")
    assert "Overall verdict: fail" in text
    assert BASIS in text
    assert 'data-count="release">0<' in text
    assert 'data-count="experimental">1<' in text
    assert 'data-count="ungated">1<' in text
    rows = dict(re.findall(r'<tr data-release="([^"]+)">(.*?)</tr>', text, flags=re.S))
    assert "iso17100" in rows["experimental"]
    assert "n&lt;30" in rows["experimental"] and "kappa=none" in rows["experimental"]
    assert "public_terms" in rows["ungated"]
    assert 'data-undeclared="1"' in text
    assert "gone" not in page
    assert "Release label: experimental" in _criterion(page, "iso17100")
    assert "Release label: ungated" in _criterion(page, "public_terms")


def test_released_criterion(tmp_path) -> None:
    gate = _gate("pass", iso17100=("release", []), public_terms=("release", []))
    page = _page(tmp_path, gate=gate, basis=BASIS)
    text = _section(page, "evaluation")
    assert "Overall verdict: pass" in text
    assert 'data-count="release">2<' in text
    assert 'data-undeclared="0"' in text
    assert "Release label: release" in _criterion(page, "iso17100")


def test_fixed_text_never_says_expert(tmp_path) -> None:
    gate = _gate(iso17100=("experimental", ["n<30"]))
    page = _page(tmp_path, gate=gate, basis=BASIS, export=[_row()], offerings=[_brief()])
    assert "expert" not in page.lower()


def test_sources_without_params(tmp_path) -> None:
    def change(data: dict[str, Any]) -> None:
        data["sources"][0]["params"] = {"base_url": "https://p.example/", "api_key": "SECRET-1"}

    page = _page(tmp_path, _pack(tmp_path, "sources.yaml", change))
    text = _section(page, "sources")
    rows = re.findall(r'<tr data-source="([^"]+)">(.*?)</tr>', text, flags=re.S)
    assert [r[0] for r in rows] == [
        "example_directory",
        "example_trade_register",
        "certification_register",
        "example_business_register",
        "example_tenders",
    ]
    assert "not recorded" in rows[0][1] and "web_search" in rows[0][1]
    assert "open (fictional)" in rows[1][1] and "register_csv" in rows[1][1]
    for token in ("SECRET-1", "api_key", "base_url", "p.example", "register.example"):
        assert token not in page


def test_no_source_catalogue(tmp_path) -> None:
    scope = _pack(tmp_path, "sources.yaml", lambda d: d.__setitem__("sources", []))
    assert "No source catalogue" in _section(_page(tmp_path, scope), "sources")


def test_pipeline_lists_the_architecture_stages_in_order(tmp_path) -> None:
    text = _section(_page(tmp_path), "pipeline")
    architecture = (ROOT / "ARCHITECTURE.md").read_text(encoding="utf-8")
    stages = re.findall(r"^### \d+ · (.+)$", architecture, flags=re.M)
    assert len(stages) == 12
    assert re.findall(r"<li><b>(.*?)</b>", text) == [escape(s) for s in stages]
    assert "not which stages ran" in text


def test_versions_without_files(tmp_path) -> None:
    text = _section(_page(tmp_path), "versions")
    assert "Pack version: 0.0.1" in text
    assert "Rubric version: not recorded" in text
    assert "No assessment export was supplied" in text
    assert "No offerings export was supplied" in text


def test_versions_from_export(tmp_path) -> None:
    rows = [
        _row(created_at="2026-01-03T01:00:00+02:00"),
        _row(created_at="2026-01-02T23:30:00+00:00"),
        _row(verifier_model=None, created_at="2026-01-01T00:00:00+00:00"),
    ]
    page = _page(tmp_path, export=rows)
    text = _section(page, "versions")
    found = re.findall(r'<tr data-assessments="(\d+)">(.*?)</tr>', text, flags=re.S)
    assert [n for n, _ in found] == ["1", "2"]
    assert "not recorded" in found[0][1] and "model-b" in found[1][1]
    # Instants are compared, not text: 01:00+02:00 is earlier than 23:30+00:00 the day before.
    assert "First assessment: 2026-01-01T00:00:00+00:00" in text
    assert "Last assessment: 2026-01-02T23:30:00+00:00" in text
    assert "data-other-rubric" not in text
    assert "No assessment export was supplied" not in page


def test_mixed_rubric_versions_are_flagged_against_the_pack_version(tmp_path) -> None:
    # The assess stage stores scope.version as rubric_version; rubric.yaml's own version differs.
    scope = _pack(tmp_path, "rubric.yaml", lambda d: d.__setitem__("version", "r7"))
    text = _section(_page(tmp_path, scope, export=[_row(), _row()]), "versions")
    assert "Rubric version: r7" in text
    assert "data-other-rubric" not in text
    rows = [_row(), _row(rubric_version="0.0.0"), _row(rubric_version=None)]
    text = _section(_page(tmp_path, scope, export=rows), "versions")
    assert 'data-other-rubric="2"' in text
    assert "0.0.0" in text


def test_versions_from_offerings(tmp_path) -> None:
    lines = [
        _brief(),
        _brief(),
        _brief(prompt_version=None),
        _brief(brief_id=None, model=None, prompt_version=None),
    ]
    text = _section(_page(tmp_path, offerings=lines), "versions")
    found = re.findall(r'<tr data-entities="(\d+)">(.*?)</tr>', text, flags=re.S)
    assert [n for n, _ in found] == ["1", "2"]
    assert "not recorded" in found[0][1] and "p1" in found[1][1]
    assert 'data-without-brief="1"' in text


def test_empty_inputs(tmp_path) -> None:
    page = _page(tmp_path, export=[], offerings=[])
    text = _section(page, "versions")
    assert "First assessment: not recorded" in text
    assert 'data-without-brief="0"' in text
    assert "data-silent" not in page


def test_limitations_without_inputs(tmp_path) -> None:
    text = _section(_page(tmp_path), "limitations")
    assert "prompt versions are not stored" in text
    assert "not evidence of absence" in text
    assert "Region (near_exhaustive)" in text and "Global (notable)" in text
    assert "Home market" not in text
    assert 'data-experimental="0" data-ungated="2"' in text
    for name in ("evaluation report", "assessment export", "offerings export"):
        assert f"No {name} was supplied" in text
    assert "data-silent" not in text


def test_limitations_with_inputs(tmp_path) -> None:
    rows = [_row(status="silent"), _row(status="silent"), _row(), _row(status="na")]
    gate = _gate(iso17100=("experimental", ["n<30"]))
    page = _page(tmp_path, export=rows, offerings=[_brief()], gate=gate, basis=BASIS)
    text = _section(page, "limitations")
    assert 'data-experimental="1" data-ungated="1"' in text
    assert 'data-silent="2"' in text
    assert "2 of 4" in text and "50.0%" in text
    assert "was supplied" not in text


def test_exhaustive_layers_only_add_no_layer_limitation(tmp_path) -> None:
    def change(data: dict[str, Any]) -> None:
        data["layers"] = data["layers"][:1]

    page = _page(tmp_path, _pack(tmp_path, "scope.yaml", change))
    assert "data-layers" not in _section(page, "limitations")


def test_hostile_text_is_escaped(tmp_path) -> None:
    def scope_change(data: dict[str, Any]) -> None:
        for key in ("title", "purpose", "perspective", "version"):
            data[key] = HOSTILE
        data["segments"][0].update(label=HOSTILE, definition=HOSTILE)
        data["layers"][1].update(label=HOSTILE, countries=[HOSTILE])

    def rubric_change(data: dict[str, Any]) -> None:
        data["version"] = HOSTILE
        data["offerings"][0].update(label=HOSTILE, definition=HOSTILE)
        data["status_scale"][0].update(label=HOSTILE, color=HOSTILE)
        data["topics"][0]["label"] = HOSTILE
        criterion = data["topics"][0]["criteria"][0]
        criterion.update(id=HOSTILE, question=HOSTILE)
        criterion["statuses"]["strong"] = HOSTILE

    def sources_change(data: dict[str, Any]) -> None:
        keys = ("id", "adapter", "access", "licence")
        data["sources"][0].update(dict.fromkeys(keys, HOSTILE), countries=[HOSTILE])

    _pack(tmp_path, "scope.yaml", scope_change)
    _pack(tmp_path, "rubric.yaml", rubric_change)
    _pack(tmp_path, "attributes.yaml", lambda d: d.pop("implied_practices"))  # renamed criterion
    scope = _pack(tmp_path, "sources.yaml", sources_change)
    keys = ("rubric_version", "extractor_model", "verifier_model", "decided_by")
    page = _page(
        tmp_path,
        scope,
        export=[_row(**dict.fromkeys(keys, HOSTILE))],
        offerings=[_brief(model=HOSTILE, prompt_version=HOSTILE)],
        gate=_gate(**{HOSTILE: ("experimental", [HOSTILE])}),
        basis=HOSTILE,
    )
    assert "<script" not in page
    for name in ("scope", "statuses", "rubric", "evaluation", "sources", "versions"):
        assert escape(HOSTILE, quote=True) in _section(page, name)


def test_output_is_deterministic(tmp_path) -> None:
    rows = [_row(), _row(extractor_model=None), _row(decided_by="human")]
    briefs = [_brief(), _brief(model="z")]
    gate = _gate(iso17100=("experimental", ["n<30"]))
    first = _page(tmp_path, export=rows, offerings=briefs, gate=gate, basis=BASIS)
    second = _page(tmp_path, export=rows[::-1], offerings=briefs[::-1], gate=gate, basis=BASIS)
    assert first == second


def _assert_failed(tmp_path: Path, result, code: int) -> None:
    assert result.exit_code == code, result.output
    assert result.stderr.startswith("error: ")
    assert len(result.stderr.splitlines()) == 1
    assert (tmp_path / "m.html").read_text(encoding="utf-8") == "old"
    assert not (tmp_path / "m.html.tmp").exists()


@pytest.fixture
def old(tmp_path: Path) -> None:
    (tmp_path / "m.html").write_text("old", encoding="utf-8")


@pytest.mark.usefixtures("old")
@pytest.mark.parametrize(
    "kw",
    [
        {"gate": _gate()},
        {"gate": _gate(), "basis": " \t"},
        {"basis": BASIS},
        {"gate": "{", "basis": BASIS},
        {"gate": {"version": 2}, "basis": BASIS},
        {"gate": _gate("maybe"), "basis": BASIS},
        {"gate": _gate(iso17100=("perfect", [])), "basis": BASIS},
    ],
)
def test_gate_errors_exit_2(tmp_path, kw) -> None:
    _assert_failed(tmp_path, _run(tmp_path, **kw), 2)


@pytest.mark.usefixtures("old")
def test_missing_scope_and_bad_pack_exit_2(tmp_path) -> None:
    bad = tmp_path / "bad"
    bad.mkdir()
    for scope in (bad, tmp_path / "none"):
        _assert_failed(tmp_path, _run(tmp_path, scope), 2)


@pytest.mark.usefixtures("old")
@pytest.mark.parametrize("option", ["--export", "--offerings", "--gate-report"])
def test_missing_input_exits_2(tmp_path, option) -> None:
    args = ["method", "--scope", str(EXAMPLE_SCOPE), "--out", str(tmp_path / "m.html")]
    args += [option, str(tmp_path / "none")]
    if option == "--gate-report":
        args += ["--gate-basis", BASIS]
    _assert_failed(tmp_path, CliRunner().invoke(cli.app, args), 2)


def _without(line: dict[str, object], key: str) -> str:
    return json.dumps({k: v for k, v in line.items() if k != key})


@pytest.mark.usefixtures("old")
@pytest.mark.parametrize(
    "text",
    [
        "{",
        "[1]",
        *(
            _without(_row(), key)
            for key in (
                "rubric_version",
                "extractor_model",
                "verifier_model",
                "decided_by",
                "status",
                "created_at",
            )
        ),
        json.dumps(_row(extractor_model=["x"])),
        json.dumps(_row(status=None)),
        json.dumps(_row(created_at="yesterday")),
    ],
)
def test_malformed_export_line_exits_1(tmp_path, text) -> None:
    _assert_failed(tmp_path, _run(tmp_path, export=f"{json.dumps(_row())}\n{text}\n"), 1)


@pytest.mark.usefixtures("old")
@pytest.mark.parametrize(
    "text",
    [
        "{",
        "[1]",
        *(_without(_brief(), key) for key in ("brief_id", "model", "prompt_version")),
        json.dumps(_brief(model={"a": 1})),
    ],
)
def test_malformed_offerings_line_exits_1(tmp_path, text) -> None:
    _assert_failed(tmp_path, _run(tmp_path, offerings=f"{json.dumps(_brief())}\n{text}\n"), 1)


def test_unwritable_output_exits_2(tmp_path) -> None:
    out = tmp_path / "missing" / "m.html"
    args = ["method", "--scope", str(EXAMPLE_SCOPE), "--out", str(out)]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 2
    assert result.stderr.startswith("error: cannot write")
    assert not out.exists()


def test_method_reads_no_settings_or_database(tmp_path, monkeypatch) -> None:
    def forbidden(*args, **kwargs):
        raise AssertionError("method must stay offline")

    monkeypatch.setattr(cli, "load_settings", forbidden)
    monkeypatch.setattr(cli, "_open_engine", forbidden)
    _page(tmp_path, export=[_row()], offerings=[_brief()])


def test_gate_reader_shares_labels_with_load_gate_report(tmp_path) -> None:
    from core.eval_thresholds import load_gate_report, load_gate_verdict

    path = tmp_path / "gate.json"
    gate = _gate(a=("experimental", ["n<30"]), b=("release", []))
    path.write_text(json.dumps(gate), encoding="utf-8")
    verdict = load_gate_verdict(path)
    assert verdict.overall == "fail"
    assert verdict.labels == load_gate_report(path) == {"a": "experimental", "b": "release"}
    assert verdict.reasons == {"a": ("n<30",), "b": ()}
