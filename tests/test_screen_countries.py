"""GAPS-782 (d): ``landscape screen --layer`` tells the model the countries of the run."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session

from app import cli
from core import screen
from core.entity_store import STATUS_UNSCREENED, Entity
from core.runs import Run
from core.scope_pack import Layer, Rubric, Scope, ScopePack
from tests.test_screen_cli import (  # noqa: F401
    FakeLLM,
    answer,
    db_url,
    engine,
    entity_status,
    invoke,
    seed_entity,
    use_llm,
)

RUN_FOR = "This run is for these countries"


def _layer(layer_id: str, *countries: str) -> Layer:
    return Layer(
        id=layer_id, countries=list(countries), discovery_target="notable", rubric_depth="core"
    )


PACK = ScopePack(
    path=Path("pack"),
    scope=Scope(
        id="s",
        version="1",
        title="T",
        perspective="P",
        segments=[{"id": "a", "label": "A", "definition": "Does a."}],
        layers=[_layer("near", "XB", "XA", "XB"), _layer("all", "*"), _layer("mixed", "XA", "*")],
    ),
    rubric=Rubric(
        status_scale=[{"id": "ok", "label": "OK", "value": 1, "color": "green"}],
        topics=[
            {
                "id": "t",
                "label": "T",
                "criteria": [
                    {"id": "c", "question": "Q?", "applies_to": ["a"], "statuses": {"ok": "Yes."}}
                ],
            }
        ],
    ),
)


def _prompt(**kw: object) -> str:
    return screen.build_prompt(PACK, name="N", domain="n.example", text="Text", max_chars=99, **kw)  # type: ignore[arg-type]


def test_prompt_without_countries_is_unchanged_byte_for_byte() -> None:
    # sha256 of the prompt at the base commit (3704a49).
    assert hashlib.sha256(_prompt().encode()).hexdigest() == (
        "8535534ebc8e4e8e03ca9032531fb6348f4ae32dad3426a6c41f1cb2406fcf8a"
    )
    assert _prompt(countries=()) == _prompt()
    assert screen.PROMPT_VERSION == "v2"


def test_prompt_with_countries_adds_the_rule_before_the_evidence() -> None:
    prompt = _prompt(countries=("XA", "XB"))
    head, _, evidence = prompt.partition(screen.EVIDENCE_BEGIN)
    (line,) = [x for x in head.splitlines() if x.startswith(RUN_FOR)]
    assert prompt.replace(line + "\n", "") == _prompt()
    assert "XA, XB" in line and RUN_FOR not in evidence
    assert "itself shows that the entity belongs elsewhere, in_scope is false" in line
    assert "worldwide, or in a region that contains one of these countries, is such a link" in line
    assert "does not tell where the entity belongs, the country must not decide" in line


def test_countries_of_a_layer() -> None:
    assert screen.layer_countries(PACK, "near") == ("XA", "XB")
    assert screen.layer_countries(PACK, "all") == ()
    assert screen.layer_countries(PACK, "mixed") == ()
    with pytest.raises(ValueError, match="unknown layer id: far"):
        screen.layer_countries(PACK, "far")


def test_digest_is_unchanged_without_countries_and_apart_with_them() -> None:
    # literals of the base commit (3704a49)
    assert cli._screen_unit_digest("example", "some text") == (
        "074713c344161c0dd537812f98bf791710bb10b67ab6f3ce61f58c1f4c2f066b"
    )
    assert cli._screen_unit_digest("example", "some text", named_extractor="prov/model") == (
        "c13ce048725c9c11eedc876099403d2fc35ea83b4a88e817a9a919ab97b1d8d8"
    )
    for kw in ({}, {"cloud": True}, {"named_extractor": "prov/model"}):
        digests = {
            cli._screen_unit_digest("example", "some text", countries=c, **kw)  # type: ignore[arg-type]
            for c in ((), ("XA",), ("XB",), ("XA", "XB"))
        }
        assert len(digests) == 4
        assert cli._screen_unit_digest("example", "some text", **kw) in digests  # type: ignore[arg-type]


def _asked(engine, monkeypatch, *args: str) -> list[str]:  # noqa: F811
    """Run ``screen`` and return the prompts that it sent."""
    fake = FakeLLM({"Acme": answer()})
    use_llm(monkeypatch, fake)
    result = invoke(*args)
    assert result.exit_code == 0, result.output
    return [call["prompt"] for call in fake.calls]


def test_layer_reaches_the_prompt_and_a_wildcard_adds_nothing(engine, monkeypatch) -> None:  # noqa: F811
    for args, expected in (
        ((), None),
        (("--layer", "global"), None),
        (("--layer", "home"), "(country codes): XA."),
    ):
        with Session(engine) as session, session.begin():
            session.execute(sa.delete(Entity))
        seed_entity(engine, "Acme", [[(0, f"page text {args}")]])
        (prompt,) = _asked(engine, monkeypatch, *args)
        if expected is None:
            assert RUN_FOR not in prompt
        else:
            assert expected in prompt


def test_verdict_is_not_reused_with_without_or_for_another_layer(engine, monkeypatch) -> None:  # noqa: F811
    seed_entity(engine, "Acme", [[(0, "page text")]])
    again = "--rescreen-changed"
    assert len(_asked(engine, monkeypatch)) == 1
    # without -> with -> another layer -> without: each is a question of its own, asked once
    for args in (("--layer", "home"), ("--layer", "region"), (), ("--layer", "home"), ()):
        assert len(_asked(engine, monkeypatch, again, *args)) == 1, args
        assert _asked(engine, monkeypatch, again, *args) == [], args
    # a layer with ``*`` asks the same question as no layer
    assert _asked(engine, monkeypatch, again, "--layer", "global") == []


@pytest.mark.parametrize(("first", "then"), [((), ("--layer", "home")), (("--layer", "home"), ())])
def test_reset_entity_is_asked_again_in_both_directions(
    engine,  # noqa: F811
    monkeypatch,
    first: tuple[str, ...],
    then: tuple[str, ...],
) -> None:
    eid = seed_entity(engine, "Acme", [[(0, "page text")]])
    assert len(_asked(engine, monkeypatch, *first)) == 1
    with Session(engine) as session, session.begin():
        session.execute(sa.update(Entity).values(status=STATUS_UNSCREENED))
    (prompt,) = _asked(engine, monkeypatch, *then)
    assert (RUN_FOR in prompt) is bool(then)
    assert entity_status(engine, eid) == "in_scope"


def test_run_with_countries_says_that_the_last_verdict_counts_for_the_scope(
    engine, monkeypatch
) -> None:  # noqa: F811
    seed_entity(engine, "Acme", [[(0, "page text")]])
    use_llm(monkeypatch, FakeLLM({"Acme": answer()}))
    assert "countries" not in invoke().output
    plain = invoke("--layer", "home")
    assert "screened 0 skipped 0 errors 0" in plain.output
    assert "countries of this run: XA; " in plain.stderr
    one = "an entity has one status for the whole scope, from its last screening"
    assert one in plain.stderr
    assert "entities already screened keep theirs, whatever layer it was for" in plain.stderr
    assert "--rescreen-changed" in plain.stderr
    again = invoke("--layer", "home", "--rescreen-changed")
    assert one in again.stderr and "keep theirs" not in again.stderr


def test_unknown_layer_is_refused_before_any_run(engine, monkeypatch) -> None:  # noqa: F811
    eid = seed_entity(engine, "Acme", [[(0, "page text")]])
    use_llm(monkeypatch, FakeLLM({}))
    for args in ((), ("--dry-run",)):
        result = invoke("--layer", "nope", *args)
        assert result.exit_code == 2, result.output
        assert "error: unknown layer id: nope" in result.output
        assert "stage: screen" not in result.output
    plan = invoke("--layer", "home", "--dry-run")
    assert plan.exit_code == 0 and "layer: home" in plan.output
    with Session(engine) as session:
        assert session.scalars(sa.select(Run)).all() == []
    assert entity_status(engine, eid) == STATUS_UNSCREENED
