"""JUDGERETRY-783: a paid judge call without a usable answer is repeated once with low reasoning,
and the export tells a quote that was never judged. Offline: the real client on a fake transport."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from adapters.llm import (
    BudgetedLLM,
    HttpResponse,
    LlmError,
    LlmSchemaError,
    LlmTimeout,
    build_named_llm,
)
from app import cli
from core import support_check as sc
from core.assessment_store import EvidenceRow
from tests.test_named_judges import MINIMAX, _invoke, _judged, _named_env, _stored_reasoning
from tests.test_support_check import (
    EXAMPLE_SCOPE,
    RUBRIC,
    TEXT,
    YES,
    SeqLLM,
    _answers,
    _cli_env,
    _fixture,
    _run,
)
from tests.test_support_conditions import _reply, _with
from tests.test_understand import engine  # noqa: F401

NO = {sc.SUPPORTS: "no", sc.ABOUT: "yes"}
CUT = {"content": '{"supports_value": "y', "finish": "length"}
UNUSABLE = {
    "cut": CUT,
    "cut before any text": {"content": None, "finish": "length"},
    "no text": {"content": None},
    "not JSON": {"content": "I would say yes."},
    "an answer missing": {"content": json.dumps({sc.SUPPORTS: "yes"})},
}


def _wire(monkeypatch, tmp_path: Path, engine, replies: list[Any], **extra: str) -> list[bytes]:  # noqa: F811
    """The real client, budget wrapper and call log; ``replies`` answer the judge calls in order:
    an answer, a dict with ``content``/``finish``/``tokens_out``, an HTTP status or an exception."""
    ledger = str(tmp_path / "l.jsonl")
    _named_env(
        monkeypatch, tmp_path, engine, **{**MINIMAX, "DM_CLOUD_SPEND_LEDGER": ledger, **extra}
    )
    sent: list[bytes] = []
    queue = list(replies)

    def transport(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        sent.append(body)
        prompt = json.loads(body)["messages"][0]["content"]
        reply = {"content": "OK"} if prompt == cli.PREFLIGHT_PROMPT else queue.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, int):
            return HttpResponse(reply)
        if "content" not in reply:
            reply = {"content": json.dumps(reply)}
        choice = {
            "message": {"content": reply["content"]},
            "finish_reason": reply.get("finish", "stop"),
        }
        usage = {"prompt_tokens": 10, "completion_tokens": reply.get("tokens_out", 10)}
        return HttpResponse(200, json.dumps({"choices": [choice], "usage": usage}).encode())

    def make(settings: Any, db: Any, named: Any, **kw: Any) -> BudgetedLLM:
        return build_named_llm(settings, named, db=db, transport=transport, **kw)

    monkeypatch.setattr(cli, "_make_support_check_named_llm", make)
    return sent


def _efforts(sent: list[bytes]) -> list[Any]:
    return [b.get("reasoning_effort") for b in _judged(sent)]


def _second_quote(engine, assessment_id: int) -> int:  # noqa: F811
    with Session(engine) as session, session.begin():
        first = session.scalars(
            sa.select(EvidenceRow).where(EvidenceRow.assessment_id == assessment_id)
        ).one()
        row = EvidenceRow(
            assessment_id=assessment_id, chunk_id=first.chunk_id, quote=TEXT, grounded=True
        )
        session.add(row)
        session.flush()
        return row.id


def _check_runs(engine) -> list[tuple[int, str]]:  # noqa: F811
    stmt = sa.text("SELECT id, status FROM run WHERE stage = 'support_check' ORDER BY id")
    with engine.connect() as conn:
        return [(int(i), str(s)) for i, s in conn.execute(stmt)]


# --- which calls are repeated ---------------------------------------------------------------------


@pytest.mark.parametrize("judge", ["model", "model2"])
@pytest.mark.parametrize("kind", UNUSABLE)
def test_unusable_reply_is_repeated_once_with_low_reasoning(
    monkeypatch, tmp_path: Path, engine, kind, judge  # noqa: F811
) -> None:  # fmt: skip
    ids = _fixture(engine, cells=2)
    extra = {}
    if judge == "model2":
        extra = {"DM_JUDGE_MODEL": "deepseek/deepseek-v4-flash",
                 "DM_JUDGE2_MODEL": "minimax/judge-1"}  # fmt: skip
    sent = _wire(monkeypatch, tmp_path, engine, [UNUSABLE[kind], YES, NO], **extra)
    out = tmp_path / "o.json"
    res = _invoke("--judge", judge, "--out", str(out))
    assert res.exit_code == 0, res.output
    assert _efforts(sent) == [None, "low", None]
    first, again, _ = _judged(sent)
    assert again == first | {"reasoning_effort": "low"}  # the same question, nothing else differs
    assert "quotes 2 skipped 0 errors 0" in res.output
    assert "repeated 1 repeat_answered 1" in res.output
    record = json.loads(out.read_text())
    repeat = record["repeat"]
    assert (repeat["reasoning"], repeat["repeated"], repeat["answered"]) == ("low", 1, 1)
    assert (record["quotes"], record["errors"], record["reasoning"]) == (2, 0, None)
    # The setting of every stored answer is found through its run, and no run mixes two settings.
    assert _stored_reasoning(engine, record["support_check_run_id"]) == [(ids[1], None)]
    assert _stored_reasoning(engine, repeat["run_id"]) == [(ids[0], "low")]
    assert {s for _, s in _check_runs(engine)} == {cli.FINISHED}


def test_a_repeat_is_not_repeated(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _fixture(engine, cells=1)
    sent = _wire(monkeypatch, tmp_path, engine, [CUT, CUT])
    out = tmp_path / "o.json"
    res = _invoke("--out", str(out))
    assert res.exit_code == 0, res.output
    assert _efforts(sent) == [None, "low"] and _answers(engine) == []
    assert "quotes 1 skipped 0 errors 1" in res.output
    assert "repeated 1 repeat_answered 0" in res.output
    assert json.loads(out.read_text())["repeat"]["verdicts_changed"] == []


@pytest.mark.parametrize("failure", [LlmTimeout("t"), LlmError("transport failed: X"), 400])
def test_no_repeat_after_a_timeout_or_an_http_error(
    monkeypatch, tmp_path: Path, engine, failure  # noqa: F811
) -> None:  # fmt: skip
    _fixture(engine, cells=1)
    sent = _wire(monkeypatch, tmp_path, engine, [failure])
    out = tmp_path / "o.json"
    res = _invoke("--out", str(out))
    assert res.exit_code == 0, res.output
    assert _efforts(sent) == [None]
    assert "errors 1" in res.output and "repeated 0 repeat_answered 0" in res.output
    assert json.loads(out.read_text())["repeat"]["run_id"] is None
    assert len(_check_runs(engine)) == 1


def test_a_repeat_that_times_out_is_an_error(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _fixture(engine, cells=1)
    sent = _wire(monkeypatch, tmp_path, engine, [CUT, LlmTimeout("t")])
    res = _invoke()
    assert res.exit_code == 0, res.output
    assert _efforts(sent) == [None, "low"]
    assert "quotes 1 skipped 0 errors 1" in res.output
    assert "repeated 1 repeat_answered 0" in res.output


@pytest.mark.parametrize(
    ("args", "env", "efforts"),
    [
        (["--reasoning", "low"], {}, ["low"]),
        ([], {"DM_JUDGE_MODEL": "deepseek/deepseek-v4-flash"}, [None]),
        ([], {"DM_JUDGE_MODEL": "kimi/kimi-k2"}, [None]),
    ],
)
def test_no_repeat_at_low_or_where_low_is_not_documented(
    monkeypatch, tmp_path: Path, engine, args, env, efforts  # noqa: F811
) -> None:  # fmt: skip
    _fixture(engine, cells=1)
    sent = _wire(monkeypatch, tmp_path, engine, [CUT], **env)
    out = tmp_path / "o.json"
    res = _invoke("--out", str(out), *args)
    assert res.exit_code == 0, res.output
    assert _efforts(sent) == efforts and len(_check_runs(engine)) == 1
    assert "errors 1" in res.output and "repeat" not in res.output
    assert json.loads(out.read_text())["repeat"] is None


@pytest.mark.parametrize("judge", ["local", "cloud"])
def test_no_repeat_for_the_local_and_the_interim_judge(
    monkeypatch, tmp_path: Path, engine, judge  # noqa: F811
) -> None:  # fmt: skip
    _fixture(engine, cells=1)
    _cli_env(monkeypatch, tmp_path, engine)
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "5")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_IN", "1")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_OUT", "1")
    llm = SeqLLM([LlmSchemaError("cut")])
    seam = "_make_support_check_cloud_llm" if judge == "cloud" else "_make_support_check_llm"
    args = ["support-check", "--scope", str(EXAMPLE_SCOPE), "--judge", judge]
    args += ["--max-usd", "1.5"] if judge == "cloud" else []
    with mock.patch.object(cli, seam, return_value=llm) as make:
        res = CliRunner().invoke(cli.app, args)
    assert res.exit_code == 0, res.output
    assert len(llm.prompts) == 1 and make.call_count == 1
    assert "errors 1" in res.output and "repeat" not in res.output


def test_stored_answers_are_not_asked_again(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    ids = _fixture(engine, cells=2)
    sent = _wire(monkeypatch, tmp_path, engine, [NO, CUT, YES])
    assert _invoke("--limit", "1").exit_code == 0
    before = _answers(engine)
    res = _invoke()
    assert res.exit_code == 0, res.output
    assert _efforts(sent) == [None, None, "low"]
    after = _answers(engine)
    assert after[: len(before)] == before
    assert {r[1] for r in after[len(before) :]} == {ids[1]}


# --- cost -----------------------------------------------------------------------------------------


def test_cost_covers_both_runs_and_the_estimate_names_the_repeats(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    _fixture(engine, cells=1)
    _wire(monkeypatch, tmp_path, engine, [{**CUT, "tokens_out": 4096}, YES])
    out = tmp_path / "o.json"
    res = _invoke("--out", str(out))
    assert res.exit_code == 0, res.output
    estimate = next(x for x in res.output.splitlines() if x.startswith("estimate: 1 calls"))
    assert "repeated once with reasoning low" in estimate and "not in the estimate" in estimate
    record = json.loads(out.read_text())
    first, again = (10 * 0.3 + 4096 * 1.2) / 1e6, (10 * 0.3 + 10 * 1.2) / 1e6
    assert record["cost_usd"] == pytest.approx(first + again, abs=1e-6)
    assert record["repeat"]["cost_usd"] == pytest.approx(again, abs=1e-6)
    assert record["prompt_versions"] == [sc.PROMPT_VERSION]  # only the repeat stored an answer


def test_a_spend_stop_at_the_repeat_leaves_the_quote_not_done(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    ids = _fixture(engine, cells=2)
    sent = _wire(monkeypatch, tmp_path, engine, [{**CUT, "tokens_out": 20_000}])
    out = tmp_path / "o.json"
    res = _invoke("--max-usd", "0.02", "--out", str(out))
    assert res.exit_code == 1, res.output
    assert _efforts(sent) == [None] and _answers(engine) == []
    assert "quotes 0 skipped 0 errors 0" in res.output and "not_done 2" in res.output
    assert "repeated 0 repeat_answered 0" in res.output
    record = json.loads(out.read_text())
    assert record["cap_stop"]["assessments_not_done"] == ids
    assert record["cap_stop"]["spend_usd"] == pytest.approx(0.024, abs=1e-4)
    assert {s for _, s in _check_runs(engine)} == {cli.FAILED}


def test_the_repeat_counts_against_the_cap_of_the_run(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    ids = _fixture(engine, cells=2)
    dear = {"content": json.dumps(YES), "tokens_out": 20_000}
    sent = _wire(monkeypatch, tmp_path, engine, [CUT, dear])
    out = tmp_path / "o.json"
    res = _invoke("--max-usd", "0.02", "--out", str(out))
    assert res.exit_code == 1, res.output
    assert _efforts(sent) == [None, "low"]
    assert {r[1] for r in _answers(engine)} == {ids[0]}  # paid for, so kept
    assert json.loads(out.read_text())["cap_stop"]["assessments_not_done"] == [ids[1]]


def test_an_aborted_repeat_closes_both_runs(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _fixture(engine, cells=1)
    _wire(monkeypatch, tmp_path, engine, [CUT, RuntimeError("bug")])
    assert _invoke().exit_code == 1
    assert [s for _, s in _check_runs(engine)] == [cli.FAILED, cli.FAILED]


# --- what the repeats changed, and what was never judged ------------------------------------------


def _export(tmp_path: Path, fmt: str = "json") -> dict[int, dict[str, Any]]:
    out = tmp_path / f"export.{fmt}"
    args = ["export", "--scope", str(EXAMPLE_SCOPE), "--format", fmt, "--out", str(out)]
    res = CliRunner().invoke(cli.app, [*args, "--publish-gate"])
    assert res.exit_code == 0, res.output
    with out.open(encoding="utf-8", newline="") as handle:
        rows = [json.loads(x) for x in handle] if fmt == "json" else list(csv.DictReader(handle))
    return {int(r["id"]): r for r in rows if r.get("id")}


def test_changed_verdicts_are_counted_and_named(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    turned, kept, unchecked, whole = _fixture(engine, cells=4)
    _second_quote(engine, turned)
    _second_quote(engine, kept)
    with engine.begin() as conn:  # a status that one judge can publish
        conn.execute(sa.text("UPDATE assessment SET status = 'standard'"))
    # turned: no, then cut and yes; kept: yes, then cut and no; unchecked: cut and no; whole: no
    replies = [NO, CUT, YES, YES, CUT, NO, CUT, NO, NO]
    _wire(monkeypatch, tmp_path, engine, replies)
    out = tmp_path / "o.json"
    res = _invoke("--out", str(out))
    assert res.exit_code == 0, res.output
    assert "repeated 3 repeat_answered 3" in res.output
    assert "verdicts changed by repeats: 2" in res.output
    assert f"assessment {turned} criterion public_terms refuted -> confirmed" in res.output
    assert f"assessment {unchecked} criterion public_terms unchecked -> refuted" in res.output
    assert json.loads(out.read_text())["repeat"]["verdicts_changed"] == [
        {"assessment_id": turned, "criterion_id": "public_terms",
         "first_pass": "refuted", "with_repeats": "confirmed"},
        {"assessment_id": unchecked, "criterion_id": "public_terms",
         "first_pass": "unchecked", "with_repeats": "refuted"},
    ]  # fmt: skip
    rows = _export(tmp_path)
    assert rows[turned]["publish"] == "published"
    assert {rows[i]["quotes_not_judged"] for i in (turned, kept, unchecked, whole)} == {0}
    assert "not_judged" not in json.dumps([r["evidence"] for r in rows.values()])


def test_export_tells_the_quotes_that_were_never_judged(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    part, full, none = _fixture(engine, cells=3)
    for aid in (part, full):
        _second_quote(engine, aid)
    _wire(monkeypatch, tmp_path, engine, [YES, CUT, CUT, YES, YES, CUT, CUT])
    assert _invoke().exit_code == 0
    with Session(engine) as session, session.begin():  # another judge's answer does not count
        missed = session.scalars(
            sa.select(EvidenceRow.id).where(EvidenceRow.assessment_id == part).order_by(
                EvidenceRow.id.desc())
        ).first()  # fmt: skip
        for q in sc.QUESTIONS:
            session.add(
                sc.SupportCheckRow(
                    value_table="assessment", value_id=part, evidence_id=missed, question=q,
                    answer="yes", judge_model="cloud-m", prompt_version=sc.PROMPT_VERSION,
                    decided_by=sc.CLOUD_INTERIM,
                )
            )  # fmt: skip
    rows = _export(tmp_path)
    assert rows[part]["support"] == "confirmed" and rows[part]["support_judge"] == "judge-1"
    assert rows[part]["quotes_not_judged"] == 1
    assert [e.get("not_judged") for e in rows[part]["evidence"]] == [None, True]
    assert rows[full]["quotes_not_judged"] == 0
    assert not any("not_judged" in e for e in rows[full]["evidence"])
    # No verdict, so no judge whose missing answers could be told.
    assert rows[none]["support"] == "unchecked" and rows[none]["quotes_not_judged"] is None
    flat = _export(tmp_path, "csv")
    assert [flat[i]["quotes_not_judged"] for i in (part, full, none)] == ["1", "0", ""]


def test_an_ungrounded_quote_is_not_counted(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    [aid] = _fixture(engine, cells=1)
    other = _second_quote(engine, aid)
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE evidence SET grounded = 0 WHERE id = :i"), {"i": other})
    _wire(monkeypatch, tmp_path, engine, [YES])
    assert _invoke().exit_code == 0
    row = _export(tmp_path)[aid]
    assert row["quotes_not_judged"] == 0
    assert not any("not_judged" in e for e in row["evidence"])


# --- core -----------------------------------------------------------------------------------------


def test_the_answers_to_the_conditions_belong_to_the_run_of_the_repeat(engine) -> None:  # noqa: F811
    [aid] = _fixture(engine, cells=1)
    first, again = _run(engine, sc.STAGE), _run(engine, sc.STAGE)
    repeat = sc.Repeat(SeqLLM([_reply("yes", "no")]), lambda: again, (LlmSchemaError,))
    counts = sc.check(
        engine, SeqLLM([LlmSchemaError("cut")]), _with(), run_id=first, repeat=repeat
    )  # fmt: skip
    assert (counts.repeated, counts.repeat_answered, counts.errors) == (1, 1, 0)
    with engine.connect() as conn:
        told = conn.execute(
            sa.text("SELECT assessment_id, condition, answer, run_id FROM support_check_condition")
        ).fetchall()
    assert [tuple(r) for r in told] == [(aid, 1, "yes", again), (aid, 2, "no", again)]


def test_check_refuses_a_repeat_by_another_model(engine) -> None:  # noqa: F811
    _fixture(engine, cells=1)
    other = SeqLLM([YES])
    other.model = "other-judge"
    repeat = sc.Repeat(other, lambda: 1, (LlmSchemaError,))
    with pytest.raises(ValueError, match="repeat"):
        sc.check(engine, SeqLLM([YES]), RUBRIC, run_id=_run(engine, sc.STAGE), repeat=repeat)
