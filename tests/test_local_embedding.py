"""Tests for the in-process embedder and reranker (EQ-03 rank 3, D-008).

Fake loaders only: no model download, and the ``embed`` extra is not needed.
"""

from __future__ import annotations

import importlib.util
import math
import os
import unittest
from typing import Any
from unittest import mock

from adapters.embedding import (
    Embedder,
    EmbeddingError,
    EmbeddingShapeError,
    HttpEmbedder,
    HttpReranker,
    Reranker,
    RerankHit,
    build_embedder,
    build_reranker,
)
from adapters.local_embedding import LocalEmbedder, LocalReranker, _normalised
from core.config import Settings


class FakeEncoder:
    def __init__(self, *, dims: int = 3, drop: int = 0) -> None:
        self.calls: list[list[str]] = []
        self.dims = dims
        self.drop = drop

    def encode(self, texts: list[str], **kwargs: Any) -> list[list[float]]:
        self.calls.append(list(texts))
        rows = [[float(len(t))] + [1.0] * (self.dims - 1) for t in texts]
        return rows[: len(rows) - self.drop] if self.drop else rows


class FakeCrossEncoder:
    def __init__(self, scores: list[float]) -> None:
        self.scores = scores
        self.calls: list[list[tuple[str, str]]] = []

    def predict(self, pairs: list[tuple[str, str]], **kwargs: Any) -> list[float]:
        self.calls.append(list(pairs))
        return self.scores


class CountingLoader:
    def __init__(self, model_obj: Any) -> None:
        self.model_obj = model_obj
        self.loads: list[tuple[str, str]] = []

    def __call__(self, model: str, device: str) -> Any:
        self.loads.append((model, device))
        return self.model_obj


class LocalEmbedderTests(unittest.TestCase):
    def test_satisfies_protocols(self) -> None:
        embedder: Embedder = LocalEmbedder("m", loader=CountingLoader(FakeEncoder()))
        reranker: Reranker = LocalReranker("m", loader=CountingLoader(FakeCrossEncoder([])))
        self.assertEqual((embedder.model, reranker.model), ("m", "m"))

    def test_batches_and_shape_and_normalised(self) -> None:
        enc = FakeEncoder()
        emb = LocalEmbedder("m", batch_size=2, loader=CountingLoader(enc))
        vectors = emb.embed(["a", "bb", "ccc", "dddd", "e"])
        self.assertEqual([len(c) for c in enc.calls], [2, 2, 1])
        self.assertEqual(len(vectors), 5)
        for vector in vectors:
            self.assertEqual(len(vector), 3)
            self.assertTrue(all(isinstance(x, float) for x in vector))
            self.assertAlmostEqual(math.sqrt(sum(x * x for x in vector)), 1.0)

    def test_empty_input_does_not_load(self) -> None:
        loader = CountingLoader(FakeEncoder())
        self.assertEqual(LocalEmbedder("m", loader=loader).embed([]), [])
        self.assertEqual(loader.loads, [])

    def test_count_mismatch_raises_shape_error(self) -> None:
        emb = LocalEmbedder("m", loader=CountingLoader(FakeEncoder(drop=1)))
        with self.assertRaises(EmbeddingShapeError) as ctx:
            emb.embed(["secret passage one", "secret passage two"])
        self.assertNotIn("secret", str(ctx.exception))

    def test_rejects_bad_input(self) -> None:
        emb = LocalEmbedder("m", loader=CountingLoader(FakeEncoder()))
        with self.assertRaises(TypeError):
            emb.embed("abc")
        with self.assertRaises(ValueError):
            LocalEmbedder("m", batch_size=0, loader=CountingLoader(FakeEncoder()))
        with self.assertRaises(ValueError):
            LocalEmbedder(" ", loader=CountingLoader(FakeEncoder()))

    def test_model_loaded_once_with_device(self) -> None:
        loader = CountingLoader(FakeEncoder())
        emb = LocalEmbedder("m", loader=loader)
        self.assertEqual(loader.loads, [])
        emb.embed(["a"])
        emb.embed(["b", "c"])
        self.assertEqual(loader.loads, [("m", "cpu")])

    def test_large_finite_vector_normalises_without_overflow(self) -> None:
        class LargeEncoder:
            def encode(self, texts: list[str], **kwargs: Any) -> list[list[float]]:
                return [[1e200, 1e200] for _ in texts]

        emb = LocalEmbedder("m", loader=CountingLoader(LargeEncoder()))
        [vector] = emb.embed(["large"])
        expected = 1.0 / math.sqrt(2.0)
        self.assertAlmostEqual(vector[0], expected)
        self.assertAlmostEqual(vector[1], expected)
        self.assertAlmostEqual(math.hypot(*vector), 1.0)

    def test_normalised_rejects_zero_and_non_finite_norm(self) -> None:
        with self.assertRaises(EmbeddingShapeError):
            _normalised([0.0, 0.0])
        with self.assertRaises(EmbeddingShapeError):
            _normalised([float("inf"), 1.0])
        with self.assertRaises(EmbeddingShapeError):
            _normalised([float("nan"), 1.0])

    def test_non_callable_loader_rejected(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            LocalEmbedder("m", loader="not-callable")  # type: ignore[arg-type]
        self.assertIn("loader must be callable", str(ctx.exception))

    def test_loader_exception_wrapped_without_leaking_message(self) -> None:
        def failing_loader(model: str, device: str) -> Any:
            raise RuntimeError("secret loader failure")

        emb = LocalEmbedder("m", loader=failing_loader)
        with self.assertRaises(EmbeddingError) as ctx:
            emb.embed(["a"])
        self.assertIn("RuntimeError", str(ctx.exception))
        self.assertNotIn("secret", str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)

    def test_loader_embedding_error_reraised_untouched(self) -> None:
        def failing_loader(model: str, device: str) -> Any:
            raise EmbeddingShapeError("specific shape error")

        emb = LocalEmbedder("m", loader=failing_loader)
        with self.assertRaises(EmbeddingShapeError) as ctx:
            emb.embed(["a"])
        self.assertEqual(str(ctx.exception), "specific shape error")

    def test_encode_exception_wrapped_without_leaking_input(self) -> None:
        class FailingEncoder:
            def encode(self, texts: list[str], **kwargs: Any) -> list[list[float]]:
                raise RuntimeError(f"failed on {texts[0]}")

        emb = LocalEmbedder("m", loader=CountingLoader(FailingEncoder()))
        with self.assertRaises(EmbeddingError) as ctx:
            emb.embed(["secret passage"])
        self.assertIn("RuntimeError", str(ctx.exception))
        self.assertNotIn("secret", str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)

    def test_encode_embedding_error_reraised_untouched(self) -> None:
        class FailingEncoder:
            def encode(self, texts: list[str], **kwargs: Any) -> list[list[float]]:
                raise EmbeddingShapeError("backend shape failure")

        emb = LocalEmbedder("m", loader=CountingLoader(FailingEncoder()))
        with self.assertRaises(EmbeddingShapeError) as ctx:
            emb.embed(["a"])
        self.assertEqual(str(ctx.exception), "backend shape failure")


class LocalRerankerTests(unittest.TestCase):
    def test_orders_by_score_and_bounds_top_n(self) -> None:
        cross = FakeCrossEncoder([0.1, 0.9, 0.5])
        rr = LocalReranker("r", loader=CountingLoader(cross))
        hits = rr.rerank("q", ["d0", "d1", "d2"], top_n=2)
        self.assertEqual(hits, [RerankHit(1, 0.9), RerankHit(2, 0.5)])
        self.assertEqual(cross.calls, [[("q", "d0"), ("q", "d1"), ("q", "d2")]])

    def test_indices_in_range_and_empty(self) -> None:
        loader = CountingLoader(FakeCrossEncoder([0.3, 0.2]))
        rr = LocalReranker("r", loader=loader)
        self.assertEqual(rr.rerank("q", [], top_n=3), [])
        hits = rr.rerank("q", ["a", "b"], top_n=10)
        self.assertEqual(sorted(h.index for h in hits), [0, 1])

    def test_score_count_mismatch_raises(self) -> None:
        rr = LocalReranker("r", loader=CountingLoader(FakeCrossEncoder([0.3])))
        with self.assertRaises(EmbeddingShapeError) as ctx:
            rr.rerank("private query", ["private a", "private b"], top_n=2)
        self.assertNotIn("private", str(ctx.exception))

    def test_rejects_bad_input(self) -> None:
        rr = LocalReranker("r", loader=CountingLoader(FakeCrossEncoder([0.1])))
        with self.assertRaises(ValueError):
            rr.rerank(" ", ["a"], top_n=1)
        with self.assertRaises(ValueError):
            rr.rerank("q", ["a"], top_n=0)

    def test_model_loaded_once(self) -> None:
        loader = CountingLoader(FakeCrossEncoder([0.1]))
        rr = LocalReranker("r", device="cpu", loader=loader)
        rr.rerank("q", ["a"], top_n=1)
        rr.rerank("q", ["b"], top_n=1)
        self.assertEqual(loader.loads, [("r", "cpu")])

    def test_non_callable_loader_rejected(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            LocalReranker("r", loader=123)  # type: ignore[arg-type]
        self.assertIn("loader must be callable", str(ctx.exception))

    def test_predict_exception_wrapped_without_leaking_input(self) -> None:
        class FailingCrossEncoder:
            def predict(self, pairs: list[tuple[str, str]], **kwargs: Any) -> list[float]:
                raise RuntimeError(f"failed on {pairs[0]}")

        rr = LocalReranker("r", loader=CountingLoader(FailingCrossEncoder()))
        with self.assertRaises(EmbeddingError) as ctx:
            rr.rerank("secret query", ["secret doc"], top_n=1)
        self.assertIn("RuntimeError", str(ctx.exception))
        self.assertNotIn("secret", str(ctx.exception))
        self.assertIsNone(ctx.exception.__cause__)

    def test_predict_embedding_error_reraised_untouched(self) -> None:
        class FailingCrossEncoder:
            def predict(self, pairs: list[tuple[str, str]], **kwargs: Any) -> list[float]:
                raise EmbeddingShapeError("cross encoder shape failure")

        rr = LocalReranker("r", loader=CountingLoader(FailingCrossEncoder()))
        with self.assertRaises(EmbeddingShapeError) as ctx:
            rr.rerank("q", ["a"], top_n=1)
        self.assertEqual(str(ctx.exception), "cross encoder shape failure")


class MissingExtraTests(unittest.TestCase):
    def test_missing_library_raises_canned_error(self) -> None:
        with mock.patch(
            "adapters.local_embedding.importlib.import_module",
            side_effect=ModuleNotFoundError("sentence_transformers"),
        ):
            with self.assertRaises(EmbeddingError) as ctx:
                LocalEmbedder("m").embed(["hidden input text"])
            self.assertEqual(str(ctx.exception), "embed extra not installed")
            with self.assertRaises(EmbeddingError) as ctx2:
                LocalReranker("r").rerank("hidden query", ["hidden doc"], top_n=1)
            self.assertEqual(str(ctx2.exception), "embed extra not installed")


class BuilderDispatchTests(unittest.TestCase):
    def test_default_backend_builds_http(self) -> None:
        self.assertIsInstance(build_embedder(Settings(), "m"), HttpEmbedder)
        self.assertIsInstance(build_reranker(Settings(), "m"), HttpReranker)

    def test_local_backend_builds_local(self) -> None:
        settings = Settings(embed_backend="local")
        emb = build_embedder(settings, "m", batch_size=4)
        self.assertIsInstance(emb, LocalEmbedder)
        self.assertEqual(emb.model, "m")
        self.assertIsInstance(build_reranker(settings, "r"), LocalReranker)


_HAS_LIB = importlib.util.find_spec("sentence_transformers") is not None


@unittest.skipUnless(
    os.environ.get("DM_LIVE_EMBED") == "1" and _HAS_LIB,
    "live: set DM_LIVE_EMBED=1 with the embed extra installed",
)
class LiveLocalTests(unittest.TestCase):
    def test_embed_and_rerank_real_models(self) -> None:
        emb = LocalEmbedder(os.environ.get("DM_LIVE_EMBED_MODEL", "all-MiniLM-L6-v2"))
        vectors = emb.embed(["The cat sat on the mat.", "A dog ran in the park."])
        self.assertEqual(len(vectors), 2)
        self.assertEqual(len(vectors[0]), len(vectors[1]))
        rr = LocalReranker(
            os.environ.get("DM_LIVE_RERANK_MODEL", "cross-encoder/ms-marco-MiniLM-L-6-v2")
        )
        hits = rr.rerank("where did the cat sit", ["The cat sat on the mat.", "Rain fell."], 2)
        self.assertEqual(hits[0].index, 0)


if __name__ == "__main__":
    unittest.main()
