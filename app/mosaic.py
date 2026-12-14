"""Static mosaic page (FE-01): one self-contained HTML file from scores and export JSON Lines.

Rows are entities (from ``scores-export`` lines), columns are rubric criteria grouped under their
topic in rubric order. Each topic header cell shows the entity's topic score and coverage; each
criterion cell is coloured and labelled from the rubric ``status_scale`` and opens (``<details>``,
no JavaScript) to status, confidence, rationale and evidence quotes with url and fetched_at.
A cell without a status says why (XP-307, :func:`_why`): the stored ``abstain_reason`` of a silent
assessment, or, without an assessment, entity out of scope, criterion not applicable or not run; a
legend counts each class shown. Files written before those keys existed read "not recorded".
All JSONL text is HTML-escaped. No external assets; the only ``http(s)`` references are evidence
links. Export lines are folded into a dict keyed ``(entity_id, criterion_id)``.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass
from html import escape
from typing import Any, Final

from core.aggregate import criterion_applies
from core.assess import SILENT
from core.assess_staged import (
    NO_PAGES,
    NOT_A_PROVIDER,
    NOT_ADDRESSED,
    NOT_IN_INVENTORY,
    NOT_SELF_DELIVERED,
    SUBJECT_NOT_DIRECT,
    VERIFIER_DOWNGRADE,
    WEAK_DELIVERY_EVIDENCE,
)
from core.capability_map import NARROW_TABLE_CSS, VIEWPORT
from core.cell_state import (
    CELL_STATE_WORDS,
    CELL_STATES,
    NA,
    NOT_STATED,
    disclosure_count,
    disclosure_rate,
    register_note,
    row_cell_state,
)
from core.document_owner import DOCUMENT_REASON_WORDS
from core.eval_thresholds import UNGATED
from core.knowable import Knowable, knowable_columns
from core.scope_pack import (
    PRESENCE_NOT_STATED,
    Attribute,
    Criterion,
    ScopePack,
    Topic,
    section_groups,
)
from core.screen_store import STATUS_INSUFFICIENT_TEXT, STATUS_OUT_OF_SCOPE
from core.support_check import UNVERIFIED
from core.unit_rows import UNIT_REASON_WORDS, WITHHELD_WORDS, page_marker

_STYLE = (
    """
body{font-family:sans-serif;font-size:13px;margin:1em}
table{border-collapse:collapse}
th,td{border:1px solid #ccc;padding:2px 4px;vertical-align:top}
th.topic{background:#eee}
td.topic{background:#f6f6f6;white-space:nowrap}
td.cell{min-width:5em}
td.cell details summary{cursor:pointer;list-style:none}
.hatched{background:repeating-linear-gradient(45deg,#ddd 0 4px,#fff 4px 8px)}
.pop{max-width:30em;white-space:normal}
"""
    + NARROW_TABLE_CSS
    + "\n"
)
_WHY_STYLE = ".why{font-size:11px;color:#444}\n"

ABSTAIN_WORDS: Final[Mapping[str, str]] = {
    NO_PAGES: "no pages to read",
    NOT_A_PROVIDER: "the site does not present a provider",
    NOT_IN_INVENTORY: "question not asked: the required offering is not in the inventory",
    NOT_SELF_DELIVERED: "the offering is named, but not as delivered by the entity itself",
    WEAK_DELIVERY_EVIDENCE: "the evidence that the entity delivers the offering is too weak",
    NOT_ADDRESSED: "the text read does not address the question",
    VERIFIER_DOWNGRADE: "a claim was found, but the check did not confirm it",
    SUBJECT_NOT_DIRECT: "the best quote is about another subject",
}
"""Plain words per stored ``abstain_reason`` (XP-307); a reason absent here is shown as its id."""

_WHY_WORDS: Final[Mapping[str, str]] = {
    "assessed": "has a status",
    "silent": "silent",
    "silent_not_recorded": "silent: reason not recorded",
    "out_of_scope": "entity out of scope",
    "insufficient_text": "too little text to decide scope",
    "not_applicable": "criterion not applicable to the entity's segments",
    "not_run": "not run",
    "withheld": "withheld by the publish gate (unverified)",
    "unassessed_not_recorded": "no assessment: reason not recorded",
}
"""Cell classes (``data-why``) in legend order, with their legend words."""


@dataclass(frozen=True)
class _Why:
    """Why a cell has no status: its class and, for a silent cell, the stored reason id."""

    kind: str
    reason: str | None = None

    @property
    def text(self) -> str:
        """Words shown in the cell; empty when it has a status."""
        if self.reason is not None:
            # UNIT-699, PDF-705: reasons of these rules are given at render time, never stored
            words = {**ABSTAIN_WORDS, **UNIT_REASON_WORDS, **DOCUMENT_REASON_WORDS}
            return words.get(self.reason, self.reason)
        if self.kind == "withheld":
            return "unverified: reason not recorded"
        if self.kind == "silent_not_recorded":
            return "reason not recorded"
        return "" if self.kind == "assessed" else _WHY_WORDS[self.kind]

    @property
    def attrs(self) -> str:
        reason = "" if self.reason is None else f' data-abstain-reason="{_e(self.reason)}"'
        return f' data-why="{self.kind}"{reason}'


def _why(
    line: Mapping[str, Any], topic: Topic, criterion: Criterion, row: Mapping[str, Any] | None
) -> _Why:
    """Class of one cell from its scores ``line`` and its export ``row`` (``None``: no assessment).

    Without ``entity_status`` (a file older than XP-307) or a ``segments`` list, nothing is claimed
    about a missing assessment.
    """
    if row is not None:
        if row.get("publish") == UNVERIFIED:
            reason = row.get("withheld_reason")
            return _Why("withheld", str(reason) if reason else None)
        if row.get("status") not in (SILENT, PRESENCE_NOT_STATED):  # PA-01
            return _Why("assessed", row.get("unit_reason"))  # UNIT-699: a reservation, or None
        reason = row.get("abstain_reason")
        return _Why("silent", str(reason)) if reason else _Why("silent_not_recorded")
    status, segments = line.get("entity_status"), line.get("segments")
    if status == STATUS_OUT_OF_SCOPE:
        return _Why("out_of_scope")
    if status == STATUS_INSUFFICIENT_TEXT:  # SC-06: neither in nor out of scope
        return _Why("insufficient_text")
    if not status or not isinstance(segments, list):
        return _Why("unassessed_not_recorded")
    if not criterion_applies(topic, criterion, [str(s) for s in segments]):
        return _Why("not_applicable")
    return _Why("not_run")


def _state(why: _Why, row: Mapping[str, Any] | None) -> str:
    """The CE-01 cell state (:mod:`core.cell_state`) of a cell of class ``why``."""
    if why.kind == "withheld":
        return UNVERIFIED
    if row is not None:
        return row_cell_state(row)
    return NA if why.kind in ("out_of_scope", "not_applicable") else NOT_STATED


def _rate_header(states: Counter[str]) -> str:
    """Per-column disclosure rate shown in a criterion header (CE-01)."""
    rate = disclosure_rate(states)
    return f'<br><span class="why" data-disclosure="{_ratio(rate)}">disclosed {_ratio(rate)}</span>'


def _state_legend() -> str:
    items = "".join(
        f'<li data-cell-state="{s}">{_e(w)}</li>'
        for s, w in zip(CELL_STATES, map(CELL_STATE_WORDS.get, CELL_STATES), strict=True)
    )
    return (
        "<p>Cell states (a not-stated cell is never scored as 0):</p>"
        f'<ul class="legend">{items}</ul>'
    )


def _legend(counts: Mapping[_Why, int]) -> str:
    """The list of cell classes on the page with their counts; classes without cells are omitted."""
    order = list(_WHY_WORDS)
    items = []
    for why in sorted(counts, key=lambda w: (order.index(w.kind), w.reason or "")):
        attr, words = "", _WHY_WORDS[why.kind]
        if why.reason is not None:
            attr, words = f' data-legend-reason="{_e(why.reason)}"', f"{words}: {why.text}"
        count = counts[why]
        items.append(
            f'<li data-legend="{why.kind}"{attr} data-count="{count}">{_e(words)}: {count}</li>'
        )
    return f'<p>Cells on this page:</p><ul class="legend">{"".join(items)}</ul>'


def _e(value: object) -> str:
    return escape("" if value is None else str(value), quote=True)


def _ratio(value: object) -> str:
    return "-" if not isinstance(value, int | float) else f"{float(value):.2f}"


def _counts(ts: Mapping[str, Any]) -> str:
    """Return `` (scored/applicable)`` for a topic line, or "" when either count is missing.

    UNIT-699, PDF-705: a topic whose figures rested on evidence that does not count says so instead.
    """
    if withheld := [words for mark, words in WITHHELD_WORDS.items() if ts.get(mark)]:
        return f" (not shown: based on {' and '.join(withheld)})"
    scored, applicable = ts.get("scored"), ts.get("applicable")
    if not isinstance(scored, int) or not isinstance(applicable, int):
        return ""
    return f" ({scored}/{applicable})"


def _hidden_mark(count: int) -> tuple[str, str]:
    """Return (attributes, suffix) marking a topic score that includes ``count`` hidden criteria."""
    if not count:
        return "", ""
    return (
        f' data-hidden-criteria="{count}" title="includes {count} hidden experimental criteria"',
        _e(" *"),
    )


def _release_mark(release: Mapping[str, str] | None, criterion_id: str) -> tuple[str, str]:
    """Return (attribute, suffix) labelling a criterion header; both empty without a gate report."""
    if release is None:
        return "", ""
    label = release.get(criterion_id, UNGATED)
    mark = " (experimental)" if label == "experimental" else ""
    return f' data-release="{_e(label)}"', _e(mark)


def _link(url: object) -> str:
    text = _e(url)
    if isinstance(url, str) and url.lower().startswith(("http://", "https://")):
        return f'<a href="{text}" rel="noopener noreferrer">{text}</a>'
    return text


def _origin_block(origin: Mapping[str, Any], missing: str = "") -> str:
    """The D-017 origin of one value: model, run, prompt, then each quote with url, snapshot, tier.

    ``missing`` is shown for a field absent from the store (published cells: "not recorded").
    """

    def f(value: object) -> str:
        return _e(missing) if value is None or value == "" else _e(value)

    parts = [
        f"<p>origin: model {f(origin.get('model'))}, run {f(origin.get('run_id'))},"
        f" prompt {f(origin.get('prompt_version'))}</p><ul>"
    ]
    for ev in origin.get("evidence") or []:
        parts.append(
            f"<li><q>{f(ev.get('quote'))}</q><br>{_link(ev.get('url'))}"
            f" <span>snapshot {f(ev.get('snapshot_id'))} of {f(ev.get('snapshot_date'))},"
            f" tier {f(ev.get('source_tier'))}, chunk {f(ev.get('chunk_id'))}</span></li>"
        )
    parts.append("</ul>")
    return "".join(parts)


def _origin_html(row: Mapping[str, Any]) -> str:
    """The withheld reason and full origin of a gated cell (RD-00 / D-017 auditable)."""
    origin = row.get("origin")
    reason = row.get("withheld_reason") or "reason not recorded"
    head = f"<p>withheld: {_e(UNIT_REASON_WORDS.get(str(reason), reason))}</p>"
    if not isinstance(origin, Mapping):
        return head + "<p>origin: none</p>"
    return head + _origin_block(origin)


def _published_origin(row: Mapping[str, Any]) -> str:
    """Full origin of a published gated cell (FE-13); empty for a plain (ungated) export row."""
    origin = row.get("origin")
    if row.get("publish") is None or not isinstance(origin, Mapping):
        return ""
    return _origin_block(origin, "not recorded")


def _withheld_attrs(row: Mapping[str, Any]) -> str:
    return (
        f' class="cell unverified" data-publish="{UNVERIFIED}"'
        f' data-withheld-reason="{_e(row.get("withheld_reason"))}"'
    )


def flag_form(action: str, entity: object, criterion: str) -> str:
    """The report-an-issue control of one cell (RD-00 / D-017 (3)); posts to the review server.

    Callers: :func:`render_mosaic` and :func:`render_entity_page` with ``flag_action``; the
    endpoint is ``POST /api/flag`` of :mod:`app.review_server`. No JavaScript: a plain form.
    """
    return (
        f'<form class="flag" method="post" action="{_e(action)}">'
        f'<input type="hidden" name="entity" value="{_e(entity)}">'
        f'<input type="hidden" name="criterion" value="{_e(criterion)}">'
        '<input name="reason" required placeholder="what is wrong?">'
        "<button>report an issue</button></form>"
    )


def _cell(
    row: Mapping[str, Any] | None,
    scale: Mapping[str, tuple[str, str]],
    why: _Why | None = None,
    state: str | None = None,
    flag: str = "",
) -> str:
    """One criterion cell; ``why`` (mosaic only, XP-307) adds its class and reason text.

    ``state`` (CE-01) adds ``data-cell-state``. A gated row withheld by the publish gate renders
    as unverified with its reason and origin. ``flag`` is the cell's flag control HTML.
    """
    why_attrs = ("" if why is None else why.attrs) + (
        "" if state is None else f' data-cell-state="{state}"'
    )
    why_text = "" if why is None else _e(why.text)
    if row is None:
        return f'<td class="cell empty"{why_attrs}>{why_text}{flag}</td>'
    if row.get("publish") == UNVERIFIED:
        return (
            f"<td{_withheld_attrs(row)}{why_attrs}><details><summary>{UNVERIFIED}"
            f'<br><span class="why">{why_text}</span></summary>'
            f'<div class="pop">{_origin_html(row)}</div></details>{flag}</td>'
        )
    status = str(row.get("status"))
    label, color = scale.get(status, (status, ""))
    if color == "hatched":
        attrs = ' class="cell hatched"'
    else:
        attrs = f' class="cell" style="background:{_e(color)}"' if color else ' class="cell"'
    parts = [
        f"<p>status: {_e(label)} ({_e(status)})</p>",
        f"<p>confidence: {_e(row.get('confidence'))}</p>",
        f"<p>rationale: {_e(row.get('rationale'))}</p>",
    ]
    evidence = row.get("evidence") or []
    if evidence:
        parts.append("<ul>")
        for ev in evidence:
            parts.append(
                f"<li><q>{_e(ev.get('quote'))}</q><br>{_link(ev.get('url'))}"
                f" <span>fetched {_e(ev.get('fetched_at'))}</span></li>"
            )
        parts.append("</ul>")
    parts.append(_published_origin(row))
    note = f'<br><span class="why">{why_text}</span>' if why_text else ""
    register, reg_attrs = _register_bits(row)
    if register:
        parts.insert(0, f"<p>{register}</p>")
        note = f'<br><span class="register">{register}</span>'
    return (
        f'<td{attrs} data-status="{_e(status)}" data-color="{_e(color)}"{why_attrs}{reg_attrs}>'
        f'<details><summary>{_e(label)}{note}</summary><div class="pop">{"".join(parts)}</div>'
        f"</details>{flag}</td>"
    )


def _register_bits(row: Mapping[str, Any]) -> tuple[str, str]:
    """Escaped register words and a ``data-register`` attribute (SO-10); empty without a check."""
    register = row.get("register")
    words = register_note(register if isinstance(register, Mapping) else None)
    if words is None:
        return "", ""
    return _e(words), f' data-register="{_e(register.get("outcome"))}"'  # type: ignore[union-attr]


def _disclosed_attrs(states: Counter[str]) -> str:
    """``data-disclosed``/``data-applicable`` attributes and text ``disclosed n/N`` (CE-01)."""
    n, total = disclosure_count(states)
    return f' data-disclosed="{n}" data-applicable="{total}">disclosed {n}/{total}'


def _section_head(name: str, states: Counter[str]) -> str:
    """Section heading attributes and text with its disclosed n/N (CE-02 / CE-01)."""
    n, total = disclosure_count(states)
    return (
        f' data-disclosed="{n}" data-applicable="{total}">{_e(name)}'
        f'<br><span class="why">disclosed {n}/{total}</span>'
    )


def _fact(entity_facts: Mapping[str, Any] | None, attribute_id: str) -> tuple[str, str, bool]:
    """(text, first grounded quote or "", grounded) of one CE-03 fact; "not stated" when absent."""
    fact = (entity_facts or {}).get(attribute_id)
    if not isinstance(fact, Mapping) or fact.get("value") is None:
        return "not stated", "", False
    value = fact["value"]
    text = ";".join(str(v) for v in value) if isinstance(value, list) else str(value)
    if fact.get("unit"):
        text += f" {fact['unit']}"
    quotes = [e.get("quote") or "" for e in fact.get("evidence") or [] if e.get("grounded")]
    inference = fact.get("inference")
    if fact.get("basis") == "inferred" and isinstance(inference, Mapping):
        # SO-02 Op r546 (3): an inferred fact says so and names its rule and premises.
        refs = ", ".join(str(p.get("source_ref")) for p in inference.get("premises") or [])
        origin = f"inferred by {inference.get('rule')} from {refs}"
        return f"{text} (inferred)", quotes[0] if quotes else origin, bool(quotes)
    return text, quotes[0] if quotes else "", bool(quotes)


def _fact_attrs(attribute_id: str, quote: str, grounded: bool) -> str:
    title = f' title="{_e(quote)}"' if quote else ""
    return (
        f' data-attribute="{_e(attribute_id)}" data-grounded="{"true" if grounded else "false"}"'
        f"{title}"
    )


def _attribute_head(attribute: Attribute) -> str:
    return attribute.label + (f" ({attribute.unit})" if attribute.unit else "")


def render_mosaic(
    pack: ScopePack,
    scores_lines: Iterable[Mapping[str, Any]],
    export_lines: Iterable[Mapping[str, Any]],
    entity_href: Callable[[str], str] | None = None,
    heading: str | None = None,
    release: Mapping[str, str] | None = None,
    hidden: Collection[str] = (),
    flag_action: str | None = None,
    names: Mapping[str, tuple[str, str]] | None = None,
    unit_digest: str | None = None,
) -> str:
    """Return the mosaic page as one HTML string; production caller is ``landscape mosaic``.

    ``entity_href`` (FE-02) maps an entity id to a relative link for its row header; without it
    the output is unchanged from FE-01. ``heading`` (FE-03) adds an escaped ``<h2>`` line, e.g.
    the active segment filter; ``None`` leaves the output unchanged. ``release`` (FE-06) maps
    criterion id to its gate label: headers gain ``data-release`` (absent id: ``ungated``) and an
    experimental header a visible marker. Criteria in ``hidden`` get no header and no cells; a
    topic score cell that includes hidden criteria is marked (FE-07), values are not recomputed.
    The legend (XP-307) counts only the cells rendered. With ``flag_action`` (RD-00 / D-017 (3))
    every cell gains a report-an-issue form posting there; ``None`` leaves the output unchanged.
    A gated export row withheld by the publish gate renders as unverified with reason and origin.
    ``names`` (private review only) maps entity id to (display name, domain): row headers show the
    name and a site link; ids, slugs and ``data-entity`` stay numeric.
    CE-03: a pack with attributes gets a final "Facts" header group, one column per attribute
    (pack order), cells from the export rows' ``facts`` ("not stated" when absent); facts are not
    scored or counted in disclosure.
    ``unit_digest`` (UNIT-701) marks a page whose lines went through the unit-row rule.
    """
    scale = {s.id: (s.label, s.color) for s in pack.rubric.status_scale}
    cells: dict[tuple[str, str], Mapping[str, Any]] = {}
    facts: dict[str, Mapping[str, Any]] = {}
    for row in export_lines:
        cells[(str(row.get("entity_id")), str(row.get("criterion_id")))] = row
        if isinstance(row.get("facts"), Mapping):
            facts.setdefault(str(row.get("entity_id")), row["facts"])
    attributes = pack.attributes.attributes  # CE-03 fact columns: never scored or disclosed
    topics = pack.rubric.topics
    groups = {t.id: section_groups([c for c in t.criteria if c.id not in hidden]) for t in topics}
    shown = {t.id: [c for _, items in groups[t.id] for c in items] for t in topics}
    marks = {t.id: _hidden_mark(len(t.criteria) - len(shown[t.id])) for t in topics}
    sectioned = any(name is not None for g in groups.values() for name, _ in g)
    out = [
        "<!DOCTYPE html>",
        f'<html><head><meta charset="utf-8">{VIEWPORT}'
        + (page_marker(unit_digest) if unit_digest else ""),
        f"<title>Mosaic {_e(pack.scope.id)}</title>",
        f"<style>{_STYLE}{_WHY_STYLE}</style></head><body>",
        f"<h1>{_e(pack.scope.id)} {_e(pack.scope.version)}</h1>",
        *([f'<h2 class="filter">{_e(heading)}</h2>'] if heading is not None else []),
        "",  # the legend, known once every row is rendered
        f'<table><thead><tr><th rowspan="{3 if sectioned else 2}">entity</th>',
    ]
    legend_at = len(out) - 2
    counts: Counter[_Why] = Counter()
    for topic in topics:
        out.append(
            f'<th class="topic" colspan="{len(shown[topic.id]) + 1}"'
            f' data-topic="{_e(topic.id)}">{_e(topic.label)}</th>'
        )
    if attributes:
        out.append(
            f'<th class="facts" colspan="{len(attributes)}"'
            f' rowspan="{2 if sectioned else 1}">Facts</th>'
        )
    out.append("</tr><tr>")
    section_at: list[tuple[int, str, list[Criterion]]] = []
    if sectioned:  # CE-02: one heading per section, unsectioned criteria first
        for topic in topics:
            out.append('<th class="topic"></th>')
            for name, items in groups[topic.id]:
                if name is None:
                    out.append(f'<th class="section" colspan="{len(items)}"></th>')
                    continue
                out.append(f'<th class="section" colspan="{len(items)}" data-section="{_e(name)}"')
                section_at.append((len(out), name, items))
                out.append("")  # the section's disclosed n/N, known once every row is rendered
                out.append("</th>")
        out.append("</tr><tr>")
    rate_at: dict[str, int] = {}
    states: dict[str, Counter[str]] = {}
    for topic in topics:
        out.append('<th class="topic">score / coverage (scored/applicable)</th>')
        for c in shown[topic.id]:
            attr, mark = _release_mark(release, c.id)
            out.append(
                f'<th data-criterion="{_e(c.id)}"{attr} title="{_e(c.question)}">{_e(c.id)}{mark}'
            )
            rate_at[c.id] = len(out)
            out.append("")  # the disclosure rate, known once every row is rendered
            out.append("</th>")
            states[c.id] = Counter()
    for a in attributes:
        out.append(f'<th data-attribute="{_e(a.id)}">{_e(_attribute_head(a))}</th>')
    out.append("</tr></thead><tbody>")
    for line in scores_lines:
        entity = str(line.get("entity_id"))
        by_topic = {str(t.get("topic_id")): t for t in line.get("topics") or []}
        head = _e(names[entity][0]) if names and entity in names else _e(entity)
        if entity_href is not None:
            head = f'<a href="{_e(entity_href(entity))}">{head}</a>'
        head += _site_link(names, entity)
        out.append(f'<tr data-entity="{_e(entity)}"><th>{head}')
        head_at = len(out)
        out.append("")  # the row's disclosure count, known once its cells are rendered
        row_states: Counter[str] = Counter()
        for topic in topics:
            ts = by_topic.get(topic.id, {})
            attrs, mark = marks[topic.id]
            out.append(
                f'<td class="topic"{attrs}>{_ratio(ts.get("score"))} / '
                f"{_ratio(ts.get('coverage'))}{_counts(ts)}{mark}</td>"
            )
            for c in shown[topic.id]:
                row_or_none = cells.get((entity, c.id))
                why = _why(line, topic, c, row_or_none)
                counts[why] += 1
                state = _state(why, row_or_none)
                states[c.id][state] += 1
                row_states[state] += 1
                flag = "" if flag_action is None else flag_form(flag_action, entity, c.id)
                out.append(_cell(row_or_none, scale, why, state, flag))
        for a in attributes:
            text, quote, grounded = _fact(facts.get(entity), a.id)
            out.append(f"<td{_fact_attrs(a.id, quote, grounded)}>{_e(text)}</td>")
        out[head_at] = f'<br><span class="why"{_disclosed_attrs(row_states)}</span></th>'
        out.append("</tr>")
    out[legend_at] = _state_legend() + _legend(counts)
    for criterion_id, at in rate_at.items():
        out[at] = _rate_header(states[criterion_id])
    for at, name, items in section_at:
        out[at] = _section_head(name, sum((states[c.id] for c in items), Counter()))
    out.append("</tbody></table></body></html>\n")
    return "\n".join(out)


def knowable_only(
    pack: ScopePack,
    score_rows: Iterable[Mapping[str, Any]],
    export_rows: Iterable[Mapping[str, Any]],
    hidden: Collection[str] = (),
) -> tuple[ScopePack, frozenset[str], Knowable]:
    """'Op r545 knowable only': (pack without unknowable fact columns, hidden + unknowable
    criterion ids, the split). In-scope entities are the ``score_rows`` neither ``out_of_scope``
    nor ``insufficient_text`` (SC-06: too little text to decide is not in scope);
    recomputed on every render, nothing stored. Hidden criteria and their disclosure n/N go
    together, so excluded columns also leave the row and section counts."""
    entities = {
        str(r.get("entity_id"))
        for r in score_rows
        if r.get("entity_status") not in (STATUS_OUT_OF_SCOPE, STATUS_INSUFFICIENT_TEXT)
    }
    criteria = [c.id for t in pack.rubric.topics for c in t.criteria if c.id not in hidden]
    attributes = pack.attributes.attributes
    split = knowable_columns(criteria, [a.id for a in attributes], export_rows, entities)
    keep = set(split.shown_attributes)
    pruned = pack.model_copy(
        update={
            "attributes": pack.attributes.model_copy(
                update={"attributes": [a for a in attributes if a.id in keep]}
            )
        }
    )
    return pruned, frozenset(hidden) | set(split.excluded_criteria), split


def filter_by_segments(
    scores_lines: Iterable[Mapping[str, Any]], segment_ids: Collection[str]
) -> Iterator[Mapping[str, Any]]:
    """Yield, in input order, scores lines whose ``segments`` list contains any of ``segment_ids``.

    Streaming (FE-03); a line without a ``segments`` list never matches.
    """
    wanted = set(segment_ids)
    for line in scores_lines:
        segments = line.get("segments")
        if isinstance(segments, list) and wanted.intersection(str(s) for s in segments):
            yield line


def filter_by_layers(
    scores_lines: Iterable[Mapping[str, Any]], layer_ids: Collection[str]
) -> Iterator[Mapping[str, Any]]:
    """Yield, in input order, scores lines whose ``layers`` list contains any of ``layer_ids``.

    Streaming (FE-04); a line without a ``layers`` list never matches.
    """
    wanted = set(layer_ids)
    for line in scores_lines:
        layers = line.get("layers")
        if isinstance(layers, list) and wanted.intersection(str(la) for la in layers):
            yield line


_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")


def _site_link(names: Mapping[str, tuple[str, str]] | None, entity: str) -> str:
    """A small link to the entity's site when ``names`` carries its domain, else empty."""
    if not names or entity not in names or not names[entity][1]:
        return ""
    domain = names[entity][1]
    return f' <a class="site" href="https://{_e(domain)}">{_e(domain)}</a>'


def entity_slug(entity_id: str) -> str:
    """Return a filename-safe, collision-resistant slug: ``[A-Za-z0-9_-]`` plus a short digest."""
    digest = hashlib.sha256(entity_id.encode("utf-8")).hexdigest()[:8]
    return f"{_UNSAFE.sub('_', entity_id)[:64]}-{digest}"


def _rfq_item(criterion: Criterion, row: Mapping[str, Any] | None) -> str:
    """One RFQ list entry (CE-01): the criterion question, plus its search receipt when exported."""
    receipt = (row or {}).get("receipt")
    text = receipt.get("text") if isinstance(receipt, Mapping) else None
    note = f'<br><span class="receipt">{_e(text)}</span>' if text else ""
    return f'<li data-criterion="{_e(criterion.id)}">{_e(criterion.question)}{note}</li>'


GENERATOR_MARKER = '<meta name="generator" content="landscape-mosaic">'
"""CAPMAP-582: stable marker on every mosaic-written entity page (``mosaic --refresh-own``)."""


def is_own_page(text: str) -> bool:
    """True when ``text`` is an entity page mosaic wrote itself (carries the generator marker)."""
    return GENERATOR_MARKER in text


def strip_marker(text: str) -> str:
    """Drop the generator marker so a derived page (capability map) is never refreshed."""
    return text.replace(GENERATOR_MARKER, "")


def render_entity_page(
    pack: ScopePack,
    scores_line: Mapping[str, Any],
    cells_for_entity: Mapping[str, Mapping[str, Any]],
    mosaic_href: str,
    hidden: Collection[str] = (),
    flag_action: str | None = None,
    names: Mapping[str, tuple[str, str]] | None = None,
    unit_digest: str | None = None,
) -> str:
    """Return one entity's page (FE-02): topic score/coverage, then every criterion in rubric order.

    ``cells_for_entity`` maps criterion id to its export line; a criterion without one is shown as
    a row that says why (XP-307). ``mosaic_href`` is the relative link back to the mosaic page.
    Criteria in ``hidden`` (FE-06 ``--hide-experimental``) are skipped. After the table, an RFQ
    list (CE-01) gives each ``not_stated`` criterion's question with its search receipt text.
    ``flag_action``, ``names`` and withheld rows are rendered as in :func:`render_mosaic`.
    CE-03: a pack with attributes adds a Facts table (value, grounded quote) after the criteria.
    ``unit_digest`` acts as in :func:`render_mosaic`; given only for a declared unit row.
    """
    scale = {s.id: (s.label, s.color) for s in pack.rubric.status_scale}
    entity = str(scores_line.get("entity_id"))
    by_topic = {str(t.get("topic_id")): t for t in scores_line.get("topics") or []}
    label = names[entity][0] if names and entity in names else entity
    out = [
        "<!DOCTYPE html>",
        f'<html><head><meta charset="utf-8">{VIEWPORT}{GENERATOR_MARKER}'
        + (page_marker(unit_digest) if unit_digest else ""),
        f"<title>Entity {_e(label)}</title>",
        f"<style>{_STYLE}{_WHY_STYLE}</style></head><body>",
        f'<p><a href="{_e(mosaic_href)}">back to mosaic</a></p>',
        f'<h1 data-entity="{_e(entity)}">{_e(label)}{_site_link(names, entity)}</h1>',
        "",  # the legend, known once every row is rendered
        "<table><thead><tr><th>topic</th><th>criterion</th><th>status</th><th>confidence</th>"
        "<th>rationale</th><th>evidence</th></tr></thead><tbody>",
    ]
    legend_at = len(out) - 2
    counts: Counter[_Why] = Counter()
    rfq: list[str] = []
    row_states: Counter[str] = Counter()
    section_fill: list[tuple[int, str, Counter[str]]] = []
    for topic in pack.rubric.topics:
        ts = by_topic.get(topic.id, {})
        attrs, mark = _hidden_mark(sum(1 for c in topic.criteria if c.id in hidden))
        out.append(
            f'<tr data-topic="{_e(topic.id)}"><th class="topic" colspan="6"{attrs}>'
            f"{_e(topic.label)}: {_ratio(ts.get('score'))} / {_ratio(ts.get('coverage'))}"
            f"{_counts(ts)}{mark}</th></tr>"
        )
        section_at: dict[str, int] = {}
        section_states: dict[str, Counter[str]] = {}
        for c in [c for _, items in section_groups(topic.criteria) for c in items]:
            if c.id in hidden:
                continue
            if c.section is not None and c.section not in section_at:  # CE-02 heading row
                out.append(f'<tr data-section="{_e(c.section)}"><th class="section" colspan="6"')
                section_at[c.section] = len(out)
                out.append("")  # the section's disclosed n/N, known once its rows are rendered
                out.append("</th></tr>")
                section_states[c.section] = Counter()
                section_fill.append((len(out) - 2, c.section, section_states[c.section]))
            row = cells_for_entity.get(c.id)
            why = _why(scores_line, topic, c, row)
            counts[why] += 1
            row_states[_state(why, row)] += 1
            if c.section is not None:
                section_states[c.section][_state(why, row)] += 1
            if _state(why, row) == NOT_STATED:
                rfq.append(_rfq_item(c, row))
            first = f'<td>{_e(topic.id)}</td><td title="{_e(c.question)}">{_e(c.id)}</td>'
            flag = "" if flag_action is None else flag_form(flag_action, entity, c.id)
            if row is None:
                out.append(
                    f'<tr data-criterion="{_e(c.id)}">{first}'
                    f"{_cell(None, scale, why, _state(why, None), flag)}"
                    "<td></td><td></td><td></td></tr>"
                )
                continue
            if why.kind == "withheld":
                out.append(
                    f'<tr data-criterion="{_e(c.id)}">{first}'
                    f'<td{_withheld_attrs(row)}{why.attrs} data-cell-state="{UNVERIFIED}">'
                    f'{UNVERIFIED}<br><span class="why">{_e(why.text)}</span>{flag}</td>'
                    f"<td>{_e(row.get('confidence'))}</td><td></td>"
                    f"<td>{_origin_html(row)}</td></tr>"
                )
                continue
            status = str(row.get("status"))
            label, color = scale.get(status, (status, ""))
            if color == "hatched":
                attrs = ' class="cell hatched"'
            else:
                attrs = (
                    f' class="cell" style="background:{_e(color)}"' if color else ' class="cell"'
                )
            evidence = "".join(
                f"<li><q>{_e(ev.get('quote'))}</q><br>{_link(ev.get('url'))}"
                f" <span>fetched {_e(ev.get('fetched_at'))}</span></li>"
                for ev in row.get("evidence") or []
            )
            note = f'<br><span class="why">{_e(why.text)}</span>' if why.text else ""
            register, reg_attrs = _register_bits(row)
            if register:
                note = f'<br><span class="register">{register}</span>'
            out.append(
                f'<tr data-criterion="{_e(c.id)}">{first}'
                f'<td{attrs} data-status="{_e(status)}" data-color="{_e(color)}"{why.attrs}'
                f' data-cell-state="{row_cell_state(row)}"{reg_attrs}>{_e(label)}{note}{flag}</td>'
                f"<td>{_e(row.get('confidence'))}</td><td>{_e(row.get('rationale'))}</td>"
                f"<td>{f'<ul>{evidence}</ul>' if evidence else ''}"
                f"{_published_origin(row)}</td></tr>"
            )
    for at, name, states in section_fill:
        out[at] = _section_head(name, states)
    out[legend_at] = _legend(counts) + f'\n<p class="disclosure"{_disclosed_attrs(row_states)}</p>'
    out.append("</tbody></table>")
    if pack.attributes.attributes:  # CE-03: facts, not judgements (no n/N, no RFQ)
        entity_facts = next(
            (r["facts"] for r in cells_for_entity.values() if isinstance(r.get("facts"), Mapping)),
            None,
        )
        out.append(
            '<section class="facts"><h2>Facts</h2><table><thead><tr><th>fact</th>'
            "<th>value</th><th>evidence</th></tr></thead><tbody>"
        )
        for a in pack.attributes.attributes:
            text, quote, grounded = _fact(entity_facts, a.id)
            ev = f"<q>{_e(quote)}</q>" if quote else ""
            out.append(
                f"<tr{_fact_attrs(a.id, quote, grounded)}><th>{_e(_attribute_head(a))}</th>"
                f"<td>{_e(text)}</td><td>{ev}</td></tr>"
            )
        out.append("</tbody></table></section>")
    if rfq:
        out += [
            f'<section class="rfq"><h2>Questions to ask (not publicly stated): {len(rfq)}</h2><ul>',
            *rfq,
            "</ul></section>",
        ]
    out.append("</body></html>\n")
    return "\n".join(out)
