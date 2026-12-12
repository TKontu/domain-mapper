"""UNIT-698: capability-map rows named after a legal unit count only that unit's own pages.

A private declaration names, per entity id, the unit (legal name and accepted short forms) and,
optionally, own-site pages that someone has checked to describe it::

    {"7": {"names": ["Acme Widgets Oy"], "pages": ["https://acme.example/fi/"]}}

For a declared row a verified dossier item counts only when the stored text of the page it cites
names the unit, or that page is on the checked list. Group-level pages do not count, nor does an
item whose page text is not stored. Rows that are not declared are untouched. Register-based cells
(facts, accreditation) do not come from items and are not affected.

UNIT-699: the same page rule holds for the stored rubric assessments of these rows
(:func:`filter_assessments`, :func:`withhold_scores`), applied when pages are rendered; the stored
rows and the export file are not changed.

UNIT-701: ``mosaic`` marks the pages it renders under the rule with a digest of the declaration
(:func:`page_marker`), so that ``capability-map`` can tell when it is given other pages.

Pure helpers; the caller reads the page text. Production callers: ``landscape capability-map``,
``landscape mosaic`` and ``landscape compare``, each with ``--unit-rows``.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any, Final
from urllib.parse import urlsplit

from core.aggregate import NA, SILENT
from core.capability_map import Item, safe_url
from core.scope_pack import PRESENCE_NOT_STATED

_KEYS: Final = frozenset({"names", "pages"})

GROUP_EVIDENCE: Final = "unit_group_evidence"
NO_PAGE_TEXT: Final = "unit_no_page_text"
NO_EVIDENCE: Final = "unit_no_evidence"
PARTLY_GROUP_EVIDENCE: Final = "unit_partly_group_evidence"
UNIT_REASON_WORDS: Final[Mapping[str, str]] = {
    GROUP_EVIDENCE: "the stored evidence is about the group, not the unit",
    NO_PAGE_TEXT: "the page of the stored evidence has no stored text to show it is about the unit",
    NO_EVIDENCE: "no stored evidence shows that the status is about the unit",
    PARTLY_GROUP_EVIDENCE: "some stored evidence is about the group, not the unit;"
    " the status may rest on it",
}
"""Why a declared row's criterion shows no status, or a status with a reservation."""
_MARKER_NAME: Final = "landscape-unit-rows"
_RATIONALE_HIDDEN: Final = "not shown: it was written from pages not tied to the unit"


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

    def counts(self, url: str, page_text: Callable[[], str | None]) -> bool | None:
        """The page rule: ``url`` is checked, or its text names the unit; ``None`` without text."""
        if url_key(url) in self.pages:
            return True
        text = page_text()
        return self.named_in(text) if text else None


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


def declaration_digest(units: Mapping[int, UnitRow]) -> str:
    """Digest of what ``units`` declares, blind to the order, case and spacing the rule ignores."""
    doc = {
        str(eid): [sorted({_fold(n) for n in unit.names}), sorted(unit.pages)]
        for eid, unit in units.items()
    }
    raw = json.dumps(doc, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def page_marker(digest: str) -> str:
    """The ``<head>`` tag of a page rendered under the declaration with this digest."""
    return f'<meta name="{_MARKER_NAME}" content="{digest}">'


def marked_digest(page_html: str) -> str | None:
    """The digest of :func:`page_marker` in the head of ``page_html``; ``None`` without one."""
    head = page_html.partition("</head>")[0]
    found = re.search(rf'<meta name="{_MARKER_NAME}" content="([0-9a-f]{{64}})">', head)
    return found[1] if found else None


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
        key = (item.entity_id, item.url, item.sha256)
        if key not in verdicts:
            verdicts[key] = unit.counts(item.url, partial(page_text, item))
        verdict = verdicts[key]
        by_page[item.entity_id].setdefault(url_key(item.url), []).append(verdict)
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


def filter_assessments(
    rows: Iterable[Mapping[str, Any]],
    units: Mapping[int, UnitRow],
    page_text: Callable[[str, int | None], str | None],
    presence: Collection[str],
) -> tuple[list[Mapping[str, Any]], dict[int, dict[str, int]], dict[int, set[str]]]:
    """Export ``rows`` in which declared rows show only evidence that rests on the unit's pages.

    ``page_text`` takes an evidence URL and snapshot id and is asked once per pair, only for
    declared rows. Evidence of the ``registry`` tier always counts. A criterion left without
    evidence becomes not stated (``presence`` ids take the presence status) with a reason id; one
    left with part of it keeps its status under :data:`PARTLY_GROUP_EVIDENCE`. The rationale,
    confidence and search receipt go with the evidence they were written from. An
    already silent criterion without evidence loses its rationale and receipt too: both describe
    pages nobody tied to the unit. Register outcomes stay; of the facts only register values do.

    Also returns the counts per declared row and the criteria whose topic score may rest on
    removed evidence, for :func:`withhold_scores`. Input rows are not modified.
    """
    out: list[Mapping[str, Any]] = []
    verdicts: dict[tuple[int, str, int | None], bool | None] = {}
    keys = (
        "criteria", "criteria_excluded", "criteria_partly", "criteria_without_text",
        "evidence", "evidence_excluded", "evidence_without_text", "facts_excluded",
    )  # fmt: skip
    counts = {eid: dict.fromkeys(keys, 0) for eid in units}
    hit: dict[int, set[str]] = {eid: set() for eid in units}

    def verdict(eid: int, ev: Mapping[str, Any]) -> bool | None:
        if ev.get("source_tier") == "registry":
            return True
        key = (eid, str(ev.get("url") or ""), ev.get("snapshot_id"))
        if key not in verdicts:
            verdicts[key] = units[eid].counts(key[1], partial(page_text, key[1], key[2]))
        return verdicts[key]

    for row in rows:
        raw_id = str(row.get("entity_id"))
        eid = int(raw_id) if re.fullmatch(r"[0-9]+", raw_id) else -1
        if eid not in units:
            out.append(row)
            continue
        new, n, criterion = dict(row), counts[eid], str(row.get("criterion_id"))
        evidence = list(row.get("evidence") or [])
        found = [verdict(eid, ev) for ev in evidence]
        n["criteria"] += 1
        n["evidence"] += len(found)
        n["evidence_excluded"] += sum(1 for v in found if not v)
        n["evidence_without_text"] += sum(1 for v in found if v is None)
        silent = row.get("status") in (SILENT, PRESENCE_NOT_STATED, NA)
        if not any(found):
            new |= {"confidence": None, "rationale": _RATIONALE_HIDDEN, "receipt": None}
            if found or not silent:
                reason = NO_EVIDENCE
                if found:
                    no_text = all(v is None for v in found)
                    reason = NO_PAGE_TEXT if no_text else GROUP_EVIDENCE
                    n["criteria_without_text"] += no_text
                new |= {
                    "status": PRESENCE_NOT_STATED if criterion in presence else SILENT,
                    "basis": None, "evidence": [], "origin": None, "abstain_reason": reason,
                    "rationale": UNIT_REASON_WORDS[reason],
                }  # fmt: skip
                new.pop("publish", None)  # nothing is left to publish or withhold
                n["criteria_excluded"] += 1
                hit[eid].add(criterion)
        elif not all(found):
            new |= {
                "evidence": [ev for ev, v in zip(evidence, found, strict=True) if v],
                "confidence": None, "rationale": _RATIONALE_HIDDEN, "receipt": None,
                "unit_reason": PARTLY_GROUP_EVIDENCE,
            }  # fmt: skip
            origin = row.get("origin")
            if isinstance(origin, Mapping):
                kept = [ev for ev in origin.get("evidence") or [] if verdict(eid, ev)]
                new["origin"] = {**origin, "evidence": kept}
            n["criteria_partly"] += 1
            hit[eid].add(criterion)
        facts = row.get("facts")
        if isinstance(facts, Mapping):
            kept_facts = {
                k: f
                for k, f in facts.items()
                if isinstance(f, Mapping) and f.get("source_tier") == "registry"
            }
            # every export row of an entity repeats the same facts
            n["facts_excluded"] = max(n["facts_excluded"], len(facts) - len(kept_facts))
            new["facts"] = kept_facts
        out.append(new)
    return out, counts, hit


def withhold_scores(
    lines: Iterable[Mapping[str, Any]],
    hit: Mapping[int, Collection[str]],
    topic_of: Mapping[str, str],
) -> list[Mapping[str, Any]]:
    """Scores ``lines`` without the figures of topics that have a criterion in ``hit``.

    The figures were computed from the stored assessments, removed evidence included. They are
    withheld, not recomputed: such a topic keeps its id and gets ``unit_withheld``.
    """
    topics = {str(eid): {topic_of.get(c) for c in ids} for eid, ids in hit.items()}
    out: list[Mapping[str, Any]] = []
    for line in lines:
        gone = topics.get(str(line.get("entity_id")))
        if gone:
            line = {
                **line,
                "topics": [
                    {"topic_id": t.get("topic_id"), "unit_withheld": True}
                    if t.get("topic_id") in gone
                    else t
                    for t in line.get("topics") or []
                ],
            }
        out.append(line)
    return out
