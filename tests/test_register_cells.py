"""Register outcomes reach the export and the review pages (SO-10 coverage).

A cell checked against a register shows the outcome: listed (with the entry's scope and validity)
or checked, not listed. A silent cell with such an outcome is not "not publicly stated".
"""

from __future__ import annotations

import json

from typer.testing import CliRunner

from app import cli
from app.mosaic import _cell, _Why
from core.cell_state import (
    DISCLOSED,
    EVIDENCED,
    NOT_STATED,
    REGISTER_LISTED,
    REGISTER_NOT_LISTED,
    register_note,
    row_cell_state,
)
from tests.test_cli_verify_claims import EXAMPLE, engine, verify  # noqa: F401

LISTED = {
    "registry": "r",
    "outcome": "confirmed",
    "reason": "active_entry",
    "claim": False,
    "check_date": "2026-06-15",
    "matches": [
        {"register_id": "C-1", "scope": "translation", "valid_until": "2027-01-01",
         "status": "active"},
    ],
}  # fmt: skip
NOT_LISTED = {
    "registry": "r",
    "outcome": "not_found",
    "reason": "not_in_complete_register",
    "claim": False,
    "check_date": "2026-06-15",
    "matches": [],
}


def test_silent_cell_state_follows_its_register_outcome():
    assert row_cell_state({"status": "silent", "register": LISTED}) == REGISTER_LISTED
    assert row_cell_state({"status": "silent", "register": NOT_LISTED}) == REGISTER_NOT_LISTED
    unchecked = NOT_LISTED | {"outcome": "not_checkable"}
    assert row_cell_state({"status": "silent", "register": unchecked}) == NOT_STATED
    assert row_cell_state({"status": "silent"}) == NOT_STATED
    # A claimed status keeps its own state; the register line is shown beside it.
    assert row_cell_state({"status": "weak", "register": NOT_LISTED}) == EVIDENCED
    assert REGISTER_LISTED in DISCLOSED


def test_register_note_words():
    assert register_note(LISTED) == (
        "register: listed (C-1; scope: translation; valid until 2027-01-01; checked 2026-06-15)"
    )
    assert register_note(NOT_LISTED) == "register checked, not listed (checked 2026-06-15)"
    assert register_note(NOT_LISTED | {"outcome": "not_checkable"}) is None
    assert register_note(None) is None


def test_mosaic_cell_shows_the_register_outcome():
    row = {"status": "silent", "register": LISTED, "evidence": []}
    html = _cell(row, {}, _Why("silent", "no_evidence"), REGISTER_LISTED)
    assert "register: listed (C-1; scope: translation" in html
    assert 'data-register="confirmed"' in html
    html = _cell(row | {"register": NOT_LISTED}, {}, None, REGISTER_NOT_LISTED)
    assert "register checked, not listed" in html


def test_export_carries_the_latest_register_check(engine, tmp_path):
    assert verify().exit_code == 0
    out = tmp_path / "e.jsonl"
    args = ["export", "--scope", str(EXAMPLE), "--format", "json", "--out", str(out)]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    rows = {r["entity_id"]: r for r in map(json.loads, out.read_text().splitlines())
            if r.get("criterion_id") == "iso17100" and r["rubric_version"] == "0.0.1"}  # fmt: skip
    assert rows[1]["register"]["outcome"] == "confirmed"
    assert rows[1]["register"]["matches"][0]["scope"]
    assert rows[5]["register"]["outcome"] == "not_found"  # silent, high identifier
    assert rows[5]["cell_state"] == REGISTER_NOT_LISTED
    assert rows[1]["cell_state"] == EVIDENCED
    assert "register" not in next(
        r
        for r in map(json.loads, out.read_text().splitlines())
        if r.get("criterion_id") == "public_terms"
    )
