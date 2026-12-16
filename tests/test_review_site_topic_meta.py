"""REVIEWSITE-754: verified topic-map metadata in review_site HTML and JS drawer."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from core import capability_map as cm
from core import review_site as rs
from core import topic_map as tm

PROVIDERS = [
    cm.Provider(1, "Alpha Studio", "1-alpha"),
    cm.Provider(2, "Beta Works", "2-beta"),
    cm.Provider(3, "Gamma Services", "3-gamma"),
]

_DOM_STUB = """
const fs=require('fs'),[,,js,data,keys]=process.argv,on={},made=[];
const node=()=>({style:{},dataset:{},classList:{add(){},remove(){},toggle(){}},setAttribute(){}});
global.window=global;global.innerWidth=1000;global.location={search:''};
global.localStorage={getItem(){return null;},setItem(){}};
global.document={documentElement:node(),body:{appendChild(){},classList:node().classList},
 createElement(){const n=node();made.push(n);return n;},
 getElementById(){return {textContent:fs.readFileSync(data,'utf8')};},
 querySelector(){return null;},querySelectorAll(){return [];},
 addEventListener(t,f){(on[t]=on[t]||[]).push(f);}};
new Function(fs.readFileSync(js,'utf8'))();
const out={};
for(const k of JSON.parse(keys)){
 window.rsOpen(k);const cell={getAttribute(){return k;}};
 on.mouseover.forEach(f=>f({target:{closest(){return cell;}}}));
 out[k]={tip:made[0].innerHTML,drawer:made[1].innerHTML};}
console.log(JSON.stringify(out));
"""


def _verified_topic_columns() -> list[cm.Column]:
    topics = [
        tm.TopicSpec(
            id="crit_a",
            label="Topic Alpha",
            category="topics",
            category_label="Verified topics",
            question="Does the provider support Alpha?",
            rule="must name Alpha",
        ),
    ]
    rows: list[dict[str, object]] = [
        {
            "entity_id": 1,
            "criterion_id": "crit_a",
            "status": "yes",
            "basis": "stated",
            "publish": True,
            "support": "direct",
            "support_judge": "judge-model-v2",
            "unit_reason": "entity-level claim",
            "origin": {
                "model": "extractor-m1",
                "run_id": 404,
                "rubric_version": "r-2026.1",
                "assessed_at": "2026-12-10T14:35:00Z",
                "prompt_version": "p-3",
            },
            "evidence": [
                {
                    "quote": "We provide Alpha workflows.",
                    "url": "https://alpha.example/services",
                    "fetched_at": "2026-12-09",
                }
            ],
        },
        {
            "entity_id": 2,
            "criterion_id": "crit_a",
            "status": "yes",
            "basis": "inferred",
            "publish": True,
            "origin": {
                "model": "extractor-m2",
            },
            "evidence": [
                {
                    "quote": "Partial metadata case.",
                    "url": "https://beta.example/info",
                }
            ],
        },
    ]
    cols, _ = tm.rubric_topic_columns(topics, rows)
    return cols


def test_capabilities_section_renders_verified_topic_meta_full_and_partial() -> None:
    cols = _verified_topic_columns()

    html_full = rs.capabilities_section(cols, 1)
    assert "model: extractor-m1" in html_full
    assert "rubric_version: r-2026.1" in html_full
    assert "support_judge: judge-model-v2" in html_full
    assert "run_id: 404" in html_full
    assert "assessed: 2026-12-10" in html_full
    assert "support: direct" in html_full
    assert "unit_reason: entity-level claim" in html_full

    html_partial = rs.capabilities_section(cols, 2)
    assert "model: extractor-m2" in html_partial
    assert "rubric_version:" not in html_partial
    assert "support_judge:" not in html_partial
    assert "run_id:" not in html_partial
    assert "assessed:" not in html_partial
    assert "unit_reason:" not in html_partial


def test_capabilities_section_explicit_top_level_keys_win_over_origin_and_support_judge() -> None:
    col = cm.Column(
        "topics",
        "topics:override",
        "Override Topic",
        {
            1: cm.Cell(
                "yes",
                detail={
                    "basis": "stated",
                    "model": "top-model",
                    "version": "top-v9",
                    "judge_model": "top-judge",
                    "support_judge": "fallback-judge",
                    "run_id": 999,
                    "check_date": "2026-11-11",
                    "origin": {
                        "model": "origin-model",
                        "rubric_version": "origin-v1",
                        "run_id": 111,
                        "assessed_at": "2026-12-12T00:00:00Z",
                    },
                },
            ),
        },
        family="Topics",
    )
    out = rs.capabilities_section([col], 1)
    assert "model: top-model" in out
    assert "origin-model" not in out
    assert "rubric_version: top-v9" in out
    assert "origin-v1" not in out
    assert "judge_model: top-judge" in out
    assert "support_judge:" not in out
    assert "fallback-judge" not in out
    assert "run_id: 999" in out
    assert "run_id: 111" not in out
    assert "check_date: 2026-11-11" in out
    assert "assessed:" not in out


def test_capabilities_section_legacy_cells_unchanged_and_non_mapping_origin_safe() -> None:
    facts = cm.fact_columns(
        [
            {
                "entity_id": 1,
                "run_id": 77,
                "extractor_model": "m-legacy",
                "rubric_version": "0.1",
                "facts": {
                    "staff": {
                        "value": "12",
                        "basis": "stated",
                        "evidence": [
                            {
                                "quote": "Twelve staff.",
                                "url": "https://alpha.example/about",
                            }
                        ],
                    }
                },
            }
        ],
        {},
    )
    out_legacy = rs.capabilities_section(facts, 1)
    assert (
        '<div class="src">rule: stored attribute fact · basis: stated · model: m-legacy · run_id: 77</div>'
        in out_legacy
    )
    assert "rubric_version:" not in out_legacy
    assert "support_judge:" not in out_legacy
    assert "assessed:" not in out_legacy
    assert "unit_reason:" not in out_legacy

    bad_origin_col = cm.Column(
        "topics",
        "topics:bad",
        "Bad Origin",
        {
            1: cm.Cell("yes", detail={"basis": "stated", "origin": ["not-a-dict"]}),
            2: cm.Cell("yes", detail={"basis": "stated", "origin": "not-a-dict"}),
        },
        family="Topics",
    )
    assert '<div class="src">basis: stated</div>' in rs.capabilities_section([bad_origin_col], 1)
    assert '<div class="src">basis: stated</div>' in rs.capabilities_section([bad_origin_col], 2)


def test_capabilities_section_escapes_hostile_topic_meta() -> None:
    xss = '<script>alert("x")</script>'
    col = cm.Column(
        "topics",
        "topics:xss",
        "Hostile Topic",
        {
            1: cm.Cell(
                "yes",
                detail={
                    "basis": "stated",
                    "support": f"direct {xss}",
                    "support_judge": f"judge {xss}",
                    "unit_reason": f"unit {xss}",
                    "origin": {
                        "model": f"model {xss}",
                        "rubric_version": f"ver {xss}",
                        "run_id": f"run {xss}",
                        "assessed_at": "<script>9999",
                    },
                },
            ),
        },
        family="Topics",
    )
    out = rs.capabilities_section([col], 1)
    assert "<script>" not in out
    assert rs._e(f"model: model {xss}") in out
    assert rs._e(f"rubric_version: ver {xss}") in out
    assert rs._e(f"support_judge: judge {xss}") in out
    assert rs._e(f"run_id: run {xss}") in out
    assert rs._e("assessed: <script>99") in out
    assert rs._e(f"support: direct {xss}") in out
    assert rs._e(f"unit_reason: unit {xss}") in out


def _run_drawer_js(
    tmp_path: Path, js_name: str, js_src: str, data: dict[str, object], keys: list[str]
) -> dict[str, dict[str, str]]:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    js_file = tmp_path / js_name
    stub_file = tmp_path / "stub.js"
    data_file = tmp_path / "data.json"
    js_file.write_text(js_src, encoding="utf-8")
    stub_file.write_text(_DOM_STUB, encoding="utf-8")
    data_file.write_text(json.dumps(data), encoding="utf-8")

    check = subprocess.run([node, "--check", str(js_file)], capture_output=True, text=True)
    assert check.returncode == 0, f"{js_name} syntax error: {check.stderr}"

    run = subprocess.run(
        [node, str(stub_file), str(js_file), str(data_file), json.dumps(keys)],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, f"{js_name} runtime error: {run.stderr}"
    return json.loads(run.stdout)


@pytest.mark.parametrize(("js_name", "js_src"), [("rs.js", rs.JS), ("rs_op.js", rs.OPERATOR_JS)])
def test_drawer_renders_verified_topic_meta_legacy_and_escapes_xss(
    tmp_path: Path, js_name: str, js_src: str
) -> None:
    xss = '<script>alert("xss")</script>'
    verified_cols = _verified_topic_columns()
    extra_col = cm.Column(
        "topics",
        "topics:extra",
        "Extra Cases",
        {
            1: cm.Cell(
                "yes",
                detail={
                    "basis": "stated",
                    "model": "legacy-m",
                    "version": "legacy-v",
                    "judge_model": "legacy-j",
                    "verdict": "accept",
                    "judge_reason": "exact quote",
                    "run_id": 55,
                    "check_date": "2026-10-01",
                    "support_judge": "ignored-judge",
                    "origin": {
                        "model": "ignored-m",
                        "rubric_version": "ignored-v",
                        "run_id": 99,
                        "assessed_at": "2026-12-31T00:00:00Z",
                    },
                },
            ),
            2: cm.Cell(
                "yes",
                detail={
                    "basis": "stated",
                    "origin": ["not-an-object"],
                },
            ),
            3: cm.Cell(
                "yes",
                detail={
                    "basis": "stated",
                    "support": f"sup {xss}",
                    "support_judge": f"sj {xss}",
                    "unit_reason": f"ur {xss}",
                    "origin": {
                        "model": f"om {xss}",
                        "rubric_version": f"ov {xss}",
                        "run_id": f"or {xss}",
                        "assessed_at": "<img src=x>2026",
                    },
                },
            ),
        },
        family="Topics",
    )
    cols = [*verified_cols, extra_col]
    data = rs.site_data(cols, PROVIDERS)
    keys = ["1:0", "2:0", "1:1", "2:1", "3:1"]
    res = _run_drawer_js(tmp_path, js_name, js_src, data, keys)

    # Full verified topic-map cell
    d_full = res["1:0"]["drawer"]
    assert "<dt>Model</dt><dd>extractor-m1 · r-2026.1</dd>" in d_full
    assert "<dt>Judge</dt><dd>judge-model-v2</dd>" in d_full
    assert "<dt>Support</dt><dd>direct</dd>" in d_full
    assert "<dt>Run id</dt><dd>404</dd>" in d_full
    assert "<dt>Checked</dt><dd>2026-12-10</dd>" in d_full
    assert "<dt>Unit rule</dt><dd>entity-level claim</dd>" in d_full

    # Partial verified topic-map cell
    d_partial = res["2:0"]["drawer"]
    assert "<dt>Model</dt><dd>extractor-m2</dd>" in d_partial
    assert "<dt>Judge</dt>" not in d_partial
    assert "<dt>Run id</dt>" not in d_partial
    assert "<dt>Checked</dt>" not in d_partial
    assert "<dt>Unit rule</dt>" not in d_partial

    # Legacy cell: explicit fields win and judge_reason suffix is preserved
    d_legacy = res["1:1"]["drawer"]
    assert "<dt>Model</dt><dd>legacy-m · legacy-v</dd>" in d_legacy
    assert "<dt>Judge</dt><dd>legacy-j: accept<br><small>exact quote</small></dd>" in d_legacy
    assert "<dt>Run id</dt><dd>55</dd>" in d_legacy
    assert "<dt>Checked</dt><dd>2026-10-01</dd>" in d_legacy
    assert "<dt>Unit rule</dt>" not in d_legacy
    assert "ignored-" not in d_legacy

    # Non-object origin (array) handled safely
    d_bad = res["2:1"]["drawer"]
    assert "<dt>Model</dt>" not in d_bad
    assert "<dt>Run id</dt>" not in d_bad
    assert "<dt>Checked</dt>" not in d_bad

    # Hostile XSS escaped
    d_xss = res["3:1"]["drawer"]
    assert "<script>" not in d_xss
    assert "<img " not in d_xss
    assert rs._e(f"om {xss} · ov {xss}") in d_xss
    assert rs._e(f"sj {xss}") in d_xss
    assert rs._e(f"or {xss}") in d_xss
    assert rs._e("<img src=x") in d_xss
    assert rs._e(f"ur {xss}") in d_xss


def test_js_and_operator_js_match_on_non_operator_topic_cells(tmp_path: Path) -> None:
    cols = _verified_topic_columns()
    data = rs.site_data(cols, PROVIDERS)
    keys = ["1:0", "2:0"]
    out_plain = _run_drawer_js(tmp_path, "plain.js", rs.JS, data, keys)
    out_op = _run_drawer_js(tmp_path, "op.js", rs.OPERATOR_JS, data, keys)
    assert out_plain == out_op
