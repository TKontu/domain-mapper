"""Static method page (FE-10): how a landscape was made, as one self-contained HTML file.

Sections in order: scope, statuses, rubric, evaluation, sources, pipeline, versions, limitations.
Everything comes from the scope pack and the optional inputs (gate report with its basis, ``export``
and ``offerings-export`` JSON Lines); fixed text is domain-neutral and states only what the engine
does. Nothing is recomputed. Source ``params`` are never rendered (they may hold URLs or keys). All
input text is HTML-escaped; there is no JavaScript, link or clock, so equal input gives equal bytes.
JSON Lines inputs are streamed into counters: memory grows with distinct version tuples only.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Final

from app.mosaic import _STYLE, _e
from core.assess import SILENT
from core.eval_thresholds import UNGATED, GateVerdict
from core.scope_pack import Criterion, ScopePack, Status

_METHOD_STYLE: Final = """
body{max-width:70em}
.swatch{display:inline-block;width:1.2em;height:1.2em;border:1px solid #999;vertical-align:middle}
"""

_NOT_RECORDED: Final = "not recorded"
_LABELS: Final = ("release", "experimental", UNGATED)

# A colour goes into a style attribute, so anything but a name or a hex code is shown as text only.
_COLOR: Final = re.compile(r"[A-Za-z]+|#[0-9A-Fa-f]{3,8}")

_STAGES: Final[tuple[tuple[str, str], ...]] = (
    ("Discover", "Collects candidate entities from the channels the scope pack selects."),
    ("Resolve entities", "Groups candidates that refer to the same entity."),
    ("Screen & classify", "Decides whether an entity is in scope and which segments it fits."),
    ("Crawl & snapshot", "Fetches public pages and stores an unchanged copy with its fetch time."),
    ("Parse & chunk", "Turns stored pages into text passages that keep their origin."),
    ("Index", "Prepares the passages for keyword and vector search."),
    (
        "Entity understanding and criterion assessment",
        "Describes what the entity is and offers, then judges each criterion from quoted passages.",
    ),
    ("Quantitative attributes", "Extracts typed facts such as numbers and dates, with evidence."),
    ("Claim verification", "Compares claims with authoritative sources where a criterion asks it."),
    ("Aggregate & score", "Combines statuses into topic scores with their coverage."),
    ("Qualitative synthesis", "Writes summaries from the assessments and attributes."),
    ("Publish", "Writes static pages and data exports."),
)
"""ARCHITECTURE.md §4 stage names in order, one neutral sentence each."""


@dataclass
class _ExportStats:
    """Counters over ``landscape export`` lines."""

    versions: Counter[tuple[str | None, ...]] = field(default_factory=Counter)
    total: int = 0
    silent: int = 0
    first: tuple[datetime, str] | None = None
    last: tuple[datetime, str] | None = None


@dataclass
class _OfferingStats:
    """Counters over ``landscape offerings-export`` lines."""

    versions: Counter[tuple[str | None, ...]] = field(default_factory=Counter)
    without_brief: int = 0


def _texts(line: Mapping[str, Any], keys: Sequence[str], what: str) -> tuple[str | None, ...]:
    """Return the string-or-null values of ``keys``; ``ValueError`` for a missing or other value."""
    values: list[str | None] = []
    for key in keys:
        if key not in line:
            raise ValueError(f"{what} line without {key!r}")
        value = line[key]
        if value is not None and not isinstance(value, str):
            raise ValueError(f"{what} line: {key!r} is not a string or null")
        values.append(value)
    return tuple(values)


def _read_export(lines: Iterable[Mapping[str, Any]]) -> _ExportStats:
    stats = _ExportStats()
    keys = ("rubric_version", "extractor_model", "verifier_model", "decided_by")
    for line in lines:
        stats.versions[_texts(line, keys, "export")] += 1
        status, created = _texts(line, ("status", "created_at"), "export")
        if status is None or created is None:
            raise ValueError("export line: 'status' and 'created_at' must not be null")
        stats.total += 1
        stats.silent += status == SILENT
        moment = datetime.fromisoformat(created)
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=UTC)
        stamp = (moment, created)
        stats.first = stamp if stats.first is None else min(stats.first, stamp)
        stats.last = stamp if stats.last is None else max(stats.last, stamp)
    return stats


def _read_offerings(lines: Iterable[Mapping[str, Any]]) -> _OfferingStats:
    stats = _OfferingStats()
    for line in lines:
        versions = _texts(line, ("model", "prompt_version"), "offerings")
        if "brief_id" not in line:
            raise ValueError("offerings line without 'brief_id'")
        if line["brief_id"] is None:
            stats.without_brief += 1
        else:
            stats.versions[versions] += 1
    return stats


def _table(head: Sequence[str], rows: Iterable[str]) -> str:
    cells = "".join(f"<th>{h}</th>" for h in head)
    return f"<table><thead><tr>{cells}</tr></thead><tbody>{''.join(rows)}</tbody></table>"


def _cells(*values: object) -> str:
    return "".join(f"<td>{_e(v)}</td>" for v in values)


def _or_missing(value: str | None) -> str:
    return _NOT_RECORDED if value is None else value


def _version_rows(counts: Mapping[tuple[str | None, ...], int], attribute: str) -> list[str]:
    """One row per version tuple, nulls first, independent of input order."""
    ordered = sorted(counts.items(), key=lambda kv: [(v is not None, v or "") for v in kv[0]])
    return [
        f'<tr data-{attribute}="{n}">{_cells(*map(_or_missing, key), n)}</tr>' for key, n in ordered
    ]


def _scope(pack: ScopePack) -> str:
    scope = pack.scope
    segments = (f"<tr>{_cells(s.id, s.label, s.definition)}</tr>" for s in scope.segments)
    layers = (
        "<tr>"
        + _cells(la.label or la.id, ", ".join(la.countries), la.discovery_target, la.rubric_depth)
        + "</tr>"
        for la in scope.layers
    )
    return (
        f"<p>Id: {_e(scope.id)}</p><p>Title: {_e(scope.title)}</p>"
        f"<p>Version: {_e(scope.version)}</p>"
        f"<p>Purpose: {_e(scope.purpose or 'not declared')}</p>"
        f"<p>Perspective: {_e(scope.perspective)}</p>"
        f"<h3>Segments</h3>{_table(('id', 'label', 'definition'), segments)}<h3>Layers</h3>"
        f"{_table(('layer', 'countries', 'discovery target', 'rubric depth'), layers)}"
    )


def _swatch(color: str) -> str:
    if color == "hatched":
        return '<span class="swatch hatched"></span> '
    if _COLOR.fullmatch(color):
        return f'<span class="swatch" style="background:{color}"></span> '
    return ""


def _status_row(status: Status) -> str:
    value = "no value" if status.value is None else f"{status.value:g}"
    return (
        f'<tr data-status="{_e(status.id)}">{_cells(status.id, status.label, value)}'
        f"<td>{_swatch(status.color)}<span>{_e(status.color)}</span></td></tr>"
    )


def _statuses(pack: ScopePack) -> str:
    rows = (_status_row(s) for s in pack.rubric.status_scale)
    return (
        _table(("id", "label", "value", "colour"), rows)
        + f"<p>The status <code>{SILENT}</code> means that no evidence was found that the engine"
        " could accept. It is not evidence of absence.</p>"
        "<p>A topic score is the mean of the status values over the criteria that apply to the"
        " entity and whose status has a value; a status without a value, normally including"
        f" <code>{SILENT}</code>, is left out of the mean. The score is shown with its coverage:"
        " the share of applicable criteria with at least one grounded quote, that is, a quote"
        " found in the stored source text. A criterion that was not assessed still counts as"
        " applicable. One with the status <code>na</code> without a value does not.</p>"
    )


def _criterion(
    criterion: Criterion, pack: ScopePack, segments: Mapping[str, str], label: str
) -> str:
    definitions = "".join(
        f'<li data-status="{_e(s.id)}"><b>{_e(s.label)}</b>: {_e(criterion.statuses[s.id])}</li>'
        for s in pack.rubric.status_scale
        if s.id in criterion.statuses
    )
    required = "none"
    if criterion.requires:
        required = (
            f"{', '.join(criterion.requires)} (accepted relations: {', '.join(criterion.delivery)})"
        )
    return (
        f'<div data-criterion="{_e(criterion.id)}"><h4>{_e(criterion.id)}</h4>'
        f"<p>{_e(criterion.question)}</p>"
        f"<p>Applies to: {_e(', '.join(segments[s] for s in criterion.applies_to))}</p>"
        f"<ul>{definitions}</ul>"
        f"<p>Minimum evidence items: {criterion.evidence_min}</p>"
        f"<p>Core criterion: {'yes' if criterion.core else 'no'}</p>"
        f"<p>Required offerings: {_e(required)}</p>"
        f"<p>Release label: {_e(label)}</p></div>"
    )


def _rubric(pack: ScopePack, labels: Mapping[str, str]) -> str:
    segments = {s.id: s.label for s in pack.scope.segments}
    out: list[str] = []
    for topic in pack.rubric.topics:
        limit = ", ".join(segments[s] for s in topic.segments) or "all segments"
        out.append(f'<h3 data-topic="{_e(topic.id)}">{_e(topic.label)}</h3>')
        out.append(f"<p>Topic covers: {_e(limit)}</p>")
        out.extend(_criterion(c, pack, segments, labels[c.id]) for c in topic.criteria)
    if pack.rubric.offerings:
        rows = (
            f'<tr data-offering="{_e(o.id)}">{_cells(o.id, o.label, o.definition)}</tr>'
            for o in pack.rubric.offerings
        )
        out.append(f"<h3>Offerings</h3>{_table(('id', 'label', 'definition'), rows)}")
    return "\n".join(out)


def _evaluation(gate: GateVerdict | None, basis: str | None, labels: Mapping[str, str]) -> str:
    if gate is None:
        return "<p>No evaluation report was supplied, so no criterion is shown as released.</p>"
    counts = Counter(labels.values())
    totals = (f'<tr><td>{n}</td><td data-count="{n}">{counts[n]}</td></tr>' for n in _LABELS)
    rows = (
        f'<tr data-release="{_e(label)}">'
        f"{_cells(cid, label, '; '.join(gate.reasons.get(cid, ())) or 'none given')}</tr>"
        for cid, label in labels.items()
    )
    undeclared = sum(cid not in labels for cid in gate.labels)
    return (
        f"<p>Overall verdict: {_e(gate.overall)} (over all criteria in the report)</p>"
        f"<p>Basis of the reference labels: {_e(basis)}</p>"
        "<p>release: met every threshold checked. experimental: missed at least one."
        f" {UNGATED}: not in the report.</p>"
        f"{_table(('label', 'criteria'), totals)}"
        f"{_table(('criterion', 'label', 'reasons'), rows)}"
        f'<p data-undeclared="{undeclared}">Report criteria left out because the pack does not'
        f" declare them: {undeclared}</p>"
    )


def _sources(pack: ScopePack) -> str:
    if not pack.sources.sources:
        return "<p>No source catalogue</p>"
    rows = (
        f'<tr data-source="{_e(s.id)}">'
        + _cells(
            s.id,
            s.role,
            s.adapter,
            ", ".join(s.countries) or _NOT_RECORDED,
            _or_missing(s.access),
            _or_missing(s.licence),
        )
        + "</tr>"
        for s in pack.sources.sources
    )
    return _table(("id", "role", "adapter", "countries", "access", "licence"), rows)


def _pipeline() -> str:
    stages = "".join(f"<li><b>{_e(name)}</b>: {_e(text)}</li>" for name, text in _STAGES)
    return (
        "<p>This list describes the engine's design, not which stages ran for this data.</p>"
        f"<ol>{stages}</ol>"
    )


def _versions(pack: ScopePack, export: _ExportStats | None, offers: _OfferingStats | None) -> str:
    # The assess stage stores the pack version (scope.yaml) as an assessment's rubric_version.
    effective = pack.scope.version
    out = [
        f"<p>Pack version: {_e(effective)}</p>",
        f"<p>Rubric version: {_e(_or_missing(pack.rubric.version))}</p>",
        "<p>Assessments carry the pack version as their rubric version.</p>",
        "<h3>Assessments</h3>",
    ]
    if export is None:
        out.append("<p>No assessment export was supplied.</p>")
    else:
        head = ("rubric version", "extractor model", "verifier model", "decided by", "assessments")
        out.append(_table(head, _version_rows(export.versions, "assessments")))
        for name, stamp in (("First", export.first), ("Last", export.last)):
            out.append(f"<p>{name} assessment: {_e(stamp[1] if stamp else _NOT_RECORDED)}</p>")
        other = sum(n for key, n in export.versions.items() if key[0] != effective)
        if other:
            out.append(
                f'<p data-other-rubric="{other}">{other} of {export.total} assessments were not'
                f" made with the pack version described on this page ({_e(effective)}); their"
                " criteria and definitions may differ from those shown here.</p>"
            )
    out.append("<h3>Offering inventories</h3>")
    if offers is None:
        out.append("<p>No offerings export was supplied.</p>")
    else:
        rows = _version_rows(offers.versions, "entities")
        out.append(_table(("model", "prompt version", "inventoried entities"), rows))
        out.append(
            f'<p data-without-brief="{offers.without_brief}">Entities without a brief, so not'
            f" inventoried: {offers.without_brief}</p>"
        )
    return "\n".join(out)


def _limitations(
    pack: ScopePack,
    labels: Mapping[str, str],
    gate: GateVerdict | None,
    export: _ExportStats | None,
    offers: _OfferingStats | None,
) -> str:
    items = [
        "<li>Statuses are automated judgments by language models unless the versions section"
        " shows another decision maker. They can be wrong.</li>",
        "<li>Evidence comes from sources as they were when fetched. Later changes are not"
        " reflected.</li>",
        f"<li>A <code>{SILENT}</code> status is not evidence of absence.</li>",
        "<li>Coverage differs by entity, so scores of two entities may rest on different"
        " criteria.</li>",
        "<li>Assessment prompt versions are not stored with assessments, so this page cannot say"
        " which prompts produced them.</li>",
    ]
    partial = [
        f"{la.label or la.id} ({la.discovery_target})"
        for la in pack.scope.layers
        if la.discovery_target != "exhaustive"
    ]
    if partial:
        items.append(
            f'<li data-layers="{len(partial)}">Discovery does not aim to find every entity in'
            f" these layers: {_e(', '.join(partial))}.</li>"
        )
    counts = Counter(labels.values())
    experimental, ungated = counts["experimental"], counts[UNGATED]
    if experimental or ungated:
        items.append(
            f'<li data-experimental="{experimental}" data-ungated="{ungated}">Of {len(labels)}'
            f" criteria, {experimental} are experimental and {ungated} are ungated.</li>"
        )
    for name, value in (
        ("evaluation report", gate),
        ("assessment export", export),
        ("offerings export", offers),
    ):
        if value is None:
            items.append(f"<li>No {name} was supplied for this page.</li>")
    if export is not None and export.total:
        share = f"{100 * export.silent / export.total:.1f}%"
        items.append(
            f'<li data-silent="{export.silent}">{export.silent} of {export.total} assessments'
            f" ({share}) are <code>{SILENT}</code>.</li>"
        )
    return f"<ul>{''.join(items)}</ul>"


def render_method(
    pack: ScopePack,
    *,
    gate: GateVerdict | None = None,
    basis: str | None = None,
    export: Iterable[Mapping[str, Any]] | None = None,
    offerings: Iterable[Mapping[str, Any]] | None = None,
) -> str:
    """Return the method page as one HTML string; production caller is ``landscape method``.

    ``basis`` says who built the reference labels behind ``gate``; the caller requires it with a
    report. A pack criterion absent from the report, or every one without a report, is ``ungated``.
    Raises ``ValueError`` for a malformed ``export`` or ``offerings`` line.
    """
    exported = None if export is None else _read_export(export)
    offers = None if offerings is None else _read_offerings(offerings)
    given: Mapping[str, str] = {} if gate is None else gate.labels
    labels = {c.id: given.get(c.id, UNGATED) for t in pack.rubric.topics for c in t.criteria}
    sections = (
        ("scope", "Scope", _scope(pack)),
        ("statuses", "Status scale", _statuses(pack)),
        ("rubric", "Rubric", _rubric(pack, labels)),
        ("evaluation", "Evaluation", _evaluation(gate, basis, labels)),
        ("sources", "Sources", _sources(pack)),
        ("pipeline", "Pipeline", _pipeline()),
        ("versions", "Versions", _versions(pack, exported, offers)),
        ("limitations", "Limitations", _limitations(pack, labels, gate, exported, offers)),
    )
    body = "\n".join(
        f'<section id="{name}"><h2>{title}</h2>\n{text}\n</section>'
        for name, title, text in sections
    )
    return (
        '<!DOCTYPE html>\n<html><head><meta charset="utf-8">\n'
        f"<title>Method {_e(pack.scope.id)}</title>\n"
        f"<style>{_STYLE}{_METHOD_STYLE}</style></head><body>\n"
        f"<h1>{_e(pack.scope.id)} {_e(pack.scope.version)}: method</h1>\n"
        f"{body}\n</body></html>\n"
    )
