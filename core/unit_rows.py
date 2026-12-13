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

UNIT-702: a name counts only outside text that repeats across the entity's stored pages
(:func:`repeated_blocks`), so a news teaser or footer on many pages does not make each of them a
page of the unit. A contact block that repeats is dropped too; such a page counts only when it is
on the checked list. Inflected names are declared, not guessed: ``"forms": ["Acme Widgetsin"]``
lists accepted names whose last word carries an ending (:func:`_is_form`). The rule's version is
part of the digest.

EXPORT-706: of the facts of a declared row only register values count, in all three commands and
for exported and stored facts alike (:func:`filter_facts`). The rule of :mod:`core.document_owner`
for assessments shares :func:`without_status`, :func:`with_reservation` and :func:`withhold_scores`.

ASSESS-724: ``landscape export --publish-gate`` applies the page rule to the answers the gate would
publish (:func:`publish_reasons`), so that judges who accept a group page cannot publish it.

Pure helpers; the caller reads the page text. Production callers: ``landscape capability-map``,
``landscape mosaic``, ``landscape compare`` and ``landscape export``, each with ``--unit-rows``.
"""

from __future__ import annotations

import hashlib
import json
import os.path
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from typing import Any, Final
from urllib.parse import urlsplit

from core.aggregate import NA, SILENT
from core.capability_map import Item, safe_url
from core.scope_pack import PRESENCE_NOT_STATED

_KEYS: Final = frozenset({"names", "forms", "pages"})

_RULE: Final = "UNIT-702"
"""Version of the page rule, part of :func:`declaration_digest`: change it with the rule."""
REPEAT_PAGES: Final = 3
"""A line on this many stored pages of the entity is repeated text. Two is not enough: an article
and the listing that shows its first sentence share a line, and so do two addresses of one page."""
_FORM_STEM: Final = 4  # letters the last word of a name needs before it can have forms
_FORM_DROPPED: Final = 2  # letters at its end that a form may replace
_FORM_ADDED: Final = 4  # letters of the longest ending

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
PUBLISH_REASONS: Final = (GROUP_EVIDENCE, NO_PAGE_TEXT, NO_EVIDENCE)
"""Those that withhold an answer from publication (``landscape export --unit-rows``)."""
WITHHELD_WORDS: Final[Mapping[str, str]] = {
    "unit_withheld": "evidence not tied to the unit",
    "document_withheld": "a document that does not name the provider",
}
"""Marks of a topic whose figures are withheld (:func:`withhold_scores`): what they rested on."""
_MARKER_NAME: Final = "landscape-unit-rows"
_RATIONALE_HIDDEN: Final = "not shown: it was written from pages not tied to the unit"


class UnitRowsError(ValueError):
    """The declaration of unit rows is not usable."""


@dataclass(frozen=True)
class UnitRow:
    """One declared row: the unit's names and the :func:`url_key` of its checked pages.

    ``forms`` are declared inflected names. ``repeated`` comes from the store, not from the
    declaration: the :func:`repeated_blocks` of the entity's stored pages.
    """

    names: tuple[str, ...]
    pages: frozenset[str]
    forms: tuple[str, ...] = ()
    repeated: frozenset[bytes] = frozenset()

    def named_in(self, text: str) -> bool:
        """True when ``text`` has a name or form as whole words; case and spaces folded."""
        return names_in((*self.names, *self.forms), text)

    def counts(self, url: str, page_text: Callable[[], str | None]) -> bool | None:
        """The page rule: ``url`` is checked, or its text names the unit outside repeated blocks.

        ``None`` when the page is not checked and has no text.
        """
        if url_key(url) in self.pages:
            return True
        text = page_text()
        if not text:
            return None
        lines = text.splitlines()
        # a removed line leaves a mark, so that its neighbours do not join into a name
        return self.named_in(
            "\n".join("\0" if _block(line) in self.repeated else line for line in lines)
        )


def _fold(text: str) -> str:
    return " ".join(text.split()).casefold()


def names_in(names: Iterable[str], text: str) -> bool:
    """True when ``text`` has one of ``names`` as whole words; case and spaces folded."""
    folded = _fold(text)
    return any(re.search(rf"(?<!\w){re.escape(_fold(n))}(?!\w)", folded) for n in names)


def _block(line: str) -> bytes:
    return hashlib.blake2b(_fold(line).encode("utf-8"), digest_size=16).digest()


def repeated_blocks(pages: Iterable[Iterable[str]]) -> frozenset[bytes]:
    """Digests of the lines that stand on at least :data:`REPEAT_PAGES` of one entity's pages.

    ``pages`` yields, per page, the texts of its stored versions; a line counts once per page. One
    text is held at a time, besides a 16-byte digest per distinct line of the entity.
    """
    seen: Counter[bytes] = Counter()
    for versions in pages:
        seen.update({_block(x) for text in versions for x in text.splitlines() if x.strip()})
    return frozenset(block for block, n in seen.items() if n >= REPEAT_PAGES)


def url_key(url: str) -> str:
    """``url`` for comparison: scheme and host lowercased, no fragment, no trailing slash."""
    parts = urlsplit(url.strip())
    query = f"?{parts.query}" if parts.query else ""
    return f"{parts.scheme.lower()}://{parts.netloc.lower()}{parts.path.rstrip('/')}{query}"


def _strings(raw: object) -> list[str] | None:
    """The stripped strings of a JSON list; ``None`` when it is anything else or has a blank."""
    if not isinstance(raw, list) or not all(isinstance(x, str) and x.strip() for x in raw):
        return None
    return [" ".join(x.split()) for x in raw]


def _is_form(form: str, name: str) -> bool:
    """True when ``form`` is ``name`` with another ending on its last word, in letters only.

    The last word must be long enough to carry one: a legal form or abbreviation takes its ending
    after a colon, which :meth:`UnitRow.named_in` already reads as a word of its own.
    """
    *form_head, form_last = _fold(form).split()
    *name_head, name_last = _fold(name).split()
    if form_head != name_head or not (form_last.isalpha() and name_last.isalpha()):
        return False
    kept = len(os.path.commonprefix([form_last, name_last]))
    return (
        len(name_last) >= _FORM_STEM
        and len(name_last) - kept <= _FORM_DROPPED
        and 1 <= len(form_last) - kept <= _FORM_ADDED
    )


def declared_entries(
    raw: str,
    known: Collection[int],
    keys: Collection[str],
    error: type[ValueError],
    *,
    empty: str,
    shape: str,
) -> dict[int, dict[str, Any]]:
    """Entity id -> object of a private JSON declaration; raise ``error`` on any unusable entry.

    ``known`` holds the entity ids of the map and ``keys`` the keys an entry may have; ``empty`` is
    the message for a declaration without entries, ``shape`` says what an entry must be. Shared
    with :mod:`core.document_owner`.
    """

    def no_repeats(pairs: list[tuple[str, object]]) -> dict[str, object]:
        out = dict(pairs)
        if len(out) != len(pairs):
            raise error("a key is given twice in one object")
        return out

    try:
        doc = json.loads(raw, object_pairs_hook=no_repeats)
    except json.JSONDecodeError as exc:
        raise error(f"not JSON: {exc}") from None
    if not isinstance(doc, dict):
        raise error("expected an object keyed by entity id")
    if not doc:
        raise error(empty)
    out: dict[int, dict[str, Any]] = {}
    for key, entry in doc.items():
        if not re.fullmatch(r"[0-9]+", key):
            raise error(f"{key!r} is not an entity id")
        eid = int(key)
        if eid in out:
            raise error(f"entity {eid} is declared twice")
        if eid not in known:
            raise error(f"entity {eid} is not in the map")
        if not isinstance(entry, dict):
            raise error(f"entity {eid}: expected {shape}")
        if set(entry) - set(keys):
            raise error(f"entity {eid}: unknown key {sorted(set(entry) - set(keys))}")
        out[eid] = entry
    return out


def load_unit_rows(raw: str, known: Collection[int]) -> dict[int, UnitRow]:
    """Entity id -> :class:`UnitRow`; raise :class:`UnitRowsError` on any unusable entry.

    ``known`` holds the entity ids of the map; a declared id outside it is an error.
    """
    out: dict[int, UnitRow] = {}
    entries = declared_entries(
        raw,
        known,
        _KEYS,
        UnitRowsError,
        empty="no unit row declared",
        shape="an object with a name",
    )
    for eid, entry in entries.items():
        names = _strings(entry.get("names"))
        if not names:
            raise UnitRowsError(f"entity {eid}: needs at least one name in a list 'names'")
        forms = _strings(entry.get("forms", []))
        if forms is None:
            raise UnitRowsError(f"entity {eid}: 'forms' must be a list of names")
        for form in forms:
            if not any(_is_form(form, name) for name in names):
                raise UnitRowsError(
                    f"entity {eid}: form {form!r} is not a declared name with another ending"
                )
        pages = _strings(entry.get("pages", []))
        if pages is None or not all(safe_url(p) for p in pages):
            raise UnitRowsError(f"entity {eid}: 'pages' must be a list of http(s) URLs")
        out[eid] = UnitRow(tuple(names), frozenset(map(url_key, pages)), tuple(forms))
    return out


def declaration_digest(units: Mapping[int, UnitRow]) -> str:
    """Digest of the rule and what ``units`` declares, blind to order, case and spacing.

    It does not cover the stored pages, as it never covered their text.
    """
    rows = {
        str(eid): [
            sorted({_fold(n) for n in unit.names}),
            sorted({_fold(n) for n in unit.forms}),
            sorted(unit.pages),
        ]
        for eid, unit in units.items()
    }
    doc = {"rule": _RULE, "rows": rows}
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


def row_entity(row: Mapping[str, Any]) -> int:
    """The entity id of an export or scores line; -1 when it has none."""
    raw = str(row.get("entity_id"))
    return int(raw) if re.fullmatch(r"[0-9]+", raw) else -1


def without_status(
    row: Mapping[str, Any], presence: Collection[str], reason: str, words: str
) -> dict[str, Any]:
    """Export ``row`` as not stated for ``reason``, without what was written from its evidence."""
    gone = ("publish", "unit_reason")  # nothing is left to publish, withhold or doubt
    return {
        **{k: v for k, v in row.items() if k not in gone},
        "status": PRESENCE_NOT_STATED if str(row.get("criterion_id")) in presence else SILENT,
        "basis": None, "evidence": [], "origin": None, "abstain_reason": reason,
        "confidence": None, "rationale": words, "receipt": None,
    }  # fmt: skip


def with_reservation(
    row: Mapping[str, Any], keeps: Callable[[Mapping[str, Any]], object], reason: str, words: str
) -> dict[str, Any]:
    """Export ``row`` with only the evidence that ``keeps`` accepts, its status under ``reason``."""
    new = {
        **row,
        "evidence": [ev for ev in row.get("evidence") or [] if keeps(ev)],
        "confidence": None, "rationale": words, "receipt": None, "unit_reason": reason,
    }  # fmt: skip
    origin = row.get("origin")
    if isinstance(origin, Mapping):
        kept = [ev for ev in origin.get("evidence") or [] if keeps(ev)]
        new["origin"] = {**origin, "evidence": kept}
    return new


def _register_facts(facts: Mapping[str, Any]) -> dict[str, Any]:
    return {
        k: f
        for k, f in facts.items()
        if isinstance(f, Mapping) and f.get("source_tier") == "registry"
    }


def filter_facts(
    rows: Iterable[Mapping[str, Any]], units: Collection[int]
) -> tuple[list[Mapping[str, Any]], dict[int, int]]:
    """``rows`` in which declared rows have only register facts, and the facts left out per row.

    Nothing else of a row changes; input rows are not modified.
    """
    out: list[Mapping[str, Any]] = []
    left_out: dict[int, int] = {}
    for row in rows:
        eid, facts = row_entity(row), row.get("facts")
        if eid in units and isinstance(facts, Mapping):
            kept = _register_facts(facts)
            # every export row of an entity repeats the same facts
            left_out[eid] = max(left_out.get(eid, 0), len(facts) - len(kept))
            row = {**row, "facts": kept}
        out.append(row)
    return out, {eid: n for eid, n in sorted(left_out.items()) if n}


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
        eid = row_entity(row)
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
                new = without_status(row, presence, reason, UNIT_REASON_WORDS[reason])
                n["criteria_excluded"] += 1
                hit[eid].add(criterion)
        elif not all(found):
            new = with_reservation(
                row, partial(verdict, eid), PARTLY_GROUP_EVIDENCE, _RATIONALE_HIDDEN
            )
            n["criteria_partly"] += 1
            hit[eid].add(criterion)
        facts = row.get("facts")
        if isinstance(facts, Mapping):
            kept_facts = _register_facts(facts)
            # every export row of an entity repeats the same facts
            n["facts_excluded"] = max(n["facts_excluded"], len(facts) - len(kept_facts))
            new["facts"] = kept_facts
        out.append(new)
    return out, counts, hit


def publish_reasons(
    rows: Iterable[Mapping[str, Any]],
    units: Mapping[int, UnitRow],
    page_text: Callable[[str, int | None], str | None],
) -> dict[int, str | None]:
    """Assessment id -> reason id of each of ``rows``; ``None``: it rests on the unit's pages only.

    One of :data:`PUBLISH_REASONS` when none of the row's evidence counts,
    :data:`PARTLY_GROUP_EVIDENCE` when part of it does, as :func:`filter_assessments` decides.
    ``rows`` have an ``id``, a status that states something and the evidence that status rests on.
    """
    found, _, _ = filter_assessments(rows, units, page_text, ())
    return {int(r["id"]): r.get("unit_reason") or r.get("abstain_reason") for r in found}


def withhold_scores(
    lines: Iterable[Mapping[str, Any]],
    hit: Mapping[int, Collection[str]],
    topic_of: Mapping[str, str],
    mark: str = "unit_withheld",
) -> list[Mapping[str, Any]]:
    """Scores ``lines`` without the figures of topics that have a criterion in ``hit``.

    The figures were computed from the stored assessments, removed evidence included. They are
    withheld, not recomputed: such a topic keeps its id, gets ``mark`` (one of
    :data:`WITHHELD_WORDS`) and keeps the mark of another rule.
    """
    topics = {str(eid): {topic_of.get(c) for c in ids} for eid, ids in hit.items()}
    out: list[Mapping[str, Any]] = []
    for line in lines:
        gone = topics.get(str(line.get("entity_id")))
        if gone:
            line = {
                **line,
                "topics": [
                    {
                        "topic_id": t.get("topic_id"),
                        **{k: True for k in WITHHELD_WORDS if k == mark or t.get(k)},
                    }
                    if t.get("topic_id") in gone
                    else t
                    for t in line.get("topics") or []
                ],
            }
        out.append(line)
    return out
