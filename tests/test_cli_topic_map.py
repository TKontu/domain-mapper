"""CLI tests for ``landscape topic-map`` (COLUMNS-732)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from app.cli import app

runner = CliRunner()
EXAMPLE_PACK = Path(__file__).resolve().parents[1] / "scopes" / "_example"


def _write_jsonl(path: Path, rows: list[dict[str, object]]) -> None:
    path.write_text(
        "\n".join(json.dumps(r) for r in rows) + "\n",
        encoding="utf-8",
    )


def _sample_topics_json(path: Path) -> Path:
    topics = {
        "topics": [
            {
                "id": "iso_cert",
                "label": "ISO certification",
                "category": "quality",
                "category_label": "Quality & standards",
                "question": "Does the provider hold an accredited ISO certificate?",
            },
            {
                "id": "public_terms",
                "label": "Public terms",
                "category": "commercial",
                "category_label": "Commercial terms",
                "question": "Are general terms publicly available?",
            },
            {
                "id": "legacy_metric",
                "label": "Legacy metric",
                "category": "legacy",
                "category_label": "Legacy",
            },
            {
                "id": "drop_me",
                "label": "Dropped topic",
                "category": "legacy",
                "category_label": "Legacy",
            },
        ]
    }
    path.write_text(json.dumps(topics, indent=2), encoding="utf-8")
    return path


def test_topic_map_fill_jsonl_renders_full_static_site(tmp_path: Path) -> None:
    topics_path = _sample_topics_json(tmp_path / "topics.json")
    fill_path = tmp_path / "fill.jsonl"
    _write_jsonl(
        fill_path,
        [
            {
                "entity_id": 10,
                "provider": "Alpha Co",
                "domain": "alpha.example",
                "page": "alpha-co.html",
                "topic": "iso_cert",
                "state": "known",
                "quote": "Certified to ISO 17100.",
                "url": "https://alpha.example/quality",
                "retrieved": "2026-12-10",
            },
            {
                "entity_id": 10,
                "provider": "Alpha Co",
                "domain": "alpha.example",
                "page": "alpha-co.html",
                "topic": "legacy_metric",
                "state": "known",
                "quote": "Legacy value.",
                "url": "https://alpha.example/legacy",
            },
            {
                "entity_id": 20,
                "provider": "Beta Partners",
                "domain": "beta.example",
                "topic": "public_terms",
                "state": "operator",
                "statement": "Operator confirmed public terms.",
                "date": "2026-12-11",
                "receipt": "beta-receipt.md",
                "sha256": "deadbeef",
            },
            {
                "entity_id": 20,
                "provider": "Beta Partners",
                "domain": "beta.example",
                "topic": "drop_me",
                "state": "unclear",
                "quote": "Unclear legacy note.",
                "url": "https://beta.example/drop",
            },
        ],
    )
    out_dir = tmp_path / "site"

    result = runner.invoke(
        app,
        [
            "topic-map",
            "--topics-json",
            str(topics_path),
            "--fill-jsonl",
            str(fill_path),
            "--out",
            str(out_dir),
            "--row-filter-topic",
            "iso_cert",
            "--off-map-keys",
            "topic:legacy_metric",
            "--drop-keys",
            "topic:drop_me",
            "--title",
            "Example Topic Map",
        ],
    )
    assert result.exit_code == 0, result.output

    for name in (
        "capability-map.html",
        "index.html",
        "capability-matrix.html",
        "compare.html",
        "method.html",
        "pages.json",
        "fill.json",
        "alpha-co.html",
        "entity-20.html",
    ):
        assert (out_dir / name).is_file(), f"missing {name}"

    cards_html = (out_dir / "capability-map.html").read_text(encoding="utf-8")
    index_html = (out_dir / "index.html").read_text(encoding="utf-8")
    assert cards_html == index_html
    assert "Example Topic Map" in cards_html
    assert "Preview: read by an LLM; not through the answer check." in cards_html
    assert 'id="rs-topic-filter"' in cards_html
    assert 'href="capability-matrix.html"' in cards_html
    assert 'href="alpha-co.html"' in cards_html
    assert "Legacy metric" not in cards_html
    assert "Dropped topic" not in cards_html

    matrix_html = (out_dir / "capability-matrix.html").read_text(encoding="utf-8")
    assert 'id="rs-topic-filter"' in matrix_html
    assert "Preview: read by an LLM; not through the answer check." in matrix_html
    assert "Quality &amp; standards" in matrix_html

    compare_html = (out_dir / "compare.html").read_text(encoding="utf-8")
    assert "Preview: read by an LLM; not through the answer check." in compare_html

    method_html = (out_dir / "method.html").read_text(encoding="utf-8")
    assert "Preview: read by an LLM; not through the answer check." in method_html

    alpha_html = (out_dir / "alpha-co.html").read_text(encoding="utf-8")
    assert "Legacy metric" in alpha_html
    assert "off-map" in alpha_html
    assert "Preview: read by an LLM; not through the answer check." in alpha_html

    beta_html = (out_dir / "entity-20.html").read_text(encoding="utf-8")
    assert "Operator confirmed public terms." in beta_html
    assert "beta-receipt.md" in beta_html
    assert "deadbeef" in beta_html
    assert "Dropped topic" not in beta_html

    fill_report = json.loads((out_dir / "fill.json").read_text(encoding="utf-8"))
    assert fill_report["topics"] == 4
    assert fill_report["columns_on_map"] == 2
    assert fill_report["columns_off_map"] == 1
    assert fill_report["columns_dropped"] == 1
    assert fill_report["providers"] == 2
    assert fill_report["unverified_llm"] is True
    assert "overall" in fill_report["fill"]

    pages_index = json.loads((out_dir / "pages.json").read_text(encoding="utf-8"))
    assert "capability-map" in pages_index
    assert "alpha-co" in pages_index
    assert "entity-20" in pages_index


def test_topic_map_rows_json_with_scope_and_entity_pages(tmp_path: Path) -> None:
    rows_path = tmp_path / "rows.jsonl"
    _write_jsonl(
        rows_path,
        [
            {
                "entity_id": 1,
                "name": "Nordic Example",
                "domain": "nordic.example",
                "page": "nordic.html",
                "criterion_id": "iso17100",
                "status": "strong",
                "basis": "stated",
                "quotes": [
                    {
                        "quote": "ISO 17100 certified since 2020.",
                        "url": "https://nordic.example/iso",
                        "date": "2026-12-01",
                    }
                ],
            },
            {
                "entity_id": 2,
                "provider": "Fjord Example",
                "criterion_id": "public_terms",
                "status": "operator",
                "statement": "Terms checked by operator.",
                "receipt": "fjord.md",
            },
        ],
    )
    existing_pages = tmp_path / "existing"
    existing_pages.mkdir()
    (existing_pages / "nordic.html").write_text(
        "<!doctype html><html><body><h1>Nordic Example</h1><p>Existing profile.</p></body></html>",
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"

    result = runner.invoke(
        app,
        [
            "topic-map",
            "--scope",
            str(EXAMPLE_PACK),
            "--rows-json",
            str(rows_path),
            "--entity-pages",
            str(existing_pages),
            "--out",
            str(out_dir),
            "--served-links",
        ],
    )
    assert result.exit_code == 0, result.output

    cards_html = (out_dir / "capability-map.html").read_text(encoding="utf-8")
    assert "Preview: read by an LLM" not in cards_html
    assert 'href="capability-matrix"' in cards_html
    assert 'href="nordic"' in cards_html

    method_html = (out_dir / "method.html").read_text(encoding="utf-8")
    assert "Preview: read by an LLM" not in method_html
    assert 'class="banner"' not in method_html

    nordic_html = (out_dir / "nordic.html").read_text(encoding="utf-8")
    assert "Existing profile." in nordic_html
    assert "ISO 17100 certified since 2020." in nordic_html

    fjord_html = (out_dir / "entity-2.html").read_text(encoding="utf-8")
    assert "Terms checked by operator." in fjord_html
    assert "fjord.md" in fjord_html

    fill_report = json.loads((out_dir / "fill.json").read_text(encoding="utf-8"))
    assert fill_report["unverified_llm"] is False
    assert fill_report["providers"] == 2
    assert fill_report["topics"] == 2


def test_topic_map_rows_json_array_and_providers_json_and_custom_banner(tmp_path: Path) -> None:
    rows_path = tmp_path / "rows.json"
    rows_path.write_text(
        json.dumps(
            [
                {
                    "entity_id": 5,
                    "criterion_id": "iso17100",
                    "status": "standard",
                    "quotes": [{"quote": "Certified.", "url": "https://five.example/"}],
                }
            ]
        ),
        encoding="utf-8",
    )
    providers_path = tmp_path / "providers.json"
    providers_path.write_text(
        json.dumps(
            [{"entity_id": 5, "name": "Five Ltd", "domain": "five.example", "page": "five.html"}]
        ),
        encoding="utf-8",
    )
    out_dir = tmp_path / "out"

    result = runner.invoke(
        app,
        [
            "topic-map",
            "--scope",
            str(EXAMPLE_PACK),
            "--rows-json",
            str(rows_path),
            "--providers-json",
            str(providers_path),
            "--banner",
            "Custom review notice.",
            "--out",
            str(out_dir),
        ],
    )
    assert result.exit_code == 0, result.output
    cards_html = (out_dir / "capability-map.html").read_text(encoding="utf-8")
    assert "Five Ltd" in cards_html
    assert "Custom review notice." in cards_html
    assert (out_dir / "five.html").is_file()
    method_html = (out_dir / "method.html").read_text(encoding="utf-8")
    assert "Custom review notice." in method_html


def test_topic_map_cli_error_cases(tmp_path: Path) -> None:
    topics_path = _sample_topics_json(tmp_path / "topics.json")
    fill_path = tmp_path / "fill.jsonl"
    _write_jsonl(
        fill_path,
        [{"entity_id": 1, "provider": "A", "topic": "iso_cert", "state": "known"}],
    )
    rows_path = tmp_path / "rows.jsonl"
    _write_jsonl(rows_path, [{"entity_id": 1, "criterion_id": "iso_cert", "status": "strong"}])
    out_dir = tmp_path / "out"

    # Missing both --scope and --topics-json
    res = runner.invoke(app, ["topic-map", "--fill-jsonl", str(fill_path), "--out", str(out_dir)])
    assert res.exit_code != 0

    # Missing both --fill-jsonl and --rows-json
    res = runner.invoke(
        app, ["topic-map", "--topics-json", str(topics_path), "--out", str(out_dir)]
    )
    assert res.exit_code != 0

    # Conflicting --fill-jsonl and --rows-json
    res = runner.invoke(
        app,
        [
            "topic-map",
            "--topics-json",
            str(topics_path),
            "--fill-jsonl",
            str(fill_path),
            "--rows-json",
            str(rows_path),
            "--out",
            str(out_dir),
        ],
    )
    assert res.exit_code != 0

    # Overlapping --off-map-keys and --drop-keys
    res = runner.invoke(
        app,
        [
            "topic-map",
            "--topics-json",
            str(topics_path),
            "--fill-jsonl",
            str(fill_path),
            "--off-map-keys",
            "topic:iso_cert",
            "--drop-keys",
            "topic:iso_cert",
            "--out",
            str(out_dir),
        ],
    )
    assert res.exit_code != 0

    # Invalid JSONL line
    bad_jsonl = tmp_path / "bad.jsonl"
    bad_jsonl.write_text("{not valid json\n", encoding="utf-8")
    res = runner.invoke(
        app,
        [
            "topic-map",
            "--topics-json",
            str(topics_path),
            "--fill-jsonl",
            str(bad_jsonl),
            "--out",
            str(out_dir),
        ],
    )
    assert res.exit_code != 0


def test_topic_map_csv_and_repeatable_keys_and_empty_banner(tmp_path: Path) -> None:
    topics_path = _sample_topics_json(tmp_path / "topics.json")
    fill_path = tmp_path / "fill.jsonl"
    _write_jsonl(
        fill_path,
        [
            {
                "entity_id": 1,
                "provider": "Alpha Co",
                "topic": "iso_cert",
                "state": "known",
                "quote": "Certified.",
                "url": "https://alpha.example/iso",
            },
            {
                "entity_id": 1,
                "provider": "Alpha Co",
                "topic": "public_terms",
                "state": "known",
                "quote": "Terms.",
                "url": "https://alpha.example/terms",
            },
            {
                "entity_id": 1,
                "provider": "Alpha Co",
                "topic": "legacy_metric",
                "state": "known",
                "quote": "Legacy.",
                "url": "https://alpha.example/legacy",
            },
        ],
    )
    out_dir = tmp_path / "out"
    res = runner.invoke(
        app,
        [
            "topic-map",
            "--topics-json",
            str(topics_path),
            "--fill-jsonl",
            str(fill_path),
            "--off-map-keys",
            "public_terms,topic:legacy_metric",
            "--drop-keys",
            "drop_me",
            "--banner",
            "",
            "--out",
            str(out_dir),
        ],
    )
    assert res.exit_code == 0, res.output
    cards_html = (out_dir / "capability-map.html").read_text(encoding="utf-8")
    assert "Preview: read by an LLM" not in cards_html
    method_html = (out_dir / "method.html").read_text(encoding="utf-8")
    assert "Preview: read by an LLM" not in method_html
    assert 'class="banner"' not in method_html
    fill_report = json.loads((out_dir / "fill.json").read_text(encoding="utf-8"))
    assert fill_report["columns_on_map"] == 1
    assert fill_report["columns_off_map"] == 2
    assert fill_report["columns_dropped"] == 1


def test_topic_map_slug_collisions_with_reserved_stems_and_duplicates(tmp_path: Path) -> None:
    topics_path = _sample_topics_json(tmp_path / "topics.json")
    fill_path = tmp_path / "fill.jsonl"
    _write_jsonl(
        fill_path,
        [
            {
                "entity_id": 1,
                "provider": "A Index",
                "page": "index.html",
                "topic": "iso_cert",
                "state": "known",
                "quote": "A quote.",
                "url": "https://a.example/",
            },
            {
                "entity_id": 2,
                "provider": "B Method",
                "page": "Method.HTML",
                "topic": "iso_cert",
                "state": "known",
                "quote": "B quote.",
                "url": "https://b.example/",
            },
            {
                "entity_id": 3,
                "provider": "C Map",
                "page": "capability-map.html",
                "topic": "iso_cert",
                "state": "known",
                "quote": "C quote.",
                "url": "https://c.example/",
            },
            {
                "entity_id": 4,
                "provider": "D Matrix",
                "page": "capability-matrix.html",
                "topic": "iso_cert",
                "state": "known",
                "quote": "D quote.",
                "url": "https://d.example/",
            },
            {
                "entity_id": 5,
                "provider": "E Compare",
                "page": "compare.html",
                "topic": "iso_cert",
                "state": "known",
                "quote": "E quote.",
                "url": "https://e.example/",
            },
            {
                "entity_id": 6,
                "provider": "F Pages",
                "page": "pages.html",
                "topic": "iso_cert",
                "state": "known",
                "quote": "F quote.",
                "url": "https://f.example/",
            },
            {
                "entity_id": 10,
                "provider": "G Shared First",
                "page": "shared.html",
                "topic": "iso_cert",
                "state": "known",
                "quote": "G quote.",
                "url": "https://g.example/",
            },
            {
                "entity_id": 20,
                "provider": "H Shared Second",
                "page": "Shared.html",
                "topic": "iso_cert",
                "state": "known",
                "quote": "H quote.",
                "url": "https://h.example/",
            },
            {
                "entity_id": 25,
                "provider": "I Claims Fallback",
                "page": "entity-30.html",
                "topic": "iso_cert",
                "state": "known",
                "quote": "I quote.",
                "url": "https://i.example/",
            },
            {
                "entity_id": 30,
                "provider": "J Needs Disambiguation",
                "page": "index.html",
                "topic": "iso_cert",
                "state": "known",
                "quote": "J quote.",
                "url": "https://j.example/",
            },
        ],
    )
    out_dir = tmp_path / "site"
    res = runner.invoke(
        app,
        [
            "topic-map",
            "--topics-json",
            str(topics_path),
            "--fill-jsonl",
            str(fill_path),
            "--out",
            str(out_dir),
        ],
    )
    assert res.exit_code == 0, res.output

    # Site pages must not be overwritten by entity pages.
    cards_html = (out_dir / "capability-map.html").read_text(encoding="utf-8")
    assert (out_dir / "index.html").read_text(encoding="utf-8") == cards_html
    assert "<h1>Method</h1>" in (out_dir / "method.html").read_text(encoding="utf-8")
    assert not (out_dir / "pages.html").exists()

    expected_slugs = {
        "entity-1": ("A Index", "A quote."),
        "entity-2": ("B Method", "B quote."),
        "entity-3": ("C Map", "C quote."),
        "entity-4": ("D Matrix", "D quote."),
        "entity-5": ("E Compare", "E quote."),
        "entity-6": ("F Pages", "F quote."),
        "shared": ("G Shared First", "G quote."),
        "entity-20": ("H Shared Second", "H quote."),
        "entity-30": ("I Claims Fallback", "I quote."),
        "entity-30-2": ("J Needs Disambiguation", "J quote."),
    }

    pages_index = json.loads((out_dir / "pages.json").read_text(encoding="utf-8"))
    for slug, (name, quote) in expected_slugs.items():
        page_file = out_dir / f"{slug}.html"
        assert page_file.is_file(), f"missing entity page {slug}.html"
        html_text = page_file.read_text(encoding="utf-8")
        assert name in html_text
        assert quote in html_text
        assert pages_index[slug] == name
        assert f'href="{slug}.html"' in cards_html


def test_topic_map_io_errors_exit_2_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    topics_path = _sample_topics_json(tmp_path / "topics.json")
    fill_path = tmp_path / "fill.jsonl"
    _write_jsonl(
        fill_path,
        [
            {
                "entity_id": 1,
                "provider": "Alpha Co",
                "page": "alpha.html",
                "topic": "iso_cert",
                "state": "known",
                "quote": "Certified.",
                "url": "https://alpha.example/",
            }
        ],
    )

    # 1. out.mkdir fails when --out is an existing file.
    out_file = tmp_path / "not-a-dir"
    out_file.write_text("blocker", encoding="utf-8")
    res_mkdir = runner.invoke(
        app,
        [
            "topic-map",
            "--topics-json",
            str(topics_path),
            "--fill-jsonl",
            str(fill_path),
            "--out",
            str(out_file),
        ],
    )
    assert res_mkdir.exit_code == 2
    assert isinstance(res_mkdir.exception, SystemExit)
    assert "error:" in res_mkdir.output

    # 2. Reading an existing page from --entity-pages raises OSError.
    existing_pages = tmp_path / "existing"
    existing_pages.mkdir()
    target_existing = existing_pages / "alpha.html"
    target_existing.write_text("<html><body>Alpha</body></html>", encoding="utf-8")
    orig_read_text = Path.read_text

    def _fail_read_existing(self: Path, *args: object, **kwargs: object) -> str:
        if self == target_existing:
            raise PermissionError("permission denied")
        return orig_read_text(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "read_text", _fail_read_existing)
    res_read = runner.invoke(
        app,
        [
            "topic-map",
            "--topics-json",
            str(topics_path),
            "--fill-jsonl",
            str(fill_path),
            "--entity-pages",
            str(existing_pages),
            "--out",
            str(tmp_path / "out-read-err"),
        ],
    )
    assert res_read.exit_code == 2
    assert isinstance(res_read.exception, SystemExit)
    assert "error:" in res_read.output
    monkeypatch.undo()

    # 3. Writing output files raises OSError.
    out_write = tmp_path / "out-write-err"
    orig_write_text = Path.write_text

    def _fail_write_tmp(self: Path, *args: object, **kwargs: object) -> int:
        if self.parent == out_write and self.name.endswith(".tmp"):
            raise OSError("disk full")
        return orig_write_text(self, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(Path, "write_text", _fail_write_tmp)
    res_write = runner.invoke(
        app,
        [
            "topic-map",
            "--topics-json",
            str(topics_path),
            "--fill-jsonl",
            str(fill_path),
            "--out",
            str(out_write),
        ],
    )
    assert res_write.exit_code == 2
    assert isinstance(res_write.exception, SystemExit)
    assert "error:" in res_write.output
