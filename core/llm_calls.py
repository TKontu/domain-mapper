"""Per-call LLM cost/latency logging (RT-02).

Every model call writes exactly one ``llm_call`` row (ARCHITECTURE.md §5:
``id, run_id, model, purpose, prompt_hash, tokens_in, tokens_out, cost,
latency_ms, cache_hit``, plus ``created_at``, the RT-02 additions ``status``
and ``error`` and the BG-03 size ``prompt_bytes``). Rows share the run-tracking
declarative ``Base`` from :mod:`core.runs`, so ``run_id`` is a foreign key to ``run.id``.

Two entry points:

* :func:`record_llm_call` writes a row for a call already made (or for a usage
  record obtained elsewhere).
* :func:`log_llm_call` wraps the call, measures its latency in milliseconds and
  writes the row on both success and failure; the body's exception is re-raised.

One row is committed per call in its own short transaction; nothing is buffered
in memory. Prompt and response text are never stored or logged: callers hand
over the prompt, only its SHA-256 ``prompt_hash`` and UTF-8 length are kept. Error rows keep the
exception's type and message (capped), which the caller must not fill with
prompt/response content.

The module is **unwired by design**: the production caller is the ``LLM``
adapter (todo Phase 0 › Adapters).
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Final

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Mapped, Session, mapped_column

from core.runs import Base, Run

logger = logging.getLogger(__name__)

# Call outcomes. A call is ``ok`` unless its body raised.
OK: Final = "ok"
ERROR: Final = "error"
STATUSES: Final[tuple[str, ...]] = (OK, ERROR)

# Error rows are for operators; cap the column value so a huge traceback cannot
# bloat the row (matches the run-tracking tables).
MAX_ERROR_CHARS: Final = 2000
_HASH_RE: Final = re.compile(r"[0-9a-f]{64}")
# USD per call at six decimal places is finer than any provider invoices.
_COST_PRECISION: Final = 6


def _utcnow() -> datetime:
    return datetime.now(UTC)


class LlmCall(Base):
    """One logged model call; append-only, one row per call."""

    __tablename__ = "llm_call"
    __table_args__ = (
        sa.CheckConstraint("status IN ('ok', 'error')", name="ck_llm_call_status"),
        sa.CheckConstraint("latency_ms >= 0", name="ck_llm_call_latency"),
        sa.CheckConstraint("tokens_in >= 0 AND tokens_out >= 0", name="ck_llm_call_tokens"),
        sa.Index("ix_llm_call_run_created", "run_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(sa.ForeignKey("run.id"), index=True)
    model: Mapped[str] = mapped_column(sa.String(128))
    purpose: Mapped[str] = mapped_column(sa.String(64))
    # SHA-256 of the prompt; the prompt itself is never persisted.
    prompt_hash: Mapped[str] = mapped_column(sa.String(64), index=True)
    # UTF-8 length of the prompt (BG-03); NULL when only the hash was given or on older rows.
    prompt_bytes: Mapped[int | None] = mapped_column()
    tokens_in: Mapped[int] = mapped_column(default=0)
    tokens_out: Mapped[int] = mapped_column(default=0)
    cost: Mapped[float] = mapped_column(
        sa.Numeric(12, _COST_PRECISION, asdecimal=False), default=0.0
    )
    latency_ms: Mapped[int] = mapped_column(default=0)
    cache_hit: Mapped[bool] = mapped_column(default=False)
    # TAX-699: requested reasoning ('on'/'off'; NULL = not set, the model's default). With model
    # and prompt_hash it identifies what was asked.
    reasoning: Mapped[str | None] = mapped_column(sa.String(8))
    # Part of tokens_out spent on reasoning; NULL when the provider did not report it.
    tokens_reasoning: Mapped[int | None] = mapped_column()
    status: Mapped[str] = mapped_column(sa.String(8), default=OK)
    error: Mapped[str | None] = mapped_column(sa.Text)
    created_at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), default=_utcnow)


def _validate_positive_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1, got {value!r}")
    return value


def _validate_non_negative_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be an integer >= 0, got {value!r}")
    return value


def _validate_non_blank_str(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-blank string")
    if "\r" in value or "\n" in value:
        raise ValueError(f"{name} must not contain CR/LF")
    return value


def _validate_non_negative_cost(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"cost must be a finite number >= 0, got {value!r}")
    try:
        cost = float(value)
    except OverflowError as exc:
        raise ValueError(f"cost must be a finite number >= 0, got {value!r}") from exc
    if not math.isfinite(cost) or cost < 0.0:
        raise ValueError(f"cost must be a finite number >= 0, got {value!r}")
    return cost


def hash_prompt(prompt: str) -> str:
    """Return the SHA-256 hex digest stored in ``llm_call.prompt_hash``."""
    if not isinstance(prompt, str):
        raise ValueError(f"prompt must be a string, got {type(prompt).__name__}")
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def _resolve_prompt_hash(prompt: str | None, prompt_hash: str | None) -> str:
    if prompt is not None and not isinstance(prompt, str):
        raise ValueError(f"prompt must be a string or None, got {type(prompt).__name__}")
    if prompt_hash is not None:
        if not isinstance(prompt_hash, str) or _HASH_RE.fullmatch(prompt_hash) is None:
            raise ValueError("prompt_hash must be a lowercase SHA-256 hex digest")
        return prompt_hash
    if prompt is None:
        raise ValueError("record_llm_call needs a prompt or a precomputed prompt_hash")
    return hash_prompt(prompt)


def _error_text(exc: BaseException) -> str:
    text = f"{type(exc).__name__}: {exc}"
    if len(text) <= MAX_ERROR_CHARS:
        return text
    return text[: MAX_ERROR_CHARS - 1] + "…"


def _elapsed_ms(started: float) -> int:
    # Rounding can only shave a fraction of a millisecond; never negative.
    return max(0, round((time.perf_counter() - started) * 1000))


def _log_call(values: dict[str, object]) -> None:
    """Emit one structured record; prompt/response text is never passed here."""
    logger.info(
        "llm_call",
        extra={
            "call_id": values["call_id"],
            "run_id": values["run_id"],
            "model": values["model"],
            "purpose": values["purpose"],
            "prompt_hash": values["prompt_hash"],
            "tokens_in": values["tokens_in"],
            "tokens_out": values["tokens_out"],
            "cost": values["cost"],
            "latency_ms": values["latency_ms"],
            "cache_hit": values["cache_hit"],
            "status": values["status"],
        },
    )


def _write_row(session_or_engine: Session | Engine, row: LlmCall) -> int:
    """Persist one row in a short transaction and return its id."""
    if isinstance(session_or_engine, Session):
        session = session_or_engine
        if session.in_transaction():
            session.add(row)
            session.flush()
            return row.id
        with session.begin():
            session.add(row)
            session.flush()
            return row.id

    # expire_on_commit=False keeps the row readable for the log record after the
    # short transaction commits and the session closes.
    with Session(session_or_engine, expire_on_commit=False) as session, session.begin():
        session.add(row)
        session.flush()
        return row.id


def record_llm_call(
    session_or_engine: Session | Engine,
    *,
    run_id: int,
    model: str,
    purpose: str,
    prompt: str | None = None,
    prompt_hash: str | None = None,
    tokens_in: int = 0,
    tokens_out: int = 0,
    cost: float = 0.0,
    latency_ms: int = 0,
    cache_hit: bool = False,
    reasoning: str | None = None,
    tokens_reasoning: int | None = None,
    status: str = OK,
    error: str | None = None,
) -> int:
    """Write exactly one ``llm_call`` row and return its id.

    Pass ``prompt`` (hashed and measured here) or an already computed ``prompt_hash``
    (``prompt_bytes`` is then NULL); the prompt text is never stored or logged. With an
    :class:`~sqlalchemy.Engine` the row gets its own short transaction; with a
    :class:`Session` the row joins the session's open transaction, or gets a short one
    when none is open.
    """
    _validate_positive_int("run_id", run_id)
    _validate_non_blank_str("model", model)
    _validate_non_blank_str("purpose", purpose)
    resolved_prompt_hash = _resolve_prompt_hash(prompt, prompt_hash)
    _validate_non_negative_int("tokens_in", tokens_in)
    _validate_non_negative_int("tokens_out", tokens_out)
    validated_cost = _validate_non_negative_cost(cost)
    _validate_non_negative_int("latency_ms", latency_ms)
    if not isinstance(cache_hit, bool):
        raise ValueError(f"cache_hit must be a bool, got {cache_hit!r}")
    if reasoning is not None:
        _validate_non_blank_str("reasoning", reasoning)
    if tokens_reasoning is not None:
        _validate_non_negative_int("tokens_reasoning", tokens_reasoning)
    if not isinstance(status, str) or status not in STATUSES:
        raise ValueError(f"status must be one of {STATUSES}, got {status!r}")
    if error is not None:
        if not isinstance(error, str):
            raise ValueError(f"error must be a string or None, got {type(error).__name__}")
        error = error if len(error) <= MAX_ERROR_CHARS else error[: MAX_ERROR_CHARS - 1] + "…"

    row = LlmCall(
        run_id=run_id,
        model=model,
        purpose=purpose,
        prompt_hash=resolved_prompt_hash,
        prompt_bytes=None if prompt is None else len(prompt.encode("utf-8")),
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost=validated_cost,
        latency_ms=latency_ms,
        cache_hit=cache_hit,
        reasoning=reasoning,
        tokens_reasoning=tokens_reasoning,
        status=status,
        error=error,
    )
    call_id = _write_row(session_or_engine, row)
    _log_call(
        {
            "call_id": call_id,
            "run_id": row.run_id,
            "model": row.model,
            "purpose": row.purpose,
            "prompt_hash": row.prompt_hash,
            "tokens_in": row.tokens_in,
            "tokens_out": row.tokens_out,
            "cost": row.cost,
            "latency_ms": row.latency_ms,
            "cache_hit": row.cache_hit,
            "status": row.status,
        }
    )
    return call_id


@dataclass
class LlmCallUsage:
    """Usage counters the wrapped call fills in before the row is written."""

    tokens_in: int = 0
    tokens_out: int = 0
    cost: float = 0.0
    cache_hit: bool = False
    tokens_reasoning: int | None = None


@contextmanager
def log_llm_call(
    session_or_engine: Session | Engine,
    *,
    run_id: int,
    model: str,
    purpose: str,
    prompt: str | None = None,
    prompt_hash: str | None = None,
    reasoning: str | None = None,
) -> Iterator[LlmCallUsage]:
    """Wrap one model call: measure latency and write exactly one row.

    The body sets usage on the yielded :class:`LlmCallUsage`; on exit one row is
    written with the measured ``latency_ms``. If the body raises, the row is
    written with ``status='error'`` and the exception's text, then the exception
    is re-raised unchanged. A failure to write the row is logged and never masks
    the body's exception.
    """
    usage = LlmCallUsage()
    started = time.perf_counter()
    try:
        yield usage
    except BaseException as exc:
        try:
            record_llm_call(
                session_or_engine,
                run_id=run_id,
                model=model,
                purpose=purpose,
                prompt=prompt,
                prompt_hash=prompt_hash,
                tokens_in=usage.tokens_in,
                tokens_out=usage.tokens_out,
                cost=usage.cost,
                latency_ms=_elapsed_ms(started),
                cache_hit=usage.cache_hit,
                reasoning=reasoning,
                tokens_reasoning=usage.tokens_reasoning,
                status=ERROR,
                error=_error_text(exc),
            )
        except Exception:
            logger.exception("llm_call row could not be written after a failed call")
        raise
    else:
        record_llm_call(
            session_or_engine,
            run_id=run_id,
            model=model,
            purpose=purpose,
            prompt=prompt,
            prompt_hash=prompt_hash,
            tokens_in=usage.tokens_in,
            tokens_out=usage.tokens_out,
            cost=usage.cost,
            latency_ms=_elapsed_ms(started),
            cache_hit=usage.cache_hit,
            reasoning=reasoning,
            tokens_reasoning=usage.tokens_reasoning,
        )


@dataclass(frozen=True)
class CostSummaryRow:
    """One aggregate line of the CO-01 cost report: a (stage, purpose, model) group."""

    stage: str
    purpose: str
    model: str
    calls: int
    ok: int
    error: int
    tokens_in: int
    tokens_out: int
    cost: float
    mean_latency_ms: float
    max_latency_ms: int


def summarise_llm_calls(
    session: Session, run_id: int | None = None, *, since: datetime | None = None
) -> list[CostSummaryRow]:
    """Aggregate ``llm_call`` per (run.stage, purpose, model) in one GROUP BY query (CO-01).

    Rows are sorted by stage, purpose, model; error calls count in ``calls``/``error`` and in
    the latency stats. With ``run_id`` only that run's calls are included; with ``since`` only
    calls with ``created_at >= since`` (a value without offset means UTC); both filters
    intersect. Memory is bounded by the number of groups; individual call rows are never loaded.
    """
    if run_id is not None:
        _validate_positive_int("run_id", run_id)
    if since is not None and not isinstance(since, datetime):
        raise ValueError(f"since must be a datetime or None, got {type(since).__name__}")
    stmt = (
        sa.select(
            Run.stage,
            LlmCall.purpose,
            LlmCall.model,
            sa.func.count(LlmCall.id),
            sa.func.sum(sa.case((LlmCall.status == OK, 1), else_=0)),
            sa.func.sum(sa.case((LlmCall.status == ERROR, 1), else_=0)),
            sa.func.sum(LlmCall.tokens_in),
            sa.func.sum(LlmCall.tokens_out),
            sa.func.sum(LlmCall.cost),
            sa.func.avg(LlmCall.latency_ms),
            sa.func.max(LlmCall.latency_ms),
        )
        .join(Run, Run.id == LlmCall.run_id)
        .group_by(Run.stage, LlmCall.purpose, LlmCall.model)
        .order_by(Run.stage, LlmCall.purpose, LlmCall.model)
    )
    if run_id is not None:
        stmt = stmt.where(LlmCall.run_id == run_id)
    if since is not None:
        # created_at is written in UTC and SQLite stores it without an offset, dropping a
        # bound value's offset unconverted: compare in UTC.
        since_utc = since.replace(tzinfo=UTC) if since.tzinfo is None else since.astimezone(UTC)
        stmt = stmt.where(LlmCall.created_at >= since_utc)
    return [
        CostSummaryRow(
            stage=stage,
            purpose=purpose,
            model=model,
            calls=int(calls),
            ok=int(ok or 0),
            error=int(err or 0),
            tokens_in=int(tin or 0),
            tokens_out=int(tout or 0),
            cost=float(cost or 0.0),
            mean_latency_ms=float(mean or 0.0),
            max_latency_ms=int(mx or 0),
        )
        for stage, purpose, model, calls, ok, err, tin, tout, cost, mean, mx in session.execute(
            stmt
        )
    ]
