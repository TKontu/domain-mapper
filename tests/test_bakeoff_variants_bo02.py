"""Tests for ``scripts/bakeoff_variants.py`` (BO-02); offline, fake runner, ``scopes/_example``."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from core.entity_store import Entity
from core.runs import create_all

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_SCOPE = str(ROOT / "scopes" / "_example")
_spec = importlib.util.spec_from_file_location(
    "bakeoff_variants", ROOT / "scripts" / "bakeoff_variants.py"
)
assert _spec and _spec.loader
bv = importlib.util.module_from_spec(_spec)
sys.modules["bakeoff_variants"] = bv
_spec.loader.exec_module(bv)


class FakeRunner:
    def __init__(self, fail_on: set[int] | None = None) -> None:
        self.calls: list[tuple[list[str], dict[str, str]]] = []
        self.fail_on = fail_on or set()

    def __call__(self, cmd, env):
        self.calls.append((list(cmd), dict(env)))
        return 1 if len(self.calls) in self.fail_on else 0


@pytest.fixture
def setup(tmp_path):
    base = tmp_path / "base.db"
    engine = create_engine(f"sqlite:///{base}")
    create_all(engine)
    ids = {}
    with Session(engine) as session, session.begin():
        for domain in ("a.example", "b.example"):
            row = Entity(scope_id="example", name=domain, primary_domain=domain, status="in_scope")
            session.add(row)
            session.flush()
            ids[domain] = row.id
    engine.dispose()
    gold = tmp_path / "labels.jsonl"
    rows = [
        ("a.example", "certified_translation", "strong"),
        ("b.example", "iso17100", "weak"),
        ("missing.example", "public_terms", "strong"),
    ]
    gold.write_text(
        "".join(
            json.dumps({"primary_domain": d, "criterion_id": c, "status": s}) + "\n"
            for d, c, s in rows
        ),
        encoding="utf-8",
    )
    variants = tmp_path / "variants.yaml"
    write_variants(
        variants,
        [
            {"name": "n6", "args": ["--n", "6"]},
            {
                "name": "n8_rr",
                "args": ["--n", "8", "--rerank-model", "m"],
                "env": {"DM_X": "secretval"},
            },
        ],
    )
    out = tmp_path / "out"
    return {
        "base": base,
        "gold": gold,
        "variants": variants,
        "out": out,
        "ids": ids,
        "tmp": tmp_path,
    }


def write_variants(path, data):
    path.write_text(yaml.safe_dump(data), encoding="utf-8")


def argv(s, *extra):
    return [
        "--scope", EXAMPLE_SCOPE, "--base-db", str(s["base"]), "--variants", str(s["variants"]),
        "--out", str(s["out"]), "--gold", str(s["gold"]), *extra,
    ]  # fmt: skip


def test_dry_run_prints_plan_and_writes_nothing(setup, capsys):
    runner = FakeRunner()
    assert bv.main(argv(setup), runner) == 0
    out = capsys.readouterr().out
    assert "variant n6 pairs 2 skipped 1 args --n 6 env_keys -" in out
    assert "variant n8_rr pairs 2 skipped 1 args --n 8 --rerank-model m env_keys DM_X" in out
    assert "secretval" not in out
    assert not setup["out"].exists()
    assert runner.calls == []


def test_go_copies_and_runs_each_pair(setup, capsys):
    runner = FakeRunner()
    assert bv.main(argv(setup, "--go"), runner) == 0
    out = capsys.readouterr().out
    for name in ("n6", "n8_rr"):
        assert (setup["out"] / f"{name}.db").read_bytes() == setup["base"].read_bytes()
    assert len(runner.calls) == 4
    cmd, env = runner.calls[0]
    assert cmd == [
        "uv", "run", "landscape", "assess", "--scope", EXAMPLE_SCOPE,
        "--entity", str(setup["ids"]["a.example"]), "--criterion", "certified_translation",
        "--no-staged", "--n", "6",  # CV-15: variants pin the flat chain
    ]  # fmt: skip
    assert env["DM_DATABASE_URL"] == f"sqlite:///{(setup['out'] / 'n6.db').resolve()}"
    assert "DM_X" not in env
    cmd, env = runner.calls[3]
    assert cmd[-4:] == ["--n", "8", "--rerank-model", "m"]
    assert cmd[7:10] == [str(setup["ids"]["b.example"]), "--criterion", "iso17100"]
    assert env["DM_X"] == "secretval"
    assert env["DM_DATABASE_URL"].endswith("n8_rr.db")
    assert "PATH" in env  # process env inherited
    assert "variant n6 ok 2 failed 0" in out
    assert "secretval" not in out


def test_unknown_domain_skipped(setup, capsys):
    runner = FakeRunner()
    bv.main(argv(setup, "--go"), runner)
    assert "skipped 1" in capsys.readouterr().out
    assert all("public_terms" not in c for c, _ in runner.calls)


def test_failure_counted_and_continues(setup, capsys):
    runner = FakeRunner(fail_on={1})
    assert bv.main(argv(setup, "--go"), runner) == 1
    out = capsys.readouterr().out
    assert len(runner.calls) == 4
    assert "variant n6 ok 1 failed 1" in out
    assert "variant n8_rr ok 2 failed 0" in out


@pytest.mark.parametrize(
    "case",
    ["one_variant", "duplicate", "bad_name", "missing_base", "not_sqlite", "exists"],
)
def test_bad_input_exits_2_before_copy(setup, case, capsys):
    s = setup
    if case == "one_variant":
        write_variants(s["variants"], [{"name": "a", "args": []}])
    elif case == "duplicate":
        write_variants(s["variants"], [{"name": "a"}, {"name": "a"}])
    elif case == "bad_name":
        write_variants(s["variants"], [{"name": "a/b"}, {"name": "c"}])
    elif case == "missing_base":
        s["base"] = s["tmp"] / "nope.db"
    elif case == "not_sqlite":
        s["base"] = s["tmp"] / "text.db"
        s["base"].write_text("not a database", encoding="utf-8")
    elif case == "exists":
        s["out"].mkdir()
        (s["out"] / "n8_rr.db").write_bytes(b"old")
    runner = FakeRunner()
    assert bv.main(argv(s, "--go"), runner) == 2
    assert "error:" in capsys.readouterr().err
    assert runner.calls == []
    assert not (s["out"] / "n6.db").exists()


def test_force_overwrites_existing(setup):
    setup["out"].mkdir()
    (setup["out"] / "n6.db").write_bytes(b"old")
    assert bv.main(argv(setup, "--go", "--force"), FakeRunner()) == 0
    assert (setup["out"] / "n6.db").read_bytes() == setup["base"].read_bytes()


def test_bakeoff_command_lists_every_variant(setup, capsys):
    bv.main(argv(setup, "--go"), FakeRunner())
    line = next(x for x in capsys.readouterr().out.splitlines() if x.startswith("score: "))
    assert "landscape bakeoff --scope" in line
    assert f"--gold {setup['gold']}" in line
    for name in ("n6", "n8_rr"):
        assert f"--variant {name}=sqlite:///{(setup['out'] / f'{name}.db').resolve()}" in line
