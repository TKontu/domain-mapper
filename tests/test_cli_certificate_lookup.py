"""CERT-715: ``landscape certificate-lookup`` on an invented pack and answers; SQLite, no network."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
import yaml
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core.entity_identifier_store import EntityIdentifierRow
from core.entity_store import Entity
from core.runs import create_all

EXAMPLE = Path(__file__).resolve().parents[1] / "scopes" / "_example"
SEARCH_URL = "https://certs.example/api"
LIST_URL = "https://list.example/all"
SOURCES = [
    {
        "id": "certs", "role": "verification", "adapter": "certificate_search",
        "access": "public search form", "licence": "terms silent (invented)",
        "params": {
            "kind": "search", "url": SEARCH_URL, "query_field": "q", "items": "rows",
            "page_size": 5, "fields": {"holder": "owner", "number": "no"},
        },
    },
    {
        "id": "register", "role": "verification", "adapter": "certificate_search",
        "access": "public list", "licence": "CC BY 4.0",
        "params": {"kind": "list", "url": LIST_URL, "fields": {"holder": "owner", "number": "no"}},
    },
]  # fmt: skip


class Net:
    def __init__(self) -> None:
        self.queries: list[str] = []
        self.gets = 0
        self.robots: dict[str, int] = {}
        self.answers: dict[str, list[str]] = {}
        self.status = 200

    def post(self, url, body, headers):
        query = json.loads(body)["q"]
        self.queries.append(query)
        rows = [{"owner": o, "no": f"N{i}"} for i, o in enumerate(self.answers.get(query, []))]
        return self.status, json.dumps({"rows": rows}).encode()

    def get(self, url):
        self.gets += 1
        return 200, json.dumps([{"owner": "Beta Labs Oy", "no": "R1", "mail": "x@y"}]).encode()

    def get_robots(self, url):
        return self.robots.get(url, 404), b"", None


@pytest.fixture
def net(tmp_path, monkeypatch) -> Net:
    for key in list(os.environ):
        if key.startswith("DM_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    url = f"sqlite:///{tmp_path}/dm.sqlite"
    monkeypatch.setenv("DM_DATABASE_URL", url)
    engine = create_engine(url)
    create_all(engine)
    with Session(engine) as session, session.begin():
        for eid, name in enumerate(
            ["Alpha Testing Oy", "Services - Beta", "Gamma - Home", "Delta Oy"], start=1
        ):
            session.add(Entity(id=eid, scope_id="example", name=name,
                               primary_domain=f"e{eid}.example", status="in_scope"))  # fmt: skip
        session.flush()
        for eid, legal, confidence in ((2, "Beta Labs Oy", "high"), (4, "Wrong Oy", "low")):
            session.add(EntityIdentifierRow(
                entity_id=eid, country="FI", scheme="business_id", value=f"{eid}", method="m",
                legal_name=legal, confidence=confidence, source="s",
                checked_utc=datetime(2030, 1, 1, tzinfo=UTC)))  # fmt: skip
    engine.dispose()
    pack = tmp_path / "pack"
    shutil.copytree(EXAMPLE, pack)
    data = yaml.safe_load((pack / "sources.yaml").read_text())
    data["sources"] += SOURCES
    (pack / "sources.yaml").write_text(yaml.safe_dump(data))
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("private/\n")
    (tmp_path / "private").mkdir()
    fake = Net()
    monkeypatch.setattr(
        cli, "_certificate_transports", lambda spec: (fake.post, fake.get, fake.get_robots)
    )
    monkeypatch.setattr("adapters.certificate_search.MIN_DELAY_S", 0.0)
    return fake


def run(*args: str):
    return CliRunner().invoke(cli.app, ["certificate-lookup", "--scope", "pack", *args])


def receipts(out: str = "private/run") -> list[dict[str, object]]:
    return [json.loads(x) for x in (Path(out) / "receipts.jsonl").read_text().splitlines()]


def test_dry_run_is_the_default_and_sends_nothing(net: Net) -> None:
    done = run()
    assert done.exit_code == 0, done.output
    assert net.queries == [] and net.gets == 0
    # entity 3 has only a page title for a name; the low-confidence legal name is not used
    assert "entity 3 skipped no-name" in done.output
    assert "source certs would_look_up 3" in done.output
    assert "source register would_look_up 3" in done.output


def test_live_run_writes_one_receipt_per_lookup(net: Net) -> None:
    net.answers = {
        "Alpha Testing": ["ALPHA TESTING Oy", "Alpha Testing Group Oy", "Other Oy"],
        "Delta": ["Delta Works Oy"],
    }
    done = run("--live", "--out", "private/run")
    assert done.exit_code == 0, done.output
    assert net.queries == ["Alpha Testing", "Beta Labs", "Delta"] and net.gets == 1
    rows = {(r["source"], r["entity_id"]): r for r in receipts()}
    assert len(rows) == 6
    hit = rows["certs", 1]
    assert (hit["outcome"], hit["query"], hit["url"], hit["status"]) == (
        "found", "Alpha Testing", SEARCH_URL, 200)  # fmt: skip
    assert [(r["relation"], r["holder"]) for r in hit["results"]] == [
        ("match", "ALPHA TESTING Oy"), ("ambiguous", "Alpha Testing Group Oy")]  # fmt: skip
    assert hit["other_hits"] == 1 and hit["fetched_utc"]
    stored = (Path("private/run/answers") / f"{hit['sha256']}.json").read_bytes()
    assert json.loads(stored)["rows"][0]["owner"] == "ALPHA TESTING Oy"
    assert rows["certs", 2]["outcome"] == "not found in this source"
    assert rows["certs", 4]["outcome"] == "ambiguous"
    assert rows["register", 2]["outcome"] == "found"
    assert "x@y" not in "".join(p.read_text() for p in Path("private/run/answers").iterdir())


def test_cut_answer_without_a_match_is_inconclusive(net: Net) -> None:
    net.answers = {"Delta": ["One", "Two", "Three", "Four", "Five"]}
    assert run("--live", "--out", "private/run", "--entity", "4").exit_code == 0
    assert receipts()[0]["outcome"] == "inconclusive: more hits than the source shows"


def test_name_shared_by_two_entities_is_ambiguous(net: Net) -> None:
    Path("names.csv").write_text("entity_id,name\n3,Alpha Testing Oy\n")
    net.answers = {"Alpha Testing": ["Alpha Testing Oy"]}
    done = run("--live", "--out", "private/run", "--names", "names.csv", "--source", "certs")
    assert done.exit_code == 0, done.output
    assert net.queries.count("Alpha Testing") == 1
    by_entity = {r["entity_id"]: r["outcome"] for r in receipts()}
    assert by_entity[1] == by_entity[3] == "ambiguous"


def test_name_shared_with_an_entity_outside_the_selection_is_ambiguous(net: Net) -> None:
    Path("names.csv").write_text("entity_id,name\n3,Alpha Testing Oy\n")
    net.answers = {"Alpha Testing": ["Alpha Testing Oy"]}
    run("--live", "--out", "private/run", "--names", "names.csv", "--source", "certs",
        "--entity", "1")  # fmt: skip
    assert [r["outcome"] for r in receipts()] == ["ambiguous"]


def test_refusing_source_stops_and_the_other_one_still_runs(net: Net) -> None:
    net.status = 403
    done = run("--live", "--out", "private/run")
    assert done.exit_code == 1
    assert net.queries == ["Alpha Testing"] and net.gets == 1
    rows = receipts()
    assert [r["outcome"] for r in rows if r["source"] == "certs"] == ["failed"]
    assert "403" in str(rows[0]["error"]) and rows[0]["results"] == []
    assert len([r for r in rows if r["source"] == "register"]) == 3


def test_robots_refusal_sends_no_query(net: Net) -> None:
    net.robots = {"https://certs.example/robots.txt": 403}
    assert run("--live", "--out", "private/run", "--source", "certs").exit_code == 1
    assert net.queries == []


@pytest.mark.parametrize(
    "args",
    [
        ("--live",),
        ("--live", "--out", "tracked"),
        ("--source", "nope"),
        ("--source", "example_tenders"),
        ("--entity", "99"),
        ("--names", "missing.csv"),
    ],
)
def test_bad_options_send_nothing(net: Net, args: tuple[str, ...]) -> None:
    assert run(*args).exit_code in (1, 2)
    assert net.queries == [] and net.gets == 0


def test_earlier_receipts_are_never_overwritten(net: Net) -> None:
    assert run("--live", "--out", "private/run").exit_code == 0
    before = Path("private/run/receipts.jsonl").read_text()
    assert run("--live", "--out", "private/run").exit_code == 2
    assert Path("private/run/receipts.jsonl").read_text() == before


def test_source_without_recorded_terms_is_refused(net: Net) -> None:
    path = Path("pack/sources.yaml")
    data = yaml.safe_load(path.read_text())
    data["sources"][-1].pop("licence")
    path.write_text(yaml.safe_dump(data))
    done = run()
    assert done.exit_code == 2 and "licence" in done.output


def test_bad_declaration_is_refused(net: Net) -> None:
    path = Path("pack/sources.yaml")
    data = yaml.safe_load(path.read_text())
    data["sources"][-1]["params"]["url"] = "http://list.example/all"
    path.write_text(yaml.safe_dump(data))
    assert run().exit_code == 2
