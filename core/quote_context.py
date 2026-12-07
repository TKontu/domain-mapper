"""Bounded context before a stored quote (RD-02f, D-017 cause b).

A literal quote can lose the scope that sets its status when that scope sits in the heading or
the sentence just before it. :func:`quote_context` returns the chunk's nearest heading plus up to
one preceding sentence, capped at :data:`MAX_CONTEXT_CHARS`. It is stored additively next to the
quote (``evidence.context``) and shown to the support-check judge; grounding still uses only the
literal quote.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

MAX_CONTEXT_CHARS: Final = 300
MAX_HEADING_CHARS: Final = 120
SEPARATOR: Final = " | "
_BOUNDARY = re.compile(r"(?<=[.!?])\s+|\n+")


def _preceding_sentence(prefix: str) -> str:
    parts = [p.strip() for p in _BOUNDARY.split(prefix) if p.strip()]
    return parts[-1] if parts else ""


def quote_context(
    chunk_text: str, span: tuple[int, int] | None, heading_path: Sequence[str]
) -> str | None:
    """Nearest heading plus one preceding sentence before ``span``; None when both are empty."""
    if span is None:
        return None
    heading = (heading_path[-1].strip() if heading_path else "")[:MAX_HEADING_CHARS]
    sentence = _preceding_sentence(chunk_text[: span[0]])
    room = MAX_CONTEXT_CHARS - len(heading) - (len(SEPARATOR) if heading and sentence else 0)
    if len(sentence) > room:
        sentence = sentence[len(sentence) - room :].lstrip()
    ctx = SEPARATOR.join(p for p in (heading, sentence) if p)
    return ctx or None
