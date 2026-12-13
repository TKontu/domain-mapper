"""Tests for ``landscape candidates-load`` (SC-10); SQLite under a temp dir, offline."""

from __future__ import annotations

import json
import os
import re
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest import mock

import sqlalchemy as sa
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session
from typer.testing import CliRunner

from app.cli import app
from core import candidate_list
from core.candidate_list import CandidateListError, load_candidate_list
from core.candidate_store import Candidate, NewCandidate, record_candidates
from core.runs import create_all

EXAMPLE_SCOPE = str(Path(__file__).resolve().parent.parent / "scopes" / "_example")

FOUND_AT = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)

LIST = (
    "# pack list\n"
    "\n"
    "alpha.example\n"
    "Beta Oy\thttps://www.beta.example/about\tFI\tlogistics\n"
    "Gamma\tgamma.example\n"
    "https://ALPHA.example/x\n"
)


class CandidatesLoadCliTest(unittest.TestCase):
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
        self.engine = sa.create_engine(self.db_url)
        self.addCleanup(self.engine.dispose)
        create_all(self.engine)
        record_candidates(
            self.engine,
            [
                NewCandidate(
                    name="g",
                    url="http://gamma.example/",
                    channel="search",
                    query="q",
                    found_at=FOUND_AT,
                )
            ],
        )

    def write(self, text: str, name: str = "list.txt") -> str:
        Path(name).write_text(text, encoding="utf-8")
        return name

    def rows(self) -> list[Candidate]:
        with Session(self.engine) as s:
            return list(s.scalars(sa.select(Candidate).order_by(Candidate.id)))

    def load(self, *args: str):
        return self.runner.invoke(app, ["candidates-load", "--scope", EXAMPLE_SCOPE, *args])

    def test_scope_is_required(self) -> None:
        path = self.write(LIST)
        for args in (["--list", path], ["--list", path, "--apply"]):
            res = self.runner.invoke(app, ["candidates-load", *args])
            self.assertEqual(res.exit_code, 2)
            # GitHub Actions makes the message coloured
            self.assertIn("Missing option '--scope'", re.sub(r"\x1b\[[0-9;]*m", "", res.stderr))
        self.assertEqual(len(self.rows()), 1)

    def test_dry_run_counts_and_writes_nothing(self) -> None:
        res = self.load("--list", self.write(LIST))
        self.assertEqual(res.exit_code, 0, res.output)
        self.assertIn(
            "lines 4, new 2, already a candidate 1, duplicate in list 1, invalid 0", res.output
        )
        self.assertIn("dry run", res.output)
        self.assertEqual(len(self.rows()), 1)

    def test_apply_writes_new_rows_then_zero(self) -> None:
        path = self.write(LIST)
        res = self.load("--list", path, "--apply")
        self.assertEqual(res.exit_code, 0, res.output)
        self.assertIn("written 2", res.output)
        rows = self.rows()[1:]
        self.assertEqual(
            [r.url for r in rows], ["https://alpha.example/", "https://www.beta.example/about"]
        )
        self.assertEqual([r.name for r in rows], ["alpha.example", "Beta Oy"])
        self.assertEqual({r.channel for r in rows}, {"list"})
        self.assertTrue(all(r.query is None for r in rows))
        self.assertEqual((rows[1].country_hint, rows[1].segment_hint), ("FI", "logistics"))
        self.assertIsNotNone(rows[0].found_at.tzinfo)
        again = self.load("--list", path, "--apply")
        self.assertEqual(again.exit_code, 0, again.output)
        self.assertIn("written 0", again.output)
        self.assertEqual(len(self.rows()), 3)

    def test_custom_channel(self) -> None:
        res = self.load("--list", self.write("delta.example\n"), "--channel", "pack", "--apply")
        self.assertEqual(res.exit_code, 0, res.output)
        self.assertEqual(self.rows()[-1].channel, "pack")

    def test_bad_line_exit_2_names_line_nothing_written(self) -> None:
        res = self.load("--list", self.write("alpha.example\n# c\nnot a domain\n"), "--apply")
        self.assertEqual(res.exit_code, 2)
        self.assertIn("line 3", res.output)
        self.assertEqual(len(self.rows()), 1)

    def test_missing_file_exit_2(self) -> None:
        res = self.load("--list", "nope.txt")
        self.assertEqual(res.exit_code, 2)

    def test_db_error_exit_2_without_url(self) -> None:
        with mock.patch(
            "app.cli.iter_candidate_urls", side_effect=OperationalError("s", {}, Exception())
        ):
            res = self.load("--list", self.write("alpha.example\n"), "--apply")
        self.assertEqual(res.exit_code, 2)
        self.assertIn("database unavailable", res.output)
        self.assertNotIn("dm.sqlite", res.output)

    def test_discovery_recall_zero_to_full(self) -> None:
        path = self.write("alpha.example\nhttps://www.beta.example/x\n")

        def recall() -> float | None:
            res = self.runner.invoke(
                app,
                ["discovery-recall", "--reference", path, "--channel", "list", "--format", "json"],
            )
            self.assertEqual(res.exit_code, 0, res.output)
            return json.loads(res.output)["recall"]

        self.assertEqual(recall(), 0.0)
        self.assertEqual(self.load("--list", path, "--apply").exit_code, 0)
        self.assertEqual(recall(), 1.0)


class CandidateListParseTest(unittest.TestCase):
    def test_cap(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "l.txt"
            p.write_text("a.example\nb.example\nc.example\n", encoding="utf-8")
            with mock.patch.object(candidate_list, "MAX_LINES", 2):
                with self.assertRaisesRegex(CandidateListError, "line 3"):
                    load_candidate_list(p)

    def test_too_many_fields_and_blank_name(self) -> None:
        with self.assertRaisesRegex(CandidateListError, "line 5"):
            candidate_list.parse_line("n\ta.example\tFI\tseg\textra", 5)
        with self.assertRaisesRegex(CandidateListError, "line 6"):
            candidate_list.parse_line("\ta.example", 6)


if __name__ == "__main__":
    unittest.main()
