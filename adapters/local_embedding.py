"""In-process CPU embedder and reranker (EQ-03 rank 3, ruling D-008).

:class:`LocalEmbedder` and :class:`LocalReranker` implement the
:class:`~adapters.embedding.Embedder` / :class:`~adapters.embedding.Reranker`
protocols with models run in this process. The model library is the optional
``embed`` extra (``uv sync --extra embed``); it is imported lazily inside the
default loaders, so the default install, the offline gate and CI never need it.
A missing extra raises ``EmbeddingError("embed extra not installed")``.

Each instance loads its model once, on first use, through an injectable
``loader(model, device)`` (the test seam). Errors never contain input text.
:meth:`LocalEmbedder.embed` encodes ``batch_size`` texts per call to bound
peak memory per batch, as :class:`~adapters.embedding.HttpEmbedder` does; the
caller still holds every output vector.

Production callers: ``app/cli.py`` ``_make_embedder`` / ``_make_reranker`` via
:func:`adapters.embedding.build_embedder` / ``build_reranker`` when
``DM_EMBED_BACKEND=local``.
"""

from __future__ import annotations

import importlib
import math
from collections.abc import Callable, Sequence
from typing import Any

from adapters.embedding import (
    DEFAULT_BATCH_SIZE,
    EmbeddingError,
    EmbeddingShapeError,
    RerankHit,
    _float_vector,
    _require_positive_int,
    _require_text,
    _require_texts,
)

Loader = Callable[[str, str], Any]

_MISSING_EXTRA = "embed extra not installed"


def _library() -> Any:
    try:
        return importlib.import_module("sentence_transformers")
    except ImportError:
        raise EmbeddingError(_MISSING_EXTRA) from None


def load_sentence_transformer(model: str, device: str) -> Any:
    """Default embedder loader: a ``SentenceTransformer`` on ``device``."""
    return _library().SentenceTransformer(model, device=device)


def load_cross_encoder(model: str, device: str) -> Any:
    """Default reranker loader: a ``CrossEncoder`` on ``device``."""
    return _library().CrossEncoder(model, device=device)


def _as_list(value: Any) -> Any:
    tolist = getattr(value, "tolist", None)
    return tolist() if callable(tolist) else value


def _normalised(vector: list[float]) -> list[float]:
    norm = math.hypot(*vector)
    if norm == 0.0 or not math.isfinite(norm):
        raise EmbeddingShapeError("model returned a zero or non-finite embedding")
    return [x / norm for x in vector]


class _LazyModel:
    model: str

    def __init__(self, model: str, device: str, loader: Loader) -> None:
        self.model = _require_text(model, "model")
        self._device = _require_text(device, "device")
        if not callable(loader):
            raise ValueError("loader must be callable")
        self._loader = loader
        self._loaded: Any = None

    def _get(self) -> Any:
        if self._loaded is None:
            try:
                self._loaded = self._loader(self.model, self._device)
            except EmbeddingError:
                raise
            except Exception as exc:
                raise EmbeddingError(f"local model load failed: {type(exc).__name__}") from None
        return self._loaded


class LocalEmbedder(_LazyModel):
    """In-process sentence embedder returning L2-normalised vectors."""

    def __init__(
        self,
        model: str,
        *,
        device: str = "cpu",
        batch_size: int = DEFAULT_BATCH_SIZE,
        loader: Loader | None = None,
    ) -> None:
        super().__init__(model, device, load_sentence_transformer if loader is None else loader)
        self._batch_size = _require_positive_int(batch_size, "batch_size")

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        items = _require_texts(texts, "texts")
        if not items:
            return []
        encoder = self._get()
        vectors: list[list[float]] = []
        width: int | None = None
        for start in range(0, len(items), self._batch_size):
            batch = items[start : start + self._batch_size]
            try:
                rows = _as_list(
                    encoder.encode(batch, batch_size=len(batch), normalize_embeddings=True)
                )
            except EmbeddingError:
                raise
            except Exception as exc:
                raise EmbeddingError(f"local embed failed: {type(exc).__name__}") from None
            if not isinstance(rows, list) or len(rows) != len(batch):
                count = len(rows) if isinstance(rows, list) else 0
                raise EmbeddingShapeError(
                    f"model returned {count} embeddings for {len(batch)} inputs"
                )
            for row in rows:
                vector = _normalised(_float_vector(_as_list(row)))
                if width is None:
                    width = len(vector)
                elif len(vector) != width:
                    raise EmbeddingShapeError("model embeddings have inconsistent dimensions")
                vectors.append(vector)
        return vectors


class LocalReranker(_LazyModel):
    """In-process cross-encoder reranker returning the top-n hits."""

    def __init__(
        self,
        model: str,
        *,
        device: str = "cpu",
        loader: Loader | None = None,
    ) -> None:
        super().__init__(model, device, load_cross_encoder if loader is None else loader)

    def rerank(self, query: str, documents: Sequence[str], top_n: int) -> list[RerankHit]:
        query_text = _require_text(query, "query")
        items = _require_texts(documents, "documents")
        limit = _require_positive_int(top_n, "top_n")
        if not items:
            return []
        reranker = self._get()
        try:
            scores = _as_list(reranker.predict([(query_text, doc) for doc in items]))
        except EmbeddingError:
            raise
        except Exception as exc:
            raise EmbeddingError(f"local rerank failed: {type(exc).__name__}") from None
        if not isinstance(scores, list) or len(scores) != len(items):
            raise EmbeddingShapeError("model returned a score count unlike the documents")
        hits: list[RerankHit] = []
        for index, score in enumerate(scores):
            if (
                isinstance(score, bool)
                or not isinstance(score, (int, float))
                or not math.isfinite(score)
            ):
                raise EmbeddingShapeError("model returned a malformed score")
            hits.append(RerankHit(index=index, score=float(score)))
        hits.sort(key=lambda hit: hit.score, reverse=True)
        return hits[:limit]
