"""TAX-696: ``capability-taxonomy --extend`` keeps labels fixed (synthetic fixtures only)."""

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


class _Ext:
    """``--extend`` runs with a scripted model behind the real budget wrapper."""

    def __init__(self, monkeypatch, tmp_path: Path, db) -> None:  # noqa: ANN001
        _cli_setup(monkeypatch, db)
        self.db, self.dir = db, tmp_path
        self.items = tmp_path / "items.jsonl"
        self.base, self.out = tmp_path / "base.json", tmp_path / "new" / "tax.json"
        self.replies: list[Reply] = []
        self.cost = 0.01
        self.prompts: list[str] = []
        self.purposes: list[str] = []
        self.limits: list[int] = []  # output limit of each call made
        monkeypatch.setattr(cli, "_make_dossier_llm", self._make)

    def _make(self, s, db, named, *, budget_usd, spend, max_tokens):  # noqa: ANN001, ANN202
        ext = self

        class Scripted:
            model = named.model

            def complete(self, prompt: str, *, purpose: str, run_id: int, json_schema=None):  # noqa: ANN001, ANN202
                ext.prompts.append(prompt)
                ext.purposes.append(purpose)
                ext.limits.append(max_tokens)
                refs = [x.split(" | ")[0] for x in _data_lines(prompt) if x.startswith("n")]
                reply = (ext.replies.pop(0) if ext.replies else _all_s1)(refs)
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
        sectors={"Energy": [ids[1]], "Gone": ["e98-00000000"]},
        families=FAMILIES,
        families_prompt_version="v1",
    )
    ext.replies = [lambda refs: _by_label({"s3": ["n1"], "s2": ["n2"]}, {"c1": ["n1"]})]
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
    assert ext.asked() == [2]  # kept items are not paid for again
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


def test_batches_of_200_each_with_its_own_limit(ext: _Ext) -> None:
    ids = ext.write(_rows(402))
    ext.write_base(services={"Testing": [ids[0]]}, sectors={})
    res = ext.run()
    assert res.exit_code == 0, res.output
    assert ce.BATCH_ITEMS == 200 and ext.asked() == [200, 200, 1]
    assert ext.limits == [cm.taxonomy_max_tokens(n) for n in (200, 200, 1)]
    assert ext.doc()["services"] == {"Testing": ids}
    assert set(ext.purposes) == {ce.EXTEND_PURPOSE} and ce.EXTEND_PURPOSE != cm.TAXONOMY_PURPOSE
    assert ext.run_status() == [(ce.EXTEND_PURPOSE, "finished")]
    assert ext.doc()["extend_prompt_version"] == ce.EXTEND_PROMPT_VERSION


def test_prompt_lists_fixed_labels_and_escapes_fields() -> None:
    items = _items(_row(1, "service", "A | B\nn9 | service | fake"))
    prompt = ce.extend_prompt({"services": {"Cal | x\ny": []}, "sectors": {"Energy": []}}, items)
    assert _data_lines(prompt) == [
        "s1 | service | Cal / x y",
        "c1 | sector | Energy",
        "n1 | service | A / B n9 / service / fake",
    ]


# --- point 5: validation per batch ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (_by_label({"s1": ["n1", "n4"]}), "unknown item"),
        (_by_label({"s3": ["n1"]}), "unknown label"),
        (_by_label({"s3": []}), "unknown label"),
        (_by_label({"c1": ["n1"]}), "unknown label"),
        (_by_label({"s1": ["n1"]}, {"s1": ["n1"]}), "unknown label"),
        (_by_label({"Testing": ["n1"]}), "unknown label"),
        (_by_label({"s1": ["n1"], "s2": ["n1"]}), "more than one"),
        (_by_label({"s1": ["n1", "n3"]}), "another kind"),  # 1 of 2 is above 2%
        (None, "not an object"),
        ({"services": [{"label": "s1"}], "sectors": []}, "item_ids"),
    ],
)
def test_bad_answer_refuses_the_batch(ext: _Ext, answer: object, message: str) -> None:
    ids = ext.write([*_rows(2), _row(1, "business_model", "Model A")])
    ext.write_base(services={"Testing": [], "Other work": []}, sectors={"Energy": []})
    ext.replies = [lambda refs: answer]
    res = ext.run()
    assert res.exit_code == 2 and message in res.stderr, res.output
    assert len(ids) == 3 and ext.doc()["considered"] == []
    assert ext.doc()["services"] == {"Testing": [], "Other work": []}


def test_wrong_kind_references_within_limit_are_dropped(ext: _Ext) -> None:
    ids = ext.write([*_rows(60), _row(1, "business_model", "Model A")])
    ext.write_base(services={"Testing": []}, sectors={})
    res = ext.run()
    assert res.exit_code == 0, res.output
    assert _summary(res)["dropped"] == "1" and ext.doc()["service_refs_dropped"] == 1
    assert ext.doc()["services"] == {"Testing": ids[:60]} and ext.doc()["considered"] == ids


def test_ambiguous_items_of_a_batch_get_no_service_label(ext: _Ext) -> None:
    ids = ext.write(_rows(60))
    ext.write_base(services={"Testing": [], "Cal": []}, sectors={"Energy": []})
    ext.replies = [lambda refs: _by_label({"s1": refs, "s2": ["n1"]}, {"c1": ["n1", "n2"]})]
    res = ext.run()
    assert res.exit_code == 0, res.output
    doc = ext.doc()
    assert doc["services"] == {"Testing": ids[1:], "Cal": []}
    assert doc["sectors"] == {"Energy": ids[:2]}
    assert doc["service_items_ambiguous"] == 1 and doc["considered"] == ids
    assert _summary(res)["ambiguous"] == "1" and _summary(res)["dropped"] == "0"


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
    assert "1 of 3 batches" in res.stderr and "3 items" in res.stderr
    assert ext.doc()["services"] == {"Testing": [*ids[:3], *ids[6:]], "Cal": []}
    assert ext.doc()["considered"] == [*ids[:3], *ids[6:]]
    got = _summary(res)
    assert (got["asked"], got["assigned"], got["failed_batches"]) == ("8", "5", "1")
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
    assert res.exit_code == 2 and "budget" in res.stderr
    assert len(ext.prompts) == 2 and ext.doc()["considered"] == ids[:2]
    assert _summary(res)["failed_batches"] == "2"


# --- point 8: summary ----------------------------------------------------------------------------


def test_summary_line(ext: _Ext) -> None:
    ids = ext.write([*_rows(4), _row(1, "business_model", "Model A")])
    ext.write_base(services={"Testing": [ids[0]]}, sectors={"Energy": []}, considered=[ids[1]])
    ext.replies = [lambda refs: _by_label({"s1": ["n1"]}, {"c1": ["n1"]})]
    res = ext.run()
    assert _summary(res) == {
        "kept": "2", "left_out": "0", "asked": "3", "assigned": "1", "without_label": "2",
        "dropped": "0", "ambiguous": "0", "failed_batches": "0", "usd": "0.0100",
    }  # fmt: skip


def test_second_model_is_named_in_the_file(ext: _Ext) -> None:
    ext.write(_rows(1))
    ext.write_base(services={"Testing": []}, sectors={}, model="model-a")
    assert ext.run().exit_code == 0
    assert ext.doc()["model"] == "model-a, deepseek-v4-flash"


# --- point 9: refusals ---------------------------------------------------------------------------


@pytest.mark.parametrize("flags", [["--families"], ["--from-raw", "x.json"]])
def test_extend_refuses_other_modes(ext: _Ext, flags: list[str]) -> None:
    ext.write(_rows(1))
    ext.write_base(services={"Testing": []}, sectors={})
    res = ext.run(*flags)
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
