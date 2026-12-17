"""Tests for ``core.discovery_recall`` (DR-01); synthetic data, offline."""

from __future__ import annotations

import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

import sqlalchemy as sa

from core.candidate_store import NewCandidate, record_candidates
from core.discovery_recall import (
    MAX_BATCH,
    MAX_REFERENCE_BYTES,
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

    def test_max_reference_bytes_constant(self) -> None:
        self.assertEqual(MAX_REFERENCE_BYTES, 16 * 1024 * 1024)

    def test_load_reference_enforces_max_bytes_exact_and_over(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ref.txt"
            payload = b"alpha.example\nbeta.example\n"
            path.write_bytes(payload)
            self.assertEqual(
                load_reference(path, max_bytes=len(payload)),
                frozenset({"alpha.example", "beta.example"}),
            )
            with self.assertRaisesRegex(ReferenceFileError, "bytes"):
                load_reference(path, max_bytes=len(payload) - 1)

    def test_load_reference_enforces_max_bytes_single_long_line(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "long.txt"
            path.write_bytes(b"a" * 100)
            with self.assertRaisesRegex(ReferenceFileError, "bytes"):
                load_reference(path, max_bytes=32)

    def test_load_reference_rejects_invalid_max_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ref.txt"
            path.write_text("alpha.example\n", encoding="utf-8")
            for bad in (0, -5, True, False, 1.5, "100", None):
                with (
                    self.subTest(max_bytes=bad),
                    self.assertRaisesRegex(ValueError, "max_bytes"),
                ):
                    load_reference(path, max_bytes=bad)  # type: ignore[arg-type]

    def test_load_reference_wraps_utf8_decode_error_with_line_number(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad_utf8.txt"
            path.write_bytes(b"alpha.example\n\xff\xfe.example\n")
            with self.assertRaisesRegex(ReferenceFileError, "line 2"):
                load_reference(path)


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
            NewCandidate(
                name="n", url=f"https://h{i}.example", channel=ch, query=None, found_at=FOUND_AT
            )
            for i, ch in enumerate(["a", "b", "a", "c", "a"])
        ]
        record_candidates(engine, rows)
        got = list(iter_candidate_urls(engine, channels=("a",), batch_size=2))
        self.assertEqual(
            [u for u, _ in got], ["https://h0.example", "https://h2.example", "https://h4.example"]
        )
        self.assertEqual(len(list(iter_candidate_urls(engine, batch_size=2))), 5)
        engine.dispose()

    def test_rejects_invalid_batch_size(self) -> None:
        engine = sa.create_engine("sqlite://")
        create_all(engine)
        try:
            for bad in (0, -1, MAX_BATCH + 1, True, False, 1.5, "10", None):
                with (
                    self.subTest(batch_size=bad),
                    self.assertRaisesRegex(ValueError, "batch_size"),
                ):
                    list(iter_candidate_urls(engine, batch_size=bad))  # type: ignore[arg-type]
        finally:
            engine.dispose()

    def test_rejects_bare_string_or_bytes_channels(self) -> None:
        engine = sa.create_engine("sqlite://")
        create_all(engine)
        try:
            for bad in ("search", b"search", bytearray(b"search")):
                with (
                    self.subTest(channels=bad),
                    self.assertRaisesRegex(ValueError, "channels"),
                ):
                    list(iter_candidate_urls(engine, channels=bad))  # type: ignore[arg-type]
        finally:
            engine.dispose()
