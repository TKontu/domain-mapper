"""PARTLY-781: the judge's answer and the copied words per condition are kept and exported."""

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

from app import cli, review_server
from core import cell_flag
from core import support_check as sc
from core.assessment_store import EvidenceRow
from core.entity_store import Entity
from core.migrate import migrate_additive
from core.scope_pack import Rubric
from tests.test_support_check import (
    CRIT,
    RUBRIC,
    TEXT,
    YES,
    SeqLLM,
    _answers,
    _capped,
    _cli_env,
    _defined,
    _fixture,
    _run,
)
from tests.test_support_conditions import (
    CONDITIONS,
    NOT_IN_QUOTE,
    REWORDED,
    WORDS,
    _check,
    _reply,
    _rubric,
    _scope,
    _verdict,
    _with,
)
from tests.test_understand import engine  # noqa: F401

TABLE = "support_check_condition"


def _told(engine, columns: str = "assessment_id, condition, answer, words") -> list[Any]:  # noqa: F811
    with engine.connect() as conn:
        rows = conn.execute(sa.text(f"SELECT {columns} FROM {TABLE} ORDER BY id"))
        return [tuple(r) for r in rows]


def _second_quote(engine, aid: int, quote: str = "second") -> None:  # noqa: F811
    with Session(engine) as s, s.begin():
        cid = s.scalar(sa.select(EvidenceRow.chunk_id).where(EvidenceRow.assessment_id == aid))
        s.add(EvidenceRow(assessment_id=aid, chunk_id=cid, quote=quote, grounded=True))


def _judge(engine, model: str, reply: object, rubric: Rubric, **kw: Any) -> None:  # noqa: F811
    llm = SeqLLM([reply])
    llm.model = model
    sc.check(engine, llm, rubric, run_id=_run(engine, sc.STAGE), limit=1, **kw)


# --- what is stored -----------------------------------------------------------------------------


def test_each_condition_is_stored_as_answered_with_its_words(engine) -> None:  # noqa: F811
    (aid,) = _fixture(engine, cells=1)
    conditions = [*CONDITIONS, "The terms name a court.", "The terms are free."]
    rubric = _rubric(conditions)
    reply = _reply("yes", "no", "unsure", "yes")
    reply["condition_2_words"] = "terms page"  # words given without a yes are kept too
    reply["condition_4_words"] = NOT_IN_QUOTE
    run_id = _run(engine, sc.STAGE)
    counts = sc.check(engine, SeqLLM([reply]), rubric, run_id=run_id, decided_by="named")
    assert (counts.errors, counts.yes_without_words) == (0, 1)
    with Session(engine) as s:
        evidence = s.scalar(sa.select(EvidenceRow.id).where(EvidenceRow.assessment_id == aid))
    version = sc.judge_versions(rubric)[CRIT.id][0]
    same = (aid, evidence, "judge-model", version, run_id, "named")
    assert _told(
        engine,
        "assessment_id, evidence_id, judge_model, prompt_version, run_id, decided_by,"
        " condition, condition_text, answer, words, words_in_quote",
    ) == [
        (*same, 1, conditions[0], "yes", WORDS, 1),
        (*same, 2, conditions[1], "no", "terms page", 1),
        (*same, 3, conditions[2], "unsure", "", 0),
        (*same, 4, conditions[3], "yes", NOT_IN_QUOTE, 0),  # as given; counts as no
    ]
    assert [(r[2], r[3]) for r in _answers(engine)] == [(sc.SUPPORTS, "no"), (sc.ABOUT, "yes")]


def test_a_capped_cell_is_stored_at_its_own_version(engine) -> None:  # noqa: F811
    (aid,) = _fixture(engine, cells=1)
    _capped(engine, aid)
    _check(engine, [_reply("yes", "yes")], _with())
    version = sc.judge_versions(_with())[CRIT.id][1]
    assert set(_told(engine, "prompt_version")) == {(version,)} == {(_answers(engine)[0][5],)}


@pytest.mark.parametrize(
    "reply",
    [
        None,
        _reply("yes"),
        _reply("yes", "maybe"),
        _reply("yes", "yes", about="maybe"),  # every condition is valid, the reply is not
        {**_reply("yes", "no"), "condition_2_words": None},
    ],
)
def test_an_invalid_reply_stores_no_condition(engine, reply) -> None:  # noqa: F811
    _fixture(engine, cells=1)
    assert _check(engine, [reply], _with()).errors == 1
    assert _told(engine) == [] == _answers(engine)


def test_a_criterion_without_conditions_stores_none(engine) -> None:  # noqa: F811
    judged, other = _fixture(engine, cells=2)
    _defined(engine, other)
    _check(engine, [_reply("yes", "yes"), YES], _with())
    assert len(_answers(engine)) == 4
    assert {r[0] for r in _told(engine)} == {judged}


def test_a_rerun_writes_no_condition_twice(engine) -> None:  # noqa: F811
    _fixture(engine, cells=2)
    _check(engine, [_reply("yes", "no")], _with(), limit=1)
    _check(engine, [_reply("no", "yes")], _with())
    stored = _told(engine, "*")
    assert len(stored) == 4
    assert _check(engine, [], _with()).skipped == 2
    assert _told(engine, "*") == stored


def test_conditions_and_the_two_answers_are_written_together_or_not(engine) -> None:  # noqa: F811
    _fixture(engine, cells=1)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                f"CREATE TRIGGER refuse BEFORE INSERT ON {TABLE}"
                " BEGIN SELECT RAISE(ABORT, 'refused'); END"
            )
        )
    with pytest.raises(sa.exc.IntegrityError, match="refused"):
        _check(engine, [_reply("yes", "yes")], _with())
    assert _answers(engine) == []


@pytest.mark.parametrize("code", [0, 0xD800], ids=["nul", "lone surrogate"])
def test_words_that_a_database_refuses_do_not_lose_the_batch(engine, code) -> None:  # noqa: F811
    _fixture(engine, cells=1)
    reply = {**_reply("yes", "no"), "condition_2_words": f"a{chr(code)}b"}
    assert _check(engine, [reply], _with()).errors == 0
    words = _told(engine)[1][3]
    assert chr(code) not in words and words[0] == "a" and words[-1] == "b"
    assert len(_answers(engine)) == 2


# --- stores made before the table ---------------------------------------------------------------


def _drop(engine, table: str = TABLE) -> None:  # noqa: F811
    with engine.begin() as conn:
        conn.execute(sa.text(f"DROP TABLE {table}"))


def _read_only(monkeypatch, engine) -> Path:  # noqa: F811
    path = Path(str(engine.url.database)).resolve()
    engine.dispose()
    monkeypatch.setenv("DM_DATABASE_URL", f"sqlite:///file:{path}?mode=ro&uri=true")
    return path


def test_an_old_store_gains_the_table_and_keeps_its_rows(engine) -> None:  # noqa: F811
    (aid,) = _fixture(engine, cells=1)
    _check(engine, [_reply("yes", "yes")], _with())
    before = _answers(engine)
    _drop(engine)
    migrate_additive(engine)
    assert _told(engine) == []
    assert _answers(engine) == before
    assert _verdict(engine, aid, _with()) == sc.CONFIRMED
    assert _check(engine, [], _with()).skipped == 1  # its answers count: not asked again


def test_check_creates_a_missing_table_before_it_asks_the_judge(engine) -> None:  # noqa: F811
    _fixture(engine, cells=1)
    _drop(engine)

    class Judge(SeqLLM):
        def complete(self, prompt: str, **kw: Any) -> Any:
            assert sa.inspect(engine).has_table(TABLE)
            return super().complete(prompt, **kw)

    sc.check(engine, Judge([_reply("yes", "yes")]), _with(), run_id=_run(engine, sc.STAGE))
    assert len(_told(engine)) == 2


@pytest.mark.parametrize("fmt", ["json", "csv"])
def test_an_old_store_opened_read_only_is_still_exported(
    monkeypatch, tmp_path: Path, engine, fmt  # noqa: F811
) -> None:  # fmt: skip
    _fixture(engine, cells=1)
    _check(engine, [_reply("yes", "yes")], _with())
    _drop(engine)
    path = _read_only(monkeypatch, engine)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    out = tmp_path / "x"
    scope = str(_scope(tmp_path, CONDITIONS))
    args = ["export", "--scope", scope, "--format", fmt, "--out", str(out)]
    res = CliRunner().invoke(cli.app, args)
    assert res.exit_code == 0, res.output
    text = out.read_text(encoding="utf-8")
    assert sc.CONFIRMED in text and "condition_text" not in text
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


def test_resolve_dry_run_reads_an_old_store_opened_read_only(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    _drop(engine)
    _read_only(monkeypatch, engine)
    scope = str(_scope(tmp_path, CONDITIONS))
    res = CliRunner().invoke(cli.app, ["resolve", "--scope", scope])
    assert res.exit_code == 0, res.output
    assert "domains 0 candidates 0" in res.output


def test_the_flag_store_opens_on_an_old_store_opened_read_only(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    _fixture(engine, cells=1)
    with Session(engine) as s:
        scope_id = str(s.scalar(sa.select(Entity.scope_id).limit(1)))
    cell_flag.add_flag(engine, scope_id, "e0", CRIT.id, {CRIT.id}, "wrong page")
    _drop(engine)
    _read_only(monkeypatch, engine)
    store = review_server._open_flag_store(_scope(tmp_path, CONDITIONS))
    try:
        assert [f.reason for f in cell_flag.queue(store.engine, scope_id)] == ["wrong page"]
    finally:
        store.engine.dispose()


def test_a_read_only_store_that_lacks_another_table_is_still_refused(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    _drop(engine)
    _drop(engine, "support_check")
    _read_only(monkeypatch, engine)
    scope = str(_scope(tmp_path, CONDITIONS))
    args = ["export", "--scope", scope, "--format", "json", "--out", str(tmp_path / "x")]
    res = CliRunner().invoke(cli.app, args)
    assert res.exit_code == 2 and "database unavailable" in res.output


# --- the export ---------------------------------------------------------------------------------


def _export(
    tmp_path: Path, conditions: list[str], *args: str, fmt: str = "json"
) -> dict[int, dict[str, Any]]:
    out = tmp_path / f"export.{fmt}"
    scope = str(_scope(tmp_path, conditions))
    base = ["export", "--scope", scope, "--format", fmt, "--out", str(out)]
    res = CliRunner().invoke(cli.app, [*base, *args])
    assert res.exit_code == 0, res.output
    if fmt == "csv":
        return {}
    rows = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    return {r["id"]: r for r in rows if "id" in r}


def _shown(row: dict[str, Any]) -> list[Any]:
    """Per quote the number, answer and words of each condition; ``None`` without the key."""
    return [
        [(c["condition"], c["answer"], c["words"]) for c in ev["conditions"]]
        if "conditions" in ev
        else None
        for ev in row["evidence"]
    ]


def test_cli_support_check_then_export_gives_the_conditions(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    two, other, unjudged = _fixture(engine, cells=3)
    _second_quote(engine, two, TEXT[:-1])
    _defined(engine, other)  # a criterion without conditions
    _cli_env(monkeypatch, tmp_path, engine)
    without = {**_reply("unsure", "yes"), "condition_2_words": NOT_IN_QUOTE}
    llm = SeqLLM([_reply("yes", "no"), without, YES])
    scope = str(_scope(tmp_path, CONDITIONS))
    with mock.patch.object(cli, "_make_support_check_llm", return_value=llm):
        args = ["support-check", "--scope", scope, "--cell", str(two), "--cell", str(other)]
        res = CliRunner().invoke(cli.app, args)
    assert res.exit_code == 0, res.output
    rows = _export(tmp_path, CONDITIONS)
    assert [ev.get("conditions") for ev in rows[two]["evidence"]] == [
        [
            {"condition": 1, "text": CONDITIONS[0], "answer": "yes", "words": WORDS},
            {"condition": 2, "text": CONDITIONS[1], "answer": "no", "words": ""},
        ],
        [
            {"condition": 1, "text": CONDITIONS[0], "answer": "unsure", "words": ""},
            # the judge said yes; no such words stand in the quote
            {"condition": 2, "text": CONDITIONS[1], "answer": "no", "words": NOT_IN_QUOTE},
        ],
    ]
    assert rows[two]["support"] == sc.REFUTED
    for aid in (other, unjudged):
        assert _shown(rows[aid]) == [None]
    withheld = _export(tmp_path, CONDITIONS, "--publish-gate")
    assert withheld[two]["evidence"] == rows[two]["evidence"]


def test_two_equal_quotes_of_one_cell_show_their_own_answers(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    (aid,) = _fixture(engine, cells=1)
    _second_quote(engine, aid, TEXT)  # the same chunk and the same words
    _cli_env(monkeypatch, tmp_path, engine)
    _check(engine, [_reply("yes", "yes"), _reply("no", "no")], _with())
    row = _export(tmp_path, CONDITIONS)[aid]
    assert row["support"] == sc.CONFIRMED
    assert _shown(row) == [[(1, "yes", WORDS), (2, "yes", WORDS)], [(1, "no", ""), (2, "no", "")]]
    assert "id" not in row["evidence"][0]


def test_only_the_current_wording_is_exported(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    (aid,) = _fixture(engine, cells=1)
    _second_quote(engine, aid)
    _cli_env(monkeypatch, tmp_path, engine)
    _check(engine, [_reply("yes", "yes"), _reply("no", "no")], _with())
    assert _shown(_export(tmp_path, REWORDED)[aid]) == [None, None]
    _check(engine, [_reply("no", "unsure")], _rubric(REWORDED), limit=1)
    row = _export(tmp_path, REWORDED)[aid]
    assert _shown(row) == [[(1, "no", ""), (2, "unsure", "")], None]
    assert [c["text"] for c in row["evidence"][0]["conditions"]] == REWORDED
    old = _export(tmp_path, CONDITIONS)[aid]
    assert _shown(old) == [[(1, "yes", WORDS), (2, "yes", WORDS)], [(1, "no", ""), (2, "no", "")]]


def _repeat(engine, model: str, number: int, answer: str) -> None:  # noqa: F811
    """Append the answers of ``model`` to one condition once more, as ``answer``."""
    with engine.begin() as conn:
        names = [c["name"] for c in sa.inspect(conn).get_columns(TABLE) if c["name"] != "id"]
        values = [":answer" if n == "answer" else n for n in names]
        conn.execute(
            sa.text(
                f"INSERT INTO {TABLE} ({', '.join(names)}) SELECT {', '.join(values)}"
                f" FROM {TABLE} WHERE judge_model = :model AND condition = :number"
            ),
            {"answer": answer, "model": model, "number": number},
        )


def test_the_latest_answer_of_the_judge_of_the_verdict_is_exported(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    (aid,) = _fixture(engine, cells=1)
    _cli_env(monkeypatch, tmp_path, engine)

    def shown() -> tuple[str, list[Any]]:
        row = _export(tmp_path, CONDITIONS)[aid]
        return row["support_judge"], _shown(row)

    _judge(engine, "a-1", _reply("no", "no"), _with())
    assert shown() == ("a-1", [[(1, "no", ""), (2, "no", "")]])
    _judge(engine, "b-1", _reply("yes", "unsure"), _with())
    assert shown() == ("b-1", [[(1, "yes", WORDS), (2, "unsure", "")]])
    _judge(engine, "c-1", _reply("no", "no"), _with(), decided_by=sc.CLOUD_INTERIM)
    assert shown() == ("b-1", [[(1, "yes", WORDS), (2, "unsure", "")]])  # local wins over interim
    _repeat(engine, "b-1", 2, "no")
    assert shown() == ("b-1", [[(1, "yes", WORDS), (2, "no", "")]])


def test_an_interim_judge_is_exported_when_it_gives_the_verdict(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    (aid,) = _fixture(engine, cells=1)
    _cli_env(monkeypatch, tmp_path, engine)
    _judge(engine, "c-1", _reply("yes", "no"), _with(), decided_by=sc.CLOUD_INTERIM)
    row = _export(tmp_path, CONDITIONS)[aid]
    assert row["support_judge"] == "cloud_interim:c-1"
    assert _shown(row) == [[(1, "yes", WORDS), (2, "no", "")]]


def test_answers_given_before_the_table_export_nothing(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    (aid,) = _fixture(engine, cells=1)
    _cli_env(monkeypatch, tmp_path, engine)
    _check(engine, [_reply("yes", "yes")], _with())
    with engine.begin() as conn:
        conn.execute(sa.text(f"DELETE FROM {TABLE}"))
    row = _export(tmp_path, CONDITIONS)[aid]
    assert row["support"] == sc.CONFIRMED and _shown(row) == [None]


def test_the_table_is_read_by_the_batch_and_only_for_cells_with_conditions(
    monkeypatch, tmp_path: Path, engine  # noqa: F811
) -> None:  # fmt: skip
    ids = _fixture(engine, cells=5)
    _cli_env(monkeypatch, tmp_path, engine)
    _check(engine, [_reply("yes", "yes")] * 5, _with())
    reads: list[tuple[Any, ...]] = []

    @sa.event.listens_for(engine, "before_cursor_execute")
    def _spy(conn, cursor, statement, parameters, context, many) -> None:
        if f"FROM {TABLE}" in statement:
            reads.append(tuple(parameters))

    monkeypatch.setattr(cli, "RECEIPT_BATCH", 2)
    rows = _export(tmp_path, CONDITIONS)
    assert all(_shown(rows[aid]) == [[(1, "yes", WORDS), (2, "yes", WORDS)]] for aid in ids)
    assert len(reads) == 3  # 5 judged cells, 2 a batch
    reads.clear()
    _export(tmp_path, CONDITIONS, fmt="csv")
    assert reads == []  # the CSV has no such column
    _export(tmp_path, [])
    assert reads == []


def test_export_without_conditions_is_unchanged(monkeypatch, tmp_path: Path, engine) -> None:  # noqa: F811
    (aid,) = _fixture(engine, cells=1)
    _cli_env(monkeypatch, tmp_path, engine)
    _check(engine, [YES], RUBRIC)
    (evidence,) = _export(tmp_path, [])[aid]["evidence"]
    assert list(evidence) == [
        "chunk_id", "quote", "grounded", "snapshot_id", "url", "fetched_at", "source_tier",
        "page_kind",
    ]  # fmt: skip
