"""Pre-flight cost figures measured on stored ``llm_call`` rows (BG-03).

:func:`core.gold_pick.worst_case_cost` prices every UTF-8 byte as a token and the full
``max_tokens`` for every call, which is many times the cost of a real run. A
:class:`CostProfile` holds what earlier calls of one (model, purpose) used: the
:data:`QUANTILE` of input tokens per prompt byte and of output tokens. :func:`estimate_cost`
applies :data:`SAFETY_MARGIN` to both and never exceeds the worst case, part by part.

Only calls with status ``ok`` that were no cache hit and carry usage counters count, and only
the newest :data:`MAX_ROWS` of them, so memory is bounded. The input part also needs
``llm_call.prompt_bytes`` (NULL on rows older than BG-03). A part with fewer than
:data:`MIN_ROWS` rows keeps the worst case. The output part reads only calls made with the same
reasoning setting (JUDGECUT-781): cheap calls with limited reasoning must not lower the figure of a
run without the limit.

This is an estimate, not a bound: the hard limit of a run is ``adapters.llm.BudgetedLLM``.
Production caller: ``landscape understand`` (:func:`app.cli.run_understand`), once per model and
purpose and run.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Final

import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from core.gold_pick import _PROMPT_OVERHEAD_TOKENS
from core.llm_calls import OK, LlmCall

MIN_ROWS: Final = 30
MAX_ROWS: Final = 500
QUANTILE: Final = 0.95
SAFETY_MARGIN: Final = 1.25


@dataclass(frozen=True)
class CostProfile:
    """Measured figures of one (model, purpose); ``None`` means the worst case for that part."""

    tokens_per_byte: float | None
    input_rows: int
    tokens_out: int | None
    output_rows: int

    @property
    def measured(self) -> bool:
        """Whether at least one part is measured."""
        return self.tokens_per_byte is not None or self.tokens_out is not None

    @property
    def basis(self) -> str:
        """Operator text: where the input and the output figure come from."""

        def part(value: float | None, rows: int) -> str:
            return "worst case" if value is None else f"measured ({rows} rows)"

        return (
            f"input {part(self.tokens_per_byte, self.input_rows)},"
            f" output {part(self.tokens_out, self.output_rows)}"
        )

    def input_tokens(self, prompt_bytes: int) -> int:
        """Planned input tokens of one call; at most bytes plus the prompt overhead."""
        _require_count("prompt_bytes", prompt_bytes)
        bound = prompt_bytes + _PROMPT_OVERHEAD_TOKENS
        if self.tokens_per_byte is None:
            return bound
        return min(bound, math.ceil(prompt_bytes * self.tokens_per_byte * SAFETY_MARGIN))

    def output_tokens(self, max_tokens: int) -> int:
        """Planned output tokens of one call; at most ``max_tokens``."""
        _require_count("max_tokens", max_tokens)
        if self.tokens_out is None:
            return max_tokens
        return min(max_tokens, math.ceil(self.tokens_out * SAFETY_MARGIN))


UNMEASURED: Final = CostProfile(None, 0, None, 0)


def _require_count(name: str, value: object, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def _require_line(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip() or "\r" in value or "\n" in value:
        raise ValueError(f"{name} must be a non-blank single-line string")
    return value


def _require_rate(name: str, value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a finite number >= 0")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{name} must be a finite number >= 0") from exc
    if not math.isfinite(number) or number < 0:
        raise ValueError(f"{name} must be a finite number >= 0")
    return number


def _upper_quantile[T: (int, float)](values: list[T]) -> T:
    """Nearest-rank :data:`QUANTILE` of a nonempty list."""
    return sorted(values)[math.ceil(QUANTILE * len(values)) - 1]


def load_profile(
    engine: Engine, model: str, purpose: str, *, reasoning: str | None = None
) -> CostProfile:
    """Read the newest usable rows of ``(model, purpose)``; two queries of at most MAX_ROWS.

    ``reasoning`` is the setting the planned calls send (``llm_call.reasoning``; None = not sent)
    and selects the rows of the output part; the input part does not depend on it."""
    _require_line("model", model)
    _require_line("purpose", purpose)
    usable = (
        LlmCall.model == model,
        LlmCall.purpose == purpose,
        LlmCall.status == OK,
        LlmCall.cache_hit.is_(False),
        LlmCall.tokens_in > 0,
        LlmCall.tokens_out > 0,
    )
    newest = (LlmCall.id.desc(),)
    with Session(engine) as session:
        outputs = list(
            session.scalars(
                sa.select(LlmCall.tokens_out)
                .where(*usable, LlmCall.reasoning.is_not_distinct_from(reasoning))
                .order_by(*newest)
                .limit(MAX_ROWS)
            )
        )
        ratios = [
            tokens / size
            for tokens, size in session.execute(
                sa.select(LlmCall.tokens_in, LlmCall.prompt_bytes)
                .where(*usable, LlmCall.prompt_bytes > 0)
                .order_by(*newest)
                .limit(MAX_ROWS)
            )
            if size
        ]
    has_in, has_out = len(ratios) >= MIN_ROWS, len(outputs) >= MIN_ROWS
    return CostProfile(
        tokens_per_byte=_upper_quantile(ratios) if has_in else None,
        input_rows=len(ratios) if has_in else 0,
        tokens_out=_upper_quantile(outputs) if has_out else None,
        output_rows=len(outputs) if has_out else 0,
    )


def estimate_cost(
    prompt_bytes: int,
    profile: CostProfile,
    *,
    rate_in: float,
    rate_out: float,
    max_tokens: int,
) -> float:
    """Planned USD of one call; :data:`UNMEASURED` gives exactly ``worst_case_cost``."""
    _require_count("prompt_bytes", prompt_bytes)
    if not isinstance(profile, CostProfile):
        raise ValueError("profile must be a CostProfile")
    rate_in = _require_rate("rate_in", rate_in)
    rate_out = _require_rate("rate_out", rate_out)
    _require_count("max_tokens", max_tokens)
    tokens_in = profile.input_tokens(prompt_bytes)
    tokens_out = profile.output_tokens(max_tokens)
    return tokens_in / 1_000_000 * rate_in + tokens_out / 1_000_000 * rate_out


def run_cost(engine: Engine, run_id: int) -> float:
    """USD logged for one run, failed calls included."""
    _require_count("run_id", run_id, 1)
    with Session(engine) as session:
        return float(
            session.scalar(
                sa.select(sa.func.coalesce(sa.func.sum(LlmCall.cost), 0.0)).where(
                    LlmCall.run_id == run_id
                )
            )
            or 0.0
        )
