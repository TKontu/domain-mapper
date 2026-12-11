"""SA-09: the assessment export carries each voted cell's per-sample statuses.

Offline only (fake model clients); ``scopes/_example`` and synthetic data only (D-003).
"""

from __future__ import annotations

import csv
import json

from typer.testing import CliRunner

from app import cli
from tests.test_assess_gate_ceiling_subject import BARE_STAGED, TEXT, VERIFIER
from tests.test_assess_staged import FakeLLM, invoke, offering, store_brief
from tests.test_cli_assess import EXAMPLE_SCOPE, engine, seed  # noqa: F401


def _answer(status: str, chunk_id: int) -> dict[str, object]:
    return {"status": status, "quotes": [{"chunk_id": chunk_id, "quote": TEXT}], "rationale": "x"}


STAGED_NO_VOTE = BARE_STAGED[: BARE_STAGED.index("--quote-vote")]


def test_export_shows_vote_statuses_sa09(engine, tmp_path) -> None:  # noqa: F811
    voted, ids = seed(engine, "acme", [TEXT])
    single, ids2 = seed(engine, "beta", [TEXT])
    store_brief(engine, voted, [offering(ids[0])])
    store_brief(engine, single, [offering(ids2[0])])
    res = invoke(
        FakeLLM(*(_answer(s, ids[0]) for s in ("standard", "weak", "weak"))),
        FakeLLM(VERIFIER), "--entity", str(voted),
        "--criterion", "iso17100", *STAGED_NO_VOTE, "--quote-vote", "3",
    )  # fmt: skip
    assert res.exit_code == 0, res.output
    res = invoke(
        FakeLLM(_answer("standard", ids2[0])), FakeLLM(VERIFIER), "--entity", str(single),
        "--criterion", "iso17100", *BARE_STAGED,
    )  # fmt: skip
    assert res.exit_code == 0, res.output
    assert cli.EXPORT_CSV_HEADER[-1] == "vote_statuses"
    for fmt in ("json", "csv"):
        out = tmp_path / f"e.{fmt}"
        res = CliRunner().invoke(
            cli.app, ["export", "--scope", EXAMPLE_SCOPE, "--format", fmt, "--out", str(out)]
        )
        assert res.exit_code == 0, res.output
        text = out.read_text()
        if fmt == "json":
            recs = [json.loads(line) for line in text.splitlines()]
            want = {voted: ["standard", "weak", "weak"], single: []}
        else:
            recs = list(csv.DictReader(text.splitlines()))
            want = {voted: "standard;weak;weak", single: ""}
        got = {int(r["entity_id"]): r["vote_statuses"] for r in recs}
        assert got == want
