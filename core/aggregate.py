"""Topic scores and coverage over current assessments (ARCHITECTURE.md §10).

One :class:`TopicScore` per rubric topic, in rubric order. A criterion is *applicable* to an
entity when its topic applies to one of the entity's segments (an empty topic segment list means
all segments), its own ``applies_to`` intersects the entity's segments, and its current
assessment is not an explicit "does not apply" (status id ``na`` with a null scale value).

* ``scored`` counts applicable criteria whose assessment status maps to a non-null value; the
  topic ``score`` is the mean of those values. ``silent`` (or any other null-valued status that is
  not ``na``) stays applicable but is excluded from the score; ``silent`` is excluded even if a
  pack gives it a value, so a silent cell is never scored as 0 (CE-01).
* ``evidenced`` counts applicable criteria whose assessment has at least one grounded evidence
  item; ``coverage`` is ``evidenced / applicable``. Both figures are always reported together.

Callers pass the current assessments for one entity (normally one rubric version, so at most one
assessment per criterion id); a duplicate criterion id or a status outside ``rubric.status_scale``
raises :class:`ValueError`. Assessments for criterion ids outside the rubric are ignored.

An assessment whose ``basis`` is ``inferred`` (SO-04, D-014 Q2 C) is treated like a missing
assessment (applicable, not scored, not evidenced) unless ``score_inferred`` is true; callers pass
the pack's ``rubric.score_inferred`` (default false). Null, ``stated`` and ``asserted`` score as
before. Silent penalties and profile weights are later rows.

Unwired by design: the production caller is the later "scores CLI" row, which feeds
``iter_current_assessments`` for one entity. This loop consumes that iterable once and holds only
the per-criterion state of the rubric (bounded by rubric size).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Final

from core.assessment_store import BASIS_INFERRED, CurrentAssessment
from core.scope_pack import Criterion, Rubric, Topic

NA: Final = "na"
"""Status id meaning "does not apply" when its scale value is null."""
SILENT: Final = "silent"
"""Status id of a not-publicly-stated cell: never scored, whatever its scale value (CE-01)."""


@dataclass(frozen=True)
class TopicScore:
    """Score and coverage of one rubric topic for one entity."""

    topic_id: str
    score: float | None
    coverage: float | None
    applicable: int
    scored: int
    evidenced: int


def _validate_segments(name: str, segments: object) -> None:
    if isinstance(segments, (str, bytes, bytearray)) or not isinstance(segments, Collection):
        raise ValueError(f"{name} must be a collection of strings, got {type(segments).__name__}")
    for seg in segments:
        if not isinstance(seg, str):
            raise ValueError(f"{name} elements must be strings, got {type(seg).__name__}")


def criterion_applies(topic: Topic, criterion: Criterion, segments: Collection[str]) -> bool:
    """Whether ``criterion`` of ``topic`` applies to an entity in ``segments``.

    The segment part of *applicable* (module docstring), without the "does not apply" status.
    Callers: :func:`score_topics`, the pages of ``landscape mosaic`` (XP-307) and ``landscape
    assess --applicable-only`` (GAPS-782).
    """
    if not isinstance(topic, Topic):
        raise ValueError(f"topic must be a Topic, got {type(topic).__name__}")
    if not isinstance(criterion, Criterion):
        raise ValueError(f"criterion must be a Criterion, got {type(criterion).__name__}")
    _validate_segments("segments", segments)
    if topic.segments and not any(s in topic.segments for s in segments):
        return False
    return any(s in criterion.applies_to for s in segments)


def score_topics(
    rubric: Rubric,
    assessments: Iterable[CurrentAssessment],
    entity_segments: Collection[str],
    *,
    score_inferred: bool = False,
) -> list[TopicScore]:
    """Return one :class:`TopicScore` per rubric topic, in rubric order."""
    if not isinstance(rubric, Rubric):
        raise ValueError(f"rubric must be a Rubric, got {type(rubric).__name__}")
    _validate_segments("entity_segments", entity_segments)
    if not isinstance(score_inferred, bool):
        raise ValueError(f"score_inferred must be a bool, got {type(score_inferred).__name__}")
    if isinstance(assessments, (str, bytes, bytearray)) or not isinstance(assessments, Iterable):
        raise ValueError(
            "assessments must be an iterable of CurrentAssessment, "
            f"got {type(assessments).__name__}"
        )
    values = {status.id: status.value for status in rubric.status_scale}
    criteria = {criterion.id for topic in rubric.topics for criterion in topic.criteria}
    current: dict[str, CurrentAssessment] = {}
    for item in assessments:
        if not isinstance(item, CurrentAssessment):
            raise ValueError(
                f"assessments elements must be CurrentAssessment, got {type(item).__name__}"
            )
        if item.criterion_id not in criteria:
            continue
        if item.criterion_id in current:
            raise ValueError(f"duplicate assessment for criterion {item.criterion_id!r}")
        if item.status not in values:
            raise ValueError(f"criterion {item.criterion_id!r} has unknown status {item.status!r}")
        current[item.criterion_id] = item

    segments = set(entity_segments)
    scores: list[TopicScore] = []
    for topic in rubric.topics:
        applicable = scored = evidenced = 0
        total = 0.0
        for criterion in topic.criteria:
            if not criterion_applies(topic, criterion, segments):
                continue
            assessed = current.get(criterion.id)
            if assessed is not None and assessed.basis == BASIS_INFERRED and not score_inferred:
                assessed = None
            if assessed is not None and assessed.status == NA and values[assessed.status] is None:
                continue
            applicable += 1
            if assessed is None:
                continue
            value = values[assessed.status]
            if value is not None and assessed.status != SILENT:
                scored += 1
                total += value
            if any(evidence.grounded for evidence in assessed.evidence):
                evidenced += 1
        scores.append(
            TopicScore(
                topic_id=topic.id,
                score=total / scored if scored else None,
                coverage=evidenced / applicable if applicable else None,
                applicable=applicable,
                scored=scored,
                evidenced=evidenced,
            )
        )
    return scores
