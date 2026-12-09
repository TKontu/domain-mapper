"""Tests for ``core.recapture`` and ``landscape recall-estimate`` (RC-01); synthetic, offline."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import UTC, datetime
from unittest import mock

import sqlalchemy as sa
from core.recapture import (
    POOLED,
    chapman,
    iter_candidate_observations,
    recapture_estimates,
)
from typer.testing import CliRunner

from app.cli import app
from core.candidate_store import NewCandidate, record_candidates
from core.runs import create_all

FOUND_AT = datetime(2026, 11, 25, 12, 0, tzinfo=UTC)
S = ("seg-a", "XA")


class ChapmanTest(unittest.TestCase):
    def test_estimate_and_variance(self) -> None:
        est, var = chapman(10, 8, 4)
        self.assertAlmostEqual(est, 11 * 9 / 5 - 1)
        self.assertAlmostEqual(var, 11 * 9 * 6 * 4 / (25 * 6))

    def test_full_overlap_zero_variance(self) -> None:
        est, var = chapman(5, 5, 5)
        self.assertAlmostEqual(est, 5.0)
        self.assertAlmostEqual(var, 0.0)


class RecaptureEstimatesTest(unittest.TestCase):
    def test_pair_counts_dedup_and_recall(self) -> None:
        obs = [
            ("a.example", "search", S),
            ("a.example", "search", S),  # duplicate in channel counts once
            ("b.example", "search", S),
            ("c.example", "search", S),
            ("a.example", "registry", S),
            ("d.example", "registry", S),
        ]
        st, pooled = recapture_estimates(obs)
        self.assertEqual(st.stratum, S)
        self.assertEqual((pooled.stratum, pooled.pooled), (POOLED, True))
        self.assertEqual(pooled.pairs, st.pairs)
        self.assertEqual(st.observed, 4)
        self.assertEqual(dict(st.by_channel), {"registry": 2, "search": 3})
        (p,) = st.pairs
        self.assertEqual((p.channel_a, p.channel_b), ("registry", "search"))
        self.assertEqual((p.n1, p.n2, p.m), (2, 3, 1))
        self.assertAlmostEqual(p.estimate or 0, 3 * 4 / 2 - 1)
        self.assertAlmostEqual(p.recall or 0, 4 / 5)
        self.assertIsNone(p.reason)

    def test_no_overlap(self) -> None:
        obs = [("a.example", "x", S), ("b.example", "y", S)]
        (p,) = recapture_estimates(obs)[0].pairs
        self.assertEqual(p.m, 0)
        self.assertIsNone(p.estimate)
        self.assertIsNone(p.variance)
        self.assertIsNone(p.recall)
        self.assertEqual(p.reason, "no overlap")

    def test_three_channels_all_pairs_and_strata_sorted(self) -> None:
        other = ("*", "*")
        obs = [
            ("a.example", "x", S),
            ("a.example", "y", S),
            ("a.example", "z", S),
            ("q.example", "x", other),
        ]
        res = recapture_estimates(obs)
        self.assertEqual([r.stratum for r in res], [other, S, POOLED])
        self.assertEqual(res[0].pairs, ())
        self.assertEqual(
            [(p.channel_a, p.channel_b) for p in res[1].pairs],
            [("x", "y"), ("x", "z"), ("y", "z")],
        )

    def test_pooled_stratum_bridges_hinted_and_hintless_channels(self) -> None:
        any_ = ("*", "*")
        obs = [
            ("a.example", "search", any_),
            ("b.example", "search", any_),
            ("c.example", "search", any_),
            ("a.example", "registry", S),
            ("d.example", "registry", S),
        ]
        res = recapture_estimates(obs)
        self.assertEqual([r.stratum for r in res], [any_, S, POOLED])
        self.assertEqual([r.pooled for r in res], [False, False, True])
        # per-hint strata unchanged: one channel each, no pair
        self.assertEqual(res[0].pairs, ())
        self.assertEqual(res[1].pairs, ())
        self.assertEqual(dict(res[1].by_channel), {"registry": 2})
        pooled = res[2]
        self.assertEqual(pooled.observed, 4)
        (p,) = pooled.pairs
        self.assertEqual(
            (p.channel_a, p.channel_b, p.n1, p.n2, p.m), ("registry", "search", 2, 3, 1)
        )
        self.assertAlmostEqual(p.estimate or 0, 5.0)
        self.assertAlmostEqual(p.recall or 0, 0.8)

    def test_pooled_label_distinct_from_hints(self) -> None:
        self.assertNotIn(POOLED[0], ("*", "all"))
        self.assertEqual(recapture_estimates([]), [])


class IterObservationsTest(unittest.TestCase):
    def test_streams_normalised_with_star_for_null(self) -> None:
        engine = sa.create_engine("sqlite://")
        create_all(engine)
        record_candidates(
            engine,
            [
                NewCandidate("n", "https://WWW.A.example/x", "search", None, FOUND_AT, "XA", "s"),
                NewCandidate("n", "https://b.example", "registry", None, FOUND_AT),
                NewCandidate("n", "not a url", "registry", None, FOUND_AT),
            ],
        )
        got = list(iter_candidate_observations(engine, batch_size=1))
        self.assertEqual(
            got, [("a.example", "search", ("s", "XA")), ("b.example", "registry", ("*", "*"))]
        )


class RecallEstimateCliTest(unittest.TestCase):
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
        rows = [
            ("a", "search"),
            ("b", "search"),
            ("c", "search"),
            ("a", "registry"),
            ("d", "registry"),
        ]
        record_candidates(
            engine,
            [
                NewCandidate("n", f"https://{d}.example", c, None, FOUND_AT, "XA", "seg-a")
                for d, c in rows
            ],
        )
        engine.dispose()

    def test_json(self) -> None:
        res = self.runner.invoke(app, ["recall-estimate", "--format", "json"])
        self.assertEqual(res.exit_code, 0, res.output)
        st, pooled = json.loads(res.output)["strata"]
        self.assertEqual((st["segment"], st["country"], st["observed"]), ("seg-a", "XA", 4))
        self.assertFalse(st["pooled"])
        self.assertEqual((pooled["segment"], pooled["country"]), POOLED)
        self.assertTrue(pooled["pooled"])
        self.assertEqual(pooled["pairs"], st["pairs"])
        (p,) = st["pairs"]
        self.assertEqual((p["n1"], p["n2"], p["m"]), (2, 3, 1))
        self.assertAlmostEqual(p["estimate"], 5.0)
        self.assertAlmostEqual(p["recall"], 0.8)

    def test_text(self) -> None:
        res = self.runner.invoke(app, ["recall-estimate"])
        self.assertEqual(res.exit_code, 0, res.output)
        self.assertIn("seg-a x XA: observed 4", res.output)
        self.assertIn("registry/search n1=2 n2=3 m=1 N=5.0", res.output)
        self.assertIn(f"{POOLED[0]} x {POOLED[1]}: observed 4", res.output)

    def test_bad_format(self) -> None:
        res = self.runner.invoke(app, ["recall-estimate", "--format", "csv"])
        self.assertEqual(res.exit_code, 2)
        self.assertIn("--format must be text or json", res.stderr)

    def test_stream_db_error_exits_2(self) -> None:
        boom = sa.exc.OperationalError("SELECT", {}, Exception("gone"))
        with mock.patch("app.cli.iter_candidate_observations", side_effect=boom):
            res = self.runner.invoke(app, ["recall-estimate"])
        self.assertEqual(res.exit_code, 2)
        self.assertEqual(res.stderr, "error: database unavailable (OperationalError)\n")
        self.assertNotIn("Traceback", res.output)

    def test_missing_table_exits_2(self) -> None:
        engine = sa.create_engine(os.environ["DM_DATABASE_URL"])
        with engine.begin() as conn:
            conn.execute(sa.text("DROP TABLE candidate"))
        engine.dispose()
        with mock.patch("app.cli.create_all"):
            res = self.runner.invoke(app, ["recall-estimate"])
        self.assertEqual(res.exit_code, 2)
        self.assertEqual(res.stderr, "error: database unavailable (OperationalError)\n")
