"""Tests for the ``LLM`` adapter (AD-01).

Both backends run against a fake transport and an in-memory SQLite database, so
the suite is offline: no model endpoint is contacted and no key is real.
"""

from __future__ import annotations

import io
import json
import logging
import math
import os
import unittest
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from adapters.llm import (
    DEFAULT_TIMEOUT_SECONDS,
    HTTP_RETRIES,
    HTTP_RETRY_DELAY_SECONDS,
    HTTP_RETRY_STATUSES,
    SCHEMA_RETRIES,
    AnthropicLLM,
    HttpResponse,
    LlmError,
    LlmResult,
    LlmSchemaError,
    LlmTruncated,
    OpenAICompatibleLLM,
    build_llm,
    urllib_transport,
)
from core.config import Settings
from core.llm_calls import ERROR, OK, LlmCall, hash_prompt, log_llm_call
from core.log import configure_logging
from core.runs import Run, create_all

PROMPT = "Private prompt text that must never be stored or logged"
RESPONSE_BODY = "Private model text that must never reach an error"
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"status": {"type": "string"}},
    "required": ["status"],
}


def memory_engine() -> Engine:
    return create_engine(
        "sqlite+pysqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )


@dataclass
class Call:
    url: str
    headers: dict[str, str]
    body: bytes
    timeout: float


class FakeTransport:
    """Records each request and returns queued responses in order."""

    def __init__(self, *responses: HttpResponse) -> None:
        self.responses = list(responses)
        self.calls: list[Call] = []

    def __call__(
        self,
        url: str,
        *,
        headers: dict[str, str],
        body: bytes,
        timeout: float,
    ) -> HttpResponse:
        self.calls.append(Call(url=url, headers=dict(headers), body=body, timeout=timeout))
        if not self.responses:
            raise AssertionError("unexpected request")
        return self.responses.pop(0)


def json_response(payload: dict[str, Any]) -> HttpResponse:
    return HttpResponse(status=200, body=json.dumps(payload).encode("utf-8"))


def openai_payload(
    content: str,
    *,
    tokens_in: int = 11,
    tokens_out: int = 7,
) -> dict[str, Any]:
    return {
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": tokens_in, "completion_tokens": tokens_out},
    }


def anthropic_payload(
    content: list[dict[str, Any]],
    *,
    tokens_in: int = 13,
    tokens_out: int = 5,
) -> dict[str, Any]:
    return {
        "content": content,
        "usage": {"input_tokens": tokens_in, "output_tokens": tokens_out},
    }


class LlmAdapterTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = memory_engine()
        self.addCleanup(self.engine.dispose)
        create_all(self.engine)
        with Session(self.engine) as session, session.begin():
            run = Run(stage="assess")
            session.add(run)
            session.flush()
            self.run_id = run.id

    def rows(self) -> list[LlmCall]:
        with Session(self.engine) as session:
            return list(session.scalars(sa.select(LlmCall).order_by(LlmCall.id)).all())

    def configure_logging_for_test(self) -> io.StringIO:
        stream = io.StringIO()
        handler = configure_logging("INFO", stream=stream)

        def cleanup() -> None:
            logging.getLogger().removeHandler(handler)
            handler.close()

        self.addCleanup(cleanup)
        return stream

    def openai(self, transport: FakeTransport, **kwargs: Any) -> OpenAICompatibleLLM:
        return OpenAICompatibleLLM(
            "http://gateway:8000/v1",
            "local-small",
            db=self.engine,
            transport=transport,
            **kwargs,
        )

    def anthropic(self, transport: FakeTransport, **kwargs: Any) -> AnthropicLLM:
        return AnthropicLLM(
            "https://api.anthropic.test",
            "cloud-large",
            api_key="sk-ant-secret",
            db=self.engine,
            transport=transport,
            **kwargs,
        )


class OpenAITests(LlmAdapterTestCase):
    def test_sends_url_headers_and_parses_text_and_usage(self) -> None:
        transport = FakeTransport(json_response(openai_payload("hello")))
        llm = self.openai(transport, api_key="sk-local-secret")

        result = llm.complete(PROMPT, purpose="screen", run_id=self.run_id)

        self.assertEqual(len(transport.calls), 1)
        call = transport.calls[0]
        self.assertEqual(call.url, "http://gateway:8000/v1/chat/completions")
        self.assertEqual(call.headers["Authorization"], "Bearer sk-local-secret")
        self.assertEqual(call.headers["Content-Type"], "application/json")
        body = json.loads(call.body)
        self.assertEqual(body["model"], "local-small")
        self.assertEqual(body["messages"], [{"role": "user", "content": PROMPT}])
        self.assertNotIn("response_format", body)
        self.assertNotIn("guided_json", body)
        self.assertNotIn("sk-local-secret", call.body.decode("utf-8"))

        self.assertEqual(result.text, "hello")
        self.assertIsNone(result.parsed)
        self.assertEqual(result.tokens_in, 11)
        self.assertEqual(result.tokens_out, 7)
        self.assertFalse(result.cache_hit)

    def test_no_max_tokens_in_payload_by_default(self) -> None:
        transport = FakeTransport(json_response(openai_payload("hi")))
        self.openai(transport).complete(PROMPT, purpose="screen", run_id=self.run_id)
        self.assertNotIn("max_tokens", json.loads(transport.calls[0].body))

    def test_max_tokens_cap_is_sent_when_set(self) -> None:
        transport = FakeTransport(json_response(openai_payload("hi")))
        self.openai(transport, max_tokens=512).complete(
            PROMPT, purpose="screen", run_id=self.run_id
        )
        self.assertEqual(json.loads(transport.calls[0].body)["max_tokens"], 512)

    def test_length_finish_reason_on_structured_call_raises_schema_error(self) -> None:
        body = openai_payload('{"status": "in"')
        body["choices"][0]["finish_reason"] = "length"
        with self.assertRaisesRegex(LlmSchemaError, "length"):
            self.openai(FakeTransport(json_response(body)), max_tokens=64).complete(
                PROMPT, purpose="classify", run_id=self.run_id, json_schema=SCHEMA
            )

    def test_length_finish_reason_without_schema_returns_text(self) -> None:
        body = openai_payload("partial")
        body["choices"][0]["finish_reason"] = "length"
        result = self.openai(FakeTransport(json_response(body))).complete(
            PROMPT, purpose="profile", run_id=self.run_id
        )
        self.assertEqual(result.text, "partial")

    def test_null_content_cut_at_the_limit_raises_truncated(self) -> None:
        body = openai_payload("", tokens_in=9, tokens_out=16)
        body["choices"][0] = {
            "message": {"content": None, "reasoning_content": RESPONSE_BODY},
            "finish_reason": "length",
        }
        llm = self.openai(FakeTransport(json_response(body)), max_tokens=16)
        with self.assertRaises(LlmTruncated) as ctx:
            llm.complete(PROMPT, purpose="preflight", run_id=self.run_id)
        self.assertIn("length", str(ctx.exception))
        self.assertNotIn(PROMPT, str(ctx.exception))
        self.assertNotIn(RESPONSE_BODY, str(ctx.exception))
        [row] = self.rows()
        self.assertEqual((row.status, row.tokens_in, row.tokens_out), (ERROR, 9, 16))

    def test_other_missing_text_stays_a_plain_error(self) -> None:
        null = {"message": {"content": None}}
        cases: list[tuple[str, list[Any]]] = [
            ("no text content", [{**null, "finish_reason": "stop"}]),
            ("no text content", [null]),
            ("no message", [{"finish_reason": "length"}]),
            ("no choices", []),
            ("malformed", ["bad"]),
        ]
        for message, choices in cases:
            with self.subTest(message=message, choices=choices):
                body = {**openai_payload(""), "choices": choices}
                with self.assertRaisesRegex(LlmError, message) as ctx:
                    self.openai(FakeTransport(json_response(body))).complete(
                        PROMPT, purpose="profile", run_id=self.run_id
                    )
                self.assertIs(type(ctx.exception), LlmError)

    def test_null_content_cut_with_schema_stays_a_schema_error(self) -> None:
        body = openai_payload("")
        body["choices"][0] = {"message": {"content": None}, "finish_reason": "length"}
        with self.assertRaises(LlmSchemaError):
            self.openai(FakeTransport(json_response(body))).complete(
                PROMPT, purpose="classify", run_id=self.run_id, json_schema=SCHEMA
            )

    def test_build_llm_passes_max_tokens_to_local_backend(self) -> None:
        transport = FakeTransport(json_response(openai_payload("hi")))
        llm = build_llm(
            Settings(llm_gateway_url="http://gateway:8000/v1", local_model="local-small"),
            "local",
            db=self.engine,
            transport=transport,
            max_tokens=256,
        )
        llm.complete(PROMPT, purpose="screen", run_id=self.run_id)
        self.assertEqual(json.loads(transport.calls[0].body)["max_tokens"], 256)

    def test_no_authorization_header_without_a_key(self) -> None:
        transport = FakeTransport(json_response(openai_payload("hi")))
        self.openai(transport).complete(PROMPT, purpose="screen", run_id=self.run_id)
        self.assertNotIn("Authorization", transport.calls[0].headers)

    def test_schema_uses_response_format_json_schema(self) -> None:
        transport = FakeTransport(
            json_response(
                openai_payload('{"status": "in"}'),
            )
        )
        llm = self.openai(transport)

        result = llm.complete(PROMPT, purpose="classify", run_id=self.run_id, json_schema=SCHEMA)

        body = json.loads(transport.calls[0].body)
        self.assertEqual(body["response_format"]["type"], "json_schema")
        self.assertEqual(body["response_format"]["json_schema"]["schema"], SCHEMA)
        self.assertIs(body["response_format"]["json_schema"]["strict"], True)
        self.assertEqual(result.parsed, {"status": "in"})
        self.assertEqual(result.text, '{"status": "in"}')

    def test_schema_can_use_vllm_guided_json(self) -> None:
        transport = FakeTransport(
            json_response(
                openai_payload('{"status": "in"}'),
            )
        )
        llm = self.openai(transport, schema_mode="guided_json")

        result = llm.complete(PROMPT, purpose="classify", run_id=self.run_id, json_schema=SCHEMA)

        body = json.loads(transport.calls[0].body)
        self.assertEqual(body["guided_json"], SCHEMA)
        self.assertNotIn("response_format", body)
        self.assertEqual(result.parsed, {"status": "in"})

    def test_invalid_json_with_a_schema_raises_typed_error(self) -> None:
        transport = FakeTransport(json_response(openai_payload("not json")))
        llm = self.openai(transport)

        with self.assertRaises(LlmSchemaError):
            llm.complete(PROMPT, purpose="classify", run_id=self.run_id, json_schema=SCHEMA)

        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].status, ERROR)
        self.assertEqual(rows[0].tokens_in, 11)
        self.assertEqual(rows[0].tokens_out, 7)

    def test_non_object_json_with_a_schema_raises_typed_error(self) -> None:
        transport = FakeTransport(json_response(openai_payload("[1, 2]")))
        llm = self.openai(transport)

        with self.assertRaises(LlmSchemaError):
            llm.complete(PROMPT, purpose="classify", run_id=self.run_id, json_schema=SCHEMA)

    def structured(self, content: str, **kwargs: Any) -> LlmResult:
        return self.openai(
            FakeTransport(json_response(openai_payload(content))), **kwargs
        ).complete(PROMPT, purpose="classify", run_id=self.run_id, json_schema=SCHEMA)

    def test_one_fence_around_the_whole_answer_is_accepted(self) -> None:
        plain = '{"status": "in"}'
        ticks = json.dumps({"status": "a ``` b\n```\n"})
        for answer, inner in (
            (f"```json\n{plain}\n```", plain),
            (f"```JSON\n{plain}\n```", plain),
            (f"```\n{plain}\n```", plain),
            (f" \n```json\r\n{plain}\n```\n\n", plain),
            ('```json\n{\n  "status": "in"\n}\n```', '{\n  "status": "in"\n}'),
            (f"```json\n{ticks}\n```", ticks),
        ):
            with self.subTest(answer=answer):
                result = self.structured(answer)
                self.assertEqual(result.text, inner)
                self.assertEqual(result.parsed, json.loads(inner))

    def test_anything_looser_than_one_fence_is_refused(self) -> None:
        obj = '{"status": "private"}'
        fence = f"```json\n{obj}\n```"
        for answer in (
            f"Here it is:\n{fence}",
            f"{fence}\nDone.",
            f"{fence}\n{fence}",
            f"```\n{fence}\n```",
            f"```json\n{obj}",
            f"{obj}\n```",
            f"```json\n{obj}```",
            f"```json {obj}\n```",
            f"```python\n{obj}\n```",
            f"```json5\n{obj}\n```",
            f"~~~json\n{obj}\n~~~",
            '```json\n["private"]\n```',
            "```json\nprivate\n```",
            '```json\n{"status": "private\n```',
            "```json\n\n```",
        ):
            with self.subTest(answer=answer):
                with self.assertRaises(LlmSchemaError) as caught:
                    self.structured(answer)
                self.assertNotIn("private", str(caught.exception))

    def test_fenced_answer_cut_at_the_cap_is_refused(self) -> None:
        body = openai_payload('```json\n{"status": "in"}\n```')
        body["choices"][0]["finish_reason"] = "length"
        with self.assertRaisesRegex(LlmSchemaError, "length"):
            self.openai(FakeTransport(json_response(body))).complete(
                PROMPT, purpose="classify", run_id=self.run_id, json_schema=SCHEMA
            )

    def test_text_without_a_fence_or_a_schema_is_unchanged(self) -> None:
        padded = ' \n{"status": "```"}\n '
        self.assertEqual(self.structured(padded).text, padded)
        fenced = '```json\n{"status": "in"}\n```'
        result = self.openai(FakeTransport(json_response(openai_payload(fenced)))).complete(
            PROMPT, purpose="profile", run_id=self.run_id
        )
        self.assertEqual(result.text, fenced)

    def test_a_fence_changes_neither_request_nor_call_record(self) -> None:
        bodies = []
        for content in ('{"status": "in"}', '```json\n{"status": "in"}\n```'):
            transport = FakeTransport(json_response(openai_payload(content)))
            self.openai(transport).complete(
                PROMPT, purpose="classify", run_id=self.run_id, json_schema=SCHEMA
            )
            bodies.append(transport.calls[0].body)
        self.assertEqual(bodies[0], bodies[1])
        skip = {"id", "latency_ms", "created_at"}
        plain, fenced = (
            {c.name: getattr(r, c.name) for c in LlmCall.__table__.columns if c.name not in skip}
            for r in self.rows()
        )
        self.assertEqual(plain, fenced)
        self.assertEqual(fenced["prompt_hash"], hash_prompt(PROMPT))
        self.assertEqual(fenced["status"], OK)

    def test_missing_content_raises_prompt_free_error(self) -> None:
        payload = {"choices": [{"message": {"role": "assistant", "content": None}}]}
        transport = FakeTransport(json_response(payload))

        with self.assertRaises(LlmError) as caught:
            self.openai(transport).complete(PROMPT, purpose="screen", run_id=self.run_id)

        self.assertNotIn(PROMPT, str(caught.exception))
        self.assertNotIn("None", str(caught.exception))

    def test_http_failure_raises_status_and_writes_one_error_row(self) -> None:
        stream = self.configure_logging_for_test()
        failure = HttpResponse(status=500, body=RESPONSE_BODY.encode("utf-8"))
        transport = FakeTransport(failure, failure)  # AD-18: one transient retry
        llm = self.openai(transport, api_key="sk-local-secret", sleep=lambda _s: None)

        with self.assertRaises(LlmError) as caught:
            llm.complete(PROMPT, purpose="screen", run_id=self.run_id)

        error = str(caught.exception)
        self.assertIn("500", error)
        self.assertNotIn(PROMPT, error)
        self.assertNotIn(RESPONSE_BODY, error)
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].status, ERROR)
        self.assertIsNotNone(rows[0].error)
        assert rows[0].error is not None
        self.assertIn("500", rows[0].error)
        self.assertNotIn(PROMPT, rows[0].error)
        self.assertNotIn(RESPONSE_BODY, rows[0].error)
        output = stream.getvalue()
        self.assertNotIn(PROMPT, output)
        self.assertNotIn("sk-local-secret", output)

    def test_success_writes_one_row_with_run_usage_and_latency(self) -> None:
        stream = self.configure_logging_for_test()
        transport = FakeTransport(json_response(openai_payload("hello")))
        llm = self.openai(transport, api_key="sk-local-secret")

        llm.complete(PROMPT, purpose="screen", run_id=self.run_id)

        rows = self.rows()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row.run_id, self.run_id)
        self.assertEqual(row.model, "local-small")
        self.assertEqual(row.purpose, "screen")
        self.assertEqual(row.prompt_hash, hash_prompt(PROMPT))
        self.assertEqual(row.tokens_in, 11)
        self.assertEqual(row.tokens_out, 7)
        self.assertGreaterEqual(row.latency_ms, 0)
        self.assertEqual(row.status, OK)
        self.assertIsNone(row.error)
        self.assertFalse(row.cache_hit)
        output = stream.getvalue()
        self.assertNotIn(PROMPT, output)
        self.assertNotIn("sk-local-secret", output)
        self.assertIn("prompt_hash=" + hash_prompt(PROMPT), output)

    def test_prompt_absent_from_every_column(self) -> None:
        transport = FakeTransport(json_response(openai_payload("hello")))
        self.openai(transport).complete(PROMPT, purpose="screen", run_id=self.run_id)
        row = self.rows()[0]
        for column in LlmCall.__table__.columns:
            self.assertNotIn(PROMPT, str(getattr(row, column.key)), column.key)

    def test_usage_computes_cost_from_optional_rates(self) -> None:
        transport = FakeTransport(
            json_response(openai_payload("hi", tokens_in=1000, tokens_out=500))
        )
        llm = self.openai(transport, cost_per_mtok_in=2.0, cost_per_mtok_out=8.0)

        result = llm.complete(PROMPT, purpose="screen", run_id=self.run_id)

        self.assertAlmostEqual(result.cost, 0.002 + 0.004)
        self.assertAlmostEqual(self.rows()[0].cost, 0.006)

    def test_cost_defaults_to_zero(self) -> None:
        transport = FakeTransport(json_response(openai_payload("hi")))
        result = self.openai(transport).complete(PROMPT, purpose="screen", run_id=self.run_id)
        self.assertEqual(result.cost, 0.0)

    def test_two_calls_write_two_rows(self) -> None:
        transport = FakeTransport(
            json_response(openai_payload("one")), json_response(openai_payload("two"))
        )
        llm = self.openai(transport)
        for _ in range(2):
            llm.complete(PROMPT, purpose="screen", run_id=self.run_id)
        self.assertEqual(len(self.rows()), 2)

    def test_timeout_is_passed_to_the_transport(self) -> None:
        transport = FakeTransport(json_response(openai_payload("hi")))
        llm = self.openai(transport, timeout=7.5)
        llm.complete(PROMPT, purpose="screen", run_id=self.run_id)
        self.assertEqual(transport.calls[0].timeout, 7.5)

    def test_trailing_slash_in_base_url_is_handled(self) -> None:
        transport = FakeTransport(json_response(openai_payload("hi")))
        llm = OpenAICompatibleLLM(
            "http://gateway:8000/v1/", "local-small", db=self.engine, transport=transport
        )
        llm.complete(PROMPT, purpose="screen", run_id=self.run_id)
        self.assertEqual(transport.calls[0].url, "http://gateway:8000/v1/chat/completions")

    def test_invalid_timeout_is_rejected(self) -> None:
        for bad in (0.0, -1.0, math.inf, math.nan):
            with self.subTest(timeout=bad), self.assertRaises(ValueError):
                self.openai(FakeTransport(), timeout=bad)

    def test_invalid_schema_mode_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.openai(FakeTransport(), schema_mode="yaml")

    def test_empty_base_url_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            OpenAICompatibleLLM(" ", "local-small", db=self.engine, transport=FakeTransport())

    def test_default_timeout_is_finite(self) -> None:
        self.assertTrue(math.isfinite(DEFAULT_TIMEOUT_SECONDS))
        self.assertGreater(DEFAULT_TIMEOUT_SECONDS, 0)


class AnthropicTests(LlmAdapterTestCase):
    def test_sends_url_headers_and_parses_text_and_usage(self) -> None:
        transport = FakeTransport(
            json_response(
                anthropic_payload(
                    [
                        {"type": "text", "text": "first"},
                        {"type": "text", "text": "second"},
                    ]
                )
            )
        )
        llm = self.anthropic(transport)

        result = llm.complete(PROMPT, purpose="profile", run_id=self.run_id)

        call = transport.calls[0]
        self.assertEqual(call.url, "https://api.anthropic.test/v1/messages")
        self.assertEqual(call.headers["x-api-key"], "sk-ant-secret")
        self.assertEqual(call.headers["anthropic-version"], "2023-06-01")
        self.assertEqual(call.headers["Content-Type"], "application/json")
        self.assertNotIn("Authorization", call.headers)
        body = json.loads(call.body)
        self.assertEqual(body["model"], "cloud-large")
        self.assertEqual(body["messages"], [{"role": "user", "content": PROMPT}])
        self.assertGreater(body["max_tokens"], 0)
        self.assertNotIn("tools", body)
        self.assertNotIn("sk-ant-secret", call.body.decode("utf-8"))

        self.assertEqual(result.text, "first\nsecond")
        self.assertIsNone(result.parsed)
        self.assertEqual(result.tokens_in, 13)
        self.assertEqual(result.tokens_out, 5)
        self.assertFalse(result.cache_hit)

    def test_schema_offers_the_result_tool_with_auto_choice(self) -> None:
        transport = FakeTransport(
            json_response(
                anthropic_payload(
                    [
                        {"type": "text", "text": "ok"},
                        {
                            "type": "tool_use",
                            "id": "t1",
                            "name": "emit_result",
                            "input": {"status": "in"},
                        },
                    ]
                )
            )
        )
        llm = self.anthropic(transport)

        result = llm.complete(PROMPT, purpose="classify", run_id=self.run_id, json_schema=SCHEMA)

        body = json.loads(transport.calls[0].body)
        self.assertEqual(body["tools"][0]["name"], "emit_result")
        self.assertIs(body["tools"][0]["strict"], True)
        self.assertEqual(
            body["tools"][0]["input_schema"], {**SCHEMA, "additionalProperties": False}
        )
        self.assertNotIn("additionalProperties", SCHEMA)  # the caller's schema is not mutated
        self.assertEqual(body["tool_choice"], {"type": "auto"})
        self.assertIn("emit_result", body["messages"][0]["content"])
        self.assertEqual(result.parsed, {"status": "in"})
        self.assertEqual(result.text, "ok")

    def test_refusal_stop_reason_raises_before_content_is_read(self) -> None:
        body = anthropic_payload([{"type": "text", "text": "x"}])
        body["stop_reason"] = "refusal"
        transport = FakeTransport(json_response(body))
        llm = self.anthropic(transport)
        with self.assertRaisesRegex(LlmError, "refus"):
            llm.complete(PROMPT, purpose="classify", run_id=self.run_id, json_schema=SCHEMA)

    def test_max_tokens_stop_reason_on_structured_call_raises_schema_error(self) -> None:
        body = anthropic_payload(
            [{"type": "tool_use", "id": "t1", "name": "emit_result", "input": {"status": "in"}}],
            tokens_out=1024,
        )
        body["stop_reason"] = "max_tokens"
        transport = FakeTransport(json_response(body))
        with self.assertRaisesRegex(LlmSchemaError, "max_tokens.*2048"):
            self.anthropic(transport, max_tokens=2048).complete(
                PROMPT, purpose="classify", run_id=self.run_id, json_schema=SCHEMA
            )
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].status, ERROR)
        self.assertEqual(rows[0].tokens_out, 1024)

    def test_max_tokens_stop_reason_without_schema_returns_text(self) -> None:
        body = anthropic_payload([{"type": "text", "text": "partial"}])
        body["stop_reason"] = "max_tokens"
        result = self.anthropic(FakeTransport(json_response(body))).complete(
            PROMPT, purpose="profile", run_id=self.run_id
        )
        self.assertEqual(result.text, "partial")

    def test_end_turn_structured_answer_is_unaffected(self) -> None:
        body = anthropic_payload(
            [{"type": "tool_use", "id": "t1", "name": "emit_result", "input": {"status": "in"}}]
        )
        body["stop_reason"] = "tool_use"
        result = self.anthropic(FakeTransport(json_response(body))).complete(
            PROMPT, purpose="classify", run_id=self.run_id, json_schema=SCHEMA
        )
        self.assertEqual(result.parsed, {"status": "in"})

    def test_schema_without_a_tool_use_block_raises_typed_error_after_one_retry(self) -> None:
        no_tool = anthropic_payload([{"type": "text", "text": "no tool"}])
        transport = FakeTransport(json_response(no_tool), json_response(no_tool))
        costs: list[float] = []

        with self.assertRaisesRegex(LlmSchemaError, "response has no tool_use block") as caught:
            self.anthropic(
                transport,
                cost_per_mtok_in=1.0,
                on_cost=lambda cost, _run: costs.append(cost),
            ).complete(PROMPT, purpose="classify", run_id=self.run_id, json_schema=SCHEMA)
        self.assertNotIn(PROMPT, str(caught.exception))
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(len(costs), 2)
        rows = self.rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual([r.status for r in rows], [ERROR, ERROR])

    def test_retry_count_is_one(self) -> None:
        self.assertEqual(SCHEMA_RETRIES, 1)

    def test_missing_tool_use_then_tool_use_returns_parsed_with_summed_cost(self) -> None:
        transport = FakeTransport(
            json_response(
                anthropic_payload([{"type": "text", "text": "no tool"}], tokens_in=10, tokens_out=2)
            ),
            json_response(
                anthropic_payload(
                    [
                        {
                            "type": "tool_use",
                            "id": "t1",
                            "name": "emit_result",
                            "input": {"status": "in"},
                        }
                    ],
                    tokens_in=20,
                    tokens_out=4,
                )
            ),
        )
        costs: list[float] = []
        llm = self.anthropic(
            transport,
            cost_per_mtok_in=1_000_000.0,
            cost_per_mtok_out=0.0,
            on_cost=lambda cost, _run: costs.append(cost),
        )

        result = llm.complete(PROMPT, purpose="classify", run_id=self.run_id, json_schema=SCHEMA)

        self.assertEqual(result.parsed, {"status": "in"})
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(costs, [10.0, 20.0])
        self.assertEqual(result.cost, 30.0)
        self.assertEqual((result.tokens_in, result.tokens_out), (30, 6))
        rows = self.rows()
        self.assertEqual([r.status for r in rows], [ERROR, OK])
        self.assertEqual([r.tokens_in for r in rows], [10, 20])
        self.assertEqual([r.tokens_out for r in rows], [2, 4])

    def test_tool_use_on_first_attempt_makes_one_request(self) -> None:
        transport = FakeTransport(
            json_response(
                anthropic_payload(
                    [
                        {
                            "type": "tool_use",
                            "id": "t1",
                            "name": "emit_result",
                            "input": {"status": "in"},
                        }
                    ]
                )
            )
        )
        result = self.anthropic(transport).complete(
            PROMPT, purpose="classify", run_id=self.run_id, json_schema=SCHEMA
        )
        self.assertEqual(result.parsed, {"status": "in"})
        self.assertEqual(len(transport.calls), 1)

    def test_refusal_and_max_tokens_are_not_retried(self) -> None:
        for stop in ("refusal", "max_tokens"):
            with self.subTest(stop=stop):
                body = anthropic_payload([{"type": "text", "text": "x"}])
                body["stop_reason"] = stop
                transport = FakeTransport(json_response(body))
                with self.assertRaises(LlmError):
                    self.anthropic(transport).complete(
                        PROMPT, purpose="classify", run_id=self.run_id, json_schema=SCHEMA
                    )
                self.assertEqual(len(transport.calls), 1)

    def test_unstructured_call_without_tool_use_is_not_retried(self) -> None:
        transport = FakeTransport(json_response(anthropic_payload([{"type": "text", "text": "t"}])))
        result = self.anthropic(transport).complete(PROMPT, purpose="profile", run_id=self.run_id)
        self.assertEqual(result.text, "t")
        self.assertEqual(len(transport.calls), 1)

    def test_http_failure_is_prompt_free_and_logs_one_error_row(self) -> None:
        stream = self.configure_logging_for_test()
        failure = HttpResponse(status=429, body=RESPONSE_BODY.encode("utf-8"))
        transport = FakeTransport(failure, failure)  # AD-18: one transient retry

        with self.assertRaises(LlmError) as caught:
            self.anthropic(transport, sleep=lambda _s: None).complete(
                PROMPT, purpose="profile", run_id=self.run_id
            )

        error = str(caught.exception)
        self.assertIn("429", error)
        self.assertNotIn(PROMPT, error)
        self.assertNotIn(RESPONSE_BODY, error)
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].status, ERROR)
        assert rows[0].error is not None
        self.assertNotIn(PROMPT, rows[0].error)
        self.assertNotIn(RESPONSE_BODY, rows[0].error)
        self.assertNotIn(PROMPT, stream.getvalue())
        self.assertNotIn("sk-ant-secret", stream.getvalue())

    def test_success_writes_one_row_with_usage(self) -> None:
        transport = FakeTransport(
            json_response(anthropic_payload([{"type": "text", "text": "hello"}]))
        )
        self.anthropic(transport).complete(PROMPT, purpose="profile", run_id=self.run_id)

        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].model, "cloud-large")
        self.assertEqual(rows[0].tokens_in, 13)
        self.assertEqual(rows[0].tokens_out, 5)
        self.assertEqual(rows[0].status, OK)
        self.assertEqual(rows[0].prompt_hash, hash_prompt(PROMPT))

    def test_missing_api_key_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            AnthropicLLM("https://api.anthropic.test", "cloud-large", api_key="", db=self.engine)

    def test_invalid_timeout_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.anthropic(FakeTransport(), timeout=0.0)

    def test_invalid_max_tokens_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            self.anthropic(FakeTransport(), max_tokens=0)

    def test_malformed_json_body_raises_prompt_free_error(self) -> None:
        transport = FakeTransport(HttpResponse(status=200, body=RESPONSE_BODY.encode("utf-8")))
        with self.assertRaises(LlmError) as caught:
            self.anthropic(transport).complete(PROMPT, purpose="profile", run_id=self.run_id)
        self.assertNotIn(RESPONSE_BODY, str(caught.exception))
        self.assertNotIn(PROMPT, str(caught.exception))


class FactoryTests(LlmAdapterTestCase):
    def settings(self, **kwargs: Any) -> Settings:
        values: dict[str, Any] = {
            "llm_gateway_url": "http://gateway:8000/v1",
            "local_model": "local-small",
            "cloud_llm_model": "cloud-large",
            "cloud_spend_ledger": os.devnull,  # CS-01 guard: empty ledger, never flushed
        }
        values.update(kwargs)
        return Settings(**values)

    def test_local_backend_uses_gateway_and_local_model(self) -> None:
        transport = FakeTransport(json_response(openai_payload("hi")))
        llm = build_llm(self.settings(), "local", db=self.engine, transport=transport)
        self.assertIsInstance(llm, OpenAICompatibleLLM)
        self.assertEqual(llm.model, "local-small")
        llm.complete(PROMPT, purpose="screen", run_id=self.run_id)
        self.assertEqual(transport.calls[0].url, "http://gateway:8000/v1/chat/completions")

    def test_local_backend_sends_gateway_key_as_bearer(self) -> None:
        transport = FakeTransport(json_response(openai_payload("hi")))
        llm = build_llm(
            self.settings(llm_gateway_api_key="fake-test-key"),
            "local",
            db=self.engine,
            transport=transport,
        )
        llm.complete(PROMPT, purpose="screen", run_id=self.run_id)
        self.assertEqual(transport.calls[0].headers["Authorization"], "Bearer fake-test-key")

    def test_local_backend_without_gateway_key_sends_no_authorization(self) -> None:
        for key in (None, "", "  "):
            with self.subTest(key=key):
                transport = FakeTransport(json_response(openai_payload("hi")))
                llm = build_llm(
                    self.settings(llm_gateway_api_key=key),
                    "local",
                    db=self.engine,
                    transport=transport,
                )
                llm.complete(PROMPT, purpose="screen", run_id=self.run_id)
                self.assertNotIn("Authorization", transport.calls[0].headers)

    def test_gateway_key_never_reaches_logs_or_llm_call_rows(self) -> None:
        stream = io.StringIO()
        handler = configure_logging("DEBUG", stream=stream)
        self.addCleanup(handler.close)
        self.addCleanup(logging.getLogger().removeHandler, handler)
        transport = FakeTransport(
            json_response(openai_payload("hi")),
            HttpResponse(status=400, body=RESPONSE_BODY.encode("utf-8")),
        )
        llm = build_llm(
            self.settings(llm_gateway_api_key="fake-test-key"),
            "local",
            db=self.engine,
            transport=transport,
        )
        llm.complete(PROMPT, purpose="screen", run_id=self.run_id)
        with self.assertRaises(LlmError) as caught:
            llm.complete(PROMPT, purpose="screen", run_id=self.run_id)
        self.assertNotIn("fake-test-key", str(caught.exception))
        self.assertNotIn("fake-test-key", repr(llm))
        self.assertNotIn("fake-test-key", stream.getvalue())
        rows = self.rows()
        self.assertEqual(len(rows), 2)
        for row in rows:
            values = [getattr(row, c.key) for c in sa.inspect(LlmCall).columns]
            self.assertNotIn("fake-test-key", repr(values))

    def test_vllm_and_openai_aliases_select_the_compatible_client(self) -> None:
        for backend in ("vllm", "openai", "openai-compatible"):
            with self.subTest(backend=backend):
                llm = build_llm(self.settings(), backend, db=self.engine, transport=FakeTransport())
                self.assertIsInstance(llm, OpenAICompatibleLLM)

    def test_cloud_backend_uses_anthropic_with_the_cloud_model(self) -> None:
        transport = FakeTransport(
            json_response(anthropic_payload([{"type": "text", "text": "hi"}]))
        )
        llm = build_llm(
            self.settings(cloud_api_key="sk-cloud"),
            "cloud",
            db=self.engine,
            transport=transport,
        )
        self.assertIsInstance(llm, AnthropicLLM)
        self.assertEqual(llm.model, "cloud-large")
        llm.complete(PROMPT, purpose="profile", run_id=self.run_id)
        self.assertEqual(transport.calls[0].url, "https://api.anthropic.com/v1/messages")
        self.assertEqual(transport.calls[0].headers["x-api-key"], "sk-cloud")

    def test_cloud_backend_uses_cloud_max_tokens_setting(self) -> None:
        transport = FakeTransport(
            json_response(anthropic_payload([{"type": "text", "text": "hi"}]))
        )
        llm = build_llm(
            self.settings(cloud_api_key="sk-cloud", cloud_max_tokens=4096),
            "cloud",
            db=self.engine,
            transport=transport,
        )
        llm.complete(PROMPT, purpose="profile", run_id=self.run_id)
        self.assertEqual(json.loads(transport.calls[0].body)["max_tokens"], 4096)

    def test_cloud_backend_default_cap_is_unchanged(self) -> None:
        transport = FakeTransport(
            json_response(anthropic_payload([{"type": "text", "text": "hi"}]))
        )
        llm = build_llm(
            self.settings(cloud_api_key="sk-cloud"), "cloud", db=self.engine, transport=transport
        )
        llm.complete(PROMPT, purpose="profile", run_id=self.run_id)
        self.assertEqual(json.loads(transport.calls[0].body)["max_tokens"], 1024)

    def test_cloud_backend_honors_explicit_max_tokens(self) -> None:
        for cap in (4096, 512):
            transport = FakeTransport(
                json_response(anthropic_payload([{"type": "text", "text": "hi"}]))
            )
            llm = build_llm(
                self.settings(cloud_api_key="sk-cloud"),
                "cloud",
                db=self.engine,
                transport=transport,
                max_tokens=cap,
            )
            llm.complete(PROMPT, purpose="profile", run_id=self.run_id)
            self.assertEqual(json.loads(transport.calls[0].body)["max_tokens"], cap)

    def test_cloud_backend_rejects_nonpositive_max_tokens(self) -> None:
        for bad in (0, -1):
            with self.assertRaises(ValueError):
                build_llm(
                    self.settings(cloud_api_key="sk-cloud"),
                    "cloud",
                    db=self.engine,
                    transport=FakeTransport(),
                    max_tokens=bad,
                )

    def test_anthropic_backend_alias(self) -> None:
        llm = build_llm(
            self.settings(cloud_api_key="sk-cloud"),
            "anthropic",
            db=self.engine,
            transport=FakeTransport(),
        )
        self.assertIsInstance(llm, AnthropicLLM)

    def test_cloud_backend_without_a_key_is_refused(self) -> None:
        with self.assertRaises(ValueError) as caught:
            build_llm(self.settings(), "cloud", db=self.engine, transport=FakeTransport())
        self.assertIn("DM_CLOUD_LLM_API_KEY", str(caught.exception))

    def test_unknown_backend_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            build_llm(self.settings(), "magic", db=self.engine, transport=FakeTransport())


class DefaultTransportTests(unittest.TestCase):
    def test_default_transport_is_urllib(self) -> None:
        self.assertTrue(callable(urllib_transport))

    def test_transport_choice_defaults_to_urllib(self) -> None:
        engine = memory_engine()
        self.addCleanup(engine.dispose)
        llm = OpenAICompatibleLLM("http://gateway:8000/v1", "local-small", db=engine)
        self.assertIs(llm.transport, urllib_transport)


class LoggingBoundaryTests(LlmAdapterTestCase):
    def test_error_row_uses_the_context_helper_once(self) -> None:
        # The adapter must not write its own row on top of ``log_llm_call``.
        transport = FakeTransport(HttpResponse(status=401))
        with self.assertRaises(LlmError):
            self.openai(transport).complete(PROMPT, purpose="screen", run_id=self.run_id)
        self.assertEqual(len(self.rows()), 1)

    def test_manual_helper_and_adapter_are_distinct_paths(self) -> None:
        # Guards against the adapter bypassing ``log_llm_call``: a direct helper
        # call still produces exactly its own row.
        with log_llm_call(self.engine, run_id=self.run_id, model="x", purpose="test", prompt="p"):
            pass
        self.assertEqual(len(self.rows()), 1)


class HttpRetryTests(LlmAdapterTestCase):
    """AD-18: one retry of the POST on a transient HTTP status."""

    def make(self, kind: str, transport: Any) -> tuple[Any, list[float], list[float]]:
        sleeps: list[float] = []
        costs: list[float] = []
        if kind == "openai":
            llm: Any = self.openai(
                transport, sleep=sleeps.append, cost_per_mtok_in=1.0, cost_per_mtok_out=2.0
            )
        else:
            llm = self.anthropic(
                transport,
                sleep=sleeps.append,
                cost_per_mtok_in=1.0,
                cost_per_mtok_out=2.0,
                on_cost=lambda cost, _run: costs.append(cost),
            )
        return llm, sleeps, costs

    def ok(self, kind: str) -> HttpResponse:
        if kind == "openai":
            return json_response(openai_payload("hi", tokens_in=100, tokens_out=10))
        return json_response(
            anthropic_payload([{"type": "text", "text": "hi"}], tokens_in=100, tokens_out=10)
        )

    def test_constants(self) -> None:
        self.assertEqual(HTTP_RETRIES, 1)
        self.assertGreater(HTTP_RETRY_DELAY_SECONDS, 0)
        self.assertEqual(set(HTTP_RETRY_STATUSES), {408, 429, 500, 502, 503, 504, 529})

    def test_429_then_200_returns_result(self) -> None:
        for kind in ("openai", "anthropic"):
            with self.subTest(kind=kind):
                before = len(self.rows())
                transport = FakeTransport(HttpResponse(status=429, body=b"slow"), self.ok(kind))
                llm, sleeps, costs = self.make(kind, transport)
                result = llm.complete(PROMPT, purpose="screen", run_id=self.run_id)
                self.assertEqual(result.text, "hi")
                self.assertEqual(len(transport.calls), 2)
                self.assertEqual(transport.calls[0].body, transport.calls[1].body)
                self.assertEqual(sleeps, [HTTP_RETRY_DELAY_SECONDS])
                self.assertEqual(len(self.rows()) - before, 1)
                expected = 100 / 1_000_000 * 1.0 + 10 / 1_000_000 * 2.0
                self.assertAlmostEqual(result.cost, expected)
                if kind == "anthropic":
                    self.assertEqual(len(costs), 1)
                    self.assertAlmostEqual(costs[0], expected)

    def test_503_twice_raises_after_two_posts(self) -> None:
        for kind in ("openai", "anthropic"):
            with self.subTest(kind=kind):
                transport = FakeTransport(
                    HttpResponse(status=503, body=b"x"), HttpResponse(status=503, body=b"x")
                )
                llm, sleeps, _ = self.make(kind, transport)
                with self.assertRaises(LlmError) as caught:
                    llm.complete(PROMPT, purpose="screen", run_id=self.run_id)
                self.assertEqual(caught.exception.status, 503)
                self.assertEqual(len(transport.calls), 2)
                self.assertEqual(len(sleeps), 1)

    def test_non_transient_4xx_is_not_retried(self) -> None:
        for kind in ("openai", "anthropic"):
            for status in (400, 401, 404):
                with self.subTest(kind=kind, status=status):
                    transport = FakeTransport(HttpResponse(status=status, body=b"x"))
                    llm, sleeps, _ = self.make(kind, transport)
                    with self.assertRaises(LlmError) as caught:
                        llm.complete(PROMPT, purpose="screen", run_id=self.run_id)
                    self.assertEqual(caught.exception.status, status)
                    self.assertEqual(len(transport.calls), 1)
                    self.assertEqual(sleeps, [])

    def test_transport_failure_is_not_retried(self) -> None:
        for kind in ("openai", "anthropic"):
            with self.subTest(kind=kind):
                calls: list[str] = []

                def failing(url: str, **_: Any) -> HttpResponse:
                    calls.append(url)
                    raise LlmError("transport failed: timed out")

                llm, sleeps, _ = self.make(kind, failing)
                with self.assertRaises(LlmError):
                    llm.complete(PROMPT, purpose="screen", run_id=self.run_id)
                self.assertEqual(len(calls), 1)
                self.assertEqual(sleeps, [])

    def test_success_first_makes_one_post(self) -> None:
        for kind in ("openai", "anthropic"):
            with self.subTest(kind=kind):
                transport = FakeTransport(self.ok(kind))
                llm, sleeps, _ = self.make(kind, transport)
                llm.complete(PROMPT, purpose="screen", run_id=self.run_id)
                self.assertEqual(len(transport.calls), 1)
                self.assertEqual(sleeps, [])

    def test_each_transient_status_retries(self) -> None:
        for kind in ("openai", "anthropic"):
            for status in (408, 429, 500, 502, 503, 504, 529):
                with self.subTest(kind=kind, status=status):
                    transport = FakeTransport(HttpResponse(status=status, body=b"x"), self.ok(kind))
                    llm, sleeps, _ = self.make(kind, transport)
                    llm.complete(PROMPT, purpose="screen", run_id=self.run_id)
                    self.assertEqual(len(transport.calls), 2)
                    self.assertEqual(sleeps, [HTTP_RETRY_DELAY_SECONDS])


if __name__ == "__main__":
    unittest.main()
