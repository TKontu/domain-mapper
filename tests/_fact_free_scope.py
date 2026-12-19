"""The small copy of ``scopes/_example`` without attributes, for tests that pin the pre-CE-03 export.

CE-03 adds fact columns only for packs with attributes; tests that pin exact export keys,
headers or column positions use this copy so their contract stays byte-identical.
"""

from __future__ import annotations

import shutil
import tempfile
from functools import cache
from pathlib import Path

from tests._small_example import small_example


@cache
def fact_free_example() -> str:
    root = Path(tempfile.mkdtemp(prefix="dm-fact-free-")) / "scope"
    shutil.copytree(small_example(), root)
    (root / "attributes.yaml").write_text("attributes: []\n", encoding="utf-8")
    return str(root)
