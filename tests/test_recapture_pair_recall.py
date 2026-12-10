"""Tests for RC-01 ``pair_recall`` (|A u B| / N-hat); synthetic, offline."""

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
from core.recapture import recapture_estimates
from core.runs import create_all

FOUND_AT = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
S = ("seg-a", "XA")
# x={a,b,c}, y={a,b,d} overlap 2 -> N = 4*4/3 - 1 = 13/3; z adds six more domains.
ROWS = [
    ("a", "x"),
    ("b", "x"),
    ("c", "x"),
    ("a", "y"),
    ("b", "y"),
    ("d", "y"),
    *[(d, "z") for d in ("e", "f", "g", "h", "i", "j")],
]
N_XY = 13 / 3


class PairRecallTest(unittest.TestCase):
    def test_three_channels_recall_above_one_pair_recall_bounded(self) -> None:
        obs = [(f"{d}.example", c, S) for d, c in ROWS]
        st = recapture_estimates(obs)[0]
        self.assertEqual(st.observed, 10)
        xy, xz, yz = st.pairs
        self.assertEqual((xy.channel_a, xy.channel_b), ("x", "y"))
        self.assertAlmostEqual(xy.estimate or 0, N_XY)
        self.assertAlmostEqual(xy.recall or 0, 10 / N_XY)
        self.assertGreater(xy.recall or 0, 1)
        self.assertAlmostEqual(xy.pair_recall or 0, 4 / N_XY)
        self.assertLessEqual(xy.pair_recall or 0, 1)
        for p in (xz, yz):
            self.assertIsNone(p.pair_recall)
            self.assertIsNone(p.recall)

    def test_full_overlap_pair_recall_is_one(self) -> None:
        obs = [("a.example", "x", S), ("a.example", "y", S)]
        (p,) = recapture_estimates(obs)[0].pairs
        self.assertAlmostEqual(p.pair_recall or 0, 1.0)


class PairRecallCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = CliRunner()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        clean = {k: v for k, v in os.environ.items() if not k.startswith("DM_")}
        patcher = mock.patch.dict(os.environ, clean, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        url = f"sqlite:///{tmp.name}/dm.sqlite"
        os.environ["DM_DATABASE_URL"] = url
        engine = sa.create_engine(url)
        create_all(engine)
        record_candidates(
            engine,
            [
                NewCandidate("n", f"https://{d}.example", c, None, FOUND_AT, "XA", "seg-a")
                for d, c in ROWS
            ],
        )
        engine.dispose()

    def test_json_carries_pair_recall(self) -> None:
        res = self.runner.invoke(app, ["recall-estimate", "--format", "json"])
        self.assertEqual(res.exit_code, 0, res.output)
        st = json.loads(res.output)["strata"][0]
        xy, xz, _ = st["pairs"]
        self.assertAlmostEqual(xy["recall"], 10 / N_XY)
        self.assertAlmostEqual(xy["pair_recall"], 4 / N_XY)
        self.assertIn("pair_recall", xz)
        self.assertIsNone(xz["pair_recall"])

    def test_text_shows_pair_recall(self) -> None:
        res = self.runner.invoke(app, ["recall-estimate"])
        self.assertEqual(res.exit_code, 0, res.output)
        self.assertIn("x/y n1=3 n2=3 m=2 N=4.3", res.output)
        self.assertIn("pair_recall 0.923", res.output)
