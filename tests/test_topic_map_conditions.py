"""The topic map with the conditions of a cell's rule (PARTLY-781) and its data script."""

from __future__ import annotations

import json
import re

import pytest

from core import capability_map as cm
from core import review_site as rs

PROVIDER = cm.Provider(1, "Alpha Ltd", "entity-1.html", "alpha.example")


def _page_data(page: str) -> dict[str, object]:
    """The JSON that the script of ``page`` parses when it opens."""
    found = re.search(r'id="cap-data">(.*?)</script>', page, re.S)
    assert found
    return dict(json.loads(found[1]))


@pytest.mark.parametrize("text", ["a <!-- b", "a <!--<script> b", "a </script> b", "a <\\!-- b"])
def test_a_quote_with_markup_leaves_the_data_of_the_page_readable(text: str) -> None:
    """MAPSCRIPT-783: the opening of a comment was written with an escape that JSON lacks."""
    cell = cm.Cell("yes", text, detail={"quotes": [{"quote": text, "url": ""}]})
    column = cm.Column("g", "topic:a", "Topic A", {1: cell})

    page = rs.render_cards([column], [PROVIDER])

    cells = _page_data(page)["cells"]
    assert isinstance(cells, dict)
    assert cells["1:0"]["d"]["quotes"][0]["quote"] == text
    raw = page.split('id="cap-data">')[1].split("</script>")[0]
    assert "<!--" not in raw and "</" not in raw
