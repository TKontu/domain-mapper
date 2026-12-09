"""CAPMAP-582: buyer capability map built from verified dossier items and stored facts.

Pure helpers, no I/O beyond what callers pass in:

* item ids and loading of accepted dossier items (``items.jsonl`` of ``dossier-extract``);
* the service/sector taxonomy prompt and its mechanical validation (unknown item ids are
  rejected, labels deduplicated, a service item belongs to at most one service);
* the capability-map grid: column groups services / sectors / company facts / accreditation,
  each column kept only when >= 30% of providers have a value (Op r545 knowable-only, extended);
* accreditation cells: listed (register + scope), "checked, not listed" only with a high/medium
  identifier (LM r546), else blank;
* a per-provider profile paragraph assembled deterministically from that entity's accepted items,
  every sentence linking to its item's quote and URL;
* grid fill % (non-blank cells / total), overall and per column group, and the same figure read
  back from an older mosaic page.

Production callers: ``landscape capability-taxonomy`` and ``landscape capability-map``.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

TAXONOMY_PURPOSE: Final = "capability_taxonomy"
PROMPT_VERSION: Final = "v1"  # PV-01: bump on any prompt-template change
MIN_SHARE: Final = 0.30
GROUPS: Final = ("services", "sectors", "facts", "accreditation")
GROUP_LABELS: Final = {
    "services": "Services",
    "sectors": "Sectors served",
    "facts": "Company facts",
    "accreditation": "Accreditation",
}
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


def taxonomy_prompt(items: Sequence[Item]) -> str:
    """One prompt asking for 10-20 service labels and the sectors/industries served."""
    lines = [f"{ref} | {i.kind} | {i.text}" for ref, i in zip(item_refs(items), items, strict=True)]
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


def _fold(label: str) -> str:
    return re.sub(r"\s+", " ", label).strip().casefold()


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


def validate_taxonomy(parsed: object, items: Sequence[Item]) -> dict[str, dict[str, list[str]]]:
    """``{"services": {label: [ids]}, "sectors": {...}}``; raise :class:`TaxonomyError`."""
    if not isinstance(parsed, Mapping):
        raise TaxonomyError("response is not an object")
    known = {i.id for i in items}
    services_known = {i.id for i in items if i.kind == "service"}
    return {
        "services": _groups(parsed.get("services"), services_known, exclusive=True, name="services")
        if services_known or parsed.get("services")
        else {},
        "sectors": _groups(parsed.get("sectors", []), known, exclusive=False, name="sectors"),
    }


# --- grid -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Cell:
    """One non-blank grid cell: short text, hover detail and an optional receipt link."""

    text: str
    title: str = ""
    href: str = ""
    state: str = "value"


@dataclass
class Column:
    group: str
    key: str
    label: str
    cells: dict[int, Cell] = field(default_factory=dict)


@dataclass(frozen=True)
class Provider:
    entity_id: int
    name: str
    page: str = ""


def keep_column(column: Column, providers: Sequence[Provider], share: float = MIN_SHARE) -> bool:
    """True when at least ``share`` of the providers have a value in ``column``."""
    if not providers:
        return False
    filled = sum(1 for p in providers if p.entity_id in column.cells)
    return filled / len(providers) >= share


def service_columns(
    taxonomy: Mapping[str, Mapping[str, Sequence[str]]], items: Sequence[Item], group: str
) -> list[Column]:
    """One column per taxonomy label; a cell cites the provider's first supporting item."""
    by_id = {i.id: i for i in items}
    cols: list[Column] = []
    for label, ids in taxonomy.get(group, {}).items():
        col = Column(group, f"{group}:{label}", label)
        for iid in ids:
            item = by_id.get(iid)
            if item is None or item.entity_id in col.cells:
                continue
            text = "offers" if group == "services" else "serves"
            col.cells[item.entity_id] = Cell(text, f"{item.text} — “{item.quote}”", item.url)
        cols.append(col)
    return cols


def _fact_value(fact: object) -> tuple[str, str, str] | None:
    if not isinstance(fact, Mapping):
        return None
    value = fact.get("value")
    if value in (None, "", []):
        return None
    text = ", ".join(map(str, value)) if isinstance(value, list) else str(value)
    evidence = fact.get("evidence") or []
    href = ""
    if isinstance(evidence, list) and evidence and isinstance(evidence[0], Mapping):
        href = str(evidence[0].get("url") or evidence[0].get("source_url") or "")
    return text, f"basis: {fact.get('basis') or 'stated'}", href


def fact_columns(
    export_rows: Sequence[Mapping[str, object]],
    identifiers: Mapping[int, Mapping[str, str]],
) -> list[Column]:
    """Country (from a high/medium identifier with its source) and stored attribute facts."""
    country = Column("facts", "facts:country", "Country")
    for eid, ident in identifiers.items():
        if ident.get("confidence") in CHECKABLE_CONFIDENCE and ident.get("country"):
            country.cells[eid] = Cell(
                ident["country"],
                f"identifier ({ident.get('confidence')}): {ident.get('source', '')}",
                ident.get("source", "") if ident.get("source", "").startswith("http") else "",
            )
    cols: dict[str, Column] = {}
    for row in export_rows:  # every stored fact key of the pack becomes a candidate column
        eid = int(str(row["entity_id"]))
        facts = row.get("facts")
        if not isinstance(facts, Mapping):
            continue
        for key in sorted(map(str, facts)):
            col = cols.setdefault(key, Column("facts", f"facts:{key}", key.replace("_", " ")))
            got = _fact_value(facts.get(key))
            if got and eid not in col.cells:
                col.cells[eid] = Cell(*got)
    return [country, *cols.values()]


def accreditation_cell(
    register: Mapping[str, object] | None, identifier_confidence: str | None
) -> Cell | None:
    """Listed (register + scope) / checked, not listed (high/medium id only) / blank."""
    if not isinstance(register, Mapping):
        return None
    outcome = register.get("outcome")
    if outcome == "confirmed":
        raw = register.get("matches")
        matches = [m for m in raw if isinstance(m, Mapping)] if isinstance(raw, list) else []
        regs = sorted({str(m.get("register", "")) for m in matches} - {""})
        scopes = "; ".join(str(m.get("scope", "")) for m in matches if m.get("scope"))
        href = next((str(m["source_url"]) for m in matches if m.get("source_url")), "")
        title = f"{scopes} (checked {register.get('check_date', '')})".strip()
        return Cell("listed: " + (", ".join(regs) or "register"), title, href, "listed")
    if outcome == "not_found" and identifier_confidence in CHECKABLE_CONFIDENCE:
        return Cell(
            "checked, not listed",
            f"register checked {register.get('check_date', '')}; not in the complete register",
            "",
            "not_listed",
        )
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
        cell = accreditation_cell(register, identifiers.get(eid, {}).get("confidence"))
        if cell is not None and eid not in col.cells:
            col.cells[eid] = cell
    return [cols[k] for k in sorted(cols)]


def select_columns(columns: Sequence[Column], providers: Sequence[Provider]) -> list[Column]:
    """Columns that pass the >= 30% rule, in group order."""
    kept = [c for c in columns if keep_column(c, providers)]
    return sorted(kept, key=lambda c: GROUPS.index(c.group))


def fill(columns: Sequence[Column], providers: Sequence[Provider]) -> dict[str, object]:
    """Non-blank cells / total cells, overall and per column group (counts and %)."""

    def rate(cols: Sequence[Column]) -> dict[str, object]:
        total = len(cols) * len(providers)
        filled = sum(1 for c in cols for p in providers if p.entity_id in c.cells)
        pct = round(100.0 * filled / total, 1) if total else 0.0
        return {"columns": len(cols), "cells": total, "filled": filled, "pct": pct}

    out: dict[str, object] = {"providers": len(providers), "overall": rate(columns)}
    out["groups"] = {g: rate([c for c in columns if c.group == g]) for g in GROUPS}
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
        parts.append(
            f'<a class="cite" data-item="{html.escape(item.id, quote=True)}"'
            f' href="{html.escape(item.url, quote=True)}"'
            f' title="{html.escape(item.quote, quote=True)}">'
            f"{html.escape(_sentence(item.text))}</a> "
        )
    parts.append("</p></section>")
    parts.append(PROFILE_MARKER)
    return "".join(parts)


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
    "td.not_listed{background:#f6e7c8}.filters select{margin-right:1em}"
)
_JS = """
function capFilter(){
  var f={};document.querySelectorAll('.filters select').forEach(function(s){f[s.name]=s.value;});
  document.querySelectorAll('tr.provider').forEach(function(r){
    var ok=true;
    for(var k in f){if(!f[k])continue;
      var v=(r.getAttribute('data-'+k)||'').split('|');
      if(v.indexOf(f[k])<0){ok=false;}}
    r.style.display=ok?'':'none';});
}
"""
FILTERS: Final = ("service", "sector", "country", "accredited")


def _attr(values: Iterable[str]) -> str:
    return html.escape("|".join(sorted(set(values))), quote=True)


def render_map(
    columns: Sequence[Column], providers: Sequence[Provider], *, title: str = "Capability map"
) -> str:
    """Static HTML grid with client-side filters (service, sector, country, accredited)."""
    by_group = [(g, [c for c in columns if c.group == g]) for g in GROUPS]
    by_group = [(g, cs) for g, cs in by_group if cs]
    facets: dict[str, dict[int, set[str]]] = {k: {} for k in FILTERS}
    for c in columns:
        for eid, cell in c.cells.items():
            if c.group == "services":
                facets["service"].setdefault(eid, set()).add(c.label)
            elif c.group == "sectors":
                facets["sector"].setdefault(eid, set()).add(c.label)
            elif c.key == "facts:country":
                facets["country"].setdefault(eid, set()).add(cell.text)
            elif c.group == "accreditation":
                yes = "yes" if cell.state == "listed" else "no"
                facets["accredited"].setdefault(eid, set()).add(yes)
    out = [
        "<!doctype html><html><head><meta charset='utf-8'>",
        f"<title>{html.escape(title)}</title><style>{_CSS}</style></head><body>",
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
    out.append("</div><table><thead><tr><th rowspan='2'>Provider</th>")
    for g, cs in by_group:
        out.append(f'<th class="group" colspan="{len(cs)}">{html.escape(GROUP_LABELS[g])}</th>')
    out.append("</tr><tr>")
    for _g, cs in by_group:
        out.extend(f"<th>{html.escape(c.label)}</th>" for c in cs)
    out.append("</tr></thead><tbody>")
    for p in providers:
        data = " ".join(f'data-{k}="{_attr(facets[k].get(p.entity_id, set()))}"' for k in FILTERS)
        name = html.escape(p.name)
        if p.page:
            name = f'<a href="{html.escape(p.page, quote=True)}">{name}</a>'
        out.append(f'<tr class="provider" {data}><td>{name}</td>')
        for _g, cs in by_group:
            for c in cs:
                got = c.cells.get(p.entity_id)
                if got is None:
                    out.append('<td class="blank"></td>')
                    continue
                cell = got
                text = html.escape(cell.text)
                if cell.href:
                    text = f'<a href="{html.escape(cell.href, quote=True)}">{text}</a>'
                out.append(
                    f'<td class="{cell.state}" title="{html.escape(cell.title, quote=True)}">'
                    f"{text}</td>"
                )
        out.append("</tr>")
    out.append(f"</tbody></table><script>{_JS}</script></body></html>")
    return "\n".join(out)
