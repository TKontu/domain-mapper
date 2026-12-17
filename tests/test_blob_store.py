"""Tests for the content-addressed raw blob store (RS-01).

Both the filesystem and in-memory stores are exercised through the
:class:`adapters.blob_store.BlobStore` protocol so they cannot drift apart.
The filesystem tests use ``tmp_path`` and stay offline.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from adapters.blob_store import (
    BlobNotFound,
    BlobStore,
    BlobStoreError,
    FilesystemBlobStore,
    InMemoryBlobStore,
    RawStoreLocationError,
    raw_store_root,
)

DATA = b"<html><body>content-addressed raw bytes</body></html>"
DIGEST = hashlib.sha256(DATA).hexdigest()
OTHER = b"a second, different body"
BAD_DIGESTS = [
    "",
    "abc",
    DIGEST.upper(),
    DIGEST[:-1],
    DIGEST + "0",
    DIGEST[:2] + "/" + DIGEST[3:],
    "../" + DIGEST[3:],
    "g" * 64,
]


@pytest.fixture(params=["filesystem", "memory"])
def store(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[BlobStore]:
    """One conforming store of each implementation."""
    if request.param == "filesystem":
        yield FilesystemBlobStore(tmp_path / "raw")
    else:
        yield InMemoryBlobStore()


def filesystem_path(root: Path, digest: str) -> Path:
    return root / digest[:2] / digest[2:4] / digest


def test_both_implementations_satisfy_the_protocol(tmp_path: Path) -> None:
    assert isinstance(FilesystemBlobStore(tmp_path), BlobStore)
    assert isinstance(InMemoryBlobStore(), BlobStore)

    class NoBlobs:
        pass

    assert not isinstance(NoBlobs(), BlobStore)


def test_put_returns_the_lowercase_hex_digest(store: BlobStore) -> None:
    digest = store.put(DATA)

    assert digest == DIGEST
    assert digest == digest.lower()
    assert len(digest) == 64


def test_round_trip_returns_the_same_bytes(store: BlobStore) -> None:
    store.put(DATA)

    assert store.get(DIGEST) == DATA


def test_empty_body_round_trips(store: BlobStore) -> None:
    digest = store.put(b"")

    assert digest == hashlib.sha256(b"").hexdigest()
    assert store.get(digest) == b""


def test_put_is_idempotent(store: BlobStore) -> None:
    first = store.put(DATA)
    second = store.put(DATA)

    assert first == second
    assert store.get(first) == DATA


def test_exists_reflects_stored_blobs(store: BlobStore) -> None:
    missing = hashlib.sha256(b"not stored").hexdigest()

    assert store.exists(missing) is False
    store.put(DATA)
    assert store.exists(DIGEST) is True


def test_get_missing_digest_raises_blob_not_found(store: BlobStore) -> None:
    missing = hashlib.sha256(b"not stored").hexdigest()

    with pytest.raises(BlobNotFound):
        store.get(missing)


def test_blob_not_found_is_a_blob_store_error() -> None:
    assert issubclass(BlobNotFound, BlobStoreError)


@pytest.mark.parametrize("digest", BAD_DIGESTS)
def test_digest_that_is_not_64_lowercase_hex_is_rejected(store: BlobStore, digest: str) -> None:
    with pytest.raises(BlobStoreError):
        store.get(digest)
    with pytest.raises(BlobStoreError):
        store.exists(digest)


def test_filesystem_layout_is_two_two_full_digest(tmp_path: Path) -> None:
    root = tmp_path / "raw"
    store = FilesystemBlobStore(root)

    digest = store.put(DATA)

    path = filesystem_path(root, digest)
    assert path.is_file()
    assert path.read_bytes() == DATA


def test_filesystem_put_does_not_rewrite_an_existing_blob(tmp_path: Path) -> None:
    root = tmp_path / "raw"
    store = FilesystemBlobStore(root)
    digest = store.put(DATA)
    path = filesystem_path(root, digest)
    os.utime(path, (1_700_000_000, 1_700_000_000))
    before = path.stat().st_mtime_ns

    assert store.put(DATA) == digest
    assert path.stat().st_mtime_ns == before


def test_filesystem_put_leaves_no_temporary_files(tmp_path: Path) -> None:
    root = tmp_path / "raw"
    store = FilesystemBlobStore(root)

    digest = store.put(DATA)
    other = store.put(OTHER)

    files = sorted(path for path in root.rglob("*") if path.is_file())
    assert files == sorted([filesystem_path(root, digest), filesystem_path(root, other)])


def test_corrupted_filesystem_blob_raises_blob_store_error(tmp_path: Path) -> None:
    root = tmp_path / "raw"
    store = FilesystemBlobStore(root)
    digest = store.put(DATA)
    path = filesystem_path(root, digest)
    path.write_bytes(b"tampered bytes")

    with pytest.raises(BlobStoreError):
        store.get(digest)


def test_filesystem_get_missing_blob_is_not_corruption(tmp_path: Path) -> None:
    store = FilesystemBlobStore(tmp_path / "raw")
    missing = hashlib.sha256(b"not stored").hexdigest()

    with pytest.raises(BlobNotFound):
        store.get(missing)


def _main_checkout(base: Path) -> Path:
    main = base / "main"
    (main / ".git").mkdir(parents=True)
    return main


def _linked_worktree(base: Path) -> Path:
    tree = base / "main-lane"
    tree.mkdir(parents=True)
    (tree / ".git").write_text("gitdir: /elsewhere/.git/worktrees/main-lane\n")
    return tree


def test_raw_store_root_defaults_to_absolute_data_raw(tmp_path: Path) -> None:
    main = _main_checkout(tmp_path)
    assert raw_store_root({}, cwd=main) == (main / "data" / "raw").resolve()


def test_raw_store_root_uses_the_environment_override(tmp_path: Path) -> None:
    configured = tmp_path / "elsewhere" / "raw"

    assert raw_store_root({"RAW_STORE_DIR": str(configured)}) == configured.resolve()


@pytest.mark.parametrize("value", ["", "   "])
def test_raw_store_root_treats_a_blank_override_as_default(tmp_path: Path, value: str) -> None:
    main = _main_checkout(tmp_path)
    got = raw_store_root({"RAW_STORE_DIR": value}, cwd=main)
    assert got == (main / "data" / "raw").resolve()


@pytest.mark.parametrize("value", [None, "data/raw", "./x/raw"])
def test_raw_store_root_refuses_a_relative_path_inside_a_linked_worktree(
    tmp_path: Path, value: str | None
) -> None:
    tree = _linked_worktree(tmp_path)
    env = {} if value is None else {"RAW_STORE_DIR": value}
    with pytest.raises(RawStoreLocationError, match="RAW_STORE_DIR"):
        raw_store_root(env, cwd=tree / "sub")


def test_raw_store_root_refuses_an_absolute_path_inside_a_linked_worktree(
    tmp_path: Path,
) -> None:
    tree = _linked_worktree(tmp_path)
    with pytest.raises(RawStoreLocationError, match="RAW_STORE_DIR"):
        raw_store_root({"RAW_STORE_DIR": str(tree / "data" / "raw")}, cwd=tmp_path)


def test_raw_store_root_allows_an_absolute_path_outside_from_a_worktree(
    tmp_path: Path,
) -> None:
    tree = _linked_worktree(tmp_path)
    main = _main_checkout(tmp_path)
    shared = main / ".agent-runs" / "raw-store"
    assert raw_store_root({"RAW_STORE_DIR": str(shared)}, cwd=tree) == shared.resolve()


@pytest.mark.parametrize("bad_value", [123, None, Path("/tmp/raw"), ["raw"]])
def test_raw_store_root_rejects_non_str_env_value(bad_value: Any, tmp_path: Path) -> None:
    env: Any = {"RAW_STORE_DIR": bad_value}
    with pytest.raises(BlobStoreError, match="RAW_STORE_DIR"):
        raw_store_root(env, cwd=tmp_path)


def test_raw_store_root_rejects_nul_in_env_value(tmp_path: Path) -> None:
    with pytest.raises(BlobStoreError, match="NUL"):
        raw_store_root({"RAW_STORE_DIR": "/tmp/raw\x00bad"}, cwd=tmp_path)


def test_raw_store_root_wraps_os_error_from_resolve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_resolve(self: Path, strict: bool = False) -> Path:
        raise OSError("broken symlink loop")

    monkeypatch.setattr(Path, "resolve", fail_resolve)
    with pytest.raises(BlobStoreError, match="RAW_STORE_DIR"):
        raw_store_root({"RAW_STORE_DIR": str(tmp_path / "raw")}, cwd=tmp_path)


def test_raw_store_root_wraps_value_error_from_path_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_resolve(self: Path, strict: bool = False) -> Path:
        raise ValueError("embedded null byte")

    monkeypatch.setattr(Path, "resolve", fail_resolve)
    with pytest.raises(BlobStoreError, match="RAW_STORE_DIR"):
        raw_store_root({"RAW_STORE_DIR": str(tmp_path / "raw")}, cwd=tmp_path)


def test_raw_store_root_wraps_os_error_from_cwd(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_cwd() -> Path:
        raise OSError("cwd deleted")

    monkeypatch.setattr(Path, "cwd", staticmethod(fail_cwd))
    with pytest.raises(BlobStoreError, match="RAW_STORE_DIR"):
        raw_store_root({})


def test_filesystem_blob_store_accepts_str_root(tmp_path: Path) -> None:
    root = tmp_path / "raw-str"
    store = FilesystemBlobStore(str(root))
    digest = store.put(DATA)
    assert store.get(digest) == DATA


@pytest.mark.parametrize("bad_root", [None, 123, b"/tmp/raw", ["raw"]])
def test_filesystem_blob_store_rejects_non_path_or_str_root(bad_root: Any) -> None:
    with pytest.raises(BlobStoreError, match="root"):
        FilesystemBlobStore(bad_root)


@pytest.mark.parametrize("blank_root", ["", "   ", "\t\n"])
def test_filesystem_blob_store_rejects_blank_str_root(blank_root: str) -> None:
    with pytest.raises(BlobStoreError, match="root"):
        FilesystemBlobStore(blank_root)


@pytest.mark.parametrize("nul_root", ["/tmp/a\x00b", Path("/tmp/a\x00b")])
def test_filesystem_blob_store_rejects_nul_in_root(nul_root: Path | str) -> None:
    with pytest.raises(BlobStoreError, match="NUL"):
        FilesystemBlobStore(nul_root)


@pytest.mark.parametrize("bad_data", ["text", None, 123, bytearray(b"abc")])
def test_put_rejects_non_bytes(store: BlobStore, bad_data: Any) -> None:
    with pytest.raises(BlobStoreError, match="bytes"):
        store.put(bad_data)


def test_filesystem_put_wraps_mkdir_os_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FilesystemBlobStore(tmp_path / "raw")

    def fail_mkdir(
        self: Path, mode: int = 0o777, parents: bool = False, exist_ok: bool = False
    ) -> None:
        raise PermissionError("read-only filesystem")

    monkeypatch.setattr(Path, "mkdir", fail_mkdir)
    with pytest.raises(BlobStoreError, match="store blob"):
        store.put(DATA)


def test_filesystem_put_wraps_mkstemp_os_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FilesystemBlobStore(tmp_path / "raw")

    def fail_mkstemp(*args: Any, **kwargs: Any) -> tuple[int, str]:
        raise OSError("no space left on device")

    monkeypatch.setattr(tempfile, "mkstemp", fail_mkstemp)
    with pytest.raises(BlobStoreError, match="store blob"):
        store.put(DATA)


def test_filesystem_put_wraps_fsync_os_error_and_cleans_up_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "raw"
    store = FilesystemBlobStore(root)

    def fail_fsync(fd: int) -> None:
        raise OSError("disk full on fsync")

    monkeypatch.setattr(os, "fsync", fail_fsync)
    with pytest.raises(BlobStoreError, match="store blob"):
        store.put(DATA)

    leftovers = [p for p in root.rglob("*") if p.is_file()]
    assert leftovers == []


def test_filesystem_put_wraps_replace_os_error_and_cleans_up_temp_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "raw"
    store = FilesystemBlobStore(root)

    def fail_replace(src: Any, dst: Any) -> None:
        raise OSError("cross-device link")

    monkeypatch.setattr(os, "replace", fail_replace)
    with pytest.raises(BlobStoreError, match="store blob"):
        store.put(DATA)

    leftovers = [p for p in root.rglob("*") if p.is_file()]
    assert leftovers == []


def test_filesystem_get_wraps_is_a_directory_error(tmp_path: Path) -> None:
    root = tmp_path / "raw"
    store = FilesystemBlobStore(root)
    blob_path = filesystem_path(root, DIGEST)
    blob_path.mkdir(parents=True)

    with pytest.raises(BlobStoreError) as exc_info:
        store.get(DIGEST)
    assert not isinstance(exc_info.value, BlobNotFound)


def test_filesystem_get_wraps_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FilesystemBlobStore(tmp_path / "raw")

    def fail_read_bytes(self: Path) -> bytes:
        raise PermissionError("permission denied")

    monkeypatch.setattr(Path, "read_bytes", fail_read_bytes)
    with pytest.raises(BlobStoreError) as exc_info:
        store.get(DIGEST)
    assert not isinstance(exc_info.value, BlobNotFound)


def test_filesystem_exists_wraps_os_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = FilesystemBlobStore(tmp_path / "raw")

    def fail_is_file(self: Path) -> bool:
        raise PermissionError("cannot stat")

    monkeypatch.setattr(Path, "is_file", fail_is_file)
    with pytest.raises(BlobStoreError, match="check blob"):
        store.exists(DIGEST)
