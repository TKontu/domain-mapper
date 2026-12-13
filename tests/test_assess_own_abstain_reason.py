"""SA-07: a gate ceiling keeps the extractor's own abstain reason next to the gate reason.

Offline only (fake model clients); ``scopes/_example`` and synthetic data only (D-003).
"""

from __future__ import annotations

import csv
import json

from typer.testing import CliRunner

from app import cli

from core import assess_staged
from core.assess import SILENT
from tests.test_assess_gate_ceiling_subject import BARE_STAGED, TEXT, VERIFIER
from tests.test_assess_staged import FakeLLM, invoke, offering, store_brief
from tests.test_cli_assess import EXAMPLE_SCOPE, assessments, engine, seed  # noqa: F401

SILENT_ANSWER = {"status": SILENT, "quotes": [], "rationale": "Not stated."}


def test_cli_gate_ceiling_stores_both_reasons(engine) -> None:  # noqa: F811
    eid, ids = seed(engine, "acme", [TEXT])
    store_brief(engine, eid, [offering(ids[0], confidence="low")])  # the gate ceiling applies
    result = invoke(
        FakeLLM(SILENT_ANSWER), FakeLLM(VERIFIER), "--entity", str(eid), "--criterion",
        "iso17100", *BARE_STAGED, "--gate-ceiling",
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    [row] = assessments(engine)
    assert row.status == SILENT
    assert row.abstain_reason == assess_staged.WEAK_DELIVERY_EVIDENCE  # gate reason, unchanged
    assert row.own_abstain_reason == assess_staged.NOT_ADDRESSED  # extractor's own reason


def test_cli_without_ceiling_leaves_own_reason_null(engine) -> None:  # noqa: F811
    eid, _ids = seed(engine, "acme", [TEXT])
    store_brief(engine, eid, [])
    result = invoke(
        FakeLLM(SILENT_ANSWER), FakeLLM(VERIFIER), "--entity", str(eid), "--criterion",
        "iso17100", *BARE_STAGED,
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    [row] = assessments(engine)
    assert row.own_abstain_reason is None


def test_export_shows_own_abstain_reason(engine, tmp_path) -> None:  # noqa: F811
    """SA-11: the JSON and CSV exports carry ``own_abstain_reason`` after ``support_judge``."""
    eid, ids = seed(engine, "acme", [TEXT])
    store_brief(engine, eid, [offering(ids[0], confidence="low")])
    result = invoke(
        FakeLLM(SILENT_ANSWER), FakeLLM(VERIFIER), "--entity", str(eid), "--criterion",
        "iso17100", *BARE_STAGED, "--gate-ceiling",
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    head = cli.EXPORT_CSV_HEADER
    assert head.index("own_abstain_reason") == head.index("support_judge") + 1
    for fmt in ("json", "csv"):
        out = tmp_path / f"e.{fmt}"
        res = CliRunner().invoke(
            cli.app, ["export", "--scope", EXAMPLE_SCOPE, "--format", fmt, "--out", str(out)]
        )
        assert res.exit_code == 0, res.output
        text = out.read_text()
        if fmt == "json":
            [rec] = [json.loads(line) for line in text.splitlines()]
        else:
            [rec] = list(csv.DictReader(text.splitlines()))
        assert rec["own_abstain_reason"] == assess_staged.NOT_ADDRESSED
