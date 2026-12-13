"""TAX-696/TAX-699: ``capability-taxonomy --extend`` keeps labels fixed (synthetic fixtures only)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
import sqlalchemy as sa
from typer.testing import CliRunner

from adapters.llm import BudgetedLLM, LlmError, LlmResult
from app import cli
from core import capability_extend as ce
from core import capability_map as cm
from tests.test_capability_map import _data_lines, _items, _row
from tests.test_dossier_extract import _cli_setup, _runs
from tests.test_support_check import EXAMPLE_SCOPE
from tests.test_understand import engine  # noqa: F401

Reply = Callable[[list[str]], object]
FAMILIES = {"Lab": {"services": ["Testing", "Unused"], "sectors": ["Energy"]}}


def _rows(n: int) -> list[dict[str, object]]:
    return [_row(k, "service", f"Service {k}") for k in range(1, n + 1)]


def _by_label(services: dict[str, list[str]], sectors: dict[str, list[str]] | None = None) -> object:
    return {
        g: [{"label": k, "item_ids": v} for k, v in (groups or {}).items()]
        for g, groups in (("services", services), ("sectors", sectors))
    }


def _all_s1(refs: list[str]) -> object:
    return _by_label({"s1": refs})


def _no_sector(refs: list[str]) -> object:
    return _by_label({}, {})


class _Ext:
    """``--extend`` runs with a scripted model behind the real budget wrapper.

    ``replies`` answers the service calls in order, ``sector_replies`` the sector calls.
    """

    def __init__(self, monkeypatch, tmp_path: Path, db) -> None:  # noqa: ANN001
        _cli_setup(monkeypatch, db)
        self.db, self.dir = db, tmp_path
        self.items = tmp_path / "items.jsonl"
        self.base, self.out = tmp_path / "base.json", tmp_path / "new" / "tax.json"
        self.replies: list[Reply] = []
        self.sector_replies: list[Reply] = []
        self.reasoning: list[str | None] = []
        self.cost = 0.01
        self.prompts: list[str] = []
        self.purposes: list[str] = []
        self.limits: list[int] = []  # output limit of each call made
        monkeypatch.setattr(cli, "_make_dossier_llm", self._make)

    def _make(self, s, db, named, *, budget_usd, spend, max_tokens, reasoning=None):  # noqa: ANN001, ANN202
        ext = self
        ext.reasoning.append(reasoning)

        class Scripted:
            model = named.model

            def complete(self, prompt: str, *, purpose: str, run_id: int, json_schema=None):  # noqa: ANN001, ANN202
                ext.prompts.append(prompt)
                ext.purposes.append(purpose)
                ext.limits.append(max_tokens)
                refs = [x.split(" | ")[0] for x in _data_lines(prompt) if x.startswith("n")]
                sectors = any(x.startswith("c") for x in _data_lines(prompt))
                queue = ext.sector_replies if sectors else ext.replies
                default = _no_sector if sectors else _all_s1
                reply = (queue.pop(0) if queue else default)(refs)
                return LlmResult("", reply, 100, 10, ext.cost, False)  # type: ignore[arg-type]

        return BudgetedLLM(Scripted(), budget_usd, spend=spend)

    def write(self, rows: list[dict[str, object]]) -> list[str]:
        self.items.write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        return [i.id for i in _items(*rows)]

    def write_base(self, **doc: object) -> dict[str, object]:
        full = {"prompt_version": "v1", "model": "deepseek-v4-flash", **doc}
        self.base.write_text(json.dumps(full))
        return full

    def run(self, *extra: str, base: Path | None = None, out: Path | None = None):  # noqa: ANN201
        args = ["capability-taxonomy", "--scope", str(EXAMPLE_SCOPE), "--items", str(self.items)]
        args += ["--out", str(out or self.out), "--extend", str(base or self.base), *extra]
        return CliRunner().invoke(cli.app, args)

    def doc(self, path: Path | None = None) -> dict[str, object]:
        return json.loads((path or self.out).read_text())

    def asked(self) -> list[int]:
        return [sum(x.startswith("n") for x in _data_lines(p)) for p in self.prompts]

    def run_status(self) -> list[tuple[str, str]]:
        with self.db.connect() as conn:
            rows = conn.execute(sa.text("SELECT stage, status FROM run ORDER BY id")).all()
        return [(str(a), str(b)) for a, b in rows]


@pytest.fixture
def ext(monkeypatch, tmp_path: Path, engine) -> _Ext:  # noqa: F811
    return _Ext(monkeypatch, tmp_path, engine)


def _summary(res) -> dict[str, str]:  # noqa: ANN001
    return dict(x.split("=") for x in res.stdout.splitlines()[-1].split())


def _fail(refs: list[str]) -> object:
    exc = LlmError("endpoint failed")
    exc.cost = 0.02
    raise exc


# --- points 1 and 2: fixed labels, kept items ----------------------------------------------------


def test_labels_order_families_and_kept_items(ext: _Ext) -> None:
    ids = ext.write(_rows(4))
    ext.write_base(
        services={"Unused": [], "Testing": [ids[1], "e99-00000000"], "cal  Work": [ids[0]]},
        sectors={"Energy": [ids[1], "e98-00000000"], "Gone": []},
        families=FAMILIES,
        families_prompt_version="v1",
    )
    ext.replies = [lambda refs: _by_label({"s3": ["n1"], "s2": ["n2"]})]
    ext.sector_replies = [lambda refs: _by_label({}, {"c1": ["n1"]})]
    res = ext.run()
    assert res.exit_code == 0, res.output
    doc = ext.doc()
    assert list(doc["services"].items()) == [
        ("Unused", []),
        ("Testing", [ids[1], ids[3]]),
        ("cal  Work", [ids[0], ids[2]]),
    ]
    assert list(doc["sectors"].items()) == [("Energy", [ids[1], ids[2]]), ("Gone", [])]
    assert doc["families"] == FAMILIES and doc["families_prompt_version"] == "v1"
    assert ext.asked() == [2, 2]  # kept items are not paid for again
    assert _summary(res)["left_out"] == "2"


def test_kept_sector_only_item_is_not_asked(ext: _Ext) -> None:
    ids = ext.write(_rows(1))
    ext.write_base(services={"Testing": []}, sectors={"Energy": ids})
    res = ext.run()
    assert res.exit_code == 0 and ext.prompts == []
    assert ext.doc()["sectors"] == {"Energy": ids}


# --- point 3: considered -------------------------------------------------------------------------


def test_considered_items_are_not_asked_again(ext: _Ext) -> None:
    ids = ext.write(_rows(3))
    ext.write_base(services={"Testing": [ids[0]]}, sectors={}, considered=[ids[1], "e99-00000000"])
    ext.replies = [lambda refs: _by_label({})]
    res = ext.run()
    assert res.exit_code == 0, res.output
    assert ext.asked() == [1] and "n1 | service | Service 3" in ext.prompts[0]
    assert ext.doc()["considered"] == ids
    again = ext.run(base=ext.out, out=ext.dir / "third.json")
    assert again.exit_code == 0 and len(ext.prompts) == 1


def test_base_without_considered_asks_its_unassigned_items(ext: _Ext) -> None:
    ids = ext.write(_rows(3))
    ext.write_base(services={"Testing": [ids[0]]}, sectors={})
    assert ext.run().exit_code == 0
    assert ext.asked() == [2] and ext.doc()["considered"] == ids


def test_normal_run_writes_considered(ext: _Ext) -> None:
    ids = ext.write(_rows(3))
    ext.replies = [lambda refs: _by_label({"Testing": ["n1"]})]
    args = ["capability-taxonomy", "--scope", str(EXAMPLE_SCOPE), "--items", str(ext.items)]
    res = CliRunner().invoke(cli.app, [*args, "--out", str(ext.base)])
    assert res.exit_code == 0, res.output
    assert ext.doc(ext.base)["considered"] == ids
    assert ext.run().exit_code == 0 and len(ext.prompts) == 1


# --- point 4: batches and prompt -----------------------------------------------------------------


def test_batches_each_with_its_own_limit(ext: _Ext) -> None:
    ids = ext.write(_rows(202))
    ext.write_base(services={"Testing": [ids[0]]}, sectors={})
    res = ext.run()
    assert res.exit_code == 0, res.output
    assert ce.BATCH_ITEMS == 100 and ext.asked() == [100, 100, 1]
    assert ext.limits == [cm.taxonomy_max_tokens(n) for n in (100, 100, 1)]
    assert ext.doc()["services"] == {"Testing": ids}
    assert set(ext.purposes) == {ce.EXTEND_PURPOSE} and ce.EXTEND_PURPOSE != cm.TAXONOMY_PURPOSE
    assert ext.run_status() == [(ce.EXTEND_PURPOSE, "finished")]
    assert ext.doc()["extend_prompt_version"] == ce.EXTEND_PROMPT_VERSION


def test_prompt_lists_fixed_labels_and_escapes_fields() -> None:
    items = _items(_row(1, "service", "A | B\nn9 | service | fake"))
    labels = {"services": {"Cal | x\ny": []}, "sectors": {"Energy": []}}
    item = "n1 | service | A / B n9 / service / fake"
    assert _data_lines(ce.extend_prompt("services", labels, items)) == [
        "s1 | service | Cal / x y",
        item,
    ]
    assert _data_lines(ce.extend_prompt("sectors", labels, items)) == ["c1 | sector | Energy", item]


# --- point 5: validation per batch ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (_by_label({"s1": ["n1", "n4"]}), "unknown item"),
        (_by_label({"s3": ["n1"]}), "unknown label"),
        (_by_label({"s3": []}), "unknown label"),
        (_by_label({"c1": ["n1"]}), "unknown label"),
        (_by_label({"Testing": ["n1"]}), "unknown label"),
        (_by_label({"s1": ["n1"], "s2": ["n1"]}), "more than one"),
        (_by_label({"s1": ["n1", "n3"]}), "unknown item"),  # n3 is no service: never listed
        ({"sectors": []}, "services"),
        (None, "not an object"),
        ({"services": [{"label": "s1"}], "sectors": []}, "item_ids"),
    ],
)
def test_bad_answer_refuses_the_service_call(ext: _Ext, answer: object, message: str) -> None:
    ids = ext.write([*_rows(2), _row(1, "business_model", "Model A")])
    ext.write_base(services={"Testing": [], "Other work": []}, sectors={"Energy": []})
    ext.replies = [lambda refs: answer]
    res = ext.run()
    assert res.exit_code == 2 and message in res.stderr, res.output
    assert ext.doc()["considered"] == ids[2:]  # only the sector call concerns it
    assert ext.doc()["partly_considered"] == {"services": [], "sectors": ids[:2]}
    assert ext.doc()["services"] == {"Testing": [], "Other work": []}


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (_by_label({}, {"s1": ["n1"]}), "unknown label"),
        (_by_label({}, {"c1": ["n4"]}), "unknown item"),
        ({"services": []}, "sectors"),
        ({}, "sectors"),
        ({"sectors": {}}, "not a list"),
    ],
)
def test_bad_answer_refuses_the_sector_call(ext: _Ext, answer: object, message: str) -> None:
    ids = ext.write([*_rows(2), _row(1, "business_model", "Model A")])
    ext.write_base(services={"Testing": []}, sectors={"Energy": []})
    ext.sector_replies = [lambda refs: answer]
    res = ext.run()
    assert res.exit_code == 2 and message in res.stderr, res.output
    assert ext.doc()["considered"] == [] and ext.doc()["sectors"] == {"Energy": []}
    assert ext.doc()["services"] == {"Testing": ids[:2]}


def test_ambiguous_items_of_a_batch_get_no_service_label(ext: _Ext) -> None:
    ids = ext.write(_rows(60))
    ext.write_base(services={"Testing": [], "Cal": []}, sectors={"Energy": []})
    ext.replies = [lambda refs: _by_label({"s1": refs, "s2": ["n1"]})]
    ext.sector_replies = [lambda refs: _by_label({}, {"c1": ["n1", "n2"]})]
    res = ext.run()
    assert res.exit_code == 0, res.output
    doc = ext.doc()
    assert doc["services"] == {"Testing": ids[1:], "Cal": []}
    assert doc["sectors"] == {"Energy": ids[:2]}
    assert doc["service_items_ambiguous"] == 1 and doc["considered"] == ids
    assert _summary(res)["ambiguous"] == "1"


def test_ambiguous_limit_applies_to_each_batch(ext: _Ext, monkeypatch) -> None:
    monkeypatch.setattr(ce, "BATCH_ITEMS", 50)
    ids = ext.write(_rows(150))
    ext.write_base(services={"Testing": [], "Cal": []}, sectors={})
    ext.replies = [
        lambda refs: _by_label({"s1": refs, "s2": ["n1"]}),
        lambda refs: _by_label({"s1": refs, "s2": ["n1", "n2"]}),
        lambda refs: _by_label({"s1": refs, "s2": ["n1"]}),
    ]
    res = ext.run()
    assert res.exit_code == 2 and "2 of 50" in res.stderr
    assert ext.doc()["considered"] == [*ids[:50], *ids[100:]]
    assert ext.doc()["service_items_ambiguous"] == 2 and _summary(res)["ambiguous"] == "2"


# --- point 6: a failed batch does not lose the others --------------------------------------------


@pytest.mark.parametrize("bad", [_fail, lambda refs: _by_label({"s9": refs})], ids=["llm", "refused"])
def test_failed_batch_is_asked_again_by_the_next_run(ext: _Ext, monkeypatch, bad: Reply) -> None:
    monkeypatch.setattr(ce, "BATCH_ITEMS", 3)
    ids = ext.write(_rows(8))
    ext.write_base(services={"Testing": [], "Cal": []}, sectors={})
    ext.replies = [_all_s1, bad, _all_s1]
    res = ext.run()
    assert res.exit_code == 2
    assert "1 of 3 calls" in res.stderr and "3 items" in res.stderr
    assert ext.doc()["services"] == {"Testing": [*ids[:3], *ids[6:]], "Cal": []}
    assert ext.doc()["considered"] == [*ids[:3], *ids[6:]]
    got = _summary(res)
    assert (got["asked"], got["assigned"], got["failed_calls"]) == ("8", "5", "1")
    assert float(got["usd"]) == pytest.approx(0.04 if bad is _fail else 0.03)
    assert ext.run_status() == [(ce.EXTEND_PURPOSE, "failed")]

    ext.prompts.clear()
    third = ext.dir / "third.json"
    ext.replies = [lambda refs: _by_label({"s2": refs})]
    res = ext.run(base=ext.out, out=third)
    assert res.exit_code == 0, res.output
    (prompt,) = ext.prompts
    assert [x for x in _data_lines(prompt) if x.startswith("n")] == [
        f"n{k} | service | Service {k + 3}" for k in (1, 2, 3)
    ]
    assert ext.doc(third)["services"]["Cal"] == ids[3:6]
    assert ext.doc(third)["considered"] == ids


def test_interrupted_run_keeps_the_paid_batches(ext: _Ext, monkeypatch) -> None:
    monkeypatch.setattr(ce, "BATCH_ITEMS", 1)
    ids = ext.write(_rows(2))
    ext.write_base(services={"Testing": []}, sectors={})

    def stop(refs: list[str]) -> object:
        raise RuntimeError("stop")

    ext.replies = [_all_s1, stop]
    assert ext.run().exit_code != 0
    assert ext.doc()["considered"] == ids[:1]
    assert ext.run_status() == [(ce.EXTEND_PURPOSE, "failed")]


# --- point 7: estimate and budget ----------------------------------------------------------------


def _estimate(res) -> float:  # noqa: ANN001
    line = next(x for x in res.stdout.splitlines() if x.startswith("estimate:"))
    return float(line.split("up to ")[1].split(" USD")[0])


def test_estimate_covers_every_batch_and_refuses_before_any_call(ext: _Ext, monkeypatch) -> None:
    ids = ext.write(_rows(6))
    ext.write_base(services={"Testing": []}, sectors={})
    one = _estimate(ext.run("--max-usd", "0"))
    monkeypatch.setattr(ce, "BATCH_ITEMS", 2)
    res = ext.run("--max-usd", str(one * 2))
    assert len(ids) == 6 and _estimate(res) > one * 2.5
    assert res.exit_code == 2 and "exceeds --max-usd" in res.stderr
    assert ext.prompts == [] and _runs(ext.db) == 0 and not ext.out.exists()


def test_explicit_max_tokens_is_the_limit_of_each_batch(ext: _Ext, monkeypatch) -> None:
    monkeypatch.setattr(ce, "BATCH_ITEMS", 2)
    ext.write(_rows(3))
    ext.write_base(services={"Testing": []}, sectors={})
    res = ext.run("--max-tokens", "9000")
    assert res.exit_code == 0 and ext.limits == [9_000, 9_000]
    assert "warning" in res.stderr and "20080" in res.stderr


def test_nothing_left_to_ask_makes_no_call(ext: _Ext) -> None:
    ids = ext.write(_rows(2))
    ext.write_base(services={"Testing": ids}, sectors={}, families=FAMILIES)
    res = ext.run("--max-usd", "0")
    assert res.exit_code == 0, res.output
    assert ext.prompts == [] and _runs(ext.db) == 0
    doc = ext.doc()
    assert doc["services"] == {"Testing": ids} and doc["considered"] == ids
    assert doc["families"] == FAMILIES and doc["usd"] == 0
    assert _summary(res)["kept"] == "2" and _summary(res)["asked"] == "0"


def test_budget_refusal_mid_run_keeps_the_paid_batches(ext: _Ext, monkeypatch) -> None:
    monkeypatch.setattr(ce, "BATCH_ITEMS", 1)
    ids = ext.write(_rows(4))
    ext.write_base(services={"Testing": []}, sectors={})
    ext.cost = 0.6
    res = ext.run("--max-usd", "1.0")
    assert res.exit_code == 1 and "spend cap" in res.stderr  # CAP-701: exit 1, no failed calls
    assert len(ext.prompts) == 2 and ext.doc()["considered"] == ids[:2]
    assert _summary(res)["failed_calls"] == "0" and _summary(res)["not_done"] == "2"


# --- point 8: summary ----------------------------------------------------------------------------


def test_summary_line(ext: _Ext) -> None:
    ids = ext.write([*_rows(4), _row(1, "business_model", "Model A")])
    ext.write_base(services={"Testing": [ids[0]]}, sectors={"Energy": []}, considered=[ids[1]])
    ext.replies = [lambda refs: _by_label({"s1": ["n1"]})]
    ext.sector_replies = [lambda refs: _by_label({}, {"c1": ["n1"]})]
    res = ext.run()
    assert _summary(res) == {
        "kept": "2", "left_out": "0", "asked": "3", "assigned": "1", "without_label": "2",
        "partly": "0", "ambiguous": "0", "calls": "2", "failed_calls": "0", "usd": "0.0200",
    }  # fmt: skip


def test_summary_counts_a_half_considered_item_once(ext: _Ext) -> None:
    ext.write([*_rows(2), _row(1, "business_model", "Model A")])
    ext.write_base(services={"Testing": []}, sectors={"Energy": []})
    ext.replies, ext.sector_replies = [_fail], [lambda refs: _by_label({}, {"c1": ["n1"]})]
    got = _summary(ext.run())
    assert (got["asked"], got["assigned"], got["without_label"]) == ("3", "1", "1")
    assert (got["partly"], got["calls"], got["failed_calls"]) == ("2", "2", "1")
    assert float(got["usd"]) == pytest.approx(0.03)


def test_second_model_is_named_in_the_file(ext: _Ext) -> None:
    ext.write(_rows(1))
    ext.write_base(services={"Testing": []}, sectors={}, model="model-a")
    assert ext.run().exit_code == 0
    assert ext.doc()["model"] == "model-a, deepseek-v4-flash"


# --- point 9: refusals ---------------------------------------------------------------------------


def test_extend_refuses_families(ext: _Ext) -> None:
    ext.write(_rows(1))
    ext.write_base(services={"Testing": []}, sectors={})
    res = ext.run("--families")
    assert res.exit_code == 2 and "--extend cannot be combined" in res.stderr
    assert ext.prompts == [] and not ext.out.exists()


def test_extend_refuses_out_equal_to_base(ext: _Ext) -> None:
    ext.write(_rows(1))
    ext.write_base(services={"Testing": []}, sectors={})
    before = ext.base.read_bytes()
    link = ext.dir / "link.json"
    link.symlink_to(ext.base)
    for out in (ext.base, link):
        res = ext.run(out=out)
        assert res.exit_code == 2 and "--out" in res.stderr
    assert ext.base.read_bytes() == before and ext.prompts == []


@pytest.mark.parametrize(
    "raw",
    [
        None,
        b"{not json",
        b"\xff\xfe",
        b"[]",
        {"services": {"A": []}},
        {"services": {"A": []}, "sectors": []},
        {"services": {"A": "x"}, "sectors": {}},
        {"services": {"A": [1]}, "sectors": {}},
        {"services": {" ": []}, "sectors": {}},
        {"services": {"A b": [], "a  B": []}, "sectors": {}},
        {"services": {}, "sectors": {}},
        {"services": {"A": []}, "sectors": {}, "considered": "x"},
        {"services": {"A": []}, "sectors": {}, "considered": [1]},
        {"services": {"A": []}, "sectors": {}, "partly_considered": []},
        {"services": {"A": []}, "sectors": {}, "partly_considered": {"services": "x"}},
        {"services": {"A": []}, "sectors": {}, "partly_considered": {"other": []}},
        {"services": {"A": []}, "sectors": {}, "families": []},
        {"services": {"A": []}, "sectors": {}, "families": {"F": {"services": "A"}}},
        {"services": {"A": ["ITEM"], "B": ["ITEM"]}, "sectors": {}},
        {"services": {"A": ["MODEL"]}, "sectors": {}},
    ],
)
def test_malformed_base_is_refused(ext: _Ext, raw: object) -> None:
    ids = ext.write([_row(1, "service", "S"), _row(1, "business_model", "M"), *_rows(2)])
    if isinstance(raw, bytes):
        ext.base.write_bytes(raw)
    elif raw is not None:
        text = json.dumps(raw).replace("ITEM", ids[0]).replace("MODEL", ids[1])
        ext.base.write_text(text)
    res = ext.run()
    assert res.exit_code == 2 and "error: --extend" in res.stderr, res.output
    assert isinstance(res.exception, SystemExit)
    assert ext.prompts == [] and _runs(ext.db) == 0 and not ext.out.exists()


@pytest.mark.parametrize(
    ("model", "message"),
    [("deepseek-v4-flash", "deepseek/deepseek-v4-flash"), ("alias1", "non-Anthropic")],
)
def test_extend_applies_the_provider_checks(
    ext: _Ext, monkeypatch, model: str, message: str
) -> None:
    monkeypatch.setenv("DM_EXTRACTOR_MODEL", model)
    monkeypatch.setenv("DM_MODEL_FAMILIES", "alias1=anthropic")
    ext.write(_rows(1))
    ext.write_base(services={"Testing": []}, sectors={})
    res = ext.run()
    assert res.exit_code == 2 and message in res.stderr
    assert ext.prompts == [] and not ext.out.exists()


# --- capability-map reads the extended file ------------------------------------------------------


def test_capability_map_accepts_the_extended_file(ext: _Ext) -> None:
    ext.write(_rows(3))
    ext.write_base(services={"Unused": [], "Testing": []}, sectors={"Gone": []}, families=FAMILIES)
    assert ext.run().exit_code == 0
    assert ext.doc()["services"]["Unused"], "s1 is the first label"
    assert ext.doc()["services"]["Testing"] == [] and ext.doc()["considered"]
    (ext.dir / "export.jsonl").write_text("")
    args = ["capability-map", "--items", str(ext.items), "--taxonomy", str(ext.out)]
    args += ["--export", str(ext.dir / "export.jsonl"), "--out", str(ext.dir / "map")]
    res = CliRunner().invoke(cli.app, args)
    assert res.exit_code == 0, res.output
    page = (ext.dir / "map" / "capability-map.html").read_text()
    assert "Unused" in page and "Gone" not in page


# --- TAX-699: one call per kind ------------------------------------------------------------------


def test_service_call_has_only_services_and_sector_call_all_items(ext: _Ext) -> None:
    ids = ext.write([_row(1, "business_model", "Model A"), *_rows(2)])
    ext.write_base(services={"Testing": []}, sectors={"Energy": []})
    ext.sector_replies = [lambda refs: _by_label({}, {"c1": ["n1", "n3"]})]
    res = ext.run()
    assert res.exit_code == 0, res.output
    service, sector = ext.prompts
    assert _data_lines(service) == [
        "s1 | service | Testing", "n1 | service | Service 1", "n2 | service | Service 2",
    ]  # fmt: skip
    assert "sector" not in service.lower() and "Energy" not in service and "Model A" not in service
    assert _data_lines(sector) == [
        "c1 | sector | Energy", "n1 | business_model | Model A",
        "n2 | service | Service 1", "n3 | service | Service 2",
    ]  # fmt: skip
    assert "Testing" not in sector
    doc = ext.doc()
    assert doc["services"] == {"Testing": ids[1:]}  # refs are those of the own call
    assert doc["sectors"] == {"Energy": [ids[0], ids[2]]}
    assert doc["considered"] == ids
    assert doc["partly_considered"] == {"services": [], "sectors": []}


def test_batch_without_services_makes_only_the_sector_call(ext: _Ext) -> None:
    ids = ext.write([_row(1, "business_model", "Model A")])
    ext.write_base(services={"Testing": []}, sectors={"Energy": []})
    res = ext.run()
    assert res.exit_code == 0 and len(ext.prompts) == 1 and "1 calls" in res.stdout
    assert ext.doc()["considered"] == ids


@pytest.mark.parametrize("failed", ["services", "sectors"])
def test_half_accepted_batch_resumes_with_the_missing_call_only(ext: _Ext, failed: str) -> None:
    ids = ext.write([*_rows(2), _row(1, "business_model", "Model A")])
    ext.write_base(services={"Testing": []}, sectors={"Energy": []})
    label = {"services": _all_s1, "sectors": lambda refs: _by_label({}, {"c1": ["n1"]})}
    ext.replies = [_fail if failed == "services" else label["services"]]
    ext.sector_replies = [_fail if failed == "sectors" else label["sectors"]]
    assert ext.run().exit_code == 2
    doc = ext.doc()
    half = "sectors" if failed == "services" else "services"
    assert doc["partly_considered"] == {"services": [], "sectors": [], half: ids[:2]}
    # the other kind of item concerns the sector call only
    assert doc["considered"] == ([ids[2]] if failed == "services" else [])
    assert doc[half] == ({"Energy": [ids[0]]} if half == "sectors" else {"Testing": ids[:2]})

    ext.prompts.clear()
    ext.replies, ext.sector_replies = [_all_s1], [label["sectors"]]
    third = ext.dir / "third.json"
    res = ext.run(base=ext.out, out=third)
    assert res.exit_code == 0, res.output
    assert ext.asked() == ([2] if failed == "services" else [3])
    doc = ext.doc(third)
    assert doc["considered"] == ids and doc["partly_considered"] == {"services": [], "sectors": []}
    assert doc["services"] == {"Testing": ids[:2]} and doc["sectors"] == {"Energy": [ids[0]]}


def test_accepted_half_is_on_disk_before_the_next_call(ext: _Ext) -> None:
    ids = ext.write(_rows(1))
    ext.write_base(services={"Testing": []}, sectors={"Energy": []})

    def stop(refs: list[str]) -> object:
        raise RuntimeError("stop")

    ext.sector_replies = [stop]
    assert ext.run().exit_code != 0
    assert ext.doc()["services"] == {"Testing": ids} and ext.doc()["considered"] == []
    assert ext.doc()["partly_considered"] == {"services": ids, "sectors": []}


def test_old_base_counts_an_assigned_item_as_fully_considered(ext: _Ext) -> None:
    ids = ext.write(_rows(3))
    ext.write_base(services={"Testing": []}, sectors={"Energy": [ids[0]]}, considered=[ids[1]])
    assert ext.run().exit_code == 0
    assert ext.asked() == [1, 1] and ext.doc()["considered"] == ids


def test_estimate_and_cap_count_both_calls(ext: _Ext) -> None:
    ext.write(_rows(2))
    ext.write_base(services={"Testing": []}, sectors={})
    one = _estimate(ext.run("--max-usd", "0"))
    ext.write_base(services={"Testing": []}, sectors={"Energy": []})
    res = ext.run("--max-usd", str(one * 1.5))
    assert res.exit_code == 2 and _estimate(res) > one * 1.9
    assert "2 items in 1 batches, 2 calls" in res.stdout and ext.prompts == []


# --- TAX-699: refused answers are kept and re-checked ----------------------------------------------


def _refused(ext: _Ext) -> tuple[list[str], list[Path]]:
    """A run whose two calls are refused for two ambiguous items and an unknown sector label."""
    ids = ext.write([*_rows(60), _row(1, "business_model", "Model A")])
    ext.write_base(services={"Testing": [], "Cal": []}, sectors={"Energy": []})
    ext.replies = [lambda refs: _by_label({"s1": refs, "s2": ["n1", "n2"]})]
    ext.sector_replies = [lambda refs: _by_label({}, {"c7": ["n1"]})]
    res = ext.run()
    assert res.exit_code == 2
    saved = sorted(ext.out.parent.glob("tax.rejected-*.json"))
    assert len(saved) == 2 and all(str(p) in res.stderr for p in saved)
    return ids, saved


def test_refused_answers_are_saved_per_batch_and_call(ext: _Ext) -> None:
    ids, saved = _refused(ext)
    assert [p.name for p in saved] == [
        "tax.rejected-1-b1-sectors.json", "tax.rejected-1-b1-services.json",
    ]  # fmt: skip
    raw = ext.doc(saved[1])
    assert raw["call"] == "services" and raw["item_ids"] == ids[:60]
    assert raw["labels"] == ["Testing", "Cal"] and raw["usd"] == 0.01
    assert raw["extend_prompt_version"] == ce.EXTEND_PROMPT_VERSION and raw["reasoning"] is None


def test_failed_call_without_an_answer_saves_nothing(ext: _Ext) -> None:
    ext.write(_rows(1))
    ext.write_base(services={"Testing": []}, sectors={})
    ext.replies = [_fail]
    assert ext.run().exit_code == 2
    assert list(ext.out.parent.glob("*.rejected-*")) == []


def test_refused_answer_is_rechecked_without_a_call(ext: _Ext, monkeypatch) -> None:
    ids, saved = _refused(ext)
    calls, runs, third = len(ext.prompts), _runs(ext.db), ext.dir / "third.json"
    monkeypatch.delenv("DM_EXTRACTOR_MODEL")  # no model is needed
    again = ext.run("--from-raw", str(saved[1]), base=ext.out, out=third)
    assert again.exit_code == 2 and "more than one" in again.stderr and not third.exists()

    monkeypatch.setattr(cm, "MAX_AMBIGUOUS_SHARE", 0.05)  # a rule changed since
    res = ext.run("--from-raw", str(saved[1]), base=ext.out, out=third)
    assert res.exit_code == 0, res.output
    doc = ext.doc(third)
    assert doc["services"] == {"Testing": ids[2:60], "Cal": []} and doc["usd"] == 0
    assert doc["partly_considered"] == {"services": ids[:60], "sectors": []}
    assert doc["considered"] == [] and doc["service_items_ambiguous"] == 2
    assert _summary(res)["usd"] == "0.0000" and _summary(res)["calls"] == "0"
    assert len(ext.prompts) == calls and _runs(ext.db) == runs

    twice = ext.run("--from-raw", str(saved[1]), base=third, out=ext.dir / "fourth.json")
    assert twice.exit_code == 2 and "already" in twice.stderr


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"extend_prompt_version": "v1"}, "prompt version"),
        ({"call": "other"}, "not a saved"),
        ({"call": ["services"]}, "not a saved"),
        ({"labels": ["Cal", "Testing"]}, "labels"),
        ({"item_ids": ["e9-00000000"]}, "items"),
        ({"item_ids": "x"}, "item_ids"),
        ({"item_ids": []}, "item_ids"),
        ({"model": None}, "model"),
    ],
)
def test_recheck_refuses_a_file_that_does_not_fit(
    ext: _Ext, change: dict[str, object], message: str
) -> None:
    _, saved = _refused(ext)
    saved[1].write_text(json.dumps({**ext.doc(saved[1]), **change}))
    third = ext.dir / "third.json"
    res = ext.run("--from-raw", str(saved[1]), base=ext.out, out=third)
    assert res.exit_code == 2 and message in res.stderr, res.output
    assert isinstance(res.exception, SystemExit) and not third.exists()


def test_recheck_refuses_to_overwrite_its_input(ext: _Ext) -> None:
    _, saved = _refused(ext)
    res = ext.run("--from-raw", str(saved[1]), base=ext.out, out=saved[1])
    assert res.exit_code == 2 and "--out" in res.stderr


# --- TAX-699: reasoning ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("args", "value"),
    [([], None), (["--reasoning", "on"], "on"), (["--reasoning", "off"], "off")],
)
def test_reasoning_reaches_the_client(ext: _Ext, args: list[str], value: str | None) -> None:
    ext.write(_rows(1))
    ext.write_base(services={"Testing": []}, sectors={})
    res = ext.run(*args)
    assert res.exit_code == 0, res.output
    assert ext.reasoning == [value] and ext.doc()["extend_reasoning"] == value
    assert f"reasoning {value or 'model default'}" in res.stdout


def test_reasoning_is_refused_for_an_unsupported_provider(ext: _Ext, monkeypatch) -> None:
    monkeypatch.setenv("DM_EXTRACTOR_MODEL", "gateway/deepseek-v4-flash")
    ext.write(_rows(1))
    ext.write_base(services={"Testing": []}, sectors={})
    res = ext.run("--reasoning", "off")
    assert res.exit_code == 2 and "--reasoning" in res.stderr and "gateway" in res.stderr
    assert ext.prompts == [] and _runs(ext.db) == 0 and not ext.out.exists()


def test_reasoning_needs_a_live_extend_run(ext: _Ext) -> None:
    ext.write(_rows(1))
    ext.write_base(services={"Testing": []}, sectors={})
    args = ["capability-taxonomy", "--scope", str(EXAMPLE_SCOPE), "--items", str(ext.items)]
    args += ["--out", str(ext.out), "--reasoning", "off"]
    for extra in ([], ["--extend", str(ext.base), "--from-raw", "x.json"]):
        res = CliRunner().invoke(cli.app, [*args, *extra])
        assert res.exit_code == 2 and "--reasoning" in res.stderr
    assert ext.prompts == [] and not ext.out.exists()


@pytest.mark.parametrize("mode", ["new", "extend", "fill-gaps"])
def test_items_of_an_excluded_domain_are_refused(ext: _Ext, mode: str) -> None:
    """SITE-710: every mode that sends item text; the pack excludes ``barred.example``."""
    ext.write([*_rows(1), {**_row(2, "service", "B"), "url": "https://barred.example/x"}])
    ext.write_base(services={"Testing": []}, sectors={})
    args = ["capability-taxonomy", "--scope", str(EXAMPLE_SCOPE), "--items", str(ext.items)]
    args += ["--out", str(ext.out)]
    res = CliRunner().invoke(cli.app, args + ([] if mode == "new" else [f"--{mode}", str(ext.base)]))
    assert res.exit_code == 2 and "1 item(s)" in res.stderr and "site-purge" in res.stderr
    assert ext.prompts == [] and ext.run_status() == [] and not ext.out.exists()
