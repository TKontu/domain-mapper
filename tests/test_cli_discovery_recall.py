"""Tests for ``landscape discovery-recall`` (DR-01); SQLite under a temp dir, offline."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import UTC, datetime
from unittest import mock

import sqlalchemy as sa
from typer.testing import CliRunner

from app.cli import app
from core.candidate_store import NewCandidate, record_candidates
from core.runs import create_all

FOUND_AT = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)


class DiscoveryRecallCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = CliRunner()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        clean = {k: v for k, v in os.environ.items() if not k.startswith("DM_")}
        patcher = mock.patch.dict(os.environ, clean, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        cwd = os.getcwd()
        os.chdir(tmp.name)
        self.addCleanup(os.chdir, cwd)
        self.db_url = f"sqlite:///{os.getcwd()}/dm.sqlite"
        os.environ["DM_DATABASE_URL"] = self.db_url
        engine = sa.create_engine(self.db_url)
        create_all(engine)
        record_candidates(
            engine,
            [
                NewCandidate(name="n", url=u, channel=c, query=None, found_at=FOUND_AT)
                for u, c in [
                    ("https://alpha.example/", "search"),
                    ("http://WWW.BETA.example/about", "search"),
                    ("https://gamma.example", "registry"),
                ]
            ],
        )
        engine.dispose()

    def ref(self, text: str) -> str:
        with open("ref.txt", "w", encoding="utf-8") as fh:
            fh.write(text)
        return "ref.txt"

    def invoke(self, *args: str):
        return self.runner.invoke(app, ["discovery-recall", *args])

    def test_json_output(self) -> None:
        path = self.ref("alpha.example\nbeta.example\ngamma.example\ndelta.example\n")
        res = self.invoke("--reference", path, "--format", "json")
        self.assertEqual(res.exit_code, 0, res.output)
        obj = json.loads(res.output)
        self.assertEqual(
            set(obj), {"reference", "found", "missed", "recall", "by_channel", "missed_domains"}
        )
        self.assertEqual((obj["reference"], obj["found"], obj["missed"]), (4, 3, 1))
        self.assertAlmostEqual(obj["recall"], 0.75)
        self.assertEqual(obj["by_channel"], {"registry": 1, "search": 2})
        self.assertEqual(obj["missed_domains"], ["delta.example"])

    def test_channel_filter(self) -> None:
        path = self.ref("alpha.example\nbeta.example\ngamma.example\ndelta.example\n")
        res = self.invoke("--reference", path, "--channel", "registry", "--format", "json")
        obj = json.loads(res.output)
        self.assertEqual(obj["found"], 1)
        self.assertEqual(obj["by_channel"], {"registry": 1})

    def test_text_output_caps_missed(self) -> None:
        path = self.ref("".join(f"m{i:02d}.example\n" for i in range(25)) + "alpha.example\n")
        res = self.invoke("--reference", path)
        self.assertEqual(res.exit_code, 0, res.output)
        self.assertIn("found 1 of 26", res.output)
        self.assertIn("m19.example", res.output)
        self.assertNotIn("m20.example", res.output)
        self.assertIn("+5 more", res.output)

    def test_empty_reference_exits_2(self) -> None:
        res = self.invoke("--reference", self.ref("# only a comment\n\n"))
        self.assertEqual(res.exit_code, 2)
        self.assertIn("reference", res.output.lower())
        self.assertIn("empty", res.output.lower())

    def test_bad_line_exits_2(self) -> None:
        res = self.invoke("--reference", self.ref("alpha.example\nhttp://[bad\n"))
        self.assertEqual(res.exit_code, 2)
        self.assertIn("line 2", res.output)

    def test_stream_db_error_exits_2(self) -> None:
        path = self.ref("alpha.example\n")
        boom = sa.exc.OperationalError("SELECT", {}, Exception("gone"))
        with mock.patch("app.cli.iter_candidate_urls", side_effect=boom):
            res = self.invoke("--reference", path)
        self.assertEqual(res.exit_code, 2)
        self.assertEqual(res.stderr, "error: database unavailable (OperationalError)\n")
        self.assertNotIn("Traceback", res.output)

    def test_bad_format_exits_2(self) -> None:
        res = self.invoke("--reference", self.ref("alpha.example\n"), "--format", "csv")
        self.assertEqual(res.exit_code, 2)
        self.assertIn("--format must be text or json", res.stderr)
