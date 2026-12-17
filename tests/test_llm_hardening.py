"""Hardening tests for ``adapters/llm.py`` (AD-766A).

Offline unit tests plus loopback ``http.server`` checks covering:
- ``MAX_RESPONSE_BYTES`` cap in ``urllib_transport`` and ``_BaseHttpLLM._post``
- ``HTTPError.close()`` hygiene in ``urllib_transport``
- Deep-JSON ``RecursionError`` handling in ``_decode_body``
- Strict ``bool`` rejection in numeric validators
"""

from __future__ import annotations

import email.message
import http.server
import io
import json
import threading
import unittest
import urllib.error
from typing import Any
from unittest import mock

import sqlalchemy as sa
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

import adapters.llm as llm_mod
from adapters.llm import (
    AnthropicLLM,
    BudgetedLLM,
    HttpResponse,
    LlmError,
    OpenAICompatibleLLM,
    urllib_transport,
)
from core.llm_calls import ERROR, LlmCall
from core.runs import Run, create_all

SECRET_BODY = "secret-provider-body-must-never-leak"
PROMPT = "secret-prompt-must-never-leak"


def _memory_engine() -> Engine:
    return create_engine(
        "sqlite+pysqlite:///:memory:",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )


def _openai_bytes(content: str) -> bytes:
    payload = {
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 3},
    }
    return json.dumps(payload).encode("utf-8")


def _anthropic_bytes(text: str) -> bytes:
    payload = {
        "content": [{"type": "text", "text": text}],
        "usage": {"input_tokens": 5, "output_tokens": 3},
    }
    return json.dumps(payload).encode("utf-8")


class _LoopbackServer:
    """Minimal loopback HTTP server returning a fixed status and body to POST requests."""

    def __init__(self, status: int, body: bytes) -> None:
        self.status = status
        self.body = body
        self._server: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    def __enter__(self) -> str:
        status = self.status
        body = self.body

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length", "0"))
                if length:
                    self.rfile.read(length)
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except BrokenPipeError:
                    pass

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                del format, args

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        host, port = self._server.server_address
        return f"http://{host}:{port}"

    def __exit__(self, *_: object) -> None:
        assert self._server is not None and self._thread is not None
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


class _HardeningTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = _memory_engine()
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


class ResponseSizeCapTests(_HardeningTestCase):
    def test_max_response_bytes_constant_is_16_mib(self) -> None:
        self.assertEqual(llm_mod.MAX_RESPONSE_BYTES, 16 * 1024 * 1024)

    def test_urllib_transport_allows_exact_limit_and_rejects_one_byte_over(self) -> None:
        payload = _openai_bytes("ok")
        with _LoopbackServer(200, payload) as url:
            resp = urllib_transport(
                url, headers={}, body=b"{}", timeout=5.0, max_bytes=len(payload)
            )
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.body, payload)

        oversized = (SECRET_BODY * 10).encode("utf-8")
        limit = 32
        with _LoopbackServer(200, oversized) as url:
            with self.assertRaises(LlmError) as ctx:
                urllib_transport(url, headers={}, body=b"{}", timeout=5.0, max_bytes=limit)
        self.assertEqual(str(ctx.exception), f"response exceeds {limit} bytes")
        self.assertNotIn(SECRET_BODY, str(ctx.exception))

    def test_urllib_transport_rejects_invalid_max_bytes(self) -> None:
        for bad in (0, -5, True, False):
            with self.subTest(max_bytes=bad), self.assertRaises(ValueError):
                urllib_transport(
                    "http://127.0.0.1:1",
                    headers={},
                    body=b"{}",
                    timeout=5.0,
                    max_bytes=bad,
                )

    def test_default_transport_passes_max_response_bytes_to_urllib(self) -> None:
        payload = _openai_bytes(SECRET_BODY)
        limit = len(payload) - 1
        with _LoopbackServer(200, payload) as base_url:
            client = OpenAICompatibleLLM(
                base_url, "local-small", db=self.engine, max_response_bytes=limit
            )
            self.assertIs(client.transport, urllib_transport)
            with self.assertRaises(LlmError) as ctx:
                client.complete(PROMPT, purpose="screen", run_id=self.run_id)
        self.assertEqual(str(ctx.exception), f"response exceeds {limit} bytes")
        self.assertNotIn(SECRET_BODY, str(ctx.exception))
        self.assertNotIn(PROMPT, str(ctx.exception))
        [row] = self.rows()
        self.assertEqual(row.status, ERROR)

    def test_injected_transport_enforces_max_response_bytes_on_both_clients(self) -> None:
        for kind, raw in (
            ("openai", _openai_bytes(SECRET_BODY)),
            ("anthropic", _anthropic_bytes(SECRET_BODY)),
        ):
            with self.subTest(kind=kind):
                before = len(self.rows())
                limit = len(raw) - 1

                def fake_transport(
                    url: str, *, headers: Any, body: bytes, timeout: float, _raw: bytes = raw
                ) -> HttpResponse:
                    del url, headers, body, timeout
                    return HttpResponse(status=200, body=_raw)

                if kind == "openai":
                    client: Any = OpenAICompatibleLLM(
                        "http://gateway:8000/v1",
                        "local-small",
                        db=self.engine,
                        transport=fake_transport,
                        max_response_bytes=limit,
                    )
                else:
                    client = AnthropicLLM(
                        "https://api.anthropic.test",
                        "cloud-large",
                        api_key="sk-test",
                        db=self.engine,
                        transport=fake_transport,
                        max_response_bytes=limit,
                    )

                with self.assertRaises(LlmError) as ctx:
                    client.complete(PROMPT, purpose="screen", run_id=self.run_id)
                self.assertEqual(str(ctx.exception), f"response exceeds {limit} bytes")
                self.assertNotIn(SECRET_BODY, str(ctx.exception))
                self.assertNotIn(PROMPT, str(ctx.exception))
                self.assertEqual(len(self.rows()) - before, 1)

    def test_injected_transport_allows_exact_max_response_bytes(self) -> None:
        raw = _openai_bytes("ok")
        client = OpenAICompatibleLLM(
            "http://gateway:8000/v1",
            "local-small",
            db=self.engine,
            transport=lambda url, *, headers, body, timeout: HttpResponse(status=200, body=raw),
            max_response_bytes=len(raw),
        )
        result = client.complete(PROMPT, purpose="screen", run_id=self.run_id)
        self.assertEqual(result.text, "ok")

    def test_replaced_client_transport_still_enforces_cap(self) -> None:
        raw = _openai_bytes(SECRET_BODY)
        limit = len(raw) - 1
        client = OpenAICompatibleLLM(
            "http://gateway:8000/v1",
            "local-small",
            db=self.engine,
            max_response_bytes=limit,
        )
        client.transport = lambda url, *, headers, body, timeout: HttpResponse(status=200, body=raw)
        with self.assertRaises(LlmError) as ctx:
            client.complete(PROMPT, purpose="screen", run_id=self.run_id)
        self.assertEqual(str(ctx.exception), f"response exceeds {limit} bytes")

    def test_monkeypatched_urllib_transport_accepts_protocol_and_enforces_cap(self) -> None:
        ok_raw = _openai_bytes("ok")
        oversized_raw = _openai_bytes(SECRET_BODY)
        limit = len(oversized_raw) - 1
        self.assertLessEqual(len(ok_raw), limit)
        responses = iter(
            (
                HttpResponse(status=200, body=ok_raw),
                HttpResponse(status=200, body=oversized_raw),
            )
        )

        def strict_transport(
            url: str, *, headers: Any, body: bytes, timeout: float
        ) -> HttpResponse:
            del url, headers, body, timeout
            return next(responses)

        with mock.patch.object(llm_mod, "urllib_transport", strict_transport):
            client = OpenAICompatibleLLM(
                "http://gateway:8000/v1",
                "local-small",
                db=self.engine,
                max_response_bytes=limit,
            )
            self.assertIs(client.transport, strict_transport)
            result = client.complete(PROMPT, purpose="screen", run_id=self.run_id)
            self.assertEqual(result.text, "ok")

            with self.assertRaises(LlmError) as ctx:
                client.complete(PROMPT, purpose="screen", run_id=self.run_id)
            self.assertEqual(str(ctx.exception), f"response exceeds {limit} bytes")
            self.assertNotIn(SECRET_BODY, str(ctx.exception))
            self.assertNotIn(PROMPT, str(ctx.exception))


class HttpErrorCloseTests(unittest.TestCase):
    def test_urllib_transport_closes_http_error(self) -> None:
        closed = False

        class SpyHTTPError(urllib.error.HTTPError):
            def close(self) -> None:
                nonlocal closed
                closed = True
                super().close()

        err = SpyHTTPError(
            "http://gateway:8000/v1/chat/completions",
            503,
            "Service Unavailable",
            email.message.Message(),
            io.BytesIO(SECRET_BODY.encode("utf-8")),
        )
        with mock.patch("urllib.request.urlopen", side_effect=err):
            resp = urllib_transport(
                "http://gateway:8000/v1/chat/completions",
                headers={},
                body=b"{}",
                timeout=5.0,
            )
        self.assertTrue(closed)
        self.assertEqual(resp, HttpResponse(status=503, body=b""))

    def test_urllib_transport_handles_loopback_http_error_without_reading_body(self) -> None:
        with _LoopbackServer(503, SECRET_BODY.encode("utf-8")) as url:
            resp = urllib_transport(url, headers={}, body=b"{}", timeout=5.0)
        self.assertEqual(resp, HttpResponse(status=503, body=b""))


class DeepJsonRecursionTests(_HardeningTestCase):
    def test_decode_body_guards_against_recursion_error(self) -> None:
        deep = b'{"a":' * 150_000 + b"1" + b"}" * 150_000
        with self.assertRaises(LlmError) as ctx:
            llm_mod._decode_body(HttpResponse(status=200, body=deep))
        self.assertEqual(str(ctx.exception), "response body is nested too deeply")

    def test_decode_body_maps_json_loads_recursion_error_deterministically(self) -> None:
        with (
            mock.patch("adapters.llm.json.loads", side_effect=RecursionError("too deep")),
            self.assertRaises(LlmError) as ctx,
        ):
            llm_mod._decode_body(HttpResponse(status=200, body=b"{}"))
        self.assertEqual(str(ctx.exception), "response body is nested too deeply")

    def test_client_maps_deep_json_to_llm_error_and_logs_error_row(self) -> None:
        deep = b"[" * 150_000 + b"]" * 150_000
        client = OpenAICompatibleLLM(
            "http://gateway:8000/v1",
            "local-small",
            db=self.engine,
            transport=lambda url, *, headers, body, timeout: HttpResponse(status=200, body=deep),
        )
        with self.assertRaises(LlmError) as ctx:
            client.complete(PROMPT, purpose="screen", run_id=self.run_id)
        self.assertEqual(str(ctx.exception), "response body is nested too deeply")
        [row] = self.rows()
        self.assertEqual(row.status, ERROR)


class BoolRejectionValidatorTests(_HardeningTestCase):
    def test_validators_reject_bool(self) -> None:
        for flag in (True, False):
            with self.subTest(validator="_validate_timeout", value=flag):
                with self.assertRaises(ValueError):
                    llm_mod._validate_timeout(flag)
            with self.subTest(validator="_validate_rate", value=flag):
                with self.assertRaises(ValueError):
                    llm_mod._validate_rate(flag, "rate")
            with self.subTest(validator="_require_positive_int", value=flag):
                with self.assertRaises(ValueError):
                    llm_mod._require_positive_int(flag, "count")

    def test_clients_and_budget_reject_bool_numeric_args(self) -> None:
        def noop_transport(url: str, *, headers: Any, body: bytes, timeout: float) -> HttpResponse:
            del url, headers, body, timeout
            return HttpResponse(status=200, body=b"{}")

        for kwargs in (
            {"timeout": True},
            {"cost_per_mtok_in": True},
            {"cost_per_mtok_out": False},
            {"max_tokens": True},
            {"max_response_bytes": True},
        ):
            with self.subTest(client="openai", kwargs=kwargs), self.assertRaises(ValueError):
                OpenAICompatibleLLM(
                    "http://gateway:8000/v1",
                    "local-small",
                    db=self.engine,
                    transport=noop_transport,
                    **kwargs,  # type: ignore[arg-type]
                )

        for kwargs in (
            {"timeout": True},
            {"cost_per_mtok_in": False},
            {"cost_per_mtok_out": True},
            {"max_tokens": True},
            {"max_response_bytes": True},
        ):
            with self.subTest(client="anthropic", kwargs=kwargs), self.assertRaises(ValueError):
                AnthropicLLM(
                    "https://api.anthropic.test",
                    "cloud-large",
                    api_key="sk-test",
                    db=self.engine,
                    transport=noop_transport,
                    **kwargs,  # type: ignore[arg-type]
                )

        inner = OpenAICompatibleLLM(
            "http://gateway:8000/v1",
            "local-small",
            db=self.engine,
            transport=noop_transport,
        )
        for flag in (True, False):
            with self.subTest(budget_usd=flag), self.assertRaises(ValueError):
                BudgetedLLM(inner, budget_usd=flag)


if __name__ == "__main__":
    unittest.main()
