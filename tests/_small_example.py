"""A small copy of ``scopes/_example`` (GP-04): two criteria without conditions, invented countries.

The pack itself grew for a live run. Tests that count cells, topics or layers, that judge a quote
without conditions, or that pin the hash of a prompt, use this copy, so that their subject stays the
engine and not the pack. The two criteria are as they were before: no conditions, no ``silent`` text.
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


@cache
def small_example() -> Path:
    root = Path(tempfile.mkdtemp(prefix="dm-small-example-")) / "_example"
    atexit.register(shutil.rmtree, root.parent, ignore_errors=True)
    shutil.copytree(EXAMPLE, root)
    # Cut as text: tests replace parts of scope.yaml as it is written in the pack.
    scope = (root / "scope.yaml").read_text(encoding="utf-8")
    scope = re.sub(r"^  - id: ireland_live\n(?:    .*\n)+", "", scope, flags=re.M)
    assert tuple(la["id"] for la in yaml.safe_load(scope)["layers"]) == LAYERS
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
