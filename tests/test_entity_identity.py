"""ES-01: the extractor knows which organisation it assesses (opt-in ``--entity-identity``).

Fixtures follow ``scopes/_example``: a group page listing two national sites, a page under the
unit's own path, and a parent-organisation case study.
"""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.orm import Session

from core import assess_staged
from core.assess import SILENT
from core.assess_staged import (
    ACTOR_GROUP,
    ACTOR_OTHER,
    ACTOR_UNIT,
    ATTRIBUTION_GROUP,
    OTHER_ORGANISATION,
    BatchUnit,
    EntityIdentity,
    apply_attribution,
    build_batch_prompt,
    build_staged_prompt,
)
from core.assessment_store import BASIS_INFERRED, BASIS_STATED, AssessmentRow
from core.inference_store import InferenceRow
from tests.test_assess_staged import (
    BARE_STAGED,
    ISO,
    RUBRIC,
    FakeLLM,
    brief,
    invoke,
    item,
    offering,
    store_brief,
)
from tests.test_cli_assess import assessments, engine, seed  # noqa: F401

IDENTITY = EntityIdentity("Acme Translations Finland", "acme.example")
GROUP_PAGE = (
    "Acme Group operates national sites: Acme Finland in Helsinki and Acme Sweden in "
    "Stockholm. Acme Sweden holds ISO 17100 certification."
)
UNIT_PATH_PAGE = "Our Helsinki team delivers certified translation under ISO 17100."
CASE_STUDY = "Case study: Acme Holding, our parent organisation, is ISO 17100 certified."


def _ext(chunk_id: int, quote: str, actor: str | None) -> dict[str, object]:
    q: dict[str, object] = {"chunk_id": chunk_id, "quote": quote}
    if actor is not None:
        q["actor"] = actor
    return {"status": "standard", "quotes": [q], "rationale": "Stated."}


def test_staged_prompt_names_entity_and_rule_only_with_identity() -> None:
    chunks = [(1, GROUP_PAGE)]
    off = build_staged_prompt(RUBRIC, ISO, chunks, brief(item()), [item()])
    on = build_staged_prompt(RUBRIC, ISO, chunks, brief(item()), [item()], identity=IDENTITY)
    assert "Acme Translations Finland" not in off and "actor" not in off
    assert "Acme Translations Finland" in on and "acme.example" in on
    assert "own path" in on and "group" in on
    head = on.split(assess_staged.EVIDENCE_BEGIN)[0]
    assert "Acme Translations Finland" in head  # identity sits outside the untrusted block


def test_batch_prompt_names_entity_and_rule_only_with_identity() -> None:
    packed = [(BatchUnit(ISO, ((1, GROUP_PAGE),), (item(),)), [(1, GROUP_PAGE)])]
    off = build_batch_prompt(RUBRIC, packed, brief(item()))
    on = build_batch_prompt(RUBRIC, packed, brief(item()), identity=IDENTITY)
    assert "Acme Translations Finland" not in off
    assert "Acme Translations Finland" in on and "acme.example" in on


def test_identity_schema_requires_actor_per_quote() -> None:
    schema = assess_staged.identity_schema(assess_staged._schema(RUBRIC, [1], False))
    quote = schema["properties"]["quotes"]["items"]  # type: ignore[index]
    assert quote["properties"]["actor"]["enum"] == [ACTOR_UNIT, ACTOR_GROUP, ACTOR_OTHER]
    assert "actor" in quote["required"]


def test_unit_path_quote_stays_stated() -> None:
    parsed = _ext(1, UNIT_PATH_PAGE, ACTOR_UNIT)
    ext = assess_staged._validate(parsed, RUBRIC, ISO, {1: UNIT_PATH_PAGE})
    out, attribution, reason = apply_attribution(ext, assess_staged.parse_actors(parsed))
    assert attribution is None and reason is None and len(out.quotes) == 1


def test_group_quote_is_group_attributed() -> None:
    parsed = _ext(1, "Acme Group operates national sites", ACTOR_GROUP)
    ext = assess_staged._validate(parsed, RUBRIC, ISO, {1: GROUP_PAGE})
    out, attribution, reason = apply_attribution(ext, assess_staged.parse_actors(parsed))
    assert attribution == ATTRIBUTION_GROUP and out.status == "standard" and reason is None


def test_other_organisation_quote_is_silent() -> None:
    parsed = _ext(1, "Acme Holding, our parent organisation, is ISO 17100 certified", ACTOR_OTHER)
    ext = assess_staged._validate(parsed, RUBRIC, ISO, {1: CASE_STUDY})
    out, attribution, reason = apply_attribution(ext, assess_staged.parse_actors(parsed))
    assert out.status == SILENT and out.quotes == () and reason == OTHER_ORGANISATION
    assert attribution is None


def test_unit_quote_wins_over_group_and_other_quotes_dropped() -> None:
    text = UNIT_PATH_PAGE + " " + GROUP_PAGE
    parsed = {
        "status": "standard",
        "quotes": [
            {"chunk_id": 1, "quote": "Acme Sweden holds ISO 17100 certification", "actor": "other"},
            {"chunk_id": 1, "quote": "Acme Group operates national sites", "actor": "group"},
            {"chunk_id": 1, "quote": "Our Helsinki team delivers", "actor": "unit"},
        ],
        "rationale": "r",
    }
    ext = assess_staged._validate(parsed, RUBRIC, ISO, {1: text})
    out, attribution, _ = apply_attribution(ext, assess_staged.parse_actors(parsed))
    assert attribution is None and [q.text for q in out.quotes] == ["Our Helsinki team delivers"]


# --- CLI: flag, hash, storage rule ----------------------------------------------------------------

VERIFIER = {"status": "standard", "self_quotes": [0], "reason": "Own delivery."}


def _run(db, text: str, quote: str, actor: str | None, *flags: str):  # noqa: ANN202
    eid, ids = seed(db, "acme", [text])
    store_brief(db, eid, [offering(ids[0])])
    llm = FakeLLM(_ext(ids[0], quote, actor))
    args = ("--entity", str(eid), "--criterion", "iso17100", *BARE_STAGED, *flags)
    return eid, llm, invoke(llm, FakeLLM(VERIFIER), *args), args


def test_cli_without_flag_prompt_and_storage_unchanged(engine) -> None:  # noqa: F811
    _, llm, result, _ = _run(engine, UNIT_PATH_PAGE, "Our Helsinki team delivers", None)
    assert result.exit_code == 0, result.output
    assert "Identity:" not in llm.prompts[0]
    [row] = assessments(engine)
    assert row.basis == BASIS_STATED


def test_cli_hash_changes_only_with_flag(engine) -> None:  # noqa: F811
    _, llm, result, args = _run(engine, UNIT_PATH_PAGE, "Our Helsinki team delivers", "unit")
    assert result.exit_code == 0, result.output
    again = invoke(llm, FakeLLM(VERIFIER), *args)
    assert "skipped 1" in again.output  # without the flag: done unit not re-run
    on = invoke(llm, FakeLLM(VERIFIER), *args, "--entity-identity")
    assert on.exit_code == 0, on.output
    assert "skipped 1" not in on.output
    assert "Identity:" in llm.prompts[-1] and "acme.example" in llm.prompts[-1]


def test_cli_unit_quote_stored_stated(engine) -> None:  # noqa: F811
    _, _, result, _ = _run(
        engine, UNIT_PATH_PAGE, "Our Helsinki team delivers", "unit", "--entity-identity"
    )
    assert result.exit_code == 0, result.output
    [row] = assessments(engine)
    assert (row.status, row.basis, row.route_confidence) == ("standard", BASIS_STATED, "high")


def test_cli_group_quote_stored_inferred_medium(engine) -> None:  # noqa: F811
    _, _, result, _ = _run(
        engine, GROUP_PAGE, "Acme Group operates national sites", "group", "--entity-identity"
    )
    assert result.exit_code == 0, result.output
    [row] = assessments(engine)
    assert (row.status, row.basis, row.route_confidence) == ("standard", BASIS_INFERRED, "medium")
    with Session(engine) as session:
        [inf] = session.scalars(sa.select(InferenceRow)).all()
        assert (inf.value_table, inf.value_id) == ("assessment", row.id)
        assert inf.ceiling in ("low", "medium")
        assert inf.rule_or_model == assess_staged.GROUP_INHERIT_RULE


def test_cli_other_organisation_stored_silent(engine) -> None:  # noqa: F811
    _, ver_llm, result, _ = _run(
        engine, CASE_STUDY, "Acme Holding, our parent organisation", "other", "--entity-identity"
    )
    assert result.exit_code == 0, result.output
    [row] = assessments(engine)
    assert (row.status, row.abstain_reason) == (SILENT, OTHER_ORGANISATION)
    with Session(engine) as session:
        assert session.scalars(sa.select(AssessmentRow)).one().id == row.id


def test_cli_batch_applies_identity_and_storage_rule(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", [GROUP_PAGE, CASE_STUDY])
    store_brief(engine, eid, [offering(ids[0])])
    answers = {
        "answers": [
            {
                "criterion_id": "iso17100",
                "status": "standard",
                "quotes": [
                    {
                        "chunk_id": ids[0],
                        "quote": "Acme Group operates national sites",
                        "actor": "group",
                    }
                ],
                "rationale": "r",
            },
            {
                "criterion_id": "public_terms",
                "status": "standard",
                "quotes": [
                    {
                        "chunk_id": ids[1],
                        "quote": "Acme Holding, our parent organisation",
                        "actor": "other",
                    }
                ],
                "rationale": "r",
            },
        ]
    }
    llm = FakeLLM(answers)
    args = ("--entity", str(eid), *BARE_STAGED, "--batch", "--entity-identity")
    result = invoke(llm, FakeLLM(VERIFIER), *args)
    assert result.exit_code == 0, result.output
    assert llm.purposes == [assess_staged.BATCH_PURPOSE]
    assert "Identity:" in llm.prompts[0]
    rows = {r.criterion_id: r for r in assessments(engine)}
    assert (rows["iso17100"].basis, rows["iso17100"].route_confidence) == (BASIS_INFERRED, "medium")


def test_cli_flag_needs_staged(engine) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", [UNIT_PATH_PAGE])
    args = ("--entity", str(eid), "--criterion", "iso17100", "--no-staged", "--entity-identity")
    result = invoke(FakeLLM({}), FakeLLM({}), *args)
    assert result.exit_code == 2 and "--entity-identity needs --staged" in result.output
