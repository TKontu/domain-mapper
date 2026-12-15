"""TENDER-MATCH (r581): ``landscape tender-match`` on the example pack; SQLite, fake TED transport.

Synthetic awards only; no live HTTP. Entities come from the verify-claims fixture: 1 "ALPHA
LINGUA, Ltd. (Fictional)" and 4 "Alpha Lingua" share a folded name (ambiguous), 2 "Beta Words
(fictional)" and 3 "Delta Phrase" match by name.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Mapping
from datetime import date
from pathlib import Path

import pytest
import sqlalchemy as sa
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core.tender_match import TenderAwardMatchRow
from tests.ted_notice_files import notice_xml
from tests.test_cli_verify_claims import EXAMPLE, add_identifier, engine  # noqa: F401

TODAY = date(2026, 12, 9)


def _notice(nid: str, winner: str | None, published: str) -> dict[str, object]:
    return {
        "publication-number": nid,
        "notice-title": {"eng": f"Synthetic translation tender {nid}"},
        "buyer-name": {"eng": ["Example Agency"]},
        "winner-name": {"eng": [winner]} if winner else None,
        "buyer-country": ["FIN"],
        "classification-cpv": ["79530000"],
        "publication-date": f"{published}+01:00",
        "links": {"html": {"ENG": f"https://ted.europa.eu/en/notice/-/detail/{nid}"}},
    }


NOTICES = [
    _notice("100001-2026", "BETA-WORDS", "2026-03-04"),  # name -> 2
    _notice("100002-2025", "Alpha Lingua Ltd", "2025-06-01"),  # ambiguous 1/4
    _notice("100003-2025", "Nobody GmbH", "2025-01-02"),  # unmatched
    _notice("100004-2020", "Beta Words AB", "2020-01-01"),  # older than 5 years
    _notice("100005-2024", "DELTA PHRASE", "2024-05-01"),  # name -> 3
    _notice("100006-2026", None, "2026-02-02"),  # no winner: unmatched
]


@pytest.fixture(autouse=True)
def _no_real_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("adapters.ted_api.time.sleep", lambda _s: None)
    monkeypatch.setattr("adapters.ted_notice.time.sleep", lambda _s: None)


WINNERS = {"100001-2026": "Beta Words", "100005-2024": "Delta Phrase"}


def _file(winner: str, loser: str) -> bytes:
    """One lot, two tenders, the winner's signed."""
    return notice_xml(
        {"ORG-1": (winner, "1111111-1"), "ORG-2": (loser, "2222222-2")},
        {"TPA-1": ["ORG-1"], "TPA-2": ["ORG-2"]},
        {"TEN-1": ("TPA-1", "LOT-1"), "TEN-2": ("TPA-2", "LOT-1")},
        [["TEN-1"]],
    )


@pytest.fixture(autouse=True)
def files(monkeypatch: pytest.MonkeyPatch) -> dict[str, bytes]:
    """Notice files served by id ; requested ids are kept in ``ASKED``."""
    served = {nid: _file(name, "Other Bidder") for nid, name in WINNERS.items()}

    def get(url: str) -> tuple[int, bytes]:
        nid = url.split("/")[-2]
        ASKED.append(nid)
        return (200, served[nid]) if nid in served else (404, b"")

    ASKED.clear()
    monkeypatch.setattr(cli, "_ted_notice_transport", lambda: get)
    return served


ASKED: list[str] = []


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, object]]:
    seen: list[dict[str, object]] = []

    def fake(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        seen.append(json.loads(body))
        return 200, json.dumps({"notices": NOTICES}).encode()

    monkeypatch.setattr(cli, "_ted_transport", lambda: fake)
    monkeypatch.setattr(cli, "_tender_today", lambda: TODAY)
    return seen


def run(*extra: str):
    return CliRunner().invoke(cli.app, ["tender-match", "--scope", str(EXAMPLE), *extra])


def stored(engine: Engine) -> list[tuple[int, str, str, str]]:  # noqa: F811
    with Session(engine) as session:
        return [
            (r.entity_id, r.notice_id, r.matched_by, r.source_tier)
            for r in session.scalars(
                sa.select(TenderAwardMatchRow).order_by(TenderAwardMatchRow.id)
            )
        ]


COUNTS = (
    "awards 6 outside_window 1 matched_by_id 0 matched_by_name 2 ambiguous 1 unmatched 2"
    " duplicate 0 won 2 lost 0 not_known 0 {}\n"
)


def test_dry_run_prints_counts_and_stores_nothing(engine, calls):  # noqa: F811
    result = run()
    assert result.exit_code == 0, result.output
    assert "ambiguous 100002-2025: entities 1,4" in result.stderr
    assert result.stdout == "dry run: " + COUNTS.format("would_store 2 would_update 0")
    assert stored(engine) == []
    query = str(calls[0]["query"])
    assert "classification-cpv IN (79530000)" in query
    assert "publication-date>=20211209" in query


def test_apply_stores_and_rerun_stores_nothing_new(engine, calls):  # noqa: F811
    result = run("--apply")
    assert result.exit_code == 0, result.output
    assert result.stdout == COUNTS.format("stored 2 updated 0")
    assert stored(engine) == [
        (2, "100001-2026", "name", "third_party"),
        (3, "100005-2024", "name", "third_party"),
    ]
    with Session(engine) as session:
        row = session.scalars(sa.select(TenderAwardMatchRow)).first()
        assert row is not None and row.notice_url.endswith("/100001-2026")
        assert row.source == "example_tenders" and row.fetched_utc is not None
    again = run("--apply")
    assert again.exit_code == 0, again.output
    assert again.stdout == COUNTS.format("stored 0 updated 0")
    assert len(stored(engine)) == 2


def test_name_without_the_same_legal_form_is_counted_not_credited(engine, monkeypatch):  # noqa: F811
    """TENDER-716: entity 2 "Beta Words (fictional)" states no form, so a form is ambiguous."""
    with engine.begin() as conn:
        conn.execute(sa.text("UPDATE entity SET name = 'Delta Phrase Oy' WHERE id = 3"))
    stated = _notice("100010-2026", "Beta Words Oy", "2026-03-04")
    sister = _notice("100011-2026", "Delta Phrase AB", "2026-03-04")
    _fake_with(monkeypatch, [stated, sister])
    result = run("--apply")
    assert result.exit_code == 0, result.output
    assert "ambiguous 100010-2026: entities 2\n" in result.stderr
    assert "matched_by_name 0 ambiguous 1 unmatched 1 " in result.stdout
    assert stored(engine) == []


@pytest.mark.parametrize(
    ("confidence", "by_name"),
    [("high", 1), ("medium", 1), ("low", 0), ("name_matched_unconfirmed", 0), ("ambiguous", 0)],
)
def test_checkable_legal_name_matches_and_is_judged(  # noqa: F811
    engine, monkeypatch, files, confidence, by_name
):
    """TENDER-717: entity 2 "Beta Words (fictional)" won under its legal name."""
    add_identifier(engine, 2, legal_name="Gizmo Holding Oy", confidence=confidence)
    _fake_with(monkeypatch, [_notice("100012-2026", "GIZMO HOLDING OY", "2026-03-04")])
    files["100012-2026"] = _file("Gizmo Holding Osakeyhtiö", "Beta Words")
    result = run("--apply")
    assert result.exit_code == 0, result.output
    assert f"matched_by_name {by_name} ambiguous 0 unmatched {1 - by_name} " in result.stdout
    assert f"won {by_name} lost 0 not_known 0 " in result.stdout
    assert stored(engine) == [(2, "100012-2026", "name", "third_party")] * by_name


def test_limit_is_passed_to_ted(engine, calls):  # noqa: F811
    assert run("--limit", "3").exit_code == 0
    assert calls[0]["limit"] == 3


def test_export_shows_track_record_with_notice_url(engine, calls, tmp_path):  # noqa: F811
    assert run("--apply").exit_code == 0
    out = tmp_path / "x.jsonl"
    args = ["export", "--scope", str(EXAMPLE), "--format", "json", "--out", str(out)]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    rows = [json.loads(t) for t in out.read_text().splitlines()]
    by_entity = {r["entity_id"]: r for r in rows}
    record = by_entity[2]["track_record"]
    assert record["count"] == 1 and record["source_tier"] == "third_party"
    assert record["newest"]["notice_id"] == "100001-2026"
    assert record["newest"]["award_date"] == "2026-03-04"
    assert record["newest"]["url"] == "https://ted.europa.eu/en/notice/-/detail/100001-2026"
    assert "track_record" not in by_entity[1]


# TMDIAG-586: diagnostics.


def _fake_with(monkeypatch: pytest.MonkeyPatch, notices: list[dict[str, object]]) -> None:
    def fake(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        return 200, json.dumps({"notices": notices}).encode()

    monkeypatch.setattr(cli, "_ted_transport", lambda: fake)
    monkeypatch.setattr(cli, "_tender_today", lambda: TODAY)


def test_duplicate_award_is_counted_once(engine, monkeypatch):  # noqa: F811
    dup = _notice("100001-2026", "BETA-WORDS", "2026-03-04")
    _fake_with(monkeypatch, [NOTICES[0], dup])
    result = run()
    assert result.exit_code == 0, result.output
    assert result.stdout == (
        "dry run: awards 2 outside_window 0 matched_by_id 0 matched_by_name 1 ambiguous 0"
        " unmatched 0 duplicate 1 won 1 lost 0 not_known 0 would_store 1 would_update 0\n"
    )


def test_per_country_awards_line_unfiltered(engine, calls):  # noqa: F811
    result = run()
    assert result.exit_code == 0, result.output
    assert "country - awards 6\n" in result.stderr


def test_per_country_awards_line_per_country(engine, monkeypatch):  # noqa: F811
    _fake_with(monkeypatch, NOTICES[:2])
    _two_country_pack(monkeypatch)
    result = run()
    assert result.exit_code == 0, result.output
    assert "country FI awards 2\ncountry SE awards 2\n" in result.stderr


def test_show_unmatched_lists_sorted_unique_names(engine, monkeypatch):  # noqa: F811
    extra = _notice("100007-2025", "Nobody GmbH", "2025-02-02")
    other = _notice("100008-2025", "Acme Translations Oy", "2025-02-03")
    _fake_with(monkeypatch, [*NOTICES, extra, other])
    result = run("--show-unmatched")
    assert result.exit_code == 0, result.output
    lines = [x for x in result.stderr.splitlines() if x.startswith("unmatched ")]
    assert lines == [
        "unmatched Acme Translations Oy -> acme translations",
        "unmatched Nobody GmbH -> nobody",
    ]
    assert "unmatched Nobody" not in run().stderr


def _two_country_pack(monkeypatch: pytest.MonkeyPatch) -> None:
    pack = cli._load_pack_or_exit(EXAMPLE)
    source = next(s for s in pack.sources.sources if s.tender_query is not None)
    assert source.tender_query is not None
    query = source.tender_query.model_copy(update={"countries": ["FI", "SE"]})
    source_copy = source.model_copy(update={"tender_query": query})
    sources = pack.sources.model_copy(update={"sources": [source_copy]})
    patched = pack.model_copy(update={"sources": sources})
    monkeypatch.setattr(cli, "_load_pack_or_exit", lambda scope: patched)


def test_fetched_utc_taken_per_query(engine, monkeypatch):  # noqa: F811
    batches = iter([[NOTICES[0]], [NOTICES[4]]])

    def fake(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        return 200, json.dumps({"notices": next(batches)}).encode()

    monkeypatch.setattr(cli, "_ted_transport", lambda: fake)
    monkeypatch.setattr(cli, "_tender_today", lambda: TODAY)
    _two_country_pack(monkeypatch)
    stamps: list[object] = []
    real = cli.datetime

    class Clock:
        @staticmethod
        def now(tz=None):
            value = real(2026, 12, 9, 10, len(stamps), tzinfo=tz)
            stamps.append(value)
            return value

    monkeypatch.setattr(cli, "datetime", Clock)
    captured: dict[str, object] = {}

    def record(session, m, run_id):
        captured[m.notice_id] = m.fetched_utc

    monkeypatch.setattr(cli, "record_award_match", record)
    assert run("--apply").exit_code == 0
    assert captured["100001-2026"] == stamps[0]
    assert captured["100005-2024"] == stamps[1]


# TMID-587: winner-id match and private unmatched log.


def test_winner_id_is_passed_and_matched_by_id(engine, monkeypatch):  # noqa: F811
    seen: list[tuple[object, tuple[str, ...]]] = []
    real = cli.match_award

    def spy(supplier, winner_ids, entities, *, winner_names=()):
        seen.append((supplier, tuple(winner_ids)))
        return real(supplier, winner_ids, entities, winner_names=winner_names)

    notice = _notice("100009-2026", "Renamed Oy", "2026-01-05")
    notice["winner-identifier"] = ["FI12345678"]
    _fake_with(monkeypatch, [notice])
    monkeypatch.setattr(cli, "match_award", spy)
    assert run().exit_code == 0
    assert seen == [("Renamed Oy", ("FI12345678",))]


def _git_repo(path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    (path / ".gitignore").write_text("private/\n")
    (path / "tracked.csv").write_text("")
    subprocess.run(["git", "-C", str(path), "add", ".gitignore", "tracked.csv"], check=True)
    (path / "private").mkdir()
    return path


def test_unmatched_log_written_to_ignored_path(engine, monkeypatch, tmp_path):  # noqa: F811
    nobody = _notice("100003-2025", "Nobody GmbH", "2025-01-02")
    nobody["winner-identifier"] = ["DE111", "DE222"]
    _fake_with(monkeypatch, [NOTICES[0], nobody])
    log = _git_repo(tmp_path) / "private" / "unmatched.csv"
    result = run("--unmatched-log", str(log))
    assert result.exit_code == 0, result.output
    assert log.read_text().splitlines() == [
        "country,notice_id,supplier,normalised,winner_ids",
        "FIN,100003-2025,Nobody GmbH,nobody,DE111;DE222",
    ]


@pytest.mark.parametrize("name", ["tracked.csv", "public.csv"])
def test_unmatched_log_refuses_unignored_path(engine, calls, tmp_path, name):  # noqa: F811
    log = _git_repo(tmp_path) / name
    result = run("--unmatched-log", str(log))
    assert result.exit_code != 0
    assert "--unmatched-log" in result.stderr
    if name == "tracked.csv":
        assert log.read_text() == ""
    else:
        assert not log.exists()
    assert calls == []


def test_unmatched_log_refuses_path_outside_repo(engine, calls, tmp_path):  # noqa: F811
    result = run("--unmatched-log", str(tmp_path / "u.csv"))
    assert result.exit_code != 0
    assert not (tmp_path / "u.csv").exists()
    assert calls == []


# TEDSPLIT-591: a capped country query is split by publication-date window.


def _windowed_fake(monkeypatch: pytest.MonkeyPatch, notices: list[dict[str, object]]):
    queries: list[str] = []

    def fake(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        query = str(json.loads(body)["query"])
        queries.append(query)
        lo = re.search(r"publication-date>=(\d{8})", query)
        hi = re.search(r"publication-date<=(\d{8})", query)
        keep = [
            n
            for n in notices
            if (lo is None or str(n["publication-date"])[:10].replace("-", "") >= lo.group(1))
            and (hi is None or str(n["publication-date"])[:10].replace("-", "") <= hi.group(1))
        ]
        return 200, json.dumps({"notices": keep}).encode()

    monkeypatch.setattr(cli, "_ted_transport", lambda: fake)
    monkeypatch.setattr(cli, "_tender_today", lambda: TODAY)
    return queries


def test_capped_country_splits_by_date_without_duplicates(engine, monkeypatch):  # noqa: F811
    queries = _windowed_fake(monkeypatch, NOTICES)
    result = run("--limit", "2")
    assert result.exit_code == 0, result.output
    assert "<=" not in queries[0]
    assert len(queries) > 1
    line = next(x for x in result.stderr.splitlines() if x.startswith("country - "))
    assert line.startswith("country - awards 5 slices ")
    assert "capped" not in line
    assert result.stdout.startswith("dry run: awards 5 outside_window 0 ")
    assert "duplicate 0" in result.stdout


def test_uncapped_country_makes_one_query(engine, monkeypatch):  # noqa: F811
    queries = _windowed_fake(monkeypatch, NOTICES)
    result = run()
    assert result.exit_code == 0, result.output
    assert len(queries) == 2 and "<=" not in queries[0]  # the second counts older notices
    assert "country - awards 5\n" in result.stderr


def test_split_stops_at_floor_and_reports_capped(engine, monkeypatch):  # noqa: F811
    same_day = [_notice(f"2000{i}-2026", "Nobody GmbH", "2026-03-04") for i in range(3)]
    queries = _windowed_fake(monkeypatch, same_day)
    result = run("--limit", "2")
    assert result.exit_code == 0, result.output
    assert len(queries) <= 1 + 2 * 6 + 1
    line = next(x for x in result.stderr.splitlines() if x.startswith("country - "))
    assert line.endswith(" capped 1"), line
    assert line.startswith("country - awards 2 slices ")


# TENDER-714: only awards that the matched provider won count.


def outcomes(engine: Engine) -> dict[str, str | None]:  # noqa: F811
    with Session(engine) as session:
        return {r.notice_id: r.outcome for r in session.scalars(sa.select(TenderAwardMatchRow))}


def track_records(tmp_path: Path) -> dict[int, dict[str, object]]:
    out = tmp_path / "t.jsonl"
    args = ["export", "--scope", str(EXAMPLE), "--format", "json", "--out", str(out)]
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    rows = [json.loads(t) for t in out.read_text().splitlines()]
    return {r["entity_id"]: r["track_record"] for r in rows if "track_record" in r}


def test_lost_and_unknown_awards_are_stored_but_not_exported(
    engine,  # noqa: F811
    calls,
    files,
    tmp_path,
):
    files["100001-2026"] = _file("Other Bidder", "Beta Words")
    del files["100005-2024"]
    result = run("--apply")
    assert result.exit_code == 0, result.output
    assert "won 0 lost 1 not_known 1 stored 2 updated 0" in result.stdout
    assert "notice files requested 2 unreadable 1\n" in result.stderr
    assert outcomes(engine) == {"100001-2026": "lost", "100005-2024": None}
    assert track_records(tmp_path) == {}


def test_rerun_asks_only_for_unresolved_notices(engine, calls, files):  # noqa: F811
    late = files.pop("100005-2024")
    assert run("--apply").exit_code == 0
    ASKED.clear()
    files["100005-2024"] = late
    result = run("--apply")
    assert "won 2 lost 0 not_known 0 stored 0 updated 1" in result.stdout
    assert ASKED == ["100005-2024"]
    ASKED.clear()
    assert "won 2 lost 0 not_known 0 stored 0 updated 0" in run("--apply").stdout
    assert ASKED == []


def test_old_store_gains_the_column_and_reads_not_known(
    engine,  # noqa: F811
    calls,
    tmp_path,
):
    assert run("--apply").exit_code == 0
    with engine.begin() as conn:  # the store as it was before TENDER-714
        conn.execute(sa.text("ALTER TABLE tender_award_match DROP COLUMN outcome"))
    assert track_records(tmp_path) == {}
    dry = run()
    assert "won 2 lost 0 not_known 0 would_store 0 would_update 2" in dry.stdout
    assert set(outcomes(engine).values()) == {None}
    assert "stored 0 updated 2" in run("--apply").stdout
    assert set(outcomes(engine).values()) == {"won"}
    assert set(track_records(tmp_path)) == {2, 3}


def _older(monkeypatch: pytest.MonkeyPatch, answer: dict[str, object]) -> list[dict[str, object]]:
    asked: list[dict[str, object]] = []

    def fake(url: str, body: bytes, headers: Mapping[str, str]) -> tuple[int, bytes]:
        request = json.loads(body)
        if "publication-date<=20231031" in request["query"]:
            asked.append(request)
            return 200, json.dumps(answer).encode()
        return 200, json.dumps({"notices": NOTICES[:1]}).encode()

    monkeypatch.setattr(cli, "_ted_transport", lambda: fake)
    monkeypatch.setattr(cli, "_tender_today", lambda: TODAY)
    _two_country_pack(monkeypatch)
    return asked


def test_older_notices_are_counted_not_read(engine, monkeypatch):  # noqa: F811
    asked = _older(monkeypatch, {"notices": [], "totalNoticeCount": 21})
    result = run()
    assert result.exit_code == 0, result.output
    assert "older notices without winner fields, not read: 42\n" in result.stderr
    assert [r["limit"] for r in asked] == [1, 1]
    assert "buyer-country IN (FIN)" in asked[0]["query"]
    assert all("winner-country" not in r["query"] for r in asked)


def test_missing_older_count_is_said_and_does_not_stop_the_run(engine, monkeypatch):  # noqa: F811
    _older(monkeypatch, {"notices": []})
    result = run()
    assert result.exit_code == 0, result.output
    assert "older notices without winner fields, not read: 0, not counted: FI SE\n" in result.stderr


# TENDER-739: multi-winner notices pass all winner_names through tender-match.


def test_multi_winner_notice_matches_second_winner_name(engine, monkeypatch, files):  # noqa: F811
    notice = _notice("100020-2026", "Unrelated Bidder", "2026-03-04")
    notice["winner-name"] = {"eng": ["Unrelated Bidder", "Beta Words"]}
    files["100020-2026"] = _file("Beta Words", "Unrelated Bidder")
    _fake_with(monkeypatch, [notice])
    result = run("--apply")
    assert result.exit_code == 0, result.output
    assert "matched_by_name 1 ambiguous 0 unmatched 0 " in result.stdout
    assert "won 1 lost 0 not_known 0 stored 1 updated 0" in result.stdout
    assert stored(engine) == [(2, "100020-2026", "name", "third_party")]
