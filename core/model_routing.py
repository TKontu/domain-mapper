"""RD-00 named model settings (D-017, Op r500): role -> model -> provider endpoint.

Each role (extractor, judge, judge2, verifier) names one model as ``provider/model``; a name
without a known provider prefix runs on the gateway (``DM_LLM_GATEWAY_URL``). Providers come
from the settings' provider table (:class:`core.config.Provider`), so no model family or vendor is
hard-coded here. The family of a model is its ``DM_MODEL_FAMILIES`` override, else the name
prefix (:func:`core.support_check.model_family`). Per-model rates come from ``DM_MODEL_RATES``.
A command that calls a role first passes it to :func:`require_explicit_provider` (ROUTE-692).

Production callers (:mod:`app.cli`): ``support-check --judge model|model2``, ``dossier-extract``,
``capability-taxonomy``, ``capability-judge`` and ``understand --extractor-model``, which build the
client with :func:`adapters.llm.build_named_llm`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Final

from core.config import GATEWAY_PROVIDER, Settings

EXTRACTOR: Final = "extractor"
JUDGE: Final = "judge"
JUDGE2: Final = "judge2"
VERIFIER: Final = "verifier"
ANTHROPIC_NAMES: Final = frozenset({"anthropic", "claude"})
ROLE_SETTING: Final = {
    EXTRACTOR: "DM_EXTRACTOR_MODEL",
    JUDGE: "DM_JUDGE_MODEL",
    JUDGE2: "DM_JUDGE2_MODEL",
    VERIFIER: "DM_VERIFIER_MODEL",
}


class ModelRoutingError(ValueError):
    """A named model cannot be resolved, or the judges are not independent."""


@dataclass(frozen=True)
class NamedModel:
    """One resolved role: model name sent to the endpoint, its family, endpoint and rates.

    ``prefixed``: the setting named the provider (or ``gateway``) itself, so the route is chosen.
    """

    role: str
    setting: str
    provider: str
    model: str
    family: str
    base_url: str
    api_key: str | None = field(default=None, repr=False)
    schema_mode: str = "response_format"
    rate_in: float = 0.0
    rate_out: float = 0.0
    prefixed: bool = False


def family_of(settings: Settings, model: str) -> str:
    """Family of ``model``: its ``DM_MODEL_FAMILIES`` entry, else the name prefix."""
    from core.support_check import model_family  # local: support_check imports heavy modules

    for name, fam in settings.model_families:
        if name == model:
            return fam.strip().lower()
    return model_family(model)


def _model_tokens(model: str) -> Iterable[str]:
    segments = model.split("/")
    for seg in segments:
        yield from seg.split(".")
    tail = segments[-1]
    for sep in ("-", ":"):
        tail = tail.split(sep, 1)[0]
    yield from tail.split(".")


def is_anthropic(named: NamedModel) -> bool:
    """Whether ``named`` is an Anthropic model: by family, provider, or ``/``/``.``-separated
    vendor or model token (e.g. ``anthropic/...``, ``us.anthropic.claude-...``) whatever
    ``DM_MODEL_FAMILIES`` says."""
    tokens = (named.family, named.provider, *_model_tokens(named.model))
    return any(t.strip().lower() in ANTHROPIC_NAMES for t in tokens)


def role_value(settings: Settings, role: str) -> str | None:
    """The configured ``provider/model`` text of ``role``; the extractor falls back to the
    cloud model that extracted the stored cells (``DM_CLOUD_LLM_MODEL``)."""
    if role == EXTRACTOR:
        return settings.extractor_model or settings.cloud_llm_model
    if role == JUDGE:
        return settings.judge_model
    if role == JUDGE2:
        return settings.judge2_model
    if role == VERIFIER:
        return settings.verifier_model
    raise ModelRoutingError(f"unknown model role {role!r}")


def resolve(settings: Settings, role: str) -> NamedModel:
    """Resolve ``role`` to its endpoint; :class:`ModelRoutingError` when unset or unknown."""
    setting = ROLE_SETTING.get(role)
    value = role_value(settings, role)
    if setting is None or value is None or not value.strip():
        raise ModelRoutingError(f"{setting or role} is not set")
    value = value.strip()
    prefix, sep, rest = value.partition("/")
    table = {p.name: p for p in settings.providers}
    prefixed = True
    if sep and prefix.lower() in table:
        provider = table[prefix.lower()]
        name, base_url, key, mode, model = (
            provider.name, provider.base_url, provider.api_key, provider.schema_mode, rest.strip()
        )  # fmt: skip
    elif sep and prefix.lower() == GATEWAY_PROVIDER:
        name, base_url, key, mode, model = (
            GATEWAY_PROVIDER, settings.llm_gateway_url, settings.llm_gateway_api_key,
            "response_format", rest.strip(),
        )  # fmt: skip
    else:
        name, base_url, key, mode, model = (
            GATEWAY_PROVIDER, settings.llm_gateway_url, settings.llm_gateway_api_key,
            "response_format", value,
        )  # fmt: skip
        prefixed = False
    if not model:
        raise ModelRoutingError(f"{setting} names no model after the provider prefix")
    rate_in = rate_out = 0.0
    for r in settings.model_rates:
        if r.model == model:
            rate_in, rate_out = r.per_mtok_in, r.per_mtok_out
            break
    return NamedModel(
        role=role,
        setting=setting,
        provider=name,
        model=model,
        family=family_of(settings, model),
        base_url=base_url,
        api_key=key,
        schema_mode=mode,
        rate_in=rate_in,
        rate_out=rate_out,
        prefixed=prefixed,
    )


def require_explicit_provider(settings: Settings, called: Iterable[NamedModel]) -> None:
    """Refuse a role about to be called that reaches the gateway only for lack of a prefix.

    Raises :class:`ModelRoutingError` when its name has no provider prefix while its family is a
    configured provider (ROUTE-692). Pass only the roles the command calls: :func:`resolve` stays
    silent, since a role resolved just to compare families may be unprefixed.
    """
    providers = {p.name for p in settings.providers}
    for m in called:
        if not m.prefixed and m.family in providers:
            raise ModelRoutingError(
                f"{m.setting} ({m.model}) has no provider prefix but {m.family!r} is a configured"
                f" provider; set {m.setting} to {m.family}/{m.model} or, to use the gateway,"
                f" {GATEWAY_PROVIDER}/{m.model}"
            )


def check_independence(settings: Settings, judge_role: str) -> list[NamedModel]:
    """Resolve the extractor and the judges; raise when a judge shares a family.

    The judge of ``judge_role`` must differ in family from the extractor. When both
    ``DM_JUDGE_MODEL`` and ``DM_JUDGE2_MODEL`` are set (D-017 strong/red_flag two-judge rule),
    the two judges must differ from each other and from the extractor. Returns the resolved
    judges (the one of ``judge_role`` first).
    """
    extractor = resolve(settings, EXTRACTOR)
    chosen = resolve(settings, judge_role)
    judges = [chosen]
    other_role = JUDGE2 if judge_role == JUDGE else JUDGE
    if role_value(settings, other_role):
        judges.append(resolve(settings, other_role))
    for j in judges:
        if not j.family or j.family == extractor.family:
            raise ModelRoutingError(
                f"{j.setting} ({j.model}) shares family {j.family or '?'!r} with the extractor"
                f" {extractor.setting} ({extractor.model}); the judge must be another family"
            )
    if len(judges) == 2 and judges[0].family == judges[1].family:
        raise ModelRoutingError(
            f"DM_JUDGE_MODEL and DM_JUDGE2_MODEL share family {judges[0].family!r};"
            " the two judges for strong/red_flag must be different families"
        )
    return judges
