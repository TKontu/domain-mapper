"""RT-03: a failing abort-path close never replaces the original exception."""

from __future__ import annotations

import unittest
from unittest import mock

import sqlalchemy as sa
from sqlalchemy.exc import OperationalError

from core.runs import RUNNING, Run, StageRunner, create_all
from tests.test_runs import memory_engine


class AbortCloseTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = memory_engine()
        self.addCleanup(self.engine.dispose)
        create_all(self.engine)
        self.runner = StageRunner(self.engine)

    def _run_with_failing_close(self, exc: BaseException) -> None:
        def handler(key: str) -> None:
            raise exc

        locked = OperationalError("UPDATE runs", {}, Exception("database is locked"))
        with (
            mock.patch.object(StageRunner, "_close_run", side_effect=locked),
            self.assertLogs("core.runs", level="WARNING") as logs,
        ):
            with self.assertRaises(type(exc)) as ctx:
                self.runner.run("discover", [("a", "h")], handler, catch=())
        self.assertIs(ctx.exception, exc)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("OperationalError", logs.output[0])
        self.assertNotIn("sqlite", logs.output[0])
        with sa.orm.Session(self.engine) as session:
            runs = session.scalars(sa.select(Run)).all()
        self.assertEqual([r.status for r in runs], [RUNNING])

    def test_handler_error_survives_failing_close(self) -> None:
        self._run_with_failing_close(RuntimeError("boom"))

    def test_keyboard_interrupt_survives_failing_close(self) -> None:
        self._run_with_failing_close(KeyboardInterrupt())


if __name__ == "__main__":
    unittest.main()
