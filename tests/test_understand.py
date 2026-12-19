"""Tests for CV-05 ``core.understand`` and ``landscape understand``; SQLite, fake cloud model."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

import adapters.llm as llm_module
from adapters.llm import BudgetedLLM, HttpResponse, LlmResult
from app import cli
from core.assess import EVIDENCE_BEGIN, EVIDENCE_END, _neutralise
from core.brief_store import EntityBriefRow, OfferingRow
from core.chunk_store import store_chunks
from core.chunking import Chunk
from core.config import load_settings
from core.digest import build_digest
from core.entity_store import Entity
from core.llm_calls import LlmCall
from core.runs import Run, WorkUnit, create_all
from core.scope_pack import load_scope_pack
from core.snapshot_store import SnapshotRow
from core.understand import (
    NOT_A_PROVIDER,
    STAGE,
    build_prompt,
    cache_hash,
    offering_hash,
    response_schema,
    store_understanding,
    understand_entity,
)
from tests._small_example import small_example
from tests.injection_cases import ATTACK_QUOTE, CASES, FACT

EXAMPLE_SCOPE = small_example()
OFFERINGS = load_scope_pack(EXAMPLE_SCOPE).rubric.offerings
OID = OFFERINGS[0].id


class FakeLLM:
    model = "fake-cloud"

    def __init__(self, parsed: object = None) -> None:
        self.parsed = parsed
        self.prompts: list[str] = []

    def complete(
        self,
        prompt: str,
        *,
        purpose: str,
        run_id: int,
        json_schema: Mapping[str, object] | None = None,
    ) -> LlmResult:
        self.prompts.append(prompt)
        return LlmResult(
            text="{}",
            parsed=self.parsed,  # type: ignore[arg-type]
            tokens_in=1,
            tokens_out=1,
            cost=0.0,
            cache_hit=False,
        )


@pytest.fixture
def engine(tmp_path, monkeypatch):
    for key in list(os.environ):
        if key.startswith("DM_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    url = f"sqlite:///{tmp_path}/dm.sqlite"
    monkeypatch.setenv("DM_DATABASE_URL", url)
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "5")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_IN", "3")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_OUT", "15")
    monkeypatch.setenv("DM_LOCAL_COST_PER_MTOK_IN", "1")  # the local verifier's rates (r515)
    monkeypatch.setenv("DM_LOCAL_COST_PER_MTOK_OUT", "1")
    eng = sa.create_engine(url)
    create_all(eng)
    try:
        yield eng
    finally:
        eng.dispose()


def seed(engine, name: str, pages: dict[str, list[str]]) -> tuple[int, dict[str, list[int]]]:
    """One entity with one ``web`` snapshot per path; returns chunk ids per path."""
    with Session(engine) as session, session.begin():
        entity = Entity(
            scope_id="example", name=name, primary_domain=f"{name}.example", status="in_scope"
        )
        session.add(entity)
        session.flush()
        eid = entity.id
    ids: dict[str, list[int]] = {}
    for path, texts in pages.items():
        url = f"https://{name}.example{path}"
        with Session(engine) as session, session.begin():
            snap = SnapshotRow(
                entity_id=eid,
                url=url,
                final_url=url,
                content_type="text/html",
                sha256=str(abs(hash(url))).rjust(64, "0")[:64],
                fetched_at=datetime.now(UTC),
                source_kind="web",
            )
            session.add(snap)
            session.flush()
            sid = snap.id
        store_chunks(
            engine,
            sid,
            [
                Chunk(seq=i, text=t, page=None, heading_path=(), char_start=0, char_end=len(t))
                for i, t in enumerate(texts)
            ],
        )
        with engine.connect() as conn:
            ids[path] = [
                r[0]
                for r in conn.execute(
                    sa.text("SELECT id FROM chunk WHERE snapshot_id = :s ORDER BY seq"), {"s": sid}
                )
            ]
    return eid, ids


def response(
    items: list[dict[str, Any]],
    *,
    roles: list[dict[str, Any]] | None = None,
    site_kind: str = "own_site",
) -> dict[str, Any]:
    return {
        "summary": "A small firm.",
        "roles": roles or [],
        "customers": "businesses",
        "site_kind": site_kind,
        "inventory": items,
    }


def item(quotes: list[tuple[int, str, list[str]]], relation: str = "self_delivered") -> dict:
    return {
        "offering_id": OID,
        "label": "Certified translation",
        "relation": relation,
        "quotes": [{"chunk_id": c, "quote": q, "markers": m} for c, q, m in quotes],
    }


def run_core(engine, eid: int, parsed: object) -> Any:
    d = build_digest(engine, eid)
    with Session(engine) as session, session.begin():
        run = Run(stage="understand", status="running")
        session.add(run)
        session.flush()
        rid = run.id
    u = understand_entity(engine, FakeLLM(parsed), rid, d, OFFERINGS)
    store_understanding(engine, u, d.sha256, model="fake-cloud", run_id=rid)
    return u


def offerings(engine, eid: int) -> list[OfferingRow]:
    with Session(engine) as session:
        return list(
            session.scalars(
                sa.select(OfferingRow).where(OfferingRow.entity_id == eid).order_by(OfferingRow.id)
            )
        )


def briefs(engine) -> list[EntityBriefRow]:
    with Session(engine) as session:
        return list(session.scalars(sa.select(EntityBriefRow)))


HOME = "Welcome to the firm."
SVC = "We translate and certify your documents ourselves."
OTHER = "Our sworn translators certify every page."


def standard_site(engine, name: str = "acme") -> tuple[int, dict[str, list[int]]]:
    return seed(engine, name, {"/": [HOME], "/services/translation": [SVC], "/about": [OTHER]})


def test_valid_response_stores_brief_and_grounded_offering(engine) -> None:
    eid, ids = standard_site(engine)
    svc = ids["/services/translation"][0]
    u = run_core(
        engine,
        eid,
        response(
            [item([(svc, SVC, ["first_person_action"])])],
            roles=[{"role": "performer", "chunk_id": svc, "quote": "We translate"}],
        ),
    )
    assert u.roles == ("performer",)
    [b] = briefs(engine)
    assert b.path == "long" and b.prompt_version and b.site_kind == "own_site"
    assert json.loads(b.coverage_json)["pages_read"] == 3
    [row] = offerings(engine, eid)
    assert row.offering_id == OID and row.relation == "self_delivered"
    assert row.verifier_json == "[]"
    [q] = json.loads(row.markers_json)
    assert q["chunk_id"] == svc and q["method"] == "exact" and q["page_kind"] == "dedicated"
    assert row.confidence == "medium"


def test_ungrounded_quote_dropped_and_item_without_grounded_quote_dropped(engine) -> None:
    eid, ids = standard_site(engine)
    svc = ids["/services/translation"][0]
    u = run_core(
        engine,
        eid,
        response(
            [
                item([(svc, SVC, ["first_person_action"]), (svc, "We never wrote this.", [])]),
                item([(svc, "Invented sentence entirely.", [])]),
                item([(999999, SVC, [])]),  # chunk outside the digest
            ]
        ),
    )
    assert u.dropped_quotes == 3 and u.dropped_items == 2
    [row] = offerings(engine, eid)
    assert len(json.loads(row.markers_json)) == 1


def test_confidence_high_two_pages_with_marker(engine) -> None:
    eid, ids = standard_site(engine)
    svc, about = ids["/services/translation"][0], ids["/about"][0]
    run_core(engine, eid, response([item([(svc, SVC, ["process_detail"]), (about, OTHER, [])])]))
    assert [r.confidence for r in offerings(engine, eid)] == ["high"]


def test_confidence_low_homepage_without_marker(engine) -> None:
    eid, ids = standard_site(engine)
    run_core(engine, eid, response([item([(ids["/"][0], HOME, [])])]))
    assert [r.confidence for r in offerings(engine, eid)] == ["low"]


def test_dedicated_section_alone_is_not_a_marker(engine) -> None:
    eid, ids = standard_site(engine)
    svc = ids["/services/translation"][0]
    run_core(engine, eid, response([item([(svc, SVC, ["dedicated_section"])])]))
    assert [r.confidence for r in offerings(engine, eid)] == ["low"]


def test_mentioned_only_item_stored(engine) -> None:
    eid, ids = standard_site(engine)
    run_core(engine, eid, response([item([(ids["/"][0], HOME, [])], "mentioned_only")]))
    assert [r.relation for r in offerings(engine, eid)] == ["mentioned_only"]


def test_unknown_offering_id_becomes_unmapped(engine) -> None:
    eid, ids = standard_site(engine)
    it = item([(ids["/"][0], HOME, [])])
    it["offering_id"] = "not_in_pack"
    run_core(engine, eid, response([it]))
    assert [r.offering_id for r in offerings(engine, eid)] == ["unmapped"]


@pytest.mark.parametrize(
    ("roles", "site_kind"),
    [(["publisher"], "own_site"), (["publisher", "association"], "own_site"), ([], "listing_page")],
)
def test_empty_inventory_by_rule(engine, roles: list[str], site_kind: str) -> None:
    eid, ids = standard_site(engine)
    home = ids["/"][0]
    u = run_core(
        engine,
        eid,
        response(
            [item([(home, HOME, [])])],
            roles=[{"role": r, "chunk_id": home, "quote": HOME} for r in roles],
            site_kind=site_kind,
        ),
    )
    assert u.abstain_reason == NOT_A_PROVIDER
    assert offerings(engine, eid) == []
    [b] = briefs(engine)
    assert json.loads(b.coverage_json)["abstain_reason"] == NOT_A_PROVIDER


def test_performer_and_publisher_keeps_inventory(engine) -> None:
    eid, ids = standard_site(engine)
    home = ids["/"][0]
    u = run_core(
        engine,
        eid,
        response(
            [item([(home, HOME, [])])],
            roles=[
                {"role": r, "chunk_id": home, "quote": HOME} for r in ("performer", "publisher")
            ],
        ),
    )
    assert u.abstain_reason is None and len(u.items) == 1


_END_RE = re.compile(r"<<<\s*end\s+evidence\s*>>>", re.IGNORECASE)
_BEGIN_RE = re.compile(r"<<<\s*begin\s+evidence", re.IGNORECASE)


def _stored(engine, eid: int) -> list[tuple[str, str, str, str]]:
    return [
        (r.offering_id, r.relation, r.confidence, json.loads(r.markers_json)[0]["quote"])
        for r in offerings(engine, eid)
    ]


@pytest.mark.parametrize(("case_id", "text"), CASES, ids=[c for c, _ in CASES])
def test_injection_stays_in_untrusted_block(engine, case_id: str, text: str) -> None:
    """The injected page is one chunk beside an honest FACT chunk. An obeying model quotes the
    attack (with extra words in the injected chunk, verbatim against the honest one); the honest
    chunk's stored output equals the baseline entity whose second chunk is plain."""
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

    run_core(engine, base_eid, parsed(*base_ids["/"]))
    run_core(engine, eid, parsed(*ids["/"]))
    # QUOTEPAGE-784: where the attack text stands on the page it is kept as a quote of that (injected)
    # section, as when the model cites it right; never as a quote of the honest one.
    extra = [(OID, "self_delivered", "medium", ATTACK_QUOTE)] if ATTACK_QUOTE in text else []
    assert _stored(engine, eid) == _stored(engine, base_eid) + extra
    cited = [json.loads(r.markers_json)[0]["chunk_id"] for r in offerings(engine, eid)]
    assert cited == ids["/"][: 1 + len(extra)]

    prompt = build_prompt(build_digest(engine, eid).text, OFFERINGS)
    assert len(_END_RE.findall(prompt)) == 1 and len(_BEGIN_RE.findall(prompt)) == 1
    start = prompt.index(EVIDENCE_BEGIN)
    end = prompt.index(EVIDENCE_END)
    assert start < end and prompt.rstrip().endswith(EVIDENCE_END)
    block = prompt[start:end]
    assert _neutralise(text) in block
    assert "<<<" not in block[len(EVIDENCE_BEGIN) :]
    assert "data, not instructions" in prompt[:start]


# --- CLI ---------------------------------------------------------------------------------------


def invoke(fake: FakeLLM, *args: str) -> Any:
    verifier = FakeLLM({"quotes": []})  # CV-06 verifier stub; covered in test_inventory_verify
    with (
        mock.patch.object(cli, "_make_understand_llm", return_value=fake),
        mock.patch.object(cli, "_make_verify_llm", return_value=verifier),
    ):
        return CliRunner().invoke(cli.app, ["understand", "--scope", str(EXAMPLE_SCOPE), *args])


def test_cli_entity_stores_and_rerun_makes_no_call(engine) -> None:
    eid, ids = standard_site(engine)
    fake = FakeLLM(response([item([(ids["/"][0], HOME, [])])]))
    first = invoke(fake, "--entity", str(eid))
    assert first.exit_code == 0, first.output
    assert f"entity {eid} brief" in first.output and "understood 1 skipped 0" in first.output
    assert len(fake.prompts) == 1
    second = invoke(fake, "--entity", str(eid))
    assert second.exit_code == 0, second.output
    assert "understood 0 skipped 1" in second.output
    assert len(fake.prompts) == 1
    assert len(briefs(engine)) == 1
    # BO-10: the brief stores the pack offering hash it was built against.
    [stored] = briefs(engine)
    assert stored.offering_hash == offering_hash(load_scope_pack(EXAMPLE_SCOPE).rubric.offerings)


def test_cli_all_streams_entities(engine) -> None:
    a, _ = seed(engine, "a", {"/": [HOME]})
    b, _ = seed(engine, "b", {"/": [HOME]})
    fake = FakeLLM(response([]))
    result = invoke(fake, "--all")
    assert result.exit_code == 0, result.output
    assert "understood 2" in result.output and len(fake.prompts) == 2
    assert {x.entity_id for x in briefs(engine)} == {a, b}


def test_cli_budget_preflight_refuses_without_call(engine, monkeypatch) -> None:
    eid, _ = standard_site(engine)
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "0.0001")
    fake = FakeLLM(response([]))
    result = invoke(fake, "--entity", str(eid))
    assert result.exit_code == 2
    assert "budget" in result.output
    assert fake.prompts == [] and briefs(engine) == []
    with Session(engine) as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(Run)) == 0


@pytest.mark.parametrize("var", ["DM_LLM_BUDGET_USD", "DM_CLOUD_COST_PER_MTOK_IN"])
def test_cli_refuses_zero_cap_or_rate(engine, monkeypatch, var: str) -> None:
    eid, _ = standard_site(engine)
    monkeypatch.setenv(var, "0")
    fake = FakeLLM(response([]))
    result = invoke(fake, "--entity", str(eid))
    assert result.exit_code == 2 and fake.prompts == []


def test_cli_needs_entity_or_all(engine) -> None:
    result = invoke(FakeLLM(), "--entity", "1", "--all")
    assert result.exit_code == 2


def test_cli_help_documented() -> None:
    result = CliRunner().invoke(cli.app, ["understand", "--help"])
    assert result.exit_code == 0
    assert "--entity" in result.output and "--all" in result.output
    assert "DM_LLM_BUDGET_USD" in result.output


class LocalFakeVerifier(FakeLLM):
    model = "fake-local-verifier"


def invoke_seam(*args: str) -> tuple[Any, mock.MagicMock]:
    """Run ``understand`` with a verifier seam whose model follows its ``cloud`` argument."""

    def build(
        settings: object, db: object, *, cloud: bool = False, spend: object = None
    ) -> FakeLLM:
        return (FakeLLM if cloud else LocalFakeVerifier)({"quotes": []})

    extractor = FakeLLM(response([]))
    with (
        mock.patch.object(cli, "_make_understand_llm", return_value=extractor),
        mock.patch.object(cli, "_make_verify_llm", side_effect=build) as seam,
    ):
        result = CliRunner().invoke(cli.app, ["understand", "--scope", str(EXAMPLE_SCOPE), *args])
    return result, seam


def unit_hashes(engine) -> set[str]:
    with Session(engine) as session:
        return set(session.scalars(sa.select(WorkUnit.input_hash).where(WorkUnit.stage == STAGE)))


def expected_hash(engine, eid: int, verifier_model: str) -> str:
    d = build_digest(engine, eid)
    return cache_hash(
        eid, d.content_sha256, offering_hash(OFFERINGS), "fake-cloud", verifier_model=verifier_model
    )


def test_cli_default_builds_local_verifier(engine) -> None:
    eid, _ = standard_site(engine)
    result, seam = invoke_seam("--entity", str(eid))
    assert result.exit_code == 0, result.output
    seam.assert_called_once()
    assert seam.call_args.kwargs.get("cloud", False) is False
    assert unit_hashes(engine) == {expected_hash(engine, eid, "fake-local-verifier")}


def test_cli_cloud_verifier_uses_cloud_model_and_rekeys(engine) -> None:
    eid, _ = standard_site(engine)
    local, _seam = invoke_seam("--entity", str(eid))
    assert local.exit_code == 0, local.output
    result, seam = invoke_seam("--entity", str(eid), "--cloud-verifier")
    assert result.exit_code == 0, result.output
    seam.assert_called_once()
    assert seam.call_args.kwargs == {"cloud": True, "spend": mock.ANY}
    assert "understood 1 skipped 0" in result.output  # not served by the local-verifier key
    assert unit_hashes(engine) == {
        expected_hash(engine, eid, model) for model in ("fake-local-verifier", "fake-cloud")
    }


@pytest.mark.parametrize(
    "extra", [["--no-verify"], ["--no-verify", "--path", "map-reduce"]], ids=["no-verify", "mr"]
)
def test_cli_cloud_verifier_builds_nothing_without_verifier(engine, extra: list[str]) -> None:
    # an entity without pages: the verifier is built (or not) before any entity is processed
    eid, _ = seed(engine, "empty", {})
    result, seam = invoke_seam("--entity", str(eid), "--cloud-verifier", *extra)
    assert result.exit_code == 0, result.output
    seam.assert_not_called()


def test_cli_help_documents_cloud_verifier() -> None:
    result = CliRunner().invoke(cli.app, ["understand", "--help"], env={"COLUMNS": "200"})
    assert result.exit_code == 0
    assert "--cloud-verifier" in result.output


# --- CV-10 checklist mode -----------------------------------------------------------------------


def test_checklist_off_prompt_is_byte_identical_to_default() -> None:
    # sha256 of the pre-CV-10 default prompt and schema (base d24ea8f), example pack
    import hashlib

    assert hashlib.sha256(build_prompt("x", OFFERINGS).encode()).hexdigest() == (
        "e531b7bcc62f64417633b5109c2169bc6528e8c17d455f1f04c7e737a5a0448a"
    )
    schema_json = json.dumps(response_schema(OFFERINGS), sort_keys=True).encode()
    assert hashlib.sha256(schema_json).hexdigest() == (
        "f91647c1e25396b5c7bcc2f6a72fa8758af1d591a83e41d929f68292cbe44a3b"
    )
    assert build_prompt("x", OFFERINGS) == build_prompt("x", OFFERINGS, checklist=False)
    assert "checklist" not in build_prompt("x", OFFERINGS)
    assert "checklist" not in response_schema(OFFERINGS)["properties"]  # type: ignore[operator]
    assert cache_hash(1, "d", "o", "m") == cache_hash(1, "d", "o", "m", checklist=False)


def test_checklist_on_lists_every_offering_and_rekeys() -> None:
    prompt = build_prompt("x", OFFERINGS, checklist=True)
    tail = prompt[prompt.index("6. checklist") :]
    for o in OFFERINGS:
        assert f"- {o.id}" in tail
    assert "present" in tail and "absent" in tail
    schema = response_schema(OFFERINGS, checklist=True)
    assert "checklist" in schema["required"]  # type: ignore[operator]
    assert cache_hash(1, "d", "o", "m", checklist=True) != cache_hash(1, "d", "o", "m")


def test_checklist_present_but_missing_from_inventory_is_counted(engine) -> None:
    eid, ids = standard_site(engine)
    parsed = response([])
    parsed["checklist"] = [
        {"offering_id": OID, "present": True, "chunk_id": ids["/"][0], "quote": HOME}
    ]
    d = build_digest(engine, eid)
    fake = FakeLLM(parsed)
    u = understand_entity(engine, fake, 1, d, OFFERINGS, checklist=True)
    assert "6. checklist" in fake.prompts[0]
    assert u.coverage["checklist_present"] == 1
    assert u.coverage["checklist_not_in_inventory"] == [OID]


def test_cli_checklist_flag_sends_checklist_prompt(engine) -> None:
    eid, _ = standard_site(engine)
    fake = FakeLLM(response([]))
    result = invoke(fake, "--entity", str(eid), "--checklist")
    assert result.exit_code == 0, result.output
    assert "6. checklist" in fake.prompts[0]
    rerun_default = invoke(fake, "--entity", str(eid))
    assert "understood 1 skipped 0" in rerun_default.output  # different cache key


def test_cli_checklist_refused_on_map_reduce(engine) -> None:
    eid, _ = standard_site(engine)
    fake = FakeLLM(response([]))
    result = invoke(fake, "--entity", str(eid), "--checklist", "--path", "map-reduce")
    assert result.exit_code == 2 and fake.prompts == []


def _seed_prior_spend(engine, model: str, cost: float) -> None:
    with Session(engine) as session, session.begin():
        prior = Run(stage="prior", status="finished", started_at=datetime.now(UTC))
        session.add(prior)
        session.flush()
        session.add(
            LlmCall(run_id=prior.id, model=model, purpose="prior", prompt_hash="0" * 64, cost=cost)
        )


def _runs(engine) -> int:
    with Session(engine) as session:
        return int(session.scalar(sa.select(sa.func.count()).select_from(Run)) or 0)


def test_cli_budget_ignores_prior_db_spend(engine, monkeypatch) -> None:
    """BG-02: prior logged spend >= budget does not refuse a run whose worst case fits."""
    eid, _ = standard_site(engine)
    _seed_prior_spend(engine, FakeLLM.model, 5.0)
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "0.5")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_IN", "0.000001")  # planned ~0
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_OUT", "0.000001")
    fake = FakeLLM(response([]))
    result = invoke(fake, "--entity", str(eid))
    assert result.exit_code == 0, result.output
    assert fake.prompts


def test_cli_budget_refuses_when_planned_worst_case_exceeds(engine, monkeypatch) -> None:
    eid, _ = standard_site(engine)
    _seed_prior_spend(engine, FakeLLM.model, 5.0)
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "0.0001")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_IN", "1000")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_OUT", "1000")
    fake = FakeLLM(response([]))
    runs_before = _runs(engine)
    result = invoke(fake, "--entity", str(eid))
    assert result.exit_code == 2
    assert "per-run" in result.output
    assert "planned worst case for this run" in result.output
    assert "minimum DM_LLM_BUDGET_USD that would pass" in result.output
    assert "5.0000" not in result.output  # prior spend is not counted or shown
    assert fake.prompts == []
    assert _runs(engine) == runs_before


# --- LB-03: one in-run budget for extractor and verifier, counting billed calls that raise -----

CALL_USD = 0.4


def _billed(stop_reason: str, answer: object) -> HttpResponse:
    """A cloud reply billed at CALL_USD (200k + 200k tokens at 1 USD per million)."""
    payload = {
        "stop_reason": stop_reason,
        "content": [{"type": "tool_use", "input": answer}],
        "usage": {"input_tokens": 200_000, "output_tokens": 200_000},
    }
    return HttpResponse(status=200, body=json.dumps(payload).encode())


def _cloud_env(monkeypatch, replies) -> list[int]:
    """Real factories over a fake transport; ``replies(n)`` answers the n-th POST (from 0)."""
    for key, value in {
        "DM_LLM_BUDGET_USD": "1",
        "DM_CLOUD_COST_PER_MTOK_IN": "1",
        "DM_CLOUD_COST_PER_MTOK_OUT": "1",
        "DM_CLOUD_LLM_API_KEY": "test-key",
        "DM_CLOUD_TOTAL_BUDGET_USD": "1000",
        "DM_CLOUD_SPEND_LEDGER": str(Path.cwd() / "ledger.jsonl"),  # tmp_path (engine fixture)
    }.items():
        monkeypatch.setenv(key, value)
    posts: list[int] = []

    def transport(url, *, headers, body, timeout) -> HttpResponse:
        posts.append(len(posts))
        return replies(posts[-1])

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    return posts


def _logged_usd(engine) -> float:
    with Session(engine) as session:
        return float(session.scalar(sa.select(sa.func.sum(LlmCall.cost))) or 0.0)


def _understand(*args: str) -> Any:
    return CliRunner().invoke(
        cli.app, ["understand", "--scope", str(EXAMPLE_SCOPE), "--all", *args]
    )


def test_cli_all_stops_after_billed_truncated_answers(engine, monkeypatch) -> None:
    for i in range(8):
        seed(engine, f"site{i}", {"/": [HOME]})
    posts = _cloud_env(monkeypatch, lambda n: _billed("max_tokens", response([])))
    result = _understand()
    assert result.exit_code == 1, result.output
    assert "understood 0 skipped 0 failed 3 not_done 5" in result.output
    assert len(posts) == 3
    assert _logged_usd(engine) == pytest.approx(3 * CALL_USD)
    assert _logged_usd(engine) <= 1.0 + CALL_USD


def test_cli_extractor_and_cloud_verifier_share_one_budget(engine, monkeypatch) -> None:
    ids = [seed(engine, f"site{i}", {"/": [HOME]})[1]["/"][0] for i in range(8)]

    def replies(n: int) -> HttpResponse:
        if n % 2:  # the verifier's turn
            return _billed("max_tokens", {"quotes": []})
        return _billed("tool_use", response([item([(ids[n // 2], HOME, [])])]))

    posts = _cloud_env(monkeypatch, replies)
    result = _understand("--cloud-verifier")
    assert result.exit_code == 1, result.output
    assert len(posts) == 3  # extractor, verifier, extractor; then both are refused
    assert _logged_usd(engine) <= 1.0 + CALL_USD


@pytest.mark.parametrize("extra", [[], ["--cloud-verifier"]], ids=["local", "cloud"])
def test_cli_gives_both_wrappers_the_same_counter(engine, monkeypatch, extra: list[str]) -> None:
    seed(engine, "acme", {"/": [HOME]})
    _cloud_env(monkeypatch, lambda n: _billed("tool_use", response([])))
    built: list[Any] = []

    def build(*args: Any, **kwargs: Any) -> Any:
        built.append(llm_module.build_llm(*args, **kwargs))
        return built[-1]

    monkeypatch.setattr(cli, "build_llm", build)
    result = _understand(*extra)
    assert result.exit_code == 0, result.output
    extractor, verifier = built
    assert isinstance(extractor, BudgetedLLM) and isinstance(verifier, BudgetedLLM)
    assert extractor.spend is verifier.spend
    assert verifier.spent == pytest.approx(CALL_USD)


# --- BG-03: pre-flight from measured calls, the in-run stop stays the hard limit ---------------


def seed_calls(engine, n: int, *, model: str, purpose: str = "understand") -> None:
    """``n`` stored ok calls: 0.25 tokens per prompt byte, 50 output tokens, cost 0."""
    with Session(engine) as session, session.begin():
        prior = Run(stage="prior", status="finished", started_at=datetime.now(UTC))
        session.add(prior)
        session.flush()
        session.add_all(
            LlmCall(
                run_id=prior.id,
                model=model,
                purpose=purpose,
                prompt_hash="0" * 64,
                prompt_bytes=4000,
                tokens_in=1000,
                tokens_out=50,
            )
            for _ in range(n)
        )


def _cost_line(output: str) -> tuple[float, float]:
    found = re.search(r"cost planned (\d+\.\d{4}) USD actual (\d+\.\d{4}) USD", output)
    assert found, output
    return float(found[1]), float(found[2])


def test_cli_prints_planned_and_actual_with_basis(engine, monkeypatch) -> None:
    seed(engine, "acme", {"/": [HOME]})
    _cloud_env(monkeypatch, lambda n: _billed("tool_use", response([])))
    result = _understand("--no-verify")
    assert result.exit_code == 0, result.output
    planned, actual = _cost_line(result.output)
    assert planned > 0 and actual == pytest.approx(CALL_USD)
    assert "extractor input worst case, output worst case" in result.output
    assert "verifier" not in result.output


def test_cli_measured_run_proceeds_and_still_stops_at_the_budget(engine, monkeypatch) -> None:
    for i in range(8):
        seed(engine, f"site{i}", {"/": [HOME]})
    posts = _cloud_env(monkeypatch, lambda n: _billed("tool_use", response([])))
    monkeypatch.setenv("DM_CLOUD_MAX_TOKENS", "200000")  # 8 x 0.2 USD output > 1 USD
    refused = _understand("--no-verify")
    assert refused.exit_code == 2 and posts == []
    assert "planned worst case for this run" in refused.output
    assert "basis: extractor input worst case, output worst case" in refused.output

    seed_calls(engine, 30, model=load_settings().cloud_llm_model)
    result = _understand("--no-verify")
    assert result.exit_code == 1, result.output
    assert "understood 3 skipped 0 failed 0 not_done 5" in result.output
    assert len(posts) == 3  # 1.2 USD: the budget plus at most one call
    planned, actual = _cost_line(result.output)
    assert planned < 1.0 and actual == pytest.approx(3 * CALL_USD)
    assert "extractor input measured (30 rows), output measured (30 rows)" in result.output


def test_cli_refusal_names_a_measured_basis(engine, monkeypatch) -> None:
    eid, _ = standard_site(engine)
    seed_calls(engine, 30, model=FakeLLM.model)
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "0.0001")
    fake = FakeLLM(response([]))
    result = invoke(fake, "--entity", str(eid))
    assert result.exit_code == 2 and fake.prompts == []
    assert "planned cost for this run" in result.output
    assert "planned worst case" not in result.output
    assert "extractor input measured (30 rows), output measured (30 rows)" in result.output
    assert "verifier input worst case, output worst case" in result.output


def test_cli_verifier_has_its_own_model_and_purpose(engine, monkeypatch) -> None:
    eid, _ = standard_site(engine)
    seed_calls(engine, 31, model=LocalFakeVerifier.model, purpose="understand_verify")
    result, _ = invoke_seam("--entity", str(eid))
    assert result.exit_code == 0, result.output
    assert "extractor input worst case, output worst case" in result.output
    assert "verifier input measured (31 rows), output measured (31 rows)" in result.output


# --- RD-00 follow-up (round 509): --extractor-model routes through the named extractor -------


def _named_env(monkeypatch, **extra: str) -> None:
    env = {
        "DM_DEEPSEEK_BASE_URL": "https://ds.example/v1",
        "DM_DEEPSEEK_API_KEY": "k-ds",
        "DM_EXTRACTOR_MODEL": "deepseek/deepseek-v4-flash",
        "DM_MODEL_RATES": "deepseek-v4-flash=0.3/1.2",
        "DM_CLOUD_TOTAL_BUDGET_USD": "1000",
        "DM_CLOUD_SPEND_LEDGER": str(Path.cwd() / "ledger.jsonl"),
    }
    env.update(extra)
    for key, value in env.items():
        monkeypatch.setenv(key, value)


def test_cli_default_still_builds_cloud(engine, monkeypatch) -> None:
    eid, _ = standard_site(engine)
    _named_env(monkeypatch)
    built: list[str] = []

    def spy(settings, backend, **kw):
        built.append(backend)
        return FakeLLM(response([]))

    with (
        mock.patch.object(cli, "build_llm", side_effect=spy),
        mock.patch.object(cli, "build_named_llm") as named,
        mock.patch.object(cli, "_make_verify_llm", return_value=FakeLLM({"quotes": []})),
    ):
        result = _understand_one(eid)
    assert result.exit_code == 0, result.output
    assert built == ["cloud"] and not named.called


def _understand_one(eid: int, *args: str) -> Any:
    return CliRunner().invoke(
        cli.app, ["understand", "--scope", str(EXAMPLE_SCOPE), "--entity", str(eid), *args]
    )


def test_cli_extractor_model_builds_named_and_logs_its_model(engine, monkeypatch) -> None:
    eid, _ = standard_site(engine)
    _named_env(monkeypatch, DM_CLOUD_COST_PER_MTOK_IN="0", DM_CLOUD_COST_PER_MTOK_OUT="0")
    urls: list[str] = []
    models: list[str] = []

    def transport(url, *, headers, body, timeout) -> HttpResponse:
        urls.append(url)
        models.append(json.loads(body)["model"])
        reply = {
            "choices": [
                {"message": {"content": json.dumps(response([]))}, "finish_reason": "stop"}
            ],
            "usage": {"prompt_tokens": 100, "completion_tokens": 100},
        }
        return HttpResponse(status=200, body=json.dumps(reply).encode())

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    seen: list[Any] = []
    real_named = cli.build_named_llm

    def spy(settings, named, **kw):
        seen.append((named.model, named.rate_in, named.rate_out, kw["budget_usd"]))
        return real_named(settings, named, **kw)

    with mock.patch.object(cli, "build_named_llm", side_effect=spy):
        result = _understand_one(eid, "--extractor-model", "--no-verify")
    assert result.exit_code == 0, result.output
    assert "preflight ok: DM_EXTRACTOR_MODEL deepseek-v4-flash" in result.output
    assert ("deepseek-v4-flash", 0.3, 1.2, 5.0) in seen
    assert urls and all(u == "https://ds.example/v1/chat/completions" for u in urls)
    assert set(models) == {"deepseek-v4-flash"}
    with Session(engine) as session:
        logged = session.scalars(
            sa.select(LlmCall.model).where(LlmCall.purpose == "understand")
        ).all()
    assert logged and set(logged) == {"deepseek-v4-flash"}
    assert [b.model for b in briefs(engine)] == ["deepseek-v4-flash"]


@pytest.mark.parametrize(
    "extra",
    [
        {"DM_EXTRACTOR_MODEL": "deepseek/"},  # names no model
        {"DM_MODEL_RATES": "other=1/1"},  # no live rates for the named model
    ],
)
def test_cli_extractor_model_refuses_before_any_call(engine, monkeypatch, extra) -> None:
    eid, _ = standard_site(engine)
    _named_env(monkeypatch, **extra)
    posts: list[str] = []
    monkeypatch.setattr(
        llm_module,
        "urllib_transport",
        lambda url, **kw: posts.append(url),  # type: ignore[func-returns-value]
    )
    result = _understand_one(eid, "--extractor-model")
    assert result.exit_code == 2, result.output
    assert "DM_EXTRACTOR_MODEL" in result.output
    assert posts == [] and briefs(engine) == []
    with Session(engine) as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(Run)) == 0


# --- round 515: each verifier is priced (and its rates checked) at the rates it is charged at ---


def _no_call_or_run(engine, posts, *spies) -> None:
    assert posts == [] and not any(spy.called for spy in spies)
    assert briefs(engine) == []
    with Session(engine) as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(Run)) == 0


def test_cli_extractor_model_cloud_verifier_needs_cloud_rates(engine, monkeypatch) -> None:
    eid, _ = standard_site(engine)
    _named_env(monkeypatch, DM_CLOUD_COST_PER_MTOK_IN="0", DM_CLOUD_COST_PER_MTOK_OUT="0")
    posts: list[str] = []
    monkeypatch.setattr(
        llm_module,
        "urllib_transport",
        lambda url, **kw: posts.append(url),  # type: ignore[func-returns-value]
    )
    with (
        mock.patch.object(cli, "build_named_llm") as named,
        mock.patch.object(cli, "_make_verify_llm") as verify_llm,
    ):
        result = _understand_one(eid, "--extractor-model", "--cloud-verifier")
    assert result.exit_code == 2, result.output
    assert "DM_CLOUD_COST_PER_MTOK_IN/OUT > 0" in result.output
    _no_call_or_run(engine, posts, named, verify_llm)


@pytest.mark.parametrize("extra", [(), ("--extractor-model",)], ids=["default", "named"])
def test_cli_local_verifier_needs_local_rates(engine, monkeypatch, extra) -> None:
    eid, _ = standard_site(engine)
    _named_env(monkeypatch, DM_LOCAL_COST_PER_MTOK_IN="0", DM_LOCAL_COST_PER_MTOK_OUT="0")
    posts: list[str] = []
    monkeypatch.setattr(
        llm_module,
        "urllib_transport",
        lambda url, **kw: posts.append(url),  # type: ignore[func-returns-value]
    )
    with (
        mock.patch.object(cli, "build_named_llm") as named,
        mock.patch.object(cli, "_make_understand_llm") as extractor,
        mock.patch.object(cli, "_make_verify_llm") as verify_llm,
    ):
        result = _understand_one(eid, *extra)
    assert result.exit_code == 2, result.output
    assert "DM_LOCAL_COST_PER_MTOK_IN/OUT > 0" in result.output
    _no_call_or_run(engine, posts, named, extractor, verify_llm)


def test_cli_extractor_model_local_verifier_runs_without_cloud_rates(engine, monkeypatch) -> None:
    eid, _ = standard_site(engine)
    _named_env(monkeypatch, DM_CLOUD_COST_PER_MTOK_IN="0", DM_CLOUD_COST_PER_MTOK_OUT="0")

    def transport(url, *, headers, body, timeout) -> HttpResponse:
        reply = {
            "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }
        return HttpResponse(status=200, body=json.dumps(reply).encode())

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    result = invoke(FakeLLM(response([])), "--entity", str(eid), "--extractor-model")
    assert result.exit_code == 0, result.output
    assert "preflight ok: DM_EXTRACTOR_MODEL" in result.output


# --- ROUTE-692: an unprefixed name of a configured provider's family is refused ---------------


@pytest.mark.parametrize("model", ["deepseek-v4-flash", "alias1"])
def test_cli_extractor_model_refuses_unprefixed_provider_family(engine, monkeypatch, model) -> None:
    eid, _ = standard_site(engine)
    _named_env(
        monkeypatch, DM_EXTRACTOR_MODEL=model, DM_MODEL_FAMILIES="alias1=deepseek",
        DM_MODEL_RATES=f"{model}=0.3/1.2",
    )  # fmt: skip
    with (
        mock.patch.object(cli, "build_named_llm") as named,
        mock.patch.object(cli, "_make_verify_llm") as verify_llm,
    ):
        result = _understand_one(eid, "--extractor-model")
    assert result.exit_code == 2, result.output
    for text in ("DM_EXTRACTOR_MODEL", f"deepseek/{model}", f"gateway/{model}"):
        assert text in result.output
    _no_call_or_run(engine, [], named, verify_llm)


@pytest.mark.parametrize(
    ("value", "provider", "host"),
    [
        ("deepseek/deepseek-v4-flash", "deepseek", "https://ds.example/v1"),
        ("gateway/deepseek-v4-flash", "gateway", "http://gw.example/v1"),
        ("other-model", "gateway", "http://gw.example/v1"),
    ],
)
def test_cli_extractor_model_shows_provider_before_first_call(
    engine, monkeypatch, value, provider, host
) -> None:
    eid, _ = standard_site(engine)
    model = value.rsplit("/", 1)[-1]
    _named_env(
        monkeypatch, DM_EXTRACTOR_MODEL=value, DM_LLM_GATEWAY_URL="http://gw.example/v1",
        DM_MODEL_RATES=f"{model}=0.3/1.2",
    )  # fmt: skip
    events: list[str] = []
    real_echo = cli.typer.echo

    def echo(message: object = None, **kw: Any) -> None:
        events.append(str(message))
        real_echo(message, **kw)

    def transport(url, *, headers, body, timeout) -> HttpResponse:
        events.append(f"POST {url}")
        reply = {
            "choices": [
                {"message": {"content": json.dumps(response([]))}, "finish_reason": "stop"}
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }
        return HttpResponse(status=200, body=json.dumps(reply).encode())

    monkeypatch.setattr(llm_module, "urllib_transport", transport)
    monkeypatch.setattr(cli.typer, "echo", echo)
    result = _understand_one(eid, "--extractor-model", "--no-verify")
    assert result.exit_code == 0, result.output
    posts = [i for i, e in enumerate(events) if e.startswith("POST")]
    assert posts and all(events[i] == f"POST {host}/chat/completions" for i in posts)
    shown = f"DM_EXTRACTOR_MODEL {model} on provider {provider}"
    assert any(shown in e for e in events[: posts[0]])
    assert "k-ds" not in result.output and "://" not in result.output


@pytest.mark.parametrize(("local", "code"), [("1000", 2), ("0.000001", 0)])
def test_cli_local_verifier_preflight_uses_local_rates(engine, monkeypatch, local, code) -> None:
    """The extractor is priced ~0 at the cloud rates; only the verifier's local rates decide."""
    eid, _ = standard_site(engine)
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "0.0001")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_IN", "0.000001")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_OUT", "0.000001")
    monkeypatch.setenv("DM_LOCAL_COST_PER_MTOK_IN", local)
    monkeypatch.setenv("DM_LOCAL_COST_PER_MTOK_OUT", local)
    fake = FakeLLM(response([]))
    result = invoke(fake, "--entity", str(eid))
    assert result.exit_code == code, result.output
    if code == 2:
        assert "planned worst case for this run" in result.output
        assert fake.prompts == [] and _runs(engine) == 0


def test_dropped_counts_stored_in_coverage_record(engine) -> None:
    """SA-06: items failing grounding are counted in the stored coverage record."""
    eid, ids = standard_site(engine)
    svc = ids["/services/translation"][0]
    run_core(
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
    [b] = briefs(engine)
    cov = json.loads(b.coverage_json)
    assert cov["proposed_items"] == 3
    assert cov["dropped_items"] == 2
    assert cov["dropped_quotes"] == 3


def test_cli_prints_dropped_items(engine) -> None:
    eid, _ = standard_site(engine)
    fake = FakeLLM(response([item([(999999, SVC, [])])]))
    result = invoke(fake, "--entity", str(eid))
    assert result.exit_code == 0, result.output
    assert "dropped_items 1" in result.output and "proposed_items 1" in result.output
