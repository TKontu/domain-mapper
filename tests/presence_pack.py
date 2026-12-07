"""A temp copy of ``scopes/_example`` with one ``answer: presence`` criterion (LM r530 ruling 1).

Kept out of the shared example pack so tests that enumerate its criteria stay unchanged.
"""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from core.scope_pack import ScopePack, load_scope_pack

EXAMPLE = Path(__file__).resolve().parent.parent / "scopes" / "_example"

SCALE = """  - {id: na,       label: Does not apply, value: null, color: hatched}
"""
SCALE_PRESENCE = SCALE + (
    "  - {id: stated, label: Stated, value: 1, color: green}\n"
    "  - {id: not_stated, label: Not stated (presence), value: null, color: white}\n"
)
ANCHOR = "  - id: terms\n"
CRITERION = (
    "      - id: offers_certified_translation\n"
    "        question: Does the entity's own text state that it offers certified translation?\n"
    "        applies_to: [agency, freelancer_network]\n"
    "        requires: [certified_translation]\n"
    "        answer: presence\n"
    "        statuses:\n"
    "          stated:     The entity's own page states it offers the service.\n"
    "          not_stated: Not stated.\n"
    '        retrieval_hints: ["certified translation", "sworn translation"]\n'
    "        evidence_min: 1\n"
)


def presence_dir() -> Path:
    """A fresh temp pack directory (caller removes it)."""
    target = Path(tempfile.mkdtemp())
    shutil.copytree(EXAMPLE, target, dirs_exist_ok=True)
    rubric = target / "rubric.yaml"
    text = rubric.read_text(encoding="utf-8")
    assert SCALE in text and ANCHOR in text
    text = text.replace(SCALE, SCALE_PRESENCE, 1).replace(ANCHOR, CRITERION + ANCHOR, 1)
    rubric.write_text(text, encoding="utf-8")
    return target


def presence_pack() -> ScopePack:
    path = presence_dir()
    try:
        return load_scope_pack(path)
    finally:
        shutil.rmtree(path)
