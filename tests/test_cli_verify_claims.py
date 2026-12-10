"""SO-02: ``landscape verify-claims`` end to end on the example pack; SQLite, no network."""

from __future__ import annotations

import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest
import sqlalchemy as sa
import yaml
from sqlalchemy import Engine, create_engine, event
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core import claim_check
from core.assessment_store import AssessmentRow
from core.claim_check import ClaimCheckRow
from core.entity_identifier_store import Identifier, record_identifier
from core.entity_store import Entity
from core.presence_store import record_presence
from core.runs import Run, create_all
from core.scope_pack import load_scope_pack

EXAMPLE = Path(__file__).resolve().parents[1] / "scopes" / "_example"
CRITERION = "iso17100"
# name, country of a site (None: not recorded), status of the assessment
ENTITIES = [
    ("ALPHA LINGUA, Ltd. (Fictional)", "XA", "standard"),  # 1: active entry
    ("Beta Words (fictional)", "XB", "weak"),  # 2: withdrawn entry
    ("Delta Phrase", "XA", "weak"),  # 3: not in the register
    ("Alpha Lingua", None, "weak"),  # 4: shorter name, placed by its high identifier only
    ("Epsilon", "XA", "silent"),  # 5: no claim
    ("Zeta", "XA", "na"),  # 6: no claim
]
SUMMARY = (
    "assessments 6 confirmed 1 not_found 2 contradicted 1 not_checkable 0 receipts 2 stored {}\n"
)


def add_identifier(engine_or_session, entity_id: int, confidence: str = "high", **change) -> None:
    values = {
        "entity_id": entity_id, "country": "XA", "scheme": "business_id", "value": "0000000-0",
        "confidence": confidence, "method": "register_lookup",
        "source": "https://register.example/x", "checked_utc": datetime(2026, 6, 1),
    }  # fmt: skip
    record_identifier(engine_or_session, Identifier(**(values | change)))


def add_assessment(session: Session, entity_id: int, status: str, **change) -> None:
    values = {
        "entity_id": entity_id, "criterion_id": CRITERION, "status": status, "rationale": "r",
        "rubric_version": "0.0.1", "extractor_model": "e", "verifier_model": "v",
        "route_kind": "accept", "run_id": 1,
    }  # fmt: skip
    session.add(AssessmentRow(**(values | change)))


@pytest.fixture
def engine(tmp_path, monkeypatch) -> Engine:
    for key in list(os.environ):
        if key.startswith("DM_"):
            monkeypatch.delenv(key)
    monkeypatch.chdir(tmp_path)
    url = f"sqlite:///{tmp_path}/dm.sqlite"
    monkeypatch.setenv("DM_DATABASE_URL", url)
    engine = create_engine(url)
    create_all(engine)
    with Session(engine) as session, session.begin():
        session.add(Run(id=1, stage="assess", status="finished", started_at=datetime.now(UTC)))
        for eid, (name, country, status) in enumerate(ENTITIES, start=1):
            session.add(Entity(id=eid, scope_id="example", name=name,
                               primary_domain=f"e{eid}.example", status="in_scope"))  # fmt: skip
            session.flush()
            if country:
                record_presence(session, eid, country, "site")
            add_assessment(session, eid, status)
            add_identifier(session, eid)  # high: "checked, not listed" may stand
        # Not read: another rubric version, a criterion without ``verify_with``, another scope.
        add_assessment(session, 1, "weak", rubric_version="0.0.0")
        add_assessment(session, 1, "weak", criterion_id="public_terms")
        session.add(Entity(id=90, scope_id="other", name="O", primary_domain="o.example",
                           status="in_scope"))  # fmt: skip
        add_assessment(session, 90, "weak")
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture
def pack(tmp_path) -> Path:
    return Path(shutil.copytree(EXAMPLE, tmp_path / "pack"))


def change_source(pack: Path, **change) -> None:
    path = pack / "sources.yaml"
    data = yaml.safe_load(path.read_text())
    entry = next(s for s in data["sources"] if s["id"] == "certification_register")
    entry.update(change)
    path.write_text(yaml.safe_dump(data))


def verify(scope: Path = EXAMPLE, on: str = "2026-06-15"):
    args = ["verify-claims", "--scope", str(scope), "--check-date", on]
    return CliRunner().invoke(cli.app, args)


def rows(engine: Engine) -> list[ClaimCheckRow]:
    with Session(engine) as session:
        return list(session.scalars(sa.select(ClaimCheckRow).order_by(ClaimCheckRow.id)))


def runs(engine: Engine) -> list[str]:
    with Session(engine) as session:
        return list(session.scalars(sa.select(Run.status).where(Run.stage == "verify-claims")))


def test_example_pack_end_to_end(engine):
    with engine.connect() as conn:
        before = conn.execute(sa.select(AssessmentRow.__table__)).all()
    result = verify()
    assert result.exit_code == 0, result.output
    assert result.output == SUMMARY.format(6)
    stored = rows(engine)
    assert [
        (r.assessment_id, r.source_id, r.outcome, r.details_json["reason"]) for r in stored
    ] == [
        (1, "certification_register", "confirmed", "active_entry"),
        (2, "certification_register", "contradicted", "no_active_entry"),
        (3, "certification_register", "not_found", "not_in_complete_register"),
        (4, "certification_register", "not_found", "not_in_complete_register"),
        (5, "certification_register", "not_found", "not_in_complete_register"),
        (6, "certification_register", "not_found", "not_in_complete_register"),
    ]
    # SO-07 rule G: derived status per claimed cell; silent cells are receipts only.
    assert [
        (r.details_json["claim"], r.details_json["original_status"],
         r.details_json.get("adjusted_status"), r.details_json.get("adjust_reason"))
        for r in stored
    ] == [
        (True, "standard", "standard", "confirmed"),  # no own-page evidence: not lifted
        (True, "weak", "red_flag", "entry_withdrawn_or_suspended"),
        (True, "weak", "weak", "not_found"),  # already one above red_flag: kept
        (True, "weak", "weak", "not_found"),
        (False, "silent", None, None),  # "checked, not listed"
        (False, "na", None, None),
    ]  # fmt: skip
    assert len(stored[0].details_json["register_sha256"]) == 64
    assert stored[0].details_json["check_date"] == "2026-06-15"
    assert stored[0].checked_at.tzinfo is not None
    # SO-10 round 554: where the country came from.
    assert [r.details_json["located_from"] for r in stored][2:4] == [
        ["presence", "identifier"],
        ["identifier"],
    ]
    assert runs(engine) == ["finished"]
    with engine.connect() as conn:  # statuses do not change in this part
        assert conn.execute(sa.select(AssessmentRow.__table__)).all() == before


def test_rerun_adds_no_row_and_a_new_date_does(engine):
    verify()
    assert verify().output == SUMMARY.format(0)
    assert verify(on="2026-06-16").output == SUMMARY.format(6)
    assert verify().output == SUMMARY.format(0)
    assert len(rows(engine)) == 12


def test_changed_register_adds_rows(engine, pack):
    assert verify(pack).output == SUMMARY.format(6)
    path = pack / "registers" / "certification_register.csv"
    with path.open("a") as fh:
        fh.write("Reg,N-1,Delta Phrase,XA,active,,,,https://certs.example/n-1\n")
    result = verify(pack)
    assert "confirmed 2 not_found 1" in result.output and result.output.endswith("stored 6\n")
    assert [r.outcome for r in rows(engine) if r.assessment_id == 3] == ["not_found", "confirmed"]


def test_a_country_recorded_later_is_checked_again(engine):
    verify()
    record_presence(engine, 4, "XA", "hq")
    assert verify().output.endswith("stored 1\n")
    assert rows(engine)[-1].outcome == "not_found"


def test_only_the_latest_assessment_is_checked(engine):
    with Session(engine) as session, session.begin():
        add_assessment(session, 1, "silent", created_at=datetime(2099, 1, 1, tzinfo=UTC))
    assert "confirmed 0" in verify().output
    assert 1 not in [r.assessment_id for r in rows(engine)]


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"licence": None}, "terms_missing"),
        ({"access": None}, "terms_missing"),
        ({"adapter": "web_page"}, "adapter_unsupported"),
        ({"role": "register"}, "source_role"),
        ({"id": "renamed"}, "no_source"),
    ],
)
def test_a_refused_source_is_never_opened(engine, pack, monkeypatch, change, reason):
    change_source(pack, **change)
    monkeypatch.setattr(cli, "CsvAccreditationRegister", lambda *a, **k: pytest.fail("opened"))
    result = verify(pack)
    assert result.exit_code == 0, result.output
    assert "not_checkable 4 receipts 2 stored 6" in result.output
    assert {(r.outcome, r.details_json["reason"]) for r in rows(engine)} == {
        ("not_checkable", reason)
    }


@pytest.mark.parametrize("path", ["../outside.csv", "/etc/outside.csv", "registers/none.csv"])
def test_bad_register_path_exits_2_before_any_run(engine, pack, path):
    change_source(pack, params={"path": path, "complete": True})
    result = verify(pack)
    assert result.exit_code == 2
    assert result.output.startswith("error: ") and len(result.output.splitlines()) == 1
    assert rows(engine) == [] and runs(engine) == []


def test_malformed_register_exits_2_naming_the_row(engine, pack):
    with (pack / "registers" / "certification_register.csv").open("a") as fh:
        fh.write("Reg,N-1,Delta Phrase,XA,lapsed,,,,https://certs.example/n-1\n")
    result = verify(pack)
    assert result.exit_code == 2
    assert "row 5" in result.output and "status" in result.output
    assert rows(engine) == [] and runs(engine) == []


def test_bad_date_and_missing_scope_exit_2(engine, tmp_path):
    assert verify(on="15.6.2026").exit_code == 2
    assert verify(tmp_path / "none").exit_code == 2


def test_null_statuses_come_from_the_scale(engine, pack):
    path = pack / "rubric.yaml"
    data = yaml.safe_load(path.read_text())
    next(s for s in data["status_scale"] if s["id"] == "weak")["value"] = None
    path.write_text(yaml.safe_dump(data))
    assert (
        "confirmed 1 not_found 0 contradicted 0 not_checkable 0 receipts 5" in verify(pack).output
    )


def test_pack_without_verify_with_checks_nothing(engine, pack):
    path = pack / "rubric.yaml"
    data = yaml.safe_load(path.read_text())
    del data["topics"][0]["criteria"][0]["verify_with"]
    path.write_text(yaml.safe_dump(data))
    result = verify(pack)
    assert result.exit_code == 0 and result.output.startswith("assessments 0 ")


def test_batches_are_bounded_and_each_is_one_transaction(engine, monkeypatch):
    monkeypatch.setattr(claim_check, "BATCH", 2)
    real, sizes = claim_check.record_checks, []

    def record(session, registry, found):
        sizes.append(len(found))
        if len(sizes) == 2:
            raise OperationalError("x", {}, Exception("secret-url"))
        return real(session, registry, found)

    monkeypatch.setattr(claim_check, "record_checks", record)
    result = verify()
    assert result.exit_code == 2
    assert result.output == "error: database unavailable (OperationalError)\n"
    assert sizes == [2, 2]
    assert [r.assessment_id for r in rows(engine)] == [1, 2]  # the first batch is kept
    assert runs(engine) == ["failed"]


def test_unknown_outcome_is_refused_by_the_database(engine):
    with pytest.raises(IntegrityError), Session(engine) as session, session.begin():
        session.add(ClaimCheckRow(assessment_id=1, source_id="r", outcome="maybe", details_json={}))


def test_queries_do_not_grow_with_the_assessments(engine):
    def count() -> int:
        seen: list[str] = []
        hook = lambda *a: seen.append(a[2])  # noqa: E731
        event.listen(engine, "before_cursor_execute", hook)
        try:
            claim_check.verify_claims(
                engine,
                load_scope_pack(EXAMPLE),
                {"certification_register": claim_check.RegisterCheck(refused="no_source")},
                datetime(2026, 6, 15).date(),
            )
        finally:
            event.remove(engine, "before_cursor_execute", hook)
        return len(seen)

    count()  # stores the rows
    small = count()
    with Session(engine) as session, session.begin():
        for eid in range(100, 300):
            session.add(Entity(id=eid, scope_id="example", name=f"N{eid}",
                               primary_domain=f"n{eid}.example", status="in_scope"))  # fmt: skip
            add_assessment(session, eid, "weak")
    count()
    assert count() == small


def test_scope_filter_reach_the_check(engine, pack):
    terms = {"iso17100": "no such scope"}
    change_source(pack, params={"path": "registers/certification_register.csv",
                                "complete": True, "scope_filter": terms})  # fmt: skip
    assert verify(pack).exit_code == 0
    first = rows(engine)[0]
    assert (first.outcome, first.details_json["other_scope_ids"]) == ("not_found", ["EX-0001"])


def test_bad_scope_filter_exit_2_before_any_run(engine, pack):
    change_source(pack, params={"path": "registers/certification_register.csv",
                                "scope_filter": {"iso17100": ""}})  # fmt: skip
    result = verify(pack)
    assert result.exit_code == 2 and "scope_filter" in result.output
    assert rows(engine) == [] and runs(engine) == []


# --- SO-10: the entity_identifier store -----------------------------------------


def outcome_of(engine: Engine, assessment_id: int) -> ClaimCheckRow:
    return [r for r in rows(engine) if r.assessment_id == assessment_id][-1]


def test_identifier_legal_name_matches_the_register(engine):
    # Entity 3's own name is not listed; its identifier's legal name is.
    add_identifier(engine, 3, "medium", legal_name="Alpha Lingua Ltd (fictional)")
    assert verify().exit_code == 0
    assert outcome_of(engine, 3).outcome == "confirmed"


def test_ambiguous_identifier_legal_name_is_not_matched(engine):
    add_identifier(engine, 3, "ambiguous", legal_name="Alpha Lingua Ltd (fictional)")
    assert verify().exit_code == 0
    row = outcome_of(engine, 3)
    assert (row.outcome, row.details_json["reason"]) == ("not_checkable", "identifier_unconfirmed")
    assert row.details_json["identifier_confidence"] == "ambiguous"


def test_not_found_with_a_high_identifier_stays_not_found(engine):
    assert verify().exit_code == 0
    assert outcome_of(engine, 3).outcome == "not_found"


@pytest.mark.parametrize("confidence", ["low", "name_matched_unconfirmed", "ambiguous", None])
def test_not_found_without_a_checkable_identifier_is_not_checkable(engine, confidence):
    with Session(engine) as session, session.begin():
        session.execute(sa.text("DELETE FROM entity_identifier WHERE entity_id = 3"))
    if confidence:
        add_identifier(engine, 3, confidence, value="" if confidence != "low" else "1-1")
    assert verify().exit_code == 0
    row = outcome_of(engine, 3)
    assert (row.outcome, row.details_json["reason"]) == ("not_checkable", "identifier_unconfirmed")
    assert row.details_json["identifier_confidence"] == (confidence or "none")
    assert row.details_json["adjust_reason"] == "not_checkable"  # rule G sees the gated outcome


def test_identifiers_are_read_once_per_page(engine, monkeypatch):
    monkeypatch.setattr(claim_check, "BATCH", 2)
    real, calls = claim_check.identifiers_many, []

    def spy(engine, entity_ids):
        calls.append(sorted(entity_ids))
        return real(engine, entity_ids)

    monkeypatch.setattr(claim_check, "identifiers_many", spy)
    assert verify().exit_code == 0
    assert calls == [[1, 2], [3, 4], [5, 6]]
