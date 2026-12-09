"""RD-00 / D-017 auditable: ``landscape export`` carries each value's origin."""

from __future__ import annotations

import csv
import io
import json

import pytest

from app import cli
from tests.test_cli_export_csv import add_chunk, add_run, engine, invoke  # noqa: F401
from tests.test_export_support import answer
from tests.test_publish_gate import cell


def rows_of(out, fmt) -> dict[int, dict]:
    text = out.read_text(encoding="utf-8")
    if fmt == "csv":
        return {int(r["id"]): r for r in csv.DictReader(io.StringIO(text, newline=""))}
    return {o["id"]: o for o in map(json.loads, text.splitlines()) if "id" in o}


def setup(engine) -> dict[str, int]:  # noqa: F811
    rid = add_run(engine)
    chunk = add_chunk(engine)
    ids = {
        "ok": cell(engine, rid, 1, chunk=chunk),
        "sil": cell(engine, rid, 2, status="silent", grounded=()),
        "bare": cell(engine, rid, 3, chunk=chunk + 99),  # quote with no stored chunk/snapshot
    }
    for key in ("ok", "bare"):
        answer(engine, ids[key], 1, "yes", "yes", model="prov/beta-3")
    return ids


def test_json_origin_for_grounded_cell(engine, tmp_path) -> None:  # noqa: F811
    ids = setup(engine)
    out = tmp_path / "o.json"
    assert invoke(out, "json").exit_code == 0
    rows = rows_of(out, "json")
    origin = rows[ids["ok"]]["origin"]
    assert origin["model"] == "alpha-7b" and origin["run_id"] == rows[ids["ok"]]["run_id"]
    assert origin["prompt_version"] is None
    (ev,) = origin["evidence"]
    assert ev["url"] == "https://example.org/final" and ev["quote"] == "q0"
    assert ev["snapshot_id"] is not None and ev["snapshot_date"].startswith("2026-01-02T03:04:05")
    assert set(ev) == {"quote", "url", "snapshot_id", "snapshot_date", "source_tier", "chunk_id"}
    assert rows[ids["sil"]]["origin"] is None
    assert rows[ids["bare"]]["origin"] is None
    assert "publish" not in rows[ids["ok"]]  # flag off: no gate keys


def test_csv_origin_columns_last(engine, tmp_path) -> None:  # noqa: F811
    ids = setup(engine)
    out = tmp_path / "o.csv"
    assert invoke(out, "csv", "--publish-gate").exit_code == 0
    header = out.read_text(encoding="utf-8").splitlines()[0].split(",")
    assert header == [*cli.EXPORT_CSV_HEADER, "publish", "withheld_reason",
                      *cli.EXPORT_ORIGIN_HEADER, "criterion_stale"]  # fmt: skip
    rows = rows_of(out, "csv")
    ok = rows[ids["ok"]]
    assert (ok["origin_url"], ok["origin_quote"], ok["origin_quotes"], ok["origin_model"]) == (
        "https://example.org/final", "q0", "1", "alpha-7b")  # fmt: skip
    assert ok["origin_run"] == ok["run_id"] and ok["origin_snapshot_id"]
    assert ok["origin_snapshot_date"].startswith("2026-01-02")
    assert all(rows[ids["sil"]][c] == "" for c in cli.EXPORT_ORIGIN_HEADER)


@pytest.mark.parametrize("fmt", ["json", "csv"])
def test_publish_gate_withholds_confirmed_cell_without_origin(engine, tmp_path, fmt) -> None:  # noqa: F811
    ids = setup(engine)
    out = tmp_path / f"o.{fmt}"
    result = invoke(out, fmt, "--publish-gate")
    assert result.exit_code == 0, result.output
    rows = rows_of(out, fmt)
    assert rows[ids["ok"]]["publish"] == "published"
    bare = rows[ids["bare"]]
    assert (bare["publish"], bare["withheld_reason"], bare["support"]) == (
        "unverified", "no_origin", "confirmed")  # fmt: skip
    assert bare["status"] in ("", None)
    assert rows[ids["sil"]]["publish"] == "n/a"


@pytest.mark.parametrize("fmt", ["json", "csv"])
def test_export_carries_cap_as_separate_limit(engine, tmp_path, fmt) -> None:  # noqa: F811
    """D-018 (round 513): the published status stays capped; the cap rides on the origin."""
    import sqlalchemy as sa

    ids = setup(engine)
    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "UPDATE assessment SET precap_status = 'strong',"
                " cap_reason = 'gate_ceiling:not_in_inventory' WHERE id = :i"
            ),
            {"i": ids["ok"]},
        )
    out = tmp_path / f"o.{fmt}"
    assert invoke(out, fmt).exit_code == 0
    rows = rows_of(out, fmt)
    ok, bare = rows[ids["ok"]], rows[ids["bare"]]
    assert ok["status"] == "moderate"
    if fmt == "json":
        assert ok["origin"]["cap"] == {
            "reason": "gate_ceiling:not_in_inventory", "precap_status": "strong"}  # fmt: skip
        assert (ok["cap_reason"], ok["precap_status"]) == (
            "gate_ceiling:not_in_inventory", "strong")  # fmt: skip
        assert bare["cap_reason"] is None
    else:
        assert (ok["origin_cap_reason"], ok["origin_precap_status"]) == (
            "gate_ceiling:not_in_inventory", "strong")  # fmt: skip


def test_presence_not_stated_has_no_origin(engine, tmp_path) -> None:  # noqa: F811
    """PA-01: a presence ``not_stated`` cell states no claim, so no origin even with a quote."""
    rid = add_run(engine)
    chunk = add_chunk(engine)
    ns = cell(engine, rid, 4, status="not_stated", chunk=chunk)
    out = tmp_path / "o.json"
    assert invoke(out, "json").exit_code == 0
    assert rows_of(out, "json")[ns]["origin"] is None
