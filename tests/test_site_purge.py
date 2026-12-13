"""SITE-707: ``landscape site-purge`` lists, then removes, what stores and run files hold of an
excluded domain. Invented data; SQLite files under a temp directory."""

from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from pathlib import Path

import pytest
import sqlalchemy as sa
import yaml
from typer.testing import CliRunner

from app import cli, site_purge
from core.capability_map import item_id
from core.runs import create_all

EXAMPLE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
SECRET = "Our twelve halls hum with careful measuring."  # a sentence of an excluded page
ALLOWED = "The public list names the agency."
BAD, OK = "https://www.example.org/", "https://list.test/agency"
NOW = "2026-01-02 03:04:05.000000"


def sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def insert(db: sqlite3.Connection, table: str, **values: object) -> None:
    """Insert a row; columns without a default get a neutral value that the checks accept."""
    for _, name, kind, notnull, default, pk in db.execute(f"PRAGMA table_info({table})").fetchall():
        if notnull and default is None and not pk and name not in values:
            number = any(k in kind for k in ("INT", "BOOL", "NUM", "DOUB"))
            values[name] = 0 if number else NOW if "DATE" in kind else "[]" if "JSON" in kind else "x"
    marks = ",".join("?" * len(values))
    db.execute(f"INSERT INTO {table} ({','.join(values)}) VALUES ({marks})", list(values.values()))


def assessment(db: sqlite3.Connection, i: int, entity: int, criterion: str, **more: object) -> None:
    values = {
        "status": "strong", "rationale": f"It says: {SECRET}", "decided_by": "auto",
        "route_kind": "accept", "run_id": 1, "created_at": NOW,
    }  # fmt: skip
    insert(db, "assessment", id=i, entity_id=entity, criterion_id=criterion, **{**values, **more})


def build(path: Path) -> None:
    """Entity 1: excluded site and a public list; 2: merged into 1; 3: another provider."""
    engine = sa.create_engine(f"sqlite:///{path}")
    create_all(engine)
    engine.dispose()
    db = sqlite3.connect(path)
    insert(db, "run", id=1, stage="crawl", status="finished")
    insert(db, "llm_call", id=1, run_id=1, status="ok", purpose="assess")
    for i, domain in ((1, "example.org"), (2, "old.test"), (3, "notexample.org")):
        insert(db, "entity", id=i, scope_id="example", name=f"E{i}", primary_domain=domain)
    db.execute("UPDATE entity SET merged_into = 1 WHERE id = 2")
    pages = [(1, 1, BAD, BAD), (2, 1, "https://ok.test/r", BAD + "r"), (3, 1, OK, OK),
             (4, 3, "https://notexample.org/", "https://notexample.org/")]  # fmt: skip
    for i, entity, url, final in pages:
        insert(db, "snapshot", id=i, entity_id=entity, url=url, final_url=final,
               sha256=sha(f"raw{i}"), run_id=1)  # fmt: skip
        text = SECRET if i < 3 else ALLOWED
        insert(db, "chunk", id=10 * i, snapshot_id=i, seq=0, text=text)
    for i, entity in ((1, 1), (2, 3)):
        insert(db, "entity_brief", id=i, entity_id=entity, summary=SECRET if i == 1 else "fine",
               path="long", run_id=1)  # fmt: skip
        insert(db, "offering", id=i, entity_brief_id=i, entity_id=entity, label="L",
               relation="unclear")  # fmt: skip
        insert(db, "page_note", id=i, note_key=f"k{i}", entity_id=entity, notes_json=SECRET[i:])
        insert(db, "screen_result", id=i, entity_id=entity, run_id=1, reason="r")
    insert(db, "screen_result", id=3, entity_id=2, run_id=1, reason=SECRET)
    # 1 excluded evidence only; 2 both; 3 silent on excluded pages; 4 the same with a register
    # check; 5 another provider; 6 of the merged entity, nothing recorded; 7 public list only
    assessment(db, 1, 1, "c1", entity_brief_id=1)
    assessment(db, 2, 1, "c2", entity_brief_id=1)
    assessment(db, 3, 1, "c3", status="silent", route_kind="silent", entity_brief_id=1)
    assessment(db, 4, 1, "c4", status="silent", route_kind="silent", entity_brief_id=1)
    assessment(db, 5, 3, "c1", rationale="fine", entity_brief_id=2)
    assessment(db, 6, 2, "c1", status="silent", route_kind="silent")
    assessment(db, 7, 1, "c5", rationale="from the list")
    evidence = [(1, 1, 10, SECRET), (2, 2, 20, SECRET), (3, 2, 30, ALLOWED), (4, 5, 40, ALLOWED),
                (5, 7, 30, ALLOWED)]  # fmt: skip
    for i, owner, chunk, quote in evidence:
        insert(db, "evidence", id=i, assessment_id=owner, chunk_id=chunk, quote=quote, grounded=1)
    for owner, chunk in ((1, 10), (2, 20), (2, 30), (3, 10), (4, 10), (5, 40), (7, 30)):
        rank = 1 + (owner == 2 and chunk == 30)
        insert(db, "assessment_retrieval", assessment_id=owner, rank=rank, chunk_id=chunk)
    for i, owner, outcome in ((1, 4, "confirmed"), (2, 3, "not_checkable")):
        insert(db, "claim_check", id=i, assessment_id=owner, outcome=outcome)
    for i, (value, ev) in enumerate(((1, 1), (2, 3), (5, 4)), start=1):
        insert(db, "support_check", id=i, value_table="assessment", value_id=value, evidence_id=ev,
               question="supports_value", answer="yes")  # fmt: skip
    # 1 from a register; 2 from the excluded site; 3 from both
    insert(db, "attribute_value", id=1, entity_id=1, attribute_id="a1", value_json='"r"',
           register_source="https://register.test/1")  # fmt: skip
    insert(db, "attribute_value", id=2, entity_id=1, attribute_id="a2", value_json='"hum"')
    insert(db, "attribute_value", id=3, entity_id=1, attribute_id="a3", value_json='"list"')
    for i, value, chunk in ((6, 2, 10), (7, 3, 10), (8, 3, 30)):
        insert(db, "evidence", id=i, attribute_value_id=value, chunk_id=chunk, grounded=1,
               quote=SECRET if chunk == 10 else ALLOWED)  # fmt: skip
    units = (("crawl", "1"), ("screen", "1"), ("understand", "1"), ("assess", "1:c1"),
             ("assess", "2:c1"), ("assess", "3:c1"), ("understand", "3"), ("assess", "11:c1"))  # fmt: skip
    for i, (stage, key) in enumerate(units, start=1):
        insert(db, "work_unit", id=i, run_id=1, stage=stage, unit_key=key, status="done")
    db.commit()
    db.close()


def item(url: str, text: str, entity: int = 1) -> dict[str, object]:
    return {"entity_id": entity, "kind": "service", "text": text, "quote": text, "url": url,
            "accepted": True, "grounded": True}  # fmt: skip


class Case:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.pack = tmp_path / "pack"
        shutil.copytree(EXAMPLE, self.pack)
        path = self.pack / "scope.yaml"
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        data["excluded_domains"] = [
            {"domain": "example.org", "reason": "terms", "since": "2026-01-31"}
        ]
        path.write_text(yaml.safe_dump(data), encoding="utf-8")
        self.store = tmp_path / "a.sqlite"
        build(self.store)
        self.raw = tmp_path / "raw"
        for i in range(1, 5):
            blob = self.blob(i)
            blob.parent.mkdir(parents=True, exist_ok=True)
            blob.write_text(f"raw{i}", encoding="utf-8")
        self.list = tmp_path / "targets.json"
        self.bad = item(BAD + "a", SECRET)
        self.good = item(OK, ALLOWED)
        self.items = self.write("items.jsonl", self.bad, self.good)
        self.bad_id, self.good_id = item_id(self.bad), item_id(self.good)

    def blob(self, i: int) -> Path:
        digest = sha(f"raw{i}")
        return self.raw / digest[:2] / digest[2:4] / digest

    def write(self, name: str, *rows: object) -> Path:
        path = self.tmp / name
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return path

    def run(self, *args: object, code: int = 0):  # noqa: ANN201
        argv = ["site-purge", "--scope", self.pack, "--list", self.list, *args]
        result = CliRunner().invoke(cli.app, [str(a) for a in argv])
        assert result.exit_code == code, (result.output, result.exception)
        return result

    def purge(self, *files: Path, stores: tuple[Path, ...] = ()) -> dict[str, object]:
        args: list[object] = ["--raw", self.raw]
        for s in stores or (self.store,):
            args += ["--store", s]
        for f in files:
            args += ["--file", f]
        self.run(*args)
        listed = json.loads(self.list.read_text(encoding="utf-8"))
        self.run("--go")
        return listed

    def rows(self, sql: str, store: Path | None = None) -> list[tuple[object, ...]]:
        db = sqlite3.connect(store or self.store)
        try:
            return db.execute(sql).fetchall()
        finally:
            db.close()


@pytest.fixture
def case(tmp_path: Path) -> Case:
    return Case(tmp_path)


def test_dry_run_lists_and_changes_nothing(case: Case) -> None:
    before = {p: p.read_bytes() for p in case.tmp.rglob("*") if p.is_file()}
    result = case.run("--store", case.store, "--raw", case.raw, "--file", case.items)
    assert "dry run" in result.stdout
    assert {p: p.read_bytes() for p in before} == before
    assert {p for p in case.tmp.rglob("*") if p.is_file()} == {*before, case.list}
    listed = json.loads(case.list.read_text(encoding="utf-8"))
    (store,) = listed["stores"]
    assert store["path"] == str(case.store) and store["snapshots"] == [1, 2]
    assert store["delete"] == {
        "assessment": 3, "assessment_retrieval": 4, "attribute_value": 1, "chunk": 2,
        "claim_check": 1, "entity_brief": 1, "evidence": 4, "offering": 1, "page_note": 1,
        "screen_result": 2, "snapshot": 2, "support_check": 1, "work_unit": 4,
    }  # fmt: skip
    assert store["rewrite"] == {"kept": 1, "register": 1}
    (raw,) = listed["raw"]
    assert raw["delete"] == sorted([sha("raw1"), sha("raw2")]) and raw["absent"] == []
    assert listed["files"][0]["removed"] == 1


def test_purge_removes_the_site_and_keeps_the_rest(case: Case) -> None:
    case.purge()
    assert case.rows("SELECT id FROM snapshot") == [(3,), (4,)]
    assert case.rows("SELECT id FROM chunk") == [(30,), (40,)]
    assert case.rows("SELECT id FROM evidence ORDER BY id") == [(3,), (4,), (5,), (8,)]
    assert case.rows("SELECT id FROM attribute_value") == [(1,), (3,)]
    got = case.rows(
        "SELECT id, status, abstain_reason, rationale, entity_brief_id FROM assessment ORDER BY id"
    )
    note = site_purge.REMOVED_NOTE
    assert got == [
        (2, "strong", None, note, None),
        (4, "silent", "no_pages", note, None),
        (5, "strong", None, "fine", 2),
        (7, "strong", None, "from the list", None),
    ]
    assert case.rows("SELECT assessment_id, outcome FROM claim_check") == [(4, "confirmed")]
    assert case.rows("SELECT id FROM support_check ORDER BY id") == [(2,), (3,)]
    for table in ("entity_brief", "offering", "page_note", "screen_result"):
        assert case.rows(f"SELECT id FROM {table}") == [(2,)], table
    units = case.rows("SELECT stage, unit_key FROM work_unit ORDER BY id")
    assert units == [("crawl", "1"), ("assess", "3:c1"), ("understand", "3"), ("assess", "11:c1")]
    assert [len(case.rows(f"SELECT id FROM {t}")) for t in ("run", "llm_call", "entity")] == [
        1, 1, 3,
    ]  # fmt: skip
    assert case.rows("PRAGMA foreign_key_check") == []
    assert [case.blob(i).exists() for i in range(1, 5)] == [False, False, True, True]


def test_the_text_is_gone_from_the_file(case: Case) -> None:
    assert SECRET.encode() in case.store.read_bytes()
    case.purge(case.items)
    for path in (case.store, case.items):
        assert SECRET.encode() not in path.read_bytes()
        assert ALLOWED.encode() in path.read_bytes()
    assert not [p for p in case.tmp.iterdir() if p.name.endswith(("-wal", "-journal", ".tmp"))]


def test_write_ahead_log_is_emptied_too(case: Case) -> None:
    db = sqlite3.connect(case.store)
    db.execute("PRAGMA journal_mode=WAL")
    db.close()
    case.purge()
    for path in case.tmp.glob("a.sqlite*"):
        assert SECRET.encode() not in path.read_bytes(), path


def test_shared_bytes_stay_while_any_given_store_needs_them(case: Case) -> None:
    other = case.tmp / "b.sqlite"
    shutil.copy(case.store, other)
    db = sqlite3.connect(other)
    db.execute("UPDATE snapshot SET sha256 = ? WHERE id = 3", (sha("raw1"),))
    db.commit()
    db.close()
    listed = case.purge(stores=(case.store, other))
    assert listed["raw"][0]["kept"] == [sha("raw1")]  # type: ignore[index]
    assert case.blob(1).exists() and not case.blob(2).exists()


def test_label_files_lose_the_removed_items(case: Case) -> None:
    taxonomy = case.tmp / "taxonomy.json"
    taxonomy.write_text(
        json.dumps({"services": {"A": [case.bad_id, case.good_id], "B": [case.bad_id]},
                    "considered": [case.good_id, case.bad_id], "usd": 1}, indent=2)
    )  # fmt: skip
    verdicts = case.write(
        "taxonomy.json.verdicts.jsonl",
        {"params": {"items": "digest"}},
        {"pass": 1, "verdicts": [["services", "A", case.bad_id, "supported"],
                                 ["services", "A", case.good_id, "supported"]]},
    )  # fmt: skip
    accepted = case.tmp / "accepted.json"
    accepted.write_text(json.dumps({"1": [BAD + "x.pdf", OK]}))
    untouched = case.write("other.jsonl", {"pass": 2, "verdicts": []})
    stamp = untouched.stat().st_mtime_ns
    case.purge(case.items, taxonomy, verdicts, accepted, untouched)
    assert json.loads(taxonomy.read_text()) == {
        "services": {"A": [case.good_id], "B": []}, "considered": [case.good_id], "usd": 1,
    }  # fmt: skip
    rows = [json.loads(x) for x in verdicts.read_text().splitlines()]
    assert rows[1]["verdicts"] == [["services", "A", case.good_id, "supported"]]
    assert json.loads(accepted.read_text()) == {"1": [OK]}
    assert untouched.stat().st_mtime_ns == stamp


def export_row(i: int, entity: int, criterion: str, *urls: str, **more: object) -> dict[str, object]:
    found = [{"chunk_id": 1, "quote": SECRET if u == BAD else ALLOWED, "grounded": True, "url": u}
             for u in urls]  # fmt: skip
    register = {"value": "r", "evidence": [], "receipt": {"register_source": "https://r.test"}}
    stated = {"value": "hum", "evidence": [{"url": BAD, "quote": SECRET}]}
    return {
        "id": i, "entity_id": entity, "criterion_id": criterion, "status": "strong",
        "rationale": SECRET if entity == 1 else "fine", "evidence": found, "cell_state": "evidenced",
        "created_at": "2026-01-02T03:04:05+00:00", "receipt": {"hint_present": True},
        "origin": {"evidence": found}, "facts": {"a1": register, "a2": stated}, **more,
    }  # fmt: skip


def test_export_follows_the_store(case: Case) -> None:
    check = {"outcome": "confirmed", "matches": []}
    export = case.write(
        "export.jsonl",
        export_row(1, 1, "c1", BAD),
        export_row(2, 1, "c2", BAD, OK),
        export_row(3, 1, "c3", status="silent"),
        export_row(4, 1, "c4", status="silent", register=check),
        export_row(5, 3, "c1", OK, facts={}),
        export_row(7, 1, "c5", OK, rationale="from the list", facts={}),
    )
    last = export.read_text(encoding="utf-8").splitlines()[4:]
    case.purge(export)
    text = export.read_text(encoding="utf-8")
    assert SECRET not in text and "example.org/" not in text.replace("notexample.org", "")
    assert text.splitlines()[2:] == last  # rows that never used the site are the same bytes
    kept, listed = (json.loads(x) for x in text.splitlines()[:2])
    assert (kept["id"], kept["status"], len(kept["evidence"])) == (2, "strong", 1)
    assert kept["rationale"] == site_purge.REMOVED_NOTE and kept["receipt"] is None
    assert list(kept["facts"]) == ["a1"]
    assert (listed["id"], listed["status"], listed["abstain_reason"]) == (4, "silent", "no_pages")
    assert listed["cell_state"] == "register_listed" and listed["register"] == check


def test_export_of_another_store_is_refused(case: Case) -> None:
    export = case.write("export.jsonl", export_row(99, 1, "c1", BAD))
    result = case.run("--store", case.store, "--file", export, code=2)
    assert "not in a given store" in result.stderr and not case.list.exists()


def test_go_needs_the_reviewed_list_to_still_hold(case: Case) -> None:
    case.run("--go", code=2)  # no list yet
    case.run("--store", case.store)
    db = sqlite3.connect(case.store)
    db.execute("UPDATE entity SET name = 'changed' WHERE id = 3")
    db.commit()
    db.close()
    before = case.store.read_bytes()
    assert "differs from the list" in case.run("--go", code=2).stderr
    assert case.store.read_bytes() == before
    assert "from the list" in case.run("--store", case.store, "--go", code=2).stderr


def test_a_second_purge_finds_nothing(case: Case) -> None:
    case.purge(case.items)
    before = case.store.read_bytes()
    listed = case.purge(case.items)
    assert listed["stores"][0]["delete"] == {}  # type: ignore[index]
    assert listed["stores"][0]["rewrite"] == {}  # type: ignore[index]
    assert listed["files"][0]["removed"] == 0  # type: ignore[index]
    assert case.store.read_bytes() == before


def test_unknown_reference_and_bad_input_are_refused(case: Case) -> None:
    db = sqlite3.connect(case.store)
    db.execute("CREATE TABLE later (id INTEGER PRIMARY KEY, chunk_id INTEGER)")
    db.commit()
    db.close()
    assert "later.chunk_id" in case.run("--store", case.store, code=2).stderr
    assert "unsupported file type" in case.run("--file", case.pack / "scope.yaml", code=2).stderr
    assert "not found" in case.run("--store", case.tmp / "none.sqlite", code=2).stderr


def test_failed_foreign_key_check_rolls_back(case: Case, monkeypatch: pytest.MonkeyPatch) -> None:
    case.run("--store", case.store)
    before = case.rows("SELECT id FROM snapshot")
    order = tuple(t for t in site_purge.DELETE_ORDER if t != "offering")
    monkeypatch.setattr(site_purge, "DELETE_ORDER", order)
    assert "foreign key" in case.run("--go", code=2).stderr
    assert case.rows("SELECT id FROM snapshot") == before


def test_pack_without_exclusions_is_refused(case: Case) -> None:
    path = case.pack / "scope.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data.pop("excluded_domains")
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    assert "no excluded domain" in case.run("--store", case.store, code=2).stderr


def test_reference_store_names_bytes_but_is_not_changed(case: Case) -> None:
    """An older store knows pages that the stores in use no longer have; bytes are shared."""
    older = case.tmp / "older.sqlite"
    shutil.copy(case.store, older)
    db = sqlite3.connect(case.store)
    db.execute("DELETE FROM snapshot WHERE id = 2")
    db.commit()
    db.close()
    before = older.read_bytes()
    case.run("--store", case.store, "--raw", case.raw)
    assert sha("raw2") not in json.loads(case.list.read_text())["raw"][0]["delete"]
    case.run("--store", case.store, "--raw", case.raw, "--reference", older)
    assert sha("raw2") in json.loads(case.list.read_text())["raw"][0]["delete"]
    case.run("--go")
    assert not case.blob(1).exists() and not case.blob(2).exists() and case.blob(3).exists()
    assert older.read_bytes() == before


# --- entity names taken from an excluded page (SITE-710) ------------------------------------------

TAKEN, TITLE = "Humming Halls Ltd", "Home | Halls"


def origins(case: Case, *rows: tuple[int, str, str | None, int | None], **names: str) -> None:
    """Origin rows ``(entity, old, new, snapshot)`` in id order; ``e1="x"`` names an entity."""
    db = sqlite3.connect(case.store)
    for i, (entity, old, new, snapshot) in enumerate(rows, start=1):
        insert(db, "entity_name_origin", id=i, entity_id=entity, old_name=old, new_name=new,
               origin="schema.org" if new else "flagged:x", snapshot_id=snapshot, run_id=1)  # fmt: skip
    for key, name in names.items():
        db.execute("UPDATE entity SET name = ? WHERE id = ?", (name, key[1:]))
    db.commit()
    db.close()


def names_after(case: Case) -> tuple[dict[str, object], dict[int, str], list[tuple[object, ...]]]:
    """Purge; return the listed names, the entity names and the origin rows that are left."""
    (store,) = case.purge()["stores"]  # type: ignore[misc]
    left = case.rows("SELECT entity_id, old_name, new_name FROM entity_name_origin ORDER BY id")
    names = dict(case.rows("SELECT id, name FROM entity ORDER BY id"))
    return store.get("names", {}), names, left  # type: ignore[return-value]


def test_name_taken_from_an_excluded_page_is_put_back(case: Case) -> None:
    origins(case, (1, TITLE, TAKEN, 1), (3, "A | B", "List Ltd", 4), e1=TAKEN, e3="List Ltd")
    listed, names, left = names_after(case)
    assert names == {1: TITLE, 2: "E2", 3: "List Ltd"}
    assert left == [(3, "A | B", "List Ltd")]
    assert listed == {"put_back": [1]}
    assert TAKEN.encode() not in case.store.read_bytes()
    text = case.list.read_text(encoding="utf-8")
    assert TAKEN not in text and TITLE not in text  # ids and counts only
    assert case.purge()["stores"][0].get("names") is None  # type: ignore[index]


def test_put_back_is_shown_before_it_is_applied(case: Case) -> None:
    origins(case, (1, TITLE, TAKEN, 1), e1=TAKEN)
    before = case.store.read_bytes()
    out = case.run("--store", case.store).stdout
    assert "names: 1 put back" in out and TAKEN not in out
    assert case.store.read_bytes() == before


@pytest.mark.parametrize(
    ("rows", "now", "then", "left"),
    [
        # both names of the chain are from excluded pages
        ([(1, TITLE, TAKEN, 1), (1, TAKEN, "Other", 2)], "Other", TITLE, []),
        # the current one is from a page that stays; the older row keeps no taken name
        ([(1, TITLE, TAKEN, 1), (1, TAKEN, "Fine", 3)], "Fine", "Fine", [(1, TITLE, "Fine")]),
        # the old name of the excluded one is from a page that stays
        ([(1, TITLE, "Fine", 3), (1, "Fine", TAKEN, 1)], TAKEN, "Fine", [(1, TITLE, "Fine")]),
        # renamed by hand between the two: that name is put back
        ([(1, TITLE, TAKEN, 1), (1, "By | hand", "Other", 2)], "Other", "By | hand", []),
        # a flag row has no page
        ([(1, TITLE, None, None), (1, TITLE, TAKEN, 1)], TAKEN, TITLE, [(1, TITLE, None)]),
        # the same name was stated by a page that stays, later
        ([(1, TITLE, TAKEN, 1), (1, TITLE, TAKEN, 3)], TAKEN, TAKEN, [(1, TITLE, TAKEN)]),
    ],
)
def test_chain_of_renames(
    case: Case,
    rows: list[tuple[int, str, str | None, int | None]],
    now: str,
    then: str,
    left: list[tuple[object, ...]],
) -> None:
    origins(case, *rows, e1=now)
    _, names, kept = names_after(case)
    assert names[1] == then and kept == left


def test_name_changed_since_is_left_and_counted(case: Case) -> None:
    origins(case, (1, TITLE, TAKEN, 1), e1="By hand")
    listed, names, left = names_after(case)
    assert names[1] == "By hand" and left == []
    assert listed == {"changed_since": [1]}
    assert TAKEN.encode() not in case.store.read_bytes()


def test_name_of_a_merged_entity_is_put_back(case: Case) -> None:
    """``merge`` moves the snapshots to the target; the origin row stays with the source."""
    origins(case, (2, TITLE, TAKEN, 1), e2=TAKEN)
    listed, names, left = names_after(case)
    assert names == {1: "E1", 2: TITLE, 3: "E3"} and left == [] and listed == {"put_back": [2]}


def test_name_from_a_snapshot_that_is_gone(case: Case) -> None:
    """Unknown page: not trusted for an entity with excluded pages, left and listed otherwise."""
    origins(case, (1, TITLE, TAKEN, 99), (3, "A | B", "List Ltd", 98), e1=TAKEN, e3="List Ltd")
    listed, names, left = names_after(case)
    assert names == {1: TITLE, 2: "E2", 3: "List Ltd"} and left == [(3, "A | B", "List Ltd")]
    assert listed == {"put_back": [1], "unknown_page": [3]}


def test_list_of_the_previous_version(case: Case) -> None:
    """It has no names: refused where a name would be put back, still right where none would."""
    for taken in (False, True):
        if taken:
            origins(case, (1, TITLE, TAKEN, 1), e1=TAKEN)
        case.run("--store", case.store)
        listed = json.loads(case.list.read_text(encoding="utf-8"))
        assert ("names" in listed["stores"][0]) is taken
    del listed["stores"][0]["names"]
    case.list.write_text(json.dumps(listed), encoding="utf-8")
    before = case.store.read_bytes()
    assert "differs from the list" in case.run("--go", code=2).stderr
    assert case.store.read_bytes() == before


def test_store_without_the_origin_table(case: Case) -> None:
    db = sqlite3.connect(case.store)
    db.execute("DROP TABLE entity_name_origin")
    db.commit()
    db.close()
    (store,) = case.purge()["stores"]  # type: ignore[misc]
    assert "names" not in store
    assert case.rows("SELECT name FROM entity ORDER BY id") == [("E1",), ("E2",), ("E3",)]
