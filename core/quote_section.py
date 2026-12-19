"""Find the section of a page that a verbatim quote stands in (COREQ-783, QUOTEPAGE-784).

A model sometimes copies a sentence word for word but cites the section next to it. The extractors
that take quotes with a chunk id all ground them with :func:`find_quote`: in the cited chunk first,
as before, and only when it is not there in the other chunks of the same page (snapshot).

Rules of that second search:

- Verbatim tiers of :mod:`core.grounding` only (1 ``exact``, 2 ``normalised``), as for the cited
  chunk.
- Only the chunks in ``texts``. The caller gives those the model was shown: it can only have copied
  a sentence it was shown, so a match elsewhere is chance.
- The nearest chunk by ``seq`` wins, then the lower ``seq``.
- Whole words only, and at least :data:`MIN_MOVE_CHARS` letters and digits: a very short word, or a
  part of a longer one, stands in almost any section. A quote in a script without spaces between
  words is therefore moved only when no letter stands directly before or after it.

Production callers: ``core.assess``, ``core.understand`` and ``core.attribute_extract``.
"""

from __future__ import annotations

import unicodedata
from bisect import bisect_left, bisect_right
from collections.abc import Mapping
from typing import Final, NamedTuple

from core.grounding import (
    VERBATIM_TIER_METHODS,
    ContentMaps,
    ground_and_locate_precomputed,
    precompute_content_maps,
)

MIN_MOVE_CHARS: Final = 4

Places = Mapping[int, tuple[int, int]]
"""``chunk id -> (snapshot_id, seq)``: which page a chunk is a section of, and where."""


class Found(NamedTuple):
    """Where a quote stands: the chunk, the method (``exact``/``normalised``) and the offsets."""

    chunk_id: int
    method: str
    span: tuple[int, int]


def find_quote(
    quote: str,
    cited: int,
    texts: Mapping[int, str],
    places: Places,
    maps: dict[int, ContentMaps],
) -> Found | None:
    """Where ``quote`` stands: chunk ``cited`` of ``texts``, else another section of its page.

    ``maps`` is the caller's cache of content maps for one answer; a chunk's map is built when the
    chunk is first searched. A ``cited`` chunk without a place has no other sections."""
    found = _ground(quote, texts[cited], _maps(cited, texts, maps))
    if found is not None:
        return Found(cited, *found)
    if cited not in places or sum(c.isalnum() for c in quote) < MIN_MOVE_CHARS:
        return None
    page, at = places[cited]
    near = sorted(
        (abs(places[cid][1] - at), places[cid][1], cid)
        for cid in texts
        if cid != cited and cid in places and places[cid][0] == page
    )
    for _, _, cid in near:
        found = _ground_words(quote, texts[cid], _maps(cid, texts, maps))
        if found is not None:
            return Found(cid, *found)
    return None


def _maps(cid: int, texts: Mapping[int, str], maps: dict[int, ContentMaps]) -> ContentMaps:
    if cid not in maps:
        maps[cid] = precompute_content_maps(texts[cid])
    return maps[cid]


def _ground(quote: str, text: str, maps: ContentMaps) -> tuple[str, tuple[int, int]] | None:
    """``(method, span)`` of the first match of ``quote`` at a verbatim tier, else ``None``."""
    g = ground_and_locate_precomputed(quote, text, maps)
    method = VERBATIM_TIER_METHODS.get(g.match_tier)
    if method is None or g.source_offset is None or g.source_end is None:
        return None
    return method, (g.source_offset, g.source_end)


def _ground_words(quote: str, text: str, maps: ContentMaps) -> tuple[str, tuple[int, int]] | None:
    """A verbatim match of ``quote`` in ``text`` that does not begin or end inside a word.

    The offsets of ``maps`` are those of the whole ``text``, also when it holds only a part. The
    text itself is read by the tiers that are not verbatim only, so those get an empty one."""
    while (found := _ground(quote, " ", maps)) is not None:
        start, end = found[1]
        if not _in_word(text, start) and not _in_word(text, end):
            return found
        # Tier 1 was tried first on all of ``maps``, so a tier 2 match can stand before this one.
        before = bisect_left(maps.norm_map, end - 1)
        earlier = _ground_words(quote, text, _part(maps, 0, before))
        if earlier is not None:
            return earlier
        maps = _part(maps, bisect_right(maps.norm_map, start), len(maps.norm_map))
    return None


def _part(maps: ContentMaps, start: int, end: int) -> ContentMaps:
    return ContentMaps(maps.norm_content[start:end], maps.norm_map[start:end])


def _in_word(text: str, at: int) -> bool:
    """Whether offset ``at`` stands between two characters of one word."""
    return 0 < at < len(text) and _is_word(text[at - 1]) and _is_word(text[at])


def _is_word(char: str) -> bool:
    return unicodedata.category(char)[0] in "LMN"  # letters, marks on them, digits
