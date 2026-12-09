"""``landscape tender-awards`` with a fake TED transport (TENDER-TED, r578)."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path

import pytest
from typer.testing import CliRunner

from app import cli

FIXTURE = Path(__file__).parent / "fixtures" / "ted_v3_search.json"


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, object]]:
    seen: list[dict[str, object]] = []

    def fake(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        seen.append(json.loads(body))
        return 200, FIXTURE.read_bytes()

    monkeypatch.setattr(cli, "_ted_transport", lambda: fake)
    return seen


def test_prints_awards_as_json_lines(calls: list[dict[str, object]]) -> None:
    args = ["tender-awards", "--cpv", "42000000", "--keyword", "widget", "--country", "FI"]
    result = CliRunner().invoke(cli.app, [*args, "--since", "2026-01-01", "--limit", "5"])
    assert result.exit_code == 0, result.output
    rows = [json.loads(line) for line in result.output.splitlines()]
    assert rows[0]["notice_id"] == "123456-2026"
    assert rows[0]["value"] == "125000.5"
    assert rows[0]["award_date"] == "2026-03-04"
    assert rows[1]["supplier"] is None
    query = str(calls[0]["query"])
    assert "winner-country IN (FIN)" in query and "publication-date>=20260101" in query


def test_saves_to_out(calls: list[dict[str, object]], tmp_path: Path) -> None:
    out = tmp_path / "awards.jsonl"
    result = CliRunner().invoke(cli.app, ["tender-awards", "--cpv", "42000000", "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert len(out.read_text().splitlines()) == 2


def test_bad_input_exits_nonzero(calls: list[dict[str, object]]) -> None:
    result = CliRunner().invoke(cli.app, ["tender-awards", "--cpv", "bad"])
    assert result.exit_code != 0
    assert not calls
