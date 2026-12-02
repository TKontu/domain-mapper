"""Tests for FE-11 ``landscape market`` (static market page); offline, tmp_path only."""

from __future__ import annotations

import json
import re
import shutil
from html import escape, unescape
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from app import cli
from core.brief_store import RELATIONS

EXAMPLE_SCOPE = Path(__file__).resolve().parent.parent / "scopes" / "_example"
HOSTILE = "<script>alert('x')</script>"
CT = "certified_translation"
AG, FN = "agency", "freelancer_network"
SECTIONS = ["population", "providers", "coverage", "countries", "gaps", "not-computed", "limits"]
LAYERS = {"XA": ["home", "region", "global"], "XB": ["region", "global"], "XZ": ["global"]}
COLUMNS = ["Home market", "Region", "Global", "no known presence", "all"]


def _score(entity: object, segments: list[str], /, *countries: str, **kw: object) -> dict[str, Any]:
    found = {layer for c in countries for layer in LAYERS[c]}
    layers = [layer for layer in LAYERS["XA"] if layer in found]
    return {
        "entity_id": entity,
        "segments": segments,
        "layers": layers,
        "countries": sorted(countries),
        **kw,
    }


def _offer(entity: object, *items: tuple[str, str], brief: object = 1) -> dict[str, Any]:
    return {
        "entity_id": entity,
        "brief_id": brief,
        "offerings": [{"offering_id": o, "relation": r, "label": HOSTILE} for o, r in items],
    }


def _pack(tmp_path: Path, offerings: list[str] | None = None, **scope_kw: object) -> Path:
    """Copy the example pack with other offerings (``[]``: none) and scope keys."""
    scope = tmp_path / "pack"
    shutil.copytree(EXAMPLE_SCOPE, scope)
    if offerings is not None:
        path = scope / "rubric.yaml"
        rubric = yaml.safe_load(path.read_text(encoding="utf-8"))
        for topic in rubric["topics"]:
            for criterion in topic["criteria"]:
                criterion.pop("requires", None)
        rubric["offerings"] = [{"id": o, "label": f"L-{o}", "definition": "d"} for o in offerings]
        path.write_text(yaml.safe_dump(rubric, sort_keys=False), encoding="utf-8")
    path = scope / "scope.yaml"
    data = {**yaml.safe_load(path.read_text(encoding="utf-8")), **scope_kw}
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return scope


Lines = list[dict[str, Any]] | str


def _text(lines: Lines) -> str:
    return lines if isinstance(lines, str) else "".join(json.dumps(x) + "\n" for x in lines)


def _run(tmp_path: Path, scores: Lines, offerings: Lines, scope: Path = EXAMPLE_SCOPE):
    (tmp_path / "s.jsonl").write_text(_text(scores), encoding="utf-8")
    (tmp_path / "o.jsonl").write_text(_text(offerings), encoding="utf-8")
    return _invoke(tmp_path, scope=scope)


def _invoke(tmp_path: Path, **paths: Path):
    args = {
        "scope": EXAMPLE_SCOPE,
        "scores": tmp_path / "s.jsonl",
        "offerings": tmp_path / "o.jsonl",
        "out": tmp_path / "m.html",
        **paths,
    }
    flags = [part for key, value in args.items() for part in (f"--{key}", str(value))]
    return CliRunner().invoke(cli.app, ["market", *flags])


def _page(tmp_path: Path, scores: Lines, offerings: Lines, scope: Path = EXAMPLE_SCOPE) -> str:
    result = _run(tmp_path, scores, offerings, scope)
    assert result.exit_code == 0, result.output
    return (tmp_path / "m.html").read_text(encoding="utf-8")


def _section(page: str, name: str) -> str:
    return re.findall(rf'<section id="{name}">.*?</section>', page, flags=re.S)[0]


def _plain(html: str) -> str:
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", html)).split())


def _tables(html: str) -> list[dict[str, dict[str, str]]]:
    """Return each table as ``{row header: {column header: cell text}}``."""
    tables = []
    for table in re.findall(r"<table.*?</table>", html, flags=re.S):
        head, *rows = re.findall(r"<tr.*?</tr>", table, flags=re.S)
        columns = [_plain(c) for c in re.findall(r"<th.*?</th>", head, flags=re.S)][1:]
        parsed = {}
        for row in rows:
            name, *cells = (_plain(c) for c in re.findall(r"<t[hd].*?</t[hd]>", row, flags=re.S))
            parsed[name] = dict(zip(columns, cells, strict=True))
        tables.append(parsed)
    return tables


def _population(page: str) -> dict[str, int]:
    found = re.findall(r'data-figure="([^"]+)">(\d+)<', _section(page, "population"))
    return {name: int(value) for name, value in found}


def test_sections_in_order_and_self_contained(tmp_path) -> None:
    page = _page(tmp_path, [_score(1, [AG], "XA")], [_offer(1, (CT, "self_delivered"))])
    assert re.findall(r'<section id="([^"]+)"', page) == SECTIONS
    for forbidden in ("<script", "<link", "src=", "href=", "http"):
        assert forbidden not in page


def test_population_counts(tmp_path) -> None:
    scores = [
        _score(1, [AG], "XA"),
        _score(2, [AG, FN]),
        _score(3, [], "XA"),
        _score(4, [FN], "XB"),
        _score(5, [AG], "XB"),
    ]
    offerings = [
        _offer(1, (CT, "self_delivered"), ("unmapped", "self_delivered"), ("gone", "resold")),
        _offer(2, brief=None),
        _offer(3, (CT, "self_delivered"), ("gone", "resold")),
        _offer(4),
        _offer(98, ("gone", "resold")),
        _offer(99, brief=None),
    ]
    assert _population(_page(tmp_path, scores, offerings)) == {
        "lines": 5,
        "providers": 4,
        "without-segment": 1,
        "with-presence": 3,
        "inventoried": 2,
        "left-out-items": 2,
        "scores-only": 1,
        "offerings-only": 2,
    }


def test_providers_nested_layers_and_several_segments(tmp_path) -> None:
    scores = [
        _score(1, [AG], "XA"),
        _score(2, [AG, FN], "XB"),
        _score(3, [FN], "XZ"),
        _score(4, [FN]),
        _score(5, [], "XA"),
    ]
    section = _section(_page(tmp_path, scores, []), "providers")
    (table,) = _tables(section)
    assert list(table) == ["Agencies", "Freelancer networks", "all segments"]
    assert list(table["Agencies"]) == COLUMNS
    assert list(table["Agencies"].values()) == ["1", "2", "2", "0", "2"]
    assert list(table["Freelancer networks"].values()) == ["0", "1", "2", "1", "3"]
    assert list(table["all segments"].values()) == ["1", "2", "3", "1", "4"]
    assert "do not add up" in section


def test_presence_outside_every_layer_is_its_own_column(tmp_path) -> None:
    layer = {"id": "home", "countries": ["XA"], "discovery_target": "exhaustive"}
    scope = _pack(tmp_path, layers=[{**layer, "rubric_depth": "full"}])
    scores = [_score(1, [AG], "XZ", layers=[]), _score(2, [AG]), _score(3, [AG], "XA")]
    scores[2]["layers"] = ["home"]
    (table,) = _tables(_section(_page(tmp_path, scores, [], scope), "providers"))
    assert table["all segments"] == {
        "home": "1",
        "present outside every layer": "1",
        "no known presence": "1",
        "all": "3",
    }


def test_coverage_is_over_inventoried_providers_only(tmp_path) -> None:
    scores = [
        _score(1, [AG], "XA"),
        _score(2, [AG, FN], "XB"),
        _score(3, [AG], "XB"),
        _score(4, [FN]),
        _score(5, [], "XA"),
    ]
    offerings = [
        _offer(1, (CT, "resold"), (CT, "self_delivered"), (CT, "self_delivered")),
        _offer(2, (CT, "mentioned_only")),
        _offer(3, brief=None),
        _offer(5, (CT, "self_delivered")),
    ]
    section = _section(_page(tmp_path, scores, offerings), "coverage")
    everything, agency, network = _tables(section)
    row = "Certified translation"
    assert list(everything) == [row]
    assert list(everything[row]) == COLUMNS
    assert list(everything[row].values()) == ["1 / 1", "1 / 2", "1 / 2", "no data", "1 / 2"]
    assert list(agency[row].values()) == ["1 / 1", "1 / 2", "1 / 2", "no data", "1 / 2"]
    assert list(network[row].values()) == ["no data", "0 / 1", "0 / 1", "no data", "0 / 1"]
    assert re.findall(r"<h3>(.*?)</h3>", section) == [
        "all segments",
        "Agencies",
        "Freelancer networks",
    ]


@pytest.mark.parametrize("relation", RELATIONS)
def test_only_self_delivered_covers(tmp_path, relation) -> None:
    page = _page(tmp_path, [_score(1, [AG], "XA")], [_offer(1, (CT, relation))])
    table = _tables(_section(page, "coverage"))[0]
    covered = relation == "self_delivered"
    assert table["Certified translation"]["all"] == f"{int(covered)} / 1"
    gap = _tables(_section(page, "gaps"))[0]["all segments"]["all"]
    assert ("Certified translation" in gap) is not covered
    assert ("other relation: 1" in gap) is not covered


def test_countries_heatmap_sorted_shaded_with_text(tmp_path) -> None:
    scores = [
        _score(1, [AG], "XB", "XA"),
        _score(2, [AG], "XB"),
        _score(3, [AG], "XZ"),
        _score(4, [], layers=["region", "global"], countries=["XC"]),
    ]
    section = _section(
        _page(tmp_path, scores, [_offer(1, (CT, "self_delivered")), _offer(2)]), "countries"
    )
    (table,) = _tables(section)
    assert table == {"Certified translation": {"XA": "1 / 1", "XB": "1 / 2", "XZ": "no data"}}
    cells = re.findall(r"<td.*?</td>", section, flags=re.S)
    shades = [re.findall(r"background:([^\"]+)", c) for c in cells]
    assert shades[0] and shades[1] and shades[0] != shades[1]
    assert not shades[2] and "hatched" in cells[2]


def test_gap_none_and_no_data_are_distinct(tmp_path) -> None:
    scope = _pack(tmp_path, ["b", "a"])
    scores = [_score(1, [AG], "XA"), _score(2, [AG], "XB"), _score(3, [FN], "XB")]
    offerings = [
        _offer(1, ("a", "self_delivered"), ("b", "resold")),
        _offer(2, ("b", "self_delivered")),
    ]
    section = _section(_page(tmp_path, scores, offerings, scope), "gaps")
    (table,) = _tables(section)
    assert list(table) == ["Agencies", "Freelancer networks", "all segments"]
    assert table["Agencies"]["Home market"] == "L-b (other relation: 1) not inventoried: 0 of 1"
    assert table["Agencies"]["Region"] == "none not inventoried: 0 of 2"
    assert table["Freelancer networks"]["Region"] == "no data not inventoried: 1 of 1"
    assert table["Freelancer networks"]["Home market"] == "no data not inventoried: 0 of 0"
    assert table["all segments"]["Region"] == "none not inventoried: 1 of 3"
    assert "no inventoried provider is recorded as delivering it" in _plain(section)


def test_gap_lists_capabilities_in_pack_order(tmp_path) -> None:
    scope = _pack(tmp_path, ["b", "a"])
    page = _page(tmp_path, [_score(1, [AG])], [_offer(1)], scope)
    cell = _tables(_section(page, "gaps"))[0]["all segments"]["no known presence"]
    assert cell == ("L-b (other relation: 0) L-a (other relation: 0) not inventoried: 0 of 1")


def test_not_computed_and_limits(tmp_path) -> None:
    page = _page(tmp_path, [], [])
    missing = _plain(_section(page, "not-computed"))
    assert "Certification share" in missing and "does not declare which" in missing
    assert "Group concentration" in missing and "group_id" in missing
    assert not re.search(r"\d", missing)
    limits = _plain(_section(page, "limits"))
    for text in ("automated", "not absence", "literal place names", "not of the market"):
        assert text in limits
    targets = re.findall(r'data-layer="([^"]+)">([^<]+)<', _section(page, "limits"))
    assert targets == [("region", "Region: near_exhaustive"), ("global", "Global: notable")]


def test_empty_input_is_no_data_and_not_a_gap(tmp_path) -> None:
    page = _page(tmp_path, "", "\n")
    assert set(_population(page).values()) == {0}
    assert set(_tables(_section(page, "coverage"))[0]["Certified translation"].values()) == {
        "no data"
    }
    assert "No provider has a known country" in _section(page, "countries")
    assert "other relation:" not in _section(page, "gaps")


def test_hostile_pack_text_is_escaped(tmp_path) -> None:
    layer = {"id": HOSTILE, "label": HOSTILE, "countries": ["*"], "discovery_target": "notable"}
    scope = _pack(tmp_path, id=HOSTILE, version=HOSTILE, layers=[{**layer, "rubric_depth": "core"}])
    for name, key in (("scope.yaml", "segments"), ("rubric.yaml", "offerings")):
        data = yaml.safe_load((scope / name).read_text(encoding="utf-8"))
        for entry in data[key]:
            entry.update(label=HOSTILE, definition=f'"{HOSTILE}')
        (scope / name).write_text(yaml.safe_dump(data), encoding="utf-8")
    scores = [_score(1, [AG], "XA", layers=[HOSTILE])]
    page = _page(tmp_path, scores, [_offer(1, (HOSTILE, "resold"))], scope)
    assert "<script" not in page
    assert escape(HOSTILE, quote=True) in page


def test_input_labels_never_reach_the_page(tmp_path) -> None:
    page = _page(tmp_path, [_score(1, [AG], "XA", extra=HOSTILE)], [_offer(1, (HOSTILE, "resold"))])
    assert "alert(" not in page


def test_equal_input_gives_identical_bytes(tmp_path) -> None:
    scores = [_score(1, [FN, AG], "XB", "XA"), _score(2, [AG], "XZ")]
    offerings = [_offer(2, (CT, "self_delivered")), _offer(1)]
    first = _page(tmp_path, scores, offerings)
    assert _page(tmp_path, scores, offerings) == first
    assert _page(tmp_path, scores[::-1], offerings[::-1]) == first


def _assert_failed(tmp_path: Path, result, code: int, message: str) -> None:
    assert result.exit_code == code, result.output
    assert result.stderr.startswith("error: ")
    assert len(result.stderr.splitlines()) == 1
    assert message in result.stderr
    assert (tmp_path / "m.html").read_text(encoding="utf-8") == "old"
    assert not (tmp_path / "m.html.tmp").exists()


def _without(key: str) -> dict[str, Any]:
    return {k: v for k, v in _score(2, [AG], "XA").items() if k != key}


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ('{"entity_id": 2', "s.jsonl"),
        ("[1]", "not a JSON object"),
        (_without("entity_id"), "'entity_id'"),
        (_without("segments"), "'segments'"),
        (_without("layers"), "'layers'"),
        (_without("countries"), "'countries'"),
        (_score("2", [AG]), "'entity_id'"),
        (_score(True, [AG]), "'entity_id'"),
        (_score(2, [AG], segments=AG), "'segments'"),
        (_score(2, [AG], layers=None), "'layers'"),
        (_score(2, [AG], countries=[1]), "'countries'"),
        (_score(2, [AG], countries=[HOSTILE]), "country code"),
        (_score(2, ["no\nsuch"]), "unknown segment"),
        (_score(2, [AG], layers=["nowhere"], countries=["XA"]), "unknown layer"),
        (_score(2, [AG], layers=["global"]), "layers but no countries"),
        (_score(1, [AG]), "duplicate entity"),
    ],
)
def test_malformed_scores_line_exits_1(tmp_path, line, message) -> None:
    (tmp_path / "m.html").write_text("old", encoding="utf-8")
    bad = line if isinstance(line, str) else json.dumps(line)
    scores = _text([_score(1, [AG], "XA")]) + bad + "\n"
    _assert_failed(tmp_path, _run(tmp_path, scores, []), 1, message)


@pytest.mark.parametrize(
    ("line", "message"),
    [
        ("{", "o.jsonl"),
        ("[1]", "not a JSON object"),
        ({"entity_id": 2, "brief_id": 1}, "'offerings'"),
        ({"entity_id": 2, "offerings": []}, "'brief_id'"),
        ({"brief_id": 2, "offerings": []}, "'entity_id'"),
        ({"entity_id": 2, "brief_id": 1, "offerings": {}}, "'offerings'"),
        ({"entity_id": 2, "brief_id": 1, "offerings": ["x"]}, "'offerings'"),
        ({"entity_id": 2, "brief_id": 1, "offerings": [{"relation": "resold"}]}, "'offering_id'"),
        (_offer("2"), "'entity_id'"),
        (_offer(2, brief="x"), "'brief_id'"),
        (_offer(2, (CT, "no_such")), "unknown relation"),
        (_offer(2, (CT, "resold"), brief=None), "no brief"),
        (_offer(1), "duplicate entity"),
    ],
)
def test_malformed_offerings_line_exits_1(tmp_path, line, message) -> None:
    (tmp_path / "m.html").write_text("old", encoding="utf-8")
    bad = line if isinstance(line, str) else json.dumps(line)
    result = _run(tmp_path, [_score(1, [AG])], _text([_offer(1)]) + bad + "\n")
    _assert_failed(tmp_path, result, 1, message)


def test_setup_errors_exit_2(tmp_path) -> None:
    (tmp_path / "m.html").write_text("old", encoding="utf-8")
    (tmp_path / "bad").mkdir()
    for scope, message in (
        (tmp_path / "none", "scope directory not found"),
        (tmp_path / "bad", "scope.yaml"),
        (_pack(tmp_path, []), "declares no offerings"),
    ):
        _assert_failed(tmp_path, _run(tmp_path, [], [], scope), 2, message)
    for name in ("scores", "offerings"):
        result = _invoke(tmp_path, **{name: tmp_path / "gone"})
        _assert_failed(tmp_path, result, 2, "input file not found")


def test_unwritable_output_exits_2(tmp_path) -> None:
    _page(tmp_path, [], [])
    out = tmp_path / "missing" / "m.html"
    result = _invoke(tmp_path, out=out)
    assert result.exit_code == 2
    assert result.stderr.startswith("error: cannot write")
    assert not out.exists()


def test_market_reads_no_settings_or_database(tmp_path, monkeypatch) -> None:
    def forbidden(*args, **kwargs):
        raise AssertionError("market must stay offline")

    monkeypatch.setattr(cli, "load_settings", forbidden)
    monkeypatch.setattr(cli, "_open_engine", forbidden)
    _page(tmp_path, [_score(1, [AG])], [])
