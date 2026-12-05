"""Tests for ``scripts/so01_reach.py`` (SO-01 Step 3 level 1); offline, ``scopes/_example``."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from core.assessment_store import AssessmentRow
from core.chunk_store import ChunkRow
from core.runs import Run, create_all
from core.snapshot_store import SnapshotRow

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_SCOPE = ROOT / "scopes" / "_example"
_spec = importlib.util.spec_from_file_location("so01_reach", ROOT / "scripts" / "so01_reach.py")
assert _spec and _spec.loader
reach = importlib.util.module_from_spec(_spec)
sys.modules["so01_reach"] = reach
_spec.loader.exec_module(reach)

CRIT = "iso17100"
PDF = "application/pdf"
HTML = "text/html; charset=utf-8"
STRONG = "ISO 17100 certified certificate"
FILLER = " ".join(f"filler{i}" for i in range(80))


class Store:
    def __init__(self, path: Path) -> None:
        self.url = f"sqlite:///{path}"
        self.engine = create_engine(self.url)
        create_all(self.engine)
        self.n = 0

    def page(self, entity: int, url: str, ctype: str, texts: list[str]) -> list[int]:
        self.n += 1
        with Session(self.engine) as s:
            snap = SnapshotRow(
                entity_id=entity,
                url=url,
                final_url=url,
                content_type=ctype,
                sha256=f"{self.n:064d}",
                fetched_at=datetime(2026, 1, 1, tzinfo=UTC),
                source_kind="web",
            )
            s.add(snap)
            s.flush()
            rows = [
                ChunkRow(
                    snapshot_id=snap.id,
                    seq=i,
                    text=t,
                    page=1 if ctype != HTML else None,
                    heading_path=[],
                    char_start=0,
                    char_end=len(t),
                )
                for i, t in enumerate(texts)
            ]
            s.add_all(rows)
            s.commit()
            return [r.id for r in rows]

    def html_top(self, entity: int, count: int = 6) -> None:
        for i in range(count):
            self.page(entity, f"https://e{entity}.test/p{i}", HTML, [f"{STRONG} {STRONG} v{i}"])


@pytest.fixture
def world(tmp_path):
    st = Store(tmp_path / "after.db")
    # 1: PDF chunk in the top 6 (no competing HTML). Its file name makes it a formal document.
    st.page(1, "https://e1.test/certificate.pdf", "Application/PDF; charset=x", [STRONG])
    # 2: six strong HTML chunks, PDF chunk weak -> only in ranks 7-24.
    st.html_top(2)
    st.page(2, "https://e2.test/brochure.pdf", PDF, [f"certificate {FILLER}"])
    # 3: only an empty-text PDF chunk and HTML.
    st.page(3, "https://e3.test/x.pdf", PDF, ["   \n "])
    st.page(3, "https://e3.test/", HTML, [STRONG])
    # 4: HTML only; entity 5 has a PDF that would match but belongs to another entity.
    st.page(4, "https://e4.test/", HTML, [STRONG])
    st.page(5, "https://e5.test/certificate.pdf", PDF, [STRONG])
    # 6: reachable PDF, but its cell is not in the fixed list.
    st.page(6, "https://e6.test/certificate.pdf", PDF, [STRONG])
    cells = [{"entity_id": e, "criterion_id": CRIT} for e in (1, 2, 3, 4)]
    cells_path = tmp_path / "cells.json"
    cells_path.write_text(json.dumps(cells))
    return st, cells_path


def _run(st, cells_path, tmp_path, *extra: str) -> dict:
    out = tmp_path / "out"
    argv = ["--db", st.url, "--pack", str(EXAMPLE_SCOPE), "--cells", str(cells_path)]
    return reach.main([*argv, "--out", str(out), *extra])


def test_counts_levels_entities_and_tiers(world, tmp_path, capsys):
    st, cells_path = world
    agg = _run(st, cells_path, tmp_path, "--keep", "2", "3")
    assert agg["cells"] == 4
    assert agg["reachable_n6"] == 1  # (a) entity 1 only
    assert agg["reachable_k24"] == 2  # (b) entity 2 only at k=24
    assert agg["tiers_n6"] == {"formal_document": 1, "marketing_page": 0}
    assert agg["tiers_k24"] == {"formal_document": 1, "marketing_page": 1}
    # (f) entities 1, 2, 5, 6 hold non-empty PDF chunks; among cell entities 1 and 2.
    assert agg["entities_with_pdf_chunk"] == 4
    assert agg["cell_entities_with_pdf_chunk"] == 2
    assert agg["entities_reachable_n6"] == 1
    assert agg["entities_reachable_k24"] == 2
    kept = agg["keep"]
    assert kept["cells"] == 2
    assert kept["reachable_n6"] == 0
    assert kept["reachable_k24"] == 1
    assert kept["entities_with_pdf_chunk"] == 1
    assert kept["entities_reachable_k24"] == 1
    # (g) stdout: aggregates only.
    printed = capsys.readouterr().out
    assert json.loads(printed) == agg
    for leak in ("https", ".test", "ISO", "certificate.pdf", "filler"):
        assert leak not in printed
    detail = json.loads((tmp_path / "out" / "cells.json").read_text())
    by_entity = {d["entity_id"]: d for d in detail}
    assert by_entity[1]["pdf_chunks_n6"] and by_entity[1]["pdf_chunks_n6"][0]["page"] == 1
    assert not by_entity[2]["pdf_chunks_n6"] and by_entity[2]["pdf_chunks_k24"]
    assert not by_entity[3]["pdf_chunks_k24"] and not by_entity[4]["pdf_chunks_k24"]


def test_is_pdf_ignores_case_and_parameters():
    assert reach.is_pdf("Application/PDF; charset=x")
    assert reach.is_pdf("application/pdf")
    assert not reach.is_pdf("text/html")


def test_cells_from_db_takes_latest_silent_not_addressed(tmp_path, world):
    before = create_engine(f"sqlite:///{tmp_path / 'before.db'}")
    create_all(before)

    def row(e: int, c: str, status: str, reason: str | None) -> AssessmentRow:
        return AssessmentRow(
            entity_id=e,
            criterion_id=c,
            status=status,
            rationale="",
            rubric_version="v",
            extractor_model="m",
            verifier_model="m",
            route_kind="silent",
            abstain_reason=reason,
            pipeline="staged",
            run_id=1,
        )

    with Session(before) as s:
        s.add(Run(id=1, stage="assess"))
        s.flush()
        s.add_all(
            [
                row(1, CRIT, "strong", None),
                row(1, CRIT, "silent", "not_addressed"),  # latest wins
                row(2, CRIT, "silent", "not_addressed"),
                row(2, CRIT, "weak", None),  # latest is not silent
                row(3, CRIT, "silent", "other"),
            ]
        )
        s.commit()
    assert reach.cells_from_db(before) == [(1, CRIT)]
    st, _ = world
    argv = ["--db", st.url, "--pack", str(EXAMPLE_SCOPE)]
    agg = reach.main(
        [*argv, "--cells-from-db", f"sqlite:///{tmp_path / 'before.db'}", "--out", str(tmp_path)]
    )
    assert agg["cells"] == 1 and agg["reachable_n6"] == 1
