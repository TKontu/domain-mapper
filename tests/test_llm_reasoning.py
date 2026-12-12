"""TAX-699: the reasoning switch of a named model: request, refusal and call record (offline)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa

from adapters.llm import HttpResponse, LlmSchemaError, build_named_llm
from core import model_routing as mr
from core.config import load_settings
from core.llm_calls import LlmCall
from core.migrate import migrate_additive
from core.runs import Run
from tests.test_named_judges import _env
from tests.test_understand import engine  # noqa: F401


class _Endpoint:
    """Builds a named extractor on a fake transport and keeps the request bodies."""

    def __init__(self, monkeypatch, tmp_path: Path, db) -> None:  # noqa: ANN001
        _env(monkeypatch, DM_CLOUD_SPEND_LEDGER=str(tmp_path / "ledger.jsonl"))
        self.monkeypatch, self.env, self.db = monkeypatch, tmp_path / "none.env", db
        self.bodies: list[dict[str, Any]] = []
        self.usage: dict[str, Any] = {"prompt_tokens": 10, "completion_tokens": 7}
        self.finish = "stop"
        with sa.orm.Session(db) as session, session.begin():
            run = Run(stage="t", status="running")
            session.add(run)
            session.flush()
            self.run_id = run.id

    def _post(self, url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
        self.bodies.append(json.loads(body))
        choice = {"message": {"content": "{}"}, "finish_reason": self.finish}
        reply = {"choices": [choice], "usage": self.usage}
        return HttpResponse(status=200, body=json.dumps(reply).encode())

    def call(self, model: str = "deepseek/deepseek-v4-flash", **kwargs: Any) -> Any:
        self.monkeypatch.setenv("DM_EXTRACTOR_MODEL", model)
        s = load_settings(self.env)
        llm = build_named_llm(
            s, mr.resolve(s, mr.EXTRACTOR), db=self.db, budget_usd=5, transport=self._post, **kwargs
        )
        return llm.complete("p", purpose="t", run_id=self.run_id, json_schema={"type": "object"})

    def rows(self) -> list[tuple[str | None, int | None, int]]:
        with sa.orm.Session(self.db) as session:
            found = session.execute(
                sa.select(LlmCall.reasoning, LlmCall.tokens_reasoning, LlmCall.tokens_out).order_by(
                    LlmCall.id
                )
            )
            return [(a, b, c) for a, b, c in found]


@pytest.fixture
def endpoint(monkeypatch, tmp_path: Path, engine) -> _Endpoint:  # noqa: F811
    return _Endpoint(monkeypatch, tmp_path, engine)


def test_field_is_sent_only_when_set(endpoint: _Endpoint) -> None:
    endpoint.call()
    endpoint.call(reasoning="on")
    endpoint.call(reasoning="off")
    unset, on, off = endpoint.bodies
    assert "thinking" not in unset
    assert on == {**unset, "thinking": {"type": "enabled"}}
    assert off == {**unset, "thinking": {"type": "disabled"}}


def test_setting_is_part_of_the_call_record(endpoint: _Endpoint) -> None:
    for reasoning in (None, "on", "off"):
        endpoint.call(reasoning=reasoning)
    assert [r[0] for r in endpoint.rows()] == [None, "on", "off"]


@pytest.mark.parametrize("model", ["kimi/kimi-k2", "gateway/deepseek-v4-flash"])
def test_unknown_provider_is_refused_before_any_call(endpoint: _Endpoint, model: str) -> None:
    for reasoning in ("on", "off"):
        with pytest.raises(ValueError, match="reasoning"):
            endpoint.call(model, reasoning=reasoning)
    assert endpoint.bodies == [] and endpoint.rows() == []
    endpoint.call(model)  # unset stays possible
    assert len(endpoint.bodies) == 1


def test_reasoning_tokens_are_recorded_also_for_a_cut_off_answer(endpoint: _Endpoint) -> None:
    assert endpoint.call().tokens_reasoning is None  # not reported is unknown, not 0
    endpoint.usage["completion_tokens_details"] = {"reasoning_tokens": 5}
    assert endpoint.call().tokens_reasoning == 5
    endpoint.finish = "length"
    with pytest.raises(LlmSchemaError, match="truncated"):
        endpoint.call()
    for odd in (None, [], {}, {"reasoning_tokens": "5"}, {"reasoning_tokens": -1}):
        endpoint.finish, endpoint.usage["completion_tokens_details"] = "stop", odd
        assert endpoint.call().tokens_reasoning is None
    assert endpoint.rows()[:3] == [(None, None, 7), (None, 5, 7), (None, 5, 7)]


def test_old_call_table_gains_the_columns(tmp_path: Path) -> None:
    db = sa.create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    try:
        migrate_additive(db)
        with db.begin() as conn:
            for column in ("reasoning", "tokens_reasoning"):
                conn.execute(sa.text(f"ALTER TABLE llm_call DROP COLUMN {column}"))
        assert len(migrate_additive(db).statements) == 2
    finally:
        db.dispose()
