"""A small copy of ``scopes/_example`` (GP-04): two criteria without conditions, invented countries.

The pack itself grew for a live run. Tests that count cells, topics or layers, or that judge a quote
without conditions, use this copy, so that their subject stays the engine and not the pack's size.
"""

from __future__ import annotations

import atexit
import shutil
import tempfile
from functools import cache
from pathlib import Path

import yaml

EXAMPLE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
CRITERIA = ("iso17100", "public_terms")
LAYERS = ("home", "region", "global")


@cache
def small_example() -> Path:
    root = Path(tempfile.mkdtemp(prefix="dm-small-example-")) / "_example"
    atexit.register(shutil.rmtree, root.parent, ignore_errors=True)
    shutil.copytree(EXAMPLE, root)
    scope = yaml.safe_load((root / "scope.yaml").read_text(encoding="utf-8"))
    scope["layers"] = [la for la in scope["layers"] if la["id"] in LAYERS]
    rubric = yaml.safe_load((root / "rubric.yaml").read_text(encoding="utf-8"))
    for topic in rubric["topics"]:
        topic["criteria"] = [c for c in topic["criteria"] if c["id"] in CRITERIA]
        for criterion in topic["criteria"]:
            criterion.pop("conditions")
    rubric["topics"] = [t for t in rubric["topics"] if t["criteria"]]
    for name, data in (("scope.yaml", scope), ("rubric.yaml", rubric)):
        text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
        (root / name).write_text(text, encoding="utf-8")
    return root
