"""ASSESS-724: ``landscape export --publish-gate --unit-rows``: an answer of a declared unit that
rests only on pages of the group is not publishable, whatever the judges say."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import update
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from app.compare import render_compare
from app.mosaic import render_entity_page, render_mosaic
from core import unit_rows
from core.assess import Extraction, Quote
from core.assessment_store import EvidenceRow, record_assessment
from core.chunk_store import ChunkRow
from core.entity_store import Entity
from core.scope_pack import load_scope_pack
from core.snapshot_store import SnapshotRow
from core.verify import Route
from tests.test_cli_export_csv import add_run, engine, invoke  # noqa: F401
from tests.test_export_support import answer
from tests.test_publish_gate import rows_of
from tests.test_unit_rows import _args as map_args

UNIT, GROUP = "https://example.com/unit", "https://example.com/group"
PACK = load_scope_pack(Path(__file__).resolve().parent.parent / "scopes" / "_example")
WORDS = unit_rows.UNIT_REASON_WORDS


def _page(session: Session, url: str, text: str | None) -> int:
    """A stored page of entity 1 with one chunk; ``None``: the chunk has no text."""
    snap = SnapshotRow(
        entity_id=1, url=url, final_url=url, content_type="text/html", sha256=url[-8:] * 8,
        fetched_at=datetime(2026, 1, 2, tzinfo=UTC), source_kind="web",
    )  # fmt: skip
    session.add(snap)
    session.flush()
    chunk = ChunkRow(
        snapshot_id=snap.id, seq=0, text=text or "", heading_path=[], char_start=0,
        char_end=len(text or ""),
    )  # fmt: skip
    session.add(chunk)
    session.flush()
    return chunk.id


@pytest.fixture
def store(engine, tmp_path) -> dict[str, int]:  # noqa: F811
    """Confirmed answers of unit 1 and of entity 2, which is not declared; ids by what they show."""
    with Session(engine) as session, session.begin():
        for n, name in ((1, "Acme Widgets Oy"), (2, "Other Oy")):
            session.add(
                Entity(
                    id=n, scope_id="x", name=name, primary_domain=f"e{n}.example.com",
                    status="in_scope",
                )
            )  # fmt: skip
        session.flush()
        own = _page(session, UNIT, "Acme Widgets Oy tests widgets")
        group = _page(session, GROUP, "The Acme group tests widgets")
        bare = _page(session, "https://example.com/bare", None)
        reg = _page(session, "https://register.example.com/1", "Entry 1")
    rid = add_run(engine)

    def cell(
        criterion: str, *quotes: tuple[int, bool], entity: int = 1, judged: str = "yes"
    ) -> int:
        aid = record_assessment(
            engine, entity_id=entity, criterion_id=criterion,
            extraction=Extraction(
                status="moderate",
                quotes=tuple(Quote(c, f"q{c}", g, "exact", (0, 1)) for c, g in quotes),
                rationale="x", checks_passed=True, failures=(),
            ),
            route=Route("accept", None, "r"), rubric_version="1", extractor_model="alpha-7b",
            verifier_model="v", run_id=rid,
        )  # fmt: skip
        with Session(engine) as session, session.begin():
            session.execute(
                update(EvidenceRow)
                .where(EvidenceRow.assessment_id == aid, EvidenceRow.chunk_id == reg)
                .values(source_tier="registry")
            )
        answer(engine, aid, 1, judged, "yes", model="beta-3")
        return aid

    (tmp_path / "units.json").write_text(json.dumps({"1": {"names": ["Acme Widgets Oy"]}}))
    return {
        "own": cell("c1", (own, True)),
        "group": cell("c2", (group, True)),
        "partly": cell("c3", (own, True), (group, True)),
        "bare": cell("c4", (bare, True)),
        "registry": cell("c5", (reg, True)),
        "loose": cell("c6", (own, False), (group, True)),  # its quote is not on the unit's page
        "refuted": cell("c7", (group, True), judged="no"),
        "other": cell("c1", (group, True), entity=2),
    }


def _gated(tmp_path: Path, fmt: str = "json", *args: str):
    out = tmp_path / f"o.{fmt}"
    units = ["--unit-rows", str(tmp_path / "units.json")]
    res = invoke(out, fmt, "--publish-gate", *units, *args)
    assert res.exit_code == 0, res.output
    return *rows_of(out, fmt), res


@pytest.mark.parametrize("fmt", ["json", "csv"])
def test_answer_on_group_pages_only_is_withheld(store, tmp_path, fmt) -> None:
    rows, _, _ = _gated(tmp_path, fmt)
    got = {
        k: (rows[i]["publish"], rows[i]["withheld_reason"] or None, rows[i]["status"] or None)
        for k, i in store.items()
    }
    shown = ("published", None, "moderate")
    assert got == {
        "own": shown,
        "group": ("unverified", unit_rows.GROUP_EVIDENCE, None),
        "partly": shown,
        "bare": ("unverified", unit_rows.NO_PAGE_TEXT, None),
        "registry": shown,
        "loose": ("unverified", unit_rows.GROUP_EVIDENCE, None),
        "refuted": ("unverified", "refuted", None),  # the gate's own reason comes first
        "other": shown,
    }


@pytest.mark.parametrize("fmt", ["json", "csv"])
def test_answer_partly_on_group_pages_keeps_its_status_with_a_reservation(
    store, tmp_path, fmt
) -> None:
    rows, _, _ = _gated(tmp_path, fmt)
    marked = {k: rows[i].get("unit_reason") for k, i in store.items()}
    assert {k for k, v in marked.items() if v} == {"partly"}
    assert marked["partly"] == unit_rows.PARTLY_GROUP_EVIDENCE


def test_unit_reasons_are_counted(store, tmp_path) -> None:
    _, summary, res = _gated(tmp_path)
    assert summary is not None
    assert summary["published"] == 4
    assert summary["withheld"][unit_rows.GROUP_EVIDENCE] == 2
    assert summary["withheld"][unit_rows.NO_PAGE_TEXT] == 1
    assert summary["withheld"]["refuted"] == 1
    assert f"{unit_rows.GROUP_EVIDENCE} 2" in res.stderr
    assert "1 published answer rests partly on group pages" in res.stderr


def test_without_the_option_nothing_names_the_rule(store, tmp_path) -> None:
    for fmt in ("json", "csv"):
        out = tmp_path / f"plain.{fmt}"
        res = invoke(out, fmt, "--publish-gate")
        assert res.exit_code == 0, res.output
        rows, _ = rows_of(out, fmt)
        assert rows[store["group"]]["publish"] == "published"
        assert "unit_" not in out.read_text() + res.output


def test_one_entity_may_be_exported_under_a_declaration_of_another(store, tmp_path) -> None:
    rows, _, _ = _gated(tmp_path, "json", "--entity", "2")
    assert {r["publish"] for r in rows.values()} == {"published"}
    rows, _, _ = _gated(tmp_path, "json", "--criterion", "c2")
    assert [r["withheld_reason"] for r in rows.values()] == [unit_rows.GROUP_EVIDENCE]


def test_an_answer_that_was_not_judged_is_withheld(store, tmp_path, monkeypatch) -> None:
    """Stored between the reading of the pages and the export of the rows."""
    monkeypatch.setattr(cli, "_unit_publish_reasons", lambda *_: ({1}, {}))
    rows, _, _ = _gated(tmp_path)
    assert rows[store["own"]]["withheld_reason"] == unit_rows.NO_EVIDENCE
    assert rows[store["other"]]["publish"] == "published"


def test_unit_rows_needs_the_gate_and_a_usable_declaration(store, tmp_path) -> None:
    out, units = tmp_path / "o.json", tmp_path / "units.json"
    res = invoke(out, "json", "--unit-rows", str(units))
    assert res.exit_code == 2 and "--unit-rows needs --publish-gate" in res.output
    units.write_text(json.dumps({"9": {"names": ["Nobody Oy"]}}))
    res = invoke(out, "json", "--publish-gate", "--unit-rows", str(units))
    assert res.exit_code == 2 and "entity 9 is not in the map" in res.output
    assert not out.exists() and not Path(f"{out}.tmp").exists()


def test_unit_rows_needs_a_sqlite_file(store, tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("DM_DATABASE_URL", "sqlite://")
    units = ["--unit-rows", str(tmp_path / "units.json")]
    res = invoke(tmp_path / "o.json", "json", "--publish-gate", *units)
    assert res.exit_code == 2 and "--unit-rows reads page text from a sqlite file" in res.output


SCORES = [
    {"entity_id": e, "segments": ["agency"], "entity_status": "in_scope", "topics": []}
    for e in (1, 2)
]


def _line(criterion: str, **more: object) -> dict[str, object]:
    return {
        "entity_id": 1, "criterion_id": criterion, "status": "strong", "publish": "published",
        "withheld_reason": None, "origin": None, "evidence": [], **more,
    }  # fmt: skip


@pytest.mark.parametrize(
    "reason", [unit_rows.GROUP_EVIDENCE, unit_rows.NO_PAGE_TEXT, unit_rows.NO_EVIDENCE]
)
def test_pages_say_the_reason_in_words(reason) -> None:
    row = _line("iso17100", status=None, publish="unverified", withheld_reason=reason)
    for page in (
        render_mosaic(PACK, SCORES, [row]),
        render_entity_page(PACK, SCORES[0], {"iso17100": row}, "../m.html"),
        render_compare(PACK, ["1", "2"], SCORES, [row]),
    ):
        assert f"withheld: {WORDS[reason]}" in page
        assert f"withheld: {reason}" not in page


def test_pages_show_the_reservation() -> None:
    row = _line("iso17100", unit_reason=unit_rows.PARTLY_GROUP_EVIDENCE)
    words = WORDS[unit_rows.PARTLY_GROUP_EVIDENCE]
    assert words in render_mosaic(PACK, SCORES, [row])
    assert words in render_compare(PACK, ["1", "2"], SCORES, [row])


def test_capability_map_takes_a_gated_export(tmp_path, monkeypatch) -> None:
    """Its last line is the summary of the gate, not a row of an entity."""
    args = map_args(tmp_path, monkeypatch)
    export = tmp_path / "export.jsonl"
    maps = []
    for extra in ("", '\n{"publish_summary": {"published": 1}}\n'):
        export.write_text(export.read_text() + extra)
        out = tmp_path / f"o{len(maps)}"
        res = CliRunner().invoke(cli.app, [*args, "--out", str(out)])
        assert res.exit_code == 0, repr(res.exception)
        maps.append((out / "capability-map.html").read_text())
    assert maps[0] == maps[1]
