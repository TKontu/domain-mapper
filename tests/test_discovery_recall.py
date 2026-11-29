"""Tests for ``core.discovery_recall`` (DR-01); synthetic data, offline."""

from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa

from core.candidate_store import NewCandidate, record_candidates
from core.discovery_recall import (
    ReferenceFileError,
    discovery_recall,
    iter_candidate_urls,
    load_reference,
)
from core.runs import create_all

FOUND_AT = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
REF = {"alpha.example", "beta.example", "gamma.example", "delta.example"}


class LoadReferenceTest(unittest.TestCase):
    def _load(self, text: str) -> frozenset[str]:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ref.txt"
            path.write_text(text, encoding="utf-8")
            return load_reference(path)

    def test_comments_blanks_duplicates_and_bare_hosts(self) -> None:
        got = self._load(
            "# reference\n\nalpha.example\nhttps://WWW.Alpha.example/x\nbeta.example/path\n"
        )
        self.assertEqual(got, frozenset({"alpha.example", "beta.example"}))

    def test_bad_line_names_line_number(self) -> None:
        with self.assertRaisesRegex(ReferenceFileError, "line 3"):
            self._load("alpha.example\n# c\nftp://bad.example\n")


class DiscoveryRecallTest(unittest.TestCase):
    def test_found_missed_recall_by_channel(self) -> None:
        rows = [
            ("https://alpha.example/", "search"),
            ("http://WWW.BETA.example/about", "search"),
            ("https://gamma.example", "registry"),
            ("https://alpha.example/x", "registry"),
            ("https://other.example", "search"),
            ("not a url", "search"),
        ]
        r = discovery_recall(REF, rows)
        self.assertEqual((r.reference, r.found, r.missed), (4, 3, 1))
        self.assertAlmostEqual(r.recall or 0.0, 0.75)
        self.assertEqual(dict(r.by_channel), {"registry": 2, "search": 2})
        self.assertEqual(r.missed_domains, ("delta.example",))

    def test_empty_reference_recall_none(self) -> None:
        self.assertIsNone(discovery_recall(set(), []).recall)


class IterCandidatesTest(unittest.TestCase):
    def test_streams_in_batches_with_channel_filter(self) -> None:
        engine = sa.create_engine("sqlite://")
        create_all(engine)
        rows = [
            NewCandidate(name="n", url=f"https://h{i}.example", channel=ch, query=None,
                         found_at=FOUND_AT)
            for i, ch in enumerate(["a", "b", "a", "c", "a"])
        ]
        record_candidates(engine, rows)
        got = list(iter_candidate_urls(engine, channels=("a",), batch_size=2))
        self.assertEqual([u for u, _ in got], ["https://h0.example", "https://h2.example",
                                                "https://h4.example"])
        self.assertEqual(len(list(iter_candidate_urls(engine, batch_size=2))), 5)
        engine.dispose()
