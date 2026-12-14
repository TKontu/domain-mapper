"""M1-CLOSE-2 (phone): every page the map and mosaic commands write has one viewport line."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.mosaic import render_entity_page, render_mosaic
from core import capability_map as cm
from core import review_site as rs
from core.scope_pack import load_scope_pack
from tests import test_capability_map_page as map_page
from tests import test_compare as compare
from tests import test_entity_page as entity
from tests import test_market as market
from tests import test_matrix as matrix


def _check(page: str) -> None:
    head = page.partition("</head>")[0]
    assert page.count("viewport") == 1 and head.count(cm.VIEWPORT) == 1
    assert cm.NARROW_TABLE_CSS in head  # a wide table scrolls by itself, not the page


def test_mosaic_and_its_entity_page() -> None:
    pack = load_scope_pack(entity.EXAMPLE_SCOPE)
    _check(render_mosaic(pack, iter(entity.SCORES), iter(entity.EXPORT)))
    _check(render_entity_page(pack, entity.SCORES[0], {}, "../page.html"))


def test_compare_matrix_and_market_commands(tmp_path: Path) -> None:
    result = compare.CliRunner().invoke(compare.cli.app, compare._args(tmp_path, 1, 2))
    assert result.exit_code == 0, result.output
    _check((tmp_path / "page.html").read_text(encoding="utf-8"))
    _check(matrix._page(tmp_path, [matrix._line(1, matrix._item())]))
    _check(market._page(tmp_path, [market._score(1, [market.AG], "XA")], [market._offer(1)]))


def test_every_page_of_the_capability_map_command(tmp_path: Path) -> None:
    root = map_page._example_root(tmp_path)  # its mosaic and entity pages have no viewport line
    for _ in range(2):
        map_page._run(tmp_path, root)
        pages = [root / "capability-map.html", *(root / "pages").glob("*.html")]
        names = {p.name for p in pages}
        assert names >= {"capability-matrix.html", "compare.html", "method.html", "mosaic.html"}
        for path in pages:
            _check(path.read_text(encoding="utf-8"))


def test_minimal_provider_page_alone_and_in_the_site() -> None:
    page = cm.minimal_entity_page("A", [], 1)
    assert page.count(cm.VIEWPORT) == page.count("viewport") == 1
    _check(rs.entity_page(page, [], 1))


@pytest.mark.parametrize("quote", ["'", '"'])
def test_wrap_keeps_the_viewport_line_of_a_page(quote: str) -> None:
    own = f"<meta name={quote}viewport{quote} content={quote}width=device-width{quote}>"
    page = rs.wrap(f"<html><head>{own}</head><body></body></html>", "mosaic")
    assert own in page and page.count("viewport") == 1
    assert rs.wrap(page, "mosaic") == page
