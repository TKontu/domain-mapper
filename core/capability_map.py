"""CAPMAP-582: buyer capability map built from verified dossier items and stored facts.

Pure helpers, no I/O beyond what callers pass in:

* item ids and loading of accepted dossier items (``items.jsonl`` of ``dossier-extract``);
* the service/sector taxonomy prompt and its mechanical validation (unknown item ids are
  rejected, labels deduplicated, a service item belongs to at most one service unless each of its
  labels was judged, TAX-702); a few service references to items of another kind are dropped and
  counted first (TAX-693);
* the capability-map grid: column groups services / sectors / company facts / accreditation.
  Services and sectors (LM r583) are kept when at least ``MIN_PROVIDERS`` (2) providers offer
  them and are sorted by provider count, descending, ties by label; facts and accreditation keep
  the >= 30% rule (Op r545 knowable-only, extended). Graded rubric criteria are not on the grid;
* service families (CAPMAP-583): a second taxonomy call groups every service and sector label
  into one family, validated mechanically (unknown refs rejected, a label in at most one family,
  family labels deduplicated, unassigned labels go to "Other"); the grid groups service and
  sector columns under collapsible family headers;
* accreditation cells: listed (register + scope), "checked, not listed" only with a high/medium
  identifier (LM r546), else blank;
* a per-provider profile paragraph assembled deterministically from that entity's accepted items,
  every sentence linking to its item's quote and URL;
* grid fill as three counts (value or listed; checked, not listed; blank), overall and per column
  group, with the earlier % (non-blank cells / total), which is also read back from an older mosaic
  page.

Production callers: ``landscape capability-taxonomy`` and ``landscape capability-map``.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final
from urllib.parse import urlsplit

VIEWPORT: Final = '<meta name="viewport" content="width=device-width,initial-scale=1">'
"""The ``<head>`` line by which a phone shows a page at a readable size; once per page."""
NARROW_TABLE_CSS: Final = "@media (max-width:760px){table{display:block;overflow-x:auto}}"
"""Goes with :data:`VIEWPORT`: on a phone a wide table scrolls by itself, not the whole page."""
TAXONOMY_PURPOSE: Final = "capability_taxonomy"
PROMPT_VERSION: Final = "v1"  # PV-01: bump on any prompt-template change
MIN_SHARE: Final = 0.30
MAX_QUOTES: Final = 5  # STYLE-597: quotes per drill-down cell
MIN_PROVIDERS: Final = 2  # LM r583: services/sectors shown when >= 2 providers offer them
# TAX-693: largest share of service references that may name an item of another kind and be
# dropped (observed: 3 of 972); above it the whole answer is refused.
MAX_WRONG_KIND_SHARE: Final = 0.02
# TAX-697: largest share of the distinct assigned service items that may be under several service
# labels and lose them all (observed: 1 of 1,928 and 2 of 1,944); above it the answer is refused.
MAX_AMBIGUOUS_SHARE: Final = 0.02
# TAX-695: output limit of the taxonomy call. Observed need: about 30,000 output tokens for 375
# items, 38,000 and 57,000 for 1,563 (two calls). A truncated answer is paid for and lost.
TAXONOMY_BASE_TOKENS: Final = 20_000
TAXONOMY_TOKENS_PER_ITEM: Final = 40
COUNT_GROUPS: Final = ("services", "sectors")
OTHER_FAMILY: Final = "Other"
FAMILIES_PURPOSE: Final = "capability_families"
FAMILIES_PROMPT_VERSION: Final = "v1"  # PV-01
SCOPE_GROUP: Final = "scope"  # SCOPE-707: capabilities in the register's scope documents
GROUPS: Final = ("services", "sectors", "facts", "accreditation", SCOPE_GROUP)
GROUP_LABELS: Final = {
    "services": "Services",
    "sectors": "Sectors served",
    "facts": "Company facts",
    "accreditation": "Accreditation",
    SCOPE_GROUP: "Accredited capabilities",
}
# GRID-708: columns of the "facts" group read from own sites; they use the 2-provider rule
TURNAROUND_KEY: Final = "facts:site_turnaround"
PRICE_KEY: Final = "facts:site_price"
NOT_DISCLOSED: Final = "not_disclosed"  # cell state (GRID-716): searched, nothing found; a blank
UNCLEAR: Final = "unclear"  # cell state (COLUMNS-732): mentioned in source, but unclear
# OPFACT-721: cell states of core.operator_statements, and the detail key of what the operator said
OPERATOR: Final = "operator"  # the value rests only on the operator's statement
NOT_OFFERED: Final = "not_offered"  # the operator says that the provider does not offer it
OPERATOR_DETAIL: Final = "operator"
# PARTLY-781: a withheld cell whose quotes prove some conditions of its rule; a blank in every count
SOME_PROVEN: Final = "some_proven"
CONDITIONS_DETAIL: Final = "conditions"  # what the answers per condition show (core.topic_map)
# COLUMNS-732: evidence from a parent group's pages
PARENT_GROUP_DETAIL: Final = "parent_group"
PARENT_GROUP_NOTE: Final = "Evidence from a parent group's pages"
SITE_COLUMN_KEYS: Final = frozenset({TURNAROUND_KEY, PRICE_KEY})
CHECKABLE_CONFIDENCE: Final = frozenset({"high", "medium"})
PROFILE_MARKER: Final = "<!-- capability-profile -->"
PROFILE_MAX_BUSINESS: Final = 2
PROFILE_MAX_SERVICES: Final = 4
# Mosaic cell states that show no value (blank for fill %).
BLANK_STATES: Final = frozenset({"", "not_stated", "na", "unknown", "unchecked"})


class TaxonomyError(ValueError):
    """The taxonomy response fails mechanical validation."""


@dataclass(frozen=True)
class Item:
    """One accepted, grounded dossier item."""

    id: str
    entity_id: int
    kind: str
    text: str
    quote: str
    url: str
    retrieved_utc: str
    model: str = ""
    judge_model: str = ""
    verdict: str = ""
    judge_reason: str = ""
    grounding_method: str = ""
    sha256: str = ""  # digest of the page version the item was read from


def item_id(row: Mapping[str, object]) -> str:
    """Stable id of a dossier row: entity plus a digest of kind, text and URL."""
    raw = "|".join(str(row.get(k, "")) for k in ("kind", "text", "url"))
    return f"e{int(str(row['entity_id']))}-{hashlib.sha1(raw.encode()).hexdigest()[:8]}"


def is_verified(row: Mapping[str, object]) -> bool:
    """Accepted by the judge and grounded in its quote."""
    return bool(row.get("accepted")) and bool(row.get("grounded"))


def load_items(lines: Iterable[str]) -> list[Item]:
    """Verified items of ``items.jsonl`` lines; duplicates (same id) kept once."""
    out: dict[str, Item] = {}
    for line in lines:
        if not line.strip():
            continue
        row = json.loads(line)
        if not is_verified(row):
            continue
        iid = item_id(row)
        out.setdefault(
            iid,
            Item(
                id=iid,
                entity_id=int(row["entity_id"]),
                kind=str(row.get("kind", "")),
                text=str(row.get("text", "")).strip(),
                quote=str(row.get("quote", "")),
                url=str(row.get("url", "")),
                retrieved_utc=str(row.get("retrieved_utc", "")),
                model=str(row.get("model") or ""),
                judge_model=str(row.get("judge_model") or ""),
                verdict=str(row.get("verdict") or ""),
                judge_reason=str(row.get("judge_reason") or ""),
                grounding_method=str(row.get("grounding_method") or ""),
                sha256=str(row.get("sha256") or ""),
            ),
        )
    return list(out.values())


# --- taxonomy ---------------------------------------------------------------------------------

TAXONOMY_SCHEMA: Final[Mapping[str, object]] = {
    "type": "object",
    "properties": {
        "services": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string"},
                    "item_ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["label", "item_ids"],
            },
        },
        "sectors": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string"},
                    "item_ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["label", "item_ids"],
            },
        },
    },
    "required": ["services", "sectors"],
}


def _prompt_field(s: str) -> str:
    """One prompt field: whitespace runs (incl. newlines) -> one space, '|' -> '/'."""
    return " ".join(str(s).replace("|", "/").split())


def taxonomy_prompt(items: Sequence[Item]) -> str:
    """One prompt asking for 10-20 service labels and the sectors/industries served."""
    lines = [
        f"{ref} | {_prompt_field(i.kind)} | {_prompt_field(i.text)}"
        for ref, i in zip(item_refs(items), items, strict=True)
    ]
    return (
        "You build a buyer-facing service taxonomy for a market of providers.\n"
        "Below are verified statements, one per line: id | kind | text.\n"
        "1. services: propose 10 to 20 short, distinct service labels a buyer would filter"
        " on (e.g. 'Failure analysis', 'Calibration'). Assign each id of kind 'service' to"
        " exactly one label or to none. Do not invent ids.\n"
        "2. sectors: list the industries or sectors served that the statements name"
        " explicitly (e.g. 'Energy', 'Automotive'), with the ids that name them; an id may"
        " support several sectors. Omit sectors no statement names.\n"
        'Return JSON {"services":[{"label":..,"item_ids":[..]}],'
        '"sectors":[{"label":..,"item_ids":[..]}]}.\n\n' + "\n".join(lines)
    )


def item_refs(items: Sequence[Item]) -> list[str]:
    """Short prompt refs (``n1``, ``n2``...) in item order; models copy them more reliably."""
    return [f"n{k}" for k in range(1, len(items) + 1)]


def resolve_refs(parsed: object, items: Sequence[Item]) -> object:
    """``parsed`` with prompt refs replaced by item ids; unknown refs stay (and are rejected)."""
    if not isinstance(parsed, Mapping):
        return parsed
    to_id = dict(zip(item_refs(items), (i.id for i in items), strict=True))
    out: dict[str, object] = dict(parsed)
    for group in ("services", "sectors"):
        entries = parsed.get(group)
        if not isinstance(entries, list):
            continue
        out[group] = [
            {**e, "item_ids": [to_id.get(str(r), str(r)) for r in e["item_ids"]]}
            if isinstance(e, Mapping) and isinstance(e.get("item_ids"), list)
            else e
            for e in entries
        ]
    return out


def taxonomy_max_tokens(items: int) -> int:
    """Default output limit of the taxonomy call for ``items`` verified items (TAX-695)."""
    return TAXONOMY_BASE_TOKENS + TAXONOMY_TOKENS_PER_ITEM * items


def items_digest(items: Sequence[Item]) -> str:
    """SHA-256 of the ordered item ids: prompt refs mean the same items only if it matches."""
    return hashlib.sha256("\n".join(i.id for i in items).encode()).hexdigest()


def drop_wrong_kind_services(parsed: object, items: Sequence[Item]) -> tuple[object, int]:
    """``parsed`` (refs resolved) without service references to known non-service items.

    Returns the cleaned answer and the dropped count; raises :class:`TaxonomyError` when more than
    :data:`MAX_WRONG_KIND_SHARE` of all service references are of the wrong kind. Every other
    defect is left for :func:`validate_taxonomy`, which stays strict.
    """
    if not isinstance(parsed, Mapping) or not isinstance(parsed.get("services"), list):
        return parsed, 0
    wrong = {i.id for i in items if i.kind != "service"}
    total = dropped = 0
    services: list[object] = []
    for entry in parsed["services"]:
        if isinstance(entry, Mapping) and isinstance(entry.get("item_ids"), list):
            kept = [i for i in entry["item_ids"] if str(i) not in wrong]
            total += len(entry["item_ids"])
            dropped += len(entry["item_ids"]) - len(kept)
            entry = {**entry, "item_ids": kept}
        services.append(entry)
    if dropped and dropped / total > MAX_WRONG_KIND_SHARE:
        raise TaxonomyError(
            f"services: {dropped} of {total} references name an item of another kind"
            f" (limit {MAX_WRONG_KIND_SHARE:.0%})"
        )
    return {**parsed, "services": services}, dropped


def _fold(label: str) -> str:
    return re.sub(r"\s+", " ", label).strip().casefold()


def drop_ambiguous_services(parsed: object, items: Sequence[Item]) -> tuple[object, int]:
    """``parsed`` (refs resolved) without the service items that are under several service labels.

    Such an item is removed from all of them, since no label can be picked for it; its sectors
    stay. Returns the cleaned answer and the number of items removed; raises
    :class:`TaxonomyError` when they are more than :data:`MAX_AMBIGUOUS_SHARE` of the distinct
    assigned service items. Every other defect is left for :func:`validate_taxonomy`.
    """
    if not isinstance(parsed, Mapping) or not isinstance(parsed.get("services"), list):
        return parsed, 0
    known = {i.id for i in items if i.kind == "service"}
    labels: dict[str, set[str]] = {}  # item id -> folded labels
    for entry in parsed["services"]:
        if isinstance(entry, Mapping) and isinstance(entry.get("item_ids"), list):
            label = _fold(str(entry.get("label", "")))
            for iid in map(str, entry["item_ids"]):
                if iid in known:
                    labels.setdefault(iid, set()).add(label)
    ambiguous = {iid for iid, under in labels.items() if len(under) > 1}
    if not ambiguous:
        return parsed, 0
    if len(ambiguous) / len(labels) > MAX_AMBIGUOUS_SHARE:
        raise TaxonomyError(
            f"services: {len(ambiguous)} of {len(labels)} assigned items are under more than one"
            f" label (limit {MAX_AMBIGUOUS_SHARE:.0%})"
        )
    services = [
        {**entry, "item_ids": [i for i in entry["item_ids"] if str(i) not in ambiguous]}
        if isinstance(entry, Mapping) and isinstance(entry.get("item_ids"), list)
        else entry
        for entry in parsed["services"]
    ]
    return {**parsed, "services": services}, len(ambiguous)


def _groups(raw: object, known: set[str], *, exclusive: bool, name: str) -> dict[str, list[str]]:
    if not isinstance(raw, list):
        raise TaxonomyError(f"{name}: not a list")
    labels: dict[str, str] = {}
    out: dict[str, list[str]] = {}
    seen: set[str] = set()
    for entry in raw:
        if not isinstance(entry, Mapping):
            raise TaxonomyError(f"{name}: entry is not an object")
        label = re.sub(r"\s+", " ", str(entry.get("label", ""))).strip()
        ids = entry.get("item_ids")
        if not label or not isinstance(ids, list):
            raise TaxonomyError(f"{name}: entry needs a label and item_ids")
        unknown = sorted({str(i) for i in ids} - known)
        if unknown:
            raise TaxonomyError(f"{name}: unknown item ids {unknown[:5]}")
        key = labels.setdefault(_fold(label), label)
        bucket = out.setdefault(key, [])
        for iid in map(str, ids):
            if iid in bucket:
                continue
            if exclusive and iid in seen:
                raise TaxonomyError(f"{name}: item {iid} assigned to more than one label")
            seen.add(iid)
            bucket.append(iid)
    return {k: v for k, v in out.items() if v}


def validate_taxonomy(
    parsed: object, items: Sequence[Item], *, several_services: bool = False
) -> dict[str, dict[str, list[str]]]:
    """``{"services": {label: [ids]}, "sectors": {...}}``; raise :class:`TaxonomyError`.

    ``several_services`` allows a service item under more than one service label.
    """
    if not isinstance(parsed, Mapping):
        raise TaxonomyError("response is not an object")
    known = {i.id for i in items}
    services_known = {i.id for i in items if i.kind == "service"}
    return {
        "services": _groups(
            parsed.get("services"), services_known, exclusive=not several_services, name="services"
        )
        if services_known or parsed.get("services")
        else {},
        "sectors": _groups(parsed.get("sectors", []), known, exclusive=False, name="sectors"),
    }


def _ids_removed(doc: Mapping[str, object]) -> bool:
    """Whether the counts of a ``capability-taxonomy`` file show that item ids were taken out of it
    later. A judged file has no count that can be compared: False."""
    if doc.get("judge"):
        return False
    services, considered = doc.get("services"), doc.get("considered")
    if isinstance(services, Mapping):
        assigned = doc.get("service_items_assigned")
        if isinstance(assigned, int) and assigned > len({i for x in services.values() for i in x}):
            return True
    if "extend_prompt_version" in doc or not isinstance(considered, list):
        return False  # an extended file can lack items whose call failed
    items = doc.get("items")
    return isinstance(items, int) and items > len(considered)


def labels_without_item(
    doc: Mapping[str, object], sent: Mapping[str, Iterable[str]], items: Iterable[Item]
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """The (group, label) pairs of ``sent`` without any of ``items``: the lost ones, and the ones
    that the taxonomy ``doc`` lists without ids (SITE-711).

    Lost: ``doc`` names ids and none is among ``items``, or it names none and its counts show that
    ids were removed. A label without ids is normal otherwise: ``capability-judge`` keeps a label
    when it rejects every pair of it.
    """
    known, removed = {i.id for i in items}, _ids_removed(doc)
    lost: list[tuple[str, str]] = []
    empty: list[tuple[str, str]] = []
    for group, labels in sent.items():
        named = doc.get(group)
        for label in labels:
            ids = named.get(label) if isinstance(named, Mapping) else None
            if not ids:
                (lost if removed else empty).append((group, label))
            elif known.isdisjoint(ids):
                lost.append((group, label))
    return lost, empty


# --- grid -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Cell:
    """One non-blank grid cell: short text, hover detail and an optional receipt link."""

    text: str
    title: str = ""
    href: str = ""
    state: str = "value"
    # STYLE-597: what the value rests on (quotes, source, rule/model, judge, run id) for the
    # evidence drill-down; never compared or hashed.
    detail: Mapping[str, object] = field(default_factory=dict, compare=False, hash=False)


@dataclass
class Column:
    group: str
    key: str
    label: str
    cells: dict[int, Cell] = field(default_factory=dict)
    family: str = ""


@dataclass(frozen=True)
class Provider:
    entity_id: int
    name: str
    page: str = ""
    domain: str = ""  # M1-LAYOUT-731: the provider's own web address, to tell its pages apart


def keep_column(column: Column, providers: Sequence[Provider], share: float = MIN_SHARE) -> bool:
    """True when at least ``share`` of the providers have a value in ``column``."""
    if not providers:
        return False
    filled = sum(1 for p in providers if p.entity_id in column.cells)
    return filled / len(providers) >= share


def service_columns(
    taxonomy: Mapping[str, Mapping[str, Sequence[str]]], items: Sequence[Item], group: str
) -> list[Column]:
    """One column per taxonomy label; a cell cites the provider's first supporting item.

    Its title and drill-down also say how many statements it rests on (MAP-702).
    """
    by_id = {i.id: i for i in items}
    cols: list[Column] = []
    for label, ids in taxonomy.get(group, {}).items():
        col = Column(group, f"{group}:{label}", label)
        support: dict[int, list[Item]] = {}
        for iid in ids:
            item = by_id.get(iid)
            if item is not None:
                support.setdefault(item.entity_id, []).append(item)
        for eid, found in support.items():
            item = found[0]
            text = "offers" if group == "services" else "serves"
            detail = _item_detail(found)
            title = f"{detail['statements']} · {item.text} — “{item.quote}”"
            col.cells[eid] = Cell(text, title, item.url, detail=detail)
        cols.append(col)
    return cols


def distinct_statements(found: Sequence[Item]) -> list[Item]:
    """MAP-702: one item per different quote, in input order; their number is the cell's count.

    The quote is what the source says, so it alone decides, with case and whitespace folded:

    * the same quote counts once, from the same or another address, also when two items word
      their own text differently; the first item is kept;
    * a quote contained in another one as whole words (a heading repeated in a sentence) adds
      nothing to it and is not counted; the longer quote takes the place of the shorter one, so
      the first listed quote always contains the quote of the cell's first item.
    """
    by_quote: dict[str, Item] = {}
    for item in found:
        by_quote.setdefault(_fold(item.quote), item)
    quotes = list(by_quote)
    place = {q: n for n, q in enumerate(quotes)}
    inner: set[str] = set()
    for q in quotes:
        whole = re.compile(rf"(?<!\w){re.escape(q)}(?!\w)")
        for other in quotes:
            if other != q and (not q or whole.search(other)):
                inner.add(q)
                place[other] = min(place[other], quotes.index(q))
    kept = [q for q in quotes if q not in inner]
    return [by_quote[q] for q in sorted(kept, key=place.__getitem__)]


def _item_detail(found: Sequence[Item]) -> dict[str, object]:
    """Drill-down of a service/sector cell: its statements' quotes, model and judge.

    ``statements`` is the full count in words, ``shown`` the same or, when the list is cut at
    :data:`MAX_QUOTES`, "showing 5 of 8 statements". No other cell has these keys.
    """
    first = found[0]
    distinct = distinct_statements(found)
    count = f"{len(distinct)} statement{'' if len(distinct) == 1 else 's'}"
    cut = len(distinct) > MAX_QUOTES
    return {
        "statement": first.text,
        "statements": count,
        "shown": f"showing {MAX_QUOTES} of {count}" if cut else count,
        "quotes": [
            {"quote": i.quote, "url": i.url, "date": i.retrieved_utc} for i in distinct[:MAX_QUOTES]
        ],
        "rule": "dossier item accepted by the judge and grounded verbatim"
        + (f" ({first.grounding_method})" if first.grounding_method else ""),
        "model": first.model,
        "judge_model": first.judge_model,
        "verdict": first.verdict,
        "judge_reason": first.judge_reason,
        "item": first.id,
    }


def _fact_value(fact: object, row: Mapping[str, object] | None = None) -> Cell | None:
    """A fact cell: ``inferred`` for an inferred basis, its evidence quotes in the drill-down."""
    if not isinstance(fact, Mapping):
        return None
    value = fact.get("value")
    if value in (None, "", []):
        return None
    text = ", ".join(map(str, value)) if isinstance(value, list) else str(value)
    raw = fact.get("evidence") or []
    evidence = [e for e in raw if isinstance(e, Mapping)] if isinstance(raw, list) else []
    href = str(evidence[0].get("url") or evidence[0].get("source_url") or "") if evidence else ""
    basis = str(fact.get("basis") or "stated")
    detail: dict[str, object] = {
        "basis": basis,
        "rule": "stored attribute fact",
        "quotes": [
            {
                "quote": e.get("quote", ""),
                "url": e.get("url") or e.get("source_url") or "",
                "date": e.get("fetched_at") or e.get("snapshot_date") or "",
                "tier": e.get("source_tier") or "",
            }
            for e in evidence[:MAX_QUOTES]
        ],
        "why": "stated without a stored quote" if not evidence else "",
    }
    receipt = fact.get("receipt")
    if isinstance(receipt, Mapping) and receipt:
        detail.update(_receipt_origin(receipt))
        source = str(receipt.get("register_source") or "")
        if not href and source.startswith("http"):
            href = source
    elif row is not None:
        detail.update(_row_origin(row))
    state = "inferred" if basis == "inferred" else "value"
    title = f"basis: {basis}"
    if detail.get("sha256"):
        title += f" · register sha256: {detail['sha256']}"
    return Cell(text, title, href, state, detail)


def _receipt_origin(receipt: Mapping[str, object]) -> dict[str, object]:
    """Run, stage and register source of a fact's own receipt (D-017), not its export row."""
    return {
        k: v
        for k, v in {
            "run_id": receipt.get("run_id"),
            "stage": receipt.get("stage"),
            "source": receipt.get("register_source"),
            "fetched": receipt.get("register_fetched_utc") or receipt.get("recorded_utc"),
            "sha256": receipt.get("register_sha256"),
        }.items()
        if v
    }


def _row_origin(row: Mapping[str, object]) -> dict[str, object]:
    """Run, model and version of the export row a cell came from."""
    return {
        k: v
        for k, v in {
            "run_id": row.get("run_id"),
            "model": row.get("extractor_model"),
            "version": f"rubric {row['rubric_version']}" if row.get("rubric_version") else "",
        }.items()
        if v
    }


def fact_columns(
    export_rows: Sequence[Mapping[str, object]],
    identifiers: Mapping[int, Mapping[str, str]],
) -> list[Column]:
    """Country (from a high/medium identifier with its source) and stored attribute facts."""
    country = Column("facts", "facts:country", "Country")
    for eid, ident in identifiers.items():
        if ident.get("confidence") in CHECKABLE_CONFIDENCE and ident.get("country"):
            source = ident.get("source", "")
            country.cells[eid] = Cell(
                ident["country"],
                f"identifier ({ident.get('confidence')}): {source}",
                source if source.startswith("http") else "",
                detail={
                    "rule": f"company identifier, confidence {ident.get('confidence')}",
                    "why": f"identifier source: {source}",
                },
            )
    cols: dict[str, Column] = {}
    for row in export_rows:  # every stored fact key of the pack becomes a candidate column
        eid = int(str(row["entity_id"]))
        facts = row.get("facts")
        if not isinstance(facts, Mapping):
            continue
        for key in sorted(map(str, facts)):
            col = cols.setdefault(key, Column("facts", f"facts:{key}", key.replace("_", " ")))
            got = _fact_value(facts.get(key), row)
            if got and eid not in col.cells:
                col.cells[eid] = got
    return [country, *cols.values()]


def register_absent_cell(detail: Mapping[str, object]) -> Cell:
    """The cell of a provider that a complete register, checked on ``check_date``, has not."""
    why = "checked against the complete register; the provider is not listed"
    title = f"register checked {detail.get('check_date', '')}; not in the complete register"
    return Cell("checked, not listed", title, "", "not_listed", {**detail, "why": why})


def accreditation_cell(
    register: Mapping[str, object] | None,
    identifier_confidence: str | None,
    row: Mapping[str, object] | None = None,
) -> Cell | None:
    """Listed (register + scope) / checked, not listed (high/medium id only) / blank."""
    if not isinstance(register, Mapping):
        return None
    outcome = register.get("outcome")
    detail: dict[str, object] = {
        "rule": "public register check",
        "check_date": register.get("check_date", ""),
        "register_sha256": register.get("register_sha256", ""),
    }
    if row is not None:
        detail.update(_row_origin(row))
        detail["criterion"] = str(row.get("criterion_id", ""))
        if row.get("support"):
            detail["support"] = str(row["support"])
    if outcome == "confirmed":
        raw = register.get("matches")
        matches = [m for m in raw if isinstance(m, Mapping)] if isinstance(raw, list) else []
        regs = sorted({str(m.get("register", "")) for m in matches} - {""})
        scopes = "; ".join(str(m.get("scope", "")) for m in matches if m.get("scope"))
        href = next((str(m["source_url"]) for m in matches if m.get("source_url")), "")
        title = f"{scopes} (checked {register.get('check_date', '')})".strip()
        detail["matches"] = [dict(m) for m in matches]
        return Cell("listed: " + (", ".join(regs) or "register"), title, href, "listed", detail)
    if outcome == "not_found" and identifier_confidence in CHECKABLE_CONFIDENCE:
        return register_absent_cell(detail)
    return None


def accreditation_columns(
    export_rows: Sequence[Mapping[str, object]],
    identifiers: Mapping[int, Mapping[str, str]],
) -> list[Column]:
    """One column per criterion that carries a register check."""
    cols: dict[str, Column] = {}
    for row in export_rows:
        register = row.get("register")
        if not isinstance(register, Mapping):
            continue
        crit = str(row.get("criterion_id", ""))
        col = cols.setdefault(crit, Column("accreditation", f"accreditation:{crit}", crit))
        eid = int(str(row["entity_id"]))
        cell = accreditation_cell(register, identifiers.get(eid, {}).get("confidence"), row)
        if cell is not None and eid not in col.cells:
            col.cells[eid] = cell
    return [cols[k] for k in sorted(cols)]


def keep_by_count(column: Column, providers: Sequence[Provider]) -> bool:
    """True when at least :data:`MIN_PROVIDERS` of ``providers`` have a value in ``column``."""
    ids = {p.entity_id for p in providers}
    valued = (e for e, c in column.cells.items() if c.state != NOT_DISCLOSED)
    return sum(1 for e in valued if e in ids) >= MIN_PROVIDERS


def _keep(column: Column, providers: Sequence[Provider]) -> bool:
    if column.group == SCOPE_GROUP:  # "checked, not listed" is no capability
        listed = {e: c for e, c in column.cells.items() if c.state == "listed"}
        return keep_by_count(Column(column.group, column.key, column.label, listed), providers)
    by_count = column.group in COUNT_GROUPS or column.key in SITE_COLUMN_KEYS
    return (keep_by_count if by_count else keep_column)(column, providers)


def select_columns(columns: Sequence[Column], providers: Sequence[Provider]) -> list[Column]:
    """Columns on the grid, in group order.

    Services and sectors: >= ``MIN_PROVIDERS`` providers, by provider count descending, ties by
    label. Accredited capabilities: >= ``MIN_PROVIDERS`` providers whose scope document has it, in
    input order. Stated turnaround and price (GRID-708): the same count, in input order. Other
    facts and accreditation: the >= 30% rule, in input order.
    """
    kept = [c for c in columns if _keep(c, providers)]
    ids = {p.entity_id for p in providers}

    def order(c: Column) -> tuple[int, int, str]:
        if c.group not in COUNT_GROUPS:
            return (GROUPS.index(c.group), 0, "")
        count = sum(1 for e in c.cells if e in ids)
        return (GROUPS.index(c.group), -count, c.label.casefold())

    return sorted(kept, key=order)


# --- families ---------------------------------------------------------------------------------

FAMILIES_SCHEMA: Final[Mapping[str, object]] = {
    "type": "object",
    "properties": {
        "families": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string"},
                    "ids": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["label", "ids"],
            },
        }
    },
    "required": ["families"],
}


def _family_refs(taxonomy: Mapping[str, Mapping[str, object]]) -> dict[str, tuple[str, str]]:
    """Prompt ref -> (group, label): services ``s1..``, sectors ``c1..`` in taxonomy order."""
    out: dict[str, tuple[str, str]] = {}
    for group, prefix in (("services", "s"), ("sectors", "c")):
        for k, label in enumerate(taxonomy.get(group, {}), start=1):
            out[f"{prefix}{k}"] = (group, str(label))
    return out


def families_prompt(taxonomy: Mapping[str, Mapping[str, object]]) -> str:
    """One prompt asking to group every service and sector label into a few families."""
    lines = [
        f"{ref} | {group[:-1]} | {_prompt_field(label)}"
        for ref, (group, label) in _family_refs(taxonomy).items()
    ]
    return (
        "You organise a buyer-facing capability map into a few collapsible families.\n"
        "Below are service and sector labels, one per line: id | kind | label.\n"
        "Group them into 4 to 10 short, distinct family labels a buyer would recognise"
        " (e.g. 'Testing and inspection', 'Industrial sectors'). Put every id in exactly one"
        " family. Do not invent ids.\n"
        'Return JSON {"families":[{"label":..,"ids":[..]}]}.\n\n' + "\n".join(lines)
    )


def validate_families(
    parsed: object, taxonomy: Mapping[str, Mapping[str, object]]
) -> dict[str, dict[str, list[str]]]:
    """``{family: {"services": [labels], "sectors": [labels]}}``; raise :class:`TaxonomyError`.

    Unknown refs and a label in two families reject the answer; family labels are deduplicated
    by whitespace and case; labels no family names go to :data:`OTHER_FAMILY`.
    """
    if not isinstance(parsed, Mapping) or not isinstance(parsed.get("families"), list):
        raise TaxonomyError("families: not a list")
    refs = _family_refs(taxonomy)
    names: dict[str, str] = {}
    out: dict[str, dict[str, list[str]]] = {}
    seen: set[str] = set()
    for entry in parsed["families"]:
        if not isinstance(entry, Mapping):
            raise TaxonomyError("families: entry is not an object")
        label = re.sub(r"\s+", " ", str(entry.get("label", ""))).strip()
        ids = entry.get("ids")
        if not label or not isinstance(ids, list):
            raise TaxonomyError("families: entry needs a label and ids")
        unknown = sorted({str(i) for i in ids} - set(refs))
        if unknown:
            raise TaxonomyError(f"families: unknown ids {unknown[:5]}")
        key = names.setdefault(_fold(label), label)
        bucket = out.setdefault(key, {"services": [], "sectors": []})
        for ref in map(str, ids):
            if ref in seen:
                if refs[ref][1] in bucket[refs[ref][0]]:
                    continue
                raise TaxonomyError(f"families: {ref} assigned to more than one family")
            seen.add(ref)
            group, member = refs[ref]
            bucket[group].append(member)
    rest = [refs[r] for r in refs if r not in seen]
    if rest:
        key = names.get(_fold(OTHER_FAMILY), OTHER_FAMILY)
        bucket = out.setdefault(key, {"services": [], "sectors": []})
        for group, member in rest:
            bucket[group].append(member)
    return {k: v for k, v in out.items() if v["services"] or v["sectors"]}


def assign_families(
    columns: Sequence[Column], families: Mapping[str, Mapping[str, Sequence[str]]]
) -> None:
    """Set ``family`` on service and sector columns; unknown labels go to ``Other``."""
    of: dict[tuple[str, str], str] = {}
    for fam, groups in families.items():
        for group in COUNT_GROUPS:
            for label in groups.get(group, ()):
                of.setdefault((group, str(label)), fam)
    for c in columns:
        if c.group in COUNT_GROUPS:
            c.family = of.get((c.group, c.label), OTHER_FAMILY)


def _group_order(columns: Sequence[Column]) -> list[str]:
    """``GROUPS`` first, followed by any custom groups present in ``columns`` in order."""
    extra = dict.fromkeys(c.group for c in columns if c.group not in GROUPS)
    return [*GROUPS, *extra]


def fill_counts(columns: Sequence[Column], providers: Sequence[Provider]) -> dict[str, int]:
    """The three counts of the map's cells: value or listed; checked, not listed; blank.

    'Not disclosed' is a part of blank: see :func:`not_disclosed_count`; so is a withheld cell that
    shows its proven conditions: see :func:`some_proven_count`. Cells that are unclear or
    rest only on an operator statement are in none of the three: they have counts of their own,
    which are there only when such a cell is.
    """
    cells = [c.cells.get(p.entity_id) for c in columns for p in providers]
    blank = sum(1 for c in cells if c is None or c.state in (NOT_DISCLOSED, SOME_PROVEN))
    absent = sum(1 for c in cells if c is not None and c.state == "not_listed")
    states = [c.state for c in cells if c is not None]
    extra = {
        "unclear": states.count(UNCLEAR),
        "operator_statement": states.count(OPERATOR),
        "not_offered": states.count(NOT_OFFERED),
    }
    return {
        "value_or_listed": len(cells) - blank - absent - sum(extra.values()),
        "checked_not_listed": absent,
        "blank": blank,
        **{k: n for k, n in extra.items() if n},
    }


def not_disclosed_count(columns: Sequence[Column], providers: Sequence[Provider]) -> int:
    """How many of the blank cells say 'not disclosed'."""
    cells = (c.cells.get(p.entity_id) for c in columns for p in providers)
    return sum(1 for c in cells if c is not None and c.state == NOT_DISCLOSED)


def some_proven_count(columns: Sequence[Column], providers: Sequence[Provider]) -> int:
    """How many of the blank cells are withheld ones shown with some conditions proven."""
    cells = (c.cells.get(p.entity_id) for c in columns for p in providers)
    return sum(1 for c in cells if c is not None and c.state == SOME_PROVEN)


def fill(columns: Sequence[Column], providers: Sequence[Provider]) -> dict[str, object]:
    """Cells per state, overall and per column group (GRID-708): see :func:`fill_counts`.

    ``filled`` and ``pct`` are the figure of earlier rounds, kept to compare with them: every
    non-blank cell, so "checked, not listed" is in it. ``not_disclosed`` is there only when such a
    cell is, and is a part of ``blank``, like ``some_conditions_proven``; so
    are the counts of operator statements, which are apart from ``value_or_listed``.
    """

    def rate(cols: Sequence[Column]) -> dict[str, object]:
        counts = fill_counts(cols, providers)
        total, filled = sum(counts.values()), sum(counts.values()) - counts["blank"]
        pct = round(100.0 * filled / total, 1) if total else 0.0
        out: dict[str, object] = {
            "columns": len(cols),
            "cells": total,
            **counts,
            "filled": filled,
            "pct": pct,
        }
        if named := not_disclosed_count(cols, providers):
            out["not_disclosed"] = named
        if held := some_proven_count(cols, providers):
            out["some_conditions_proven"] = held
        return out

    out: dict[str, object] = {"providers": len(providers), "overall": rate(columns)}
    out["groups"] = {g: rate([c for c in columns if c.group == g]) for g in _group_order(columns)}
    return out


_STATE_RE = re.compile(r'<td class="cell[^"]*"[^>]*?data-cell-state="([a-z_]*)"')


def fill_from_mosaic(page_html: str) -> dict[str, object]:
    """Fill of an older mosaic page: grid cells whose ``data-cell-state`` shows a value."""
    states = _STATE_RE.findall(page_html)
    filled = sum(1 for s in states if s not in BLANK_STATES)
    pct = round(100.0 * filled / len(states), 1) if states else 0.0
    return {"cells": len(states), "filled": filled, "pct": pct}


# --- profile ----------------------------------------------------------------------------------


def _sentence(text: str) -> str:
    text = text.strip()
    return text if text.endswith((".", "!", "?")) else text + "."


def profile_sentences(items: Sequence[Item], entity_id: int) -> list[Item]:
    """The items a profile cites, in order: business model first, then services."""
    own = [i for i in items if i.entity_id == entity_id and i.text]
    business = [i for i in own if i.kind == "business_model"][:PROFILE_MAX_BUSINESS]
    services = [i for i in own if i.kind == "service"][:PROFILE_MAX_SERVICES]
    return business + services


def render_profile(items: Sequence[Item], entity_id: int) -> str:
    """One paragraph; every sentence links to its item's URL with the quote as hover."""
    cited = profile_sentences(items, entity_id)
    parts = [PROFILE_MARKER, '<section class="profile"><h2>Profile</h2><p>']
    if not cited:
        parts.append("No verified dossier items for this provider.")
    for item in cited:
        url = safe_url(item.url)
        tag = "a" if url else "span"
        href = f' href="{html.escape(url, quote=True)}"' if url else ""
        parts.append(
            f'<{tag} class="cite" data-item="{html.escape(item.id, quote=True)}"{href}'
            f' title="{html.escape(item.quote, quote=True)}">'
            f"{html.escape(_sentence(item.text))}</{tag}> "
        )
    parts.append("</p></section>")
    parts.append(PROFILE_MARKER)
    return "".join(parts)


NO_ASSESSMENT: Final = "No rubric assessment for this provider."


def minimal_entity_page(name: str, items: Sequence[Item], entity_id: int) -> str:
    """CAPMAP-PAGE-603: a page for a provider with verified items but no rubric entity page."""
    title = html.escape(name)
    return (
        f'<!doctype html><html><head><meta charset="utf-8">{VIEWPORT}<title>{title}</title></head>'
        f"<body>\n<h1>{title}</h1>\n{render_profile(items, entity_id)}\n"
        f"<p>{NO_ASSESSMENT}</p>\n</body></html>\n"
    )


def insert_profile(page_html: str, profile: str) -> str:
    """``page_html`` with ``profile`` replacing an earlier one, else right after ``<body>``."""
    first = page_html.find(PROFILE_MARKER)
    if first >= 0:
        last = page_html.find(PROFILE_MARKER, first + len(PROFILE_MARKER))
        if last >= 0:
            return page_html[:first] + profile + page_html[last + len(PROFILE_MARKER) :]
    m = re.search(r"<body[^>]*>", page_html)
    if m is None:
        return profile + "\n" + page_html
    return page_html[: m.end()] + "\n" + profile + "\n" + page_html[m.end() :]


# --- page -------------------------------------------------------------------------------------

_CSS = (
    "body{font-family:sans-serif;margin:1em}table{border-collapse:collapse;font-size:12px}"
    "th,td{border:1px solid #ddd;padding:2px 4px}th.group{background:#eef}"
    "td.blank{background:#fafafa}td.value{background:#dff3df}td.listed{background:#bfe6bf}"
    "td.not_listed{background:#f6e7c8}td.unclear{background:#ede4f5}"
    ".filters select{margin-right:1em}"
    "th.family{background:#f4f4ff;cursor:pointer;white-space:nowrap}"
    "td.famsum{background:#e8f4e8;text-align:center}.famhidden{display:none}"
)
# only on a map with operator statements
_OPERATOR_CSS = (
    "td.operator{background:#e4dcf3}td.not_offered{background:#f3dcdc}td.k{position:relative}"
    ".op{position:absolute;top:2px;right:2px;width:6px;height:6px;border-radius:50%;"
    "background:#c2337f}"
)
_PARENT_GROUP_CSS = (
    "td.k{position:relative}.pg{position:absolute;bottom:2px;right:2px;width:6px;height:6px;"
    "border-radius:1px;background:#2f6fb0;transform:rotate(45deg)}"
)
OPERATOR_MARK: Final = '<i class="op" role="img" aria-label="operator statement"></i>'
PARENT_GROUP_MARK: Final = '<i class="pg" role="img" aria-label="parent group evidence"></i>'
_JS = """
function capFilter(){
  var q=document.getElementById('rs-q'),term=(q&&q.value||'').toLowerCase().trim();
  var f={};document.querySelectorAll('.filters select').forEach(function(s){f[s.name]=s.value;});
  document.querySelectorAll('tr.provider').forEach(function(r){
    var ok=!term||(r.getAttribute('data-search')||'').toLowerCase().indexOf(term)>=0;
    for(var k in f){if(!f[k])continue;
      if(k==='gate'){if(r.getAttribute('data-gate')!==f[k])ok=false;continue;}
      var v=JSON.parse(r.getAttribute('data-'+k)||'[]');
      if(v.indexOf(f[k])<0){ok=false;}}
    r.style.display=ok?'':'none';});
}
function capToggle(th){
  var fam=th.getAttribute('data-fam'),open=th.getAttribute('data-open')!=='0';
  th.setAttribute('data-open',open?'0':'1');
  var n=parseInt(th.getAttribute('data-n'),10);
  th.colSpan=open?1:n;
  var g=document.querySelector('th.group[data-group="'+th.getAttribute('data-g')+'"]');
  if(g){g.colSpan=g.colSpan+(open?1-n:n-1);}
  th.firstChild.textContent=open?'\u25b8 ':'\u25be ';
  document.querySelectorAll('[data-fam="'+fam+'"]').forEach(function(e){
    if(e===th)return;
    var sum=e.classList.contains('famsum');
    e.classList.toggle('famhidden',open?!sum:sum);});
}
"""
FILTERS: Final = ("service", "sector", "country", "accredited")


def _e(value: str) -> str:
    return html.escape(value, quote=True)


_SAFE_URL_RE: Final = re.compile(r"https?://", re.I)


def safe_url(url: object) -> str:
    """``url`` if its scheme is http or https, else ``""`` (never rendered as a link)."""
    text = url if isinstance(url, str) else ""
    return text if _SAFE_URL_RE.match(text) else ""


def square_state(cell: Cell | None) -> str:
    """The legend state of one map cell (``None``: no value)."""
    if cell is None:
        return "not_stated"
    return {
        "value": "offers",
        "listed": "offers",
        "not_listed": "not_stated",
        NOT_DISCLOSED: "not_stated",
        UNCLEAR: UNCLEAR,
        "inferred": "inferred",
        "na": "na",
        "unverified": "unverified",
        OPERATOR: OPERATOR,
        NOT_OFFERED: NOT_OFFERED,
        SOME_PROVEN: SOME_PROVEN,
    }.get(cell.state, "offers")


def _host(url: object) -> str:
    """The host of ``url`` in lower case, without ``www.``."""
    try:
        host = urlsplit(url if isinstance(url, str) else "").hostname or ""
    except ValueError:
        host = ""
    return host.removeprefix("www.")


def register_hosts(columns: Iterable[Column]) -> frozenset[str]:
    """The hosts of the registers whose listings the map shows: a page there is a register's."""
    found: set[str] = set()
    for column in columns:
        for cell in column.cells.values():
            matches = cell.detail.get("matches")
            if isinstance(matches, list):
                found |= {_host(m.get("source_url")) for m in matches if isinstance(m, Mapping)}
    return frozenset(found - {""})


def cell_kind(column: Column, entity_id: int, domain: str, registers: Collection[str]) -> str:
    """M1-LAYOUT-731: what a cell rests on, its colour on the map.

    A cell with several sources takes the strongest: ``register`` (a listing, a register document,
    a page on the address of one of ``registers``, a business register or an identifier), then
    ``other`` (a page on another address than ``domain``), then ``own``. ``value`` is a value whose
    source is not known, for example a quoted page when ``domain`` is empty.
    """
    cell = column.cells.get(entity_id)
    if cell is None or cell.state == "na":
        return "blank"
    if cell.state in ("not_listed", NOT_DISCLOSED, UNCLEAR, OPERATOR, NOT_OFFERED, SOME_PROVEN):
        return cell.state
    detail = cell.detail
    if (
        cell.state == "listed"
        or column.key == "facts:country"  # only identifiers fill it
        or any(detail.get(k) for k in ("matches", "sha256", "source"))
    ):
        return "register"
    raw = detail.get("quotes")
    own = domain.casefold().removeprefix("www.")
    found: set[str] = set()
    for quote in raw if isinstance(raw, list) else []:
        if not isinstance(quote, Mapping):
            continue
        host = _host(quote.get("url"))
        if str(quote.get("tier") or "").startswith("register document") or host in registers:
            return "register"
        if host and own:
            found.add("own" if host == own or host.endswith(f".{own}") else "other")
    return next((k for k in ("other", "own") if k in found), "value")


def cell_kinds(
    columns: Sequence[Column], providers: Sequence[Provider]
) -> dict[tuple[int, int], str]:
    """:func:`cell_kind` of every cell of the map, blanks too, by provider and column number."""
    registers = register_hosts(columns)
    return {
        (p.entity_id, i): cell_kind(c, p.entity_id, p.domain, registers)
        for p in providers
        for i, c in enumerate(columns)
    }


# the end of the text that core.operator_statements gives a cell
_SAID_RE: Final = re.compile(r"\s*\(?operator statement \d{4}-\d\d-\d\d\)?$")


def short_text(cell: Cell) -> str:
    """The text of a cell in the table: the source of an operator's word is only marked there."""
    if cell.state not in (OPERATOR, NOT_OFFERED):
        return cell.text
    return _SAID_RE.sub("", cell.text) or "yes"


def operator_note(cell: Cell) -> str:
    """What the operator says about a cell that has evidence; empty without such a statement."""
    said = cell.detail.get(OPERATOR_DETAIL)
    return str(said.get("note") or "") if isinstance(said, Mapping) else ""


def has_operator(columns: Iterable[Column], entity_id: int | None = None) -> bool:
    """Whether a cell (of ``entity_id``) has an operator statement."""
    return any(
        OPERATOR_DETAIL in cell.detail
        for c in columns
        for e, cell in c.cells.items()
        if entity_id is None or e == entity_id
    )


def is_parent_group(cell: Cell) -> bool:
    """Whether ``cell`` rests on evidence from a parent group's pages."""
    return bool(cell.detail.get(PARENT_GROUP_DETAIL))


def has_parent_group(columns: Iterable[Column], entity_id: int | None = None) -> bool:
    """Whether a cell (of ``entity_id``) rests on evidence from a parent group's pages."""
    return any(
        is_parent_group(cell)
        for c in columns
        for e, cell in c.cells.items()
        if entity_id is None or e == entity_id
    )


def has_conditions(columns: Iterable[Column], entity_id: int | None = None) -> bool:
    """Whether a cell (of ``entity_id``) shows proven conditions of its rule."""
    return any(
        CONDITIONS_DETAIL in cell.detail
        for c in columns
        for e, cell in c.cells.items()
        if entity_id is None or e == entity_id
    )


def _attr(values: Iterable[str]) -> str:
    """Facet values as an escaped JSON array: labels may contain any separator."""
    return html.escape(
        json.dumps(sorted(set(values)), ensure_ascii=False, separators=(",", ":")), quote=True
    )


def _segments(cols: Sequence[Column], group: str) -> list[tuple[str, list[Column]]]:
    """Family segments of one group's columns, in first-appearance order."""
    if group not in COUNT_GROUPS:
        return [("", list(cols))]
    order: dict[str, list[Column]] = {}
    for c in cols:
        order.setdefault(c.family or OTHER_FAMILY, []).append(c)
    return list(order.items())


def provider_facets(columns: Sequence[Column]) -> dict[str, dict[int, set[str]]]:
    """Filter facets per provider: service, sector, country and accredited (yes/no)."""
    facets: dict[str, dict[int, set[str]]] = {k: {} for k in FILTERS}
    for c in columns:
        for eid, cell in c.cells.items():
            if cell.state in (NOT_OFFERED, UNCLEAR, SOME_PROVEN):
                continue
            if c.group == "services":
                facets["service"].setdefault(eid, set()).add(c.label)
            elif c.group == "sectors":
                facets["sector"].setdefault(eid, set()).add(c.label)
            elif c.key == "facts:country":
                facets["country"].setdefault(eid, set()).add(cell.text)
            elif c.group == "accreditation":
                yes = "yes" if cell.state == "listed" else "no"
                facets["accredited"].setdefault(eid, set()).add(yes)
    return facets


_GATE_STATES: Final = frozenset({"offers", "inferred"})


def _is_gate_filled(cell: Cell | None) -> bool:
    return cell is not None and (square_state(cell) in _GATE_STATES or cell.state == OPERATOR)


def _group_label(g: str, cols: Sequence[Column], labels: Mapping[str, str] | None) -> str:
    if labels and g in labels:
        return labels[g]
    if g in GROUP_LABELS:
        return GROUP_LABELS[g]
    return (cols[0].family if cols and cols[0].family else "") or g


def render_map(
    columns: Sequence[Column],
    providers: Sequence[Provider],
    *,
    title: str = "Capability map",
    group_labels: Mapping[str, str] | None = None,
    row_filter_key: str = "",
) -> str:
    """Static HTML grid with client-side filters (service, sector, country, accredited)."""
    by_group = [(g, [c for c in columns if c.group == g]) for g in _group_order(columns)]
    by_group = [(g, cs) for g, cs in by_group if cs]
    gate_col = (
        next((c for c in columns if c.key == row_filter_key), None) if row_filter_key else None
    )
    facets = provider_facets(columns)
    index = {id(c): i for i, c in enumerate(columns)}
    kinds = cell_kinds(columns, providers)
    css = (
        _CSS
        + NARROW_TABLE_CSS
        + (_OPERATOR_CSS if has_operator(columns) else "")
        + (_PARENT_GROUP_CSS if has_parent_group(columns) else "")
    )
    out = [
        f"<!doctype html><html><head><meta charset='utf-8'>{VIEWPORT}",
        f"<title>{html.escape(title)}</title><style>{css}</style></head><body>",
        f"<h1>{html.escape(title)}</h1>",
        '<div class="filters">',
    ]
    for name in FILTERS:
        opts = sorted({v for vals in facets[name].values() for v in vals})
        if name == "accredited":
            opts = ["yes", "no"]
        out.append(
            f'<label>{name} <select name="{name}" onchange="capFilter()"><option value="">all'
            "</option>"
            + "".join(
                f'<option value="{html.escape(o, quote=True)}">{html.escape(o)}</option>'
                for o in opts
            )
            + "</select></label>"
        )
    if gate_col is not None:
        out.append(
            '<label>Topic filter <select id="rs-topic-filter" name="gate" onchange="capFilter()">'
            '<option value="">All providers</option>'
            f'<option value="1">Only: {html.escape(gate_col.label)}</option></select></label>'
        )
    segs = [(g, _segments(cs, g)) for g, cs in by_group]
    out.append("</div><table><thead><tr><th rowspan='3'>Provider</th>")
    for g, ss in segs:
        span = sum(len(cs) for _fam, cs in ss)  # visible columns; count columns start hidden
        gcols = [c for _fam, cs in ss for c in cs]
        out.append(
            f'<th class="group" data-group="{_e(g)}" colspan="{span}">'
            f"{html.escape(_group_label(g, gcols, group_labels))}</th>"
        )
    out.append("</tr><tr>")
    fam_ids: dict[tuple[str, str], str] = {}
    for g, ss in segs:
        for fam, cs in ss:
            if not fam:
                out.append(f'<th colspan="{len(cs)}" rowspan="1"></th>')
                continue
            fid = fam_ids.setdefault((g, fam), f"f{len(fam_ids) + 1}")
            name = "All" if len(ss) == 1 and fam == OTHER_FAMILY else fam  # "other" than what?
            out.append(
                f'<th class="family" data-fam="{fid}" data-g="{_e(g)}" data-n="{len(cs)}"'
                f' colspan="{len(cs)}"'
                f' onclick="capToggle(this)" title="click to collapse or expand">'
                f"<span>▾ </span>{html.escape(name)} ({len(cs)})</th>"
            )
    out.append("</tr><tr>")
    for g, ss in segs:
        for fam, cs in ss:
            fid = fam_ids.get((g, fam), "")
            mark = f' data-fam="{fid}"' if fid else ""
            out.extend(f"<th{mark}>{html.escape(c.label)}</th>" for c in cs)
            if fid:
                out.append(f'<th class="famsum famhidden" data-fam="{fid}">count</th>')
    out.append("</tr></thead><tbody>")
    for p in providers:
        data = " ".join(f'data-{k}="{_attr(facets[k].get(p.entity_id, set()))}"' for k in FILTERS)
        gate = (
            f' data-gate="{"1" if _is_gate_filled(gate_col.cells.get(p.entity_id)) else "0"}"'
            if gate_col is not None
            else ""
        )
        name = html.escape(p.name)
        if p.page:
            name = f'<a href="{html.escape(p.page, quote=True)}">{name}</a>'
        search = f' data-search="{_e(p.name)}"'  # STYLE-597: top-bar search
        out.append(f'<tr class="provider" {data}{gate}{search}><td>{name}</td>')
        for g, ss in segs:
            for fam, cs in ss:
                fid = fam_ids.get((g, fam), "")
                mark = f' data-fam="{fid}"' if fid else ""
                for c in cs:
                    got = c.cells.get(p.entity_id)
                    k = f' data-k="{p.entity_id}:{index[id(c)]}" data-r="{_e(c.family or c.group)}"'
                    if got is None:
                        out.append(f'<td class="blank k"{mark}{k} data-s="not_stated"></td>')
                        continue
                    cell = got
                    text, told = html.escape(short_text(cell)), cell.title
                    if safe_url(cell.href):
                        text = f'<a href="{html.escape(cell.href, quote=True)}">{text}</a>'
                    if OPERATOR_DETAIL in cell.detail:
                        text += OPERATOR_MARK
                        told = " · ".join(x for x in (told, operator_note(cell)) if x)
                    if is_parent_group(cell):
                        text += PARENT_GROUP_MARK
                        told = " · ".join(x for x in (told, PARENT_GROUP_NOTE) if x)
                    state = "blank" if cell.state == NOT_DISCLOSED else cell.state
                    out.append(
                        f'<td class="{_e(state)} k"{mark}{k} data-s="{square_state(cell)}"'
                        f' title="{html.escape(told, quote=True)}"'
                        f' data-c="{kinds[p.entity_id, index[id(c)]]}">{text}</td>'
                    )
                if fid:
                    states = [c.cells[p.entity_id].state for c in cs if p.entity_id in c.cells]
                    said = states.count(OPERATOR)
                    n = len(states) - said
                    n -= sum(states.count(s) for s in (NOT_OFFERED, UNCLEAR, SOME_PROVEN))
                    shown = " + ".join([str(n)] * bool(n) + [f"{said} operator"] * bool(said))
                    out.append(f'<td class="famsum famhidden"{mark}>{shown}</td>')
        out.append("</tr>")
    out.append(f"</tbody></table><script>{_JS}</script></body></html>")
    return "\n".join(out)


# --- review-server registration (CAPMAP-PAGE-594) ---------------------------------------------

MAP_PAGE_ID: Final = "capability-map"
MAP_TITLE: Final = "Capability map"
MAP_LINK_MARKER: Final = "<!-- capability-map-link -->"


def map_link(href: str = MAP_PAGE_ID) -> str:
    """Marker-wrapped nav link to the capability map (review-server sibling id by default)."""
    return (
        f'{MAP_LINK_MARKER}<p class="capability-map-link">'
        f'<a href="{html.escape(href, quote=True)}">{MAP_TITLE}</a></p>{MAP_LINK_MARKER}'
    )


def insert_map_link(page_html: str, href: str = MAP_PAGE_ID) -> str:
    """``page_html`` with the map link replacing an earlier one, else right after ``<body>``."""
    link = map_link(href)
    first = page_html.find(MAP_LINK_MARKER)
    if first >= 0:
        last = page_html.find(MAP_LINK_MARKER, first + len(MAP_LINK_MARKER))
        if last >= 0:
            return page_html[:first] + link + page_html[last + len(MAP_LINK_MARKER) :]
    m = re.search(r"<body[^>]*>", page_html)
    if m is None:
        return link + "\n" + page_html
    return page_html[: m.end()] + "\n" + link + "\n" + page_html[m.end() :]


def register_map(index: Mapping[str, object]) -> dict[str, object]:
    """``pages.json`` index with the capability map as its first entry, others kept in order."""
    return {MAP_PAGE_ID: MAP_TITLE, **{k: v for k, v in index.items() if k != MAP_PAGE_ID}}
