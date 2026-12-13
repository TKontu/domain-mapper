"""Heading-aware Markdown chunking for the Parse & chunk stage (CH-01).

ARCHITECTURE.md §4 (Parse & chunk) asks for heading-aware chunks of roughly
300–600 tokens with overlap, each keeping its page, heading path and character
offsets; the ``chunk`` table in ARCHITECTURE.md records ``seq``, ``text``,
``page``, ``heading_path``, ``char_start`` and ``char_end``.
:func:`chunk_document` turns a :class:`~adapters.parser.ParsedDocument` into
such chunks without I/O. It is **unwired by design**: the first production
caller is the Phase 1 Parse & chunk row.

Semantics:

* A chunk never spans a page boundary. Each page's Markdown is chunked on its
  own, so the heading path restarts at every page.
* A chunk spans an ATX heading boundary (``#``..``######``) only when short
  sections are merged (EQ-02): a section with fewer than ``min_tokens`` words
  merges with the following section on the same page (the last section of a
  page merges with the preceding one instead) while the combined span stays at
  or under ``max_tokens`` words. The merged chunk is one contiguous source
  span, so the heading lines in it are part of its text; its
  ``heading_path`` is the longest common prefix of the merged sections' paths.
* ``heading_path`` names the headings enclosing the chunk, outermost first.
  The chunk's own leading heading line is not part of its text; the path
  carries it. Where no path would carry a heading, its line is text (TEXT-721): the first
  heading of a merged chunk, and a heading with no text and no subsection below it.
* A heading line of more than :data:`MAX_HEADING_WORDS` words is a paragraph in a heading
  style: ordinary text that never sets the path (TEXT-721).
* ``char_start``/``char_end`` index the Markdown the chunk was cut from:
  ``doc.markdown`` when ``doc.pages`` is empty, otherwise that page's
  ``markdown``. ``source[char_start:char_end] == text`` always holds.
* A token is approximated as one whitespace-split word (there is no tokenizer
  dependency); counts are therefore word counts, not model tokens.
* Sections longer than ``max_tokens`` are split at paragraph (blank-line)
  boundaries where possible, falling back to word boundaries for an oversized
  paragraph. Consecutive chunks of one section overlap by ``overlap_tokens``
  words. ``min_tokens`` is also the preferred stopping point for splitting.
* Headings inside fenced code blocks (``` or ~~~) are not headings.
  Whitespace-only spans produce no chunk; an empty document yields none.
* Page-local boilerplate paragraphs (consent banners, debug/template dumps;
  :mod:`core.page_boilerplate`) are dropped before chunking (EQ-02); no chunk
  spans dropped text. Pages without such paragraphs chunk as before.
* Structural junk and a link-dense preamble (:mod:`core.content_cleaner`, EQ-04) are
  dropped the same way, before chunks are cut: removed text splits its paragraph, and a
  word only partly inside a removed span keeps its outside characters (EQ-05).
  Pages where neither layer fires chunk as before.
* The first cookie notice of a page (:func:`core.site_notice.is_site_notice`) starts a new chunk
  and is never merged with the text before it, so that it is the same chunk on every page and
  the repeat strip (:mod:`core.boilerplate`) finds it (TEXT-721). No text is dropped for it.
* Invalid parameters raise :class:`ValueError` eagerly, before iteration.

Scale: a generator that holds one already-bounded document (the Parser's caps
apply) and emits chunks lazily, holding at most one unemitted span and one
lookahead section; no further bound is imposed here.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass

from adapters.parser import ParsedDocument
from core.content_cleaner import removed_spans
from core.page_boilerplate import is_page_boilerplate
from core.site_notice import is_site_notice

MAX_HEADING_WORDS = 20  # a longer heading line is ordinary text
_ATX_HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*))?$")
_CLOSING_HASHES = re.compile(r"[ \t]+#+[ \t]*$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_WORD = re.compile(r"\S+")
_BLANK_LINE = re.compile(r"\r?\n[ \t]*\r?\n")


@dataclass(frozen=True)
class Chunk:
    """One heading- and page-bounded slice of a document's Markdown."""

    seq: int
    text: str
    page: int | None
    heading_path: tuple[str, ...]
    char_start: int
    char_end: int


def chunk_document(
    doc: ParsedDocument,
    *,
    max_tokens: int = 600,
    min_tokens: int = 300,
    overlap_tokens: int = 60,
) -> Iterator[Chunk]:
    """Yield heading-aware :class:`Chunk` records for ``doc``.

    ``max_tokens`` is a hard ceiling per chunk, ``min_tokens`` the length
    below which a section merges with a neighbour and the preferred stopping
    point when a paragraph boundary allows it, and ``overlap_tokens``
    the word overlap between consecutive chunks of one long section. See the
    module docstring for the full semantics.
    """
    if max_tokens < 1:
        raise ValueError("max_tokens must be at least 1")
    if overlap_tokens < 0:
        raise ValueError("overlap_tokens must not be negative")
    if overlap_tokens >= max_tokens:
        raise ValueError("overlap_tokens must be smaller than max_tokens")
    if min_tokens > max_tokens:
        raise ValueError("min_tokens must not exceed max_tokens")
    return _iter_chunks(
        doc,
        max_tokens=max_tokens,
        min_tokens=min_tokens,
        overlap_tokens=overlap_tokens,
    )


def _iter_chunks(
    doc: ParsedDocument,
    *,
    max_tokens: int,
    min_tokens: int,
    overlap_tokens: int,
) -> Iterator[Chunk]:
    if doc.pages:
        sources: tuple[tuple[int | None, str], ...] = tuple(
            (page.number, page.markdown) for page in doc.pages
        )
    else:
        sources = ((None, doc.markdown),)

    seq = 0
    for page, source in sources:
        for heading_path, chunk_start, chunk_end in _page_spans(
            source,
            max_tokens=max_tokens,
            min_tokens=min_tokens,
            overlap_tokens=overlap_tokens,
        ):
            yield Chunk(
                seq=seq,
                text=source[chunk_start:chunk_end],
                page=page,
                heading_path=heading_path,
                char_start=chunk_start,
                char_end=chunk_end,
            )
            seq += 1


@dataclass(frozen=True)
class _Span:
    path: tuple[str, ...]
    start: int
    end: int
    words: int
    joinable: bool = True  # False when dropped boilerplate lies between this and the last span
    heading: int | None = None  # start of the span's own heading line when nothing lies between


def _page_spans(
    source: str,
    *,
    max_tokens: int,
    min_tokens: int,
    overlap_tokens: int,
) -> Iterator[tuple[tuple[str, ...], int, int]]:
    """Yield ``(heading_path, char_start, char_end)`` for one page, merging short sections.

    Holds at most one unemitted span (``held``) plus a one-section lookahead.
    """
    held: _Span | None = None
    sections = _word_sections(source)
    current = next(sections, None)
    while current is not None:
        following = next(sections, None)
        if held is not None:
            path = _common_prefix(held.path, current.path)
            start = held.start  # a path that no longer names the first heading: its line is text
            if held.heading is not None and path != held.path:
                start = held.heading
            merged_words = _count_words(source, start, current.end)
            fits = merged_words <= max_tokens and current.joinable
            if fits and (
                held.words < min_tokens or (current.words < min_tokens and following is None)
            ):
                heading = held.heading if start == held.start else None
                held = _Span(path, start, current.end, merged_words, heading=heading)
                current = following
                continue
            yield held.path, held.start, held.end
            held = None
        if current.words > max_tokens:
            for chunk_start, chunk_end in _split_section(
                source,
                current.start,
                current.end,
                max_tokens=max_tokens,
                min_tokens=min_tokens,
                overlap_tokens=overlap_tokens,
            ):
                yield current.path, chunk_start, chunk_end
        else:
            held = current
        current = following
    if held is not None:
        yield held.path, held.start, held.end


def _word_sections(source: str) -> Iterator[_Span]:
    """Yield each non-empty section trimmed to its first and last word.

    Paragraphs :func:`~core.page_boilerplate.is_page_boilerplate` flags are dropped (EQ-02):
    the section is yielded as the runs of kept paragraphs between them, and a span that
    follows dropped text is not joinable, so a merge never re-includes it. A page with no
    flagged paragraph yields exactly the spans it did before.
    """
    removed = removed_spans(source)
    removed_starts = [start for start, _ in removed]
    dropped = False  # boilerplate dropped since the last yielded span
    noticed = False  # a cookie notice has begun
    sections = _sections(source, removed, removed_starts)
    current = next(sections, None)
    while current is not None:
        following = next(sections, None)
        heading_path, heading_start, body_start, body_end = current
        carried = following is not None and following[0][: len(heading_path)] == heading_path
        current = following
        run: list[tuple[int, int]] = []
        joinable = True
        heading: int | None = None  # start of the heading line right above the run
        before_heading, dropped = dropped, False
        empty = True  # no text of this section is kept so far
        for para_start, para_end in _paragraphs(source, body_start, body_end):
            all_words = [match.span() for match in _WORD.finditer(source, para_start, para_end)]
            for words, cut_before in _split_removed(all_words, removed, removed_starts):
                if cut_before:
                    if run:
                        yield _Span(
                            heading_path, run[0][0], run[-1][1], len(run), joinable, heading
                        )
                        run, heading = [], None
                    dropped = True
                if not words:
                    continue
                if is_page_boilerplate(source[words[0][0] : words[-1][1]]):
                    if run:
                        yield _Span(
                            heading_path, run[0][0], run[-1][1], len(run), joinable, heading
                        )
                        run, heading = [], None
                    dropped = True
                    continue
                if not noticed and is_site_notice(source[words[0][0] : words[-1][1]]):
                    if run:
                        yield _Span(
                            heading_path, run[0][0], run[-1][1], len(run), joinable, heading
                        )
                        run, heading = [], None
                    noticed = dropped = True
                if not run:
                    if empty:  # what was dropped before the heading also parts this run
                        heading = None if dropped or not heading_path else heading_start
                        dropped = dropped or before_heading
                    joinable = not dropped
                    dropped = False
                run.extend(words)
                empty = False
        if run:
            yield _Span(heading_path, run[0][0], run[-1][1], len(run), joinable, heading)
        if empty and heading_path and not carried:
            line = [m.span() for m in _WORD.finditer(source, heading_start, body_start)]
            path = heading_path[:-1]
            yield _Span(path, line[0][0], line[-1][1], len(line), not before_heading)
        elif empty:
            dropped = dropped or before_heading


def _split_removed(
    words: list[tuple[int, int]],
    removed: list[tuple[int, int]],
    removed_starts: list[int],
) -> Iterator[tuple[list[tuple[int, int]], bool]]:
    """Yield runs of ``words`` outside ``removed`` spans, flagging runs that follow a drop.

    ``removed`` is sorted and non-overlapping. A word partly inside a removed range keeps
    its characters outside it as word pieces with exact offsets (EQ-05); the paragraph is
    split at the removed range. With no removed span overlapping the paragraph this
    yields ``(words, False)`` once (or nothing for an empty paragraph), so clean text is
    untouched.
    """
    run: list[tuple[int, int]] = []
    cut = False
    for start, end in words:
        index = bisect_right(removed_starts, end - 1) - 1
        if index < 0 or removed[index][1] <= start:
            run.append((start, end))
            continue
        first = index
        while first > 0 and removed[first - 1][1] > start:
            first -= 1
        position = start
        for drop_start, drop_end in removed[first : index + 1]:
            if drop_start > position:
                run.append((position, drop_start))
            if run:
                yield run, cut
                run = []
            cut = True
            position = max(position, drop_end)
        if position < end:
            run.append((position, end))
    if run or cut:
        yield run, cut  # an empty run only signals junk at the paragraph's end


def _paragraphs(source: str, start: int, end: int) -> Iterator[tuple[int, int]]:
    """Yield ``(start, end)`` of each blank-line separated block in ``source[start:end]``."""
    position = start
    for match in _BLANK_LINE.finditer(source, start, end):
        yield position, match.start()
        position = match.end()
    yield position, end


def _count_words(source: str, start: int, end: int) -> int:
    return sum(1 for _ in _WORD.finditer(source, start, end))


def _common_prefix(left: tuple[str, ...], right: tuple[str, ...]) -> tuple[str, ...]:
    size = 0
    for a, b in zip(left, right, strict=False):
        if a != b:
            break
        size += 1
    return left[:size]


def _sections(
    source: str,
    removed: list[tuple[int, int]],
    removed_starts: list[int],
) -> Iterator[tuple[tuple[str, ...], int, int, int]]:
    """Yield ``(heading_path, heading_start, body_start, body_end)`` per ATX section.

    A heading line starting inside a ``removed`` span is ordinary (removed) text, so it
    never sets or changes the heading path (EQ-04).
    """
    stack: list[tuple[int, str]] = []
    fence: tuple[str, int] | None = None
    section_path: tuple[str, ...] = ()
    heading_start = section_start = 0
    offset = 0

    for line in source.splitlines(keepends=True):
        content = line.rstrip("\r\n")
        fence_match = _FENCE.match(content)
        if fence is not None:
            if fence_match is not None:
                marker = fence_match.group(1)
                rest = fence_match.group(2)
                if marker[0] == fence[0] and len(marker) >= fence[1] and rest.strip() == "":
                    fence = None
            offset += len(line)
            continue
        if fence_match is not None:
            marker = fence_match.group(1)
            fence = (marker[0], len(marker))
            offset += len(line)
            continue

        heading = _ATX_HEADING.match(content)
        if heading is not None and len(content.split()) > MAX_HEADING_WORDS:
            heading = None  # a paragraph set in a heading style: text, not a name for what follows
        if heading is not None and removed:  # bisect: is the line inside a removed span?
            index = bisect_right(removed_starts, offset) - 1
            if index >= 0 and removed[index][1] > offset:
                heading = None
        if heading is not None:
            yield section_path, heading_start, section_start, offset
            level = len(heading.group(1))
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, _heading_title(heading.group(2))))
            heading_start, section_start = offset, offset + len(line)
            section_path = tuple(title for _, title in stack)
        offset += len(line)

    yield section_path, heading_start, section_start, len(source)


def _heading_title(raw: str | None) -> str:
    if raw is None:
        return ""
    return _CLOSING_HASHES.sub("", raw).strip()


def _split_section(
    source: str,
    start: int,
    end: int,
    *,
    max_tokens: int,
    min_tokens: int,
    overlap_tokens: int,
) -> Iterator[tuple[int, int]]:
    """Yield ``(char_start, char_end)`` windows over one section's words."""
    words = [(match.start(), match.end()) for match in _WORD.finditer(source, start, end)]
    if not words:
        return

    paragraph_breaks: set[int] = set()
    for index in range(1, len(words)):
        gap = source[words[index - 1][1] : words[index][0]]
        if _BLANK_LINE.search(gap):
            paragraph_breaks.add(index)

    total = len(words)
    index = 0
    while index < total:
        limit = min(total, index + max_tokens)
        if limit == total:
            stop = total
        else:
            stop = limit
            for candidate in range(limit, index, -1):
                if candidate in paragraph_breaks and candidate - index >= min_tokens:
                    stop = candidate
                    break
        yield words[index][0], words[stop - 1][1]
        if stop == total:
            return
        index = max(index + 1, stop - overlap_tokens)
