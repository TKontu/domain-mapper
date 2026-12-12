"""UNIT-698: capability-map rows named after a legal unit count only that unit's own pages.

A private declaration names, per entity id, the unit (legal name and accepted short forms) and,
optionally, own-site pages that someone has checked to describe it::

    {"7": {"names": ["Acme Testing Oy"], "pages": ["https://acme.example/fi/"]}}

For a declared row a verified dossier item counts only when the stored text of the page it cites
names the unit, or that page is on the checked list. Group-level pages do not count, nor does an
item whose page text is not stored. Rows that are not declared are untouched. Register-based cells
(facts, accreditation) do not come from items and are not affected.

Pure helpers; the caller reads the page text. Production caller: ``landscape capability-map
--unit-rows``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Final
from urllib.parse import urlsplit

from core.capability_map import Item, safe_url

_KEYS: Final = frozenset({"names", "pages"})


class UnitRowsError(ValueError):
    """The declaration of unit rows is not usable."""


@dataclass(frozen=True)
class UnitRow:
    """One declared row: the unit's names and the :func:`url_key` of its checked pages."""

    names: tuple[str, ...]
    pages: frozenset[str]

    def named_in(self, text: str) -> bool:
        """True when ``text`` has one of the names as whole words; case and spaces folded."""
        folded = _fold(text)
        return any(re.search(rf"(?<!\w){re.escape(_fold(n))}(?!\w)", folded) for n in self.names)


def _fold(text: str) -> str:
    return " ".join(text.split()).casefold()


def url_key(url: str) -> str:
    """``url`` for comparison: scheme and host lowercased, no fragment, no trailing slash."""
    parts = urlsplit(url.strip())
    query = f"?{parts.query}" if parts.query else ""
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path.rstrip('/')}{query}"


def _no_repeats(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise UnitRowsError("a key is given twice in one object")
    return out


def _strings(raw: object) -> list[str] | None:
    """The stripped strings of a JSON list; ``None`` when it is anything else or has a blank."""
    if not isinstance(raw, list) or not all(isinstance(x, str) and x.strip() for x in raw):
        return None
    return [" ".join(x.split()) for x in raw]


def load_unit_rows(raw: str, known: Collection[int]) -> dict[int, UnitRow]:
    """Entity id -> :class:`UnitRow`; raise :class:`UnitRowsError` on any unusable entry.

    ``known`` holds the entity ids of the map; a declared id outside it is an error.
    """
    try:
        doc = json.loads(raw, object_pairs_hook=_no_repeats)
    except json.JSONDecodeError as exc:
        raise UnitRowsError(f"not JSON: {exc}") from None
    if not isinstance(doc, dict):
        raise UnitRowsError("expected an object keyed by entity id")
    if not doc:
        raise UnitRowsError("no unit row declared")
    out: dict[int, UnitRow] = {}
    for key, entry in doc.items():
        if not re.fullmatch(r"[0-9]+", key):
            raise UnitRowsError(f"{key!r} is not an entity id")
        eid = int(key)
        if eid in out:
            raise UnitRowsError(f"entity {eid} is declared twice")
        if eid not in known:
            raise UnitRowsError(f"entity {eid} is not in the map")
        if not isinstance(entry, dict):
            raise UnitRowsError(f"entity {eid}: expected an object with a name")
        if set(entry) - _KEYS:
            raise UnitRowsError(f"entity {eid}: unknown key {sorted(set(entry) - _KEYS)}")
        names = _strings(entry.get("names"))
        if not names:
            raise UnitRowsError(f"entity {eid}: needs at least one name in a list 'names'")
        pages = _strings(entry.get("pages", []))
        if pages is None or not all(safe_url(p) for p in pages):
            raise UnitRowsError(f"entity {eid}: 'pages' must be a list of http(s) URLs")
        out[eid] = UnitRow(tuple(names), frozenset(map(url_key, pages)))
    return out


def filter_items(
    items: Sequence[Item],
    units: Mapping[int, UnitRow],
    page_text: Callable[[Item], str | None],
) -> tuple[list[Item], dict[int, dict[str, int]]]:
    """``items`` without those of declared rows that do not rest on a page of the unit.

    ``page_text`` returns the stored text of the page version an item cites, or ``None``; it is
    asked once per page version, only for declared rows, and one text is held at a time. Also
    returns the counts per declared row; a page is excluded when none of its items is kept.
    """
    kept: list[Item] = []
    verdicts: dict[tuple[int, str, str], bool | None] = {}  # None: no stored text
    by_page: dict[int, dict[str, list[bool | None]]] = {eid: {} for eid in units}
    for item in items:
        unit = units.get(item.entity_id)
        if unit is None:
            kept.append(item)
            continue
        page = url_key(item.url)
        verdict: bool | None = True
        if page not in unit.pages:
            key = (item.entity_id, item.url, item.sha256)
            if key not in verdicts:
                text = page_text(item)
                verdicts[key] = unit.named_in(text) if text else None
            verdict = verdicts[key]
        by_page[item.entity_id].setdefault(page, []).append(verdict)
        if verdict:
            kept.append(item)
    return kept, {eid: _counts(list(pages.values())) for eid, pages in by_page.items()}


def _counts(pages: Sequence[Sequence[bool | None]]) -> dict[str, int]:
    verdicts = [v for page in pages for v in page]
    return {
        "items": len(verdicts),
        "items_kept": sum(1 for v in verdicts if v),
        "items_excluded": sum(1 for v in verdicts if not v),
        "items_without_page_text": sum(1 for v in verdicts if v is None),
        "pages": len(pages),
        "pages_excluded": sum(1 for page in pages if not any(page)),
        "pages_without_text": sum(1 for page in pages if all(v is None for v in page)),
    }
