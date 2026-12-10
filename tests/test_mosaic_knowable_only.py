"""Tests for 'Op r545 knowable only': ``landscape mosaic --knowable-only``."""

from __future__ import annotations

import json
from pathlib import Path

from app.mosaic import entity_slug
from core.knowable import knowable_columns
from tests.test_mosaic_release import EXAMPLE_SCOPE, _run

FACT = {"value": 40, "evidence": [{"quote": "40 staff", "grounded": True}]}
UNGROUNDED = {"value": 9, "evidence": [{"quote": "x", "grounded": False}]}


def test_core_split_counts_only_evidenced_in_scope() -> None:
    rows = [
        {"entity_id": 7, "criterion_id": "iso17100", "status": "strong", "facts": {"h": FACT}},
        {"entity_id": 7, "criterion_id": "public_terms", "status": "silent"},
        {"entity_id": 8, "criterion_id": "public_terms", "status": "strong"},  # not in scope
        {"entity_id": 7, "criterion_id": "x", "status": "na", "facts": {"p": UNGROUNDED}},
    ]
    k = knowable_columns(["iso17100", "public_terms", "x"], ["h", "p"], rows, {"7"})
    assert k.shown_criteria == ("iso17100",)
    assert k.excluded_criteria == ("public_terms", "x")
    assert k.shown_attributes == ("h",) and k.excluded_attributes == ("p",)
    assert k.report()["criteria_excluded"] == 2 and k.report()["entities"] == 1


def _mosaic(tmp_path: Path, export: list[dict], *extra: str) -> tuple[int, str, str, str]:
    scores = tmp_path / "s.jsonl"
    exp = tmp_path / "e.jsonl"
    lines = [{"entity_id": 7, "topics": []}, {"entity_id": 9, "entity_status": "out_of_scope"}]
    scores.write_text("".join(json.dumps(r) + "\n" for r in lines), encoding="utf-8")
    exp.write_text("".join(json.dumps(r) + "\n" for r in export), encoding="utf-8")
    ents = tmp_path / "ents"
    args = ["mosaic", "--scope", str(EXAMPLE_SCOPE), "--scores", str(scores)]
    args += ["--export", str(exp), "--out", str(tmp_path / "page.html"), "--entity-dir", str(ents)]
    rc, out = _run([*args, *extra])
    page = (tmp_path / "page.html").read_text("utf-8") if rc == 0 else ""
    entity = (ents / f"{entity_slug('7')}.html").read_text("utf-8") if rc == 0 else ""
    return rc, out, page, entity


EXPORT = [
    {"entity_id": 7, "criterion_id": "iso17100", "status": "strong", "facts": {"headcount": FACT}},
    {"entity_id": 7, "criterion_id": "public_terms", "status": "silent"},
    {"entity_id": 9, "criterion_id": "public_terms", "status": "strong"},  # out of scope
]


def test_knowable_only_drops_unevidenced_columns(tmp_path: Path) -> None:
    rc, out, page, entity = _mosaic(tmp_path, EXPORT, "--knowable-only")
    assert rc == 0, out
    assert 'data-criterion="iso17100"' in page
    assert 'data-criterion="public_terms"' not in page
    assert 'data-criterion="public_terms"' not in entity
    assert 'data-attribute="headcount"' in page
    assert 'data-disclosed="1" data-applicable="1"' in page  # public_terms not in n/N
    assert 'data-disclosed="1" data-applicable="1"' in entity
    assert 'data-attribute="language_pairs"' not in page
    assert 'data-attribute="language_pairs"' not in entity
    sidecar = json.loads((tmp_path / "page.html.knowable.json").read_text("utf-8"))
    assert "public_terms" in sidecar["excluded_criteria"]
    assert "iso17100" not in sidecar["excluded_criteria"]
    assert "language_pairs" in sidecar["excluded_attributes"]
    assert sidecar["entities"] == 1
    assert "excluded criteria" in out


def test_column_returns_once_disclosed(tmp_path: Path) -> None:
    export = [*EXPORT[:1], {"entity_id": 7, "criterion_id": "public_terms", "status": "weak"}]
    rc, out, page, _ = _mosaic(tmp_path, export, "--knowable-only")
    assert rc == 0, out
    assert 'data-criterion="public_terms"' in page


def test_default_keeps_all_columns(tmp_path: Path) -> None:
    rc, out, page, _ = _mosaic(tmp_path, EXPORT)
    assert rc == 0, out
    assert 'data-criterion="public_terms"' in page
    assert 'data-attribute="language_pairs"' in page
    assert not (tmp_path / "page.html.knowable.json").exists()


def test_review_root_writes_sidecar_beside_mosaic(tmp_path: Path) -> None:
    scores = tmp_path / "s.jsonl"
    exp = tmp_path / "e.jsonl"
    scores.write_text(json.dumps({"entity_id": 7, "topics": []}) + "\n", encoding="utf-8")
    exp.write_text("".join(json.dumps(r) + "\n" for r in EXPORT), encoding="utf-8")
    root = tmp_path / "root"
    args = ["mosaic", "--scope", str(EXAMPLE_SCOPE), "--scores", str(scores)]
    rc, out = _run([*args, "--export", str(exp), "--review-root", str(root), "--knowable-only"])
    assert rc == 0, out
    sidecar = json.loads((root / "pages" / "mosaic.html.knowable.json").read_text("utf-8"))
    assert "public_terms" in sidecar["excluded_criteria"]


REG = {"run_id": 3, "stage": "attributes-from-register", "recorded_utc": "2026-12-01T00:00:00Z"}


def test_register_tier_with_receipt_is_knowable() -> None:
    """REGTIER-569: a registry-tier value with a receipt is knowable; without one, or any other
    tier without grounded evidence, it is not (D-017 gate for extracted values unchanged)."""
    facts = {
        "founded": {
            "value": "1999-01-01",
            "evidence": [],
            "source_tier": "registry",
            "receipt": REG,
        },
        "status": {"value": "active", "evidence": [], "source_tier": "registry"},
        "p": {"value": 3, "evidence": [], "source_tier": "own_site", "receipt": REG},
    }
    rows = [{"entity_id": 7, "criterion_id": "x", "status": "silent", "facts": facts}]
    k = knowable_columns([], ["founded", "status", "p"], rows, {"7"})
    assert k.shown_attributes == ("founded",)
