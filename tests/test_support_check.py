"""Tests for RD-00 stage 2 ``core.support_check``, ``landscape support-check`` and error bounds."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from adapters.llm import LlmError
from app import cli
from core import support_check as sc
from core.assessment_store import AssessmentRow, EvidenceRow
from core.eval_metrics import OVERALL, compute_metrics, error_upper_bound
from core.migrate import migrate_additive
from core.runs import FINISHED, Run
from core.scope_pack import load_scope_pack
from tests.test_understand import EXAMPLE_SCOPE, FakeLLM, engine, seed  # noqa: F401

RUBRIC = load_scope_pack(EXAMPLE_SCOPE).rubric
CRIT = next(c for t in RUBRIC.topics for c in t.criteria if c.id == "public_terms")
TEXT = "Our general terms are published on the terms page of this site."
YES = {sc.SUPPORTS: "yes", sc.ABOUT: "yes"}


def _run(engine, stage: str = "assess") -> int:  # noqa: F811
    with Session(engine) as session, session.begin():
        run = Run(stage=stage, status="finished")
        session.add(run)
        session.flush()
        return run.id


def _cell(engine, run_id: int, eid: int, chunk_id: int | None, grounded: bool = True) -> int:  # noqa: F811
    with Session(engine) as session, session.begin():
        row = AssessmentRow(
            entity_id=eid,
            criterion_id=CRIT.id,
            status="strong",
            rationale="r",
            rubric_version="v",
            extractor_model="m",
            verifier_model="m",
            route_kind="accept",
            run_id=run_id,
        )
        session.add(row)
        session.flush()
        if chunk_id is not None:
            session.add(
                EvidenceRow(assessment_id=row.id, chunk_id=chunk_id, quote=TEXT, grounded=grounded)
            )
        return row.id


def _fixture(engine, cells: int = 3) -> list[int]:  # noqa: F811
    """``cells`` evidenced cells plus one ungrounded and one bare cell that are never judged."""
    run_id = _run(engine)
    ids = []
    for i in range(cells):
        eid, chunks = seed(engine, f"e{i}", {"/terms": [TEXT]})
        ids.append(_cell(engine, run_id, eid, chunks["/terms"][0]))
    eid, chunks = seed(engine, "u", {"/terms": [TEXT]})
    _cell(engine, run_id, eid, chunks["/terms"][0], grounded=False)
    eid, _ = seed(engine, "b", {"/terms": [TEXT]})
    _cell(engine, run_id, eid, None)
    return ids


def _assessments(engine) -> str:  # noqa: F811
    with engine.connect() as conn:
        rows = conn.execute(sa.text("SELECT * FROM assessment ORDER BY id")).fetchall()
    return hashlib.sha256(repr(rows).encode()).hexdigest()


def _answers(engine) -> list[tuple[Any, ...]]:  # noqa: F811
    with engine.connect() as conn:
        return [
            tuple(r)
            for r in conn.execute(
                sa.text(
                    "SELECT value_table, value_id, question, answer, judge_model, prompt_version,"
                    " decided_by FROM support_check ORDER BY id"
                )
            )
        ]


class SeqLLM(FakeLLM):
    """Returns the queued parsed replies in order; an ``Exception`` entry is raised."""

    model = "judge-model"

    def __init__(self, replies: list[object]) -> None:
        super().__init__()
        self.replies = list(replies)

    def complete(self, prompt: str, **kw: Any) -> Any:
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            self.prompts.append(prompt)
            raise reply
        self.parsed = reply
        return super().complete(prompt, **kw)


def test_table_is_created_additively(engine) -> None:  # noqa: F811
    with engine.begin() as conn:
        conn.execute(sa.text("DROP TABLE support_check"))
    migrate_additive(engine)
    cols = {c["name"] for c in sa.inspect(engine).get_columns("support_check")}
    assert cols == {
        "id",
        "value_table",
        "value_id",
        "evidence_id",
        "question",
        "answer",
        "judge_model",
        "prompt_version",
        "run_id",
        "decided_by",
        "created_at",
    }


def test_answer_constraint_rejects_unknown(engine) -> None:  # noqa: F811
    with pytest.raises(sa.exc.IntegrityError), Session(engine) as s, s.begin():
        s.add(
            sc.SupportCheckRow(
                value_table="assessment",
                value_id=1,
                question=sc.SUPPORTS,
                answer="maybe",
                judge_model="j",
                prompt_version="p",
            )
        )


def test_check_judges_only_grounded_quotes_and_appends(engine) -> None:  # noqa: F811
    ids = _fixture(engine)
    before = _assessments(engine)
    llm = SeqLLM(
        [YES, {sc.SUPPORTS: "no", sc.ABOUT: "yes"}, {sc.SUPPORTS: "unsure", sc.ABOUT: "no"}]
    )
    run_id = _run(engine, sc.STAGE)
    counts = sc.check(engine, llm, RUBRIC, run_id=run_id)
    assert (counts.quotes, counts.errors, counts.skipped) == (3, 0, 0)
    assert counts.answers[sc.SUPPORTS] == {"yes": 1, "no": 1, "unsure": 1}
    rows = _answers(engine)
    assert len(rows) == 6
    assert {r[1] for r in rows} == set(ids)
    assert all(r[0] == "assessment" and r[4] == "judge-model" for r in rows)
    assert all(r[5] == sc.PROMPT_VERSION and r[6] == "llm" for r in rows)
    assert _assessments(engine) == before
    assert "e0" in llm.prompts[0] and TEXT in llm.prompts[0]
    summary = sc.summarise(engine, "judge-model")
    assert summary.cells == 3
    assert summary.verdicts == {"confirmed": 1, "refuted": 2, "unsure": 0, "unchecked": 0}
    assert summary.refuted == [(ids[1], CRIT.id), (ids[2], CRIT.id)]


def test_rerun_skips_answered_and_limit_caps(engine) -> None:  # noqa: F811
    _fixture(engine)
    run_id = _run(engine, sc.STAGE)
    first = sc.check(engine, SeqLLM([YES]), RUBRIC, run_id=run_id, limit=1)
    assert first.quotes == 1
    second = sc.check(engine, SeqLLM([YES, YES]), RUBRIC, run_id=run_id)
    assert (second.quotes, second.skipped) == (2, 1)
    assert len(_answers(engine)) == 6
    assert sc.summarise(engine, "other-judge").verdicts["unchecked"] == 3


def test_bad_reply_and_llm_error_store_nothing(engine) -> None:  # noqa: F811
    _fixture(engine, cells=2)
    llm = SeqLLM([{sc.SUPPORTS: "yes"}, LlmError("down")])
    counts = sc.check(engine, llm, RUBRIC, run_id=_run(engine, sc.STAGE), catch=(LlmError,))
    assert (counts.quotes, counts.errors) == (2, 2)
    assert _answers(engine) == []


@pytest.mark.parametrize(
    ("answers", "verdict"),
    [
        ([], "unchecked"),
        ([(1, sc.SUPPORTS, "yes")], "unchecked"),
        ([(1, sc.SUPPORTS, "yes"), (1, sc.ABOUT, "yes")], "confirmed"),
        ([(1, sc.SUPPORTS, "yes"), (1, sc.ABOUT, "unsure")], "unsure"),
        ([(1, sc.SUPPORTS, "no"), (1, sc.ABOUT, "yes")], "refuted"),
        (
            [
                (1, sc.SUPPORTS, "no"),
                (1, sc.ABOUT, "yes"),
                (2, sc.SUPPORTS, "yes"),
                (2, sc.ABOUT, "yes"),
            ],
            "confirmed",
        ),
    ],
)
def test_cell_verdict(answers, verdict) -> None:
    assert sc.cell_verdict(answers) == verdict


def test_error_upper_bound() -> None:
    assert error_upper_bound(0, 0) is None
    assert error_upper_bound(0, 15) == pytest.approx(0.2)
    assert error_upper_bound(0, 2) == 1.0
    assert error_upper_bound(5, 5) == 1.0
    assert error_upper_bound(1, 20) == pytest.approx(0.2161, abs=1e-3)
    with pytest.raises(ValueError):
        error_upper_bound(3, 2)


def test_compute_metrics_reports_error_counts_and_bounds() -> None:
    values = {"strong": 2.0, "weak": 1.0, "silent": None}
    pairs = [("c", "strong", "strong")] * 9 + [("c", "strong", "silent")]
    overall = next(m for m in compute_metrics(pairs, values=values) if m.criterion_id == OVERALL)
    assert (overall.over_claim_count, overall.miss_count) == (1, 0)
    assert overall.miss_upper == pytest.approx(0.3)
    assert overall.over_claim_upper is not None and overall.over_claim_upper > 0.1
    plain = compute_metrics(pairs)[-1]
    assert plain.over_claim_count is None and plain.over_claim_upper is None


def _cli_env(monkeypatch, tmp_path: Path, engine, verifier: str = "judge-model") -> None:  # noqa: F811
    monkeypatch.setattr(cli, "_open_engine", lambda settings: engine)
    monkeypatch.setattr(engine, "dispose", lambda: None)
    monkeypatch.setenv("DM_VERIFIER_MODEL", verifier)
    monkeypatch.setenv("DM_LOCAL_MODEL", "extractor-model")


def test_cli_support_check(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    ids = _fixture(engine, cells=2)
    _cli_env(monkeypatch, tmp_path, engine)
    out = tmp_path / "o.json"
    llm = SeqLLM([YES, {sc.SUPPORTS: "no", sc.ABOUT: "no"}])
    with mock.patch.object(cli, "_make_support_check_llm", return_value=llm):
        res = CliRunner().invoke(
            cli.app, ["support-check", "--scope", str(EXAMPLE_SCOPE), "--out", str(out)]
        )
    assert res.exit_code == 0, res.output
    assert "cells 2 confirmed 1 refuted 1 unsure 0 unchecked 0" in res.output
    assert f"refuted assessment {ids[1]} criterion {CRIT.id}" in res.output
    record = json.loads(out.read_text())
    assert record["refuted"] == [{"assessment_id": ids[1], "criterion_id": CRIT.id}]
    with Session(engine) as s:
        run = s.get(Run, record["support_check_run_id"])
        assert run is not None and run.stage == sc.STAGE and run.status == FINISHED


def test_cli_refuses_same_model(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _cli_env(monkeypatch, tmp_path, engine, verifier="extractor-model")
    with mock.patch.object(cli, "_make_support_check_llm") as make:
        res = CliRunner().invoke(cli.app, ["support-check", "--scope", str(EXAMPLE_SCOPE)])
    assert res.exit_code == 2
    make.assert_not_called()


def _cloud_env(monkeypatch, tmp_path: Path, engine, budget: str = "5") -> None:  # noqa: F811
    _cli_env(monkeypatch, tmp_path, engine, verifier="extractor-model")  # cloud ignores verifier
    monkeypatch.setenv("DM_CLOUD_LLM_MODEL", "cloud-model")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_IN", "3")
    monkeypatch.setenv("DM_CLOUD_COST_PER_MTOK_OUT", "15")
    monkeypatch.setenv("DM_LLM_BUDGET_USD", budget)


def test_check_labels_answers_with_decided_by(engine) -> None:  # noqa: F811
    _fixture(engine, cells=1)
    llm = SeqLLM([YES])
    sc.check(engine, llm, RUBRIC, run_id=_run(engine, sc.STAGE), decided_by=sc.CLOUD_INTERIM)
    assert {r[6] for r in _answers(engine)} == {sc.CLOUD_INTERIM}
    assert len(sc.CLOUD_INTERIM) <= 16  # fits decided_by String(16); no schema change


def test_pending_prompts_match_check_and_skip_answered(engine) -> None:  # noqa: F811
    _fixture(engine, cells=2)
    assert len(list(sc.pending_prompts(engine, RUBRIC, "judge-model"))) == 2
    sc.check(engine, SeqLLM([YES]), RUBRIC, run_id=_run(engine, sc.STAGE), limit=1)
    assert len(list(sc.pending_prompts(engine, RUBRIC, "judge-model"))) == 1
    assert len(list(sc.pending_prompts(engine, RUBRIC, "judge-model", limit=0))) == 0


def test_cli_cloud_judge_estimates_labels_and_writes(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _fixture(engine, cells=2)
    _cloud_env(monkeypatch, tmp_path, engine)
    out = tmp_path / "o.json"
    llm = SeqLLM([YES, YES])
    llm.model = "cloud-model"
    with (
        mock.patch.object(cli, "_make_support_check_cloud_llm", return_value=llm) as make,
        mock.patch.object(cli, "_make_support_check_llm") as local,
    ):
        res = CliRunner().invoke(
            cli.app,
            ["support-check", "--scope", str(EXAMPLE_SCOPE), "--judge", "cloud",
             "--max-usd", "1.5", "--out", str(out)],
        )  # fmt: skip
    assert res.exit_code == 0, res.output
    local.assert_not_called()
    assert make.call_args.kwargs["budget_usd"] == 1.5
    assert "estimate: 2 calls" in res.output
    assert sc.JUDGE_LABEL in res.output
    assert {r[6] for r in _answers(engine)} == {sc.CLOUD_INTERIM}
    record = json.loads(out.read_text())
    assert record["judge"] == "cloud" and record["judge_label"] == sc.JUDGE_LABEL
    assert record["estimate_usd"] > 0 and "cost_usd" in record


def test_cli_cloud_judge_refuses_over_max_usd(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _fixture(engine, cells=2)
    _cloud_env(monkeypatch, tmp_path, engine)
    with mock.patch.object(cli, "_make_support_check_cloud_llm") as make:
        res = CliRunner().invoke(
            cli.app,
            ["support-check", "--scope", str(EXAMPLE_SCOPE), "--judge", "cloud",
             "--max-usd", "0.000001"],
        )  # fmt: skip
    assert res.exit_code == 2
    assert "estimate" in res.output
    make.assert_not_called()
    assert _answers(engine) == []


def test_cli_cloud_judge_refuses_over_run_budget(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _fixture(engine, cells=2)
    _cloud_env(monkeypatch, tmp_path, engine, budget="0.000001")
    with mock.patch.object(cli, "_make_support_check_cloud_llm") as make:
        res = CliRunner().invoke(
            cli.app,
            ["support-check", "--scope", str(EXAMPLE_SCOPE), "--judge", "cloud",
             "--max-usd", "1.5"],
        )  # fmt: skip
    assert res.exit_code == 2
    make.assert_not_called()


def test_cli_cloud_judge_needs_max_usd(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _fixture(engine, cells=1)
    _cloud_env(monkeypatch, tmp_path, engine)
    with mock.patch.object(cli, "_make_support_check_cloud_llm") as make:
        res = CliRunner().invoke(
            cli.app, ["support-check", "--scope", str(EXAMPLE_SCOPE), "--judge", "cloud"]
        )
    assert res.exit_code == 2
    make.assert_not_called()


def test_cli_rejects_unknown_judge(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _cli_env(monkeypatch, tmp_path, engine)
    res = CliRunner().invoke(
        cli.app, ["support-check", "--scope", str(EXAMPLE_SCOPE), "--judge", "other"]
    )
    assert res.exit_code == 2


# --- D-018 (round 513): judge the pre-cap fact ------------------------------------------------


def _capped(engine, aid: int, precap: str = "strong", status: str = "weak") -> None:  # noqa: F811
    with Session(engine) as session, session.begin():
        row = session.get(AssessmentRow, aid)
        assert row is not None
        row.status, row.precap_status, row.cap_reason = status, precap, "conjunct_cap:x"


def test_capped_cell_prompt_uses_pre_cap_rung(engine) -> None:  # noqa: F811
    capped, plain = _fixture(engine, cells=2)
    _capped(engine, capped)
    llm = SeqLLM([YES, YES])
    sc.check(engine, llm, RUBRIC, run_id=_run(engine, "support_check"))
    by_cell = dict(zip((capped, plain), llm.prompts, strict=True))
    assert f"Stored value: strong: {CRIT.statuses['strong']}" in by_cell[capped]
    assert CRIT.statuses["weak"] not in by_cell[capped]
    assert f"Stored value: strong: {CRIT.statuses['strong']}" in by_cell[plain]  # its own status
    versions = {(r[1], r[5]) for r in _answers(engine)}
    assert versions == {(capped, sc.PRECAP_PROMPT_VERSION), (plain, sc.PROMPT_VERSION)}


def test_old_version_answer_not_reused_for_capped_cell(engine) -> None:  # noqa: F811
    (aid,) = _fixture(engine, cells=1)
    first = SeqLLM([{sc.SUPPORTS: "no", sc.ABOUT: "yes"}])
    sc.check(engine, first, RUBRIC, run_id=_run(engine, "support_check"))  # capped-rung era
    with engine.connect() as conn:
        assert sc.cell_supports(conn, [aid])[aid][0] == sc.REFUTED
    _capped(engine, aid, precap="strong", status="strong")
    with engine.connect() as conn:
        assert sc.cell_supports(conn, [aid]) == {}  # the old answer is not mixed in
    assert sc.summarise(engine, "judge-model").verdicts[sc.UNCHECKED] == 1
    again = SeqLLM([YES])
    counts = sc.check(engine, again, RUBRIC, run_id=_run(engine, "support_check"))
    assert (counts.quotes, counts.skipped) == (1, 0)  # re-judged at the pre-cap version
    with engine.connect() as conn:
        assert sc.cell_supports(conn, [aid])[aid][0] == sc.CONFIRMED
    assert sc.check(engine, SeqLLM([]), RUBRIC, run_id=_run(engine, "support_check")).skipped == 1


def test_cells_filter_limits_estimate_and_check(engine) -> None:  # noqa: F811
    ids = _fixture(engine, cells=3)
    only = {ids[1]}
    prompts = list(sc.pending_prompts(engine, RUBRIC, "judge-model", cells=only))
    assert len(prompts) == 1 and "e1" in prompts[0]
    counts = sc.check(engine, SeqLLM([YES]), RUBRIC, run_id=_run(engine, sc.STAGE), cells=only)
    assert counts.quotes == 1
    assert {r[1] for r in _answers(engine)} == only
    assert len(list(sc.pending_prompts(engine, RUBRIC, "judge-model"))) == 2


def test_cli_cell_filter_and_unknown_id(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    ids = _fixture(engine, cells=2)
    _cli_env(monkeypatch, tmp_path, engine)
    llm = SeqLLM([YES])
    with mock.patch.object(cli, "_make_support_check_llm", return_value=llm):
        res = CliRunner().invoke(
            cli.app, ["support-check", "--scope", str(EXAMPLE_SCOPE), "--cell", str(ids[0])]
        )
    assert res.exit_code == 0, res.output
    assert len(llm.prompts) == 1
    assert {r[1] for r in _answers(engine)} == {ids[0]}
    with mock.patch.object(cli, "_make_support_check_llm") as make:
        res = CliRunner().invoke(
            cli.app, ["support-check", "--scope", str(EXAMPLE_SCOPE), "--cell", "999999"]
        )
    assert res.exit_code == 2
    assert "999999" in res.output
    make.assert_not_called()


def test_run_prompt_versions_lists_every_version_of_the_run(engine) -> None:  # noqa: F811
    capped, _plain = _fixture(engine, cells=2)
    _capped(engine, capped)
    run_id = _run(engine, sc.STAGE)
    assert sc.run_prompt_versions(engine, run_id) == []
    sc.check(engine, SeqLLM([YES, YES]), RUBRIC, run_id=run_id)
    assert sc.run_prompt_versions(engine, run_id) == sorted(
        [sc.PRECAP_PROMPT_VERSION, sc.PROMPT_VERSION]
    )


def test_cli_record_lists_prompt_versions(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _fixture(engine, cells=1)
    _cli_env(monkeypatch, tmp_path, engine)
    out = tmp_path / "o.json"
    with mock.patch.object(cli, "_make_support_check_llm", return_value=SeqLLM([YES])):
        res = CliRunner().invoke(
            cli.app, ["support-check", "--scope", str(EXAMPLE_SCOPE), "--out", str(out)]
        )
    assert res.exit_code == 0, res.output
    record = json.loads(out.read_text())
    assert record["prompt_version"] == sc.PROMPT_VERSION
    assert record["prompt_versions"] == [sc.PROMPT_VERSION]


# --- ASSESS-725: the judge is shown the definition of a required offering -----------------------

DEFINED = next(c for t in RUBRIC.topics for c in t.criteria if c.requires)
OFFERING = next(o for o in RUBRIC.offerings if o.id == DEFINED.requires[0])
NO = {sc.SUPPORTS: "no", sc.ABOUT: "yes"}
UNSURE = {sc.SUPPORTS: "unsure", sc.ABOUT: "yes"}
KNOWN = sc.judge_versions(RUBRIC)


def _defined(engine, *aids: int) -> None:  # noqa: F811
    """Make the cells answers to the criterion with ``requires``."""
    with Session(engine) as s, s.begin():
        s.execute(
            sa.update(AssessmentRow)
            .where(AssessmentRow.id.in_(aids))
            .values(criterion_id=DEFINED.id)
        )


def _old(engine, aid: int, answers: dict[str, str], version: str, model: str = "judge-model"):  # noqa: F811
    """Verdicts stored before the definition was shown, on every quote of the cell."""
    with Session(engine) as s, s.begin():
        for eid in s.scalars(sa.select(EvidenceRow.id).where(EvidenceRow.assessment_id == aid)):
            s.add_all(
                sc.SupportCheckRow(
                    value_table=sc.VALUE_TABLE, value_id=aid, evidence_id=eid, question=q,
                    answer=a, judge_model=model, prompt_version=version,
                )
                for q, a in answers.items()
            )  # fmt: skip


def _supports(engine, aid: int, versions=KNOWN):  # noqa: F811
    with engine.connect() as conn:
        return sc.cell_supports(conn, [aid], versions)


def _item(**kw: Any) -> sc.Item:
    return sc.Item(1, 1, "c", "strong", 1, 7, "QUOTE", "CHUNK", **kw)


def test_criteria_with_requires_have_their_own_versions() -> None:
    assert DEFINED.id in KNOWN and CRIT.id not in KNOWN


def test_prompt_without_requires_is_unchanged_byte_for_byte() -> None:
    prompt = sc.build_prompt(CRIT, "strong", "E", _item(), RUBRIC.offerings)
    assert prompt == sc.build_prompt(CRIT, "strong", "E", _item())
    # sha256 of the prompt at the base commit (604bfba).
    assert (
        hashlib.sha256(prompt.encode()).hexdigest()
        == "91e807010ff416d19995ece62e7a50cbb58526d31cb8ba958a3016feb686d669"
    )


def test_prompt_shows_definition_and_exclusions() -> None:
    prompt = sc.build_prompt(DEFINED, "strong", "E", _item(), RUBRIC.offerings)
    head, _, evidence = prompt.partition(sc.EVIDENCE_BEGIN)
    assert f"What the service is: {OFFERING.definition}\nNot this: {OFFERING.not_this}\n" in head
    assert "every part of" in head and "one is enough" in head and "answer unsure" in head
    assert OFFERING.definition not in evidence
    plain = OFFERING.model_copy(update={"not_this": None})
    assert "Not this" not in sc.build_prompt(DEFINED, "strong", "E", _item(), [plain])


def test_prompt_lists_each_required_offering_and_refuses_an_unknown_one() -> None:
    other = OFFERING.model_copy(update={"id": "o2", "definition": "Second.", "not_this": "Third."})
    both = DEFINED.model_copy(update={"requires": [OFFERING.id, "o2"]})
    prompt = sc.build_prompt(both, "strong", "E", _item(), [OFFERING, other])
    assert OFFERING.definition in prompt and "Second.\nNot this: Third." in prompt
    assert "one of these services" in prompt
    with pytest.raises(KeyError):
        sc.build_prompt(both, "strong", "E", _item(), [OFFERING])


def test_new_versions_for_defined_cells_only(engine) -> None:  # noqa: F811
    plain, plain_cap, new, new_cap = _fixture(engine, cells=4)
    _defined(engine, new, new_cap)
    _capped(engine, plain_cap)
    _capped(engine, new_cap)
    llm = SeqLLM([YES] * 4)
    sc.check(engine, llm, RUBRIC, run_id=_run(engine, sc.STAGE))
    assert {(r[1], r[5]) for r in _answers(engine)} == {
        (plain, sc.PROMPT_VERSION),
        (plain_cap, sc.PRECAP_PROMPT_VERSION),
        (new, sc.DEFINED_PROMPT_VERSION),
        (new_cap, sc.PRECAP_DEFINED_PROMPT_VERSION),
    }
    assert [OFFERING.definition in p for p in llm.prompts] == [False, False, True, True]
    assert sc.summarise(engine, "judge-model", versions=KNOWN).verdicts[sc.CONFIRMED] == 4
    assert sc.check(engine, SeqLLM([]), RUBRIC, run_id=_run(engine, sc.STAGE)).skipped == 4


@pytest.mark.parametrize("capped", [False, True])
def test_old_verdicts_of_a_defined_cell_count_as_unchecked(engine, capped) -> None:  # noqa: F811
    old_id, plain = _fixture(engine, cells=2)
    _defined(engine, old_id)
    version = sc.PROMPT_VERSION
    if capped:
        _capped(engine, old_id)
        version = sc.PRECAP_PROMPT_VERSION
    _old(engine, old_id, YES, version)
    _old(engine, plain, YES, sc.PROMPT_VERSION)
    assert _supports(engine, old_id) == {}
    assert _supports(engine, plain)[plain][0] == sc.CONFIRMED
    summary = sc.summarise(engine, "judge-model", versions=KNOWN)
    assert (summary.verdicts[sc.CONFIRMED], summary.verdicts[sc.UNCHECKED]) == (1, 1)
    review = sc.iter_review(engine, sc.CONFIRMED, versions=KNOWN)
    assert [c.assessment_id for c in review] == [plain]
    # asked again, and then only the new answers are read
    counts = sc.check(engine, SeqLLM([UNSURE]), RUBRIC, run_id=_run(engine, sc.STAGE))
    assert (counts.quotes, counts.skipped) == (1, 1)
    assert _supports(engine, old_id)[old_id][0] == sc.UNSURE


def test_old_and_new_verdicts_of_one_cell_are_never_mixed(engine) -> None:  # noqa: F811
    """Two quotes, the new run stopped after the first; an old second judge refuted."""
    (aid,) = _fixture(engine, cells=1)
    _defined(engine, aid)
    with Session(engine) as s, s.begin():
        cid = s.scalar(sa.select(EvidenceRow.chunk_id).where(EvidenceRow.assessment_id == aid))
        s.add(EvidenceRow(assessment_id=aid, chunk_id=cid, quote="second", grounded=True))
    _old(engine, aid, YES, sc.PROMPT_VERSION)
    _old(engine, aid, NO, sc.PROMPT_VERSION, model="other-judge")
    sc.check(engine, SeqLLM([UNSURE]), RUBRIC, run_id=_run(engine, sc.STAGE), limit=1)
    for versions in (KNOWN, None):  # None: a reader without the pack (entity-merge)
        verdict, judge, confirming = _supports(engine, aid, versions)[aid]
        assert (verdict, judge, confirming) == (sc.UNSURE, "judge-model", ())
        assert not list(sc.iter_review(engine, sc.CONFIRMED, versions=versions))
        assert sc.summarise(engine, "judge-model", versions=versions).verdicts[sc.UNSURE] == 1
        assert sc.summarise(engine, "other-judge", versions=versions).verdicts[sc.UNCHECKED] == 1


def test_cli_summary_counts_old_verdicts_as_unchecked(monkeypatch, tmp_path, engine) -> None:  # noqa: F811
    old_id, plain = _fixture(engine, cells=2)
    _defined(engine, old_id)
    _old(engine, old_id, YES, sc.PROMPT_VERSION)
    _cli_env(monkeypatch, tmp_path, engine)
    out = tmp_path / "o.json"
    with mock.patch.object(cli, "_make_support_check_llm", return_value=SeqLLM([YES])):
        res = CliRunner().invoke(
            cli.app,
            ["support-check", "--scope", str(EXAMPLE_SCOPE), "--cell", str(plain),
             "--out", str(out)],
        )  # fmt: skip
    assert res.exit_code == 0, res.output
    assert "cells 2 confirmed 1 refuted 0 unsure 0 unchecked 1" in res.output
    assert json.loads(out.read_text())["prompt_versions"] == [sc.PROMPT_VERSION]


# --- JUDGE-736: support-check --max-tokens and 4,096 cloud/named floor ------------------------


@pytest.mark.parametrize(
    ("env_cap", "cli_cap", "expected"),
    [
        (None, None, 4096),
        ("8192", None, 8192),
        (None, "512", 512),
        ("8192", "512", 512),
        (None, "6144", 6144),
    ],
)
def test_cli_cloud_judge_max_tokens_floor_and_override(
    monkeypatch, tmp_path: Path, engine, env_cap, cli_cap, expected  # noqa: F811
) -> None:  # fmt: skip
    _fixture(engine, cells=1)
    _cloud_env(monkeypatch, tmp_path, engine)
    if env_cap is not None:
        monkeypatch.setenv("DM_CLOUD_MAX_TOKENS", env_cap)
    out = tmp_path / "o.json"
    llm = SeqLLM([YES])
    llm.model = "cloud-model"
    args = [
        "support-check", "--scope", str(EXAMPLE_SCOPE), "--judge", "cloud",
        "--max-usd", "1.5", "--out", str(out),
    ]  # fmt: skip
    if cli_cap is not None:
        args.extend(["--max-tokens", cli_cap])
    with mock.patch.object(cli, "_make_support_check_cloud_llm", return_value=llm) as make:
        res = CliRunner().invoke(cli.app, args)
    assert res.exit_code == 0, res.output
    assert make.call_args.kwargs["max_tokens"] == expected
    record = json.loads(out.read_text())
    assert record["max_tokens"] == expected


def test_cli_cloud_judge_estimate_reflects_max_tokens(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _fixture(engine, cells=1)
    _cloud_env(monkeypatch, tmp_path, engine)
    estimates: list[float] = []
    for extra in ([], ["--max-tokens", "512"]):
        out = tmp_path / f"o_{len(estimates)}.json"
        llm = SeqLLM([YES])
        llm.model = "cloud-model"
        with mock.patch.object(cli, "_make_support_check_cloud_llm", return_value=llm):
            res = CliRunner().invoke(
                cli.app,
                ["support-check", "--scope", str(EXAMPLE_SCOPE), "--judge", "cloud",
                 "--max-usd", "1.5", "--out", str(out), *extra],
            )  # fmt: skip
        assert res.exit_code == 0, res.output
        estimates.append(json.loads(out.read_text())["estimate_usd"])
        # Clear answer so the second invocation estimates the same pending quote.
        with Session(engine) as s, s.begin():
            s.execute(sa.text("DELETE FROM support_check"))
    # Default floor (4096) produces a higher worst-case estimate than --max-tokens 512.
    assert estimates[0] > estimates[1]


def test_cli_local_judge_max_tokens_default_and_override(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    _fixture(engine, cells=1)
    _cli_env(monkeypatch, tmp_path, engine)
    out_default = tmp_path / "default.json"
    with mock.patch.object(cli, "_make_support_check_llm", return_value=SeqLLM([YES])) as make:
        res = CliRunner().invoke(
            cli.app,
            ["support-check", "--scope", str(EXAMPLE_SCOPE), "--out", str(out_default)],
        )
    assert res.exit_code == 0, res.output
    assert "max_tokens" not in make.call_args.kwargs
    assert json.loads(out_default.read_text())["max_tokens"] is None

    with Session(engine) as s, s.begin():
        s.execute(sa.text("DELETE FROM support_check"))
    out_set = tmp_path / "set.json"
    with mock.patch.object(cli, "_make_support_check_llm", return_value=SeqLLM([YES])) as make:
        res = CliRunner().invoke(
            cli.app,
            ["support-check", "--scope", str(EXAMPLE_SCOPE), "--max-tokens", "2048",
             "--out", str(out_set)],
        )  # fmt: skip
    assert res.exit_code == 0, res.output
    assert make.call_args.kwargs["max_tokens"] == 2048
    assert json.loads(out_set.read_text())["max_tokens"] == 2048


def test_make_support_check_llm_applies_max_tokens(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _cli_env(monkeypatch, tmp_path, engine)
    settings = cli._load(EXAMPLE_SCOPE)
    with mock.patch.object(cli, "_make_verify_llm") as verify:
        cli._make_support_check_llm(settings, engine, max_tokens=2048)
    passed_settings = verify.call_args.args[0]
    assert passed_settings.verifier_max_tokens == 2048


def test_cli_support_check_rejects_nonpositive_max_tokens(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    _cli_env(monkeypatch, tmp_path, engine)
    res = CliRunner().invoke(
        cli.app, ["support-check", "--scope", str(EXAMPLE_SCOPE), "--max-tokens", "0"]
    )
    assert res.exit_code == 2
    assert "--max-tokens" in res.output and "No such option" not in res.output


class _BrokenEngine:
    def connect(self) -> Any:
        raise AssertionError("engine.connect() must not be called on invalid input")


class _BrokenConn:
    def execute(self, *args: Any, **kwargs: Any) -> Any:
        raise AssertionError("conn.execute() must not be called on invalid input")


class _ModelLLM:
    def __init__(self, model: Any) -> None:
        self.model = model

    def complete(self, prompt: str, **kwargs: Any) -> Any:
        raise AssertionError("llm.complete() must not be called on invalid input")


@pytest.mark.parametrize("bad_batch", [0, -1, True, False, "2", 1.5, None])
def test_iter_items_validates_batch_size_eagerly(bad_batch: Any) -> None:
    with pytest.raises(ValueError, match="batch_size"):
        sc.iter_items(_BrokenEngine(), batch_size=bad_batch)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_rv", ["", "   ", "v1\n", "v1\r", 123])
def test_iter_items_validates_rubric_version_eagerly(bad_rv: Any) -> None:
    with pytest.raises(ValueError, match="rubric_version"):
        sc.iter_items(_BrokenEngine(), rubric_version=bad_rv)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"rubric": None}, "rubric"),
        ({"rubric": "bad"}, "rubric"),
        ({"judge_model": ""}, "judge_model"),
        ({"judge_model": "   "}, "judge_model"),
        ({"judge_model": "m\n"}, "judge_model"),
        ({"judge_model": "m\r"}, "judge_model"),
        ({"judge_model": 123}, "judge_model"),
        ({"rubric_version": ""}, "rubric_version"),
        ({"rubric_version": "v\n"}, "rubric_version"),
        ({"rubric_version": 1}, "rubric_version"),
        ({"limit": -1}, "limit"),
        ({"limit": True}, "limit"),
        ({"limit": False}, "limit"),
        ({"limit": "1"}, "limit"),
        ({"batch_size": 0}, "batch_size"),
        ({"batch_size": -2}, "batch_size"),
        ({"batch_size": True}, "batch_size"),
        ({"batch_size": "2"}, "batch_size"),
        ({"exclude_family": ""}, "exclude_family"),
        ({"exclude_family": "fam\n"}, "exclude_family"),
        ({"exclude_family": 1}, "exclude_family"),
        ({"counts": {}}, "counts"),
        ({"counts": "bad"}, "counts"),
        ({"family": "not-callable"}, "family"),
        ({"family": 123}, "family"),
        ({"cells": "123"}, "cells"),
        ({"cells": b"\x01"}, "cells"),
        ({"cells": bytearray(b"\x01")}, "cells"),
        ({"cells": {1: "a"}}, "cells"),
        ({"cells": 123}, "cells"),
        ({"cells": [0]}, "cells"),
        ({"cells": [-1]}, "cells"),
        ({"cells": [True]}, "cells"),
        ({"cells": [False]}, "cells"),
        ({"cells": ["1"]}, "cells"),
        ({"cells": (x for x in [1])}, "cells"),
    ],
)
def test_pending_prompts_validates_eagerly(kwargs: dict[str, Any], match: str) -> None:
    params: dict[str, Any] = {"rubric": RUBRIC, "judge_model": "judge-model"}
    params.update(kwargs)
    rubric = params.pop("rubric")
    judge_model = params.pop("judge_model")
    with pytest.raises(ValueError, match=match):
        sc.pending_prompts(_BrokenEngine(), rubric, judge_model, **params)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"rubric": None}, "rubric"),
        ({"llm": _ModelLLM("")}, "llm.model"),
        ({"llm": _ModelLLM("   ")}, "llm.model"),
        ({"llm": _ModelLLM("m\n")}, "llm.model"),
        ({"llm": _ModelLLM("m\r")}, "llm.model"),
        ({"llm": _ModelLLM(None)}, "llm.model"),
        ({"llm": object()}, "llm.model"),
        ({"run_id": 0}, "run_id"),
        ({"run_id": -1}, "run_id"),
        ({"run_id": True}, "run_id"),
        ({"run_id": False}, "run_id"),
        ({"run_id": "1"}, "run_id"),
        ({"run_id": None}, "run_id"),
        ({"rubric_version": ""}, "rubric_version"),
        ({"rubric_version": "v\n"}, "rubric_version"),
        ({"limit": -1}, "limit"),
        ({"limit": True}, "limit"),
        ({"limit": False}, "limit"),
        ({"batch_size": 0}, "batch_size"),
        ({"batch_size": True}, "batch_size"),
        ({"on_item": "not-callable"}, "on_item"),
        ({"catch": [ValueError]}, "catch"),
        ({"catch": ValueError}, "catch"),
        ({"catch": (ValueError(),)}, "catch"),
        ({"catch": (int,)}, "catch"),
        ({"stop": [ValueError]}, "stop"),
        ({"stop": ValueError}, "stop"),
        ({"stop": (ValueError(),)}, "stop"),
        ({"stop": (int,)}, "stop"),
        ({"decided_by": ""}, "decided_by"),
        ({"decided_by": "   "}, "decided_by"),
        ({"decided_by": "llm\n"}, "decided_by"),
        ({"decided_by": "llm\r"}, "decided_by"),
        ({"decided_by": None}, "decided_by"),
        ({"exclude_family": ""}, "exclude_family"),
        ({"exclude_family": "fam\r"}, "exclude_family"),
        ({"family": "not-callable"}, "family"),
        ({"cells": "12"}, "cells"),
        ({"cells": b"\x01"}, "cells"),
        ({"cells": {1: 2}}, "cells"),
        ({"cells": [0]}, "cells"),
        ({"cells": [True]}, "cells"),
        ({"cells": ["1"]}, "cells"),
    ],
)
def test_check_validates_upfront_before_db(kwargs: dict[str, Any], match: str) -> None:
    params: dict[str, Any] = {
        "llm": _ModelLLM("judge-model"),
        "rubric": RUBRIC,
        "run_id": 1,
    }
    params.update(kwargs)
    llm = params.pop("llm")
    rubric = params.pop("rubric")
    with pytest.raises(ValueError, match=match):
        sc.check(_BrokenEngine(), llm, rubric, **params)  # type: ignore[arg-type]


def test_check_accepts_base_exception_subclasses(engine) -> None:  # noqa: F811
    counts = sc.check(
        engine,
        SeqLLM([]),
        RUBRIC,
        run_id=_run(engine, sc.STAGE),
        catch=(KeyboardInterrupt,),  # type: ignore[arg-type]
        stop=(SystemExit,),  # type: ignore[arg-type]
    )
    assert counts.quotes == 0


@pytest.mark.parametrize("bad_run_id", [0, -1, True, False, "1", None])
def test_run_prompt_versions_validates_upfront(bad_run_id: Any) -> None:
    with pytest.raises(ValueError, match="run_id"):
        sc.run_prompt_versions(_BrokenEngine(), bad_run_id)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"judge_model": ""}, "judge_model"),
        ({"judge_model": "   "}, "judge_model"),
        ({"judge_model": "j\n"}, "judge_model"),
        ({"judge_model": "j\r"}, "judge_model"),
        ({"judge_model": None}, "judge_model"),
        ({"rubric_version": ""}, "rubric_version"),
        ({"rubric_version": "v\n"}, "rubric_version"),
        ({"batch_size": 0}, "batch_size"),
        ({"batch_size": -1}, "batch_size"),
        ({"batch_size": True}, "batch_size"),
        ({"batch_size": False}, "batch_size"),
        ({"versions": "crit"}, "versions"),
        ({"versions": b"crit"}, "versions"),
        ({"versions": bytearray(b"crit")}, "versions"),
        ({"versions": {"crit": True}}, "versions"),
        ({"versions": 123}, "versions"),
        ({"versions": [1]}, "versions"),
        ({"versions": [None]}, "versions"),
        ({"versions": (x for x in ["a"])}, "versions"),
    ],
)
def test_summarise_validates_upfront(kwargs: dict[str, Any], match: str) -> None:
    params: dict[str, Any] = {"judge_model": "judge-model"}
    params.update(kwargs)
    judge_model = params.pop("judge_model")
    with pytest.raises(ValueError, match=match):
        sc.summarise(_BrokenEngine(), judge_model, **params)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("ids", "versions", "match"),
    [
        ("123", None, "ids"),
        (b"\x01", None, "ids"),
        (bytearray(b"\x01"), None, "ids"),
        ({1: "a"}, None, "ids"),
        (123, None, "ids"),
        (None, None, "ids"),
        ([0], None, "ids"),
        ([-1], None, "ids"),
        ([True], None, "ids"),
        ([False], None, "ids"),
        (["1"], None, "ids"),
        ((x for x in [1]), None, "ids"),
        ([1], "crit", "versions"),
        ([1], b"crit", "versions"),
        ([1], {"crit": ("v", 1)}, "versions"),
        ([1], [1], "versions"),
        ([], "crit", "versions"),
        ([], [123], "versions"),
    ],
)
def test_cell_supports_validates_upfront(ids: Any, versions: Any, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        sc.cell_supports(_BrokenConn(), ids, versions=versions)  # type: ignore[arg-type]


def test_cell_supports_empty_valid_ids_returns_empty_without_query() -> None:
    assert sc.cell_supports(_BrokenConn(), []) == {}  # type: ignore[arg-type]
    assert sc.cell_supports(_BrokenConn(), [], versions={"c1": ("v", "w")}) == {}  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"verdict": ""}, "verdict"),
        ({"verdict": "invalid"}, "verdict"),
        ({"verdict": "CONFIRMED"}, "verdict"),
        ({"verdict": sc.JUDGE_DISAGREEMENT}, "verdict"),
        ({"verdict": None}, "verdict"),
        ({"verdict": 123}, "verdict"),
        ({"rubric_version": ""}, "rubric_version"),
        ({"rubric_version": "v\n"}, "rubric_version"),
        ({"batch_size": 0}, "batch_size"),
        ({"batch_size": True}, "batch_size"),
        ({"versions": "crit"}, "versions"),
        ({"versions": b"crit"}, "versions"),
        ({"versions": {"crit": ("v",)}}, "versions"),
        ({"versions": [1]}, "versions"),
    ],
)
def test_iter_review_validates_eagerly(kwargs: dict[str, Any], match: str) -> None:
    params: dict[str, Any] = {"verdict": sc.REFUTED}
    params.update(kwargs)
    verdict = params.pop("verdict")
    with pytest.raises(ValueError, match=match):
        sc.iter_review(_BrokenEngine(), verdict, **params)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("precap_status", "versions", "match"),
    [
        (123, sc.DEFAULT_VERSIONS, "precap_status"),
        (True, sc.DEFAULT_VERSIONS, "precap_status"),
        (["strong"], sc.DEFAULT_VERSIONS, "precap_status"),
        (None, 1, "versions"),
        (None, "ab", "versions"),
        (None, ("v",), "versions"),
        (None, ("v", ""), "versions"),
        (None, None, "versions"),
    ],
)
def test_prompt_version_for_validates_inputs(precap_status: Any, versions: Any, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        sc.prompt_version_for(precap_status, versions)


def test_prompt_version_for_valid_inputs() -> None:
    assert sc.prompt_version_for(None) == sc.PROMPT_VERSION
    assert sc.prompt_version_for("") == sc.PROMPT_VERSION
    assert sc.prompt_version_for("strong") == sc.PRECAP_PROMPT_VERSION
    assert sc.prompt_version_for(None, sc.DEFINED_VERSIONS) == sc.DEFINED_PROMPT_VERSION
    assert sc.prompt_version_for("strong", sc.DEFINED_VERSIONS) == sc.PRECAP_DEFINED_PROMPT_VERSION


@pytest.mark.parametrize("bad_model", [None, 123, b"gpt-4", ["gpt-4"]])
def test_model_family_validates_str(bad_model: Any) -> None:
    with pytest.raises(ValueError, match="model"):
        sc.model_family(bad_model)


def test_model_family_preserves_empty_string() -> None:
    assert sc.model_family("") == ""
    assert sc.model_family("   ") == ""
