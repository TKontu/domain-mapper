"""Runtime settings loaded from ``DM_*`` environment variables.

An optional ``.env`` file can seed the values; real environment variables always
override it. Values are validated once at load time so a bad deployment fails
fast instead of halfway through a run. The cloud API key is optional and never
included in the settings object's ``repr``/``str``.
"""

from __future__ import annotations

import math
import os
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

ENV_PREFIX = "DM_"
DEFAULT_ENV_FILE = ".env"

DEFAULT_LLM_GATEWAY_URL = "http://localhost:8000/v1"
DEFAULT_LOCAL_MODEL = "local-model"
# Assess verifier (§6 routing: a different model family from the local extractor).
DEFAULT_VERIFIER_MODEL = "verifier-model"
DEFAULT_EMBEDDING_URL = "http://localhost:8001/v1"
DEFAULT_RERANKER_URL = "http://localhost:8002/v1"
# Embedding/rerank backend (EQ-03 rank 3, D-008): "http" services, or "local"
# in-process models (needs `uv sync --extra embed`).
EMBED_BACKENDS = ("http", "local")
DEFAULT_EMBED_BACKEND = "http"
DEFAULT_CLOUD_LLM_MODEL = "cloud-model"
DEFAULT_LLM_BUDGET_USD = 0.0
# Cumulative cloud spend cap across all runs, read from the CS-01 ledger.
DEFAULT_CLOUD_CUMULATIVE_CAP_USD = 25.0
# Cloud output-token cap (CV-10); matches adapters.llm.DEFAULT_MAX_TOKENS.
DEFAULT_CLOUD_MAX_TOKENS = 1024
# Token cost rates in USD per million tokens; 0.0 keeps spend untracked.
DEFAULT_COST_PER_MTOK = 0.0
DEFAULT_MAX_CRAWL_CONCURRENCY = 2
# Per-request LLM timeout in seconds; equals adapters.llm.DEFAULT_TIMEOUT_SECONDS.
DEFAULT_LLM_TIMEOUT_S = 60.0
# Local compose `db` placeholders (host/port/user/database); the password is set
# in .env, so it is not part of the default URL.
DEFAULT_DATABASE_URL = "postgresql+psycopg://domain_mapper@localhost:5432/domain_mapper"
# RD-00 named models (Op r500): OpenAI-compatible cloud providers read from DM_<NAME>_BASE_URL /
# DM_<NAME>_API_KEY / DM_<NAME>_SCHEMA_MODE; the list itself is a setting (DM_PROVIDERS).
DEFAULT_PROVIDERS = ("deepseek", "kimi", "minimax")
# "gateway" is the existing DM_LLM_GATEWAY_URL; it is always in the provider table.
GATEWAY_PROVIDER = "gateway"
PROVIDER_SCHEMA_MODES = ("json_object", "response_format", "guided_json")


@dataclass(frozen=True)
class Provider:
    """One OpenAI-compatible endpoint of the provider table; the key never reaches ``repr``."""

    name: str
    base_url: str
    api_key: str | None = field(default=None, repr=False)
    schema_mode: str = "json_object"


@dataclass(frozen=True)
class ModelRate:
    """USD per million tokens in/out for one model name (DM_MODEL_RATES)."""

    model: str
    per_mtok_in: float
    per_mtok_out: float


@dataclass(frozen=True)
class Settings:
    """Validated, immutable engine settings."""

    llm_gateway_url: str = DEFAULT_LLM_GATEWAY_URL
    llm_gateway_api_key: str | None = field(default=None, repr=False)
    local_model: str = DEFAULT_LOCAL_MODEL
    verifier_model: str = DEFAULT_VERIFIER_MODEL
    embedding_url: str = DEFAULT_EMBEDDING_URL
    reranker_url: str = DEFAULT_RERANKER_URL
    embed_backend: str = DEFAULT_EMBED_BACKEND
    cloud_api_key: str | None = field(default=None, repr=False)
    cloud_llm_model: str = DEFAULT_CLOUD_LLM_MODEL
    llm_budget_usd: float = DEFAULT_LLM_BUDGET_USD
    local_cost_per_mtok_in: float = DEFAULT_COST_PER_MTOK
    local_cost_per_mtok_out: float = DEFAULT_COST_PER_MTOK
    cloud_cost_per_mtok_in: float = DEFAULT_COST_PER_MTOK
    cloud_cost_per_mtok_out: float = DEFAULT_COST_PER_MTOK
    max_crawl_concurrency: int = DEFAULT_MAX_CRAWL_CONCURRENCY
    llm_timeout_s: float = DEFAULT_LLM_TIMEOUT_S
    local_max_tokens: int | None = None
    verifier_max_tokens: int | None = None
    cloud_max_tokens: int = DEFAULT_CLOUD_MAX_TOKENS
    database_url: str = field(default=DEFAULT_DATABASE_URL, repr=False)
    # CS-01: cumulative cloud-spend ledger (JSON Lines); unset refuses every cloud build.
    cloud_spend_ledger: str | None = None
    cloud_cumulative_cap_usd: float = DEFAULT_CLOUD_CUMULATIVE_CAP_USD
    cloud_run_estimate_usd: float | None = None
    # RD-00 named model settings ("provider/model"; a bare name means the gateway).
    extractor_model: str | None = None
    judge_model: str | None = None
    judge2_model: str | None = None
    providers: tuple[Provider, ...] = ()
    model_rates: tuple[ModelRate, ...] = ()
    # Explicit model -> family overrides (DM_MODEL_FAMILIES); else the name prefix.
    model_families: tuple[tuple[str, str], ...] = ()


def load_settings(env_file: str | Path = DEFAULT_ENV_FILE) -> Settings:
    """Return settings from the environment, optionally seeded by ``env_file``.

    A missing ``env_file`` is not an error (fresh checkouts have no ``.env``).
    Raises ``ValueError`` naming the offending variable for malformed numbers,
    a negative budget, a non-positive LLM timeout or token cap, or a crawl concurrency below one,
    or an unknown ``DM_EMBED_BACKEND``.
    """
    file_values = _read_env_file(Path(env_file))

    def raw(name: str) -> str | None:
        key = f"{ENV_PREFIX}{name}"
        if key in os.environ:
            return os.environ[key]
        return file_values.get(key)

    cloud_key = raw("CLOUD_LLM_API_KEY")
    gateway_key = raw("LLM_GATEWAY_API_KEY")
    return Settings(
        llm_gateway_url=_text(raw("LLM_GATEWAY_URL"), DEFAULT_LLM_GATEWAY_URL),
        llm_gateway_api_key=(
            None if gateway_key is None or not gateway_key.strip() else gateway_key
        ),
        local_model=_text(raw("LOCAL_MODEL"), DEFAULT_LOCAL_MODEL),
        verifier_model=_text(raw("VERIFIER_MODEL"), DEFAULT_VERIFIER_MODEL),
        embedding_url=_text(raw("EMBEDDING_URL"), DEFAULT_EMBEDDING_URL),
        reranker_url=_text(raw("RERANKER_URL"), DEFAULT_RERANKER_URL),
        embed_backend=_parse_choice("EMBED_BACKEND", raw("EMBED_BACKEND"), EMBED_BACKENDS),
        cloud_api_key=None if cloud_key is None or not cloud_key.strip() else cloud_key,
        cloud_llm_model=_text(raw("CLOUD_LLM_MODEL"), DEFAULT_CLOUD_LLM_MODEL),
        llm_budget_usd=_parse_float(
            "LLM_BUDGET_USD", raw("LLM_BUDGET_USD"), DEFAULT_LLM_BUDGET_USD
        ),
        local_cost_per_mtok_in=_parse_float(
            "LOCAL_COST_PER_MTOK_IN",
            raw("LOCAL_COST_PER_MTOK_IN"),
            DEFAULT_COST_PER_MTOK,
        ),
        local_cost_per_mtok_out=_parse_float(
            "LOCAL_COST_PER_MTOK_OUT",
            raw("LOCAL_COST_PER_MTOK_OUT"),
            DEFAULT_COST_PER_MTOK,
        ),
        cloud_cost_per_mtok_in=_parse_float(
            "CLOUD_COST_PER_MTOK_IN",
            raw("CLOUD_COST_PER_MTOK_IN"),
            DEFAULT_COST_PER_MTOK,
        ),
        cloud_cost_per_mtok_out=_parse_float(
            "CLOUD_COST_PER_MTOK_OUT",
            raw("CLOUD_COST_PER_MTOK_OUT"),
            DEFAULT_COST_PER_MTOK,
        ),
        max_crawl_concurrency=_parse_int(
            "MAX_CRAWL_CONCURRENCY", raw("MAX_CRAWL_CONCURRENCY"), DEFAULT_MAX_CRAWL_CONCURRENCY
        ),
        llm_timeout_s=_parse_positive_float(
            "LLM_TIMEOUT_S", raw("LLM_TIMEOUT_S"), DEFAULT_LLM_TIMEOUT_S
        ),
        local_max_tokens=_parse_optional_positive_int("LOCAL_MAX_TOKENS", raw("LOCAL_MAX_TOKENS")),
        verifier_max_tokens=_parse_optional_positive_int(
            "VERIFIER_MAX_TOKENS", raw("VERIFIER_MAX_TOKENS")
        ),
        cloud_max_tokens=_parse_int(
            "CLOUD_MAX_TOKENS", raw("CLOUD_MAX_TOKENS"), DEFAULT_CLOUD_MAX_TOKENS
        ),
        database_url=_text(raw("DATABASE_URL"), DEFAULT_DATABASE_URL),
        cloud_spend_ledger=_optional_text(raw("CLOUD_SPEND_LEDGER")),
        cloud_cumulative_cap_usd=_parse_cloud_total_budget(
            raw("CLOUD_TOTAL_BUDGET_USD"), raw("CLOUD_CUMULATIVE_CAP_USD")
        ),
        cloud_run_estimate_usd=_parse_optional_float(
            "CLOUD_RUN_ESTIMATE_USD", raw("CLOUD_RUN_ESTIMATE_USD")
        ),
        extractor_model=_optional_text(raw("EXTRACTOR_MODEL")),
        judge_model=_optional_text(raw("JUDGE_MODEL")),
        judge2_model=_optional_text(raw("JUDGE2_MODEL")),
        providers=_parse_providers(raw),
        model_rates=_parse_model_rates(raw("MODEL_RATES")),
        model_families=_parse_pairs("MODEL_FAMILIES", raw("MODEL_FAMILIES")),
    )


def _parse_providers(raw: Callable[[str], str | None]) -> tuple[Provider, ...]:
    """Provider table: every name in DM_PROVIDERS whose DM_<NAME>_BASE_URL is set."""
    listed = raw("PROVIDERS")
    names = (
        DEFAULT_PROVIDERS
        if listed is None or not listed.strip()
        else tuple(n.strip().lower() for n in listed.split(",") if n.strip())
    )
    out: list[Provider] = []
    for name in names:
        if name == GATEWAY_PROVIDER or not name.replace("_", "").isalnum():
            raise ValueError(f"{ENV_PREFIX}PROVIDERS has an invalid provider name {name!r}")
        prefix = name.upper()
        url = _optional_text(raw(f"{prefix}_BASE_URL"))
        if url is None:
            continue
        mode = raw(f"{prefix}_SCHEMA_MODE")
        out.append(
            Provider(
                name=name,
                base_url=url,
                api_key=_optional_text(raw(f"{prefix}_API_KEY")),
                schema_mode=_parse_choice(f"{prefix}_SCHEMA_MODE", mode, PROVIDER_SCHEMA_MODES),
            )
        )
    return tuple(out)


def _parse_pairs(name: str, value: str | None) -> tuple[tuple[str, str], ...]:
    """``a=b,c=d`` -> ``(("a", "b"), ("c", "d"))``; ``ValueError`` names the variable."""
    if value is None or not value.strip():
        return ()
    pairs: list[tuple[str, str]] = []
    for item in value.split(","):
        if not item.strip():
            continue
        key, sep, val = item.partition("=")
        if not sep or not key.strip() or not val.strip():
            raise ValueError(f"{ENV_PREFIX}{name} entries must be KEY=VALUE, got {item.strip()!r}")
        pairs.append((key.strip(), val.strip()))
    return tuple(pairs)


def _parse_model_rates(value: str | None) -> tuple[ModelRate, ...]:
    """DM_MODEL_RATES ``model=IN/OUT,...`` in USD per million tokens (finite, >= 0)."""
    rates: list[ModelRate] = []
    for model, spec in _parse_pairs("MODEL_RATES", value):
        rate_in, sep, rate_out = spec.partition("/")
        if not sep:
            raise ValueError(f"{ENV_PREFIX}MODEL_RATES rate for {model!r} must be IN/OUT")
        rates.append(
            ModelRate(
                model,
                _parse_float("MODEL_RATES", rate_in, 0.0),
                _parse_float("MODEL_RATES", rate_out, 0.0),
            )
        )
    return tuple(rates)


def _text(value: str | None, default: str) -> str:
    return default if value is None or not value.strip() else value


def _optional_text(value: str | None) -> str | None:
    return None if value is None or not value.strip() else value.strip()


def _parse_optional_float(name: str, value: str | None) -> float | None:
    """Return ``None`` when unset, else a finite number >= 0."""
    if value is None or not value.strip():
        return None
    return _parse_float(name, value, 0.0)


def _parse_choice(name: str, value: str | None, choices: tuple[str, ...]) -> str:
    """Return ``choices[0]`` when unset, else one of ``choices`` (case-insensitive)."""
    if value is None or not value.strip():
        return choices[0]
    parsed = value.strip().lower()
    if parsed not in choices:
        raise ValueError(f"{ENV_PREFIX}{name} must be one of {', '.join(choices)}, got {value!r}")
    return parsed


def _parse_cloud_total_budget(total: str | None, legacy: str | None) -> float:
    """Cumulative cloud cap: DM_CLOUD_TOTAL_BUDGET_USD, else legacy DM_CLOUD_CUMULATIVE_CAP_USD."""
    if total is not None and total.strip():
        return _parse_float("CLOUD_TOTAL_BUDGET_USD", total, DEFAULT_CLOUD_CUMULATIVE_CAP_USD)
    return _parse_float("CLOUD_CUMULATIVE_CAP_USD", legacy, DEFAULT_CLOUD_CUMULATIVE_CAP_USD)


def _parse_float(name: str, value: str | None, default: float) -> float:
    if value is None or not value.strip():
        return default
    try:
        parsed = float(value)
    except ValueError:
        raise ValueError(f"{ENV_PREFIX}{name} must be a number, got {value!r}") from None
    if not math.isfinite(parsed):
        raise ValueError(f"{ENV_PREFIX}{name} must be a finite number, got {value!r}")
    if parsed < 0:
        raise ValueError(f"{ENV_PREFIX}{name} must be >= 0, got {value!r}")
    return parsed


def _parse_positive_float(name: str, value: str | None, default: float) -> float:
    parsed = _parse_float(name, value, default)
    if parsed <= 0:
        raise ValueError(f"{ENV_PREFIX}{name} must be > 0, got {value!r}")
    return parsed


def _parse_int(name: str, value: str | None, default: int) -> int:
    if value is None or not value.strip():
        return default
    try:
        parsed = int(value.strip())
    except ValueError:
        raise ValueError(f"{ENV_PREFIX}{name} must be an integer, got {value!r}") from None
    if parsed < 1:
        raise ValueError(f"{ENV_PREFIX}{name} must be >= 1, got {value!r}")
    return parsed


def _parse_optional_positive_int(name: str, value: str | None) -> int | None:
    """Return ``None`` when unset, else an integer > 0 (``ValueError`` names the variable)."""
    if value is None or not value.strip():
        return None
    try:
        parsed = int(value.strip())
    except ValueError:
        raise ValueError(f"{ENV_PREFIX}{name} must be an integer, got {value!r}") from None
    if parsed <= 0:
        raise ValueError(f"{ENV_PREFIX}{name} must be > 0, got {value!r}")
    return parsed


def _read_env_file(path: Path) -> dict[str, str]:
    """Parse a minimal ``KEY=VALUE`` file; quoted values lose their surrounding quotes."""
    if not path.is_file():
        return {}
    values: dict[str, str] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("export "):
            stripped = stripped[len("export ") :].lstrip()
        key, separator, value = stripped.partition("=")
        if not separator or not key.strip():
            raise ValueError(f"{path}:{number}: expected KEY=VALUE, got {line!r}")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values
