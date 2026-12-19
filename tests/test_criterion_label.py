"""GAPS-782 (a): the display ``label`` of a criterion and the rule text of the topic map."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from app import cli
from core import support_check as sc
from core.brief_store import current_briefs
from core.review_site import entity_page
from core.scope_pack import Criterion, Rubric, ScopePack, Status, load_scope_pack
from core.topic_map import (
    TopicSpec,
    fill_jsonl_columns,
    rubric_topic_columns,
    rubric_topics_from_pack,
)
from tests.test_assess_staged import offering, store_brief
from tests.test_cli_assess import EXAMPLE_SCOPE, engine, seed  # noqa: F401

PACK = load_scope_pack(EXAMPLE_SCOPE)
CRIT = PACK.rubric.topics[0].criteria[0]


def _pack(*, scale: list[Status] | None = None, **update: Any) -> ScopePack:
    """The example pack with ``update`` on its first criterion."""
    topic = PACK.rubric.topics[0]
    changed = Criterion.model_validate({**CRIT.model_dump(), **update})
    topics = [topic.model_copy(update={"criteria": [changed, *topic.criteria[1:]]})]
    rubric = PACK.rubric.model_copy(
        update={
            "topics": [*topics, *PACK.rubric.topics[1:]],
            "status_scale": scale or PACK.rubric.status_scale,
        }
    )
    return PACK.model_copy(update={"rubric": Rubric.model_validate(rubric.model_dump())})


def _first(pack: ScopePack) -> Criterion:
    return pack.rubric.topics[0].criteria[0]


def test_label_is_the_column_label_and_without_it_the_id_stays() -> None:
    assert rubric_topics_from_pack(PACK)[0].label == CRIT.id.replace("_", " ")
    pack = _pack(label="Certified to the standard")
    specs = rubric_topics_from_pack(pack)
    assert specs[0].label == "Certified to the standard"
    assert specs[0].id == CRIT.id
    columns, _ = rubric_topic_columns(
        specs, [{"entity_id": 1, "criterion_id": CRIT.id, "status": "strong"}]
    )
    assert columns[0].label == "Certified to the standard" and 1 in columns[0].cells


def test_label_stays_out_of_canonical_json_and_every_version() -> None:
    pack = _pack(label="Certified to the standard")
    changed = _first(pack)
    assert CRIT.label is None and changed.label == "Certified to the standard"
    assert changed.canonical_json() == CRIT.canonical_json()
    assert changed.canonical_sha256() == CRIT.canonical_sha256()
    assert sc.criterion_versions(changed) == sc.criterion_versions(CRIT)


@pytest.mark.parametrize("staged", [False, True])
def test_label_leaves_the_assess_unit_hash_unchanged(engine, staged: bool) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", ["Some text."])
    store_brief(engine, eid, [offering(ids[0])])
    kw = {"staged": staged, "brief": next(iter(current_briefs(engine, [eid]))) if staged else None}
    pack = _pack(label="Certified to the standard")
    before = cli._assess_unit_hash(engine, PACK, CRIT, eid, 5, 20, None, None, **kw)
    after = cli._assess_unit_hash(engine, pack, _first(pack), eid, 5, 20, None, None, **kw)
    assert after == before


@pytest.mark.parametrize("bad", ["", "  ", "a\nb", "a\rb", f"a{chr(0x2028)}b", "a\n", 1])
def test_label_must_be_a_non_blank_single_line(bad: Any) -> None:
    with pytest.raises(ValidationError, match="label"):
        _pack(label=bad)


def test_rule_is_the_question_and_the_status_texts_with_the_labels_of_the_scale() -> None:
    scale = [
        s.model_copy(update={"label": "Best"}) if s.id == "strong" else s
        for s in PACK.rubric.status_scale
    ]
    # written out of scale order and over two lines: shown in scale order, on one line
    pack = _pack(scale=scale, statuses={"weak": "Only\n  a claim.", "strong": "In the register."})
    spec = rubric_topics_from_pack(pack)[0]
    assert spec.rule == f"{CRIT.question} | Best: In the register. | Weak: Only a claim."


def test_rule_text_of_the_pack_is_escaped_on_the_page() -> None:
    xss = "<script>alert(1)</script>"
    pack = _pack(question=f"Q {xss}?", statuses={"strong": f"S {xss}"}, label=f"L {xss}")
    columns, _ = rubric_topic_columns(
        rubric_topics_from_pack(pack),
        [{"entity_id": 1, "criterion_id": CRIT.id, "status": "strong"}],
    )
    page = entity_page("<html><body><h1>One</h1></body></html>", columns, 1)
    assert "<script>alert" not in page
    escaped = "&lt;script&gt;alert(1)&lt;/script&gt;"
    assert f"rule: Q {escaped}? | Strong: S {escaped}" in page
    assert f"L {escaped}" in page


@pytest.mark.parametrize("name", ["public_terms", "public terms", "Public Terms", "Terms online"])
def test_rows_with_the_heading_from_before_the_label_still_match(name: str) -> None:
    specs = [TopicSpec(id="public_terms", label="Terms online", category="t", category_label="T")]
    fill = {"entity_id": 1, "topic": name, "state": "known", "quote": "Q."}
    columns, _, _ = fill_jsonl_columns(specs, [fill])
    assert 1 in columns[0].cells


def test_an_id_or_a_label_wins_over_the_old_heading_of_another_topic() -> None:
    specs = [
        TopicSpec(id="public_terms", label="Terms online", category="t", category_label="T"),
        TopicSpec(id="other", label="Public terms", category="t", category_label="T"),
    ]
    for name in ("Public terms", "public terms"):
        fill = {"entity_id": 1, "topic": name, "state": "known", "quote": "Q."}
        columns, _, _ = fill_jsonl_columns(specs, [fill])
        assert [1 in c.cells for c in columns] == [False, True]
