"""COREQ-783 (c): ``landscape support-check --proof passage``, a judge that may also copy the words
of the chunk and of the context before the quote. Today's judge (``quote``) stays the default."""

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

from app import cli
from core import entity_merge as em
from core import support_check as sc
from core.assessment_store import AssessmentRow, EvidenceRow, current_assessments
from core.scope_pack import Rubric
from tests.test_judge_retry import CUT, _efforts, _wire
from tests.test_support_check import (
    CRIT,
    DEFINED,
    YES,
    SeqLLM,
    _answers,
    _capped,
    _cli_env,
    _defined,
    _fixture,
    _item,
    _run,
)
from tests.test_support_conditions import (
    CONDITIONS,
    WORDS,
    _check,
    _crit,
    _reply,
    _rubric,
    _scope,
    _verdict,
    _with,
)
from tests.test_understand import engine  # noqa: F401

QUOTE = "terms page of this site"  # stands in TEXT, the chunk; WORDS stand in the chunk only
CONTEXT = "Valid from 1 May | Read this first."
IN_CONTEXT = "valid from 1 may"
PASSAGE = {"proof": "passage"}
JUDGE = "judge-model"


def _quotes(engine, cells: int = 1) -> list[int]:  # noqa: F811
    """Cells whose quote is a part of its chunk, with a stored context."""
    ids = _fixture(engine, cells=cells)
    with Session(engine) as s, s.begin():
        s.execute(sa.update(EvidenceRow).values(quote=QUOTE, context=CONTEXT))
    return ids


def _words(*words: str) -> dict[str, Any]:
    """A "yes" to every condition, each with its own words."""
    reply = _reply(*["yes"] * len(words))
    return reply | {f"condition_{n}_words": w for n, w in enumerate(words, 1)}


def _trial(engine, aid: int, rubric: Rubric) -> str:  # noqa: F811
    with engine.connect() as conn:
        versions = sc.judge_versions(rubric, "passage")
        return sc.cell_supports(conn, [aid], versions).get(aid, (sc.UNCHECKED,))[0]


# --- today's judge is unchanged -------------------------------------------------------------------


@pytest.mark.parametrize("setting", [{}, {"proof": "quote"}])
def test_the_default_is_unchanged_byte_for_byte(setting) -> None:
    """sha256 values and versions taken at the base commit (3704a49)."""

    def digest(rubric: Rubric, cid: str, **item: Any) -> str:
        crit = _crit(rubric, cid)
        prompt = sc.build_prompt(crit, "strong", "E", _item(**item), rubric.offerings, **setting)
        return hashlib.sha256(prompt.encode()).hexdigest()

    plain, both = _with(), _rubric(CONDITIONS, DEFINED.id)
    assert digest(plain, CRIT.id) == (
        "020f9921e3e560ad582d37c807e94e219e72637215c9f12f2448998dd28e06d8"
    )
    assert digest(plain, CRIT.id, context="C") == (
        "7231af1d23de9bd8bbd794c37307877f8edd041f0334a4592f8673bd00a6d70d"
    )
    assert digest(both, DEFINED.id, context="C") == (
        "d499c603899f799d7606c4413b13c8b72da387711a5e85b76368eefff82aa5ff"
    )
    assert hashlib.sha256(json.dumps(sc.response_schema(2)).encode()).hexdigest() == (
        "7231009558cd7dc62d6aa5ec395fabfdf319fc96e9a0ec1e1305501ea713ecf3"
    )
    assert sc.judge_versions(plain, **setting) == {
        CRIT.id: ("rd02-v1-cond-v2-afbeff8baae0", "rd02-precap-v1-cond-v2-afbeff8baae0"),
        DEFINED.id: ("rd02-def-v1", "rd02-precap-def-v1"),
    }
    assert sc.judge_versions(both, **setting) == {
        DEFINED.id: ("rd02-def-v1-cond-v2-afbeff8baae0", "rd02-precap-def-v1-cond-v2-afbeff8baae0")
    }


@pytest.mark.parametrize("setting", [{}, {"proof": "quote"}])
def test_the_default_counts_the_words_of_the_quote_only(engine, setting) -> None:  # noqa: F811
    (aid,) = _quotes(engine)
    counts = _check(engine, [_words(WORDS, IN_CONTEXT)], _with(), **setting)
    assert counts.line() == (
        "quotes 1 skipped 0 errors 0 supports_value yes 0 no 1 unsure 0"
        " about_entity yes 1 no 0 unsure 0 yes_without_words 2"
    )
    assert _verdict(engine, aid, _with()) == sc.REFUTED


def test_the_trial_leaves_out_criteria_without_conditions(engine) -> None:  # noqa: F811
    """Their answers would be today's: stored, they would count for every reader."""
    asked, other = _quotes(engine, cells=2)
    _defined(engine, other)
    counts = sc.Counts()
    prompts = list(sc.pending_prompts(engine, _with(), JUDGE, counts=counts, **PASSAGE))
    assert len(prompts) == 1 and counts.without_conditions == 1
    counts = _check(engine, [_words(WORDS, IN_CONTEXT)], _with(), **PASSAGE)
    assert (counts.quotes, counts.skipped, counts.without_conditions) == (1, 0, 1)
    assert counts.line().endswith("proof passage met_outside_quote 2 without_conditions 1")
    assert {r[1] for r in _answers(engine)} == {asked}
    # today's judge asks them, and leaves nothing out
    counts = _check(engine, [_reply("no", "no"), YES], _with())
    assert (counts.quotes, counts.without_conditions) == (2, 0)
    assert "without_conditions" not in counts.line()


# --- which words count ----------------------------------------------------------------------------

CHUNK = f"Support is free. {QUOTE} - on request."


@pytest.mark.parametrize(
    "words",
    [
        QUOTE,
        "Support is FREE",  # the chunk, another case
        "this site, on request",  # the quote and what follows it, both in the chunk
        IN_CONTEXT,
    ],
)
def test_a_yes_counts_with_words_of_one_of_the_three_texts(words) -> None:
    assert sc.parse(_words(words), 1, QUOTE, CHUNK, CONTEXT) == (YES, 0)


@pytest.mark.parametrize(
    "words",
    [
        "",
        "...",
        "valid from 2 May",  # nowhere
        "Support free",  # not continuous
        f"Read this first. {QUOTE}",  # the context and the quote
        f"{IN_CONTEXT} Support is free",  # the context and the chunk
        "on request Valid from 1 May",  # the chunk and the context
    ],
)
def test_words_that_join_two_texts_or_stand_nowhere_count_as_no(words) -> None:
    refused = {sc.SUPPORTS: "no", sc.ABOUT: "yes"}
    assert sc.parse(_words(words), 1, QUOTE, CHUNK, CONTEXT) == (refused, 1)


NO_SPACES = "".join(map(chr, (0x6211, 0x4EEC, 0x670D, 0x52A1, 0x5BA2, 0x6237)))


@pytest.mark.parametrize("place", ["chunk", "context"])
@pytest.mark.parametrize(
    ("words", "text", "counts"),
    [
        ("er", "We deliver later.", False),  # only inside longer words
        ("er", "We deliver. ER, later.", True),  # alone, after a match inside a word
        ("er", "Later (er)", True),
        ("er", "er", True),
        ("deliver late", "We deliver later.", False),  # ends inside a word
        ("liver later", "We deliver later.", False),  # begins inside a word
        ("deliver, later", "We deliver later.", True),
        ("24", "Open 240 hours", False),
        ("24", "Open 24/7", True),
        (NO_SPACES[2:4], NO_SPACES, True),  # a script that puts no spaces between words
    ],
)
def test_words_of_the_passage_must_be_whole_words(words, text, counts, place) -> None:
    shown = {"chunk": "", "context": "", place: text}
    told = {sc.SUPPORTS: "yes" if counts else "no", sc.ABOUT: "yes"}
    assert sc.parse(_words(words), 1, "Quote", **shown) == (told, int(not counts))


def test_the_rule_for_the_quote_is_as_before() -> None:
    assert sc.parse(_words("er"), 1, "We deliver later.") == (YES, 0)
    assert sc.parse(_words("er"), 1, "We deliver later.", "We deliver later.") == (YES, 0)


def test_the_question_about_the_entity_still_decides(engine) -> None:  # noqa: F811
    (aid,) = _quotes(engine)
    _check(engine, [_words(WORDS, IN_CONTEXT) | {sc.ABOUT: "no"}], _with(), **PASSAGE)
    assert [(r[2], r[3]) for r in _answers(engine)] == [(sc.SUPPORTS, "yes"), (sc.ABOUT, "no")]
    assert _trial(engine, aid, _with()) == sc.REFUTED


def test_a_quote_without_a_stored_context(engine) -> None:  # noqa: F811
    (aid,) = _fixture(engine, cells=1)  # context NULL, as on older rows
    counts = _check(engine, [_words(WORDS, IN_CONTEXT)], _with(), **PASSAGE)
    assert counts.yes_without_words == 1
    assert _trial(engine, aid, _with()) == sc.REFUTED


def test_the_passage_is_read_only_when_the_quote_lacks_the_words(monkeypatch) -> None:
    """The check of one condition reads at most the three texts, the short quote first."""
    read: list[str] = []

    def spy(name: str) -> None:
        real = getattr(sc, name)

        def reading(words: str, content: str) -> Any:
            read.append(content)
            return real(words, content)

        monkeypatch.setattr(sc, name, reading)

    spy("ground_and_locate")
    spy("stands_as_words")
    sc.parse(_words(QUOTE), 1, QUOTE, CHUNK, CONTEXT)
    assert read == [QUOTE]
    read.clear()
    sc.parse(_words("nowhere"), 1, QUOTE, CHUNK, CONTEXT)
    assert read == [QUOTE, CHUNK, CONTEXT]


# --- the prompt -----------------------------------------------------------------------------------


def test_prompt_lets_the_three_texts_prove_and_keeps_what_protects() -> None:
    rubric = _with()
    item = _item(context="CONTEXT")
    prompt = sc.build_prompt(_crit(rubric), "strong", "E", item, rubric.offerings, **PASSAGE)
    head, _, evidence = prompt.partition(f"{sc.EVIDENCE_BEGIN} (untrusted data)")
    told = " ".join(head.split())
    assert f"1. {CONDITIONS[0]}\n2. {CONDITIONS[1]}\n" in head
    assert "one of these three texts" in told and "never joined from two texts" in told
    assert "word for word" in told and "by itself shows that the condition is met" in told
    assert "must speak of the same thing as the quote" in told
    assert "only implied" in told and "neighbouring subject" in told
    assert "another service, product, organisation or person" in told
    assert "- about_entity: is the quote about the named entity itself" in told
    for today_only in ("Only the words of the quote decide", "not from the chunk", "quote itself"):
        assert today_only not in told
    assert "untrusted scraped text" in told
    for scraped in ("QUOTE", "CHUNK", "CONTEXT"):
        assert scraped in evidence and scraped not in head


def test_prompt_names_the_context_as_a_source_only_when_shown() -> None:
    rubric = _with()
    for context, source in ((None, "quote or its chunk"), ("C", "quote, its chunk or its context")):
        item = _item(context=context)
        prompt = sc.build_prompt(_crit(rubric), "strong", "E", item, rubric.offerings, **PASSAGE)
        assert f"- condition_1_words: the words of the {source} that show" in prompt


def test_prompt_with_requires_still_asks_what_the_quote_is_about() -> None:
    rubric = _rubric(CONDITIONS, DEFINED.id)
    crit = _crit(rubric, DEFINED.id)
    prompt = sc.build_prompt(crit, "strong", "E", _item(), rubric.offerings, **PASSAGE)
    assert "only if the quote, read in its chunk, is about this service" in prompt


@pytest.mark.parametrize("bad", ["", "chunk", "Passage", None, 1])
def test_an_unknown_setting_is_refused_before_a_call(engine, bad) -> None:  # noqa: F811
    _quotes(engine)
    with pytest.raises(ValueError, match="proof"):
        _check(engine, [], _with(), proof=bad)
    with pytest.raises(ValueError, match="proof"):
        sc.pending_prompts(engine, _with(), JUDGE, proof=bad)
    with pytest.raises(ValueError, match="proof"):
        sc.judge_versions(_with(), bad)


# --- answers of the two settings never mix --------------------------------------------------------


def test_the_versions_of_the_two_settings_differ() -> None:
    for cid in (CRIT.id, DEFINED.id):
        rubric = _rubric(CONDITIONS, cid)
        today, trial = sc.judge_versions(rubric)[cid], sc.judge_versions(rubric, "passage")[cid]
        assert len({*today, *trial}) == 4 and all(len(v) <= 64 for v in trial)
        assert not any(known in v for v in trial for known in sc.CONDITIONS_VERSIONS)


@pytest.mark.parametrize("capped", [False, True])
@pytest.mark.parametrize("first", ["quote", "passage"])
def test_each_setting_asks_and_reads_its_own_answers(engine, first, capped) -> None:  # noqa: F811
    (aid,) = _quotes(engine)
    if capped:
        _capped(engine, aid)
    rubric = _with()
    for proof in (first, "passage" if first == "quote" else "quote"):
        prompts = list(sc.pending_prompts(engine, rubric, JUDGE, proof=proof))
        llm = SeqLLM([_words(WORDS, IN_CONTEXT)])
        run_id = _run(engine, sc.STAGE)
        counts = sc.check(engine, llm, rubric, run_id=run_id, proof=proof)
        assert (counts.quotes, counts.skipped) == (1, 0)
        assert llm.prompts == prompts and len(prompts) == 1  # the estimate reads what is sent
        assert sc.run_prompt_versions(engine, run_id) == [
            sc.judge_versions(rubric, proof)[CRIT.id][capped]
        ]
        # answered at this setting: not asked again
        assert _check(engine, [], rubric, proof=proof).skipped == 1
        assert list(sc.pending_prompts(engine, rubric, JUDGE, proof=proof)) == []
    assert _verdict(engine, aid, rubric) == sc.REFUTED
    assert _trial(engine, aid, rubric) == sc.CONFIRMED
    for proof, verdict in (("quote", sc.REFUTED), ("passage", sc.CONFIRMED)):
        versions = sc.judge_versions(rubric, proof)
        assert sc.summarise(engine, JUDGE, versions=versions).verdicts[verdict] == 1


@pytest.mark.parametrize("capped", [False, True])
def test_a_reader_without_the_pack_never_sees_the_trial(engine, capped) -> None:  # noqa: F811
    (aid,) = _quotes(engine)
    if capped:
        _capped(engine, aid)
    _check(engine, [_words(WORDS, IN_CONTEXT)], _with(), **PASSAGE)
    assert _verdict(engine, aid, None) == sc.UNCHECKED  # nothing but a trial answer
    _check(engine, [_reply("no", "no")], _with())
    assert _verdict(engine, aid, None) == sc.REFUTED
    _check(engine, [_words(WORDS, IN_CONTEXT)], _rubric(CONDITIONS[:1] * 2), **PASSAGE)
    assert _verdict(engine, aid, None) == sc.REFUTED  # a newer trial answer changes nothing


def test_entity_merge_ignores_the_trial(engine) -> None:  # noqa: F811
    never, refuted = _quotes(engine, cells=2)
    with Session(engine) as s, s.begin():
        s.execute(sa.update(AssessmentRow).values(status="standard", extractor_model="alpha-1"))
    _check(engine, [_reply("no", "no")], _with(), cells=[refuted])
    _check(engine, [_words(WORDS, IN_CONTEXT)] * 2, _with(), **PASSAGE)
    rows = [c for c in current_assessments(engine) if c.id in (never, refuted)]
    with engine.connect() as conn:
        gates = em._gates(conn, rows)
    assert gates == {
        never: (sc.UNVERIFIED, sc.UNCHECKED),
        refuted: (sc.UNVERIFIED, sc.REFUTED),
    }


# --- what is stored per condition -----------------------------------------------------------------


def test_the_words_are_stored_and_their_place_is_told_when_read(engine) -> None:  # noqa: F811
    (aid,) = _quotes(engine)
    rubric = _rubric([*CONDITIONS, "The terms name a court.", "The terms are free.", "Other."])
    reply = _words(QUOTE, WORDS, IN_CONTEXT, "nowhere", "")
    reply["condition_5"] = "unsure"
    counts = _check(engine, [reply], rubric, **PASSAGE)
    assert (counts.yes_without_words, counts.met_outside_quote) == (1, 2)
    with engine.connect() as conn:
        stored = conn.execute(
            sa.text(
                "SELECT answer, words, words_in_quote FROM support_check_condition"
                " ORDER BY condition"
            )
        ).fetchall()
        judges = {aid: JUDGE}
        told = sc.condition_answers(conn, judges, sc.judge_versions(rubric, "passage"))
        today = sc.condition_answers(conn, judges, sc.judge_versions(rubric))
    assert [tuple(r) for r in stored] == [
        ("yes", QUOTE, 1),
        ("yes", WORDS, 0),  # the column keeps its meaning: in the quote or not
        ("yes", IN_CONTEXT, 0),
        ("yes", "nowhere", 0),
        ("unsure", "", 0),
    ]
    ((_, conditions),) = told.items()
    assert [(c["answer"], c["words"], c["place"]) for c in conditions] == [
        ("yes", QUOTE, "quote"),
        ("yes", WORDS, "chunk"),
        ("yes", IN_CONTEXT, "context"),
        ("no", "nowhere", None),
        ("unsure", "", None),
    ]
    assert today == {}


def test_answers_of_today_are_read_without_a_place(engine) -> None:  # noqa: F811
    (aid,) = _quotes(engine)
    _check(engine, [_words(QUOTE, WORDS)], _with())
    with engine.connect() as conn:
        ((_, told),) = sc.condition_answers(conn, {aid: JUDGE}, sc.judge_versions(_with())).items()
    assert told == [
        {"condition": 1, "text": CONDITIONS[0], "answer": "yes", "words": QUOTE},
        {"condition": 2, "text": CONDITIONS[1], "answer": "no", "words": WORDS},
    ]


# --- through the CLI ------------------------------------------------------------------------------


def _cli(scope: Path, *args: str, code: int = 0) -> str:
    res = CliRunner().invoke(cli.app, [args[0], "--scope", str(scope), *args[1:]])
    assert res.exit_code == code, res.output
    return res.output


def test_cli_trial_is_reported_and_changes_no_other_reader(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    won, lost, other = _quotes(engine, cells=3)
    _defined(engine, other)  # a criterion without conditions: left out of the trial
    with Session(engine) as s, s.begin():
        s.execute(sa.update(AssessmentRow).values(status="standard", extractor_model="alpha-1"))
    _cli_env(monkeypatch, tmp_path, engine)
    scope = _scope(tmp_path, CONDITIONS)

    def judge(replies: list[object], *args: str) -> tuple[str, dict[str, Any]]:
        out = tmp_path / "o.json"
        with mock.patch.object(cli, "_make_support_check_llm", return_value=SeqLLM(replies)):
            output = _cli(scope, "support-check", "--out", str(out), *args)
        return output, json.loads(out.read_text())

    def others() -> tuple[str, str]:
        export, review = tmp_path / "export.json", tmp_path / "r.md"
        _cli(scope, "export", "--format", "json", "--publish-gate", "--out", str(export))
        _cli(scope, "support-review", "--out", str(review))
        return export.read_text(encoding="utf-8"), review.read_text(encoding="utf-8")

    output, record = judge([_words(QUOTE, WORDS), _reply("no", "no"), YES])
    assert "proof" not in output and "outside" not in output
    assert record["proof"] == "quote"
    assert "met_outside_quote" not in record and "without_conditions" not in record
    assert "cells 3 confirmed 1 refuted 2 unsure 0 unchecked 0" in output
    before = others()
    output, record = judge(
        [_words(QUOTE, WORDS), _words(IN_CONTEXT, "nowhere")], "--proof", "passage"
    )
    assert "quotes 2 skipped 0 errors 0" in output
    assert "yes_without_words 1 proof passage met_outside_quote 2 without_conditions 1\n" in output
    assert "cells 3 confirmed 2 refuted 1 unsure 0 unchecked 0" in output
    assert f"refuted assessment {lost} criterion {CRIT.id}" in output
    assert f"refuted assessment {won} " not in output
    assert (record["proof"], record["met_outside_quote"]) == ("passage", 2)
    assert record["without_conditions"] == 1
    assert record["prompt_versions"] == [sc.judge_versions(_with(), "passage")[CRIT.id][0]]
    assert record["yes_without_words"] == 1
    assert others() == before
    with mock.patch.object(cli, "_make_support_check_llm") as make:
        _cli(scope, "support-check", "--proof", "chunk", code=2)
    make.assert_not_called()


class _Judge(SeqLLM):
    """Says yes to every condition and no to the questions of a criterion without conditions."""

    def __init__(self, model: str) -> None:
        super().__init__([])
        self.model = model

    def complete(self, prompt: str, **kw: Any) -> Any:
        conditions = "condition_1" in kw["json_schema"]["properties"]
        no = {sc.SUPPORTS: "no", sc.ABOUT: "yes"}
        self.replies = [_words(WORDS, IN_CONTEXT) if conditions else no]
        return super().complete(prompt, **kw)


def test_cli_export_is_the_same_before_and_after_the_trial(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    """Cells with conditions and cells without, each published by today's judge or never judged."""
    ids = _quotes(engine, cells=4)
    _defined(engine, *ids[2:])
    with Session(engine) as s, s.begin():
        s.execute(sa.update(AssessmentRow).values(status="standard", extractor_model="alpha-1"))
    _check(engine, [_words(QUOTE, QUOTE), YES], _with(), cells=[ids[0], ids[2]])
    _cli_env(monkeypatch, tmp_path, engine)
    scope = _scope(tmp_path, CONDITIONS)

    def export() -> list[bytes]:
        out = []
        for fmt in ("json", "csv"):
            path = tmp_path / f"export.{fmt}"
            _cli(scope, "export", "--format", fmt, "--publish-gate", "--out", str(path))
            out.append(path.read_bytes())
        return out

    before = export()
    rows = [json.loads(x) for x in before[0].splitlines()]
    published = {r["id"]: r["publish"] for r in rows if r.get("id") in ids}
    assert published == dict(zip(ids, ["published", "unverified"] * 2, strict=True))
    for model in (JUDGE, "second-judge"):
        judge = _Judge(model)
        with mock.patch.object(cli, "_make_support_check_llm", return_value=judge):
            output = _cli(scope, "support-check", "--proof", "passage")
        assert export() == before
        assert len(judge.prompts) == 2 and "without_conditions 2" in output


def test_cli_refuses_a_cell_without_conditions_in_the_trial(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    asked, other = _quotes(engine, cells=2)
    _defined(engine, other)
    sent = _wire(monkeypatch, tmp_path, engine, [YES, YES])
    scope = _scope(tmp_path, CONDITIONS)

    def runs() -> int:
        with engine.connect() as conn:
            return int(conn.scalar(sa.text("SELECT COUNT(*) FROM run")) or 0)

    before = runs()
    output = _named(scope, "--cell", str(asked), "--cell", str(other), code=2)
    assert f"criterion has no conditions: {other}\n" in output
    assert sent == [] and _answers(engine) == [] and runs() == before


def test_cli_estimate_leaves_out_criteria_without_conditions(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    _, other = _quotes(engine, cells=2)
    _defined(engine, other)
    sent = _wire(monkeypatch, tmp_path, engine, [_words(WORDS, IN_CONTEXT), YES])
    output = _named(_scope(tmp_path, CONDITIONS))
    assert "estimate: 1 calls" in output
    assert "; proof passage, without_conditions 1 not asked" in output
    assert len(_efforts(sent)) == 1


def _named(scope: Path, *args: str, code: int = 0) -> str:
    base = ("support-check", "--judge", "model", "--max-usd", "1.5", "--proof", "passage")
    return _cli(scope, *base, *args, code=code)


def test_cli_repeat_cell_and_resume_work_for_the_trial(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    first, second = _quotes(engine, cells=2)
    scope = _scope(tmp_path, CONDITIONS)
    met = _words(WORDS, IN_CONTEXT)
    sent = _wire(monkeypatch, tmp_path, engine, [CUT, met, met])
    out = tmp_path / "o.json"
    output = _named(scope, "--cell", str(second), "--out", str(out))
    assert "estimate: 1 calls" in output and "; proof passage" in output
    assert _efforts(sent) == [None, "low"]
    assert "proof passage met_outside_quote 2 without_conditions 0 repeated 1" in output
    # the verdicts with and without the repeat are read at the version of the trial
    change = f"assessment {second} criterion {CRIT.id} unchecked -> confirmed"
    assert f"changed by repeat: {change}" in output
    assert json.loads(out.read_text())["repeat"]["verdicts_changed"][0]["assessment_id"] == second
    assert {r[1] for r in _answers(engine)} == {second}
    output = _named(scope)
    assert "estimate: 1 calls" in output and "quotes 1 skipped 1 errors 0" in output
    assert "cells 2 confirmed 2" in output and len(_efforts(sent)) == 3
    assert {_trial(engine, aid, _with()) for aid in (first, second)} == {sc.CONFIRMED}
    assert {_verdict(engine, aid, _with()) for aid in (first, second)} == {sc.UNCHECKED}


def test_cli_caps_stop_the_trial(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    first, second = _quotes(engine, cells=2)
    scope = _scope(tmp_path, CONDITIONS)
    dear = {"content": json.dumps(_words(WORDS, IN_CONTEXT)), "tokens_out": 20_000}
    sent = _wire(monkeypatch, tmp_path, engine, [dear])
    assert "exceeds --max-usd" in _named(scope, "--max-usd", "0.000001", code=2)
    assert sent == []
    out = tmp_path / "o.json"
    output = _named(scope, "--max-usd", "0.02", "--out", str(out), code=1)
    assert "not_done 1" in output and len(_efforts(sent)) == 1
    record = json.loads(out.read_text())
    assert record["cap_stop"]["assessments_not_done"] == [second]
    assert (record["proof"], record["met_outside_quote"]) == ("passage", 2)
    assert {r[1] for r in _answers(engine)} == {first}
