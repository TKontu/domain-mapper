"""EV-05 publish release gate: filter a labelled export into a publish bundle.

Verdicts are not re-derived: each row's ``release`` label comes from ``landscape export
--gate-report`` (EV-04); the gate report is read with
:func:`core.eval_thresholds.load_gate_report` only to validate it and record its hash.
Caller: ``app.cli.run_publish``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from core.eval_thresholds import RELEASE_LABELS, UNGATED, GateReportError, load_gate_report

BUNDLE_VERSION = 1
LABELS: tuple[str, ...] = ("release", "experimental", UNGATED)


class PublishError(ValueError):
    """Bad gate report or export; the message names the file, never its content."""


def build_bundle(
    export_path: Path, gate_path: Path, *, purpose: str, hide_experimental: bool
) -> dict[str, Any]:
    """Return ``{"header": {...}, "rows": [...]}``.

    ``release`` rows kept; ``experimental`` rows kept with ``"experimental": true`` or dropped
    when ``hide_experimental``; ``ungated`` rows dropped. Every kept row gains a boolean
    ``experimental``. Raises :class:`PublishError` for a bad/empty gate report or export.
    """
    try:
        criteria = load_gate_report(gate_path)
    except GateReportError as exc:
        raise PublishError(str(exc)) from None
    if not criteria:
        raise PublishError(f"{gate_path}: gate report names no criterion")
    digest = hashlib.sha256(gate_path.read_bytes()).hexdigest()
    counts = {label: {"kept": 0, "dropped": 0} for label in LABELS}
    rows: list[dict[str, Any]] = []
    try:
        lines = export_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        raise PublishError(f"{export_path}: cannot read export") from None
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            raise PublishError(f"{export_path}:{number}: invalid JSON") from None
        if not isinstance(obj, dict):
            raise PublishError(f"{export_path}:{number}: row must be an object")
        label = obj.get("release")
        if label not in RELEASE_LABELS and label != UNGATED:
            raise PublishError(
                f"{export_path}:{number}: missing or unknown release label "
                "(export with --gate-report)"
            )
        keep = label == "release" or (label == "experimental" and not hide_experimental)
        counts[label]["kept" if keep else "dropped"] += 1
        if keep:
            rows.append({**obj, "experimental": label == "experimental"})
    return {
        "header": {
            "version": BUNDLE_VERSION,
            "purpose": purpose,
            "gate_report": {"path": str(gate_path), "sha256": digest},
            "hide_experimental": hide_experimental,
            "counts": counts,
        },
        "rows": rows,
    }
