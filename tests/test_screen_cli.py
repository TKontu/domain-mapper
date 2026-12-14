"""Tests for ``landscape screen`` (SC-02); SQLite under a temp dir, fake local LLM."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest import mock

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from adapters.llm import LlmError, LlmResult
from app import cli
from core.chunk_store import ChunkRow
from core.entity_store import STATUS_UNSCREENED, Entity, iter_entities
from core.runs import Run, create_all
from core.screen_store import ScreenResultRow
from core.snapshot_store import SnapshotRow

EXAMPLE_SCOPE = str(Path(__file__).resolve().parent.parent / "scopes" / "_example")
SEGMENTS = ("agency", "freelancer_network")


@pytest.fixture
def db_url(tmp_path, monkeypatch) -> str:
    for key in list(os.environ):
        if key.startswith("DM_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)  # no stray .env
    url = f"sqlite:///{tmp_path}/dm.sqlite"
    monkeypatch.setenv("DM_DATABASE_URL", url)
    return url


@pytest.fixture
def engine(db_url: str):
    engine = sa.create_engine(db_url)
    create_all(engine)
    try:
        yield engine
    finally:
        engine.dispose()


def seed_entity(
    engine,
    name: str,
    groups: list[list[tuple[int, str]]] | None = None,
    *,
    status: str = STATUS_UNSCREENED,
) -> int:
    """Insert one entity and optional snapshot/chunk groups; return the entity id."""
    with Session(engine) as session, session.begin():
        entity = Entity(
            scope_id="example",
            name=name,
            primary_domain=f"{name.lower()}.example",
            status=status,
        )
        session.add(entity)
        session.flush()
        entity_id = entity.id
    for index, group in enumerate(groups or []):
        add_page(engine, entity_id, f"page-{index}", group)
    return entity_id


def add_page(engine, entity_id: int, path: str, group: list[tuple[int, str]]) -> None:
    """Insert one snapshot of ``path`` with its chunks; a later one supersedes an earlier one."""
    with Session(engine) as session, session.begin():
        snapshot = SnapshotRow(
            entity_id=entity_id,
            url=f"https://acme.example/{path}",
            final_url=f"https://acme.example/{path}",
            content_type="text/html",
            sha256="0" * 64,
            fetched_at=datetime.now(UTC),
            source_kind="web",
        )
        session.add(snapshot)
        session.flush()
        for seq, text in group:
            session.add(
                ChunkRow(
                    snapshot_id=snapshot.id,
                    seq=seq,
                    text=text,
                    lang=None,
                    page=None,
                    heading_path=[],
                    char_start=0,
                    char_end=len(text),
                )
            )


def answer(
    *,
    in_scope: bool = True,
    segments: list[str] | None = None,
    confidence: float = 0.9,
    reason: str = "because",
    enough_text: bool = True,
) -> dict[str, object]:
    return {
        "enough_text": enough_text,
        "in_scope": in_scope,
        "segments": list(SEGMENTS[:1]) if segments is None else segments,
        "confidence": confidence,
        "reason": reason,
    }


class FakeLLM:
    model = "fake-small"

    def __init__(self, answers: dict[str, dict[str, object] | Exception]) -> None:
        self.answers = answers
        self.calls: list[dict[str, Any]] = []

    def complete(
        self,
        prompt: str,
        *,
        purpose: str,
        run_id: int,
        json_schema: Mapping[str, object] | None = None,
    ) -> LlmResult:
        name = prompt.split("Entity: ", 1)[1].split("\n", 1)[0]
        self.calls.append(
            {"prompt": prompt, "purpose": purpose, "run_id": run_id, "schema": json_schema}
        )
        outcome = self.answers[name]
        if isinstance(outcome, Exception):
            raise outcome
        return LlmResult(
            text="{}",
            parsed=outcome,
            tokens_in=1,
            tokens_out=1,
            cost=0.0,
            cache_hit=False,
        )


def invoke(*args: str):
    return CliRunner().invoke(cli.app, ["screen", "--scope", EXAMPLE_SCOPE, *args])


def use_llm(monkeypatch, llm: FakeLLM) -> None:
    monkeypatch.setattr(cli, "_make_screen_llm", lambda settings, db: llm)


def result_rows(engine) -> list[tuple[int, int, bool, list[str], float, bool]]:
    with Session(engine) as session:
        return [
            (r.entity_id, r.run_id, r.in_scope, r.segments, r.confidence, r.borderline)
            for r in session.scalars(sa.select(ScreenResultRow).order_by(ScreenResultRow.id))
        ]


def entity_status(engine, entity_id: int) -> str:
    with Session(engine) as session:
        entity = session.get(Entity, entity_id)
        assert entity is not None
        return entity.status


def test_pager_filters_by_status_across_keyset_pages(engine) -> None:
    ids = [
        seed_entity(engine, "Acme"),
        seed_entity(engine, "Beta", status="in_scope"),
        seed_entity(engine, "Gamma"),
        seed_entity(engine, "Delta"),
    ]
    refs = list(iter_entities(engine, "example", batch=1, status=STATUS_UNSCREENED))
    assert [ref.id for ref in refs] == [ids[0], ids[2], ids[3]]
    assert [ref.name for ref in refs] == ["Acme", "Gamma", "Delta"]


def test_screens_entities_and_records_results(engine, monkeypatch) -> None:
    ids = {
        name: seed_entity(engine, name, [[(0, f"{name} page text")]])
        for name in ("Acme", "Beta", "Gamma")
    }
    fake = FakeLLM(
        {
            "Acme": answer(segments=["agency"], confidence=0.9),
            "Beta": answer(in_scope=False, segments=[], confidence=0.9),
            "Gamma": answer(segments=["freelancer_network"], confidence=0.5),
        }
    )
    use_llm(monkeypatch, fake)

    result = invoke()

    assert result.exit_code == 0, result.output
    lines = result.output.splitlines()
    assert f"ok {ids['Acme']} in_scope 0.90 agency" in lines
    assert f"ok {ids['Beta']} out_of_scope 0.90 -" in lines
    assert f"ok {ids['Gamma']} borderline 0.50 freelancer_network" in lines
    assert "screened 3 skipped 0 errors 0" in lines
    assert [(r[0], r[2], r[3], r[4], r[5]) for r in result_rows(engine)] == [
        (ids["Acme"], True, ["agency"], 0.9, False),
        (ids["Beta"], False, [], 0.9, False),
        (ids["Gamma"], True, ["freelancer_network"], 0.5, True),
    ]
    assert entity_status(engine, ids["Acme"]) == "in_scope"
    assert entity_status(engine, ids["Beta"]) == "out_of_scope"
    assert entity_status(engine, ids["Gamma"]) == "borderline"
    with Session(engine) as session:
        runs = list(session.scalars(sa.select(Run)))
    assert len(runs) == 1 and runs[0].stage == "screen" and runs[0].status == "finished"
    run_id = runs[0].id
    assert all(r[1] == run_id for r in result_rows(engine))
    assert [call["purpose"] for call in fake.calls] == ["screen", "screen", "screen"]
    assert [call["run_id"] for call in fake.calls] == [run_id, run_id, run_id]


def test_very_low_confidence_is_stored_as_borderline(engine, monkeypatch) -> None:
    entity_id = seed_entity(engine, "Acme", [[(0, "page text")]])
    use_llm(monkeypatch, FakeLLM({"Acme": answer(segments=["agency"], confidence=0.15)}))

    result = invoke()

    assert result.exit_code == 0, result.output
    assert f"ok {entity_id} borderline 0.15 agency" in result.output.splitlines()
    assert [(r[0], r[2], r[3], r[4], r[5]) for r in result_rows(engine)] == [
        (entity_id, True, ["agency"], 0.15, True)
    ]
    assert entity_status(engine, entity_id) == "borderline"


def test_entity_without_chunks_is_skipped_not_failed(engine, monkeypatch) -> None:
    entity_id = seed_entity(engine, "NoText")
    fake = FakeLLM({})
    use_llm(monkeypatch, fake)

    result = invoke()

    assert result.exit_code == 0, result.output
    assert f"skipped {entity_id} no-text" in result.output.splitlines()
    assert "screened 0 skipped 1 errors 0" in result.output
    assert result_rows(engine) == []
    assert entity_status(engine, entity_id) == STATUS_UNSCREENED
    assert fake.calls == []


def test_unknown_segment_is_an_error_and_keeps_entity_unscreened(engine, monkeypatch) -> None:
    entity_id = seed_entity(engine, "Acme", [[(0, "page text")]])
    fake = FakeLLM({"Acme": answer(segments=["not-a-segment"])})
    use_llm(monkeypatch, fake)

    result = invoke()

    assert result.exit_code == 1, result.output
    errors = [line for line in result.output.splitlines() if line.startswith("error ")]
    assert len(errors) == 1 and errors[0].startswith(f"error {entity_id} ScreenError: ")
    assert "screened 0 skipped 0 errors 1" in result.output
    assert result_rows(engine) == []
    assert entity_status(engine, entity_id) == STATUS_UNSCREENED
    with Session(engine) as session:
        assert session.scalar(sa.select(Run)).status == "failed"


def test_llm_error_is_reported_and_keeps_entity_unscreened(engine, monkeypatch) -> None:
    entity_id = seed_entity(engine, "Acme", [[(0, "page text")]])
    fake = FakeLLM({"Acme": LlmError("gateway down")})
    use_llm(monkeypatch, fake)

    result = invoke()

    assert result.exit_code == 1, result.output
    assert f"error {entity_id} LlmError: gateway down" in result.output
    assert "screened 0 skipped 0 errors 1" in result.output
    assert result_rows(engine) == []
    assert entity_status(engine, entity_id) == STATUS_UNSCREENED


def test_errors_do_not_stop_later_entities(engine, monkeypatch) -> None:
    first = seed_entity(engine, "Acme", [[(0, "page text")]])
    second = seed_entity(engine, "Beta", [[(0, "page text")]])
    fake = FakeLLM(
        {
            "Acme": answer(segments=["not-a-segment"]),
            "Beta": answer(segments=["agency"], confidence=0.9),
        }
    )
    use_llm(monkeypatch, fake)

    result = invoke()

    assert result.exit_code == 1, result.output
    assert f"error {first} ScreenError:" in result.output
    assert f"ok {second} in_scope 0.90 agency" in result.output
    assert "screened 1 skipped 0 errors 1" in result.output
    assert entity_status(engine, first) == STATUS_UNSCREENED
    assert entity_status(engine, second) == "in_scope"


def test_rerun_does_not_rescreen_screened_entities(engine, monkeypatch) -> None:
    entity_id = seed_entity(engine, "Acme", [[(0, "page text")]])
    fake = FakeLLM({"Acme": answer(segments=["agency"], confidence=0.9)})
    use_llm(monkeypatch, fake)

    first = invoke()
    second = invoke()

    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    assert "screened 0 skipped 0 errors 0" in second.output
    assert len(result_rows(engine)) == 1
    assert len(fake.calls) == 1
    assert entity_status(engine, entity_id) == "in_scope"


def test_limit_bounds_entities_in_id_order(engine, monkeypatch) -> None:
    ids = [seed_entity(engine, name, [[(0, "page text")]]) for name in ("Acme", "Beta", "Gamma")]
    fake = FakeLLM(
        {name: answer(segments=["agency"], confidence=0.9) for name in ("Acme", "Beta", "Gamma")}
    )
    use_llm(monkeypatch, fake)

    result = invoke("--limit", "2")

    assert result.exit_code == 0, result.output
    assert "screened 2 skipped 0 errors 0" in result.output
    assert [r[0] for r in result_rows(engine)] == ids[:2]
    assert entity_status(engine, ids[2]) == STATUS_UNSCREENED
    assert len(fake.calls) == 2


def test_text_is_ordered_by_snapshot_then_seq(engine, monkeypatch) -> None:
    entity_id = seed_entity(
        engine,
        "Acme",
        [
            [(1, "SECOND"), (0, "FIRST")],  # written out of seq order on purpose
            [(0, "THIRD")],
        ],
    )
    fake = FakeLLM({"Acme": answer(segments=["agency"], confidence=0.9)})
    use_llm(monkeypatch, fake)

    result = invoke()

    assert result.exit_code == 0, result.output
    prompt = fake.calls[0]["prompt"]
    assert "FIRST\n\nSECOND\n\nTHIRD" in prompt
    assert entity_status(engine, entity_id) == "in_scope"


def test_text_passed_to_llm_is_bounded_by_max_chars(engine, monkeypatch) -> None:
    seed_entity(engine, "Acme", [[(0, "A" * 9000 + "TAIL")]])
    fake = FakeLLM({"Acme": answer(segments=["agency"], confidence=0.9)})
    use_llm(monkeypatch, fake)

    result = invoke()

    assert result.exit_code == 0, result.output
    prompt = fake.calls[0]["prompt"]
    assert "A" * 8000 in prompt
    assert "TAIL" not in prompt


def test_dry_run_prints_plan_and_calls_nothing(engine, monkeypatch, db_url) -> None:
    seed_entity(engine, "Acme", [[(0, "page text")]])
    fake = FakeLLM({"Acme": answer()})
    use_llm(monkeypatch, fake)

    result = invoke("--dry-run")

    assert result.exit_code == 0, result.output
    assert "stage: screen" in result.output
    assert "limit: (none)" in result.output
    assert fake.calls == []
    assert result_rows(engine) == []


def test_invalid_pack_exits_2(tmp_path, monkeypatch, db_url) -> None:
    broken = tmp_path / "broken"
    shutil.copytree(EXAMPLE_SCOPE, broken)
    scope_yaml = broken / "scope.yaml"
    scope_yaml.write_text(scope_yaml.read_text() + "\nunexpected_field: 1\n")
    fake = FakeLLM({})
    use_llm(monkeypatch, fake)

    result = CliRunner().invoke(cli.app, ["screen", "--scope", str(broken)])

    assert result.exit_code == 2, result.output
    assert "scope.yaml" in result.output
    assert fake.calls == []


def test_unbuildable_llm_exits_2(engine, monkeypatch) -> None:
    seed_entity(engine, "Acme", [[(0, "page text")]])
    monkeypatch.setattr(
        cli, "_make_screen_llm", mock.Mock(side_effect=ValueError("no local model here"))
    )

    result = invoke()

    assert result.exit_code == 2, result.output
    assert "no local model here" in result.output
    with Session(engine) as session:
        assert session.scalar(sa.select(sa.func.count()).select_from(Run)) == 0


def test_builds_local_backend_with_the_database_engine(engine, monkeypatch) -> None:
    seed_entity(engine, "Acme", [[(0, "page text")]])
    fake = FakeLLM({"Acme": answer(segments=["agency"], confidence=0.9)})
    with mock.patch.object(cli, "build_llm", return_value=fake) as build:
        result = invoke()

    assert result.exit_code == 0, result.output
    assert build.call_count == 1
    _settings, backend = build.call_args.args
    assert backend == "local"
    assert isinstance(build.call_args.kwargs["db"], sa.Engine)


def test_budget_exceeded_stops_screening_and_keeps_rest_unscreened(engine, monkeypatch) -> None:
    import adapters.llm as llm_module

    first = seed_entity(engine, "Acme", [[(0, "page text")]])
    second = seed_entity(engine, "Beta", [[(0, "page text")]])
    third = seed_entity(engine, "Gamma", [[(0, "page text")]])
    fake = FakeLLM({name: answer(segments=["agency"]) for name in ("Acme", "Beta", "Gamma")})
    original = fake.complete

    def costly(prompt: str, **kwargs: Any) -> LlmResult:
        result = original(prompt, **kwargs)
        return LlmResult(
            text=result.text,
            parsed=result.parsed,
            tokens_in=1,
            tokens_out=1,
            cost=0.75,
            cache_hit=False,
        )

    fake.complete = costly  # type: ignore[method-assign]
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "0.5")
    monkeypatch.setattr(llm_module, "OpenAICompatibleLLM", lambda *a, **k: fake)

    result = invoke()

    assert result.exit_code == 1, result.output
    assert f"ok {first} in_scope" in result.output
    assert f"entities not done: 2 ({second}, {third})" in result.output  # CAP-701: no error
    lines = result.output.splitlines()
    assert not [line for line in lines if line.split()[1:2] == [str(third)]]  # never attempted
    assert len(fake.calls) == 1
    assert "screened 1 skipped 0 errors 0 not_done 2" in result.output
    assert entity_status(engine, second) == STATUS_UNSCREENED
    assert entity_status(engine, third) == STATUS_UNSCREENED


# --- AB-01: abort-close guard for the screen stage -----------------------------


def _screen_runs(engine) -> list[tuple[str, str]]:
    with Session(engine) as session:
        return [(r.stage, r.status) for r in session.scalars(sa.select(Run).order_by(Run.id))]


def _db_error(statement: str) -> sa.exc.OperationalError:
    return sa.exc.OperationalError(statement, {}, Exception("gone"))


def _assert_one_db_line(result) -> None:
    """One stderr line names the close failure; the database URL never appears in the output."""
    assert result.stderr.count("error: database unavailable") == 1
    assert "error: database unavailable (OperationalError)" in result.stderr


def test_runtime_error_with_close_db_error_propagates_original(
    engine, monkeypatch
) -> None:  # AB-01
    seed_entity(engine, "Acme", [[(0, "page text")]])
    use_llm(monkeypatch, FakeLLM({}))
    with mock.patch.object(cli, "screen_entity", side_effect=RuntimeError("boom")):
        with mock.patch.object(cli, "_close_run", side_effect=_db_error("UPDATE")):
            result = invoke()

    assert type(result.exception) is RuntimeError
    _assert_one_db_line(result)


def test_keyboard_interrupt_with_close_db_error_propagates_original(
    engine, monkeypatch
) -> None:  # AB-01
    seed_entity(engine, "Acme", [[(0, "page text")]])
    use_llm(monkeypatch, FakeLLM({}))
    with mock.patch.object(cli, "screen_entity", side_effect=KeyboardInterrupt()):
        with mock.patch.object(cli, "_close_run", side_effect=_db_error("UPDATE")):
            result = invoke()

    assert result.exit_code == 130, result.output
    _assert_one_db_line(result)


def test_db_error_with_close_db_error_exits_2_one_line(
    engine, monkeypatch, db_url
) -> None:  # AB-01
    seed_entity(engine, "Acme", [[(0, "page text")]])
    use_llm(monkeypatch, FakeLLM({}))
    with mock.patch.object(cli, "screen_entity", side_effect=_db_error("SELECT")):
        with mock.patch.object(cli, "_close_run", side_effect=_db_error("UPDATE")):
            result = invoke()

    assert result.exit_code == 2, result.output
    _assert_one_db_line(result)
    assert db_url not in result.output
    assert db_url not in result.stderr


def test_db_error_with_close_ok_exits_2_one_line_run_failed(engine, monkeypatch) -> None:  # AB-01
    seed_entity(engine, "Acme", [[(0, "page text")]])
    use_llm(monkeypatch, FakeLLM({}))
    with mock.patch.object(cli, "screen_entity", side_effect=_db_error("SELECT")):
        result = invoke()

    assert result.exit_code == 2, result.output
    _assert_one_db_line(result)
    assert _screen_runs(engine) == [("screen", "failed")]


# --- RT-01: screen runs through StageRunner -------------------------------------


def _work_units(engine) -> list[tuple[str, str, int, int]]:
    from core.runs import WorkUnit

    with Session(engine) as session:
        return [
            (u.unit_key, u.status, u.attempts, u.run_id)
            for u in session.scalars(
                sa.select(WorkUnit).where(WorkUnit.stage == "screen").order_by(WorkUnit.id)
            )
        ]


def test_screen_records_done_work_units_under_the_run(engine, monkeypatch) -> None:  # RT-01
    first = seed_entity(engine, "Acme", [[(0, "page text")]])
    second = seed_entity(engine, "Beta", [[(0, "page text")]])
    no_text = seed_entity(engine, "NoText")
    use_llm(monkeypatch, FakeLLM({n: answer() for n in ("Acme", "Beta")}))

    result = invoke()

    assert result.exit_code == 0, result.output
    assert f"skipped {no_text} no-text" in result.output.splitlines()
    run_id = _screen_runs_ids(engine)[0]
    assert _work_units(engine) == [
        (str(first), "done", 1, run_id),
        (str(second), "done", 1, run_id),
    ]


def test_screen_retry_after_failure_increments_attempts(engine, monkeypatch) -> None:  # RT-01
    entity_id = seed_entity(engine, "Acme", [[(0, "page text")]])
    use_llm(monkeypatch, FakeLLM({"Acme": LlmError("gateway down")}))
    assert invoke().exit_code == 1
    assert [u[:3] for u in _work_units(engine)] == [(str(entity_id), "failed", 1)]

    use_llm(monkeypatch, FakeLLM({"Acme": answer()}))
    result = invoke()

    assert result.exit_code == 0, result.output
    second_run = _screen_runs_ids(engine)[1]
    assert _work_units(engine) == [(str(entity_id), "done", 2, second_run)]


def test_budget_stop_records_unit_failed_and_run_failed(engine, monkeypatch) -> None:  # RT-01
    from adapters.llm import LlmBudgetExceeded

    first = seed_entity(engine, "Acme", [[(0, "page text")]])
    seed_entity(engine, "Beta", [[(0, "page text")]])
    use_llm(monkeypatch, FakeLLM({"Acme": LlmBudgetExceeded("spent"), "Beta": answer()}))

    result = invoke()

    assert result.exit_code == 1, result.output
    assert "screened 0 skipped 0 errors 0 not_done 2" in result.output
    assert [u[:3] for u in _work_units(engine)] == [(str(first), "failed", 1)]
    assert _screen_runs(engine) == [("screen", "failed")]


def _screen_runs_ids(engine) -> list[int]:
    with Session(engine) as session:
        return list(session.scalars(sa.select(Run.id).order_by(Run.id)))


# --- LM-04: --jobs N overlaps screen LLM calls ------------------------------------


class SlowLLM(FakeLLM):
    """Thread-safe fake that sleeps per call and tracks peak concurrency."""

    def __init__(self, answers: dict[str, dict[str, object] | Exception], delay: float) -> None:
        super().__init__(answers)
        import threading

        self.delay = delay
        self.lock = threading.Lock()
        self.active = self.peak = 0

    def complete(self, prompt: str, **kwargs: Any) -> LlmResult:  # type: ignore[override]
        import time

        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            time.sleep(self.delay)
            with self.lock:
                return super().complete(prompt, **kwargs)
        finally:
            with self.lock:
                self.active -= 1


@pytest.mark.parametrize("jobs", ["0", "9"])
def test_jobs_out_of_range_exits_2(engine, monkeypatch, jobs: str) -> None:
    use_llm(monkeypatch, FakeLLM({}))
    assert invoke("--jobs", jobs).exit_code == 2


def _seed_five(engine) -> list[int]:
    ids = [seed_entity(engine, f"E{i}", [[(0, "page text")]]) for i in range(2)]
    ids.append(seed_entity(engine, "NoText"))
    ids += [seed_entity(engine, f"E{i}", [[(0, "page text")]]) for i in range(2, 5)]
    return ids


def test_jobs_parallel_bounded_and_id_ordered(engine, monkeypatch) -> None:
    ids = _seed_five(engine)
    fake = SlowLLM({f"E{i}": answer() for i in range(5)}, delay=0.15)
    use_llm(monkeypatch, fake)

    result = invoke("--jobs", "3")

    assert result.exit_code == 0, result.output
    assert 1 < fake.peak <= 3
    lines = result.output.splitlines()
    assert [int(line.split()[1]) for line in lines[:-1]] == ids
    assert lines[2] == f"skipped {ids[2]} no-text"
    assert lines[-1] == "screened 5 skipped 1 errors 0"
    rows = result_rows(engine)
    assert [r[0] for r in rows] == [i for i in ids if i != ids[2]]
    assert [u[0] for u in _work_units(engine)] == [str(i) for i in ids if i != ids[2]]


def test_jobs_1_output_matches_default(engine, monkeypatch, tmp_path) -> None:
    _seed_five(engine)
    use_llm(monkeypatch, SlowLLM({f"E{i}": answer() for i in range(5)}, delay=0.0))
    default = invoke()
    assert default.exit_code == 0
    with Session(engine) as session:
        session.execute(sa.delete(ScreenResultRow))
        session.execute(sa.update(Entity).values(status=STATUS_UNSCREENED))
        session.commit()
    from core.runs import WorkUnit

    with Session(engine) as session:
        session.execute(sa.delete(WorkUnit))
        session.commit()
    fake = SlowLLM({f"E{i}": answer() for i in range(5)}, delay=0.0)
    use_llm(monkeypatch, fake)
    serial = invoke("--jobs", "1")
    assert serial.output == default.output
    assert fake.peak == 1


def test_jobs_budget_exceeded_stops_and_keeps_paid_answers(engine, monkeypatch) -> None:
    import adapters.llm as llm_module

    ids = [seed_entity(engine, f"E{i}", [[(0, "page text")]]) for i in range(8)]
    fake = SlowLLM({f"E{i}": answer() for i in range(8)}, delay=0.1)
    original = fake.complete

    def costly(prompt: str, **kwargs: Any) -> LlmResult:
        r = original(prompt, **kwargs)
        return dataclasses_replace(r, cost=0.75)

    fake.complete = costly  # type: ignore[method-assign]
    monkeypatch.setenv("DM_LLM_BUDGET_USD", "0.5")
    monkeypatch.setattr(llm_module, "OpenAICompatibleLLM", lambda *a, **k: fake)

    result = invoke("--jobs", "3")

    assert result.exit_code == 1, result.output
    assert "stopped by the spend cap" in result.output
    assert len(fake.calls) < len(ids)
    screened = [r[0] for r in result_rows(engine)]
    assert screened == ids[: len(fake.calls)]  # CAP-701: every paid answer is stored
    assert entity_status(engine, ids[-1]) == STATUS_UNSCREENED
    assert _screen_runs(engine) == [("screen", "failed")]


def dataclasses_replace(result: LlmResult, **changes: Any) -> LlmResult:
    import dataclasses

    return dataclasses.replace(result, **changes)


# --- SC-03: screen again when the sampled text changed -----------------------------


def _set_status(engine, entity_id: int, status: str) -> None:
    with Session(engine) as session, session.begin():
        session.execute(sa.update(Entity).where(Entity.id == entity_id).values(status=status))


def _screened(engine, monkeypatch, *names: str) -> tuple[list[int], FakeLLM]:
    """Seed and screen ``names`` in scope; return their ids and a fresh fake (out of scope)."""
    ids = [seed_entity(engine, name, [[(0, f"{name} text A")]]) for name in names]
    use_llm(monkeypatch, FakeLLM({name: answer() for name in names}))
    assert invoke().exit_code == 0
    fake = FakeLLM({name: answer(in_scope=False, segments=[]) for name in names})
    use_llm(monkeypatch, fake)
    return ids, fake


def test_rescreen_changed_screens_changed_entity_only(engine, monkeypatch) -> None:
    (same, changed), fake = _screened(engine, monkeypatch, "Acme", "Beta")
    add_page(engine, changed, "more", [(0, "more text")])

    result = invoke("--rescreen-changed")

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        f"ok {changed} out_of_scope 0.90 -",
        "unchanged 1",
        "screened 1 skipped 0 errors 0",
    ]
    assert len(fake.calls) == 1 and "more text" in fake.calls[0]["prompt"]
    assert [(r[0], r[2]) for r in result_rows(engine)] == [
        (same, True),
        (changed, True),
        (changed, False),
    ]
    assert entity_status(engine, same) == "in_scope"
    assert entity_status(engine, changed) == "out_of_scope"

    again = invoke("--rescreen-changed")

    assert again.exit_code == 0, again.output
    assert "screened 0 skipped 0 errors 0" in again.output
    assert len(fake.calls) == 1


@pytest.mark.parametrize("status", ["in_scope", "out_of_scope", "borderline", "insufficient_text"])
def test_rescreen_changed_takes_every_screened_status(engine, monkeypatch, status: str) -> None:
    (entity_id,), fake = _screened(engine, monkeypatch, "Acme")
    _set_status(engine, entity_id, status)
    add_page(engine, entity_id, "more", [(0, "more text")])

    assert invoke("--rescreen-changed").exit_code == 0
    assert len(fake.calls) == 1


def test_rescreen_changed_follows_text_a_b_a(engine, monkeypatch) -> None:
    (entity_id,), fake = _screened(engine, monkeypatch, "Acme")
    for calls, text in enumerate(("Acme text B", "Acme text A", "Acme text B"), start=1):
        add_page(engine, entity_id, "page-0", [(0, text)])
        result = invoke("--rescreen-changed")
        assert result.exit_code == 0, result.output
        assert len(fake.calls) == calls
        assert text in fake.calls[-1]["prompt"]
        assert invoke("--rescreen-changed").exit_code == 0
        assert len(fake.calls) == calls  # unchanged since
    assert len(result_rows(engine)) == 4


def test_without_the_flag_changed_entities_are_not_selected(engine, monkeypatch) -> None:
    (entity_id,), fake = _screened(engine, monkeypatch, "Acme")
    add_page(engine, entity_id, "more", [(0, "more text")])

    result = invoke()

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == ["screened 0 skipped 0 errors 0"]
    assert fake.calls == []


@pytest.mark.parametrize("args", [[], ["--rescreen-changed"], ["--jobs", "2"]])
def test_unscreened_with_a_done_unit_is_screened(engine, monkeypatch, args: list[str]) -> None:
    (entity_id,), fake = _screened(engine, monkeypatch, "Acme")
    _set_status(engine, entity_id, STATUS_UNSCREENED)

    result = invoke(*args)

    assert result.exit_code == 0, result.output
    assert "screened 1 skipped 0 errors 0" in result.output
    assert entity_status(engine, entity_id) == "out_of_scope"
    assert len(result_rows(engine)) == 2
    assert [u[:3] for u in _work_units(engine)] == [(str(entity_id), "done", 2)]
    assert "screened 0" in invoke(*args).output
    assert len(fake.calls) == 1


@pytest.mark.parametrize("outcome", [LlmError("down"), answer(segments=["not-a-segment"])])
def test_failed_rescreen_keeps_the_old_verdict_and_is_retried(engine, monkeypatch, outcome) -> None:
    (entity_id,), _ = _screened(engine, monkeypatch, "Acme")
    before = result_rows(engine)
    add_page(engine, entity_id, "more", [(0, "more text")])
    use_llm(monkeypatch, FakeLLM({"Acme": outcome}))

    result = invoke("--rescreen-changed")

    assert result.exit_code == 1, result.output
    assert "screened 0 skipped 0 errors 1" in result.output
    assert result_rows(engine) == before
    assert entity_status(engine, entity_id) == "in_scope"

    use_llm(monkeypatch, FakeLLM({"Acme": answer(in_scope=False, segments=[])}))
    assert invoke("--rescreen-changed").exit_code == 0
    assert entity_status(engine, entity_id) == "out_of_scope"


def test_rescreen_changed_limit_counts_model_calls_not_unchanged(engine, monkeypatch) -> None:
    names = ("Acme", "Beta", "Gamma", "Delta")
    ids, fake = _screened(engine, monkeypatch, *names)
    for entity_id in ids[1:]:
        add_page(engine, entity_id, "more", [(0, "more text")])

    result = invoke("--rescreen-changed", "--limit", "2")

    assert result.exit_code == 0, result.output
    assert [r[0] for r in result_rows(engine)[4:]] == ids[1:3]
    assert len(fake.calls) == 2
    assert invoke("--rescreen-changed", "--limit", "2").exit_code == 0
    assert [r[0] for r in result_rows(engine)[4:]] == ids[1:]


def test_rescreen_changed_with_jobs_is_id_ordered(engine, monkeypatch) -> None:
    names = [f"E{i}" for i in range(6)]
    ids, _ = _screened(engine, monkeypatch, *names)
    changed = [i for i in ids if i != ids[2]]
    for entity_id in changed:
        add_page(engine, entity_id, "more", [(0, "more text")])
    fake = SlowLLM({name: answer(in_scope=False, segments=[]) for name in names}, delay=0.1)
    use_llm(monkeypatch, fake)

    result = invoke("--rescreen-changed", "--jobs", "3")

    assert result.exit_code == 0, result.output
    assert 1 < fake.peak <= 3
    assert [r[0] for r in result_rows(engine)[6:]] == changed
    assert "unchanged 1" in result.output.splitlines()


def test_rescreen_changed_screens_once_when_the_old_input_is_unknown(engine, monkeypatch) -> None:
    from core.runs import WorkUnit

    (entity_id,), fake = _screened(engine, monkeypatch, "Acme")
    with Session(engine) as session, session.begin():
        session.execute(sa.delete(WorkUnit))  # a verdict older than the work units

    assert invoke("--rescreen-changed").exit_code == 0
    assert invoke("--rescreen-changed").exit_code == 0
    assert len(fake.calls) == 1


def test_rescreen_changed_leaves_a_status_without_a_verdict_alone(engine, monkeypatch) -> None:
    entity_id = seed_entity(engine, "Acme", [[(0, "text")]], status="out_of_scope")
    fake = FakeLLM({"Acme": answer()})
    use_llm(monkeypatch, fake)

    assert invoke("--rescreen-changed").exit_code == 0
    assert fake.calls == []
    assert entity_status(engine, entity_id) == "out_of_scope"


def test_rescreen_changed_keeps_the_verdict_when_the_text_is_gone(engine, monkeypatch) -> None:
    (entity_id,), fake = _screened(engine, monkeypatch, "Acme")
    with Session(engine) as session, session.begin():
        session.execute(sa.delete(ChunkRow))

    result = invoke("--rescreen-changed")

    assert result.exit_code == 0, result.output
    assert f"skipped {entity_id} no-text" in result.output.splitlines()
    assert fake.calls == []
    assert entity_status(engine, entity_id) == "in_scope"


# --- SC-06: too little text to decide ----------------------------------------------


@pytest.mark.parametrize("in_scope", [True, False])
@pytest.mark.parametrize("confidence", [0.2, 0.95])
def test_too_little_text_is_stored_apart_and_owed_only_on_change(
    engine, monkeypatch, in_scope: bool, confidence: float
) -> None:
    entity_id = seed_entity(engine, "Acme", [[(0, "welcome")]])
    thin = answer(enough_text=False, in_scope=in_scope, confidence=confidence)
    use_llm(monkeypatch, FakeLLM({"Acme": thin}))

    result = invoke()

    assert result.exit_code == 0, result.output
    assert result.output.splitlines() == [
        f"ok {entity_id} insufficient_text {confidence:.2f} -",
        "screened 1 skipped 0 errors 0",
    ]
    assert [r[2:] for r in result_rows(engine)] == [(in_scope, [], confidence, False)]
    assert entity_status(engine, entity_id) == "insufficient_text"

    fake = FakeLLM({"Acme": answer()})
    use_llm(monkeypatch, fake)
    unchanged = invoke("--rescreen-changed")
    assert unchanged.output.splitlines() == ["unchanged 1", "screened 0 skipped 0 errors 0"]
    assert fake.calls == []

    add_page(engine, entity_id, "more", [(0, "what the entity does")])
    assert invoke("--rescreen-changed").exit_code == 0
    assert len(fake.calls) == 1
    assert entity_status(engine, entity_id) == "in_scope"


def test_verdict_of_the_old_prompt_is_asked_again_once_with_the_flag(engine, monkeypatch) -> None:
    with monkeypatch.context() as old:
        old.setattr(cli.screen_mod, "PROMPT_VERSION", "v1")
        (entity_id,), fake = _screened(engine, old, "Acme")
    use_llm(monkeypatch, fake)

    assert invoke().output.splitlines() == ["screened 0 skipped 0 errors 0"]
    assert fake.calls == []  # a plain run takes unscreened entities only

    assert "screened 1 skipped 0 errors 0" in invoke("--rescreen-changed").output
    assert "unchanged 1" in invoke("--rescreen-changed").output
    assert len(fake.calls) == 1
    assert entity_status(engine, entity_id) == "out_of_scope"


# --- SC-08: screen at temperature 0 ------------------------------------------------


def _pre_sc08_digest(scope_id: str, text: str, *, cloud: bool = False) -> str:
    """The unit digest of verdicts taken with the server's default sampling."""
    return hashlib.sha256(f"{scope_id}\0{text}".encode()).hexdigest()


def test_screen_request_carries_temperature_zero(engine, monkeypatch) -> None:
    import adapters.llm as llm_module

    entity_id = seed_entity(engine, "Acme", [[(0, "page text")]])
    bodies: list[dict[str, Any]] = []

    def transport(url: str, *, headers: Any, body: bytes, timeout: float) -> Any:
        bodies.append(json.loads(body))
        reply = {
            "choices": [{"message": {"content": json.dumps(answer())}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }
        return llm_module.HttpResponse(200, json.dumps(reply).encode())

    monkeypatch.setattr(llm_module, "urllib_transport", transport)

    result = invoke()

    assert result.exit_code == 0, result.output
    assert entity_status(engine, entity_id) == "in_scope"
    assert [body.get("temperature") for body in bodies] == [0.0]


def test_screen_digest_differs_from_the_one_without_temperature(monkeypatch) -> None:
    current = cli._screen_unit_digest("example", "some text")
    assert current != _pre_sc08_digest("example", "some text")
    monkeypatch.setattr(cli.screen_mod, "SCREEN_TEMPERATURE", 0.5)
    assert cli._screen_unit_digest("example", "some text") != current


def test_cloud_screen_digest_differs_from_the_local_one() -> None:
    local = cli._screen_unit_digest("example", "some text")
    cloud = cli._screen_unit_digest("example", "some text", cloud=True)
    assert cloud != local
    assert cloud != _pre_sc08_digest("example", "some text")
    assert cloud == cli._screen_unit_digest("example", "some text", cloud=True)


def test_verdict_under_the_old_digest_is_screened_again_once(engine, monkeypatch) -> None:
    with monkeypatch.context() as old:
        old.setattr(cli, "_screen_unit_digest", _pre_sc08_digest)
        (entity_id,), _ = _screened(engine, old, "Acme")
    fake = FakeLLM({"Acme": answer(in_scope=False, segments=[])})
    use_llm(monkeypatch, fake)

    plain = invoke()

    assert plain.exit_code == 0, plain.output
    assert plain.output.splitlines() == ["screened 0 skipped 0 errors 0"]
    assert fake.calls == []
    assert entity_status(engine, entity_id) == "in_scope"

    second = invoke("--rescreen-changed")

    assert second.exit_code == 0, second.output
    assert "screened 1 skipped 0 errors 0" in second.output
    assert len(fake.calls) == 1
    assert entity_status(engine, entity_id) == "out_of_scope"

    third = invoke("--rescreen-changed")

    assert third.exit_code == 0, third.output
    assert "unchanged 1" in third.output.splitlines()
    assert len(fake.calls) == 1


def test_cloud_flag_screens_on_cloud_seam_only(engine, monkeypatch) -> None:
    """SC-06: ``--cloud`` builds the screen model from the cloud seam, never the local one."""
    eid = seed_entity(engine, "Acme", [[(0, "Acme page text")]])
    fake = FakeLLM({"Acme": answer(segments=["agency"])})
    monkeypatch.setattr(cli, "_make_screen_cloud_llm", lambda settings, db: fake)

    def no_local(settings, db):  # type: ignore[no-untyped-def]
        raise AssertionError("local seam used")

    monkeypatch.setattr(cli, "_make_screen_llm", no_local)
    result = invoke("--cloud")
    assert result.exit_code == 0, result.output
    assert len(fake.calls) == 1
    assert entity_status(engine, eid) == "in_scope"


def test_cloud_seam_builds_cloud_backend_with_run_budget(monkeypatch, tmp_path) -> None:
    """The cloud seam goes through build_llm("cloud") with the run budget and no temperature."""
    from core.config import load_settings

    monkeypatch.setenv("DM_LLM_BUDGET_USD", "6")
    settings = load_settings(tmp_path / "none.env")
    seen: list[tuple[str, dict[str, Any]]] = []

    def fake_build(settings, backend, **kwargs):  # type: ignore[no-untyped-def]
        seen.append((backend, kwargs))
        return "llm"

    monkeypatch.setattr(cli, "build_llm", fake_build)
    assert cli._make_screen_cloud_llm(settings, "sqlite://") == "llm"
    backend, kwargs = seen[0]
    assert backend == "cloud"
    assert kwargs["budget_usd"] == 6.0
    assert kwargs.get("temperature") is None


def test_cloud_ledger_refusal_exits_2_before_any_run(engine, monkeypatch) -> None:
    """A CS-01 ledger refusal is bad setup: exit 2, no run row, entity stays unscreened."""
    from adapters.llm import CloudSpendRefused

    eid = seed_entity(engine, "Acme", [[(0, "Acme page text")]])

    def refuse(settings, backend, **kwargs):  # type: ignore[no-untyped-def]
        raise CloudSpendRefused("cloud spend cap reached")

    monkeypatch.setattr(cli, "build_llm", refuse)
    result = invoke("--cloud")
    assert result.exit_code == 2, result.output
    assert "cloud spend cap reached" in result.output
    with Session(engine) as session:
        assert session.scalars(sa.select(Run)).all() == []
    assert entity_status(engine, eid) == STATUS_UNSCREENED


def test_paid_local_route_over_the_cap_exits_2_before_any_run(
    engine, monkeypatch, tmp_path
) -> None:
    """SCREEN-717: ``screen`` without ``--cloud`` on a local route with a rate is guarded too."""
    ledger = tmp_path / "spend.jsonl"
    ledger.write_text('{"kind": "baseline", "cost_usd": 99}\n')
    monkeypatch.setenv("DM_CLOUD_SPEND_LEDGER", str(ledger))
    monkeypatch.setenv("DM_CLOUD_TOTAL_BUDGET_USD", "25")
    monkeypatch.setenv("DM_LOCAL_COST_PER_MTOK_IN", "1")
    eid = seed_entity(engine, "Acme")  # no text: never a call, even without the guard
    result = invoke()
    assert result.exit_code == 2, result.output
    assert "error: cumulative cloud spend 99.0000 USD" in result.output
    with Session(engine) as session:
        assert session.scalars(sa.select(Run)).all() == []
    assert entity_status(engine, eid) == STATUS_UNSCREENED
