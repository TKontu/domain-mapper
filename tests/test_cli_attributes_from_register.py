"""SO-09: ``landscape attributes-from-register`` on the example pack; SQLite, offline."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
import sqlalchemy as sa
import yaml
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app import cli
from core.attribute_store import AttributeValueRow, record_attribute_value
from core.entity_store import Entity
from core.presence_store import record_presence
from core.runs import Run, create_all
from core.scope_pack import Attribute, load_scope_pack

EXAMPLE = Path(__file__).resolve().parents[1] / "scopes" / "_example"
SOURCE = "example_business_register"
# name, located country (None: not recorded)
ENTITIES = [
    ("ALPHA LINGUA, Ltd. (Fictional)", "XA"),  # 1: one entry, owner and ultimate owner
    ("Beta Words (fictional)", "XB"),  # 2: one entry, owner only
    ("Delta Phrase", "XA"),  # 3: not in the register
    ("Alpha Lingua Ltd (fictional)", None),  # 4: no country: never guessed
    ("Gamma Translators Collective (fictional)", "XC"),  # 5: two entries: ambiguous
    ("Alpha Lingua Ltd (fictional)", "XB"),  # 6: same name, other country: unmatched
]
COUNTS = "entities 6 matched 2 unmatched 3 ambiguous 1 values {} {} unchanged {} empty 1 by_identifier 0\n"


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
        for eid, (name, country) in enumerate(ENTITIES, start=1):
            session.add(Entity(id=eid, scope_id="example", name=name,
                               primary_domain=f"e{eid}.example", status="in_scope"))  # fmt: skip
            session.flush()
            if country:
                record_presence(session, eid, country, "site")
        session.add(Entity(id=90, scope_id="other", name="Beta Words (fictional)",
                           primary_domain="o.example", status="in_scope"))  # fmt: skip
        session.flush()
        record_presence(session, 90, "XB", "site")
    try:
        yield engine
    finally:
        engine.dispose()


def invoke(*args: str, scope: Path = EXAMPLE):
    return CliRunner().invoke(
        cli.app, ["attributes-from-register", "--scope", str(scope), "--source", SOURCE, *args]
    )


def values(engine: Engine) -> list[tuple[int, str, object, str | None, str | None]]:
    row = AttributeValueRow
    stmt = sa.select(row.entity_id, row.attribute_id, row.value_json, row.source_tier, row.basis)
    with engine.connect() as conn:
        return [tuple(r) for r in conn.execute(stmt.order_by(row.id))]  # type: ignore[misc]


def test_example_pack_declares_register_attributes() -> None:
    pack = load_scope_pack(EXAMPLE)
    by_id = {a.id: a for a in pack.attributes.attributes}
    assert by_id["owner_name"].type == "str" and by_id["owner_name"].register_field == "owner"
    assert by_id["ultimate_owner"].register_field == "ultimate_owner"
    assert by_id["headcount"].register_field is None


def test_dry_run_counts_and_writes_nothing(engine) -> None:
    result = invoke()
    assert result.exit_code == 0, result.output
    assert result.output == "dry run: " + COUNTS.format("would_store", 3, 0)
    assert values(engine) == []
    with engine.connect() as conn:
        assert conn.execute(sa.select(sa.func.count()).select_from(Run)).scalar() == 0


def test_apply_stores_registry_values_and_is_idempotent(engine) -> None:
    result = invoke("--apply")
    assert result.exit_code == 0, result.output
    assert result.output == COUNTS.format("stored", 3, 0)
    stored = [
        (1, "owner_name", "Alpha Holdings (fictional)", "registry", "stated"),
        (1, "ultimate_owner", "Omega Group (fictional)", "registry", "stated"),
        (2, "owner_name", "Beta Owners (fictional)", "registry", "stated"),
    ]
    assert values(engine) == stored
    with engine.connect() as conn:
        run = conn.execute(sa.select(Run.stage, Run.status)).one()
    assert tuple(run) == ("attributes-from-register", "finished")
    again = invoke("--apply")
    assert again.output == COUNTS.format("stored", 0, 3)
    assert values(engine) == stored


def test_a_changed_value_is_appended(engine) -> None:
    attribute = Attribute(id="owner_name", label="Owner", type="str")
    with Session(engine) as session, session.begin():
        record_attribute_value(session, 1, attribute, "Someone else")
    assert invoke("--apply").output == COUNTS.format("stored", 3, 0)
    assert values(engine)[-3][2] == "Alpha Holdings (fictional)"


def test_pack_without_register_fields_changes_nothing(engine, tmp_path) -> None:
    pack = tmp_path / "pack"
    shutil.copytree(EXAMPLE, pack)
    path = pack / "attributes.yaml"
    data = yaml.safe_load(path.read_text())
    for attribute in data["attributes"]:
        attribute.pop("register_field", None)
    path.write_text(yaml.safe_dump(data))
    result = invoke("--apply", scope=pack)
    assert result.exit_code == 0, result.output
    assert result.output == "no attribute declares register_field\n"
    assert values(engine) == []


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"adapter": "accreditation_csv"}, "adapter"),
        ({"licence": None}, "access and licence"),
        ({"params": {"path": "../x.csv"}}, "inside the pack"),
        ({"params": {"path": "registers/none.csv"}}, "cannot be read"),
    ],
)
def test_refused_sources_exit_2(engine, tmp_path, change, message) -> None:
    pack = tmp_path / "pack"
    shutil.copytree(EXAMPLE, pack)
    path = pack / "sources.yaml"
    data = yaml.safe_load(path.read_text())
    source = next(s for s in data["sources"] if s["id"] == SOURCE)
    source.update(change)
    path.write_text(yaml.safe_dump(data))
    result = invoke("--apply", scope=pack)
    assert result.exit_code == 2
    assert message in result.output
    assert values(engine) == []


def test_unknown_register_field_and_source_exit_2(engine, tmp_path) -> None:
    assert invoke("--source", "nope").exit_code == 2
    pack = tmp_path / "pack"
    shutil.copytree(EXAMPLE, pack)
    path = pack / "attributes.yaml"
    data = yaml.safe_load(path.read_text())
    data["attributes"][0]["register_field"] = "shoe_size"
    path.write_text(yaml.safe_dump(data))
    result = invoke(scope=pack)
    assert result.exit_code == 2 and "shoe_size" in result.output


def _identify(engine: Engine, entity_id: int, value: str, country: str, confidence: str) -> None:
    from datetime import UTC, datetime

    from core.entity_identifier_store import Identifier, record_identifier

    with Session(engine) as session, session.begin():
        session.add(Entity(id=entity_id, scope_id="example", name=f"Unrelated name {entity_id}",
                           primary_domain=f"i{entity_id}.example", status="in_scope"))  # fmt: skip
        session.flush()
        record_identifier(session, Identifier(
            entity_id=entity_id, country=country, scheme="business_id", value=value,
            confidence=confidence, method="test", source="test",
            checked_utc=datetime(2026, 1, 1, tzinfo=UTC),
        ))  # fmt: skip


def test_a_checkable_identifier_matches_without_name_or_presence(engine) -> None:
    _identify(engine, 7, "XC-300", "XC", "high")  # id match beats the ambiguous name
    _identify(engine, 8, "XA-100", "XA", "low")  # low confidence: never used
    _identify(engine, 9, "XB-200", "XA", "medium")  # country disagrees with the entry: unused
    result = invoke("--apply")
    assert result.exit_code == 0, result.output
    assert result.output == (
        "entities 9 matched 3 unmatched 5 ambiguous 1 values stored 4 unchanged 0 empty 2"
        " by_identifier 1\n"
    )
    assert (7, "owner_name", "Gamma Members (fictional)", "registry", "stated") in values(engine)


def test_a_date_field_is_unchanged_on_rerun(engine, tmp_path) -> None:
    pack = tmp_path / "pack"
    shutil.copytree(EXAMPLE, pack)
    path = pack / "attributes.yaml"
    data = yaml.safe_load(path.read_text())
    data["attributes"] = [
        {"id": "founded", "label": "Founded", "type": "date", "register_field": "founded"}
    ]
    data.pop("implied_practices")  # its attribute is no longer declared
    path.write_text(yaml.safe_dump(data))
    first = invoke("--apply", scope=pack)
    assert first.exit_code == 0, first.output
    assert "values stored 2 unchanged 0 empty 0" in first.output
    again = invoke("--apply", scope=pack)
    assert "values stored 0 unchanged 2 empty 0" in again.output


def test_register_value_receipt_carries_source_fetch_utc_and_sha256(engine) -> None:
    """REGTIER-02: each stored register value keeps source id, fetch UTC and file sha256,
    and the export receipt carries them."""
    import hashlib
    from datetime import datetime

    from core.attribute_store import attribute_value_receipts_many

    pack = load_scope_pack(EXAMPLE)
    source = next(s for s in pack.sources.sources if s.id == SOURCE)
    path, _ = cli.register_params(pack.path, source)
    digest = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    before = datetime.now(cli.UTC)
    result = invoke("--apply")
    assert result.exit_code == 0, result.output
    with Session(engine) as session:
        ids = list(session.scalars(sa.select(AttributeValueRow.id)))
        receipts = attribute_value_receipts_many(session, ids)
    assert len(receipts) == 3
    for item in receipts.values():
        receipt = item["receipt"]
        assert receipt["register_source"] == SOURCE
        assert receipt["register_sha256"] == digest
        fetched = datetime.fromisoformat(receipt["register_fetched_utc"])
        assert fetched.tzinfo is not None and fetched >= before.replace(microsecond=0)


def test_live_register_value_carries_its_own_url_fetch_utc_and_response_sha256(
    engine, tmp_path, monkeypatch
) -> None:
    """REGTIER-02 residual: a live API register (fake HTTP response) stores, per value, the
    request URL, the fetch UTC and the sha256 of the raw response; the export receipt too."""
    import hashlib
    from datetime import datetime

    from adapters import ytj_api
    from core.attribute_store import attribute_value_receipts_many

    body = (Path(__file__).parent / "fixtures" / "ytj_v3" / "0000001-9.json").read_bytes()
    urls: list[str] = []

    def fake_get(url: str) -> bytes:
        urls.append(url)
        return body

    class FakeHttpRegister(ytj_api.YtjApiRegister):
        def __init__(self, *, name: str, offline: bool = False) -> None:
            super().__init__(name=name, get=fake_get, offline=offline)

    monkeypatch.setattr(cli, "YtjApiRegister", FakeHttpRegister)
    pack = tmp_path / "pack"
    shutil.copytree(EXAMPLE, pack)
    sources = pack / "sources.yaml"
    data = yaml.safe_load(sources.read_text())
    data["sources"].append(
        {
            "id": "live_register",
            "role": "register",
            "adapter": "ytj_api",
            "countries": ["FI"],
            "access": "public",
            "licence": "CC BY 4.0",
        }
    )
    sources.write_text(yaml.safe_dump(data))
    attrs = pack / "attributes.yaml"
    adata = yaml.safe_load(attrs.read_text())
    adata["attributes"] = [
        {"id": "founded", "label": "Founded", "type": "date", "register_field": "founded"}
    ]
    adata.pop("implied_practices")  # its attribute is no longer declared
    attrs.write_text(yaml.safe_dump(adata))
    _identify(engine, 7, "0000001-9", "FI", "high")
    before = datetime.now(cli.UTC)
    result = CliRunner().invoke(cli.app, ["attributes-from-register", "--scope", str(pack),
                                          "--source", "live_register", "--apply"])  # fmt: skip
    assert result.exit_code == 0, result.output
    assert "values stored 1" in result.output and "by_identifier 1" in result.output
    url = "https://avoindata.prh.fi/opendata-ytj-api/v3/companies?businessId=0000001-9"
    assert urls == [url]
    with Session(engine) as session:
        row = session.scalars(sa.select(AttributeValueRow)).one()
        assert (row.entity_id, row.value_json, row.source_tier) == (7, "2001-04-23", "registry")
        assert row.register_source == url
        assert row.register_sha256 == hashlib.sha256(body).hexdigest()
        assert row.register_fetched_utc is not None
        receipts = attribute_value_receipts_many(session, [row.id])
    receipt = receipts[row.id]["receipt"]
    assert receipt["register_source"] == url
    assert receipt["register_sha256"] == hashlib.sha256(body).hexdigest()
    fetched = datetime.fromisoformat(receipt["register_fetched_utc"])
    assert fetched.tzinfo is not None and fetched >= before.replace(microsecond=0)


def _line_and_sites_pack(tmp_path: Path, extra_cells: dict[str, str] | None) -> Path:
    """Example pack copy with business_line/sites attributes; ``None`` keeps the old file."""
    pack = tmp_path / "pack"
    shutil.copytree(EXAMPLE, pack)
    path = pack / "attributes.yaml"
    data = yaml.safe_load(path.read_text())
    data["attributes"] = [
        {"id": "business_line", "label": "Business line", "type": "str",
         "register_field": "business_line"},
        {"id": "sites", "label": "Sites", "type": "str", "register_field": "sites"},
    ]  # fmt: skip
    data.pop("implied_practices")  # its attribute is no longer declared
    path.write_text(yaml.safe_dump(data))
    if extra_cells is not None:
        csv_path = pack / "registers" / "business_register.csv"
        lines = csv_path.read_text().splitlines()
        out = [lines[0] + ",business_line,sites"]
        for line in lines[1:]:
            rid = line.split(",")[1]
            out.append(line + "," + extra_cells.get(rid, ","))
        csv_path.write_text("\n".join(out) + "\n")
    return pack


def test_business_line_and_sites_are_stored_with_receipts(engine, tmp_path) -> None:
    from core.attribute_store import attribute_value_receipts_many

    pack = _line_and_sites_pack(
        tmp_path, {"XA-100": "74300 Translation (fictional),XACITY; XATOWN"}
    )
    first = invoke("--apply", scope=pack)
    assert first.exit_code == 0, first.output
    assert "values stored 2 unchanged 0 empty 2" in first.output
    assert values(engine) == [
        (1, "business_line", "74300 Translation (fictional)", "registry", "stated"),
        (1, "sites", "XACITY; XATOWN", "registry", "stated"),
    ]
    with Session(engine) as session:
        ids = list(session.scalars(sa.select(AttributeValueRow.id)))
        receipts = attribute_value_receipts_many(session, ids)
    assert all(r["receipt"]["register_source"] == SOURCE for r in receipts.values())
    again = invoke("--apply", scope=pack)
    assert "values stored 0 unchanged 2 empty 2" in again.output


def test_absent_business_line_and_sites_store_nothing(engine, tmp_path) -> None:
    pack = _line_and_sites_pack(tmp_path, None)
    result = invoke("--apply", scope=pack)
    assert result.exit_code == 0, result.output
    assert "values stored 0 unchanged 0 empty 4" in result.output
    assert values(engine) == []


def _live_pack(tmp_path: Path) -> Path:
    pack = tmp_path / "pack"
    shutil.copytree(EXAMPLE, pack)
    sources = pack / "sources.yaml"
    data = yaml.safe_load(sources.read_text())
    data["sources"].append({"id": "live_register", "role": "register", "adapter": "ytj_api",
                            "countries": ["FI"], "access": "public", "licence": "CC BY 4.0"})  # fmt: skip
    sources.write_text(yaml.safe_dump(data))
    attrs = pack / "attributes.yaml"
    adata = yaml.safe_load(attrs.read_text())
    adata["attributes"] = [
        {"id": "founded", "label": "Founded", "type": "date", "register_field": "founded"}
    ]
    adata.pop("implied_practices")  # its attribute is no longer declared
    attrs.write_text(yaml.safe_dump(adata))
    return pack


def _fake_live(monkeypatch, responses: dict[str, bytes | Exception]) -> list[str]:
    from adapters import ytj_api

    urls: list[str] = []

    def fake_get(url: str) -> bytes:
        urls.append(url)
        result = responses[url.rsplit("=", 1)[1]]
        if isinstance(result, Exception):
            raise result
        return result

    class FakeHttpRegister(ytj_api.YtjApiRegister):
        def __init__(self, *, name: str, offline: bool = False) -> None:
            super().__init__(name=name, get=fake_get, offline=offline)

    monkeypatch.setattr(cli, "YtjApiRegister", FakeHttpRegister)
    return urls


def test_live_register_dry_run_makes_no_http_request(engine, tmp_path, monkeypatch) -> None:
    """REGTIER-02 residual: a dry run reads no live register; it reports what it would fetch."""
    urls = _fake_live(monkeypatch, {})
    _identify(engine, 7, "0000001-9", "FI", "high")
    result = CliRunner().invoke(cli.app, ["attributes-from-register", "--scope", str(_live_pack(tmp_path)),
                                          "--source", "live_register"])  # fmt: skip
    assert result.exit_code == 0, result.output
    assert urls == []
    assert result.output.startswith("dry run: ") and "would_fetch 1" in result.output
    assert values(engine) == []


def test_live_register_fetch_error_skips_entity_and_batch_continues(
    engine, tmp_path, monkeypatch
) -> None:
    """REGTIER-02 residual: one entity's fetch error is skipped with a reason and counted."""
    body = (Path(__file__).parent / "fixtures" / "ytj_v3" / "0000001-9.json").read_bytes()
    _fake_live(monkeypatch, {"0000002-7": OSError("HTTP Error 503"), "0000001-9": body})
    _identify(engine, 8, "0000002-7", "FI", "high")
    _identify(engine, 7, "0000001-9", "FI", "high")
    result = CliRunner().invoke(cli.app, ["attributes-from-register", "--scope", str(_live_pack(tmp_path)),
                                          "--source", "live_register", "--apply"])  # fmt: skip
    assert result.exit_code == 0, result.output
    assert "skipped entity 8: register live_register: 0000002-7: fetch failed" in result.output
    assert "values stored 1" in result.output and "fetch_errors 1" in result.output
    assert [v[0] for v in values(engine)] == [7]


def _ch_pack(tmp_path: Path) -> Path:
    pack = _live_pack(tmp_path)
    sources = pack / "sources.yaml"
    data = yaml.safe_load(sources.read_text())
    data["sources"].append({"id": "uk_register", "role": "register", "adapter": "ch_api",
                            "countries": ["GB"], "access": "api key", "licence": "OGL v3.0"})  # fmt: skip
    sources.write_text(yaml.safe_dump(data))
    return pack


def _fake_ch(monkeypatch, responses: dict[str, bytes]) -> list[str]:
    from adapters import ch_api

    urls: list[str] = []

    def fake_get(url: str, key: str) -> bytes:
        assert key == "test-key"
        urls.append(url)
        return responses[url.rsplit("/", 1)[1]]

    class FakeChRegister(ch_api.ChApiRegister):
        def __init__(self, *, name: str, offline: bool = False) -> None:
            super().__init__(name=name, get=fake_get, key=lambda: "test-key", offline=offline)

    monkeypatch.setattr(cli, "ChApiRegister", FakeChRegister)
    return urls


def _invoke_ch(pack: Path, *args: str):
    return CliRunner().invoke(cli.app, ["attributes-from-register", "--scope", str(pack),
                                        "--source", "uk_register", *args])  # fmt: skip


def test_ch_api_dry_run_makes_no_http_request(engine, tmp_path, monkeypatch) -> None:
    """UK-01-WIRE: a ch_api source opens offline in a dry run; it reports would_fetch."""
    urls = _fake_ch(monkeypatch, {})
    _identify(engine, 7, "00000006", "GB", "high")
    result = _invoke_ch(_ch_pack(tmp_path))
    assert result.exit_code == 0, result.output
    assert urls == []
    assert result.output.startswith("dry run: ") and "would_fetch 1" in result.output
    assert values(engine) == []


def test_ch_api_apply_stores_a_receipt_per_record(engine, tmp_path, monkeypatch) -> None:
    """UK-01-WIRE: live ch_api values carry their own request URL, fetch UTC and sha256."""
    import hashlib

    from adapters.ch_api import API

    body = (Path(__file__).parent / "fixtures" / "ch_api" / "00000006.json").read_bytes()
    urls = _fake_ch(monkeypatch, {"00000006": body})
    _identify(engine, 7, "00000006", "GB", "high")
    result = _invoke_ch(_ch_pack(tmp_path), "--apply")
    assert result.exit_code == 0, result.output
    assert "values stored 1" in result.output and "by_identifier 1" in result.output
    assert urls == [API + "00000006"]
    with Session(engine) as session:
        row = session.scalars(sa.select(AttributeValueRow)).one()
    assert (row.entity_id, row.attribute_id, row.source_tier) == (7, "founded", "registry")
    assert row.register_source == API + "00000006"
    assert row.register_sha256 == hashlib.sha256(body).hexdigest()
    assert row.register_fetched_utc is not None


def test_ch_api_prints_the_ogl_notice_in_dry_run_and_apply(engine, tmp_path, monkeypatch) -> None:
    """Operator ruling r643: a ch_api run prints the OGL notice as its own line."""
    from adapters.ch_api import OGL_NOTICE

    body = (Path(__file__).parent / "fixtures" / "ch_api" / "00000006.json").read_bytes()
    _fake_ch(monkeypatch, {"00000006": body})
    _identify(engine, 7, "00000006", "GB", "high")
    pack = _ch_pack(tmp_path)
    for args in ((), ("--apply",)):
        result = _invoke_ch(pack, *args)
        assert result.exit_code == 0, result.output
        assert result.output.splitlines().count(OGL_NOTICE) == 1


def test_other_adapters_do_not_print_the_ogl_notice(engine) -> None:
    from adapters.ch_api import OGL_NOTICE

    result = invoke()
    assert result.exit_code == 0, result.output
    assert OGL_NOTICE not in result.output


def test_unknown_adapter_error_names_ch_api(engine, tmp_path) -> None:
    pack = tmp_path / "pack"
    shutil.copytree(EXAMPLE, pack)
    path = pack / "sources.yaml"
    data = yaml.safe_load(path.read_text())
    next(s for s in data["sources"] if s["id"] == SOURCE)["adapter"] = "accreditation_csv"
    path.write_text(yaml.safe_dump(data))
    result = invoke("--apply", scope=pack)
    assert result.exit_code == 2
    assert "business_csv, ytj_api, ch_api or scb_api" in result.output


def _scb_pack(tmp_path: Path) -> Path:
    pack = _live_pack(tmp_path)
    sources = pack / "sources.yaml"
    data = yaml.safe_load(sources.read_text())
    data["sources"].append({"id": "se_register", "role": "register", "adapter": "scb_api",
                            "countries": ["SE"], "access": "api key", "licence": "SCB terms"})  # fmt: skip
    sources.write_text(yaml.safe_dump(data))
    return pack


def _fake_scb(monkeypatch, responses: dict[str, bytes | Exception]) -> list[str]:
    from adapters import scb_api

    urls: list[str] = []

    def fake_get(url: str, key: str) -> bytes:
        assert key == "test-key"
        urls.append(url)
        result = responses[url]
        if isinstance(result, Exception):
            raise result
        return result

    class FakeScbRegister(scb_api.ScbApiRegister):
        def __init__(self, *, name: str, offline: bool = False) -> None:
            super().__init__(name=name, get=fake_get, key=lambda: "test-key", offline=offline)

    monkeypatch.setattr(cli, "ScbApiRegister", FakeScbRegister)
    return urls


def _invoke_scb(pack: Path, *args: str):
    return CliRunner().invoke(cli.app, ["attributes-from-register", "--scope", str(pack),
                                        "--source", "se_register", *args])  # fmt: skip


def test_scb_api_dry_run_makes_no_request_and_counts_invalid(engine, tmp_path, monkeypatch) -> None:
    """SE01-PREP: a scb_api source opens offline in a dry run; a bad Luhn number is not fetched."""
    urls = _fake_scb(monkeypatch, {})
    _identify(engine, 7, "555555-5555", "SE", "high")
    _identify(engine, 8, "555555-5554", "SE", "high")
    result = _invoke_scb(_scb_pack(tmp_path))
    assert result.exit_code == 0, result.output
    assert urls == []
    assert "would_fetch 1" in result.output and "invalid_ids 1" in result.output
    assert values(engine) == []


def test_scb_api_apply_stores_receipt_and_skips_fetch_error(engine, tmp_path, monkeypatch) -> None:
    """SE01-PREP: live values carry the entity response receipt; a fetch error skips one entity."""
    import hashlib

    from adapters.scb_api import API

    body = (Path(__file__).parent / "fixtures" / "scb_api" / "je_5555555555.json").read_bytes()
    je = API + "juridiskaenheter/165555555555/full"
    ae = API + "arbetsstallen/peorgnr/165555555555/full"
    urls = _fake_scb(monkeypatch, {je: body, ae: b"[]",
                                   API + "juridiskaenheter/165560000001/full": OSError("503")})  # fmt: skip
    _identify(engine, 7, "555555-5555", "SE", "high")
    _identify(engine, 8, "556000-0001", "SE", "high")
    result = _invoke_scb(_scb_pack(tmp_path), "--apply")
    assert result.exit_code == 0, result.output
    assert "values stored 1" in result.output and "fetch_errors 1" in result.output
    assert je in urls
    with Session(engine) as session:
        row = session.scalars(sa.select(AttributeValueRow)).one()
    assert (row.entity_id, row.attribute_id, row.source_tier) == (7, "founded", "registry")
    assert row.register_source == je
    assert row.register_sha256 == hashlib.sha256(body).hexdigest()


def test_scb_api_sites_value_carries_the_workplace_receipt(engine, tmp_path, monkeypatch) -> None:
    """SE01-PREP: a ``sites`` value is receipted by the arbetsställe response, not the entity."""
    import hashlib

    from adapters.scb_api import API

    fixtures = Path(__file__).parent / "fixtures" / "scb_api"
    je, ae = (API + "juridiskaenheter/165555555555/full",
              API + "arbetsstallen/peorgnr/165555555555/full")  # fmt: skip
    ae_body = (fixtures / "ae_5555555555.json").read_bytes()
    _fake_scb(monkeypatch, {je: (fixtures / "je_5555555555.json").read_bytes(), ae: ae_body})
    pack = _scb_pack(tmp_path)
    attrs = pack / "attributes.yaml"
    adata = yaml.safe_load(attrs.read_text())
    adata["attributes"] = [
        {"id": "sites", "label": "Sites", "type": "str", "register_field": "sites"}
    ]
    attrs.write_text(yaml.safe_dump(adata))
    _identify(engine, 7, "5555555555", "SE", "high")
    result = _invoke_scb(pack, "--apply")
    assert result.exit_code == 0, result.output
    with Session(engine) as session:
        row = session.scalars(sa.select(AttributeValueRow)).one()
    assert row.attribute_id == "sites" and row.register_source == ae
    assert row.register_sha256 == hashlib.sha256(ae_body).hexdigest()


def test_ch_api_skips_identifiers_of_other_countries(engine, tmp_path, monkeypatch) -> None:
    """UK01-LIVE-645: a FI/SE identifier is never sent to Companies House (no request, no count)."""
    urls = _fake_ch(monkeypatch, {})
    _identify(engine, 7, "0000000-6", "FI", "high")
    dry = _invoke_ch(_ch_pack(tmp_path))
    assert dry.exit_code == 0, dry.output
    assert "would_fetch 0" in dry.output
    monkeypatch.setenv("COMPANIES_HOUSE_API_KEY", "test-key")
    applied = _invoke_ch(_ch_pack(tmp_path / "b"), "--apply")
    assert applied.exit_code == 0, applied.output
    assert urls == [] and "by_identifier 0" in applied.output


def test_ch_api_apply_reports_requests_made(engine, tmp_path, monkeypatch) -> None:
    """UK01-LIVE-653: a live ch_api run prints how many register requests it made."""
    body = (Path(__file__).parent / "fixtures" / "ch_api" / "00000006.json").read_bytes()
    urls = _fake_ch(monkeypatch, {"00000006": body})
    _identify(engine, 7, "00000006", "GB", "high")
    pack = _ch_pack(tmp_path)
    dry = _invoke_ch(pack)
    assert dry.exit_code == 0, dry.output
    assert " requests " not in dry.output
    result = _invoke_ch(pack, "--apply")
    assert result.exit_code == 0, result.output
    assert len(urls) == 1
    assert "by_identifier 1 requests 1" in result.output


def test_ch_api_reports_skipped_foreign(engine, tmp_path, monkeypatch) -> None:
    """UK01-FORM-662: a GB presence of an ``Oy`` company is skipped and counted, not searched."""
    urls = _fake_ch(monkeypatch, {})
    with Session(engine) as session, session.begin():
        session.add(Entity(id=70, scope_id="example", name="Example Oy",
                           primary_domain="oy.example", status="in_scope"))  # fmt: skip
        session.flush()
        record_presence(session, 70, "GB", "site")
    result = _invoke_ch(_ch_pack(tmp_path))
    assert result.exit_code == 0, result.output
    assert urls == [] and "skipped_foreign 1" in result.output


def test_status_filters_entities_in_dry_run_and_apply(engine) -> None:
    """SO-09: ``--status`` restricts matching and writes to entities with that status."""
    with Session(engine) as session, session.begin():
        session.execute(sa.update(Entity).where(Entity.id == 2).values(status="out_of_scope"))
        session.execute(sa.update(Entity).where(Entity.id == 3).values(status="unscreened"))
    dry = invoke("--status", "in_scope")
    assert dry.exit_code == 0, dry.output
    assert dry.output == (
        "dry run: entities 4 matched 1 unmatched 2 ambiguous 1"
        " values would_store 2 unchanged 0 empty 0 by_identifier 0\n"
    )
    assert values(engine) == []

    applied = invoke("--status", "in_scope", "--apply")
    assert applied.exit_code == 0, applied.output
    assert applied.output == (
        "entities 4 matched 1 unmatched 2 ambiguous 1"
        " values stored 2 unchanged 0 empty 0 by_identifier 0\n"
    )
    assert values(engine) == [
        (1, "owner_name", "Alpha Holdings (fictional)", "registry", "stated"),
        (1, "ultimate_owner", "Omega Group (fictional)", "registry", "stated"),
    ]


def test_invalid_status_exits_2_before_opening_register_or_db(monkeypatch) -> None:
    """SO-09: an unknown ``--status`` exits 2 before loading the register or opening the DB."""

    def _fail(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("should not be called for invalid --status")

    monkeypatch.setattr(cli, "_open_business_register", _fail)
    monkeypatch.setattr(cli, "_open_engine", _fail)
    result = invoke("--status", "not_a_status")
    assert result.exit_code == 2
    assert "error: invalid --status 'not_a_status'; valid statuses:" in result.output


def test_status_filters_live_register_would_fetch(engine, tmp_path, monkeypatch) -> None:
    """SO-09: with a live register adapter, ``--status`` counts only matching-status entities."""
    urls = _fake_live(monkeypatch, {})
    _identify(engine, 7, "0000001-9", "FI", "high")
    _identify(engine, 8, "0000002-7", "FI", "high")
    with Session(engine) as session, session.begin():
        session.execute(sa.update(Entity).where(Entity.id == 8).values(status="out_of_scope"))
    result = CliRunner().invoke(
        cli.app,
        [
            "attributes-from-register",
            "--scope",
            str(_live_pack(tmp_path)),
            "--source",
            "live_register",
            "--status",
            "in_scope",
        ],
    )
    assert result.exit_code == 0, result.output
    assert urls == []
    assert result.output.startswith("dry run: ") and "would_fetch 1" in result.output
    assert "entities 7 " in result.output
