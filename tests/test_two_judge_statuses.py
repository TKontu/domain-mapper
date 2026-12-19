"""GAPS-782 (b): ``further_two_judge_statuses`` of the rubric adds statuses that need two judges."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import sqlalchemy as sa
import yaml
from typer.testing import CliRunner

from app import cli
from core import assess
from core import entity_merge as em
from core import support_check as sc
from core.assessment_store import AssessmentRow
from core.scope_pack import ScopePack, load_scope_pack
from tests.test_cli_export_csv import EXAMPLE_SCOPE as EXPORT_SCOPE
from tests.test_entity_merge import _pair, _status
from tests.test_export_support import answer
from tests.test_publish_gate import rows_of, setup
from tests.test_support_check import _item
from tests.test_understand import EXAMPLE_SCOPE, engine, seed  # noqa: F401

NEEDS = (sc.UNVERIFIED, sc.NEEDS_SECOND_JUDGE)
SHOWN = (sc.PUBLISHED, None)


def _scope(tmp_path: Path, ids: list[str] | None, base: str | Path = EXAMPLE_SCOPE) -> Path:
    """A copy of ``base`` with ``further_two_judge_statuses: ids`` (``None``: without the field)."""
    scope = tmp_path / f"scope-{'none' if ids is None else '-'.join(ids) or 'empty'}"
    shutil.copytree(base, scope)
    path = scope / "rubric.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert "further_two_judge_statuses" not in data
    if ids is not None:
        data["further_two_judge_statuses"] = ids
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return scope


def _gate(pack: ScopePack, status: str, basis: str | None = None, judges=("beta-1",)):
    return sc.publish_decision(
        status,
        basis,
        True,
        sc.CONFIRMED,
        judges,
        "alpha-1",
        two_judge=sc.two_judge_ids(pack.rubric),
    )


@pytest.mark.parametrize("ids", [None, []])
def test_absent_or_empty_field_keeps_the_two_ids(tmp_path: Path, ids: list[str] | None) -> None:
    pack = load_scope_pack(_scope(tmp_path, ids))
    assert pack.rubric.further_two_judge_statuses == []
    assert sc.two_judge_ids(pack.rubric) == {"strong", "red_flag"}
    assert _gate(pack, "strong") == _gate(pack, "red_flag") == NEEDS
    assert _gate(pack, "standard") == SHOWN
    # a reader without a pack keeps the same rule
    assert sc.publish_decision("strong", None, True, sc.CONFIRMED, ("beta-1",), "alpha-1") == NEEDS


def test_listed_ids_are_added_to_the_two_for_status_and_basis(tmp_path: Path) -> None:
    pack = load_scope_pack(_scope(tmp_path, ["standard"]))
    assert sc.two_judge_ids(pack.rubric) == {"strong", "red_flag", "standard"}
    assert _gate(pack, "strong") == _gate(pack, "red_flag") == NEEDS  # D-017: never waived
    assert _gate(pack, "standard") == _gate(pack, "weak", "standard") == NEEDS
    assert _gate(pack, "weak") == SHOWN
    assert _gate(pack, "standard", judges=("beta-1", "gamma:7b")) == SHOWN


def _validate(scope: Path):
    return CliRunner().invoke(cli.app, ["validate", "--scope", str(scope)])


def test_validate_names_file_field_and_unknown_id(tmp_path: Path) -> None:
    result = _validate(_scope(tmp_path, ["strong", "nope"]))
    assert result.exit_code == 1, result.output
    assert "rubric.yaml: further_two_judge_statuses references unknown id(s): nope" in result.output
    good = _validate(_scope(tmp_path, ["weak"]))
    assert good.exit_code == 0, good.output


def test_validate_refuses_statuses_that_are_never_published(tmp_path: Path) -> None:
    assert sc._NOT_PUBLISHABLE == {"silent", "na", "not_stated"}
    for status in sorted(sc._NOT_PUBLISHABLE):
        scope = _scope(tmp_path, ["weak", status])
        path = scope / "rubric.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        if status not in {s["id"] for s in data["status_scale"]}:
            data["status_scale"].append(
                {"id": status, "label": "None", "value": None, "color": "white"}
            )
            path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
        result = _validate(scope)
        assert result.exit_code == 1, result.output
        assert (
            f"rubric.yaml: further_two_judge_statuses lists {status}, which is never published"
            in result.output
        )


def test_field_changes_no_hash_key_prompt_or_version(tmp_path: Path, engine) -> None:  # noqa: F811
    eid, _ = seed(engine, "acme", {"/terms": ["Some text."]})

    def asked(pack: ScopePack) -> list[object]:
        criteria = [c for t in pack.rubric.topics for c in t.criteria]
        return [
            (
                c.canonical_sha256(),
                cli._assess_unit_hash(engine, pack, c, eid, 5, 20, None, None)[0],
                assess.build_prompt(pack.rubric, c, [(1, "Some text.")]),
                sc.build_prompt(c, "strong", "E", _item(), pack.rubric.offerings),
                sc.criterion_versions(c),
            )
            for c in criteria
        ] + [sc.judge_versions(pack.rubric)]

    today = asked(load_scope_pack(EXAMPLE_SCOPE))
    for ids in (None, [], ["weak"]):
        assert asked(load_scope_pack(_scope(tmp_path, ids))) == today


@pytest.mark.parametrize("fmt", ["json", "csv"])
def test_export_gate_goes_by_the_pack(tmp_path: Path, engine, monkeypatch, fmt: str) -> None:  # noqa: F811
    ids = setup(engine)  # "one": strong, confirmed by one judge; "pub": moderate, by one judge
    with engine.begin() as conn:
        conn.execute(
            sa.update(AssessmentRow).where(AssessmentRow.id == ids["pub"]).values(status="standard")
        )
    monkeypatch.setattr(cli, "_open_engine", lambda settings: engine)

    def publish(listed: list[str] | None) -> dict[str, tuple[str, str | None]]:
        scope = _scope(tmp_path, listed, EXPORT_SCOPE)
        out = tmp_path / f"{scope.name}.{fmt}"
        args = ["export", "--scope", str(scope), "--format", fmt, "--out", str(out)]
        result = CliRunner().invoke(cli.app, [*args, "--publish-gate"])
        assert result.exit_code == 0, result.output
        rows, _ = rows_of(out, fmt)
        return {
            k: (rows[ids[k]]["publish"], rows[ids[k]]["withheld_reason"] or None)
            for k in ("one", "pub")
        }

    assert publish(None) == {"one": NEEDS, "pub": SHOWN}
    assert publish([]) == {"one": NEEDS, "pub": SHOWN}
    assert publish(["standard"]) == {"one": NEEDS, "pub": NEEDS}


def test_entity_merge_goes_by_the_pack(tmp_path: Path, engine, monkeypatch) -> None:  # noqa: F811
    source, target, source_cell, target_cell = _pair(engine)
    _status(engine, target_cell, "strong")
    _status(engine, source_cell, "standard")
    with engine.begin() as conn:
        evidence = dict(conn.execute(sa.text("SELECT assessment_id, id FROM evidence")).all())
    for cell in (source_cell, target_cell):
        answer(engine, cell, evidence[cell], "yes", "yes", model="beta-1")
    monkeypatch.setattr(cli, "_open_engine", lambda settings: engine)

    def kept(listed: list[str] | None) -> str:
        args = ["entity-merge", "--scope", str(_scope(tmp_path, listed))]
        args += ["--source", str(source), "--into", str(target)]
        result = CliRunner().invoke(cli.app, args)
        assert result.exit_code == 0, result.output
        (line,) = [x for x in result.output.splitlines() if x.startswith("conflict ")]
        return line.split(" kept ")[1].split(" ")[0]

    assert kept(None) == "source"  # strong has one judge only, so the standard cell is stronger
    assert kept([]) == "source"
    assert kept(["standard"]) == "target"  # neither is published, so the stronger status counts
    assert em.merge_entities(engine, "example", source, target).conflicts[0].kept == "source"


def test_judge_family_message_names_no_status(monkeypatch, tmp_path: Path) -> None:
    from core import model_routing as mr
    from core.config import load_settings

    monkeypatch.setenv("DM_EXTRACTOR_MODEL", "gateway/alpha-1")
    monkeypatch.setenv("DM_JUDGE_MODEL", "gateway/beta-1")
    monkeypatch.setenv("DM_JUDGE2_MODEL", "gateway/beta-2")
    with pytest.raises(mr.ModelRoutingError, match="two judges") as caught:
        mr.check_independence(load_settings(tmp_path / "none.env"), mr.JUDGE)
    assert "strong" not in str(caught.value) and "red_flag" not in str(caught.value)
