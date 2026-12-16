"""Tests for core.topic_map (COLUMNS-732 part a): rubric-question columns & off-map partition."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from core.capability_map import MAX_QUOTES, OPERATOR, OPERATOR_DETAIL, Column, Provider
from core.review_site import entity_page, render_cards
from core.scope_pack import load_scope_pack
from core.topic_map import (
    TopicSpec,
    fill_jsonl_columns,
    load_topic_specs,
    partition_off_map,
    rubric_topic_columns,
    rubric_topics_from_pack,
)
from core.unit_rows import PARTLY_GROUP_EVIDENCE

EXAMPLE_PACK = Path(__file__).resolve().parents[1] / "scopes" / "_example"


def _sample_topics() -> list[TopicSpec]:
    return [
        TopicSpec(
            id="iso_cert",
            label="ISO certification",
            category="quality",
            category_label="Quality & standards",
            question="Does the provider hold an accredited ISO certificate?",
            rule="public register or certificate reference",
        ),
        TopicSpec(
            id="public_terms",
            label="Public terms",
            category="commercial",
            category_label="Commercial terms",
            question="Are general terms publicly available?",
        ),
        TopicSpec(
            id="turnaround",
            label="Turnaround time",
            category="commercial",
            category_label="Commercial terms",
            question="Does the provider publish turnaround times?",
        ),
    ]


# --- TopicSpec & loaders -------------------------------------------------------------------------


def test_topic_spec_is_frozen() -> None:
    spec = TopicSpec(id="a", label="A", category="cat", category_label="Cat")
    with pytest.raises(FrozenInstanceError):
        spec.label = "B"  # type: ignore[misc]


def test_rubric_topics_from_example_pack() -> None:
    pack = load_scope_pack(EXAMPLE_PACK)
    specs = rubric_topics_from_pack(pack)

    assert [s.id for s in specs] == ["iso17100", "public_terms"]
    assert specs[0].category == "certification"
    assert specs[0].category_label == "Certification & quality"
    assert "ISO 17100" in specs[0].question
    assert specs[0].label

    assert specs[1].category == "terms"
    assert specs[1].category_label == "Terms & commercial"
    assert "general terms" in specs[1].question.lower()
    assert specs[1].label


def test_load_topic_specs_list_and_wrapper() -> None:
    raw_list = [
        {
            "id": "t1",
            "label": "Topic One",
            "category": "cat_a",
            "category_label": "Category A",
            "question": "Q1?",
            "rule": "R1",
        },
        {
            "id": "t2",
            "label": "Topic Two",
            "category": "cat_b",
        },
    ]
    from_list = load_topic_specs(raw_list)
    from_wrapper = load_topic_specs({"topics": raw_list})

    assert from_list == from_wrapper
    assert from_list == [
        TopicSpec(
            id="t1",
            label="Topic One",
            category="cat_a",
            category_label="Category A",
            question="Q1?",
            rule="R1",
        ),
        TopicSpec(
            id="t2",
            label="Topic Two",
            category="cat_b",
            category_label="cat_b",
            question="",
            rule="",
        ),
    ]


@pytest.mark.parametrize(
    "bad_input",
    [
        "not-a-list",
        42,
        {"wrong_key": []},
        {"topics": "not-a-list"},
        ["not-a-dict"],
        [{"id": "", "label": "A", "category": "c"}],
        [{"id": "   ", "label": "A", "category": "c"}],
        [{"id": "a", "label": "", "category": "c"}],
        [{"id": "a", "label": "A", "category": ""}],
        [{"id": 123, "label": "A", "category": "c"}],
        [{"id": "a", "label": "A", "category": "c", "question": 123}],
        [{"id": "a", "label": "A", "category": "c", "rule": []}],
        [
            {"id": "dup", "label": "One", "category": "c"},
            {"id": "dup", "label": "Two", "category": "c"},
        ],
    ],
)
def test_load_topic_specs_rejects_malformed_or_duplicate(bad_input: object) -> None:
    with pytest.raises(ValueError):
        load_topic_specs(bad_input)


# --- rubric_topic_columns ------------------------------------------------------------------------


def test_rubric_topic_columns_states_and_contract() -> None:
    topics = _sample_topics()
    rows: list[Mapping[str, object]] = [
        {
            "entity_id": 1,
            "criterion_id": "iso_cert",
            "status": "strong",
            "basis": "stated",
            "evidence": [
                {
                    "quote": "Certified to ISO 17100.",
                    "url": "https://alpha.example/quality",
                    "fetched_at": "2026-12-01",
                }
            ],
        },
        {
            "entity_id": 2,
            "criterion_id": "iso_cert",
            "status": "standard",
            "basis": "inferred",
            "quotes": [{"quote": "Group quality cert.", "url": "https://group.example/iso"}],
            "parent_group": True,
        },
        {
            "entity_id": 3,
            "topic": "iso_cert",
            "status": "unclear",
            "quotes": [{"quote": "Follows international standards.", "url": "https://c.example/"}],
            "level": "Group Page",
        },
        {
            "entity_id": 4,
            "criterion_id": "iso_cert",
            "status": "operator",
            "statement": "Confirmed by operator note.",
            "receipt": "operator-receipt.md",
        },
        {"entity_id": 5, "criterion_id": "iso_cert", "status": "silent"},
        {"entity_id": 6, "criterion_id": "iso_cert", "status": "not_stated"},
        {"entity_id": 7, "criterion_id": "iso_cert", "status": "na"},
        {"entity_id": 8, "criterion_id": "iso_cert", "status": "nothing found"},
        {"entity_id": 9, "criterion_id": "iso_cert", "status": None},
        {
            "entity_id": 1,
            "criterion_id": "public_terms",
            "status": "red_flag",
            "quotes": [{"quote": "Bad link.", "url": "javascript:alert(1)"}],
        },
    ]

    cols, group_labels = rubric_topic_columns(topics, rows)

    assert [c.key for c in cols] == [
        "topic:iso_cert",
        "topic:public_terms",
        "topic:turnaround",
    ]
    assert [(c.group, c.family, c.label) for c in cols] == [
        ("quality", "Quality & standards", "ISO certification"),
        ("commercial", "Commercial terms", "Public terms"),
        ("commercial", "Commercial terms", "Turnaround time"),
    ]
    assert group_labels == {
        "quality": "Quality & standards",
        "commercial": "Commercial terms",
    }

    iso_col = cols[0]
    assert set(iso_col.cells) == {1, 2, 3, 4}

    c1 = iso_col.cells[1]
    assert c1.state == "value"
    assert c1.text == "strong"
    assert c1.href == "https://alpha.example/quality"
    assert not c1.detail.get("parent_group")

    c2 = iso_col.cells[2]
    assert c2.state == "inferred"
    assert c2.text == "standard"
    assert c2.detail.get("parent_group") is True

    c3 = iso_col.cells[3]
    assert c3.state == "unclear"
    assert c3.text == "unclear"
    assert c3.detail.get("parent_group") is True

    c4 = iso_col.cells[4]
    assert c4.state == OPERATOR
    assert OPERATOR_DETAIL in c4.detail
    op_detail = c4.detail[OPERATOR_DETAIL]
    assert isinstance(op_detail, Mapping)
    assert op_detail["statements"] == [
        {
            "verbatim": "Confirmed by operator note.",
            "date": "",
            "detail": "",
            "receipt": "operator-receipt.md",
            "sha256": "",
        }
    ]

    terms_col = cols[1]
    assert terms_col.cells[1].state == "value"
    assert terms_col.cells[1].text == "red_flag"
    assert terms_col.cells[1].href == ""
    quotes = terms_col.cells[1].detail["quotes"]
    assert isinstance(quotes, list)
    assert quotes[0]["url"] == ""


def test_rubric_topic_columns_caps_quotes_and_streams_iterator() -> None:
    topics = _sample_topics()[:1]
    many_quotes = [
        {"quote": f"Quote {i}", "url": f"https://example.org/p{i}", "date": "2026-12-01"}
        for i in range(MAX_QUOTES + 4)
    ]

    def row_stream() -> Iterator[Mapping[str, object]]:
        yield {
            "entity_id": 10,
            "criterion_id": "iso_cert",
            "status": "stated",
            "quotes": many_quotes,
        }

    cols, _ = rubric_topic_columns(topics, row_stream())
    cell = cols[0].cells[10]
    quotes = cell.detail["quotes"]
    assert isinstance(quotes, list)
    assert len(quotes) == MAX_QUOTES
    assert quotes[0]["quote"] == "Quote 0"
    assert quotes[-1]["quote"] == f"Quote {MAX_QUOTES - 1}"


def test_rubric_topic_columns_rejects_bad_entity_id() -> None:
    topics = _sample_topics()[:1]
    with pytest.raises(ValueError):
        rubric_topic_columns(topics, [{"criterion_id": "iso_cert", "status": "strong"}])
    with pytest.raises(ValueError):
        rubric_topic_columns(
            topics, [{"entity_id": True, "criterion_id": "iso_cert", "status": "strong"}]
        )


def test_rubric_topic_columns_skips_withheld_and_unverified_rows() -> None:
    topics = _sample_topics()[:2]
    rows: list[Mapping[str, object]] = [
        # Withheld via boolean False
        {
            "entity_id": 1,
            "criterion_id": "iso_cert",
            "status": "strong",
            "publish": False,
        },
        # Withheld via publish="unverified" (exact and mixed case/whitespace)
        {
            "entity_id": 2,
            "criterion_id": "iso_cert",
            "status": "strong",
            "publish": "unverified",
            "withheld_reason": "needs_second_judge",
        },
        {
            "entity_id": 3,
            "criterion_id": "iso_cert",
            "status": "standard",
            "publish": " UNVERIFIED ",
        },
        # Withheld via publish="withheld" (case-insensitive)
        {
            "entity_id": 4,
            "criterion_id": "iso_cert",
            "status": "stated",
            "publish": "Withheld",
        },
        # Withheld via non-empty withheld_reason even when publish is omitted or "published"
        {
            "entity_id": 5,
            "criterion_id": "iso_cert",
            "status": "strong",
            "withheld_reason": "not_grounded",
        },
        {
            "entity_id": 6,
            "criterion_id": "iso_cert",
            "status": "unclear",
            "publish": "published",
            "withheld_reason": "same_family_judge",
        },
        # Operator row explicitly marked unverified is skipped (fail-closed)
        {
            "entity_id": 7,
            "criterion_id": "iso_cert",
            "status": "operator",
            "statement": "Should be skipped when explicitly unverified.",
            "publish": "unverified",
        },
        # Allowed: published with None / empty / whitespace withheld_reason
        {
            "entity_id": 10,
            "criterion_id": "iso_cert",
            "status": "strong",
            "basis": "stated",
            "publish": "published",
            "withheld_reason": None,
        },
        {
            "entity_id": 11,
            "criterion_id": "iso_cert",
            "status": "standard",
            "publish": "published",
            "withheld_reason": "   ",
        },
        # Allowed: un-gated row (no publish / withheld_reason)
        {
            "entity_id": 12,
            "criterion_id": "iso_cert",
            "status": "weak",
        },
        # Allowed: normal operator row without publish/withheld_reason
        {
            "entity_id": 13,
            "criterion_id": "public_terms",
            "status": "operator",
            "statement": "Confirmed directly.",
        },
    ]

    cols, _ = rubric_topic_columns(topics, (r for r in rows))
    iso_col, terms_col = cols
    assert set(iso_col.cells) == {10, 11, 12}
    assert iso_col.cells[10].state == "value"
    assert iso_col.cells[10].text == "strong"
    assert iso_col.cells[11].state == "value"
    assert iso_col.cells[11].text == "standard"
    assert iso_col.cells[12].state == "value"
    assert iso_col.cells[12].text == "weak"
    assert set(terms_col.cells) == {13}
    assert terms_col.cells[13].state == OPERATOR


def test_rubric_topic_columns_preserves_support_metadata() -> None:
    topics = _sample_topics()[:2]
    rows: list[Mapping[str, object]] = [
        # Realistic landscape export --format json --publish-gate --unit-rows row
        {
            "entity_id": 1,
            "criterion_id": "iso_cert",
            "status": "strong",
            "basis": "stated",
            "publish": "published",
            "withheld_reason": None,
            "support": "confirmed",
            "support_judge": "judge-model-v1",
            "evidence": [
                {
                    "quote": "Certified under ISO 17100.",
                    "url": "https://alpha.example/certs",
                    "fetched_at": "2026-12-15",
                }
            ],
        },
        # Published unclear row with padded support strings
        {
            "entity_id": 2,
            "criterion_id": "iso_cert",
            "status": "unclear",
            "publish": "published",
            "support": " confirmed ",
            "support_judge": " judge-b ",
        },
        # Un-gated row with support only (support_judge is None)
        {
            "entity_id": 3,
            "criterion_id": "public_terms",
            "status": "stated",
            "support": "confirmed",
            "support_judge": None,
        },
        # Blank / non-string support fields are omitted
        {
            "entity_id": 4,
            "criterion_id": "public_terms",
            "status": "weak",
            "support": "   ",
            "support_judge": 123,
        },
    ]

    cols, _ = rubric_topic_columns(topics, (r for r in rows))
    iso_col, terms_col = cols

    c1 = iso_col.cells[1]
    assert c1.state == "value"
    assert c1.detail["support"] == "confirmed"
    assert c1.detail["support_judge"] == "judge-model-v1"

    c2 = iso_col.cells[2]
    assert c2.state == "unclear"
    assert c2.detail["support"] == "confirmed"
    assert c2.detail["support_judge"] == "judge-b"

    c3 = terms_col.cells[3]
    assert c3.detail["support"] == "confirmed"
    assert "support_judge" not in c3.detail

    c4 = terms_col.cells[4]
    assert "support" not in c4.detail
    assert "support_judge" not in c4.detail


def test_rubric_topic_columns_unit_reason_parent_group_and_metadata() -> None:
    topics = _sample_topics()[:2]
    origin_input = {
        "kind": "assessment",
        "model": "extractor-v1",
        "run_id": "run-101",
    }
    rows: list[Mapping[str, object]] = [
        # Exact PARTLY_GROUP_EVIDENCE triggers parent_group and preserves unit_reason + origin
        {
            "entity_id": 1,
            "criterion_id": "iso_cert",
            "status": "strong",
            "basis": "stated",
            "unit_reason": PARTLY_GROUP_EVIDENCE,
            "origin": origin_input,
        },
        # Case-insensitive & whitespace-padded PARTLY_GROUP_EVIDENCE also triggers parent_group
        {
            "entity_id": 2,
            "criterion_id": "iso_cert",
            "status": "standard",
            "unit_reason": f"  {PARTLY_GROUP_EVIDENCE.upper()}  ",
        },
        # Unrelated unit_reason does NOT set parent_group, but preserves stripped unit_reason
        {
            "entity_id": 3,
            "criterion_id": "iso_cert",
            "status": "weak",
            "unit_reason": "  other_reservation  ",
        },
        # Empty / None / non-string unit_reason and empty / None / non-mapping origin are omitted
        {
            "entity_id": 4,
            "criterion_id": "public_terms",
            "status": "stated",
            "unit_reason": "   ",
            "origin": {},
        },
        {
            "entity_id": 5,
            "criterion_id": "public_terms",
            "status": "stated",
            "unit_reason": None,
            "origin": None,
        },
        {
            "entity_id": 6,
            "criterion_id": "public_terms",
            "status": "stated",
            "unit_reason": 999,
            "origin": "not-a-mapping",
        },
    ]

    cols, _ = rubric_topic_columns(topics, (r for r in rows))
    iso_col, terms_col = cols

    # Mutate input origin after call to verify shallow-copy isolation
    origin_input["model"] = "mutated"

    c1 = iso_col.cells[1]
    assert c1.detail["parent_group"] is True
    assert c1.detail["unit_reason"] == PARTLY_GROUP_EVIDENCE
    assert c1.detail["origin"] == {
        "kind": "assessment",
        "model": "extractor-v1",
        "run_id": "run-101",
    }

    c2 = iso_col.cells[2]
    assert c2.detail["parent_group"] is True
    assert c2.detail["unit_reason"] == PARTLY_GROUP_EVIDENCE.upper()
    assert "origin" not in c2.detail

    c3 = iso_col.cells[3]
    assert not c3.detail.get("parent_group")
    assert c3.detail["unit_reason"] == "other_reservation"
    assert "origin" not in c3.detail

    for eid in (4, 5, 6):
        cell = terms_col.cells[eid]
        assert not cell.detail.get("parent_group")
        assert "unit_reason" not in cell.detail
        assert "origin" not in cell.detail


def test_rubric_topic_columns_skips_ungrounded_evidence_quotes() -> None:
    topics = _sample_topics()[:1]
    rows: list[Mapping[str, object]] = [
        # Mixed grounded=False, grounded=True, and absent grounded
        {
            "entity_id": 1,
            "criterion_id": "iso_cert",
            "status": "strong",
            "evidence": [
                {
                    "quote": "Ungrounded claim should be skipped.",
                    "grounded": False,
                    "url": "https://ungrounded.example/skip",
                    "fetched_at": "2026-12-15",
                    "source_tier": "own",
                },
                {
                    "quote": "Grounded ISO 17100 quote.",
                    "grounded": True,
                    "url": "https://alpha.example/quality",
                    "fetched_at": "2026-12-15T10:00:00+00:00",
                    "source_tier": "own",
                },
                {
                    "quote": "Legacy quote without grounded key.",
                    "url": "https://alpha.example/legacy",
                    "fetched_at": "2026-12-14",
                },
            ],
        },
        # Ungrounded items do not consume MAX_QUOTES budget
        {
            "entity_id": 2,
            "criterion_id": "iso_cert",
            "status": "standard",
            "evidence": [
                {"quote": f"Bad {i}", "grounded": False, "url": f"https://bad.example/{i}"}
                for i in range(MAX_QUOTES + 2)
            ]
            + [
                {"quote": f"Good {i}", "grounded": True, "url": f"https://good.example/{i}"}
                for i in range(MAX_QUOTES)
            ],
        },
        # All ungrounded -> empty quotes, no ungrounded href
        {
            "entity_id": 3,
            "criterion_id": "iso_cert",
            "status": "weak",
            "evidence": [
                {"quote": "Only ungrounded.", "grounded": False, "url": "https://bad.example/only"}
            ],
        },
    ]

    cols, _ = rubric_topic_columns(topics, (r for r in rows))
    iso_col = cols[0]

    c1 = iso_col.cells[1]
    quotes1 = c1.detail["quotes"]
    assert isinstance(quotes1, list)
    assert [q["quote"] for q in quotes1] == [
        "Grounded ISO 17100 quote.",
        "Legacy quote without grounded key.",
    ]
    assert c1.href == "https://alpha.example/quality"
    assert c1.title == "Grounded ISO 17100 quote."

    c2 = iso_col.cells[2]
    quotes2 = c2.detail["quotes"]
    assert isinstance(quotes2, list)
    assert len(quotes2) == MAX_QUOTES
    assert [q["quote"] for q in quotes2] == [f"Good {i}" for i in range(MAX_QUOTES)]

    c3 = iso_col.cells[3]
    assert c3.detail["quotes"] == []
    assert c3.href == ""


def test_rubric_topic_columns_export_publish_gate_unit_rows_end_to_end() -> None:
    topics = _sample_topics()[:2]
    export_rows: list[Mapping[str, object]] = [
        # Realistic `landscape export --format json --publish-gate --unit-rows` published row
        {
            "id": 501,
            "entity_id": 10,
            "criterion_id": "iso_cert",
            "status": "strong",
            "basis": "stated",
            "publish": "published",
            "withheld_reason": None,
            "unit_reason": PARTLY_GROUP_EVIDENCE,
            "support": "confirmed",
            "support_judge": "judge-model-b",
            "origin": {
                "kind": "assessment",
                "extractor_model": "extractor-a",
                "verifier_model": "judge-model-b",
                "run_id": "run-753",
            },
            "evidence": [
                {
                    "chunk_id": 1,
                    "quote": "Hallucinated sentence not in page.",
                    "grounded": False,
                    "snapshot_id": 11,
                    "url": "https://group.example/ungrounded",
                    "fetched_at": "2026-12-16T08:00:00+00:00",
                    "source_tier": "own",
                    "page_kind": "general",
                },
                {
                    "chunk_id": 2,
                    "quote": "Unit holds ISO 17100 certification.",
                    "grounded": True,
                    "snapshot_id": 12,
                    "url": "https://unit.example/quality",
                    "fetched_at": "2026-12-16T08:05:00+00:00",
                    "source_tier": "own",
                    "page_kind": "quality",
                },
            ],
        },
        # Realistic withheld row from `--publish-gate --unit-rows`
        {
            "id": 502,
            "entity_id": 20,
            "criterion_id": "iso_cert",
            "status": "strong",
            "basis": "stated",
            "publish": "unverified",
            "withheld_reason": "unit_group_evidence",
            "support": "confirmed",
            "support_judge": "judge-model-b",
            "origin": {"kind": "assessment", "run_id": "run-753"},
            "evidence": [
                {
                    "chunk_id": 3,
                    "quote": "Group-only quote.",
                    "grounded": True,
                    "url": "https://group.example/about",
                    "fetched_at": "2026-12-16T08:10:00+00:00",
                    "source_tier": "own",
                }
            ],
        },
    ]

    cols, _ = rubric_topic_columns(topics, (r for r in export_rows))
    iso_col = cols[0]

    assert set(iso_col.cells) == {10}
    cell = iso_col.cells[10]
    assert cell.state == "value"
    assert cell.text == "strong"
    assert cell.href == "https://unit.example/quality"
    assert cell.detail["parent_group"] is True
    assert cell.detail["unit_reason"] == PARTLY_GROUP_EVIDENCE
    assert cell.detail["origin"] == {
        "kind": "assessment",
        "extractor_model": "extractor-a",
        "verifier_model": "judge-model-b",
        "run_id": "run-753",
    }
    assert cell.detail["support"] == "confirmed"
    assert cell.detail["support_judge"] == "judge-model-b"
    assert cell.detail["quotes"] == [
        {
            "quote": "Unit holds ISO 17100 certification.",
            "url": "https://unit.example/quality",
            "date": "2026-12-16T08:05:00+00:00",
            "tier": "own",
        }
    ]


@pytest.mark.parametrize("strict", [False, True])
def test_rubric_topic_columns_skips_publish_summary_footer(strict: bool) -> None:
    topics = _sample_topics()[:1]
    rows: list[Mapping[str, object]] = [
        {
            "entity_id": 1,
            "criterion_id": "iso_cert",
            "status": "strong",
            "publish": "published",
        },
        {"publish_summary": {"published": 1, "unverified": 0}},
    ]

    cols, _ = rubric_topic_columns(topics, (r for r in rows), strict=strict)
    assert set(cols[0].cells) == {1}
    assert cols[0].cells[1].text == "strong"


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize(
    "bad_row",
    [
        {"criterion_id": "iso_cert", "status": "strong"},
        {
            "publish_summary": {"published": 1},
            "criterion_id": "iso_cert",
            "status": "strong",
        },
        {
            "publish_summary": {"published": 1},
            "topic": "iso_cert",
            "status": "strong",
        },
    ],
)
def test_rubric_topic_columns_rejects_malformed_missing_entity_id(
    strict: bool,
    bad_row: Mapping[str, object],
) -> None:
    topics = _sample_topics()[:1]
    with pytest.raises(ValueError, match="missing or invalid entity_id"):
        rubric_topic_columns(topics, [bad_row], strict=strict)


def test_rubric_topic_columns_backfills_origin_from_top_level_provenance() -> None:
    topics = _sample_topics()[:1]
    rows: list[Mapping[str, object]] = [
        # origin=None with all top-level export provenance fields (int run_id)
        {
            "entity_id": 1,
            "criterion_id": "iso_cert",
            "status": "strong",
            "origin": None,
            "extractor_model": "  model-a  ",
            "rubric_version": " 2026.1 ",
            "run_id": 42,
            "created_at": " 2026-12-16T09:00:00Z ",
        },
        # Partial origin keeps explicit model and backfills missing keys
        {
            "entity_id": 2,
            "criterion_id": "iso_cert",
            "status": "standard",
            "origin": {"model": "explicit-model"},
            "extractor_model": "fallback-model",
            "rubric_version": "2026.2",
            "run_id": " run-99 ",
            "created_at": "2026-12-16T10:00:00Z",
        },
        # Blank value in origin is backfilled from top-level field
        {
            "entity_id": 3,
            "criterion_id": "iso_cert",
            "status": "standard",
            "origin": {"model": "   "},
            "extractor_model": "fallback-model",
        },
        # Neither origin nor top-level provenance omits origin
        {
            "entity_id": 4,
            "criterion_id": "iso_cert",
            "status": "weak",
        },
        # Non-bool run_id guard: True, False, empty/blank strings are ignored
        {
            "entity_id": 5,
            "criterion_id": "iso_cert",
            "status": "weak",
            "origin": None,
            "run_id": True,
        },
        {
            "entity_id": 6,
            "criterion_id": "iso_cert",
            "status": "weak",
            "origin": None,
            "run_id": False,
        },
        {
            "entity_id": 7,
            "criterion_id": "iso_cert",
            "status": "weak",
            "origin": None,
            "run_id": "",
        },
        {
            "entity_id": 8,
            "criterion_id": "iso_cert",
            "status": "weak",
            "origin": None,
            "run_id": "   ",
        },
    ]

    cols, _ = rubric_topic_columns(topics, (r for r in rows))
    iso_col = cols[0]

    assert iso_col.cells[1].detail["origin"] == {
        "model": "model-a",
        "rubric_version": "2026.1",
        "run_id": 42,
        "assessed_at": "2026-12-16T09:00:00Z",
    }
    assert iso_col.cells[2].detail["origin"] == {
        "model": "explicit-model",
        "rubric_version": "2026.2",
        "run_id": "run-99",
        "assessed_at": "2026-12-16T10:00:00Z",
    }
    assert iso_col.cells[3].detail["origin"] == {"model": "fallback-model"}
    for eid in (4, 5, 6, 7, 8):
        assert "origin" not in iso_col.cells[eid].detail


# --- fill_jsonl_columns --------------------------------------------------------------------------


def test_fill_jsonl_columns_all_four_states_and_providers() -> None:
    topics = _sample_topics()
    fill_rows: list[Mapping[str, object]] = [
        {
            "entity_id": 20,
            "provider": "Zeta Services",
            "topic": "iso_cert",
            "state": "known",
            "level": "own page",
            "quote": "We are ISO certified.",
            "url": "https://zeta.example/about",
            "retrieved": "2026-12-10",
            "second_quote": "Certificate #12345 on file.",
            "second_url": "https://zeta.example/certs",
            "pages_searched": 4,
        },
        {
            "entity_id": 10,
            "provider": "Alpha Co",
            "topic": "ISO certification",  # matched by label
            "state": "unclear",
            "level": "group page",
            "quote": "Parent group holds quality certificates.",
            "url": "https://group.example/quality",
            "retrieved": "2026-12-11",
        },
        {
            "entity_id": 30,
            "provider": "beta partners",
            "topic": "public terms",  # case-insensitive label match
            "state": "operator",
            "statement": "Operator confirmed standard terms apply.",
            "receipt": "notes-2026-12.md",
        },
        {
            "entity_id": 40,
            "provider": "Delta Empty",
            "topic": "turnaround",
            "state": "nothing found",
            "pages_searched": 5,
        },
        {
            "entity_id": 20,
            "provider": "Zeta Services",
            "topic": "turnaround",
            "state": "known",
            "quote": "Unsafe URL test.",
            "url": "ftp://zeta.example/file",
        },
    ]

    cols, providers, group_labels = fill_jsonl_columns(topics, (r for r in fill_rows))

    assert [c.key for c in cols] == [
        "topic:iso_cert",
        "topic:public_terms",
        "topic:turnaround",
    ]
    assert group_labels == {
        "quality": "Quality & standards",
        "commercial": "Commercial terms",
    }
    # Providers deduplicated by entity_id and sorted by name.casefold()
    assert [(p.entity_id, p.name) for p in providers] == [
        (10, "Alpha Co"),
        (30, "beta partners"),
        (40, "Delta Empty"),
        (20, "Zeta Services"),
    ]

    iso_col, terms_col, turnaround_col = cols

    # known cell with second_quote + unverified_llm
    c_known = iso_col.cells[20]
    assert c_known.state == "value"
    assert c_known.text == "yes"
    assert c_known.href == "https://zeta.example/about"
    assert c_known.detail["unverified_llm"] is True
    assert c_known.detail["note"] == "Read by an LLM; not through the answer check"
    assert not c_known.detail.get("parent_group")
    quotes = c_known.detail["quotes"]
    assert isinstance(quotes, list)
    assert len(quotes) == 2
    assert quotes[0]["quote"] == "We are ISO certified."
    assert quotes[1]["quote"] == "Certificate #12345 on file."
    assert quotes[1]["url"] == "https://zeta.example/certs"

    # unclear cell with parent_group
    c_unclear = iso_col.cells[10]
    assert c_unclear.state == "unclear"
    assert c_unclear.text == "unclear"
    assert c_unclear.href == "https://group.example/quality"
    assert c_unclear.detail["unverified_llm"] is True
    assert c_unclear.detail["note"] == "Read by an LLM; not through the answer check"
    assert c_unclear.detail["parent_group"] is True

    # operator cell: not flagged as unverified_llm
    c_op = terms_col.cells[30]
    assert c_op.state == OPERATOR
    assert c_op.text == "yes"
    assert not c_op.detail.get("unverified_llm")
    op_detail = c_op.detail[OPERATOR_DETAIL]
    assert isinstance(op_detail, Mapping)
    assert op_detail["statements"] == [
        {
            "verbatim": "Operator confirmed standard terms apply.",
            "date": "",
            "detail": "",
            "receipt": "notes-2026-12.md",
            "sha256": "",
        }
    ]

    # nothing found -> omitted; unsafe URL stripped
    assert 40 not in turnaround_col.cells
    assert turnaround_col.cells[20].href == ""


def test_fill_jsonl_columns_validation_and_strict_mode() -> None:
    topics = _sample_topics()[:1]

    # Missing entity_id
    with pytest.raises(ValueError):
        fill_jsonl_columns(topics, [{"provider": "X", "topic": "iso_cert", "state": "known"}])

    # Invalid state
    with pytest.raises(ValueError):
        fill_jsonl_columns(
            topics, [{"entity_id": 1, "provider": "X", "topic": "iso_cert", "state": "maybe"}]
        )

    # Unknown topic in strict mode (default)
    with pytest.raises(ValueError):
        fill_jsonl_columns(
            topics, [{"entity_id": 1, "provider": "X", "topic": "unknown_topic", "state": "known"}]
        )

    # Unknown topic ignored when strict=False
    cols, providers, _ = fill_jsonl_columns(
        topics,
        [{"entity_id": 1, "provider": "X", "topic": "unknown_topic", "state": "known"}],
        strict=False,
    )
    assert cols[0].cells == {}
    assert providers == []


# --- partition_off_map ---------------------------------------------------------------------------


def test_partition_off_map_preserves_order_and_drops() -> None:
    columns = [
        Column("services", "services:a", "A"),
        Column("facts", "facts:employees", "Employees"),
        Column("services", "services:b", "B"),
        Column("facts", "facts:founded", "Founded"),
        Column("sectors", "sectors:c", "C"),
    ]

    kept, moved = partition_off_map(
        columns,
        move_keys={"facts:employees", "facts:founded"},
        drop_keys={"sectors:c"},
    )

    assert [c.key for c in kept] == ["services:a", "services:b"]
    assert [c.key for c in moved] == ["facts:employees", "facts:founded"]


def test_partition_off_map_rejects_overlap() -> None:
    columns = [Column("facts", "facts:a", "A")]
    with pytest.raises(ValueError, match="overlap"):
        partition_off_map(columns, move_keys={"facts:a"}, drop_keys={"facts:a"})


# --- Operator detail harmonisation with review_site ----------------------------------------------


def test_operator_cells_render_through_review_site_without_keyerror() -> None:
    topics = _sample_topics()[:2]

    rubric_cols, _ = rubric_topic_columns(
        topics,
        [
            {
                "entity_id": 1,
                "criterion_id": "iso_cert",
                "status": "operator",
                "verbatim": "Operator verified ISO cert.",
                "date": "2026-12-10",
                "detail": "phone call",
                "receipt": "call-log.md",
                "sha256": "abc123",
                "note": "verified directly",
            },
            {
                "entity_id": 2,
                "criterion_id": "public_terms",
                "status": "operator",
                "statements": [
                    {
                        "verbatim": "First statement.",
                        "date": "2026-12-01",
                        "receipt": "r1.md",
                    },
                    {
                        "statement": "Second statement.",
                        "detail": "email",
                        "sha256": "def456",
                    },
                ],
            },
        ],
    )

    fill_cols, fill_providers, _ = fill_jsonl_columns(
        topics,
        [
            {
                "entity_id": 3,
                "provider": "Gamma Corp",
                "topic": "iso_cert",
                "state": "operator",
                "statement": "Confirmed by operator.",
                "date": "2026-12-12",
                "receipt": "gamma.md",
                "note": "manual check",
            },
            {
                "entity_id": 4,
                "provider": "Delta Ltd",
                "topic": "public_terms",
                "state": "operator",
                "statements": [
                    {
                        "verbatim": "Structured fill statement.",
                        "date": "2026-12-13",
                        "detail": "letter",
                        "receipt": "delta.md",
                        "sha256": "999aaa",
                    }
                ],
            },
        ],
    )

    rubric_providers = [
        Provider(entity_id=1, name="Alpha Co", page="alpha.html"),
        Provider(entity_id=2, name="Beta Co", page="beta.html"),
    ]

    cards_rubric = render_cards(rubric_cols, rubric_providers, title="Rubric map")
    assert "Operator verified ISO cert." in cards_rubric
    assert "First statement." in cards_rubric

    ep1 = entity_page("<!doctype html><html><body><h1>Alpha Co</h1></body></html>", rubric_cols, 1)
    assert "Operator verified ISO cert." in ep1
    assert "call-log.md" in ep1
    assert "abc123" in ep1
    assert "verified directly" in ep1

    ep2 = entity_page("<!doctype html><html><body><h1>Beta Co</h1></body></html>", rubric_cols, 2)
    assert "First statement." in ep2
    assert "Second statement." in ep2
    assert "def456" in ep2

    cards_fill = render_cards(fill_cols, fill_providers, title="Fill map")
    assert "Confirmed by operator." in cards_fill
    assert "Structured fill statement." in cards_fill

    ep3 = entity_page("<!doctype html><html><body><h1>Gamma Corp</h1></body></html>", fill_cols, 3)
    assert "Confirmed by operator." in ep3
    assert "gamma.md" in ep3
    assert "manual check" in ep3

    ep4 = entity_page("<!doctype html><html><body><h1>Delta Ltd</h1></body></html>", fill_cols, 4)
    assert "Structured fill statement." in ep4
    assert "999aaa" in ep4
