#!/usr/bin/env python3
"""Render domain-neutral inline-SVG devlog metrics and update devlog HTML (DEVLOG-743).

Offline, stdlib-only generator producing two top-of-page inline-SVG panels:
1. North Star verified grounded map-cell fill % vs target bar (overall + core slices).
2. ``todo.md`` backlog health (open, closed, total, added vs closed per period).
"""

from __future__ import annotations

import argparse
import html as html_lib
import json
import math
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

METRICS_START = "<!-- DEVLOG_METRICS_START -->"
METRICS_END = "<!-- DEVLOG_METRICS_END -->"

_CHECKBOX_RE = re.compile(r"^\s*[-*]\s+\[([ xX])\]\s+(.+?)\s*$")
_FENCE_RE = re.compile(r"^\s*(```|~~~)")
_BOLD_ID_RE = re.compile(r"^\*\*([A-Z][A-Z0-9]*-[A-Z0-9-]+)\*\*")
_ARTICLE_RE = re.compile(r"<article(?:\s|>)", re.IGNORECASE)
_MAIN_CLOSE_RE = re.compile(r"</main\s*>", re.IGNORECASE)

SnapshotReader = Callable[[Path, str, int], Sequence[tuple[str, str]]]


@dataclass(frozen=True)
class NorthStarCoverage:
    entities_total: int
    core_entities: int
    entities_with_known_cell: int


@dataclass(frozen=True)
class NorthStarSlice:
    id: str
    label: str
    filled: int
    total: int
    entities: int
    source_ref: str

    @property
    def pct(self) -> float:
        return (100.0 * self.filled) / self.total


@dataclass(frozen=True)
class NorthStarData:
    metric: str
    target_pct: float
    basis: str
    updated: str
    coverage: NorthStarCoverage
    slices: tuple[NorthStarSlice, ...]


@dataclass(frozen=True)
class TodoCounts:
    open: int
    closed: int
    total: int


@dataclass(frozen=True)
class PeriodDelta:
    period: str
    open: int
    closed: int
    total: int
    added: int
    newly_closed: int


def _require_nonempty_str(obj: dict[str, object], key: str, ctx: str) -> str:
    val = obj.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"{ctx}: '{key}' must be a non-empty string")
    return val.strip()


def _require_int(obj: dict[str, object], key: str, ctx: str) -> int:
    val = obj.get(key)
    if isinstance(val, bool) or not isinstance(val, int):
        raise ValueError(f"{ctx}: '{key}' must be an integer")
    return val


def _require_number(obj: dict[str, object], key: str, ctx: str) -> float:
    val = obj.get(key)
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"{ctx}: '{key}' must be a number")
    num = float(val)
    if not math.isfinite(num):
        raise ValueError(f"{ctx}: '{key}' must be finite")
    return num


def load_north_star(path: Path) -> NorthStarData:
    """Load and strictly validate North Star aggregate metrics JSON."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("north-star.json root must be an object")

    metric = _require_nonempty_str(raw, "metric", "north-star")
    target_pct = _require_number(raw, "target_pct", "north-star")
    if target_pct <= 0 or target_pct > 100:
        raise ValueError(f"north-star: 'target_pct' must be in (0, 100], got {target_pct}")
    basis = _require_nonempty_str(raw, "basis", "north-star")
    updated = _require_nonempty_str(raw, "updated", "north-star")

    cov_raw = raw.get("coverage")
    if not isinstance(cov_raw, dict):
        raise ValueError("north-star: 'coverage' must be an object")
    entities_total = _require_int(cov_raw, "entities_total", "coverage")
    core_entities = _require_int(cov_raw, "core_entities", "coverage")
    entities_with_known_cell = _require_int(cov_raw, "entities_with_known_cell", "coverage")
    if entities_total <= 0:
        raise ValueError("coverage: 'entities_total' must be > 0")
    if core_entities < 0 or core_entities > entities_total:
        raise ValueError("coverage: 'core_entities' must be in [0, entities_total]")
    if entities_with_known_cell < 0 or entities_with_known_cell > entities_total:
        raise ValueError("coverage: 'entities_with_known_cell' must be in [0, entities_total]")

    slices_raw = raw.get("slices")
    if not isinstance(slices_raw, list) or not slices_raw:
        raise ValueError("north-star: 'slices' must be a non-empty list")

    slices: list[NorthStarSlice] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(slices_raw):
        ctx = f"slices[{idx}]"
        if not isinstance(item, dict):
            raise ValueError(f"{ctx} must be an object")
        sid = _require_nonempty_str(item, "id", ctx)
        if sid in seen_ids:
            raise ValueError(f"{ctx}: duplicate slice id '{sid}'")
        seen_ids.add(sid)
        label = _require_nonempty_str(item, "label", ctx)
        filled = _require_int(item, "filled", ctx)
        total = _require_int(item, "total", ctx)
        entities = _require_int(item, "entities", ctx)
        source_ref = _require_nonempty_str(item, "source_ref", ctx)
        if filled < 0:
            raise ValueError(f"{ctx}: 'filled' must be >= 0")
        if total <= 0:
            raise ValueError(f"{ctx}: 'total' must be > 0")
        if filled > total:
            raise ValueError(f"{ctx}: 'filled' ({filled}) cannot exceed 'total' ({total})")
        if entities <= 0:
            raise ValueError(f"{ctx}: 'entities' must be > 0")
        slices.append(
            NorthStarSlice(
                id=sid,
                label=label,
                filled=filled,
                total=total,
                entities=entities,
                source_ref=source_ref,
            )
        )

    return NorthStarData(
        metric=metric,
        target_pct=target_pct,
        basis=basis,
        updated=updated,
        coverage=NorthStarCoverage(
            entities_total=entities_total,
            core_entities=core_entities,
            entities_with_known_cell=entities_with_known_cell,
        ),
        slices=tuple(slices),
    )


def _extract_item_key(body: str) -> str:
    match = _BOLD_ID_RE.match(body)
    if match:
        return match.group(1)
    cleaned = body.split("✔", 1)[0]
    cleaned = re.sub(r"\s+", " ", cleaned).strip().lower()
    return cleaned[:80]


def parse_todo_items(markdown: str) -> dict[str, bool]:
    """Return mapping of stable checklist item key -> closed bool."""
    items: dict[str, bool] = {}
    in_fence = False
    for line in markdown.splitlines():
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = _CHECKBOX_RE.match(line)
        if not match:
            continue
        closed = match.group(1).lower() == "x"
        base_key = _extract_item_key(match.group(2))
        key = base_key
        suffix = 2
        while key in items:
            key = f"{base_key}#{suffix}"
            suffix += 1
        items[key] = closed
    return items


def parse_todo_counts(markdown: str) -> TodoCounts:
    """Count open, closed, and total Markdown checklist items."""
    items = parse_todo_items(markdown)
    closed = sum(1 for is_closed in items.values() if is_closed)
    total = len(items)
    return TodoCounts(open=total - closed, closed=closed, total=total)


def _read_git_todo_snapshots(
    repo: Path,
    todo_rel: str,
    max_snapshots: int,
) -> list[tuple[str, str]]:
    """Read up to max_snapshots daily (YYYY-MM-DD, markdown) snapshots from git log."""
    env = dict(os.environ)
    env["TZ"] = "UTC"
    proc = subprocess.run(
        ["git", "-C", str(repo), "log", "--format=%cs %H", "--", todo_rel],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        return []

    day_commits: list[tuple[str, str]] = []
    seen_days: set[str] = set()
    for line in proc.stdout.splitlines():
        parts = line.strip().split()
        if len(parts) != 2:
            continue
        day, sha = parts
        if day in seen_days:
            continue
        seen_days.add(day)
        day_commits.append((day, sha))
        if len(day_commits) >= max_snapshots:
            break

    day_commits.reverse()
    snapshots: list[tuple[str, str]] = []
    for day, sha in day_commits:
        show = subprocess.run(
            ["git", "-C", str(repo), "show", f"{sha}:{todo_rel}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if show.returncode == 0:
            snapshots.append((day, show.stdout))
    return snapshots


def collect_todo_history(
    repo: Path,
    *,
    todo_rel: str = "todo.md",
    max_periods: int = 10,
    snapshot_reader: SnapshotReader | None = None,
) -> list[PeriodDelta]:
    """Compute per-period open/closed/total/added/newly_closed deltas from todo history."""
    if max_periods < 1:
        raise ValueError("max_periods must be >= 1")
    reader = snapshot_reader or _read_git_todo_snapshots
    snapshots = list(reader(repo, todo_rel, max_periods + 1))
    if not snapshots:
        return []

    if len(snapshots) > max_periods:
        snapshots = snapshots[-(max_periods + 1) :]
        prev_items = parse_todo_items(snapshots[0][1])
        target_snapshots = snapshots[1:]
        has_baseline = True
    else:
        prev_items = {}
        target_snapshots = snapshots
        has_baseline = False

    deltas: list[PeriodDelta] = []
    for idx, (period, content) in enumerate(target_snapshots):
        curr_items = parse_todo_items(content)
        closed = sum(1 for is_closed in curr_items.values() if is_closed)
        total = len(curr_items)
        open_count = total - closed
        if idx == 0 and not has_baseline:
            added = 0
            newly_closed = 0
        else:
            added = sum(1 for key in curr_items if key not in prev_items)
            newly_closed = sum(
                1 for key, is_closed in curr_items.items() if is_closed and not prev_items.get(key)
            )
        deltas.append(
            PeriodDelta(
                period=period,
                open=open_count,
                closed=closed,
                total=total,
                added=added,
                newly_closed=newly_closed,
            )
        )
        prev_items = curr_items
    return deltas


def _esc(text: str) -> str:
    return html_lib.escape(text, quote=True)


def _wrap_text(text: str, width: int = 92) -> list[str]:
    words = text.split()
    lines: list[str] = []
    curr = ""
    for word in words:
        candidate = f"{curr} {word}".strip()
        if len(candidate) <= width or not curr:
            curr = candidate
        else:
            lines.append(curr)
            curr = word
    if curr:
        lines.append(curr)
    return lines or [""]


def render_north_star_svg(data: NorthStarData) -> str:
    """Render accessible inline SVG for North Star map-cell fill % vs target bar."""
    width = 680
    left_x = 186
    bar_w = 340
    top_y = 44
    row_h = 34
    bar_h = 18
    bars_h = len(data.slices) * row_h
    axis_y = top_y + bars_h + 14
    cov_y = axis_y + 24
    basis_lines = _wrap_text(f"Basis: {data.basis}", width=92)
    height = cov_y + 18 + (len(basis_lines) * 15) + 10

    target_x = left_x + (bar_w * data.target_pct / 100.0)
    target_label = f"{data.target_pct:g}% target"
    aria = (
        f"{data.metric} vs {data.target_pct:g}% target; "
        f"{data.coverage.entities_with_known_cell} of {data.coverage.entities_total} "
        f"entities with at least one known cell"
    )

    parts = [
        f'<svg role="img" aria-label="{_esc(aria)}" viewBox="0 0 {width} {height}" '
        f'width="100%" class="dm-svg">',
        f"  <title>{_esc(data.metric)}</title>",
        f'  <text x="12" y="22" class="dm-svg-title" font-size="13" font-weight="600" '
        f'fill="var(--dm-fg, currentColor)">{_esc(data.metric)} vs {data.target_pct:g}% bar</text>',
        f'  <text x="{target_x:.1f}" y="36" text-anchor="middle" font-size="11" font-weight="600" '
        f'fill="var(--dm-target, #dc2626)">{_esc(target_label)}</text>',
    ]

    for idx, sl in enumerate(data.slices):
        y = top_y + idx * row_h
        fill_w = max(0.0, min(bar_w, bar_w * sl.pct / 100.0))
        bar_color = (
            "var(--dm-bar-core, #0f766e)" if "core" in sl.id.lower() else "var(--dm-bar, #2563eb)"
        )
        val_label = f"{sl.pct:.1f}% ({sl.filled:,}/{sl.total:,})"
        parts.extend(
            [
                f'  <text x="{left_x - 10}" y="{y + 13}" text-anchor="end" font-size="12" '
                f'fill="var(--dm-fg, currentColor)">{_esc(sl.label)}</text>',
                f'  <rect x="{left_x}" y="{y}" width="{bar_w}" height="{bar_h}" rx="3" '
                f'fill="var(--dm-track, rgba(127, 127, 127, 0.18))"/>',
                f'  <rect x="{left_x}" y="{y}" width="{fill_w:.1f}" height="{bar_h}" rx="3" '
                f'fill="{bar_color}"/>',
                f'  <text x="{left_x + bar_w + 10}" y="{y + 13}" font-size="12" '
                f'fill="var(--dm-fg, currentColor)">{_esc(val_label)}</text>',
            ]
        )

    parts.append(
        f'  <line x1="{target_x:.1f}" y1="{top_y - 4}" x2="{target_x:.1f}" '
        f'y2="{top_y + bars_h - 8}" stroke="var(--dm-target, #dc2626)" '
        f'stroke-width="2" stroke-dasharray="4 3"/>'
    )

    for tick in (0, 25, 50, 75, 100):
        tx = left_x + (bar_w * tick / 100.0)
        parts.append(
            f'  <text x="{tx:.1f}" y="{axis_y}" text-anchor="middle" font-size="10" '
            f'fill="var(--dm-muted, #57606a)">{tick}%</text>'
        )

    cov_text = (
        f"Coverage: {data.coverage.entities_with_known_cell}/{data.coverage.entities_total} "
        f"entities with >=1 known cell ({data.coverage.core_entities} core entities)"
    )
    parts.append(
        f'  <text x="12" y="{cov_y}" font-size="11" fill="var(--dm-fg, currentColor)">'
        f"{_esc(cov_text)}</text>"
    )
    for idx, line in enumerate(basis_lines):
        by = cov_y + 16 + idx * 15
        parts.append(
            f'  <text x="12" y="{by}" font-size="10.5" fill="var(--dm-muted, #57606a)">'
            f"{_esc(line)}</text>"
        )

    parts.append("</svg>")
    return "\n".join(parts)


def render_backlog_svg(current: TodoCounts, history: Sequence[PeriodDelta]) -> str:
    """Render accessible inline SVG for todo.md backlog health and period deltas."""
    width = 680
    height = 248
    closed_pct = (100.0 * current.closed / current.total) if current.total > 0 else 0.0
    summary = (
        f"todo.md backlog: {current.open} open · {current.closed} closed · "
        f"{current.total} total ({closed_pct:.1f}% closed)"
    )
    aria = (
        f"Backlog health: {current.open} open, {current.closed} closed, "
        f"{current.total} total across {len(history)} recent periods"
    )

    bar_x = 12
    bar_y = 34
    bar_w = width - 24
    bar_h = 12
    closed_w = (bar_w * current.closed / current.total) if current.total > 0 else 0.0

    parts = [
        f'<svg role="img" aria-label="{_esc(aria)}" viewBox="0 0 {width} {height}" '
        f'width="100%" class="dm-svg">',
        "  <title>Backlog health (todo.md)</title>",
        f'  <text x="12" y="22" font-size="13" font-weight="600" '
        f'fill="var(--dm-fg, currentColor)">{_esc(summary)}</text>',
        f'  <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="3" '
        f'fill="var(--dm-track, rgba(127, 127, 127, 0.18))"/>',
        f'  <rect x="{bar_x}" y="{bar_y}" width="{closed_w:.1f}" height="{bar_h}" rx="3" '
        f'fill="var(--dm-closed, #16a34a)"/>',
        '  <text x="12" y="68" font-size="11.5" font-weight="600" '
        'fill="var(--dm-fg, currentColor)">Added vs closed per period</text>',
        '  <rect x="526" y="58" width="10" height="10" rx="2" fill="var(--dm-added, #d97706)"/>',
        '  <text x="540" y="67" font-size="11" fill="var(--dm-muted, #57606a)">Added</text>',
        '  <rect x="596" y="58" width="10" height="10" rx="2" fill="var(--dm-closed, #16a34a)"/>',
        '  <text x="610" y="67" font-size="11" fill="var(--dm-muted, #57606a)">Closed</text>',
    ]

    chart_left = 40
    chart_right = width - 16
    chart_top = 84
    chart_bottom = 206
    chart_h = chart_bottom - chart_top
    chart_w = chart_right - chart_left

    parts.append(
        f'  <line x1="{chart_left}" y1="{chart_bottom}" x2="{chart_right}" y2="{chart_bottom}" '
        f'stroke="var(--dm-border, rgba(127, 127, 127, 0.4))" stroke-width="1"/>'
    )

    if not history:
        parts.append(
            f'  <text x="{width / 2:.1f}" y="{chart_top + chart_h / 2:.1f}" text-anchor="middle" '
            f'font-size="12" fill="var(--dm-muted, #57606a)">'
            f"No multi-period history available</text>"
        )
    else:
        max_val = max(max(d.added, d.newly_closed) for d in history)
        scale_max = max(max_val, 1)
        parts.extend(
            [
                f'  <text x="{chart_left - 6}" y="{chart_top + 4}" text-anchor="end" '
                f'font-size="10" fill="var(--dm-muted, #57606a)">{scale_max}</text>',
                f'  <text x="{chart_left - 6}" y="{chart_bottom}" text-anchor="end" '
                f'font-size="10" fill="var(--dm-muted, #57606a)">0</text>',
            ]
        )

        slot_w = chart_w / len(history)
        single_w = max(8.0, min(22.0, slot_w * 0.34))
        gap = 3.0
        for idx, delta in enumerate(history):
            cx = chart_left + slot_w * (idx + 0.5)
            add_h = (chart_h * delta.added) / scale_max
            cls_h = (chart_h * delta.newly_closed) / scale_max
            add_x = cx - single_w - (gap / 2.0)
            cls_x = cx + (gap / 2.0)
            add_y = chart_bottom - add_h
            cls_y = chart_bottom - cls_h

            parts.append(
                f'  <rect x="{add_x:.1f}" y="{add_y:.1f}" width="{single_w:.1f}" '
                f'height="{add_h:.1f}" rx="2" fill="var(--dm-added, #d97706)"/>'
            )
            parts.append(
                f'  <rect x="{cls_x:.1f}" y="{cls_y:.1f}" width="{single_w:.1f}" '
                f'height="{cls_h:.1f}" rx="2" fill="var(--dm-closed, #16a34a)"/>'
            )
            if delta.added > 0:
                parts.append(
                    f'  <text x="{add_x + single_w / 2:.1f}" y="{add_y - 3:.1f}" '
                    f'text-anchor="middle" font-size="9.5" fill="var(--dm-fg, currentColor)">'
                    f"{delta.added}</text>"
                )
            if delta.newly_closed > 0:
                parts.append(
                    f'  <text x="{cls_x + single_w / 2:.1f}" y="{cls_y - 3:.1f}" '
                    f'text-anchor="middle" font-size="9.5" fill="var(--dm-fg, currentColor)">'
                    f"{delta.newly_closed}</text>"
                )
            short_period = delta.period[5:] if len(delta.period) == 10 else delta.period
            parts.append(
                f'  <text x="{cx:.1f}" y="{chart_bottom + 16}" text-anchor="middle" '
                f'font-size="10" fill="var(--dm-muted, #57606a)">{_esc(short_period)}</text>'
            )

    parts.append("</svg>")
    return "\n".join(parts)


def render_metrics_section(
    north_star: NorthStarData,
    current: TodoCounts,
    history: Sequence[PeriodDelta],
    *,
    updated_utc: str | None = None,
) -> str:
    """Wrap both inline-SVG panels and headline summaries in marker-delimited HTML."""
    stamp = updated_utc or datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    lead = north_star.slices[0]
    core_slices = [s for s in north_star.slices if "core" in s.id.lower()]
    best_core = max(core_slices, key=lambda s: s.pct) if core_slices else lead
    period_added = sum(d.added for d in history)
    period_closed = sum(d.newly_closed for d in history)

    ns_svg = render_north_star_svg(north_star)
    backlog_svg = render_backlog_svg(current, history)

    style = """  <style>
    #devlog-metrics {
      --dm-fg: #1f2328;
      --dm-muted: #57606a;
      --dm-bg: #f6f8fa;
      --dm-border: #d0d7de;
      --dm-track: rgba(31, 35, 40, 0.12);
      --dm-bar: #2563eb;
      --dm-bar-core: #0f766e;
      --dm-target: #dc2626;
      --dm-added: #d97706;
      --dm-closed: #16a34a;
      margin: 1.5rem 0 2rem;
      display: grid;
      gap: 1rem;
    }
    @media (prefers-color-scheme: dark) {
      #devlog-metrics {
        --dm-fg: #e6edf3;
        --dm-muted: #9da7b3;
        --dm-bg: #161b22;
        --dm-border: #30363d;
        --dm-track: rgba(230, 237, 243, 0.16);
        --dm-bar: #60a5fa;
        --dm-bar-core: #2dd4bf;
        --dm-target: #f87171;
        --dm-added: #fbbf24;
        --dm-closed: #4ade80;
      }
    }
    #devlog-metrics .dm-panel {
      background: var(--dm-bg);
      border: 1px solid var(--dm-border);
      border-radius: 8px;
      padding: 0.9rem 1rem;
    }
    #devlog-metrics .dm-head {
      display: flex;
      justify-content: space-between;
      align-items: baseline;
      flex-wrap: wrap;
      gap: 0.5rem;
      margin: 0 0 0.5rem;
    }
    #devlog-metrics .dm-head h2 {
      font-size: 1.05rem;
      margin: 0;
    }
    #devlog-metrics .dm-meta {
      font-size: 0.85rem;
      color: var(--dm-muted);
      margin: 0 0 0.5rem;
    }
    #devlog-metrics .dm-svg {
      display: block;
      height: auto;
      max-width: 100%;
    }
  </style>"""

    ns_headline = (
        f"Overall {lead.pct:.1f}% ({lead.filled:,}/{lead.total:,}); "
        f"best core slice {best_core.pct:.1f}% ({best_core.filled:,}/{best_core.total:,}) "
        f"vs {north_star.target_pct:g}% bar · "
        f"coverage {north_star.coverage.entities_with_known_cell}/"
        f"{north_star.coverage.entities_total} entities."
    )
    backlog_headline = (
        f"{current.open} open, {current.closed} closed, {current.total} total; "
        f"last {len(history)} period(s): +{period_added} added, -{period_closed} closed."
    )

    return "\n".join(
        [
            METRICS_START,
            '<section id="devlog-metrics" aria-label="Project metrics">',
            style,
            '  <div class="dm-panel">',
            '    <div class="dm-head">',
            "      <h2>North Star: Map-Cell Fill</h2>",
            f'      <small class="dm-meta">Updated {_esc(stamp)}</small>',
            "    </div>",
            f'    <p class="dm-meta">{_esc(ns_headline)}</p>',
            ns_svg,
            "  </div>",
            '  <div class="dm-panel">',
            '    <div class="dm-head">',
            "      <h2>Backlog Health (<code>todo.md</code>)</h2>",
            '      <small class="dm-meta">D-003 neutral aggregates</small>',
            "    </div>",
            f'    <p class="dm-meta">{_esc(backlog_headline)}</p>',
            backlog_svg,
            "  </div>",
            "</section>",
            METRICS_END,
        ]
    )


def update_devlog_html(html: str, section: str) -> str:
    """Idempotently inject or replace the metrics section in a devlog HTML document."""
    start_idx = html.find(METRICS_START)
    end_idx = html.find(METRICS_END)
    if (start_idx != -1) != (end_idx != -1):
        raise ValueError("Unbalanced DEVLOG_METRICS markers in HTML")
    if start_idx != -1 and end_idx != -1:
        if end_idx < start_idx:
            raise ValueError("DEVLOG_METRICS_END precedes DEVLOG_METRICS_START in HTML")
        return html[:start_idx] + section.strip() + html[end_idx + len(METRICS_END) :]

    article_match = _ARTICLE_RE.search(html)
    if article_match:
        pos = article_match.start()
        return html[:pos] + section.strip() + "\n\n    " + html[pos:]

    main_match = _MAIN_CLOSE_RE.search(html)
    if main_match:
        pos = main_match.start()
        return html[:pos] + "\n" + section.strip() + "\n  " + html[pos:]

    raise ValueError("No <article> or </main> insertion point found in HTML")


def _atomic_write_text(target: Path, content: str) -> None:
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".tmp",
            delete=False,
        ) as handle:
            tmp_path = Path(handle.name)
            handle.write(content)
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Render inline-SVG devlog metrics and optionally update a devlog HTML file."
    )
    parser.add_argument("--repo", type=Path, default=Path("."), help="Repository root path")
    parser.add_argument(
        "--north-star",
        type=Path,
        default=None,
        help="Path to north-star.json (default: <repo>/docs/metrics/north-star.json)",
    )
    parser.add_argument(
        "--todo",
        type=Path,
        default=None,
        help="Path to todo.md (default: <repo>/todo.md)",
    )
    parser.add_argument(
        "--periods",
        type=int,
        default=10,
        help="Maximum number of daily periods to chart from todo.md history (default: 10)",
    )
    parser.add_argument(
        "--update-html",
        type=Path,
        default=None,
        help="Devlog HTML file to update in place (atomic replace); prints section if omitted",
    )
    parser.add_argument(
        "--updated-utc",
        type=str,
        default=None,
        help="Optional UTC timestamp override for deterministic rendering",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    repo = args.repo.resolve()
    north_star_path = args.north_star or (repo / "docs" / "metrics" / "north-star.json")
    todo_path = args.todo or (repo / "todo.md")

    north_star = load_north_star(north_star_path)
    todo_md = todo_path.read_text(encoding="utf-8")
    current = parse_todo_counts(todo_md)
    try:
        todo_rel = todo_path.resolve().relative_to(repo).as_posix()
    except ValueError:
        todo_rel = "todo.md"
    history = collect_todo_history(repo, todo_rel=todo_rel, max_periods=args.periods)
    section = render_metrics_section(
        north_star,
        current,
        history,
        updated_utc=args.updated_utc,
    )

    if args.update_html is not None:
        html_text = args.update_html.read_text(encoding="utf-8")
        updated = update_devlog_html(html_text, section)
        _atomic_write_text(args.update_html, updated)
    else:
        sys.stdout.write(section + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
