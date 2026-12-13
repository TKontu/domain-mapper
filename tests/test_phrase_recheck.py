"""Offline tests for scripts/phrase_recheck.py (RV-01 audit helper); no lemmatizer or model needed."""

from __future__ import annotations

import importlib.util
import sqlite3
import sys
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "scripts" / "phrase_recheck.py"
_spec = importlib.util.spec_from_file_location("phrase_recheck", _PATH)
assert _spec and _spec.loader
pr = importlib.util.module_from_spec(_spec)
sys.modules["phrase_recheck"] = pr
_spec.loader.exec_module(pr)


def _forms(tok: str) -> frozenset[str]:
    # Toy normalizer: strips a trailing "s"/"es" and "ing", the way a stemmer folds inflection.
    stem = tok
    for suf in ("ing", "es", "s"):
        if stem.endswith(suf) and len(stem) > len(suf) + 2:
            stem = stem[: -len(suf)]
            break
    return frozenset({tok, stem})


def test_exact_match_is_whole_word_and_casefolded() -> None:
    assert pr.exact_match("Widget Testing", "we do widget testing daily")
    assert not pr.exact_match("widget", "many widgets here")
    assert not pr.exact_match("widget", "superwidget")


def test_substring_match_catches_suffix_and_compound_tail() -> None:
    assert pr.substring_match("widget", "many widgets here")
    assert pr.substring_match("widget", "superwidget")
    assert not pr.substring_match("gadget", "many widgets here")


def test_lemma_match_needs_all_tokens_in_one_window() -> None:
    text = "we offer widgets for testing and other services"
    assert pr.lemma_match("widget test", text, _forms, window=10)
    far = "widgets " + "filler " * 20 + "testing"
    assert not pr.lemma_match("widget test", far, _forms, window=10)


def test_lemma_match_drops_short_hint_tokens_and_empty_hint() -> None:
    assert pr.lemma_match("a widget", "two widgets", _forms)
    assert not pr.lemma_match("an", "an apple", _forms)


def test_windows_cover_tail_and_short_text() -> None:
    toks = [f"t{i}" for i in range(50)]
    wins = list(pr.windows(" ".join(toks), size=40, stride=20))
    assert wins[0].split()[0] == "t0"
    assert wins[-1].split()[-1] == "t49"
    assert list(pr.windows("one two", size=40, stride=20)) == ["one two"]
    assert list(pr.windows("", size=40, stride=20)) == []


def test_summarize_counts_moves_relative_to_exact() -> None:
    rows = [
        {"exact": True, "substring": True, "lemma": True, "embed": True},
        {"exact": False, "substring": True, "lemma": False, "embed": False},
        {"exact": False, "substring": False, "lemma": True, "embed": True},
        {"exact": False, "substring": False, "lemma": False, "embed": True},
        {"exact": False, "substring": False, "lemma": False, "embed": False},
    ]
    s = pr.summarize(rows, ["exact", "substring", "lemma", "embed"])
    assert s["cells"] == 5
    assert s["present_exact"] == 1
    assert s["absent_exact"] == 4
    assert s["moved_substring"] == 1
    assert s["moved_lemma"] == 1
    assert s["moved_embed"] == 2
    assert s["moved_textual"] == 2
    assert s["absent_after_textual"] == 2
    assert s["moved_any"] == 3
    assert s["absent_after_any"] == 1


@pytest.mark.parametrize(
    ("lang", "base", "inflected"), [("fi", "talo", "talossa"), ("sv", "bil", "bilarna")]
)
def test_make_normalizer_folds_inflection_when_installed(
    lang: str, base: str, inflected: str
) -> None:
    pytest.importorskip("simplemma")
    pytest.importorskip("snowballstemmer")
    forms = pr.make_normalizer((lang,))
    assert forms(base) & forms(inflected)
    assert pr.lemma_match(base, f"x {inflected} y", forms)
    assert not pr.exact_match(base, f"x {inflected} y")


def test_text_of_an_excluded_domain_is_not_read(tmp_path: Path) -> None:
    """SITE-710: neither mode reads, and so embeds, a chunk of an excluded page."""
    con = sqlite3.connect(tmp_path / "s.sqlite")
    con.executescript(
        """
        create table snapshot (id integer primary key, entity_id, url, final_url);
        create table chunk (id integer primary key, snapshot_id, text);
        create table assessment (id integer primary key, entity_id, criterion_id);
        create table assessment_retrieval (assessment_id, chunk_id, rank);
        insert into snapshot values (1, 1, 'https://own.test/', 'https://own.test/'),
          (2, 1, 'https://www.barred.test/', 'https://www.barred.test/'),
          (3, 1, 'https://own.test/r', 'https://barred.test/r');
        insert into chunk values (1, 1, 'own'), (2, 2, 'barred'), (3, 3, 'redirected');
        insert into assessment values (1, 1, 'c');
        insert into assessment_retrieval values (1, 3, 1), (1, 1, 2), (1, 2, 3);
        """
    )
    pr.exclude(con, ["barred.test"])
    assert pr._entity_chunks(con, 1) == ["own"] == pr._retrieved_chunks(con, 1, "c")
    pr.exclude(con, [])
    assert pr._entity_chunks(con, 1) == ["own", "barred", "redirected"]
    assert pr._retrieved_chunks(con, 1, "c") == ["redirected", "own", "barred"]
