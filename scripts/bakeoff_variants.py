#!/usr/bin/env python3
"""Prepare and fill one SQLite run database per bake-off variant (BO-02).

``bakeoff_variants.py --scope S --base-db PATH --variants FILE --out DIR [--gold FILE] [--go]
[--force]``. FILE is YAML: a list of ``{name, args: [assess CLI args], env: {KEY: VALUE}}``.
For each variant the base SQLite DB is copied to ``DIR/NAME.db`` and ``uv run landscape assess
--scope S --entity ID --criterion C <args>`` runs once per gold pair whose primary domain
resolves to an entity, with ``DM_DATABASE_URL=sqlite:///DIR/NAME.db`` plus the variant env merged
over the process env. Env values are never printed, only keys. Without ``--go`` it is a dry run:
the plan is printed and nothing is written. After ``--go`` per-variant ok/failed counts and the
``landscape bakeoff`` command scoring the variants (BO-01) are printed; it carries ``--since T``
with T the UTC time captured before the first copy, so cost/calls count only the variants' own
``llm_call`` rows (BO-03). With ``--fresh`` (BO-03) each copied DB first loses its assessment rows
for the resolvable gold pairs (evidence, assessment_retrieval, then assessment; one transaction
per copy; the base DB is never written) and their ``assess`` work_unit skip-state (BO-04), so
every variant assesses those pairs from scratch.

Exit codes: 0 ok, 1 any assess call failed, 2 bad input (checked before any copy).
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402

from core.entity_store import iter_entities  # noqa: E402
from core.gold_set import GoldSetError, load_gold_set  # noqa: E402
from core.scope_pack import ScopePackError, load_scope_pack  # noqa: E402

NAME_RE = re.compile(r"[A-Za-z0-9_-]+")
SQLITE_MAGIC = b"SQLite format 3\x00"
ENV_KEY = "DM_DATABASE_URL"  # core.config: ENV_PREFIX "DM_" + raw("DATABASE_URL")

Runner = Callable[[list[str], Mapping[str, str]], int]


@dataclass
class Variant:
    name: str
    args: list[str]
    env: dict[str, str] = field(default_factory=dict)


class InputError(Exception):
    """Bad input; exit 2."""


def subprocess_runner(cmd: list[str], env: Mapping[str, str]) -> int:
    """Run one assess call; output passes through; return its exit code."""
    return subprocess.run(cmd, env=dict(env), check=False).returncode


def load_variants(path: Path) -> list[Variant]:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise InputError(f"cannot read variants file: {exc}") from None
    if not isinstance(raw, list):
        raise InputError("variants file must be a YAML list")
    variants: list[Variant] = []
    seen: set[str] = set()
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise InputError(f"variant {i}: expected a mapping")
        name = item.get("name")
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            raise InputError(f"variant {i}: name must match [A-Za-z0-9_-]+")
        if name in seen:
            raise InputError(f"duplicate variant name: {name}")
        seen.add(name)
        args = item.get("args") or []
        if not isinstance(args, list):
            raise InputError(f"variant {name}: args must be a list")
        env = item.get("env") or {}
        if not isinstance(env, dict):
            raise InputError(f"variant {name}: env must be a mapping")
        variants.append(
            Variant(name, [str(a) for a in args], {str(k): str(v) for k, v in env.items()})
        )
    if len(variants) < 2:
        raise InputError("at least two variants are required")
    return variants


def check_base_db(path: Path) -> None:
    if not path.is_file():
        raise InputError(f"base database not found: {path}")
    with path.open("rb") as handle:
        if handle.read(len(SQLITE_MAGIC)) != SQLITE_MAGIC:
            raise InputError(f"base database is not SQLite: {path}")


def resolve_pairs(
    base_db: Path, scope_id: str, gold: Path, statuses: set[str]
) -> tuple[list[tuple[int, str]], int]:
    """Return (entity id, criterion) pairs resolvable in ``base_db`` and the skipped count."""
    try:
        labels = list(load_gold_set(gold, statuses))
    except FileNotFoundError:
        raise InputError(f"gold file not found: {gold}") from None
    except (GoldSetError, OSError, UnicodeDecodeError) as exc:
        raise InputError(str(exc)) from None
    engine = create_engine(f"sqlite:///{base_db.resolve()}")
    try:
        ids = {ref.primary_domain: ref.id for ref in iter_entities(engine, scope_id)}
    finally:
        engine.dispose()
    pairs: list[tuple[int, str]] = []
    skipped = 0
    for label in labels:
        entity_id = ids.get(label.primary_domain)
        if entity_id is None:
            skipped += 1
        else:
            pairs.append((entity_id, label.criterion_id))
    return pairs, skipped


def clear_gold_assessments(db: Path, pairs: Sequence[tuple[int, str]]) -> int:
    """Delete assessments (and dependents, FK-safe) for ``pairs`` in ``db``; return the count.

    The pairs' ``assess`` work_unit rows (unit key ``<entity_id>:<criterion_id>``) are deleted
    too (BO-04), so no variant skips a cleared pair as already done for the same input hash.

    ``evidence`` and ``assessment_retrieval`` reference ``assessment.id``; they go first. All
    deletes run in one transaction; on error nothing is removed.
    """
    con = sqlite3.connect(db)
    try:
        with con:
            con.execute("CREATE TEMP TABLE fresh_pair (entity_id INTEGER, criterion_id TEXT)")
            con.executemany("INSERT INTO fresh_pair VALUES (?, ?)", pairs)
            con.execute(
                "CREATE TEMP TABLE fresh_id AS SELECT a.id AS id FROM assessment a "
                "JOIN fresh_pair p ON a.entity_id = p.entity_id AND a.criterion_id = p.criterion_id"
            )
            # BO-04: drop the pairs' ``assess`` skip-state too; otherwise a variant whose unit
            # hash matches the base run (e.g. default --n/--k) skips and writes no assessment.
            con.execute(
                "DELETE FROM work_unit WHERE stage = 'assess' AND unit_key IN "
                "(SELECT CAST(entity_id AS TEXT) || ':' || criterion_id FROM fresh_pair)"
            )
            con.execute("DELETE FROM evidence WHERE assessment_id IN (SELECT id FROM fresh_id)")
            con.execute(
                "DELETE FROM assessment_retrieval WHERE assessment_id IN (SELECT id FROM fresh_id)"
            )
            return con.execute(
                "DELETE FROM assessment WHERE id IN (SELECT id FROM fresh_id)"
            ).rowcount
    finally:
        con.close()


def db_url(path: Path) -> str:
    return f"sqlite:///{path.resolve()}"


def main(argv: Sequence[str] | None = None, runner: Runner = subprocess_runner) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scope", required=True, type=Path)
    parser.add_argument("--base-db", required=True, type=Path)
    parser.add_argument("--variants", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--gold", type=Path, default=None)
    parser.add_argument("--go", action="store_true", help="Run (default: dry run).")
    parser.add_argument("--force", action="store_true", help="Overwrite DIR/NAME.db.")
    parser.add_argument(
        "--fresh", action="store_true", help="Delete gold-pair assessments in each copy first."
    )
    ns = parser.parse_args(argv)
    try:
        variants = load_variants(ns.variants)
        check_base_db(ns.base_db)
        try:
            pack = load_scope_pack(ns.scope)
        except ScopePackError as exc:
            raise InputError(f"scope pack: {exc}") from None
        if not ns.force:
            for v in variants:
                target = ns.out / f"{v.name}.db"
                if target.exists():
                    raise InputError(f"{target} exists (use --force)")
        gold = ns.gold if ns.gold is not None else ns.scope / "gold" / "labels.jsonl"
        statuses = {s.id for s in pack.rubric.status_scale}
        pairs, skipped = resolve_pairs(ns.base_db, pack.scope.id, gold, statuses)
    except InputError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    for v in variants:
        keys = ",".join(sorted(v.env)) or "-"
        print(
            f"variant {v.name} pairs {len(pairs)} skipped {skipped} "
            f"args {' '.join(v.args) or '-'} env_keys {keys}" + (" fresh" if ns.fresh else "")
        )
    if not ns.go:
        print("dry run: no files written (pass --go to run)")
        return 0

    since = datetime.now(UTC).isoformat(timespec="seconds")
    ns.out.mkdir(parents=True, exist_ok=True)
    any_failed = False
    for v in variants:
        target = ns.out / f"{v.name}.db"
        shutil.copyfile(ns.base_db, target)
        if ns.fresh:
            cleared = clear_gold_assessments(target, pairs)
            print(f"variant {v.name} fresh cleared {cleared}")
        env = {**os.environ, **v.env, ENV_KEY: db_url(target)}
        ok = failed = 0
        for entity_id, criterion in pairs:
            cmd = [
                "uv",
                "run",
                "landscape",
                "assess",
                "--scope",
                str(ns.scope),
                "--entity",
                str(entity_id),
                "--criterion",
                criterion,
                "--no-staged",
                *v.args,
            ]  # fmt: skip  (CV-15: variants measure the flat chain)
            if runner(cmd, env) == 0:
                ok += 1
            else:
                failed += 1
        any_failed = any_failed or failed > 0
        print(f"variant {v.name} ok {ok} failed {failed}")
    parts = ["uv", "run", "landscape", "bakeoff", "--scope", str(ns.scope), "--since", since]
    if ns.gold is not None:
        parts += ["--gold", str(ns.gold)]
    for v in variants:
        parts += ["--variant", f"{v.name}={db_url(ns.out / f'{v.name}.db')}"]
    print("score: " + " ".join(parts))
    return 1 if any_failed else 0


if __name__ == "__main__":
    sys.exit(main())
