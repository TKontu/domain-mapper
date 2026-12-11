"""INSUFFMOSAIC-680 (SC-06): an insufficient_text entity is neither in nor out of scope; offline."""

from __future__ import annotations

import re

from app.mosaic import knowable_only, render_mosaic
from core.cell_state import NOT_STATED
from core.scope_pack import load_scope_pack
from core.screen_store import STATUS_INSUFFICIENT_TEXT
from tests.test_mosaic_why import EXAMPLE_SCOPE, _by_entity, _legend, _row, _score

SCORES = [
    _score(1, "in_scope", "agency"),
    _score(3, "out_of_scope", "agency"),
    _score(6, STATUS_INSUFFICIENT_TEXT, "agency"),
]
EXPORT = [_row(6, "iso17100", "strong", abstain_reason=None)]


def _page() -> str:
    return render_mosaic(load_scope_pack(EXAMPLE_SCOPE), iter(SCORES), iter(EXPORT))


def test_unassessed_cell_has_own_class_and_assessed_keeps_its_class() -> None:
    got = _by_entity(_page())
    assert got[("6", "public_terms")][:2] == ("insufficient_text", None)
    assert "too little text to decide scope" in got[("6", "public_terms")][2]
    assert got[("6", "iso17100")][:2] == ("assessed", None)


def test_unassessed_cell_state_is_not_stated() -> None:
    page = _page()
    part = page.split('<tr data-entity="6"')[1].split("</tr>")[0]
    cell = re.search(r'<td class="cell[^>]*data-why="insufficient_text"[^>]*>', part)
    assert cell is not None
    assert f'data-cell-state="{NOT_STATED}"' in cell.group(0)


def test_legend_lists_class_after_out_of_scope() -> None:
    page = _page()
    legend = _legend(page)
    assert legend[("insufficient_text", None)] == 1
    kinds = re.findall(r'<li data-legend="([^"]+)"', page)
    assert kinds.index("insufficient_text") == kinds.index("out_of_scope") + 1
    assert "too little text to decide scope: 1" in page


def test_knowable_only_excludes_insufficient_text_entities() -> None:
    pack = load_scope_pack(EXAMPLE_SCOPE)
    export = [
        {"entity_id": 1, "criterion_id": "iso17100", "status": "silent"},
        {"entity_id": 6, "criterion_id": "public_terms", "status": "strong"},
    ]
    _, _, split = knowable_only(pack, SCORES, export)
    assert split.report()["entities"] == 1
    assert "public_terms" in split.excluded_criteria

