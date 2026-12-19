"""A small copy of ``scopes/_example`` (GP-04): the pack as it was before it grew for a live run.

Tests that count cells, topics or layers, that judge a quote without conditions, or that pin a hash
or the crawl settings, use this copy, so that their subject stays the engine and not the pack. It has
two criteria without conditions or ``silent`` text, the invented countries and the old crawl settings;
only the segment definitions are the new ones.
"""

from __future__ import annotations

import atexit
import re
import shutil
import tempfile
from functools import cache
from pathlib import Path

import yaml

EXAMPLE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
CRITERIA = ("iso17100", "public_terms")
LAYERS = ("home", "region", "global")
OLD_LINKS = "  priority_links: [price list, certif*]\n"


@cache
def small_example() -> Path:
    root = Path(tempfile.mkdtemp(prefix="dm-small-example-")) / "_example"
    atexit.register(shutil.rmtree, root.parent, ignore_errors=True)
    shutil.copytree(EXAMPLE, root)
    # Cut as text: tests replace parts of scope.yaml as it is written in the pack.
    scope = (root / "scope.yaml").read_text(encoding="utf-8")
    scope = re.sub(r"^  - id: ireland_live\n(?:    .*\n)+", "", scope, flags=re.M)
    scope = scope.replace("  max_pages: 8\n", "  max_pages: 3\n")
    scope = re.sub(r"^  priority_links:\n    \[.*\]\n", OLD_LINKS, scope, flags=re.M)
    data = yaml.safe_load(scope)
    assert tuple(la["id"] for la in data["layers"]) == LAYERS
    assert (data["crawl"]["max_pages"], OLD_LINKS in scope) == (3, True)
    rubric = yaml.safe_load((root / "rubric.yaml").read_text(encoding="utf-8"))
    for topic in rubric["topics"]:
        topic["criteria"] = [c for c in topic["criteria"] if c["id"] in CRITERIA]
        for criterion in topic["criteria"]:
            criterion.pop("conditions")
            criterion["statuses"].pop("silent", None)
    rubric["topics"] = [t for t in rubric["topics"] if t["criteria"]]
    text = yaml.safe_dump(rubric, sort_keys=False, allow_unicode=True)
    (root / "scope.yaml").write_text(scope, encoding="utf-8")
    (root / "rubric.yaml").write_text(text, encoding="utf-8")
    return root
