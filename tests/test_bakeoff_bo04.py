"""BO-04: ``--fresh`` must reset assess skip-state so default-n/k variants reassess gold pairs.

Offline: temp SQLite, fake LLM, in-process CLI runner, neutral ``scopes/_example`` (D-003).
"""

from __future__ import annotations

import json
import os
import sqlite3
from unittest import mock

from test_bakeoff_variants_bo02 import bv

from tests.test_cli_assess import (  # noqa: F401  (engine fixture)
    CRIT,
    EXAMPLE_SCOPE,
    FakeLLM,
    _grounded,
    engine,
    invoke,
    seed,
)

TEXT = "Our general terms and conditions are published here."


def _count(db, sql):
    con = sqlite3.connect(db)
    try:
        return con.execute(sql).fetchone()[0]
    finally:
        con.close()


def test_fresh_default_variant_reassesses_done_pair(engine, tmp_path, capsys) -> None:
    eid, ids = seed(engine, "acme", [TEXT])
    assert invoke(FakeLLM(_grounded(ids)), "--entity", str(eid), "--criterion", CRIT).exit_code == 0
    engine.dispose()
    base = tmp_path / "dm.sqlite"
    gold = tmp_path / "labels.jsonl"
    gold.write_text(
        json.dumps({"primary_domain": "acme.example", "criterion_id": CRIT, "status": "strong"})
        + "\n"
    )
    variants = tmp_path / "variants.yaml"
    variants.write_text('- name: dflt\n  args: []\n- name: n12\n  args: ["--n", "12"]\n')
    out = tmp_path / "out"
    outputs: list[str] = []

    def runner(cmd, env):  # run the real assess CLI in-process against the copy
        args = cmd[cmd.index("assess") + 1 :]
        args = args[args.index("--scope") + 2 :]
        with mock.patch.dict(os.environ, {"DM_DATABASE_URL": env["DM_DATABASE_URL"]}):
            result = invoke(FakeLLM(_grounded(ids)), *args)
        outputs.append(result.output)
        return result.exit_code

    argv = [
        "--scope", EXAMPLE_SCOPE, "--base-db", str(base), "--variants", str(variants),
        "--out", str(out), "--gold", str(gold), "--go", "--fresh",
    ]  # fmt: skip
    assert bv.main(argv, runner) == 0
    assert all("skipped" not in o for o in outputs), outputs
    for name in ("dflt", "n12"):
        assert _count(out / f"{name}.db", "SELECT count(*) FROM assessment") == 1
    assert "fresh cleared 1" in capsys.readouterr().out


def test_unchanged_skip_line_says_why(engine) -> None:
    eid, ids = seed(engine, "acme", [TEXT])
    args = ("--entity", str(eid), "--criterion", CRIT)
    assert invoke(FakeLLM(_grounded(ids)), *args).exit_code == 0
    again = invoke(FakeLLM(_grounded(ids)), *args)
    assert again.output.splitlines() == ["skipped 1 unchanged"]
