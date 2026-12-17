"""SO-02: name matching, the outcome rule and the pack's source entry; pure functions."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
import sqlalchemy as sa

from adapters.registers import AccreditationRecord, InMemoryAccreditationRegister
from core.claim_check import (
    ClaimCheckRow,
    RegisterCheck,
    check_claim,
    check_entity,
    exact_entries,
    find_source,
    gate_not_found,
    latest_checks,
    normalise_name,
    record_checks,
    register_params,
    scope_filter,
    verify_claims,
)
from core.runs import create_all
from core.scope_pack import ScopePackError, Source, load_scope_pack

EXAMPLE = Path(__file__).resolve().parents[1] / "scopes" / "_example"
TODAY = date(2026, 6, 15)
SITE = [("XA", "site")]


def rec(rid="1", name="Arven Ltd", status="active", country="XA", start=None, end=None):
    return AccreditationRecord(
        "Reg", rid, name, country, status, "", start, end, f"https://r.example/{rid}"
    )


def run(*records, name="Arven Ltd", presences=(), complete=("XA",), on=TODAY):
    check = RegisterCheck(
        register=InMemoryAccreditationRegister(records),
        sha256="ab",
        complete_for=frozenset(complete),
    )
    outcome, details = check_claim(check, name, presences, on)
    return outcome, details["reason"], [m["register_id"] for m in details["matches"]]


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("Ärven Wörks", "ARVEN WORKS"),
        ("Arven-Works,  Ltd.", "arven works ltd"),
        ("A.B.C. d'Arven", "ABC d’Arven"),
        ("Straße", "STRASSE"),
        ("Arven­​Works®", "ArvenWorks"),
        ("Arvén", "Arvén"),
        ("Ａrven", "Arven"),
    ],
)
def test_names_that_are_equal(left, right):
    assert normalise_name(left) == normalise_name(right) != ""


@pytest.mark.parametrize(
    ("left", "right"),
    [("Arven", "Arven Ltd"), ("A+ Arven", "A Arven"), ("Arven 1", "Arven 2"), ("か", "が")],
)
def test_names_that_differ(left, right):
    assert normalise_name(left) != normalise_name(right)


def test_exact_match_beyond_the_default_limit():
    longer = [rec(str(i), f"Arven Ltd Branch {i}") for i in range(1200)]
    register = InMemoryAccreditationRegister([*longer, rec("exact")])
    assert [e.register_id for e in exact_entries(register, "Arven Ltd")] == ["exact"]


def test_confirmed():
    assert run(rec()) == ("confirmed", "active_entry", ["1"])
    assert run(rec(country=None), presences=SITE)[0] == "confirmed"
    assert run(rec(start=TODAY, end=TODAY))[0] == "confirmed"


def test_one_active_and_one_withdrawn_entry_confirm():
    got = run(rec("1", status="withdrawn"), rec("2"))
    assert got == ("confirmed", "active_entry", ["1", "2"])


@pytest.mark.parametrize(
    "record",
    [rec(status="withdrawn"), rec(status="suspended"), rec(end=date(2026, 6, 14))],
)
def test_contradicted(record):
    assert run(record) == ("contradicted", "no_active_entry", ["1"])


def test_check_date_decides_expiry():
    record = rec(end=date(2026, 6, 14))
    assert run(record, on=date(2026, 6, 14))[0] == "confirmed"


def test_an_entry_that_is_not_valid_yet_is_not_checkable():
    future = rec(start=date(2026, 6, 16))
    assert run(future)[:2] == ("not_checkable", "entry_not_valid_yet")
    assert run(future, rec("2", status="withdrawn"))[:2] == ("not_checkable", "entry_not_valid_yet")


def test_not_found_needs_a_known_country_the_register_is_complete_for():
    other = rec(name="Arven Ltd Holding")  # a short name does not match a longer one
    assert run(other, presences=SITE) == ("not_found", "not_in_complete_register", [])
    assert run(other, presences=[("XA", "hq")])[0] == "not_found"
    assert run(other, presences=SITE, complete=("*",))[0] == "not_found"


def test_no_match_reasons():
    other = rec(name="Other")
    assert run(other, presences=SITE, complete=())[:2] == ("not_checkable", "register_not_complete")
    assert run(other)[:2] == ("not_checkable", "country_unknown")
    assert run(other, presences=[("XA", "sales")])[:2] == ("not_checkable", "country_unknown")
    assert run(other, presences=[("XB", "site")])[:2] == ("not_checkable", "country_not_covered")
    assert run(other, name="--", presences=SITE)[:2] == ("not_checkable", "name_unusable")


def test_a_match_in_a_known_different_country_is_not_a_match():
    foreign = rec(country="XB")
    assert run(foreign, presences=SITE) == ("not_found", "not_in_complete_register", [])
    assert run(foreign, presences=SITE, complete=("XB",))[:2] == (
        "not_checkable",
        "country_not_covered",
    )
    # Not known to be different: no location known, or the entity also works there.
    assert run(foreign)[0] == "confirmed"
    assert run(foreign, presences=[("XC", "sales")])[0] == "confirmed"
    assert run(foreign, presences=[*SITE, ("XB", "sales")])[0] == "confirmed"


def test_details_hold_the_evidence():
    check = RegisterCheck(
        register=InMemoryAccreditationRegister([rec(end=date(2027, 1, 1)), rec("2", country="XB")]),
        sha256="ab",
    )
    _, details = check_claim(check, "Arven Ltd", SITE, TODAY)
    assert details == {
        "reason": "active_entry",
        "check_date": "2026-06-15",
        "register_sha256": "ab",
        "matches": [
            {
                "register": "Reg",
                "register_id": "1",
                "status": "active",
                "country": "XA",
                "valid_from": None,
                "valid_until": "2027-01-01",
                "source_url": "https://r.example/1",
                "scope": None,  # empty scope text
            }
        ],
        "other_country_ids": ["2"],
        "located_from": ["presence"],
    }


def test_refused_source_is_not_checkable():
    outcome, details = check_claim(RegisterCheck(refused="no_source"), "Arven", SITE, TODAY)
    assert (outcome, details["reason"], details["register_sha256"]) == (
        "not_checkable", "no_source", None,
    )  # fmt: skip


def source(**change):
    data = {
        "id": "reg", "role": "verification", "adapter": "a", "countries": ["xa"],
        "access": "public", "licence": "open", "params": {"path": "r.csv", "complete": True},
    }  # fmt: skip
    return Source.model_validate(data | change)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({}, None),
        ({"id": "other"}, "no_source"),
        ({"role": "register"}, "source_role"),
        ({"adapter": "b"}, "adapter_unsupported"),
        ({"access": None}, "terms_missing"),
        ({"licence": None}, "terms_missing"),
        ({"licence": "  "}, "terms_missing"),
    ],
)
def test_find_source(change, reason):
    found = find_source([source(**change)], "reg", adapter="a")
    assert found == reason if reason else isinstance(found, Source)


def test_register_params(tmp_path):
    root = tmp_path.resolve()
    assert register_params(tmp_path, source()) == (root / "r.csv", frozenset({"XA"}))
    no = source(params={"path": "sub/r.csv"})
    assert register_params(tmp_path, no) == (root / "sub" / "r.csv", frozenset())


@pytest.mark.parametrize(
    "params",
    [
        {}, {"path": ""}, {"path": 3}, {"path": "/etc/x.csv"}, {"path": "../x.csv"},
        {"path": "a/../r.csv"}, {"path": "link.csv"}, {"path": "r.csv", "complete": "yes"},
    ],
)  # fmt: skip
def test_bad_params_are_refused(tmp_path, params):
    pack = tmp_path / "pack"
    pack.mkdir()
    (tmp_path / "outside.csv").write_text("x")
    (pack / "link.csv").symlink_to(tmp_path / "outside.csv")
    with pytest.raises(ScopePackError, match=r"sources\.yaml: sources\.reg\.params"):
        register_params(pack, source(params=params))


def test_example_criterion_hash_input_is_unchanged():
    """Pinned at base 2b68153: the canonical JSON joins the paid unit hashes."""
    criterion = load_scope_pack(EXAMPLE).rubric.topics[0].criteria[0]
    assert criterion.canonical_json() == (
        '{"applies_to":["agency"],"core":false,"evidence_min":1,"id":"iso17100",'
        '"question":"Is the provider certified to ISO 17100 by an accredited certification body?",'
        '"requires":["certified_translation"],'
        '"retrieval_hints":["ISO 17100","certified","certificate"],'
        '"statuses":{"red_flag":"Claims certification that cannot be found, or it is withdrawn.",'
        '"standard":"Certified; certificate referenced but register entry not public.",'
        '"strong":"Certified; certificate found in the certification body\'s public register.",'
        '"weak":"Claims certification without a certificate reference."},'
        '"verify_with":"certification_register"}'
    )


def test_older_database_gains_the_table(tmp_path):
    engine = sa.create_engine(f"sqlite:///{tmp_path}/old.sqlite")
    try:
        create_all(engine)
        ClaimCheckRow.__table__.drop(engine)
        assert "claim_check" not in sa.inspect(engine).get_table_names()
        create_all(engine)
        names = {c["name"] for c in sa.inspect(engine).get_columns("claim_check")}
        assert names == {
            "id", "assessment_id", "registry", "outcome", "details_json", "checked_at",
        }  # fmt: skip
    finally:
        engine.dispose()


# --- SO-07 rule G ---------------------------------------------------------------


def _adjust(status, outcome, statuses=(), *, own_page=False, step=1):
    from core.claim_check import adjust_status

    pack = load_scope_pack(EXAMPLE)
    pack = pack.model_copy(
        update={"rubric": pack.rubric.model_copy(update={"register_step": step})}
    )
    details = {"matches": [{"status": s} for s in statuses]}
    return adjust_status(pack, status, outcome, details, own_page=own_page)


@pytest.mark.parametrize("status", ["weak", "standard", "strong"])
def test_confirmed_own_page_claim_becomes_strong(status):
    assert _adjust(status, "confirmed", ["active"], own_page=True) == (
        "strong", "confirmed_own_page"
    )  # fmt: skip


def test_strong_needs_confirmed_and_own_page():
    assert _adjust("strong", "confirmed", ["active"]) == ("standard", "capped_no_own_page")
    assert _adjust("standard", "confirmed", ["active"]) == ("standard", "confirmed")
    assert _adjust("strong", "not_checkable") == ("standard", "capped_not_confirmed")
    assert _adjust("weak", "not_checkable") == ("weak", "not_checkable")
    assert _adjust("red_flag", "confirmed", ["active"], own_page=True)[0] == "red_flag"


@pytest.mark.parametrize("outcome", ["contradicted", "not_found"])
@pytest.mark.parametrize("step", [1, 2, 5])
def test_contradicted_and_not_found_lower_but_never_to_red_flag(outcome, step):
    statuses = ["expired"] if outcome == "contradicted" else []
    want = {1: "standard", 2: "weak", 5: "weak"}[step]
    assert _adjust("strong", outcome, statuses, step=step) == (want, outcome)
    assert _adjust("weak", outcome, statuses, step=step) == ("weak", outcome)


@pytest.mark.parametrize("entry", ["withdrawn", "suspended"])
def test_withdrawn_or_suspended_entry_is_a_red_flag(entry):
    assert _adjust("strong", "contradicted", [entry]) == (
        "red_flag", "entry_withdrawn_or_suspended"
    )  # fmt: skip


def test_silent_status_is_not_adjusted():
    assert _adjust("silent", "not_found") == ("silent", "not_on_scale")


def test_own_page_needs_grounded_own_site_evidence():
    from core.assessment_store import CurrentEvidence
    from core.claim_check import _own_page

    def ev(tier, grounded=True):
        return CurrentEvidence(chunk_id=1, quote="q", grounded=grounded, source_tier=tier)

    assert _own_page([ev("marketing_page")]) and _own_page([ev("formal_document")])
    assert not _own_page([ev("third_party"), ev(None), ev("marketing_page", grounded=False)])


# --- params.scope_filter: an entry counts for a criterion only if its scope names the term ----


def scoped(rid, scope):
    return AccreditationRecord("Reg", rid, "Arven Ltd", "XA", "active", scope, None, None, "u")


def run_scoped(criterion_id, *records, complete=("XA",)):
    check = RegisterCheck(
        register=InMemoryAccreditationRegister(records),
        sha256="ab",
        complete_for=frozenset(complete),
        scope_filter={"lab": "17025"},
    )
    outcome, details = check_claim(check, "Arven Ltd", SITE, TODAY, criterion_id=criterion_id)
    return outcome, details["reason"], [m["register_id"] for m in details["matches"]], details


def test_scope_term_keeps_only_entries_whose_scope_names_it():
    outcome, reason, ids, details = run_scoped(
        "lab", scoped("1", "ISO/IEC 17020 inspection"), scoped("2", "iso/iec 17025 testing")
    )
    assert (outcome, reason, ids, details["other_scope_ids"]) == (
        "confirmed", "active_entry", ["2"], ["1"],
    )  # fmt: skip


def test_entry_of_another_scope_is_no_match():
    assert run_scoped("lab", scoped("1", "ISO/IEC 17020 inspection"))[:3] == (
        "not_found", "not_in_complete_register", [],
    )  # fmt: skip
    assert run_scoped("lab", scoped("1", "17020"), complete=())[:2] == (
        "not_checkable", "register_not_complete",
    )  # fmt: skip


def test_criterion_without_a_term_matches_any_scope():
    outcome, _, ids, details = run_scoped("other", scoped("1", "17020"))
    assert (outcome, ids, "other_scope_ids" in details) == ("confirmed", ["1"], False)


def test_scope_filter_params():
    assert scope_filter(source()) == {}
    terms = {"lab": "17025", "insp": "17020"}
    assert scope_filter(source(params={"path": "r.csv", "scope_filter": terms})) == terms


@pytest.mark.parametrize("terms", ["17025", {"lab": ""}, {"lab": 3}, ["lab"]])
def test_bad_scope_filter_are_refused(terms):
    with pytest.raises(ScopePackError, match=r"sources\.reg\.params\.scope_filter"):
        scope_filter(source(params={"path": "r.csv", "scope_filter": terms}))


# --- SO-10 round 554: a checkable identifier places the entity ---------------------


def held(country="FI", confidence="high", legal_name=None):
    return SimpleNamespace(country=country, confidence=confidence, legal_name=legal_name)


def run_entity(*identifiers, presences=(), complete=("FI",)):
    check = RegisterCheck(
        register=InMemoryAccreditationRegister([rec(name="Someone Else Oy", country="FI")]),
        sha256="ab",
        complete_for=frozenset(complete),
    )
    outcome, details = check_entity(check, "Arven Oy", presences, identifiers, TODAY)
    return outcome, details["reason"], details["located_from"]


def test_high_identifier_places_the_entity_in_a_complete_register_country():
    assert run_entity(held()) == ("not_found", "not_in_complete_register", ["identifier"])
    assert run_entity(held(confidence="medium"))[:2] == ("not_found", "not_in_complete_register")


@pytest.mark.parametrize("confidence", ["low", "name_matched_unconfirmed", "ambiguous"])
def test_unconfirmed_identifier_places_nothing(confidence):
    assert run_entity(held(confidence=confidence)) == ("not_checkable", "country_unknown", [])


def test_identifier_country_the_register_is_not_complete_for():
    assert run_entity(held(country="SE"))[:2] == ("not_checkable", "country_not_covered")


def test_presence_path_is_unchanged():
    got = run_entity(held(confidence="low"), presences=[("FI", "hq")])
    assert got == ("not_checkable", "identifier_unconfirmed", ["presence"])
    got = run_entity(held(), presences=[("FI", "site")])
    assert got == ("not_found", "not_in_complete_register", ["presence", "identifier"])


# --- CORE-775B: upfront input validation ----------------------------------------


class _BrokenRegister:
    def entries_for(self, organisation: str, *, limit: int):
        raise AssertionError("register must not be queried")


class _BrokenSession:
    def execute(self, *args, **kwargs):
        raise AssertionError("session.execute must not be called")

    def add_all(self, *args, **kwargs):
        raise AssertionError("session.add_all must not be called")


class _BrokenConn:
    def execute(self, *args, **kwargs):
        raise AssertionError("conn.execute must not be called")


class _BrokenEngine:
    def connect(self, *args, **kwargs):
        raise AssertionError("engine.connect must not be called")

    def begin(self, *args, **kwargs):
        raise AssertionError("engine.begin must not be called")


@pytest.mark.parametrize("bad", [None, 123, b"Arven", ["Arven"]])
def test_normalise_name_rejects_non_str(bad):
    with pytest.raises(ValueError, match="name"):
        normalise_name(bad)


@pytest.mark.parametrize("bad", [None, 42, b"Arven"])
def test_exact_entries_rejects_non_str_without_querying_register(bad):
    with pytest.raises(ValueError, match="name"):
        exact_entries(_BrokenRegister(), bad)


@pytest.mark.parametrize("blank", ["", "   ", "--...", "®"])
def test_exact_entries_empty_normalised_name_skips_register(blank):
    assert exact_entries(_BrokenRegister(), blank) == []


@pytest.mark.parametrize("bad_check", [None, {}, "reg"])
def test_check_claim_rejects_invalid_check(bad_check):
    with pytest.raises(ValueError, match="check"):
        check_claim(bad_check, "Arven Ltd", SITE, TODAY)


@pytest.mark.parametrize("bad_name", [None, 123, b"Arven"])
def test_check_claim_rejects_non_str_name_upfront(bad_name):
    check = RegisterCheck(register=_BrokenRegister(), sha256="ab")
    with pytest.raises(ValueError, match="name"):
        check_claim(check, bad_name, SITE, TODAY)


@pytest.mark.parametrize("bad_date", [datetime(2026, 6, 15, 12, 0), "2026-06-15", None, 123])
def test_check_claim_rejects_invalid_check_date_upfront(bad_date):
    check = RegisterCheck(register=_BrokenRegister(), sha256="ab")
    with pytest.raises(ValueError, match="check_date"):
        check_claim(check, "Arven Ltd", SITE, bad_date)


@pytest.mark.parametrize("bad_cid", [123, b"iso", []])
def test_check_claim_rejects_invalid_criterion_id_upfront(bad_cid):
    check = RegisterCheck(register=_BrokenRegister(), sha256="ab")
    with pytest.raises(ValueError, match="criterion_id"):
        check_claim(check, "Arven Ltd", SITE, TODAY, criterion_id=bad_cid)


@pytest.mark.parametrize(
    "bad_iter",
    ["Arven", b"Arven", bytearray(b"a"), {"a": "b"}, 123, [None], ["ok", 42]],
)
def test_check_claim_rejects_invalid_other_names_upfront(bad_iter):
    check = RegisterCheck(register=_BrokenRegister(), sha256="ab")
    with pytest.raises(ValueError, match="other_names"):
        check_claim(check, "Arven Ltd", SITE, TODAY, other_names=bad_iter)


@pytest.mark.parametrize(
    "bad_iter",
    ["FI", b"FI", bytearray(b"FI"), {"FI": 1}, 123, [None], ["FI", 9]],
)
def test_check_claim_rejects_invalid_identifier_countries_upfront(bad_iter):
    check = RegisterCheck(register=_BrokenRegister(), sha256="ab")
    with pytest.raises(ValueError, match="identifier_countries"):
        check_claim(check, "Arven Ltd", SITE, TODAY, identifier_countries=bad_iter)


def test_check_claim_validates_even_when_register_is_none():
    with pytest.raises(ValueError, match="check_date"):
        check_claim(RegisterCheck(refused="no_source"), "Arven Ltd", SITE, datetime(2026, 6, 15))


def test_check_claim_accepts_generator_iterables():
    check = RegisterCheck(
        register=InMemoryAccreditationRegister([rec(name="Arven Alias", country="FI")]),
        sha256="ab",
        complete_for=frozenset({"FI"}),
    )
    outcome, details = check_claim(
        check,
        "Arven Ltd",
        (),
        TODAY,
        other_names=(n for n in ["Arven Alias"]),
        identifier_countries=(c for c in ["fi"]),
    )
    assert outcome == "confirmed"
    assert details["located_from"] == ["identifier"]


@pytest.mark.parametrize("bad_outcome", ["unknown", "", None, 123])
def test_gate_not_found_rejects_invalid_outcome(bad_outcome):
    with pytest.raises(ValueError, match="outcome"):
        gate_not_found(bad_outcome, {}, [])


@pytest.mark.parametrize("bad_details", [None, [], "details", 123])
def test_gate_not_found_rejects_invalid_details(bad_details):
    with pytest.raises(ValueError, match="details"):
        gate_not_found("confirmed", bad_details, [])


@pytest.mark.parametrize(
    "bad_conf",
    ["high", b"high", bytearray(b"high"), {"high": 1}, 123, [None], ["high", 1]],
)
def test_gate_not_found_rejects_invalid_confidences(bad_conf):
    with pytest.raises(ValueError, match="confidences"):
        gate_not_found("confirmed", {}, bad_conf)


@pytest.mark.parametrize("bad_registry", ["", "   ", "reg\nname", "reg\rname", None, 123])
def test_record_checks_rejects_invalid_registry_even_when_found_empty(bad_registry):
    with pytest.raises(ValueError, match="registry"):
        record_checks(_BrokenSession(), bad_registry, {})


@pytest.mark.parametrize("bad_found", [None, [], "found", 123])
def test_record_checks_rejects_non_mapping_found_upfront(bad_found):
    with pytest.raises(ValueError, match="found"):
        record_checks(_BrokenSession(), "reg", bad_found)


def _valid_details():
    return {"check_date": "2026-06-15", "register_sha256": "ab"}


@pytest.mark.parametrize("bad_aid", [0, -1, True, False, "1", 1.5, None])
def test_record_checks_rejects_invalid_assessment_id_upfront(bad_aid):
    with pytest.raises(ValueError, match="assessment_id"):
        record_checks(_BrokenSession(), "reg", {bad_aid: ("confirmed", _valid_details())})


@pytest.mark.parametrize(
    "bad_entry",
    [
        ["confirmed", {"check_date": "2026-06-15", "register_sha256": "ab"}],
        ("confirmed",),
        ("confirmed", {"check_date": "2026-06-15", "register_sha256": "ab"}, "extra"),
        None,
    ],
)
def test_record_checks_rejects_invalid_entry_tuple_upfront(bad_entry):
    with pytest.raises(ValueError, match="2-tuple"):
        record_checks(_BrokenSession(), "reg", {1: bad_entry})


@pytest.mark.parametrize("bad_outcome", ["bogus", None, 123])
def test_record_checks_rejects_invalid_outcome_upfront(bad_outcome):
    with pytest.raises(ValueError, match="outcome"):
        record_checks(_BrokenSession(), "reg", {1: (bad_outcome, _valid_details())})


@pytest.mark.parametrize("bad_details", [None, [], "x"])
def test_record_checks_rejects_non_dict_details_upfront(bad_details):
    with pytest.raises(ValueError, match="dict"):
        record_checks(_BrokenSession(), "reg", {1: ("confirmed", bad_details)})


@pytest.mark.parametrize(
    "bad_details",
    [
        {"register_sha256": "ab"},
        {"check_date": TODAY, "register_sha256": "ab"},
        {"check_date": None, "register_sha256": "ab"},
    ],
)
def test_record_checks_rejects_missing_or_non_str_check_date_upfront(bad_details):
    with pytest.raises(ValueError, match="check_date"):
        record_checks(_BrokenSession(), "reg", {1: ("confirmed", bad_details)})


def test_record_checks_rejects_missing_register_sha256_upfront():
    with pytest.raises(ValueError, match="register_sha256"):
        record_checks(_BrokenSession(), "reg", {1: ("confirmed", {"check_date": "2026-06-15"})})


def test_record_checks_empty_found_with_valid_registry_skips_session():
    assert record_checks(_BrokenSession(), "reg", {}) == 0


@pytest.mark.parametrize("bad_ids", ["123", b"123", bytearray(b"1"), {1: "a"}, 123, None])
def test_latest_checks_rejects_non_sequence_upfront(bad_ids):
    with pytest.raises(ValueError, match="assessment_ids"):
        latest_checks(_BrokenConn(), bad_ids)


@pytest.mark.parametrize("bad_ids", [[0], [-1], [True], [False], ["1"], [1, None], [1, 2.5]])
def test_latest_checks_rejects_invalid_id_elements_upfront(bad_ids):
    with pytest.raises(ValueError, match="assessment_id"):
        latest_checks(_BrokenConn(), bad_ids)


def test_latest_checks_empty_sequence_skips_conn():
    assert latest_checks(_BrokenConn(), []) == {}


@pytest.mark.parametrize("bad_pack", [None, {}, "pack"])
def test_verify_claims_rejects_invalid_pack_upfront(bad_pack):
    with pytest.raises(ValueError, match="pack"):
        verify_claims(_BrokenEngine(), bad_pack, {}, TODAY)


@pytest.mark.parametrize("bad_registers", [None, [], "registers"])
def test_verify_claims_rejects_invalid_registers_upfront(bad_registers):
    pack = load_scope_pack(EXAMPLE)
    with pytest.raises(ValueError, match="registers"):
        verify_claims(_BrokenEngine(), pack, bad_registers, TODAY)


@pytest.mark.parametrize("bad_date", [datetime(2026, 6, 15, 0, 0), "2026-06-15", None])
def test_verify_claims_rejects_invalid_check_date_upfront(bad_date):
    pack = load_scope_pack(EXAMPLE)
    regs = {"certification_register": RegisterCheck(refused="no_source")}
    with pytest.raises(ValueError, match="check_date"):
        verify_claims(_BrokenEngine(), pack, regs, bad_date)


def test_verify_claims_rejects_missing_verify_with_register_upfront():
    pack = load_scope_pack(EXAMPLE)
    with pytest.raises(ValueError, match="certification_register"):
        verify_claims(_BrokenEngine(), pack, {}, TODAY)


@pytest.mark.parametrize("bad_entry", [None, "not_a_check", {}])
def test_verify_claims_rejects_non_register_check_value_upfront(bad_entry):
    pack = load_scope_pack(EXAMPLE)
    with pytest.raises(ValueError, match="certification_register"):
        verify_claims(_BrokenEngine(), pack, {"certification_register": bad_entry}, TODAY)
