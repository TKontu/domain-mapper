"""Tests for core.aggregate (AG-01): topic scores and coverage.

ARCHITECTURE.md §10: a topic score is the mean of mapped status values over applicable,
non-silent criteria; coverage is the share of applicable criteria with evidence. Both are
reported together. Fixtures are neutral inline models plus the ``_example`` pack (D-003).
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from core.aggregate import TopicScore, criterion_applies, score_topics
from core.assessment_store import CurrentAssessment, CurrentEvidence
from core.scope_pack import Criterion, Rubric, Status, Topic, load_scope_pack
from tests._small_example import small_example

EXAMPLE = small_example()


def status(status_id: str, value: float | None) -> Status:
    return Status(id=status_id, label=status_id.title(), value=value, color="grey")


SCALE = [
    status("strong", 3),
    status("standard", 2),
    status("weak", 1),
    status("silent", None),
    status("na", None),
]


def criterion(cid: str, *applies_to: str) -> Criterion:
    return Criterion(
        id=cid,
        question=f"Question for {cid}?",
        applies_to=list(applies_to) or ["agency"],
        statuses={},
    )


def topic(tid: str, *criteria: Criterion, segments: tuple[str, ...] = ()) -> Topic:
    return Topic(id=tid, label=tid.title(), segments=list(segments), criteria=list(criteria))


def rubric(*topics: Topic) -> Rubric:
    return Rubric(status_scale=SCALE, topics=list(topics))


def assessment(
    criterion_id: str,
    status_id: str,
    *grounded: bool,
    entity_id: int = 1,
    basis: str | None = None,
) -> CurrentAssessment:
    return CurrentAssessment(
        id=1,
        entity_id=entity_id,
        criterion_id=criterion_id,
        status=status_id,
        confidence=None,
        rationale="",
        rubric_version="test",
        extractor_model="model",
        verifier_model="model",
        decided_by="auto",
        route_kind="accept",
        run_id=1,
        created_at=datetime(2026, 1, 1, tzinfo=UTC),
        evidence=tuple(
            CurrentEvidence(chunk_id=i + 1, quote="quote", grounded=flag)
            for i, flag in enumerate(grounded)
        ),
        basis=basis,
    )


def test_score_is_mean_of_mapped_values() -> None:
    r = rubric(topic("quality", criterion("c1"), criterion("c2")))
    (score,) = score_topics(
        r, [assessment("c1", "strong"), assessment("c2", "standard")], ["agency"]
    )
    assert score == TopicScore(
        topic_id="quality", score=2.5, coverage=0.0, applicable=2, scored=2, evidenced=0
    )


def test_silent_excluded_from_score_but_counted_in_applicable_and_coverage() -> None:
    r = rubric(topic("quality", criterion("c1"), criterion("c2")))
    scores = score_topics(
        r,
        [assessment("c1", "strong", True), assessment("c2", "silent", True)],
        ["agency"],
    )
    assert scores == [
        TopicScore(topic_id="quality", score=3.0, coverage=1.0, applicable=2, scored=1, evidenced=2)
    ]


def test_na_status_removes_criterion_from_applicable() -> None:
    r = rubric(topic("quality", criterion("c1"), criterion("c2")))
    scores = score_topics(
        r,
        [assessment("c1", "na", True), assessment("c2", "strong", True)],
        ["agency"],
    )
    assert scores == [
        TopicScore(topic_id="quality", score=3.0, coverage=1.0, applicable=1, scored=1, evidenced=1)
    ]


def test_criterion_segment_filtering() -> None:
    r = rubric(
        topic(
            "quality",
            criterion("c1", "agency"),
            criterion("c2", "agency", "freelancer_network"),
        )
    )
    scores = score_topics(
        r,
        [assessment("c1", "strong"), assessment("c2", "standard")],
        ["freelancer_network"],
    )
    assert scores == [
        TopicScore(topic_id="quality", score=2.0, coverage=0.0, applicable=1, scored=1, evidenced=0)
    ]


def test_topic_segment_filtering() -> None:
    r = rubric(
        topic("agency_only", criterion("c1", "agency", "freelancer_network"), segments=("agency",)),
        topic("all", criterion("c2", "agency", "freelancer_network")),
    )
    scores = score_topics(
        r,
        [assessment("c1", "strong"), assessment("c2", "standard")],
        ["freelancer_network"],
    )
    assert [s.topic_id for s in scores] == ["agency_only", "all"]
    assert scores[0] == TopicScore(
        topic_id="agency_only", score=None, coverage=None, applicable=0, scored=0, evidenced=0
    )
    assert scores[1].score == 2.0


def test_unassessed_applicable_criterion_counts_only_in_applicable() -> None:
    r = rubric(topic("quality", criterion("c1"), criterion("c2")))
    scores = score_topics(r, [assessment("c1", "strong", True)], ["agency"])
    assert scores == [
        TopicScore(topic_id="quality", score=3.0, coverage=0.5, applicable=2, scored=1, evidenced=1)
    ]


def test_ungrounded_evidence_does_not_count_for_coverage() -> None:
    r = rubric(topic("quality", criterion("c1")))
    scores = score_topics(r, [assessment("c1", "strong", False, False)], ["agency"])
    assert scores == [
        TopicScore(topic_id="quality", score=3.0, coverage=0.0, applicable=1, scored=1, evidenced=0)
    ]


def test_zero_applicable_topic_has_no_score_and_no_coverage() -> None:
    r = rubric(topic("quality", criterion("c1", "freelancer_network")))
    scores = score_topics(r, [assessment("c1", "strong", True)], ["agency"])
    assert scores == [
        TopicScore(
            topic_id="quality", score=None, coverage=None, applicable=0, scored=0, evidenced=0
        )
    ]


def test_duplicate_assessment_for_one_criterion_raises() -> None:
    r = rubric(topic("quality", criterion("c1")))
    with pytest.raises(ValueError, match="c1"):
        score_topics(r, [assessment("c1", "strong"), assessment("c1", "weak")], ["agency"])


def test_unknown_status_raises_naming_criterion_and_status() -> None:
    r = rubric(topic("quality", criterion("c1")))
    with pytest.raises(ValueError, match="c1.*mystery|mystery.*c1"):
        score_topics(r, [assessment("c1", "mystery")], ["agency"])


def test_assessment_for_unknown_criterion_is_ignored() -> None:
    r = rubric(topic("quality", criterion("c1")))
    scores = score_topics(
        r,
        [assessment("c1", "strong"), assessment("ghost", "strong")],
        ["agency"],
    )
    assert scores == [
        TopicScore(topic_id="quality", score=3.0, coverage=0.0, applicable=1, scored=1, evidenced=0)
    ]


def test_topics_are_returned_in_rubric_order() -> None:
    r = rubric(topic("zeta", criterion("c1")), topic("alpha", criterion("c2")))
    scores = score_topics(r, [], ["agency"])
    assert [s.topic_id for s in scores] == ["zeta", "alpha"]


def test_example_pack_rubric_scores_agency() -> None:
    r = load_scope_pack(EXAMPLE).rubric
    scores = score_topics(
        r,
        [assessment("iso17100", "strong", True), assessment("public_terms", "standard", True)],
        ["agency"],
    )
    assert [s.topic_id for s in scores] == ["certification", "terms"]
    assert scores[0].score == 3.0
    assert scores[1].score == 2.0
    assert all(s.coverage == 1.0 for s in scores)


def test_criterion_applies_is_the_rule_score_topics_counts() -> None:
    crits = [criterion("a", "agency"), criterion("b", "network"), criterion("c", "agency", "other")]
    topics = [topic("open", *crits), topic("limited", *crits, segments=("network",))]
    for segments in ([], ["agency"], ["network"], ["agency", "network"], ["other"]):
        scores = score_topics(rubric(*topics), [], segments)
        assert [s.applicable for s in scores] == [
            sum(criterion_applies(t, c, segments) for c in t.criteria) for t in topics
        ]
    assert criterion_applies(topics[0], crits[0], ["agency"])
    assert not criterion_applies(topics[1], crits[0], ["agency"])


# --- SO-04 Q2 C: inferred values are out of scores unless the pack opts in -----------------


def test_inferred_assessment_is_applicable_but_not_scored_or_evidenced_by_default() -> None:
    r = rubric(topic("quality", criterion("c1"), criterion("c2")))
    scores = score_topics(
        r,
        [assessment("c1", "strong", True), assessment("c2", "weak", True, basis="inferred")],
        ["agency"],
    )
    assert scores == [
        TopicScore(topic_id="quality", score=3.0, coverage=0.5, applicable=2, scored=1, evidenced=1)
    ]


def test_inferred_assessment_scores_as_today_with_opt_in() -> None:
    r = rubric(topic("quality", criterion("c1"), criterion("c2")))
    scores = score_topics(
        r,
        [assessment("c1", "strong", True), assessment("c2", "weak", True, basis="inferred")],
        ["agency"],
        score_inferred=True,
    )
    assert scores == [
        TopicScore(topic_id="quality", score=2.0, coverage=1.0, applicable=2, scored=2, evidenced=2)
    ]


def test_inferred_na_still_counts_as_applicable_by_default() -> None:
    r = rubric(topic("quality", criterion("c1")))
    (score,) = score_topics(r, [assessment("c1", "na", basis="inferred")], ["agency"])
    assert score == TopicScore(
        topic_id="quality", score=None, coverage=0.0, applicable=1, scored=0, evidenced=0
    )


@pytest.mark.parametrize("basis", [None, "stated", "asserted"])
def test_null_stated_and_asserted_basis_score_unchanged(basis: str | None) -> None:
    r = rubric(topic("quality", criterion("c1")))
    (score,) = score_topics(r, [assessment("c1", "weak", True, basis=basis)], ["agency"])
    assert score == TopicScore(
        topic_id="quality", score=1.0, coverage=1.0, applicable=1, scored=1, evidenced=1
    )


def test_rubric_score_inferred_defaults_false_and_loads_when_set(tmp_path: Path) -> None:
    assert load_scope_pack(EXAMPLE).rubric.score_inferred is False
    pack = tmp_path / "pack"
    pack.mkdir()
    for name in ("scope.yaml", "rubric.yaml"):
        (pack / name).write_text((EXAMPLE / name).read_text())
    with (pack / "rubric.yaml").open("a") as fh:
        fh.write("\nscore_inferred: true\n")
    assert load_scope_pack(pack).rubric.score_inferred is True


# --- Upfront input validation (CORE-775C) ---------------------------------------------------


@pytest.mark.parametrize("bad_topic", [None, "quality", {}, criterion("c1")])
def test_criterion_applies_rejects_invalid_topic(bad_topic: object) -> None:
    with pytest.raises(ValueError, match="topic"):
        criterion_applies(bad_topic, criterion("c1"), ["agency"])  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_criterion", [None, "c1", {}, topic("quality", criterion("c1"))])
def test_criterion_applies_rejects_invalid_criterion(bad_criterion: object) -> None:
    with pytest.raises(ValueError, match="criterion"):
        criterion_applies(topic("quality", criterion("c1")), bad_criterion, ["agency"])  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_segments",
    [
        "agency",
        "",
        b"agency",
        b"",
        bytearray(b"agency"),
        None,
        123,
        (s for s in ["agency"]),
        ["agency", 1],
        [None],
    ],
)
def test_criterion_applies_rejects_invalid_segments(bad_segments: object) -> None:
    t = topic("quality", criterion("c1"))
    with pytest.raises(ValueError, match="segments"):
        criterion_applies(t, t.criteria[0], bad_segments)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_rubric", [None, "rubric", {}, topic("quality", criterion("c1"))])
def test_score_topics_rejects_invalid_rubric(bad_rubric: object) -> None:
    with pytest.raises(ValueError, match="rubric"):
        score_topics(bad_rubric, [], ["agency"])  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_segments",
    [
        "agency",
        "",
        b"agency",
        b"",
        bytearray(b"agency"),
        None,
        123,
        (s for s in ["agency"]),
        ["agency", 1],
        [None],
    ],
)
def test_score_topics_rejects_invalid_entity_segments(bad_segments: object) -> None:
    r = rubric(topic("quality", criterion("c1")))
    with pytest.raises(ValueError, match="entity_segments"):
        score_topics(r, [], bad_segments)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_flag", [0, 1, None, "true", "false", []])
def test_score_topics_rejects_non_bool_score_inferred(bad_flag: object) -> None:
    r = rubric(topic("quality", criterion("c1")))
    with pytest.raises(ValueError, match="score_inferred"):
        score_topics(r, [], ["agency"], score_inferred=bad_flag)  # type: ignore[arg-type]


@pytest.mark.parametrize("bad_assessments", ["c1", "", b"c1", b"", bytearray(b"c1"), None, 123])
def test_score_topics_rejects_invalid_assessments_container(bad_assessments: object) -> None:
    r = rubric(topic("quality", criterion("c1")))
    with pytest.raises(ValueError, match="assessments"):
        score_topics(r, bad_assessments, ["agency"])  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "bad_items",
    [
        [None],
        ["c1"],
        [123],
        [{"criterion_id": "c1", "status": "strong"}],
        [assessment("c1", "strong"), "bad"],
    ],
)
def test_score_topics_rejects_non_current_assessment_element(bad_items: list[object]) -> None:
    r = rubric(topic("quality", criterion("c1")))
    with pytest.raises(ValueError, match="CurrentAssessment"):
        score_topics(r, bad_items, ["agency"])  # type: ignore[arg-type]


def test_score_topics_validates_upfront_before_consuming_assessments() -> None:
    r = rubric(topic("quality", criterion("c1")))

    def _boom() -> object:
        raise AssertionError("assessments iterable must not be consumed before validation")
        yield  # pragma: no cover

    with pytest.raises(ValueError, match="rubric"):
        score_topics("bad", _boom(), ["agency"])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="entity_segments"):
        score_topics(r, _boom(), "agency")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="score_inferred"):
        score_topics(r, _boom(), ["agency"], score_inferred=1)  # type: ignore[arg-type]
