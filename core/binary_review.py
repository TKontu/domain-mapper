"""Binary review rows, page and report (BR-01; redesign stage 0/2, Op r483 ruling item 1).

Stdlib only, so :mod:`app.review_server` can compute the report without a database. Rows are
built from a run database by :mod:`app.binary_review` (production caller, CLI ``build``) and
stored beside the page under the review root (private, ``.agent-runs/``); answers are the review
server's stored answer object for the page.

Three strata of yes/no/unsure checks:

- ``support``: one row per stored evidence quote of a non-silent cell: "does this quote support
  this fact?". A ``no`` is an over-claim error. A cell is over-claimed when every one of its quotes
  is answered ``no``; confirmed when any is ``yes``; otherwise open.
- ``present``: silent cells whose criterion hint phrase is on a stored page (whole-token rule):
  "is it publicly stated?" plus a source URL. A ``yes`` is a false-silence error. A seeded subset
  is flagged for human reading.
- ``absent``: a seeded random sample of silent cells with no hint phrase on any stored page; same
  question and error rule.

A silent cell gated before its question was put (:data:`GATED_REASONS`, e.g. ``not_in_inventory``)
is labelled "question not asked", never "searched, not found".

Bounds (O-1 replaces numeric rate thresholds with counts and bounds): ``upper95`` is the one-sided
95% upper bound on the error rate: the rule of three (3/n) at zero errors, the exact
Clopper-Pearson bound otherwise. ``n`` counts answered yes/no rows (``unsure`` and unanswered are
reported, not counted).
"""

from __future__ import annotations

import json
import math
import random
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from html import escape
from pathlib import Path
from typing import Any, Final

STRATA: Final = ("support", "present", "absent")
ANSWERS: Final = ("yes", "no", "unsure")
# Silent reasons decided before the criterion question was put to the model (redesign stage 1).
GATED_REASONS: Final = frozenset(
    {
        "no_pages",
        "not_a_provider",
        "not_in_inventory",
        "not_self_delivered",
        "weak_delivery_evidence",
    }
)
QUESTION_NOT_ASKED: Final = "question not asked"
SEARCHED_NOT_FOUND: Final = "searched, not found"
N_HUMAN: Final = 8
N_ABSENT: Final = 15


def norm(text: str) -> str:
    """Casefold and collapse every non-word run to one space, padded with spaces."""
    return " " + " ".join(re.sub(r"[^\w]+", " ", text.casefold()).split()) + " "


def hint_present(hints: Iterable[str], normed: str) -> list[str]:
    """Hints occurring as whole tokens in ``normed`` (output of :func:`norm`)."""
    out = []
    for hint in hints:
        h = norm(hint).strip()
        if h and f" {h} " in normed:
            out.append(hint)
    return out


def silent_label(abstain_reason: str | None) -> str:
    return QUESTION_NOT_ASKED if abstain_reason in GATED_REASONS else SEARCHED_NOT_FOUND


@dataclass
class Row:
    id: str
    stratum: str
    entity: str
    criterion_id: str
    question: str
    status: str
    cell: str  # cell key "entity_id:criterion_id"
    abstain_reason: str | None = None
    label: str | None = None
    quote: str | None = None
    context: str | None = None
    url: str | None = None
    hints: list[str] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)
    human: bool = False


def sample_strata(
    present: Sequence[Row],
    absent: Sequence[Row],
    seed: int,
    *,
    n_human: int = N_HUMAN,
    n_absent: int = N_ABSENT,
) -> list[Row]:
    """All ``present`` rows (``n_human`` of them flagged) plus a seeded ``absent`` sample.

    Inputs are sorted by id first, so the result depends only on the rows and the seed.
    """
    pres = sorted(present, key=lambda r: r.id)
    flagged = {r.id for r in random.Random(f"{seed}:human").sample(pres, min(n_human, len(pres)))}
    for r in pres:
        r.human = r.id in flagged
    pool = sorted(absent, key=lambda r: r.id)
    picked = random.Random(f"{seed}:absent").sample(pool, min(n_absent, len(pool)))
    return pres + sorted(picked, key=lambda r: r.id)


def _beta_upper(k: int, n: int, conf: float = 0.95) -> float:
    """Exact one-sided Clopper-Pearson upper bound for ``k`` errors in ``n`` (bisection)."""
    if k >= n:
        return 1.0

    def cdf(p: float) -> float:
        return sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k + 1))

    lo, hi = k / n, 1.0
    for _ in range(100):
        mid = (lo + hi) / 2
        if cdf(mid) > 1 - conf:
            lo = mid
        else:
            hi = mid
    return hi


def upper95(errors: int, n: int) -> float | None:
    """Rule of three at zero errors, exact Clopper-Pearson otherwise; None when ``n`` is 0."""
    if n <= 0:
        return None
    return min(1.0, 3 / n) if errors == 0 else _beta_upper(errors, n)


def _answer(answers: Mapping[str, Any], rid: str) -> str | None:
    rows = answers.get("rows") if isinstance(answers, Mapping) else None
    entry = rows.get(rid) if isinstance(rows, Mapping) else None
    value = entry.get("a") if isinstance(entry, Mapping) else None
    return value if value in ANSWERS else None


def _tally(answers: Sequence[str | None], error: str) -> dict[str, Any]:
    t = {a: sum(1 for x in answers if x == a) for a in ANSWERS}
    n = t["yes"] + t["no"]
    errors = t[error]
    return {
        "rows": len(answers),
        "unanswered": sum(1 for x in answers if x is None),
        **t,
        "n": n,
        "errors": errors,
        "upper95": upper95(errors, n),
    }


def report(rows: Sequence[Row], answers: Mapping[str, Any]) -> dict[str, Any]:
    """Error counts with upper bounds per stratum, plus cell-level over-claim."""
    by: dict[str, list[Row]] = {s: [] for s in STRATA}
    for r in rows:
        by[r.stratum].append(r)
    out: dict[str, Any] = {}
    out["support_quotes"] = _tally([_answer(answers, r.id) for r in by["support"]], "no")
    cells: dict[str, list[str | None]] = {}
    for r in by["support"]:
        cells.setdefault(r.cell, []).append(_answer(answers, r.id))
    over = confirmed = 0
    for got in cells.values():
        if "yes" in got:
            confirmed += 1
        elif got and all(a == "no" for a in got):
            over += 1
    n_cells = over + confirmed
    out["over_claim_cells"] = {
        "cells": len(cells),
        "confirmed": confirmed,
        "over_claimed": over,
        "open": len(cells) - n_cells,
        "n": n_cells,
        "errors": over,
        "upper95": upper95(over, n_cells),
    }
    for s in ("present", "absent"):
        out[f"false_silence_{s}"] = _tally([_answer(answers, r.id) for r in by[s]], "yes")
        out[f"false_silence_{s}"]["question_not_asked"] = sum(
            1 for r in by[s] if r.label == QUESTION_NOT_ASKED
        )
    human = [r for r in by["present"] if r.human]
    out["false_silence_present_human"] = _tally([_answer(answers, r.id) for r in human], "yes")
    return out


def rows_to_json(rows: Sequence[Row]) -> str:
    return json.dumps([asdict(r) for r in rows], indent=1, ensure_ascii=False)


def rows_from_json(text: str) -> list[Row]:
    return [Row(**d) for d in json.loads(text)]


_FALLBACK = {"support": "Does this quote support this fact?", "silent": "Is it publicly stated?"}


def _row_html(r: Row) -> str:
    rid = escape(r.id)
    radios = "".join(
        f'<label><input type="radio" name="{rid}" value="{a}"> {a}</label> ' for a in ANSWERS
    )
    head = f"<b>{escape(r.entity)}</b> · {escape(r.question)}"
    if r.stratum == "support":
        body = (
            f"<div>Stored status: <b>{escape(r.status)}</b></div>"
            f"<blockquote>{escape(r.quote or '')}</blockquote>"
            f"<details><summary>context</summary><pre>{escape(r.context or '')}</pre></details>"
            f'<div><a href="{escape(r.url or "")}" rel="noreferrer">{escape(r.url or "")}</a></div>'
            f"<div class=q>{_FALLBACK['support']} {radios}</div>"
        )
    else:
        links = " ".join(f'<a href="{escape(u)}" rel="noreferrer">{escape(u)}</a>' for u in r.urls)
        hints = escape(", ".join(r.hints)) or "none on stored pages"
        body = (
            f"<div>Stored: silent ({escape(r.abstain_reason or '')}) · "
            f"<b>{escape(r.label or '')}</b>{' · human read' if r.human else ''}</div>"
            f"<div>Hint phrases found: {hints}</div><div>{links}</div>"
            f"<div class=q>{_FALLBACK['silent']} {radios} "
            f'source URL <input type="url" size="50" data-url="{rid}"></div>'
        )
    return f'<div class="row {escape(r.stratum)}" id="r-{rid}">{head}{body}</div>'


_TITLES = {
    "support": "Over-claim: non-silent cells, one row per quote",
    "present": "False silence: hint phrase present on stored pages",
    "absent": "False silence: hint phrase absent (seeded sample)",
}

_SCRIPT = """
const PID = %s;
const state = {rows: {}};
function save() {
  fetch('/api/answer/' + PID, {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(state)}).then(r => {
      document.getElementById('saved').textContent = r.ok ? 'saved' : 'save failed';
    });
}
function entry(id) { return state.rows[id] = state.rows[id] || {}; }
document.querySelectorAll('input[type=radio]').forEach(el => el.addEventListener('change', () => {
  entry(el.name).a = el.value; save(); }));
document.querySelectorAll('input[data-url]').forEach(el => el.addEventListener('change', () => {
  entry(el.dataset.url).url = el.value; save(); }));
fetch('/api/answer/' + PID).then(r => r.ok ? r.json() : null).then(got => {
  if (!got || typeof got.rows !== 'object') return;
  state.rows = got.rows;
  for (const [id, v] of Object.entries(state.rows)) {
    document.querySelectorAll('input[name="' + CSS.escape(id) + '"]').forEach(el => {
      el.checked = el.value === v.a; });
    const u = document.querySelector('input[data-url="' + CSS.escape(id) + '"]');
    if (u && v.url) u.value = v.url;
  }
});
"""


def render_page(page_id: str, title: str, rows: Sequence[Row]) -> str:
    """Self-contained page; answers post to the server as ``{"rows": {id: {a, url}}}``."""
    parts = [
        "<!doctype html><meta charset=utf-8>",
        f"<title>{escape(title)}</title>",
        "<style>.row{border-bottom:1px solid #ccc;padding:.6em 0}"
        "blockquote{background:#f4f4f4;margin:.3em 0;padding:.4em}"
        "pre{white-space:pre-wrap;max-height:16em;overflow:auto}.q{margin-top:.3em}</style>",
        f"<h1>{escape(title)}</h1>",
        f'<p><a href="/api/report/{escape(page_id)}">report (JSON)</a> · '
        "<span id=saved></span></p>",
    ]
    for s in STRATA:
        group = [r for r in rows if r.stratum == s]
        parts.append(f"<h2>{_TITLES[s]} ({len(group)})</h2>")
        parts.extend(_row_html(r) for r in group)
    parts.append(f"<script>{_SCRIPT % json.dumps(page_id)}</script>")
    return "\n".join(parts) + "\n"


def load_report(root: Path, page: str) -> dict[str, object] | None:
    """Report for ``page`` from ``ROOT/binary/page.json`` and ``ROOT/answers.json``."""
    path = root / "binary" / f"{page}.json"
    if not path.is_file():
        return None
    rows = rows_from_json(path.read_text(encoding="utf-8"))
    try:
        answers = json.loads((root / "answers.json").read_text(encoding="utf-8")).get(page) or {}
    except (OSError, ValueError, AttributeError):
        answers = {}
    return report(rows, answers if isinstance(answers, dict) else {})
