"""SA-07: a gate ceiling keeps the extractor's own abstain reason next to the gate reason.

Offline only (fake model clients); ``scopes/_example`` and synthetic data only (D-003).
"""

from __future__ import annotations

from core import assess_staged
from core.assess import SILENT
from tests.test_assess_gate_ceiling_subject import BARE_STAGED, TEXT, VERIFIER
from tests.test_assess_staged import FakeLLM, invoke, store_brief
from tests.test_cli_assess import assessments, engine, seed  # noqa: F401

SILENT_ANSWER = {"status": SILENT, "quotes": [], "rationale": "Not stated."}


def test_cli_gate_ceiling_stores_both_reasons(engine) -> None:  # noqa: F811
    eid, _ids = seed(engine, "acme", [TEXT])
    store_brief(engine, eid, [])  # not_in_inventory: the gate ceiling applies
    result = invoke(
        FakeLLM(SILENT_ANSWER), FakeLLM(VERIFIER), "--entity", str(eid), "--criterion",
        "iso17100", *BARE_STAGED, "--gate-ceiling",
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    [row] = assessments(engine)
    assert row.status == SILENT
    assert row.abstain_reason == assess_staged.NOT_IN_INVENTORY  # gate reason, unchanged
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
