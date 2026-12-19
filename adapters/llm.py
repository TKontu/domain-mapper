"""LLM adapter: one interface over an OpenAI-compatible gateway and Anthropic (AD-01).

ARCHITECTURE.md §6 routes every model task through one interface: an
OpenAI-compatible client for the local vLLM gateway and an Anthropic client for
the cloud model. Both speak JSON over HTTP and expose the same
:meth:`LLM.complete` method.

* :class:`OpenAICompatibleLLM` posts to ``{base}/chat/completions``. Structured
  output rides on ``response_format`` (``json_schema``) or, for vLLM guided
  decoding, on the ``guided_json`` field.
* :class:`AnthropicLLM` posts to ``/v1/messages`` and offers a single ``strict`` tool whose
  ``input_schema`` is the caller's JSON schema normalised by :func:`_strict_schema`.

Every call is wrapped in :func:`core.llm_calls.log_llm_call`, so exactly one
``llm_call`` row is written per call, on success and on failure. Prompt and
response text are never stored or logged, and no exception message contains
either: provider failures surface as a status code plus a canned reason.
Transport is an injectable callable; the default uses only the standard
library's :mod:`urllib.request`, so this adds no dependency.

The module is **unwired by design**: the first production callers are the
Screen and Assess stage rows (Phase 1), which will build it with
:func:`build_llm`.
"""

from __future__ import annotations

import atexit
import copy
import json
import math
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from http.client import responses as _HTTP_REASONS
from typing import Any, Final, Literal, Protocol, cast

from sqlalchemy import Engine, make_url
from sqlalchemy.orm import Session

from core.config import Settings
from core.llm_calls import LlmCallUsage, log_llm_call

DEFAULT_TIMEOUT_SECONDS: Final = 60.0
DEFAULT_ANTHROPIC_BASE_URL: Final = "https://api.anthropic.com"
DEFAULT_MAX_TOKENS: Final = 1024
MAX_RESPONSE_BYTES: Final = 16 * 1024 * 1024
ANTHROPIC_VERSION: Final = "2023-06-01"
# The result tool's name; the response's ``tool_use`` block carries the object.
RESULT_TOOL_NAME: Final = "emit_result"

# AD-18: a POST answered with one of these transient statuses is retried HTTP_RETRIES times
# after a fixed delay. Module constants, not configuration; no Retry-After parsing.
HTTP_RETRIES: Final = 1
HTTP_RETRY_DELAY_SECONDS: Final = 2.0
HTTP_RETRY_STATUSES: Final = frozenset({408, 429, 500, 502, 503, 504, 529})

SchemaMode = Literal["response_format", "guided_json", "json_object"]
Reasoning = Literal["on", "off"]
ReasoningEffort = Literal["low"]
# TAX-699, TAX-701: request fields that set reasoning, per provider of the provider table. A
# provider belongs here only once its field is known, with only the values it documents: deepseek,
# https://api-docs.deepseek.com/guides/thinking_mode (read 2026-12-12; "disabled" also seen live,
# docs/runs/TAX-698.md); minimax, https://platform.minimax.io/docs/api-reference/text-openai-api
# (read 2026-12-12; "low" also seen live, docs/runs/TAX-700.md; it has no off switch).
REASONING_FIELDS: Final[
    Mapping[str, Mapping[Reasoning | ReasoningEffort, Mapping[str, object]]]
] = {
    "deepseek": {
        "on": {"thinking": {"type": "enabled"}},
        "off": {"thinking": {"type": "disabled"}},
    },
    "minimax": {"low": {"reasoning_effort": "low"}},
}
DbTarget = Session | Engine


@dataclass(frozen=True)
class HttpResponse:
    """A minimal HTTP response: status and raw body, nothing else."""

    status: int
    body: bytes = b""


class Transport(Protocol):
    """Injected HTTP transport; the default is :func:`urllib_transport`."""

    def __call__(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        body: bytes,
        timeout: float,
    ) -> HttpResponse: ...


class LlmError(RuntimeError):
    """A failed model call; the message never contains prompt/response text.

    ``cost`` is the billed USD of the whole ``complete`` call that raised (LB-03), summed over
    the AD-17 retry; 0 when no reply carried usage. :class:`BudgetedLLM` adds it to the spend.
    """

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.cost = 0.0


class LlmTimeout(LlmError):
    """The endpoint sent no reply within the per-request timeout (LL-05); never retried."""


class LlmSchemaError(LlmError):
    """The model's structured output was missing or not a JSON object."""


class LlmTruncated(LlmError):
    """A reply without a schema was cut at the output limit before any text (PREFLIGHT-733).

    The endpoint answered and billed the call; only the text is missing.
    """


class LlmNoText(LlmError):
    """A call with a schema was answered, billed and not cut, but holds no text (JUDGERETRY-783)."""


class LlmBudgetExceeded(LlmError):
    """The run's accumulated LLM cost reached its budget; no further call was made."""


class CloudSpendRefused(LlmError, ValueError):
    """A paid LLM route was refused before any call by the cumulative spend guard (CS-01).

    Also a ``ValueError`` so every CLI "unbuildable backend" path maps it to exit 2.
    """


@dataclass(frozen=True)
class LlmResult:
    """One completed call; ``parsed`` is set only when a schema was given."""

    text: str
    parsed: dict[str, object] | None
    tokens_in: int
    tokens_out: int
    cost: float
    cache_hit: bool
    tokens_reasoning: int | None = None  # part of tokens_out; None when not reported


class LLM(Protocol):
    """The single interface every backend implements (ARCHITECTURE.md §6)."""

    model: str

    def complete(
        self,
        prompt: str,
        *,
        purpose: str,
        run_id: int,
        json_schema: Mapping[str, object] | None = None,
    ) -> LlmResult: ...


def urllib_transport(
    url: str,
    *,
    headers: Mapping[str, str],
    body: bytes,
    timeout: float,
    max_bytes: int = MAX_RESPONSE_BYTES,
) -> HttpResponse:
    """Default transport: one stdlib POST, no redirects beyond urllib's own."""
    limit = _require_positive_int(max_bytes, "max_bytes")
    request = urllib.request.Request(url, data=body, headers=dict(headers), method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read(limit + 1)
            if len(raw) > limit:
                raise LlmError(f"response exceeds {limit} bytes")
            return HttpResponse(status=response.status, body=raw)
    except urllib.error.HTTPError as exc:
        # The error body is deliberately not read: it can echo the prompt.
        exc.close()
        return HttpResponse(status=exc.code)
    except OSError as exc:
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        if isinstance(reason, TimeoutError):
            raise LlmTimeout(f"timed out after {timeout:g} s") from None
        # Only the exception type: provider/transport text is not trusted here.
        raise LlmError(f"transport failed: {type(exc).__name__}") from None


_DEFAULT_URLLIB_TRANSPORT: Final = urllib_transport


def _require_text(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string")
    return value


def _validate_timeout(timeout: float) -> float:
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not math.isfinite(timeout)
        or timeout <= 0
    ):
        raise ValueError("timeout must be a finite number of seconds > 0")
    return float(timeout)


def _validate_rate(value: float, name: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise ValueError(f"{name} must be a finite number >= 0")
    return float(value)


def _require_positive_int(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1")
    return value


def _optional_temperature(value: float | None) -> float | None:
    """CV-10-DT: ``None`` (provider default) or a finite float in 0.0..1.0."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.0 <= value <= 1.0:
        raise ValueError("temperature must be a number between 0.0 and 1.0")
    return float(value)


def _reason_for(status: int) -> str:
    return _HTTP_REASONS.get(status, "error")


def _raise_for_status(response: HttpResponse) -> None:
    if 200 <= response.status < 300:
        return
    # A canned reason from the status line; never the response body.
    raise LlmError(f"HTTP {response.status} {_reason_for(response.status)}", status=response.status)


def _decode_body(response: HttpResponse) -> dict[str, Any]:
    try:
        payload = json.loads(response.body)
    except ValueError:
        raise LlmError("response body is not valid JSON") from None
    except RecursionError:
        raise LlmError("response body is nested too deeply") from None
    if not isinstance(payload, dict):
        raise LlmError("response body is not a JSON object")
    return cast("dict[str, Any]", payload)


def _usage_int(payload: Mapping[str, Any], *keys: str) -> int:
    value: Any = payload
    for key in keys:
        if not isinstance(value, Mapping) or key not in value:
            raise LlmError("response has no usage counters")
        value = value[key]
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise LlmError("response usage counters are malformed")
    return value


def _reasoning_tokens(payload: Mapping[str, Any]) -> int | None:
    """``usage.completion_tokens_details.reasoning_tokens``; None when absent or malformed."""
    details = payload["usage"].get("completion_tokens_details")
    value = details.get("reasoning_tokens") if isinstance(details, Mapping) else None
    return value if type(value) is int and value >= 0 else None


def reasoning_fields(provider: str, reasoning: Reasoning | ReasoningEffort) -> Mapping[str, object]:
    """Request fields that set ``reasoning`` at ``provider``; ``ValueError`` if not known."""
    known = REASONING_FIELDS.get(provider)
    if known is None:
        raise ValueError(
            f"reasoning cannot be set for provider {provider!r}; known for"
            f" {', '.join(sorted(REASONING_FIELDS))}"
        )
    if reasoning not in known:
        raise ValueError(
            f"reasoning {reasoning!r} is not known for provider {provider!r}; known:"
            f" {', '.join(known)}"
        )
    return known[reasoning]


# The whole answer is one code fence, untagged or tagged json (LLM-714).
_JSON_FENCE: Final = re.compile(r"\s*```(?:json)?\r?\n(.*)\n```\s*", re.DOTALL | re.IGNORECASE)


def _unfenced(text: str) -> str:
    """The content of the one fence around ``text``, else ``text`` unchanged.

    Text between two fences stays in the content, where :func:`_parse_structured` refuses it.
    """
    match = _JSON_FENCE.fullmatch(text)
    return text if match is None else match.group(1)


def _parse_structured(text: str, *, source: str) -> dict[str, object]:
    try:
        value = json.loads(text)
    except ValueError:
        raise LlmSchemaError(f"{source} is not valid JSON") from None
    if not isinstance(value, dict):
        raise LlmSchemaError(f"{source} is not a JSON object")
    return cast("dict[str, object]", value)


# Keywords the strict tool grammar rejects; callers re-validate ranges and lengths themselves.
_STRICT_UNSUPPORTED = frozenset(
    {
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "minLength",
        "maxLength",
    }
)


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    """``schema`` that also admits null (an optional property under strict "all required")."""
    if "anyOf" in schema:
        options = list(schema["anyOf"])
        if {"type": "null"} not in options:
            options.append({"type": "null"})
        return {**schema, "anyOf": options}
    kind = schema.get("type")
    if kind is None:
        return {"anyOf": [schema, {"type": "null"}]}
    kinds = list(kind) if isinstance(kind, list) else [kind]
    out = dict(schema)
    if "null" not in kinds:
        out["type"] = [*kinds, "null"]
    if "enum" in out and None not in out["enum"]:
        out["enum"] = [*out["enum"], None]
    return out


def _strict_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """A copy of ``schema`` meeting strict tool-use constraints (AD-16), recursively.

    Every object schema gets ``additionalProperties: false`` and lists all its properties in
    ``required``; a property the caller left optional becomes nullable instead. Keywords the
    strict grammar rejects are dropped. The caller's schema is not mutated.
    """
    out: dict[str, Any] = {}
    for key, value in schema.items():
        if key in _STRICT_UNSUPPORTED:
            continue
        if key in ("properties", "$defs", "definitions") and isinstance(value, Mapping):
            out[key] = {name: _strict_schema(sub) for name, sub in value.items()}
        elif key in ("items", "not") and isinstance(value, Mapping):
            out[key] = _strict_schema(value)
        elif key in ("anyOf", "oneOf", "allOf", "prefixItems") and isinstance(value, list):
            out[key] = [_strict_schema(sub) if isinstance(sub, Mapping) else sub for sub in value]
        else:
            out[key] = copy.deepcopy(value)
    kind = out.get("type")
    is_object = kind == "object" or (isinstance(kind, list) and "object" in kind)
    if is_object or "properties" in out:
        props: dict[str, Any] = out.setdefault("properties", {})
        required = set(out.get("required", []))
        for name in props:
            if name not in required:
                props[name] = _nullable(props[name])
        out["required"] = list(props)
        out["additionalProperties"] = False
    return out


class _BaseHttpLLM:
    """Shared configuration and cost arithmetic for the two HTTP backends."""

    model: str
    _reasoning: Reasoning | ReasoningEffort | None = None  # as requested; part of the call record

    def __init__(
        self,
        model: str,
        *,
        db: DbTarget,
        transport: Transport | None,
        timeout: float,
        cost_per_mtok_in: float,
        cost_per_mtok_out: float,
        sleep: Callable[[float], None] = time.sleep,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
    ) -> None:
        self.model = _require_text(model, "model")
        self._sleep = sleep
        self._db = db
        self.transport: Transport = urllib_transport if transport is None else transport
        self._timeout = _validate_timeout(timeout)
        self._cost_in = _validate_rate(cost_per_mtok_in, "cost_per_mtok_in")
        self._cost_out = _validate_rate(cost_per_mtok_out, "cost_per_mtok_out")
        self._max_response_bytes = _require_positive_int(max_response_bytes, "max_response_bytes")

    def _cost(self, tokens_in: int, tokens_out: int) -> float:
        return tokens_in / 1_000_000 * self._cost_in + tokens_out / 1_000_000 * self._cost_out

    def _post(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        payload: Mapping[str, object],
    ) -> dict[str, Any]:
        """POST ``payload``; retry once after a fixed delay on a transient status (AD-18).

        Only a reply with a status in ``HTTP_RETRY_STATUSES`` is retried. Transport exceptions
        and timeouts are not (a timed-out call must not double its wait). A non-2xx reply carries
        no usage and is not billed, so a retry adds no cost. ``_post`` runs inside the caller's
        ``_log`` context: one ``llm_calls`` row per ``complete`` attempt, the retry adds none.
        Nested in AD-17's tool_use retry the worst case is 2 x 2 POSTs.
        """
        body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        retries = HTTP_RETRIES
        while True:
            try:
                if self.transport is _DEFAULT_URLLIB_TRANSPORT:
                    response = _DEFAULT_URLLIB_TRANSPORT(
                        url,
                        headers=headers,
                        body=body,
                        timeout=self._timeout,
                        max_bytes=self._max_response_bytes,
                    )
                else:
                    response = self.transport(
                        url, headers=headers, body=body, timeout=self._timeout
                    )
            except LlmTimeout:
                # LL-05: name the model and the limit (never the URL or key).
                raise LlmTimeout(
                    f"model {self.model}: no reply within {self._timeout:g} s (DM_LLM_TIMEOUT_S)"
                ) from None
            if response.status not in HTTP_RETRY_STATUSES or retries <= 0:
                break
            retries -= 1
            self._sleep(HTTP_RETRY_DELAY_SECONDS)
        _raise_for_status(response)
        if len(response.body) > self._max_response_bytes:
            raise LlmError(f"response exceeds {self._max_response_bytes} bytes")
        return _decode_body(response)

    @contextmanager
    def _log(
        self,
        prompt: str,
        *,
        purpose: str,
        run_id: int,
    ) -> Iterator[LlmCallUsage]:
        """Log one attempt; an :class:`LlmError` leaves with that attempt's cost (LB-03)."""
        with log_llm_call(
            self._db,
            run_id=run_id,
            model=self.model,
            purpose=purpose,
            prompt=prompt,
            reasoning=self._reasoning,
        ) as usage:
            try:
                yield usage
            except LlmError as exc:
                exc.cost = usage.cost
                raise


class OpenAICompatibleLLM(_BaseHttpLLM):
    """vLLM / OpenAI-compatible chat-completions client."""

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        db: DbTarget,
        api_key: str | None = None,
        transport: Transport | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        schema_mode: SchemaMode = "response_format",
        cost_per_mtok_in: float = 0.0,
        cost_per_mtok_out: float = 0.0,
        max_tokens: int | None = None,
        temperature: float | None = None,
        provider: str = "",
        reasoning: Reasoning | ReasoningEffort | None = None,
        sleep: Callable[[float], None] = time.sleep,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
    ) -> None:
        super().__init__(
            model,
            db=db,
            transport=transport,
            timeout=timeout,
            cost_per_mtok_in=cost_per_mtok_in,
            cost_per_mtok_out=cost_per_mtok_out,
            sleep=sleep,
            max_response_bytes=max_response_bytes,
        )
        self._base_url = _require_text(base_url, "base_url").rstrip("/")
        if schema_mode not in ("response_format", "guided_json", "json_object"):
            raise ValueError(
                "schema_mode must be 'response_format', 'guided_json' or 'json_object'"
            )
        self._schema_mode: SchemaMode = schema_mode
        self._api_key = api_key
        # Optional output cap (LM-01); omitted from the payload when unset.
        self._max_tokens = (
            None if max_tokens is None else _require_positive_int(max_tokens, "max_tokens")
        )
        # CV-10-DT: optional sampling temperature; omitted from the payload when unset.
        self._temperature = _optional_temperature(temperature)
        # TAX-699: unset sends nothing, so the model's own default applies.
        self._reasoning = reasoning
        self._reasoning_fields = (
            {} if reasoning is None else dict(reasoning_fields(provider, reasoning))
        )

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self._api_key is not None and self._api_key.strip():
            # The key travels only in this header; it is never logged.
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _payload(self, prompt: str, json_schema: Mapping[str, object] | None) -> dict[str, object]:
        if json_schema is not None and self._schema_mode == "json_object":
            # Providers without json_schema support (RD-00 named models): JSON mode plus the
            # schema in the prompt; the reply is still parsed and checked by the caller.
            prompt = (
                f"{prompt}\n\nRespond with only a JSON object matching this JSON schema:\n"
                f"{json.dumps(dict(json_schema), separators=(',', ':'), sort_keys=True)}"
            )
        payload: dict[str, object] = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
        }
        if self._max_tokens is not None:
            payload["max_tokens"] = self._max_tokens
        if self._temperature is not None:
            payload["temperature"] = self._temperature
        payload.update(self._reasoning_fields)
        if json_schema is not None:
            if self._schema_mode == "json_object":
                payload["response_format"] = {"type": "json_object"}
            elif self._schema_mode == "guided_json":
                payload["guided_json"] = dict(json_schema)
            else:
                payload["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "result",
                        "schema": dict(json_schema),
                        "strict": True,
                    },
                }
        return payload

    def complete(
        self,
        prompt: str,
        *,
        purpose: str,
        run_id: int,
        json_schema: Mapping[str, object] | None = None,
    ) -> LlmResult:
        with self._log(prompt, purpose=purpose, run_id=run_id) as usage:
            payload = self._post(
                f"{self._base_url}/chat/completions",
                headers=self._headers(),
                payload=self._payload(prompt, json_schema),
            )
            tokens_in = _usage_int(payload, "usage", "prompt_tokens")
            tokens_out = _usage_int(payload, "usage", "completion_tokens")
            cost = self._cost(tokens_in, tokens_out)
            usage.tokens_reasoning = _reasoning_tokens(payload)
            usage.tokens_in = tokens_in
            usage.tokens_out = tokens_out
            usage.cost = cost

            # A structured answer cut at the output cap is incomplete (trailing fields lost);
            # fail typed rather than parse a partial object (tokens and cost above are logged).
            if json_schema is not None and self._finish_reason(payload) == "length":
                raise LlmSchemaError(
                    f"structured answer truncated (finish_reason length; max_tokens "
                    f"{self._max_tokens})"
                )
            text = self._text(payload, structured=json_schema is not None)
            if json_schema is not None:
                text = _unfenced(text)
            parsed = (
                _parse_structured(text, source="model output") if json_schema is not None else None
            )
            return LlmResult(
                text=text,
                parsed=parsed,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cost=cost,
                cache_hit=False,
                tokens_reasoning=usage.tokens_reasoning,
            )

    @staticmethod
    def _finish_reason(payload: Mapping[str, Any]) -> object:
        choices = payload.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], Mapping):
            return choices[0].get("finish_reason")
        return None

    @staticmethod
    def _text(payload: Mapping[str, Any], *, structured: bool = False) -> str:
        choices = payload.get("choices")
        if not isinstance(choices, list) or not choices:
            raise LlmError("response has no choices")
        first = choices[0]
        if not isinstance(first, Mapping):
            raise LlmError("response choice is malformed")
        message = first.get("message")
        if not isinstance(message, Mapping):
            raise LlmError("response has no message")
        content = message.get("content")
        if content is None and first.get("finish_reason") == "length":
            raise LlmTruncated("response cut before any text (finish_reason length)")
        if not isinstance(content, str):
            error = LlmNoText if structured else LlmError
            raise error("response has no text content")
        return content


# AD-17: a structured cloud reply without a tool_use block is retried this many times.
SCHEMA_RETRIES: Final = 1


class _MissingToolUse(LlmSchemaError):
    """Internal: structured reply had no tool_use block; carries that attempt's usage."""

    tokens_in: int = 0
    tokens_out: int = 0


class AnthropicLLM(_BaseHttpLLM):
    """Anthropic Messages client; structured output uses an offered tool (tool_choice auto)."""

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        api_key: str,
        db: DbTarget,
        transport: Transport | None = None,
        timeout: float = DEFAULT_TIMEOUT_SECONDS,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        cost_per_mtok_in: float = 0.0,
        cost_per_mtok_out: float = 0.0,
        on_cost: Callable[[float, int], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
    ) -> None:
        super().__init__(
            model,
            db=db,
            transport=transport,
            timeout=timeout,
            cost_per_mtok_in=cost_per_mtok_in,
            cost_per_mtok_out=cost_per_mtok_out,
            sleep=sleep,
            max_response_bytes=max_response_bytes,
        )
        # CS-01: called with (cost, run_id) for every call the provider answered (billed).
        self._on_cost = on_cost
        self._base_url = _require_text(base_url, "base_url").rstrip("/")
        self._api_key = _require_text(api_key, "api_key")
        self._max_tokens = _require_positive_int(max_tokens, "max_tokens")

    def _headers(self) -> dict[str, str]:
        return {
            "Content-Type": "application/json",
            "x-api-key": self._api_key,
            "anthropic-version": ANTHROPIC_VERSION,
        }

    def _payload(self, prompt: str, json_schema: Mapping[str, object] | None) -> dict[str, object]:
        if json_schema is not None:
            # Some cloud models reject a forced tool_choice ("tool"/"any") with HTTP 400, so
            # the tool is offered with "auto" and the prompt asks for it; a reply without a
            # tool_use block still raises LlmSchemaError (see _tool_input).
            prompt = f"{prompt}\n\nReturn your answer by calling the {RESULT_TOOL_NAME} tool."
        payload: dict[str, object] = {
            "model": self.model,
            "max_tokens": self._max_tokens,
            "messages": [{"role": "user", "content": prompt}],
        }
        if json_schema is not None:
            payload["tools"] = [
                {
                    "name": RESULT_TOOL_NAME,
                    "description": "Return the result as a JSON object.",
                    "input_schema": _strict_schema(json_schema),
                    "strict": True,
                }
            ]
            payload["tool_choice"] = {"type": "auto"}
        return payload

    def complete(
        self,
        prompt: str,
        *,
        purpose: str,
        run_id: int,
        json_schema: Mapping[str, object] | None = None,
    ) -> LlmResult:
        """Call the model; a structured reply without a tool_use block is retried once (AD-17).

        Each attempt is logged and passed to ``on_cost`` as its own billed call. A successful
        retry returns tokens and cost summed over both attempts, so :class:`BudgetedLLM`
        (which adds ``LlmResult.cost``) sees the extra spend. If the call raises, whatever the
        second attempt's failure, ``LlmError.cost`` carries the same sum (LB-03).
        """
        prior_in = prior_out = 0
        prior_cost = 0.0
        attempt = 0
        while True:
            try:
                result = self._attempt(
                    prompt, purpose=purpose, run_id=run_id, json_schema=json_schema
                )
            except _MissingToolUse as exc:
                prior_in += exc.tokens_in
                prior_out += exc.tokens_out
                prior_cost += exc.cost
                attempt += 1
                if attempt > SCHEMA_RETRIES:
                    error = LlmSchemaError(
                        f"response has no tool_use block after {attempt} attempts"
                    )
                    error.cost = prior_cost
                    raise error from exc
                continue
            except LlmError as exc:
                exc.cost += prior_cost
                raise
            if attempt == 0:
                return result
            return replace(
                result,
                tokens_in=result.tokens_in + prior_in,
                tokens_out=result.tokens_out + prior_out,
                cost=result.cost + prior_cost,
            )

    def _attempt(
        self,
        prompt: str,
        *,
        purpose: str,
        run_id: int,
        json_schema: Mapping[str, object] | None,
    ) -> LlmResult:
        with self._log(prompt, purpose=purpose, run_id=run_id) as usage:
            payload = self._post(
                f"{self._base_url}/v1/messages",
                headers=self._headers(),
                payload=self._payload(prompt, json_schema),
            )
            tokens_in = _usage_int(payload, "usage", "input_tokens")
            tokens_out = _usage_int(payload, "usage", "output_tokens")
            cost = self._cost(tokens_in, tokens_out)
            usage.tokens_in = tokens_in
            usage.tokens_out = tokens_out
            usage.cost = cost
            if self._on_cost is not None:
                self._on_cost(cost, run_id)

            # A refusal carries no usable answer; fail before reading content (tokens and
            # cost above are still logged).
            if payload.get("stop_reason") == "refusal":
                raise LlmError("model refused the request (stop_reason refusal)")
            # A structured answer cut at the output cap drops trailing schema fields; the
            # tool input may still parse, so fail typed instead of returning a partial object.
            if json_schema is not None and payload.get("stop_reason") == "max_tokens":
                raise LlmSchemaError(
                    f"structured answer truncated at max_tokens {self._max_tokens}"
                    " (stop_reason max_tokens); raise DM_CLOUD_MAX_TOKENS"
                )
            blocks = payload.get("content")
            if not isinstance(blocks, list):
                raise LlmError("response has no content blocks")
            text = self._text(blocks)
            try:
                parsed = self._tool_input(blocks) if json_schema is not None else None
            except _MissingToolUse as exc:
                exc.tokens_in, exc.tokens_out = tokens_in, tokens_out
                raise
            return LlmResult(
                text=text,
                parsed=parsed,
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cost=cost,
                cache_hit=False,
            )

    @staticmethod
    def _text(blocks: list[Any]) -> str:
        parts: list[str] = []
        for block in blocks:
            if not isinstance(block, Mapping):
                raise LlmError("response content block is malformed")
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                parts.append(cast("str", block["text"]))
        return "\n".join(parts)

    @staticmethod
    def _tool_input(blocks: list[Any]) -> dict[str, object]:
        for block in blocks:
            if not isinstance(block, Mapping):
                raise LlmError("response content block is malformed")
            if block.get("type") == "tool_use":
                value = block.get("input")
                if isinstance(value, Mapping):
                    return dict(value)
                # The API returns parsed tool input; a string is raw JSON.
                if isinstance(value, str):
                    return _parse_structured(value, source="tool input")
        raise _MissingToolUse("response has no tool_use block")


class RunSpend:
    """Thread-safe USD counter that several :class:`BudgetedLLM` of one run can share (LB-03).

    Production caller: ``landscape understand`` (extractor and verifier), via :func:`build_llm`.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._total = 0.0

    @property
    def total(self) -> float:
        with self._lock:
            return self._total

    def add(self, cost: float) -> None:
        with self._lock:
            self._total += cost


class BudgetedLLM:
    """Wrap an :class:`LLM` and refuse calls once a run's spend reaches ``budget_usd``.

    ``spent`` is the total of ``spend``: the billed cost of every call made through this wrapper,
    returned (:attr:`LlmResult.cost`) or raised (:attr:`LlmError.cost`, LB-03), and through any
    other wrapper given the same :class:`RunSpend`. Without ``spend`` the wrapper has its own
    counter. Costs are known only after a call, so the last allowed call may overshoot the budget
    once. Calls are never refused while nothing has been spent, so a run of zero-cost calls never
    stops. Built by :func:`build_llm` (``budget_usd``). Safe to share across threads: the counter
    is read and summed under its lock (LM-04); concurrent calls that pass the check together may
    each overshoot.
    """

    def __init__(self, inner: LLM, budget_usd: float, *, spend: RunSpend | None = None) -> None:
        self.inner = inner
        self.budget_usd = _validate_rate(budget_usd, "budget_usd")
        self.spend = RunSpend() if spend is None else spend
        self.model: str = inner.model

    @property
    def spent(self) -> float:
        return self.spend.total

    def complete(
        self,
        prompt: str,
        *,
        purpose: str,
        run_id: int,
        json_schema: Mapping[str, object] | None = None,
    ) -> LlmResult:
        spent = self.spent
        if spent > 0 and spent >= self.budget_usd:
            # Numbers only: the prompt never reaches an exception message.
            raise LlmBudgetExceeded(
                f"run spent {spent:.4f} USD of budget {self.budget_usd:.4f} USD"
            )
        try:
            result = self.inner.complete(
                prompt, purpose=purpose, run_id=run_id, json_schema=json_schema
            )
        except LlmError as exc:
            self.spend.add(exc.cost)
            raise
        self.spend.add(result.cost)
        return result


_LOCAL_BACKENDS: Final = frozenset({"local", "vllm", "openai", "openai-compatible"})
_CLOUD_BACKENDS: Final = frozenset({"cloud", "anthropic", "claude"})


def build_llm(
    settings: Settings,
    backend: str,
    *,
    db: DbTarget,
    transport: Transport | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    anthropic_base_url: str = DEFAULT_ANTHROPIC_BASE_URL,
    budget_usd: float | None = None,
    max_tokens: int | None = None,
    temperature: float | None = None,
    spend: RunSpend | None = None,
) -> LLM:
    """Build the adapter named by ``backend`` from :class:`core.config.Settings`.

    ``local``/``vllm``/``openai`` select the OpenAI-compatible gateway at
    ``settings.llm_gateway_url`` with ``settings.local_model``.
    ``cloud``/``anthropic``/``claude`` select Anthropic with
    ``settings.cloud_llm_model`` and refuse to build without a key.
    ``max_tokens`` caps output tokens; when omitted, local output is uncapped and cloud output
    defaults to ``settings.cloud_max_tokens`` (``DM_CLOUD_MAX_TOKENS``, default 1024).
    ``temperature`` (CV-10-DT, 0.0..1.0) is local-only: the cloud model rejects sampling
    parameters (HTTP 400), so a cloud backend with a temperature raises ``ValueError``.
    With ``budget_usd`` the adapter is wrapped in :class:`BudgetedLLM`; wrappers built with the
    same ``spend`` count against one total (LB-03), otherwise each has its own counter. ``spend``
    without ``budget_usd`` raises ``ValueError``: nothing would count it.
    A cloud backend, and a local one with a ``settings.local_cost_per_mtok_*`` rate > 0
    (SCREEN-717), first passes the CS-01 cumulative guard (:class:`CloudSpendRefused`, before any
    call) and appends each paid call to the ledger when it ends (SPEND-734). A local backend with
    both rates 0 needs no ledger.
    """
    if spend is not None and budget_usd is None:
        raise ValueError("spend needs budget_usd")
    inner = _build_inner(
        settings,
        backend,
        db=db,
        transport=transport,
        timeout=timeout,
        anthropic_base_url=anthropic_base_url,
        max_tokens=max_tokens,
        temperature=temperature,
        budget_usd=budget_usd,
    )
    return inner if budget_usd is None else BudgetedLLM(inner, budget_usd, spend=spend)


class NamedEndpoint(Protocol):
    """What :func:`build_named_llm` reads of a resolved role (``core.model_routing.NamedModel``)."""

    @property
    def provider(self) -> str: ...
    @property
    def model(self) -> str: ...
    @property
    def base_url(self) -> str: ...
    @property
    def api_key(self) -> str | None: ...
    @property
    def schema_mode(self) -> str: ...
    @property
    def rate_in(self) -> float: ...
    @property
    def rate_out(self) -> float: ...


def build_named_llm(
    settings: Settings,
    named: NamedEndpoint,
    *,
    db: DbTarget,
    budget_usd: float,
    transport: Transport | None = None,
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    max_tokens: int | None = None,
    spend: RunSpend | None = None,
    reasoning: Reasoning | ReasoningEffort | None = None,
) -> BudgetedLLM:
    """RD-00 named model (Op r500): an OpenAI-compatible client at the role's provider endpoint.

    Billed at the model's own ``DM_MODEL_RATES``; every call is one ``llm_call`` row with this
    model and its cost. A paid model (any rate > 0) first passes the CS-01 cumulative guard
    (:class:`CloudSpendRefused`, before any call) and appends each paid call to the ledger when it
    ends. Always wrapped in :class:`BudgetedLLM` with ``budget_usd`` (the per-run cap).
    ``max_tokens`` defaults to ``settings.cloud_max_tokens``. ``reasoning`` (TAX-699) is sent only
    when set; a provider without a known field raises ``ValueError`` (:func:`reasoning_fields`).
    """
    client = OpenAICompatibleLLM(
        named.base_url,
        named.model,
        db=db,
        api_key=named.api_key,
        transport=transport,
        timeout=timeout,
        schema_mode=cast("SchemaMode", named.schema_mode),
        cost_per_mtok_in=named.rate_in,
        cost_per_mtok_out=named.rate_out,
        max_tokens=settings.cloud_max_tokens if max_tokens is None else max_tokens,
        provider=named.provider,
        reasoning=reasoning,
    )
    inner = _ledgered(
        client,
        settings,
        rate_in=named.rate_in,
        rate_out=named.rate_out,
        budget_usd=budget_usd,
        db=db,
    )
    return BudgetedLLM(inner, budget_usd, spend=spend)


def _ledgered(
    inner: LLM,
    settings: Settings,
    *,
    rate_in: float,
    rate_out: float,
    budget_usd: float | None,
    db: DbTarget,
) -> LLM:
    """CS-01 for an OpenAI-compatible route: any rate > 0 is paid, else ``inner`` is unchanged.

    A paid route passes the cumulative guard here, before any call, and each paid call is appended
    to the ledger when it ends. Only the rates decide: a paid endpoint with rate 0 is not seen.
    """
    if rate_in <= 0 and rate_out <= 0:
        return inner
    ledger = _guard_cloud_spend(settings, budget_usd)
    return _CostReporting(inner, _RECORDER.open(ledger, inner.model, _db_url_of(db)))


class _CostReporting:
    """Pass-through that reports each call's cost (returned or raised) to ``on_cost``."""

    def __init__(self, inner: LLM, on_cost: Callable[[float, int], None]) -> None:
        self.inner = inner
        self.model: str = inner.model
        self._on_cost = on_cost

    def complete(
        self,
        prompt: str,
        *,
        purpose: str,
        run_id: int,
        json_schema: Mapping[str, object] | None = None,
    ) -> LlmResult:
        try:
            result = self.inner.complete(
                prompt, purpose=purpose, run_id=run_id, json_schema=json_schema
            )
        except LlmError as exc:
            if exc.cost:
                self._on_cost(exc.cost, run_id)
            raise
        self._on_cost(result.cost, run_id)
        return result


# --- CS-01: cumulative cloud-spend ledger -------------------------------------------------

LEDGER_KINDS: Final = frozenset({"run", "baseline"})


@dataclass(frozen=True)
class LedgerSummary:
    """Sum of ``cost_usd`` over every ledger line, and the number of lines."""

    total_usd: float
    entries: int


def read_ledger_total(path: str | os.PathLike[str]) -> LedgerSummary:
    """Stream the JSON Lines ledger and sum ``cost_usd`` (a missing file is empty).

    Fails closed: a line that is not a JSON object with a finite ``cost_usd`` >= 0 and a known
    ``kind`` (``run`` when absent, or ``baseline``) raises :class:`CloudSpendRefused` naming
    its line number. Production callers: the guard of every paid route (:func:`build_llm`,
    :func:`build_named_llm`) and ``landscape cloud-spend``.
    """
    total = 0.0
    entries = 0
    try:
        handle = open(path, encoding="utf-8")  # noqa: SIM115 - closed by the with below
    except FileNotFoundError:
        return LedgerSummary(0.0, 0)
    except OSError as exc:
        raise CloudSpendRefused(f"cloud spend ledger unreadable: {exc.strerror}") from None
    with handle:
        for number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                entry = None
            cost = entry.get("cost_usd") if isinstance(entry, dict) else None
            kind = entry.get("kind", "run") if isinstance(entry, dict) else None
            if (
                isinstance(cost, bool)
                or not isinstance(cost, int | float)
                or not math.isfinite(cost)
                or cost < 0
                or kind not in LEDGER_KINDS
            ):
                raise CloudSpendRefused(
                    f"cloud spend ledger {os.fspath(path)} line {number} is malformed"
                    " (needs a JSON object with cost_usd >= 0 and kind run|baseline)"
                )
            total += float(cost)
            entries += 1
    return LedgerSummary(total, entries)


def append_ledger_entry(
    path: str | os.PathLike[str],
    entry: Mapping[str, object],
    *,
    on_written: Callable[[], None] | None = None,
) -> None:
    """Append ``entry`` as one JSON line: ``O_APPEND``, a single ``write``, then ``fsync``.

    ``ts`` (UTC ISO-8601) and ``kind`` (``run``) are added when missing. Safe for concurrent
    appenders on a local filesystem: each line is one ``write`` on an append-mode descriptor.
    ``on_written`` runs between the two: from there the line is in the file, so a caller that
    tries again after an ``OSError`` must not repeat it, also when the ``fsync`` is what failed.
    """
    record = dict(entry)
    record.setdefault("ts", datetime.now(UTC).isoformat())
    record.setdefault("kind", "run")
    data = (json.dumps(record, separators=(",", ":"), sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        written = os.write(fd, data)
        if written != len(data):
            raise OSError(f"short ledger write ({written} of {len(data)} bytes)")
        if on_written is not None:
            on_written()
        os.fsync(fd)
    finally:
        os.close(fd)


def _public_db_url(url: str) -> str:
    """Render a database URL without username or password; unparsable URLs become ``?``."""
    try:
        parsed = make_url(url)
    except Exception:  # noqa: BLE001 - never echo an unparsable URL
        return "?"
    # ``URL.set`` ignores ``None``; ``_replace`` drops the credentials for real.
    return parsed._replace(username=None, password=None).render_as_string(hide_password=True)


def _db_url_of(db: DbTarget) -> str:
    bind = db.get_bind() if isinstance(db, Session) else db
    if isinstance(bind, Engine):
        return _public_db_url(bind.url.render_as_string(hide_password=False))
    return "?"


@dataclass(frozen=True)
class _PaidCall:
    model: str
    db: str
    run_id: int
    cost: float


@dataclass
class _LedgerSpend:
    """One ledger's state in this process: adapters opened, and calls not yet in the file."""

    models: list[str] = field(default_factory=list)
    dbs: list[str] = field(default_factory=list)
    pending: list[_PaidCall] = field(default_factory=list)
    has_line: bool = False

    def cost(self) -> float:
        return sum(call.cost for call in self.pending)


class _CloudSpendRecorder:
    """Process-wide spend recorder (CS-01): a ledger line after each paid call (SPEND-734).

    A line covers the calls since the last line, so a process that is killed has lost no call that
    it reported. Calls of cost 0 wait for the next paid call or for the exit hook; a process
    without a paid call writes one line, at exit.

    ``_write_lock`` is held over an append, and over the guard's reading of file plus pending
    spend, so no call is seen twice or missed. ``_lock`` guards the counters and is never held
    during file access. Order: ``_write_lock``, then ``_lock``; never the other way round.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._ledgers: dict[str, _LedgerSpend] = {}
        self._registered = False

    def open(self, ledger: str, model: str, db: str) -> Callable[[float, int], None]:
        with self._lock:
            self._note(ledger, model, db)
            if not self._registered:
                atexit.register(self._flush_at_exit)
                self._registered = True

        def on_cost(cost: float, run_id: int) -> None:
            with self._lock:
                spend = self._note(ledger, model, db)
                spend.pending.append(_PaidCall(model, db, run_id, cost))
            try:
                self._append(ledger, paid_only=True)
            except OSError:
                # The answer is paid for: return it. What is not in the file stays pending, for
                # the next call and for the exit hook, which reports a failure.
                pass

        return on_cost

    def _note(self, ledger: str, model: str, db: str) -> _LedgerSpend:
        spend = self._ledgers.setdefault(ledger, _LedgerSpend())
        if model not in spend.models:
            spend.models.append(model)
        if db not in spend.dbs:
            spend.dbs.append(db)
        return spend

    def in_process_cost(self, ledger: str) -> float:
        """Spend of this process that is not in the ledger file yet."""
        with self._lock:
            spend = self._ledgers.get(ledger)
            return 0.0 if spend is None else spend.cost()

    def total(self, ledger: str) -> float:
        """Spend in the ledger file plus this process's pending spend, each call once."""
        with self._write_lock:
            return read_ledger_total(ledger).total_usd + self.in_process_cost(ledger)

    def _append(self, ledger: str, *, paid_only: bool) -> None:
        """Write the pending calls of ``ledger`` as one line, if there is anything to write."""
        with self._write_lock:
            with self._lock:
                spend = self._ledgers.get(ledger)
                if spend is None:
                    return
                calls = list(spend.pending)
                cost = spend.cost()
                if cost <= 0 and (paid_only or (spend.has_line and not calls)):
                    return
                if cost <= 0 and not spend.has_line:  # nothing paid: name every opened adapter
                    models, dbs = list(spend.models), list(spend.dbs)
                else:
                    models = list(dict.fromkeys(call.model for call in calls))
                    dbs = list(dict.fromkeys(call.db for call in calls))
            run_ids = list(dict.fromkeys(call.run_id for call in calls))

            def settle() -> None:
                with self._lock:  # calls that arrived during the write stay pending
                    del spend.pending[: len(calls)]
                    spend.has_line = True

            append_ledger_entry(
                ledger,
                {
                    "kind": "run",
                    "run_id": run_ids[0] if len(run_ids) == 1 else None,
                    "run_ids": run_ids,
                    "model": ",".join(models),
                    "calls": len(calls),
                    "cost_usd": cost,
                    "db": ",".join(dbs),
                },
                on_written=settle,
            )

    def flush(self) -> None:
        """Write what is pending for every ledger; raise the first failure after trying all."""
        with self._lock:
            ledgers = list(self._ledgers)
        failure: OSError | None = None
        for ledger in ledgers:
            try:
                self._append(ledger, paid_only=False)
            except OSError as exc:
                failure = failure or exc
        if failure is not None:
            raise failure

    def discard(self) -> None:
        with self._lock:
            self._ledgers = {}

    def _flush_at_exit(self) -> None:
        try:
            self.flush()
        except OSError as exc:  # never mask the process's own exit status
            print(f"error: cloud spend ledger append failed: {exc.strerror}", file=sys.stderr)


_RECORDER: Final = _CloudSpendRecorder()


def _flush_cloud_spend() -> None:
    """Append this process's pending cloud spend to its ledger(s) now; idempotent.

    The same flush runs at interpreter exit (``atexit``) for what no paid call has written: calls
    of cost 0 and earlier failed appends. A killed process skips it, so paid calls do not wait
    for it.
    """
    _RECORDER.flush()


def _guard_cloud_spend(settings: Settings, budget_usd: float | None) -> str:
    """Refuse a paid build unless ledger total + estimate <= cap; return the ledger path."""
    ledger = settings.cloud_spend_ledger
    if ledger is None or not ledger.strip():
        raise CloudSpendRefused(
            "cloud LLM backend needs DM_CLOUD_SPEND_LEDGER (cumulative spend ledger path)"
        )
    estimate = settings.cloud_run_estimate_usd
    if estimate is None:
        estimate = budget_usd or 0.0
    total = _RECORDER.total(ledger)
    cap = settings.cloud_cumulative_cap_usd
    if total + estimate > cap:
        raise CloudSpendRefused(
            f"cumulative cloud spend {total:.4f} USD + run estimate {estimate:.4f} USD"
            f" exceeds cap {cap:.4f} USD (DM_CLOUD_TOTAL_BUDGET_USD)"
        )
    return ledger


def _build_inner(
    settings: Settings,
    backend: str,
    *,
    db: DbTarget,
    transport: Transport | None,
    timeout: float,
    anthropic_base_url: str,
    max_tokens: int | None = None,
    temperature: float | None = None,
    budget_usd: float | None = None,
) -> LLM:
    name = backend.strip().lower()
    if name in _LOCAL_BACKENDS:
        local = OpenAICompatibleLLM(
            settings.llm_gateway_url,
            settings.local_model,
            db=db,
            api_key=settings.llm_gateway_api_key,
            transport=transport,
            timeout=timeout,
            cost_per_mtok_in=settings.local_cost_per_mtok_in,
            cost_per_mtok_out=settings.local_cost_per_mtok_out,
            max_tokens=max_tokens,
            temperature=temperature,
        )
        return _ledgered(
            local,
            settings,
            rate_in=settings.local_cost_per_mtok_in,
            rate_out=settings.local_cost_per_mtok_out,
            budget_usd=budget_usd,
            db=db,
        )
    if name in _CLOUD_BACKENDS:
        if temperature is not None:  # CV-10-DT r322: cloud model returns HTTP 400
            raise ValueError(
                "temperature is local-only; the cloud model rejects sampling parameters"
            )
        key = settings.cloud_api_key
        if key is None or not key.strip():
            raise ValueError("cloud LLM backend needs DM_CLOUD_LLM_API_KEY")
        ledger = _guard_cloud_spend(settings, budget_usd)  # CS-01: before any call
        return AnthropicLLM(
            anthropic_base_url,
            settings.cloud_llm_model,
            api_key=key,
            db=db,
            transport=transport,
            timeout=timeout,
            cost_per_mtok_in=settings.cloud_cost_per_mtok_in,
            cost_per_mtok_out=settings.cloud_cost_per_mtok_out,
            max_tokens=settings.cloud_max_tokens if max_tokens is None else max_tokens,
            on_cost=_RECORDER.open(ledger, settings.cloud_llm_model, _db_url_of(db)),
        )
    allowed = ", ".join(sorted(_LOCAL_BACKENDS | _CLOUD_BACKENDS))
    raise ValueError(f"unknown LLM backend {backend!r}; expected one of {allowed}")
