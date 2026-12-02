"""Suite-wide test fixtures."""

from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def _restore_root_logger() -> Iterator[None]:
    """Restore the root logger's exact handler list and level after each test.

    The ``landscape`` callback calls ``core.log.configure_logging`` on every CLI
    invocation, replacing root handlers and level. Handlers added during the test
    are closed; pre-existing handlers that were removed are re-added.
    """
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    for handler in list(root.handlers):
        if handler not in handlers:
            root.removeHandler(handler)
            handler.close()
    for handler in list(root.handlers):
        root.removeHandler(handler)
    for handler in handlers:
        root.addHandler(handler)
    root.setLevel(level)


@pytest.fixture(autouse=True)
def _cloud_spend_ledger(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    """Give every test an empty CS-01 ledger and drop pending cloud spend afterwards.

    Cloud builds refuse without ``DM_CLOUD_SPEND_LEDGER``; CLI tests read it from the
    environment. Pending spend is discarded so the atexit flush never writes for a test.
    """
    from adapters.llm import _RECORDER

    ledger = tmp_path_factory.mktemp("ledger") / "cloud-spend.jsonl"
    mp = pytest.MonkeyPatch()
    mp.setenv("DM_CLOUD_SPEND_LEDGER", str(ledger))
    yield
    mp.undo()
    _RECORDER.discard()


@pytest.fixture(autouse=True)
def _digest_sha_cache() -> Iterator[None]:
    """BO-15: the per-process current-digest cache is keyed by entity id, which repeats across
    test databases; start every test empty."""
    from app import cli

    cli._DIGEST_SHA.clear()
    yield
    cli._DIGEST_SHA.clear()
