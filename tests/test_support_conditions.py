"""TOPICQ-779: ``landscape support-check`` judges each condition of a criterion's rule separately.

QUOTE-780: a "yes" counts only with words that stand in the judged quote."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
import yaml
from pydantic import ValidationError
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core import entity_merge as em
from core import support_check as sc
from core.assessment_store import AssessmentRow, EvidenceRow, current_assessments
from core.scope_pack import Criterion, Rubric, load_scope_pack
from tests.test_support_check import (
    CRIT,
    DEFINED,
    OFFERING,
    RUBRIC,
    TEXT,
    YES,
    SeqLLM,
    _answers,
    _capped,
    _cli_env,
    _defined,
    _fixture,
    _item,
    _old,
    _run,
)
from tests.test_understand import EXAMPLE_SCOPE, engine, seed  # noqa: F401

CONDITIONS = ["The terms are published in full.", "The terms carry a date."]
REWORDED = [CONDITIONS[0], "The terms carry a date of issue."]
WORDS = "general terms are published"  # stands in TEXT, the quote of every fixture cell
NOT_IN_QUOTE = "dated 1 March"


def _rubric(conditions: list[Any], cid: str = CRIT.id) -> Rubric:
    """The example rubric with ``conditions`` on one criterion."""
    data = RUBRIC.model_dump(mode="json")
    for topic in data["topics"]:
        for c in topic["criteria"]:
            if c["id"] == cid:
                c["conditions"] = conditions
    return Rubric.model_validate(data)


def _crit(rubric: Rubric, cid: str = CRIT.id) -> Criterion:
    return next(c for t in rubric.topics for c in t.criteria if c.id == cid)


def _with() -> Rubric:
    return _rubric(CONDITIONS)


def _reply(*conditions: str, about: str = "yes", words: str = WORDS) -> dict[str, Any]:
    """A reply that copies ``words`` for every "yes"."""
    out: dict[str, Any] = {}
    for n, answer in enumerate(conditions, 1):
        out[f"condition_{n}_words"] = words if answer == "yes" else ""
        out[f"condition_{n}"] = answer
    return {**out, sc.ABOUT: about}


def _v1(version: str) -> str:
    """The version the same answers had before the judge copied words."""
    assert version.count("-cond-v2-") == 1
    return version.replace("-cond-v2-", "-cond-v1-")


def _check(engine, replies: list[object], rubric: Rubric, **kw: Any) -> sc.Counts:  # noqa: F811
    return sc.check(engine, SeqLLM(replies), rubric, run_id=_run(engine, sc.STAGE), **kw)


def _verdict(engine, aid: int, rubric: Rubric | None) -> str:  # noqa: F811
    versions = None if rubric is None else sc.judge_versions(rubric)
    with engine.connect() as conn:
        return sc.cell_supports(conn, [aid], versions).get(aid, (sc.UNCHECKED,))[0]


# --- the pack field -----------------------------------------------------------------------------


def test_conditions_stay_out_of_canonical_json_and_criterion_hash() -> None:
    changed = _crit(_with())
    assert CRIT.conditions == [] and changed.conditions == CONDITIONS
    assert changed.canonical_json() == CRIT.canonical_json()
    assert changed.canonical_sha256() == CRIT.canonical_sha256()


def test_conditions_leave_the_assess_unit_hash_unchanged(engine) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", {"/terms": ["Some terms."]})
    pack = load_scope_pack(EXAMPLE_SCOPE)
    before = cli._assess_unit_hash(engine, pack, CRIT, eid, 5, 20, None, None)
    changed = pack.model_copy(update={"rubric": _with()})
    after = cli._assess_unit_hash(engine, changed, _crit(_with()), eid, 5, 20, None, None)
    assert after == before


@pytest.mark.parametrize(
    "bad", ["", "  ", "a\nb", "a\rb", f"a{chr(0x2028)}b", "a\n", 1, {"a": "b"}, None]
)
def test_condition_must_be_a_non_blank_single_line(bad: Any) -> None:
    with pytest.raises(ValidationError, match="conditions"):
        _rubric([bad])


# --- prompt, schema, versions -------------------------------------------------------------------


def test_prompt_lists_numbered_conditions_outside_the_untrusted_block() -> None:
    rubric = _with()
    prompt = sc.build_prompt(_crit(rubric), "strong", "E", _item(), rubric.offerings)
    head, _, evidence = prompt.partition(f"{sc.EVIDENCE_BEGIN} (untrusted data)")
    assert f"1. {CONDITIONS[0]}\n2. {CONDITIONS[1]}\n" in head
    assert "only implied" in head and "neighbouring subject" in head
    assert "condition_1" in head and "condition_2" in head and sc.ABOUT in head
    assert sc.SUPPORTS not in prompt  # not asked: code combines the answers
    assert "QUOTE" in evidence and CONDITIONS[0] not in evidence


def test_prompt_asks_for_the_words_of_the_quote_and_lets_only_them_decide() -> None:
    rubric = _with()
    prompt = sc.build_prompt(_crit(rubric), "strong", "E", _item(), rubric.offerings)
    head = " ".join(prompt.partition(sc.EVIDENCE_BEGIN)[0].split())
    assert "condition_1_words" in head and "condition_2_words" in head
    assert "shortest continuous stretch of the quote that by itself shows" in head
    assert "word for word" in head and "in the language of the quote" in head
    assert "not from the chunk or the context" in head
    assert "The chunk only tells who and what the quote is about." in head
    assert "read in its chunk" not in head  # it let the text around the quote decide


def test_schema_asks_one_answer_and_its_words_per_condition() -> None:
    schema: Any = sc.response_schema(2)
    keys = ["condition_1_words", "condition_1", "condition_2_words", "condition_2", sc.ABOUT]
    assert list(schema["properties"]) == keys and schema["required"] == keys
    assert schema["additionalProperties"] is False
    assert schema["properties"]["condition_1_words"] == {"type": "string"}
    assert schema["properties"]["condition_1"]["enum"] == list(sc.ANSWERS)


def test_criterion_without_conditions_is_unchanged_byte_for_byte() -> None:
    """sha256 values taken at the base commit (06aff11)."""

    def digest(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()

    plain = sc.build_prompt(CRIT, "strong", "E", _item(), RUBRIC.offerings)
    defined = sc.build_prompt(DEFINED, "strong", "E", _item(context="C"), RUBRIC.offerings)
    assert digest(plain) == "91e807010ff416d19995ece62e7a50cbb58526d31cb8ba958a3016feb686d669"
    assert digest(defined) == "669d947bc70832bd253329e1076cea01143eee7f61e92915b23b238dc1bd3483"
    assert digest(json.dumps(sc.response_schema())) == (
        "8e88a1893bfa28b4c02781b329c7bde763b83260d8c49a86c6790fc9c93f4a7c"
    )
    assert sc.judge_versions(RUBRIC) == {DEFINED.id: ("rd02-def-v1", "rd02-precap-def-v1")}
    assert sc.prompt_version_for(None) == "rd02-v1"
    assert sc.prompt_version_for("strong") == "rd02-precap-v1"


def test_versions_name_the_condition_text_and_keep_capped_apart() -> None:
    seen: set[str] = set()
    for conditions in (CONDITIONS, REWORDED, CONDITIONS[::-1], CONDITIONS[:1]):
        for cid in (CRIT.id, DEFINED.id):
            seen |= set(sc.judge_versions(_rubric(conditions, cid))[cid])
    assert len(seen) == 16  # condition text x requires or not x capped or not
    assert all(len(v) <= 64 for v in seen)


def test_requires_and_conditions_show_both() -> None:
    rubric = _rubric(CONDITIONS, DEFINED.id)
    prompt = sc.build_prompt(_crit(rubric, DEFINED.id), "strong", "E", _item(), rubric.offerings)
    assert f"What the service is: {OFFERING.definition}\n" in prompt
    assert f"1. {CONDITIONS[0]}\n" in prompt and "every part of the definition" in prompt
    # the definition says what the quote must be about; the conditions are met by its words
    assert "only if the quote, read in its chunk, is about this service" in prompt
    assert sc.SUPPORTS not in prompt


# --- combination and replies --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answers", "supports"),
    [
        (("yes", "yes"), "yes"),
        (("yes", "no"), "no"),
        (("no", "unsure"), "no"),
        (("unsure", "no"), "no"),
        (("yes", "unsure"), "unsure"),
        (("unsure", "unsure"), "unsure"),
    ],
)
@pytest.mark.parametrize("about", sc.ANSWERS)
def test_code_combines_the_condition_answers(answers, supports, about) -> None:
    combined = {sc.SUPPORTS: supports, sc.ABOUT: about}
    assert sc.parse(_reply(*answers, about=about), 2, TEXT) == (combined, 0)


QUOTE = "Response within 24 hours - guaranteed,\nalso on public holidays."


@pytest.mark.parametrize(
    "words",
    [
        "within 24 hours",
        QUOTE,
        "WITHIN 24 Hours",  # case
        "  hours -  guaranteed, also on ",  # spacing
        '"24 hours guaranteed also on"',  # punctuation
        f"24 hours {chr(0x2013)} guaranteed...",  # another dash, trailing dots
    ],
)
def test_a_yes_counts_with_words_that_stand_in_the_quote(words) -> None:
    assert sc.parse(_reply("yes", words=words), 1, QUOTE) == (YES, 0)


@pytest.mark.parametrize(
    "words",
    [
        "",
        " \n",
        "...",
        "-",  # stands in the quote, but is no word
        "_",
        "within 48 hours",
        "hours within 24 guaranteed, also on public holidays",  # its words in another order
        "Response within 24 hours also on public holidays",  # not continuous
        "They answer in one day",  # a paraphrase
    ],
)
def test_a_yes_without_words_of_the_quote_counts_as_no(words) -> None:
    refused = {sc.SUPPORTS: "no", sc.ABOUT: "yes"}
    assert sc.parse(_reply("yes", words=words), 1, QUOTE) == (refused, 1)
    assert sc.parse(_reply("yes", "unsure", words=words), 2, QUOTE) == (refused, 1)


@pytest.mark.parametrize("answer", ["no", "unsure"])
@pytest.mark.parametrize("words", ["within 24 hours", "within 48 hours"])
def test_words_given_without_a_yes_are_ignored(answer, words) -> None:
    reply = {**_reply(answer), "condition_1_words": words}
    assert sc.parse(reply, 1, QUOTE) == ({sc.SUPPORTS: answer, sc.ABOUT: "yes"}, 0)


def test_words_that_stand_only_in_the_chunk_do_not_count(engine) -> None:  # noqa: F811
    (aid,) = _fixture(engine, cells=1)
    with Session(engine) as s, s.begin():
        s.execute(sa.update(EvidenceRow).values(quote="terms page of this site"))
    counts = _check(engine, [_reply("yes", "yes")], _with())  # WORDS stand in the chunk, TEXT
    assert (counts.errors, counts.yes_without_words) == (0, 2)
    assert [(r[2], r[3]) for r in _answers(engine)] == [(sc.SUPPORTS, "no"), (sc.ABOUT, "yes")]
    assert _verdict(engine, aid, _with()) == sc.REFUTED


def test_count_line_names_the_yes_answers_without_words(engine) -> None:  # noqa: F811
    _fixture(engine, cells=3)
    half = {**_reply("yes", "yes"), "condition_2_words": NOT_IN_QUOTE}
    invalid = _reply("yes", "yes", about="maybe", words=NOT_IN_QUOTE)
    counts = _check(engine, [_reply("yes", "yes"), half, invalid], _with())
    assert counts.yes_without_words == 1
    assert counts.line() == (
        "quotes 3 skipped 0 errors 1 supports_value yes 1 no 1 unsure 0"
        " about_entity yes 2 no 0 unsure 0 yes_without_words 1"
    )


def test_count_line_is_unchanged_without_conditions(engine) -> None:  # noqa: F811
    _fixture(engine, cells=1)
    counts = _check(engine, [YES], RUBRIC)
    assert counts.yes_without_words is None
    assert counts.line() == (
        "quotes 1 skipped 0 errors 0 supports_value yes 1 no 0 unsure 0"
        " about_entity yes 1 no 0 unsure 0"
    )


@pytest.mark.parametrize(
    "reply",
    [
        None,
        "yes",
        YES,  # the answer to the prompt without conditions
        _reply("yes"),  # missing
        _reply("yes", "yes", "yes"),  # extra
        _reply("yes", "maybe"),
        {**_reply("yes"), "condition_2": True},
        {**_reply("yes", "yes"), sc.SUPPORTS: "yes"},
        {k: v for k, v in _reply("yes", "yes").items() if k != sc.ABOUT},
        {"condition_1": "yes", "condition_2": "yes", sc.ABOUT: "yes"},  # no words asked: v1
        {k: v for k, v in _reply("yes", "no").items() if k != "condition_2_words"},
        {**_reply("yes", "no"), "condition_2_words": None},  # not excused by the "no"
        {**_reply("yes", "yes"), "condition_1_words": [WORDS]},
        {**_reply("yes", "yes"), "condition_3_words": ""},
        _reply("no", "Yes"),  # a "no" does not excuse an invalid answer
    ],
)
def test_invalid_reply_is_an_error_and_stores_nothing(engine, reply) -> None:  # noqa: F811
    _fixture(engine, cells=1)
    counts = _check(engine, [reply], _with())
    assert (counts.quotes, counts.errors) == (1, 1)
    assert _answers(engine) == []


# --- which stored answers count -----------------------------------------------------------------


class SchemaLLM(SeqLLM):
    """Also records the schema of each call."""

    def __init__(self, replies: list[object]) -> None:
        super().__init__(replies)
        self.schemas: list[Any] = []

    def complete(self, prompt: str, **kw: Any) -> Any:
        self.schemas.append(kw["json_schema"])
        return super().complete(prompt, **kw)


def test_stores_the_two_questions_at_the_version_of_the_conditions(engine) -> None:  # noqa: F811
    plain, capped, other = _fixture(engine, cells=3)
    _capped(engine, capped)
    _defined(engine, other)  # no conditions, in the same run
    llm = SchemaLLM([_reply("yes", "no"), _reply("yes", "yes"), YES])
    run_id = _run(engine, sc.STAGE)
    counts = sc.check(engine, llm, _with(), run_id=run_id)
    assert llm.schemas == [sc.response_schema(2), sc.response_schema(2), sc.response_schema()]
    assert counts.answers[sc.SUPPORTS] == {"yes": 2, "no": 1, "unsure": 0}
    version, capped_version = sc.judge_versions(_with())[CRIT.id]
    assert [(r[1], r[2], r[3], r[5]) for r in _answers(engine)] == [
        (plain, sc.SUPPORTS, "no", version),
        (plain, sc.ABOUT, "yes", version),
        (capped, sc.SUPPORTS, "yes", capped_version),
        (capped, sc.ABOUT, "yes", capped_version),
        (other, sc.SUPPORTS, "yes", sc.DEFINED_PROMPT_VERSION),
        (other, sc.ABOUT, "yes", sc.DEFINED_PROMPT_VERSION),
    ]
    assert sc.run_prompt_versions(engine, run_id) == sorted(
        [version, capped_version, sc.DEFINED_PROMPT_VERSION]
    )


@pytest.mark.parametrize("capped", [False, True])
def test_old_answers_stop_counting_when_conditions_are_added_or_reworded(engine, capped) -> None:  # noqa: F811
    (aid,) = _fixture(engine, cells=1)
    if capped:
        _capped(engine, aid)
    _check(engine, [YES], RUBRIC)
    for rubric in (_with(), _rubric(REWORDED)):
        versions = sc.judge_versions(rubric)
        assert _verdict(engine, aid, rubric) == sc.UNCHECKED
        summary = sc.summarise(engine, "judge-model", versions=versions)
        assert summary.verdicts[sc.UNCHECKED] == 1
        assert list(sc.iter_review(engine, sc.CONFIRMED, versions=versions)) == []
        prompts = list(sc.pending_prompts(engine, rubric, "judge-model"))
        llm = SeqLLM([_reply("yes", "yes")])
        sc.check(engine, llm, rubric, run_id=_run(engine, sc.STAGE))
        assert llm.prompts == prompts and len(prompts) == 1  # the estimate reads what is sent
        assert rubric.topics[1].criteria[0].conditions[1] in prompts[0]
        assert _verdict(engine, aid, rubric) == sc.CONFIRMED
        review = sc.iter_review(engine, sc.CONFIRMED, versions=versions)
        assert [c.assessment_id for c in review] == [aid]
        # answered at the current version: not asked again
        assert _check(engine, [], rubric).skipped == 1
        assert list(sc.pending_prompts(engine, rubric, "judge-model")) == []
    assert _verdict(engine, aid, RUBRIC) == sc.CONFIRMED  # without conditions: the first answer


@pytest.mark.parametrize("capped", [False, True])
def test_reader_without_the_pack_never_mixes_answers(engine, capped) -> None:  # noqa: F811
    """Two quotes; every new run stops after the first, so an old answer could fill the gap."""
    (aid,) = _fixture(engine, cells=1)
    if capped:
        _capped(engine, aid)
    with Session(engine) as s, s.begin():
        cid = s.scalar(sa.select(EvidenceRow.chunk_id).where(EvidenceRow.assessment_id == aid))
        s.add(EvidenceRow(assessment_id=aid, chunk_id=cid, quote="second", grounded=True))
    _check(engine, [YES, YES], RUBRIC)
    assert _verdict(engine, aid, None) == sc.CONFIRMED
    _check(engine, [_reply("yes", "unsure")], _with(), limit=1)
    assert _verdict(engine, aid, None) == sc.UNSURE
    _check(engine, [_reply("no", "yes")], _rubric(REWORDED), limit=1)
    assert _verdict(engine, aid, None) == sc.REFUTED


@pytest.mark.parametrize("capped", [False, True])
def test_answers_given_without_words_no_longer_count(engine, capped) -> None:  # noqa: F811
    (aid,) = _fixture(engine, cells=1)
    if capped:
        _capped(engine, aid)
    rubric, versions = _with(), sc.judge_versions(_with())
    _old(engine, aid, YES, _v1(versions[CRIT.id][capped]))
    assert _verdict(engine, aid, rubric) == sc.UNCHECKED
    summary = sc.summarise(engine, "judge-model", versions=versions)
    assert summary.verdicts[sc.UNCHECKED] == 1
    assert list(sc.iter_review(engine, sc.CONFIRMED, versions=versions)) == []
    counts = _check(engine, [_reply("yes", "yes")], rubric)  # asked again
    assert (counts.quotes, counts.skipped) == (1, 0)
    assert _verdict(engine, aid, rubric) == sc.CONFIRMED


@pytest.mark.parametrize("capped", [False, True])
def test_reader_without_the_pack_knows_both_condition_versions(engine, capped) -> None:  # noqa: F811
    """Two quotes; the run with words stops after the first."""
    (aid,) = _fixture(engine, cells=1)
    if capped:
        _capped(engine, aid)
    with Session(engine) as s, s.begin():
        cid = s.scalar(sa.select(EvidenceRow.chunk_id).where(EvidenceRow.assessment_id == aid))
        s.add(EvidenceRow(assessment_id=aid, chunk_id=cid, quote="second", grounded=True))
    old = _v1(sc.judge_versions(_with())[CRIT.id][capped])
    _old(engine, aid, YES, old)
    assert _verdict(engine, aid, None) == sc.CONFIRMED  # v1 only
    _check(engine, [_reply("no", "yes")], _with(), limit=1)
    assert _verdict(engine, aid, None) == sc.REFUTED  # v1 does not fill in the second quote
    _old(engine, aid, YES, old)
    assert _verdict(engine, aid, None) == sc.CONFIRMED  # the newest answer decides


def test_reader_without_the_pack_keeps_capped_and_uncapped_apart(engine) -> None:  # noqa: F811
    (aid,) = _fixture(engine, cells=1)
    _check(engine, [_reply("yes", "yes")], _with())
    assert _verdict(engine, aid, None) == sc.CONFIRMED
    _capped(engine, aid)
    assert _verdict(engine, aid, None) == sc.UNCHECKED


def test_reader_without_the_pack_ignores_an_unknown_version(engine) -> None:  # noqa: F811
    (aid,) = _fixture(engine, cells=1)
    _check(engine, [YES], RUBRIC)
    _old(engine, aid, {sc.SUPPORTS: "no", sc.ABOUT: "no"}, "other-v1")
    assert _verdict(engine, aid, None) == sc.CONFIRMED


def test_entity_merge_gates_on_the_answers_to_the_conditions(engine) -> None:  # noqa: F811
    source, target = _fixture(engine, cells=2)
    with Session(engine) as s, s.begin():
        s.execute(sa.update(AssessmentRow).values(status="standard", extractor_model="alpha-1"))
    _check(engine, [YES, YES], RUBRIC)
    _check(engine, [_reply("yes", "no"), _reply("yes", "yes")], _with())
    rows = [c for c in current_assessments(engine) if c.id in (source, target)]
    with engine.connect() as conn:
        gates = em._gates(conn, rows)
    assert gates == {source: (sc.UNVERIFIED, sc.REFUTED), target: (sc.PUBLISHED, None)}


# --- through the CLI ----------------------------------------------------------------------------


def _scope(tmp_path: Path, conditions: list[str]) -> Path:
    scope = tmp_path / "_example"
    if not scope.exists():
        shutil.copytree(EXAMPLE_SCOPE, scope)
    path = scope / "rubric.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    for topic in data["topics"]:
        for c in topic["criteria"]:
            if c["id"] == CRIT.id:
                c["conditions"] = conditions
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return scope


def test_cli_support_check_review_and_export(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    confirmed, refuted, other = _fixture(engine, cells=3)
    _defined(engine, other)  # a criterion without conditions in the same run
    with Session(engine) as s, s.begin():
        s.execute(sa.update(AssessmentRow).values(status="standard", extractor_model="alpha-1"))
    _cli_env(monkeypatch, tmp_path, engine)
    _check(engine, [YES] * 3, RUBRIC)
    version = sc.judge_versions(_with())[CRIT.id][0]
    _old(engine, confirmed, YES, _v1(version))
    scope = _scope(tmp_path, CONDITIONS)

    def run(*args: str) -> str:
        res = CliRunner().invoke(cli.app, [args[0], "--scope", str(scope), *args[1:]])
        assert res.exit_code == 0, res.output
        return res.output

    def published() -> dict[int, tuple[str, str]]:
        out = tmp_path / "export.json"
        run("export", "--format", "json", "--publish-gate", "--out", str(out))
        rows = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
        return {
            r["id"]: (r["support"], r["publish"])
            for r in rows
            if r.get("id") in (confirmed, refuted, other)
        }

    unchecked, yes = ("unchecked", "unverified"), ("confirmed", "published")
    assert published() == {confirmed: unchecked, refuted: unchecked, other: yes}
    record = tmp_path / "o.json"
    # the second quote does not hold the words copied for its second condition
    without = {**_reply("yes", "yes"), "condition_2_words": NOT_IN_QUOTE}
    llm = SeqLLM([_reply("yes", "yes"), without])
    with mock.patch.object(cli, "_make_support_check_llm", return_value=llm):
        output = run("support-check", "--out", str(record))
    assert "quotes 2 skipped 1 errors 0" in output
    assert "about_entity yes 2 no 0 unsure 0 yes_without_words 1\n" in output
    assert "cells 3 confirmed 2 refuted 1 unsure 0 unchecked 0" in output
    assert f"refuted assessment {refuted} criterion {CRIT.id}" in output
    written = json.loads(record.read_text())
    assert written["prompt_versions"] == [version] and written["yes_without_words"] == 1
    assert published() == {confirmed: yes, refuted: ("refuted", "unverified"), other: yes}
    review = ("support-review", "--out", str(tmp_path / "r.md"))
    assert "cells 1 verdict refuted" in run(*review)
    _scope(tmp_path, REWORDED)
    assert published() == {confirmed: unchecked, refuted: unchecked, other: yes}
    assert "cells 0 verdict refuted" in run(*review)


def test_cli_output_is_unchanged_without_conditions(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    _fixture(engine, cells=1)
    _cli_env(monkeypatch, tmp_path, engine)
    record = tmp_path / "o.json"
    with mock.patch.object(cli, "_make_support_check_llm", return_value=SeqLLM([YES])):
        res = CliRunner().invoke(
            cli.app, ["support-check", "--scope", str(EXAMPLE_SCOPE), "--out", str(record)]
        )
    assert res.exit_code == 0, res.output
    assert "yes_without_words" not in res.output
    assert "yes_without_words" not in json.loads(record.read_text())
