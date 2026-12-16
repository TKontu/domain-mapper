"""RT-01: ``landscape resolve --apply`` runs through StageRunner (assignment 134/A1); SQLite."""

from __future__ import annotations

import hashlib
from unittest import mock

import sqlalchemy as sa
from sqlalchemy.orm import Session

from core.candidate_store import Candidate
from core.runs import Run, WorkUnit, create_all
from tests.test_cli_resolve import FOUND_AT, _CliFixture

ROWS: list[tuple[str, str, int | None]] = [
    ("Acme", "https://acme.example/", None),
    ("Beta", "https://beta.example/", None),
]


class ResolveRunsTest(_CliFixture):
    def runs(self) -> list[tuple[str, str]]:
        engine = sa.create_engine(self.db_url)
        try:
            with engine.connect() as conn:
                return [tuple(r) for r in conn.execute(sa.select(Run.stage, Run.status))]
        finally:
            engine.dispose()

    def units(self) -> list[tuple[str, str, str, int]]:
        engine = sa.create_engine(self.db_url)
        try:
            with engine.connect() as conn:
                return [
                    tuple(r)
                    for r in conn.execute(
                        sa.select(
                            WorkUnit.stage, WorkUnit.unit_key, WorkUnit.status, WorkUnit.attempts
                        )
                    )
                ]
        finally:
            engine.dispose()

    def test_first_apply_one_finished_run_and_done_unit(self) -> None:
        self.seed(ROWS)
        result = self.invoke("--apply")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(result.output.splitlines(), ["created 2 linked 2 skipped 0"])
        self.assertEqual(self.runs(), [("resolve", "finished")])
        self.assertEqual(self.units(), [("resolve", "example", "done", 1)])

    def test_rerun_unchanged_skips_unit(self) -> None:
        self.seed(ROWS)
        self.invoke("--apply")
        with mock.patch("app.cli.apply_resolution") as applied:
            result = self.invoke("--apply")
        applied.assert_not_called()
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(result.output.splitlines(), ["created 0 linked 0 skipped 0", "skipped 1"])
        self.assertEqual(self.runs(), [("resolve", "finished"), ("resolve", "finished")])
        self.assertEqual(self.units(), [("resolve", "example", "done", 1)])

    def test_new_candidate_reruns_unit(self) -> None:
        self.seed(ROWS)
        self.invoke("--apply")
        self.seed([("Gamma", "https://gamma.example/", None)])
        result = self.invoke("--apply")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(result.output.splitlines(), ["created 1 linked 1 skipped 0"])
        done = [u for u in self.units() if u[2] == "done"]
        self.assertEqual(len(done), 2)

    def test_handler_error_fails_unit_and_run_without_url(self) -> None:
        self.seed(ROWS)
        with mock.patch("app.cli.apply_resolution", side_effect=RuntimeError(self.db_url)):
            result = self.invoke("--apply")
        self.assertNotEqual(result.exit_code, 0)
        self.assertNotIn(self.db_url, result.output)
        self.assertIn("error: database unavailable (RuntimeError)", result.output)
        self.assertEqual(self.runs(), [("resolve", "failed")])
        self.assertEqual(self.units(), [("resolve", "example", "failed", 1)])

    def test_plain_resolve_creates_no_run_rows(self) -> None:
        self.seed(ROWS)
        result = self.invoke()
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertEqual(self.runs(), [])
        self.assertEqual(self.units(), [])

    def _seed_tagged(
        self,
        rows: list[tuple[str, str, str, str | None, str | None]],
    ) -> None:
        engine = sa.create_engine(self.db_url)
        try:
            create_all(engine)
            with Session(engine) as session, session.begin():
                for name, url, channel, country_hint, segment_hint in rows:
                    session.add(
                        Candidate(
                            name=name,
                            url=url,
                            channel=channel,
                            country_hint=country_hint,
                            segment_hint=segment_hint,
                            query=None,
                            found_at=FOUND_AT,
                            resolved_entity_id=None,
                        )
                    )
        finally:
            engine.dispose()

    def _unit_hashes(self) -> list[tuple[str, str, str]]:
        engine = sa.create_engine(self.db_url)
        try:
            with engine.connect() as conn:
                return [
                    tuple(r)
                    for r in conn.execute(
                        sa.select(WorkUnit.unit_key, WorkUnit.input_hash, WorkUnit.status).order_by(
                            WorkUnit.id
                        )
                    )
                ]
        finally:
            engine.dispose()

    def test_unfiltered_unit_key_and_hash_unchanged(self) -> None:
        self.seed(ROWS)
        result = self.invoke("--apply")
        self.assertEqual(result.exit_code, 0, result.output)
        expected_hash = hashlib.sha256(f"example\0{2}\0{2}".encode()).hexdigest()
        self.assertEqual(self._unit_hashes(), [("example", expected_hash, "done")])

    def test_filtered_apply_isolated_per_filter_and_skips_unchanged(self) -> None:
        self._seed_tagged(
            [
                ("S1", "https://s1.example/", "search", "XA", "agency"),
                ("L1", "https://l1.example/", "llm_recall", "XA", "agency"),
            ]
        )
        # Apply search only.
        r1 = self.invoke("--apply", "--channel", "search")
        self.assertEqual(r1.exit_code, 0, r1.output)
        self.assertEqual(r1.output.splitlines(), ["created 1 linked 1 skipped 0"])

        # Unchanged search rerun skips cleanly without calling apply_resolution.
        with mock.patch("app.cli.apply_resolution") as applied:
            r2 = self.invoke("--apply", "--channel", "search")
        applied.assert_not_called()
        self.assertEqual(r2.exit_code, 0, r2.output)
        self.assertEqual(r2.output.splitlines(), ["created 0 linked 0 skipped 0", "skipped 1"])

        # Different channel is NOT skipped and resolves its own candidate.
        r3 = self.invoke("--apply", "--channel", "llm_recall")
        self.assertEqual(r3.exit_code, 0, r3.output)
        self.assertEqual(r3.output.splitlines(), ["created 1 linked 1 skipped 0"])

        # Adding a candidate in another channel does not trigger a rerun of --channel search.
        self._seed_tagged([("L2", "https://l2.example/", "llm_recall", "XA", "agency")])
        with mock.patch("app.cli.apply_resolution") as applied:
            r4 = self.invoke("--apply", "--channel", "search")
        applied.assert_not_called()
        self.assertEqual(r4.exit_code, 0, r4.output)
        self.assertEqual(r4.output.splitlines(), ["created 0 linked 0 skipped 0", "skipped 1"])

        # Unfiltered apply still runs and resolves the remaining L2 candidate.
        r5 = self.invoke("--apply")
        self.assertEqual(r5.exit_code, 0, r5.output)
        self.assertEqual(r5.output.splitlines(), ["created 1 linked 1 skipped 0"])

        # Adding a new search candidate reruns --channel search.
        self._seed_tagged([("S2", "https://s2.example/", "search", "XA", "agency")])
        r6 = self.invoke("--apply", "--channel", "search")
        self.assertEqual(r6.exit_code, 0, r6.output)
        self.assertEqual(r6.output.splitlines(), ["created 1 linked 1 skipped 0"])
