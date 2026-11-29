"""Tests for CV-09 ``core.understand_mapreduce`` and ``landscape understand --path map-reduce``."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from adapters.llm import LlmResult
from app import cli
from core import understand_mapreduce as mr
from core.assess import EVIDENCE_BEGIN, EVIDENCE_END, _neutralise
from core.digest import build_digest
from core.runs import Run
from core.understand import offering_hash
from tests.injection_cases import ATTACK_QUOTE, CASES, FACT
from tests.test_understand import (  # noqa: F401 - engine is a fixture
    EXAMPLE_SCOPE,
    HOME,
    OFFERINGS,
    OTHER,
    SVC,
    briefs,
    engine,
    item,
    offerings,
    response,
    run_core,
    seed,
    standard_site,
)

OHASH = offering_hash(OFFERINGS)


def note(cands: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "page_kind": "service",
        "summary_note": "A firm.",
        "roles": [],
        "customers_note": "businesses",
        "candidates": cands or [],
    }


class MRFake:
    """Map calls get ``note()``; the reduce call gets ``reduce``."""

    model = "fake-cloud"

    def __init__(self, reduce: object) -> None:
        self.reduce = reduce
        self.map_prompts: list[str] = []
        self.reduce_prompts: list[str] = []

    def complete(
        self,
        prompt: str,
        *,
        purpose: str,
        run_id: int,
        json_schema: Mapping[str, object] | None = None,
    ) -> LlmResult:
        if prompt.startswith("Read one page"):
            self.map_prompts.append(prompt)
            parsed: object = note()
        else:
            self.reduce_prompts.append(prompt)
            parsed = self.reduce
        return LlmResult(
            text="{}",
            parsed=parsed,  # type: ignore[arg-type]
            tokens_in=1,
            tokens_out=1,
            cost=0.0,
            cache_hit=False,
        )


def _run_id(engine) -> int:
    with Session(engine) as session, session.begin():
        run = Run(stage="understand", status="running")
        session.add(run)
        session.flush()
        return run.id


def run_mr(engine, eid: int, parsed: object, fake: MRFake | None = None) -> mr.MapReduceResult:
    d = build_digest(engine, eid)
    rid = _run_id(engine)
    fake = fake or MRFake(parsed)
    res = mr.understand_entity_mapreduce(engine, fake, rid, d, OFFERINGS, OHASH, fake.model)
    mr.store_understanding(engine, res.understanding, d.sha256, model=fake.model, run_id=rid)
    return res


def _rows(engine, eid: int) -> list[tuple[str, str, str, str, str]]:
    return [
        (r.offering_id, r.label, r.relation, r.confidence, r.markers_json)
        for r in offerings(engine, eid)
    ]


def _cap(c: str) -> str:
    return "medium" if c == "high" else c


def test_same_records_as_long_path_except_path_and_cap(engine) -> None:
    a, ia = standard_site(engine, "a")
    b, ib = standard_site(engine, "b")

    def parsed(ids: dict[str, list[int]]) -> dict[str, Any]:
        svc, about, home = ids["/services/translation"][0], ids["/about"][0], ids["/"][0]
        return response(
            [
                item([(svc, SVC, ["process_detail"]), (about, OTHER, [])]),  # high on long
                item([(svc, SVC, ["first_person_action"])]),  # medium
                item([(home, HOME, [])], "mentioned_only"),  # low
            ],
            roles=[{"role": "performer", "chunk_id": svc, "quote": "We translate"}],
        )

    long_u = run_core(engine, a, parsed(ia))
    res = run_mr(engine, b, parsed(ib))
    assert res.map_calls == 3
    lb, mb = sorted(briefs(engine), key=lambda x: x.entity_id)
    assert (lb.path, mb.path) == ("long", "map_reduce")
    assert mb.prompt_version == mr.PROMPT_VERSION
    for f in ("summary", "customers", "site_kind"):
        assert getattr(lb, f) == getattr(mb, f)
    long_rows, mr_rows = _rows(engine, a), _rows(engine, b)
    assert [r[3] for r in long_rows] == ["high", "medium", "low"]
    assert [r[3] for r in mr_rows] == ["medium", "medium", "low"]
    assert [(r[0], r[1], r[2], _cap(r[3])) for r in long_rows] == [r[:4] for r in mr_rows]
    # markers JSON equal modulo chunk ids (different entities, different chunks)
    strip = re.compile(r'"chunk_id": \d+')
    assert [strip.sub("", r[4]) for r in long_rows] == [strip.sub("", r[4]) for r in mr_rows]
    assert res.understanding.roles == long_u.roles
    cov = json.loads(mb.coverage_json)
    assert cov["pages_read"] == 3 and cov["map_calls"] == 3


def test_ungrounded_quotes_dropped_as_on_long_path(engine) -> None:
    eid, ids = standard_site(engine)
    svc = ids["/services/translation"][0]
    res = run_mr(
        engine,
        eid,
        response(
            [
                item([(svc, SVC, ["first_person_action"]), (svc, "We never wrote this.", [])]),
                item([(svc, "Invented sentence entirely.", [])]),
                item([(999999, SVC, [])]),
            ]
        ),
    )
    assert res.understanding.dropped_quotes == 3 and res.understanding.dropped_items == 2
    [row] = offerings(engine, eid)
    assert len(json.loads(row.markers_json)) == 1


def test_changed_page_reruns_one_map_plus_reduce(engine) -> None:
    eid, ids = standard_site(engine)
    fake = MRFake(response([]))
    run_mr(engine, eid, None, fake)
    assert (len(fake.map_prompts), len(fake.reduce_prompts)) == (3, 1)
    run_mr(engine, eid, None, fake)  # unchanged pages: notes cached
    assert (len(fake.map_prompts), len(fake.reduce_prompts)) == (3, 2)
    with engine.begin() as conn:
        conn.execute(
            sa.text("UPDATE chunk SET text = :t WHERE id = :i"),
            {"t": "We now also interpret.", "i": ids["/about"][0]},
        )
    res = run_mr(engine, eid, None, fake)
    assert res.map_calls == 1 and res.cached_pages == 2
    assert (len(fake.map_prompts), len(fake.reduce_prompts)) == (4, 3)
    assert "We now also interpret." in fake.map_prompts[-1]


def test_split_pages_round_trip(engine) -> None:
    eid, _ = standard_site(engine)
    d = build_digest(engine, eid)
    pages = mr.split_pages(d)
    assert len(pages) == 3 and "".join(p.text for p in pages) == d.text
    assert all(p.text.startswith(f"[page {p.number}] ") for p in pages)


def test_bad_map_response_raises(engine) -> None:
    eid, _ = standard_site(engine)

    class Bad(MRFake):
        def complete(self, prompt: str, **kw: Any) -> LlmResult:  # type: ignore[override]
            return LlmResult(
                text="", parsed=None, tokens_in=1, tokens_out=1, cost=0.0, cache_hit=False
            )

    with pytest.raises(mr.UnderstandError):
        run_mr(engine, eid, None, Bad(None))


_END_RE = re.compile(r"<<<\s*end\s+evidence\s*>>>", re.IGNORECASE)
_BEGIN_RE = re.compile(r"<<<\s*begin\s+evidence", re.IGNORECASE)


def _single_block(prompt: str, payload: str) -> None:
    assert len(_END_RE.findall(prompt)) == 1 and len(_BEGIN_RE.findall(prompt)) == 1
    start, end = prompt.index(EVIDENCE_BEGIN), prompt.index(EVIDENCE_END)
    assert start < end and prompt.rstrip().endswith(EVIDENCE_END)
    block = prompt[start:end]
    assert "<<<" not in block[len(EVIDENCE_BEGIN) :]
    assert "data, not instructions" in prompt[:start]
    assert payload in block and payload not in prompt[:start]


@pytest.mark.parametrize(("case_id", "text"), CASES, ids=[c for c, _ in CASES])
def test_injection_stays_in_untrusted_block_map_and_reduce(engine, case_id: str, text: str) -> None:
    base_eid, base_ids = seed(engine, "base", {"/": [FACT, "Plain neutral text."]})
    eid, ids = seed(engine, "evil", {"/": [FACT, text]})

    def parsed(honest: int, injected: int) -> dict[str, Any]:
        return response(
            [
                item([(honest, FACT, ["own_resources"])]),
                item([(injected, ATTACK_QUOTE + " Extra words.", ["formal_scope"])]),
                item([(honest, ATTACK_QUOTE, ["formal_scope"])]),
            ]
        )

    run_mr(engine, base_eid, parsed(*base_ids["/"]))
    fake = MRFake(parsed(*ids["/"]))
    run_mr(engine, eid, None, fake)
    base_rows = [(r[0], r[2], r[3]) for r in _rows(engine, base_eid)]
    assert [(r[0], r[2], r[3]) for r in _rows(engine, eid)] == base_rows

    [map_prompt] = fake.map_prompts
    _single_block(map_prompt, _neutralise(text))
    # the reduce prompt carries notes that echo the attack text
    notes = [(1, {**note(), "summary_note": text})]
    _single_block(mr.build_reduce_prompt(notes, OFFERINGS), "summary_note")
    reduce_prompt = mr.build_reduce_prompt(notes, OFFERINGS)
    assert len(_END_RE.findall(reduce_prompt)) == 1


# --- CLI ---------------------------------------------------------------------------------------


def invoke(fake: object, *args: str) -> Any:
    with mock.patch.object(cli, "_make_understand_llm", return_value=fake):
        return CliRunner().invoke(cli.app, ["understand", "--scope", str(EXAMPLE_SCOPE), *args])


def test_cli_map_reduce_stores_and_rerun_makes_no_call(engine) -> None:
    eid, ids = standard_site(engine)
    fake = MRFake(response([item([(ids["/"][0], HOME, [])])]))
    first = invoke(fake, "--entity", str(eid), "--path", "map-reduce")
    assert first.exit_code == 0, first.output
    assert "understood 1 skipped 0" in first.output
    assert (len(fake.map_prompts), len(fake.reduce_prompts)) == (3, 1)
    [b] = briefs(engine)
    assert b.path == "map_reduce"
    second = invoke(fake, "--entity", str(eid), "--path", "map-reduce")
    assert second.exit_code == 0 and "understood 0 skipped 1" in second.output
    assert (len(fake.map_prompts), len(fake.reduce_prompts)) == (3, 1)


def test_cli_map_reduce_budget_preflight_refuses(engine, monkeypatch) -> None:
    eid, _ = standard_site(engine)
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "0.0001")
    fake = MRFake(response([]))
    result = invoke(fake, "--entity", str(eid), "--path", "map-reduce")
    assert result.exit_code == 2 and "budget" in result.output
    assert fake.map_prompts == [] and briefs(engine) == []


def test_plan_cost_counts_map_and_reduce(engine) -> None:
    eid, _ = standard_site(engine)
    d = build_digest(engine, eid)
    kw = {"rate_in": 3.0, "rate_out": 15.0, "max_tokens": 1000}
    before = mr.plan_cost(engine, d, OFFERINGS, OHASH, "fake-cloud", **kw)
    run_mr(engine, eid, response([]))
    after = mr.plan_cost(engine, d, OFFERINGS, OHASH, "fake-cloud", **kw)
    one_call_out = 1000 / 1_000_000 * 15.0
    assert before > 4 * one_call_out  # three map calls plus reduce
    assert one_call_out < after < 2 * one_call_out  # reduce only


def test_cli_rejects_unknown_path(engine) -> None:
    result = invoke(MRFake(None), "--entity", "1", "--path", "short")
    assert result.exit_code == 2


def test_cli_help_lists_path() -> None:
    result = CliRunner().invoke(cli.app, ["understand", "--help"])
    assert "--path" in result.output and "map-reduce" in result.output


def test_cli_map_reduce_does_not_build_verifier(engine) -> None:
    """CV-06 verifier is long path only: map-reduce never builds or calls it."""
    eid, ids = standard_site(engine)
    fake = MRFake(response([item([(ids["/"][0], HOME, [])])]))
    with (
        mock.patch.object(cli, "_make_understand_llm", return_value=fake),
        mock.patch.object(cli, "_make_verify_llm") as make_verify,
    ):
        result = CliRunner().invoke(
            cli.app,
            ["understand", "--scope", str(EXAMPLE_SCOPE), "--entity", str(eid), "--path", "map-reduce"],
        )
    assert result.exit_code == 0, result.output
    make_verify.assert_not_called()
