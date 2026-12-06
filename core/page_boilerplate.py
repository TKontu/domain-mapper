"""Page-local boilerplate filter for chunking (EQ-02, ARCHITECTURE.md §4 Parse & chunk).

The cross-page strip (:mod:`core.boilerplate`) only removes text repeated across an entity's
pages, so a cookie-consent banner or a CMS debug dump that appears on one page survives it.
:func:`is_page_boilerplate` classifies one paragraph (blank-line separated block) of Markdown
with a generic, pack-independent heuristic; :func:`core.chunking.chunk_document` drops the
paragraphs it flags before chunks are cut.

Heuristic (pure, O(len(text))):

* **Consent banner**: the paragraph mentions cookies or consent, is short (at most
  :data:`MAX_BANNER_WORDS` words) and contains at least :data:`MIN_CONSENT_ACTIONS` distinct
  consent-control phrases ("accept all", "reject", "manage preferences", ...). A prose sentence
  that merely mentions cookies has no such controls and is kept.
* **Debug / template dump**: at least half of the paragraph's non-blank lines are debug lines:
  a line made almost only of unrendered template placeholders (``{{ x }}``, ``{% x %}``,
  ``${x}``), a PHP ``print_r``/``var_dump`` fragment (``Array (``, ``[key] =>``,
  ``object(``), or a stack-trace line (``Traceback``, ``File "...", line N``,
  ``at fn (file:line:col)``, ``Fatal error:``/``Warning:`` with ``on line N``).

Residuals: no measurement on a real crawl yet; false negatives for banners phrased without the
listed controls or in other languages, false positives for short help text listing those
controls next to the word "cookie", or for docs whose paragraphs are mostly template syntax.

Production caller: ``_word_sections`` in :mod:`core.chunking`.

:func:`is_code_text` (SC-06) flags a paragraph that is script, style or data text rather than
prose: it holds at least :data:`MIN_CODE_MARKS` code marks (``{``, ``}``, ``;``), at least one
brace, and code marks make up at least :data:`MIN_CODE_SHARE` of its non-blank characters.
Prose almost never uses braces. Production caller: ``_without_boilerplate`` in
:mod:`core.screen_store` (the screen sampler); chunking does not use it. Residual: a long code
paragraph with sparse marks, or minified code without braces, is kept.
"""

from __future__ import annotations

import re
from typing import Final

MAX_BANNER_WORDS: Final = 120
MIN_CONSENT_ACTIONS: Final = 2

_CONSENT_TOPIC = re.compile(r"\bcookies?\b|\bconsent\b", re.IGNORECASE)
_CONSENT_ACTIONS: Final = (
    re.compile(r"\baccept(?: all)?(?: cookies)?\b", re.IGNORECASE),
    re.compile(r"\b(?:reject|decline|deny)(?: all)?\b", re.IGNORECASE),
    re.compile(r"\b(?:manage|customi[sz]e|cookie) (?:preferences|settings|options)\b", re.I),
    re.compile(r"\ballow (?:all|cookies|selection)\b", re.IGNORECASE),
    re.compile(r"\b(?:necessary|essential|functional|analytics|marketing) cookies\b", re.I),
    re.compile(r"\b(?:privacy|cookie) (?:policy|notice|statement)\b", re.IGNORECASE),
)
MIN_CODE_MARKS: Final = 4
MIN_CODE_SHARE: Final = 0.04

_WORD = re.compile(r"\S+")
_PLACEHOLDER = re.compile(r"\{\{.*?\}\}|\{%.*?%\}|\$\{[^}]*\}")
_DEBUG_LINE = re.compile(
    r"^\s*(?:"
    r"Array\s*\(|object\(\w|\[[^\]\n]+\]\s*=>|\)\s*$"
    r"|Traceback \(most recent call last\)"
    r'|File "[^"]+", line \d+'
    r"|at [\w.$<>]+ \([^()]*:\d+(?::\d+)?\)"
    r"|(?:Fatal error|Warning|Notice|Parse error|Deprecated):.* on line \d+"
    r"|Stack trace:|#\d+ \S+\(\d+\):"
    r")"
    r"|\[[^\]\n]+\]\s*=>",
)


def is_page_boilerplate(text: str) -> bool:
    """Return whether one Markdown paragraph is page-local consent or debug boilerplate."""
    return _is_consent_banner(text) or _is_debug_dump(text)


def _is_consent_banner(text: str) -> bool:
    if _CONSENT_TOPIC.search(text) is None:
        return False
    if sum(1 for _ in _WORD.finditer(text)) > MAX_BANNER_WORDS:
        return False
    actions = sum(1 for pattern in _CONSENT_ACTIONS if pattern.search(text))
    return actions >= MIN_CONSENT_ACTIONS


def _is_debug_dump(text: str) -> bool:
    lines = [line for line in text.splitlines() if line.strip()]
    if not lines:
        return False
    debug = sum(1 for line in lines if _is_debug_line(line))
    return debug * 2 >= len(lines)


def _is_debug_line(line: str) -> bool:
    if _DEBUG_LINE.search(line):
        return True
    if _PLACEHOLDER.search(line) is None:
        return False
    rest = _PLACEHOLDER.sub(" ", line)
    return sum(1 for _ in _WORD.finditer(rest)) <= 2


def is_code_text(text: str) -> bool:
    """Return whether one paragraph is script, style or data text rather than prose (SC-06)."""
    if "{" not in text and "}" not in text:
        return False
    marks = sum(text.count(mark) for mark in "{};")
    visible = sum(1 for char in text if not char.isspace())
    return marks >= MIN_CODE_MARKS and marks >= MIN_CODE_SHARE * visible
