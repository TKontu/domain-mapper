"""A copy of ``scopes/_example`` without attributes, for tests that pin the pre-CE-03 export.

CE-03 adds fact columns only for packs with attributes; tests that pin exact export keys,
headers or column positions use this copy so their contract stays byte-identical.
"""

from __future__ import annotations

import shutil
import tempfile
from functools import cache
from pathlib import Path

EXAMPLE = Path(__file__).resolve().parent.parent / "scopes" / "_example"


@cache
def fact_free_example() -> str:
    root = Path(tempfile.mkdtemp(prefix="dm-fact-free-")) / "scope"
    shutil.copytree(EXAMPLE, root)
    (root / "attributes.yaml").write_text("attributes: []\n", encoding="utf-8")
    return str(root)
