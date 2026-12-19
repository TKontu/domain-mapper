"""Tests for CV-09 ``core.understand_mapreduce`` and ``landscape understand --path map-reduce``."""

from __future__ import annotations

import json
import math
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
from core.config import DEFAULT_CLOUD_MAX_TOKENS
from core.cost_estimate import SAFETY_MARGIN, UNMEASURED, CostProfile
from core.digest import build_digest
from core.gold_pick import worst_case_cost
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
    seed_calls,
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
    # QUOTEPAGE-784: where the attack text stands on the page it is kept as a quote of that (injected)
    # section, as when the model cites it right; never as a quote of the honest one.
    extra = [(OFFERINGS[0].id, "self_delivered", "medium")] if ATTACK_QUOTE in text else []
    assert [(r[0], r[2], r[3]) for r in _rows(engine, eid)] == base_rows + extra
    cited = [json.loads(r[4])[0]["chunk_id"] for r in _rows(engine, eid)]
    assert cited == ids["/"][: 1 + len(extra)]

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
    first = invoke(fake, "--entity", str(eid), "--path", "map-reduce", "--no-verify")
    assert first.exit_code == 0, first.output
    assert "understood 1 skipped 0" in first.output
    assert (len(fake.map_prompts), len(fake.reduce_prompts)) == (3, 1)
    [b] = briefs(engine)
    assert b.path == "map_reduce"
    second = invoke(fake, "--entity", str(eid), "--path", "map-reduce", "--no-verify")
    assert second.exit_code == 0 and "understood 0 skipped 1" in second.output
    assert (len(fake.map_prompts), len(fake.reduce_prompts)) == (3, 1)


def test_cli_map_reduce_budget_preflight_refuses(engine, monkeypatch) -> None:
    eid, _ = standard_site(engine)
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "0.0001")
    fake = MRFake(response([]))
    result = invoke(fake, "--entity", str(eid), "--path", "map-reduce", "--no-verify")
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


def test_plan_cost_with_a_measured_profile(engine) -> None:
    """BG-03: the output figure also sizes the reduce prompt; the worst case stays the cap."""
    eid, _ = standard_site(engine)
    d = build_digest(engine, eid)
    kw = {"rate_in": 3.0, "rate_out": 15.0, "max_tokens": 1000}
    bound = mr.plan_cost(engine, d, OFFERINGS, OHASH, "fake-cloud", **kw)

    # Without a profile: the figure of before BG-03, written out.
    pages = [mr.build_map_prompt(p.text, OFFERINGS) for p in mr.split_pages(d)]
    reduce = "x" * (len(mr._reduce_head(OFFERINGS).encode()) + 64 + 3 * 1000 * 16)
    assert bound == sum(worst_case_cost(p, **kw) for p in [*pages, reduce])

    def plan(profile: CostProfile) -> float:
        return mr.plan_cost(engine, d, OFFERINGS, OHASH, "fake-cloud", profile=profile, **kw)

    assert plan(UNMEASURED) == bound
    assert plan(CostProfile(9.0, 30, 9000, 30)) == bound
    out_only = plan(CostProfile(None, 0, 100, 30))
    saved_tokens = 1000 - math.ceil(100 * SAFETY_MARGIN)
    saved = 4 * saved_tokens * 15.0 + 3 * saved_tokens * mr.NOTE_BYTES_PER_TOKEN * 3.0
    assert out_only == pytest.approx(bound - saved / 1e6)
    assert plan(CostProfile(0.3, 30, 100, 30)) < out_only


def test_cli_map_reduce_uses_the_measured_profile(engine, monkeypatch) -> None:
    eid, _ = standard_site(engine)
    d = build_digest(engine, eid)
    kw = {"rate_in": 3.0, "rate_out": 15.0, "max_tokens": DEFAULT_CLOUD_MAX_TOKENS}
    bound = mr.plan_cost(engine, d, OFFERINGS, OHASH, "fake-cloud", **kw)
    monkeypatch.setenv("DM_LLM_BUDGET_USD", f"{bound / 2:.8f}")
    args = ("--entity", str(eid), "--path", "map-reduce", "--no-verify")
    refused = invoke(MRFake(response([])), *args)
    assert refused.exit_code == 2 and "worst case" in refused.output
    seed_calls(engine, 30, model="fake-cloud")
    ok = invoke(MRFake(response([])), *args)
    assert ok.exit_code == 0, ok.output
    assert "extractor input measured (30 rows), output measured (30 rows)" in ok.output


def test_cli_rejects_unknown_path(engine) -> None:
    result = invoke(MRFake(None), "--entity", "1", "--path", "short")
    assert result.exit_code == 2


def test_cli_help_lists_path() -> None:
    result = CliRunner().invoke(cli.app, ["understand", "--help"])
    assert "--path" in result.output and "map-reduce" in result.output


class MRVerifier(MRFake):
    """Verifier fake: every quote id in the prompt gets ``verdict``."""

    model = "fake-verifier"

    def __init__(self, verdict: str = "mention") -> None:
        super().__init__(None)
        self.verdict = verdict
        self.prompts: list[str] = []

    def complete(self, prompt: str, **kw: Any) -> LlmResult:  # type: ignore[override]
        self.prompts.append(prompt)
        ids = [line.split()[1] for line in prompt.splitlines() if line.startswith("  - i")]
        self.reduce = {
            "quotes": [
                {"quote_id": q, "verdict": self.verdict, "markers": [], "reason": "r"} for q in ids
            ]
        }
        return MRFake.complete(self, "reduce", **kw)


def invoke_v(fake: object, verifier: object, *args: str) -> Any:
    with (
        mock.patch.object(cli, "_make_understand_llm", return_value=fake),
        mock.patch.object(cli, "_make_verify_llm", return_value=verifier) as seam,
    ):
        result = CliRunner().invoke(
            cli.app, ["understand", "--scope", str(EXAMPLE_SCOPE), "--path", "map-reduce", *args]
        )
    return result, seam


def _stage_hashes(engine) -> set[str]:
    from core.runs import WorkUnit
    from core.understand import STAGE

    with Session(engine) as session:
        return set(session.scalars(sa.select(WorkUnit.input_hash).where(WorkUnit.stage == STAGE)))


def test_cli_map_reduce_verifies_and_lowers_relation(engine) -> None:
    eid, ids = standard_site(engine)
    fake = MRFake(response([item([(ids["/"][0], HOME, [])])]))
    v = MRVerifier("mention")
    result, seam = invoke_v(fake, v, "--entity", str(eid))
    assert result.exit_code == 0, result.output
    assert seam.call_args.kwargs == {"cloud": False, "spend": mock.ANY}
    assert len(v.prompts) == 1
    (row,) = offerings(engine, eid)
    assert row.relation == "mentioned_only" and row.confidence == "low"
    assert [s["verdict"] for s in json.loads(row.verifier_json)] == ["mention"]
    again, _ = invoke_v(fake, v, "--entity", str(eid))
    assert again.exit_code == 0 and "skipped 1" in again.output and len(v.prompts) == 1


def test_cli_map_reduce_cloud_verifier_flag(engine) -> None:
    eid, ids = standard_site(engine)
    fake = MRFake(response([item([(ids["/"][0], HOME, [])])]))
    result, seam = invoke_v(fake, MRVerifier("self"), "--entity", str(eid), "--cloud-verifier")
    assert result.exit_code == 0, result.output
    assert seam.call_args.kwargs == {"cloud": True, "spend": mock.ANY}


def test_cli_map_reduce_no_inventory_no_verifier_call(engine) -> None:
    eid, _ = standard_site(engine)
    v = MRVerifier()
    result, _ = invoke_v(MRFake(response([])), v, "--entity", str(eid))
    assert result.exit_code == 0, result.output
    assert v.prompts == []


def test_cli_map_reduce_no_verify_keeps_hash_and_builds_nothing(engine) -> None:
    eid, ids = standard_site(engine)
    fake = MRFake(response([item([(ids["/"][0], HOME, [])])]))
    result, seam = invoke_v(fake, MRVerifier(), "--entity", str(eid), "--no-verify")
    assert result.exit_code == 0, result.output
    seam.assert_not_called()
    d = build_digest(engine, eid)
    # the pre-CV-06 key: positional args only, unchanged from main
    assert _stage_hashes(engine) == {mr.cache_hash(eid, d.content_sha256, OHASH, "fake-cloud")}
    assert offerings(engine, eid)[0].verifier_json == "[]"


def test_cache_hash_verifier_model_rekeys() -> None:
    base = mr.cache_hash(1, "s", OHASH, "m")
    assert mr.cache_hash(1, "s", OHASH, "m", verifier_model=None) == base
    a = mr.cache_hash(1, "s", OHASH, "m", verifier_model="v1")
    b = mr.cache_hash(1, "s", OHASH, "m", verifier_model="v2")
    assert len({base, a, b}) == 3


def test_cli_map_reduce_verify_hash_differs(engine) -> None:
    eid, ids = standard_site(engine)
    fake = MRFake(response([item([(ids["/"][0], HOME, [])])]))
    invoke_v(fake, MRVerifier("self"), "--entity", str(eid))
    d = build_digest(engine, eid)
    assert _stage_hashes(engine) == {
        mr.cache_hash(eid, d.content_sha256, OHASH, "fake-cloud", verifier_model="fake-verifier")
    }


def test_cli_map_reduce_preflight_counts_verifier(engine, monkeypatch) -> None:
    from core import inventory_verify as iv
    from core.config import DEFAULT_CLOUD_MAX_TOKENS

    eid, ids = standard_site(engine)
    d = build_digest(engine, eid)
    kw = {"rate_in": 3.0, "rate_out": 15.0, "max_tokens": DEFAULT_CLOUD_MAX_TOKENS}
    plan = mr.plan_cost(engine, d, OFFERINGS, OHASH, "fake-cloud", **kw)
    verifier = worst_case_cost(iv.preflight_prompt(d.text, OFFERINGS), **kw)
    monkeypatch.setenv("DM_LOCAL_COST_PER_MTOK_IN", "3")  # r515: the local verifier's rates
    monkeypatch.setenv("DM_LOCAL_COST_PER_MTOK_OUT", "15")
    monkeypatch.setenv("DM_LLM_BUDGET_USD", f"{plan + verifier / 2:.8f}")
    fake = MRFake(response([item([(ids["/"][0], HOME, [])])]))
    v = MRVerifier()
    refused, _ = invoke_v(fake, v, "--entity", str(eid))
    assert refused.exit_code == 2 and "budget" in refused.output
    assert fake.map_prompts == [] and v.prompts == []
    ok, _ = invoke_v(fake, v, "--entity", str(eid), "--no-verify")
    assert ok.exit_code == 0, ok.output


def test_cli_map_reduce_verify_error_fails_entity(engine) -> None:
    eid, ids = standard_site(engine)
    fake = MRFake(response([item([(ids["/"][0], HOME, [])])]))

    class BadV(MRVerifier):
        def complete(self, prompt: str, **kw: Any) -> LlmResult:  # type: ignore[override]
            self.prompts.append(prompt)
            self.reduce = "not an object"
            return MRFake.complete(self, "reduce", **kw)

    result, _ = invoke_v(fake, BadV(), "--entity", str(eid))
    assert "failed 1" in result.output, result.output
    assert briefs(engine) == []


# --- CV-09-KV: map notes validated before caching; invalid cached notes re-mapped ---


class BadNote(MRFake):
    """Every map call returns ``bad``."""

    def __init__(self, bad: object) -> None:
        super().__init__(response([]))
        self.bad = bad

    def complete(self, prompt: str, **kw: Any) -> LlmResult:  # type: ignore[override]
        if prompt.startswith("Read one page"):
            return LlmResult(
                text="{}", parsed=self.bad, tokens_in=1, tokens_out=1, cost=0.0, cache_hit=False
            )
        return super().complete(prompt, **kw)


def _note_rows(engine) -> list[tuple[str, str]]:
    with Session(engine) as session:
        return [
            (k, v)
            for k, v in session.execute(
                sa.select(mr.PageNoteRow.note_key, mr.PageNoteRow.notes_json)
            ).all()
        ]


def _missing_key() -> dict[str, Any]:
    n = note()
    del n["roles"]
    return n


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param(_missing_key(), id="missing-key"),
        pytest.param({**note(), "extra": 1}, id="extra-key"),
        pytest.param({**note(), "page_kind": "nonsense"}, id="bad-page-kind"),
        pytest.param({**note(), "summary_note": 3}, id="summary-not-string"),
        pytest.param({**note(), "candidates": {}}, id="candidates-not-list"),
    ],
)
def test_invalid_fresh_note_raises_and_writes_no_row(engine, bad: dict[str, Any]) -> None:
    eid, _ = standard_site(engine)
    with pytest.raises(mr.UnderstandError, match=r"page 1\b"):
        run_mr(engine, eid, None, BadNote(bad))
    assert _note_rows(engine) == []


@pytest.mark.parametrize(
    "stale",
    [pytest.param("{not json", id="invalid-json"), pytest.param('{"roles": []}', id="missing")],
)
def test_invalid_cached_note_is_remapped_and_replaced(engine, stale: str) -> None:
    eid, _ = standard_site(engine)
    d = build_digest(engine, eid)
    pages = mr.split_pages(d)
    key = mr.page_note_key(eid, pages[0], OHASH, MRFake.model)
    with Session(engine) as session, session.begin():
        session.add(mr.PageNoteRow(note_key=key, entity_id=eid, notes_json=stale, run_id=None))
    fake = MRFake(response([]))
    res = run_mr(engine, eid, None, fake)
    assert res.map_calls == 3 and res.cached_pages == 0
    rows = [v for k, v in _note_rows(engine) if k == key]
    assert len(rows) == 1 and json.loads(rows[0]) == note()


def test_valid_cached_note_served_from_cache(engine) -> None:
    eid, _ = standard_site(engine)
    fake = MRFake(response([]))
    run_mr(engine, eid, None, fake)
    res = run_mr(engine, eid, None, fake)
    assert res.map_calls == 0 and res.cached_pages == 3
    assert len(_note_rows(engine)) == 3
