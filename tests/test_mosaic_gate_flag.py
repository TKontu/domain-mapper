"""RD-00 / D-017 (3): gate-aware mosaic cells, per-cell flag control, review-server flag API."""

from __future__ import annotations

import http.client
import json
import re
import threading
import urllib.parse
from collections.abc import Iterator
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
import sqlalchemy as sa

from app import review_server as rs
from app.mosaic import render_entity_page, render_mosaic
from core.scope_pack import load_scope_pack
from tests.test_support_check import CRIT, TEXT, _cell, _run
from tests.test_understand import engine, seed  # noqa: F401

EXAMPLE_SCOPE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
ORIGIN = {
    "evidence": [
        {
            "quote": "we hold the <cert>",
            "url": "https://example.test/terms",
            "snapshot_id": 7,
            "snapshot_date": "2026-11-01T00:00:00+00:00",
            "source_tier": "first_party",
            "chunk_id": 3,
        }
    ],
    "model": "extractor-m",
    "prompt_version": None,
    "run_id": 42,
}
SCORES = [{"entity_id": 1, "segments": ["agency"], "entity_status": "in_scope", "topics": []}]
WITHHELD = {
    "entity_id": 1,
    "criterion_id": "iso17100",
    "status": None,
    "publish": "unverified",
    "withheld_reason": "needs_second_judge",
    "origin": ORIGIN,
}
PUBLISHED = {
    "entity_id": 1,
    "criterion_id": "public_terms",
    "status": "strong",
    "publish": "published",
    "withheld_reason": None,
    "origin": ORIGIN,
}


def _td(html: str, marker: str) -> str:
    cells = re.findall(r"<td class=\"cell[^>]*>.*?</td>", html, re.S)
    rows = [c for c in cells if marker in c]
    assert len(rows) == 1, cells
    return rows[0]


def test_withheld_cell_shows_unverified_reason_and_origin() -> None:
    pack = load_scope_pack(EXAMPLE_SCOPE)
    html = render_mosaic(pack, SCORES, [WITHHELD, PUBLISHED])
    cell = _td(html, 'data-publish="unverified"')
    assert 'data-publish="unverified"' in cell
    assert 'data-withheld-reason="needs_second_judge"' in cell
    assert 'data-cell-state="unverified"' in cell
    assert ">unverified<" in cell and "needs_second_judge" in cell
    assert "None" not in cell and "not_stated" not in cell
    assert "we hold the &lt;cert&gt;" in cell and "https://example.test/terms" in cell
    assert "snapshot 7" in cell and "extractor-m" in cell and "run 42" in cell
    published = _td(html, 'data-status="strong"')
    assert 'data-status="strong"' in published and "unverified" not in published


def test_entity_page_withheld_cell() -> None:
    pack = load_scope_pack(EXAMPLE_SCOPE)
    cells = {"iso17100": WITHHELD, "public_terms": PUBLISHED}
    html = render_entity_page(pack, SCORES[0], cells, "../m.html")
    row = re.search(r'<tr data-criterion="iso17100">.*?</tr>', html, re.S)
    assert row is not None
    text = row.group(0)
    assert 'data-withheld-reason="needs_second_judge"' in text and "None" not in text
    assert "https://example.test/terms" in text and "extractor-m" in text
    # a withheld cell is not a not-stated RFQ question
    assert 'class="rfq"' not in html or 'data-criterion="iso17100"' not in html.split("rfq")[1]


def test_plain_export_unchanged_without_flag_action() -> None:
    pack = load_scope_pack(EXAMPLE_SCOPE)
    plain = [{k: v for k, v in PUBLISHED.items() if k not in ("publish", "withheld_reason")}]
    html = render_mosaic(pack, SCORES, plain)
    assert "<form" not in html and "data-publish" not in html


def test_flag_control_per_cell() -> None:
    pack = load_scope_pack(EXAMPLE_SCOPE)
    n_criteria = sum(len(t.criteria) for t in pack.rubric.topics)
    html = render_mosaic(pack, SCORES, [WITHHELD, PUBLISHED], flag_action="/api/flag")
    forms = re.findall(r'<form class="flag"[^>]*action="/api/flag"', html)
    assert len(forms) == n_criteria
    assert 'name="entity" value="1"' in html and 'name="criterion" value="iso17100"' in html
    page = render_entity_page(
        pack, SCORES[0], {"iso17100": WITHHELD}, "../m.html", flag_action="/api/flag"
    )
    assert len(re.findall(r'<form class="flag"', page)) == n_criteria


def _req(
    port: int, method: str, path: str, body: bytes | None = None, ctype: str = "application/json"
) -> tuple[int, bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path, body=body, headers={"Content-Type": ctype} if body else {})
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, data


@pytest.fixture
def flag_server(tmp_path: Path, engine) -> Iterator[tuple[int, int]]:  # noqa: F811
    eid, chunks = seed(engine, "acme", {"/terms": [TEXT]})
    _cell(engine, _run(engine), eid, chunks["/terms"][0])
    with engine.connect() as conn:
        scope_id = conn.execute(sa.text("SELECT scope_id FROM entity")).scalar()
    store = rs.FlagStore(engine, str(scope_id), frozenset({CRIT.id}))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), rs._make_handler(tmp_path, store))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], eid
    srv.shutdown()
    srv.server_close()


def test_flag_endpoints_round_trip(flag_server: tuple[int, int]) -> None:
    port, eid = flag_server
    body = json.dumps({"entity": "acme", "criterion": CRIT.id, "reason": "wrong parent"})
    status, data = _req(port, "POST", "/api/flag", body.encode())
    assert status == 200, data
    assert json.loads(data) == {"ok": True, "flag_id": 1}
    form = urllib.parse.urlencode(
        {"entity": str(eid), "criterion": CRIT.id, "reason": "second", "source": "reader"}
    )
    status, data = _req(
        port, "POST", "/api/flag", form.encode(), "application/x-www-form-urlencoded"
    )
    assert status == 200, data
    status, data = _req(port, "GET", "/api/flags")
    flags = json.loads(data)["flags"]
    assert status == 200 and [f["id"] for f in flags] == [1, 2]
    assert flags[0]["source"] == "mosaic" and flags[1]["source"] == "reader"
    status, data = _req(port, "POST", "/api/flag/1/resolve", json.dumps({"note": "ok"}).encode())
    assert status == 200, data
    status, data = _req(port, "GET", "/api/flags?open=1")
    assert [f["id"] for f in json.loads(data)["flags"]] == [2]
    status, data = _req(port, "POST", "/api/flag/1/resolve", json.dumps({"note": "x"}).encode())
    assert status == 400 and b"already resolved" in data
    bad = json.dumps({"entity": "nobody", "criterion": CRIT.id, "reason": "x"}).encode()
    status, data = _req(port, "POST", "/api/flag", bad)
    assert status == 400 and b"unknown entity" in data
    for odd in ("\u00b2", "\u0661", "99999999999999999999", ""):
        bad = json.dumps({"entity": odd, "criterion": CRIT.id, "reason": "x"}).encode()
        status, data = _req(port, "POST", "/api/flag", bad)
        assert status == 400 and "error" in json.loads(data), (odd, data)
    status, _ = _req(port, "GET", "/api/flags")
    assert status == 200


def test_flag_endpoints_absent_without_store(tmp_path: Path) -> None:
    srv = ThreadingHTTPServer(("127.0.0.1", 0), rs._make_handler(tmp_path))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        port = srv.server_address[1]
        assert _req(port, "GET", "/api/flags")[0] == 404
        assert _req(port, "POST", "/api/flag", b"{}")[0] == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_open_flag_store_in_fresh_interpreter(tmp_path: Path) -> None:
    """r516: ``serve --scope`` opens the store in a fresh process; create_all must see every table
    the metadata references (evidence -> attribute_value), not only those already imported."""
    import os
    import subprocess
    import sys

    db = tmp_path / "flags.sqlite"
    env = {**os.environ, "DM_DATABASE_URL": f"sqlite:///{db}"}
    code = (
        "import sys; from pathlib import Path; from app.review_server import _open_flag_store; "
        "_open_flag_store(Path(sys.argv[1]))"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code, str(EXAMPLE_SCOPE)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
        cwd=Path(__file__).resolve().parent.parent,
    )
    assert proc.returncode == 0, proc.stderr
    with sa.create_engine(f"sqlite:///{db}").connect() as conn:
        assert sa.inspect(conn).has_table("cell_flag")


FULL_ORIGIN = (
    "tier first_party",
    "https://example.test/terms",
    "2026-11-01",
    "we hold the &lt;cert&gt;",
)


def _assert_full_origin(text: str) -> None:
    for part in FULL_ORIGIN:
        assert part in text, part
    assert "model extractor-m" in text and "run 42" in text
    assert "prompt not recorded" in text  # prompt_version is not stored: never invented


def test_published_mosaic_cell_shows_full_origin() -> None:
    pack = load_scope_pack(EXAMPLE_SCOPE)
    html = render_mosaic(pack, SCORES, [WITHHELD, PUBLISHED])
    _assert_full_origin(_td(html, 'data-status="strong"'))


def test_published_entity_row_shows_full_origin() -> None:
    pack = load_scope_pack(EXAMPLE_SCOPE)
    html = render_entity_page(pack, SCORES[0], {"public_terms": PUBLISHED}, "../m.html")
    row = re.search(r'<tr data-criterion="public_terms">.*?</tr>', html, re.S)
    assert row is not None
    _assert_full_origin(row.group(0))
