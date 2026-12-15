"""Offline tests for scripts/robots_diagnose.py classification (M1-02)."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest
import yaml

from adapters.crawl_policy import ExcludedDomains, FetchBarred

_ROOT = Path(__file__).resolve().parents[1]
_EXAMPLE_SCOPE = _ROOT / "scopes" / "_example"
_PATH = _ROOT / "scripts" / "robots_diagnose.py"
_spec = importlib.util.spec_from_file_location("robots_diagnose", _PATH)
assert _spec is not None and _spec.loader is not None
rd = importlib.util.module_from_spec(_spec)
sys.modules["robots_diagnose"] = rd
_spec.loader.exec_module(rd)

URL = "https://example.test/"


def _fetch(status: int, body: str = ""):
    def fetch(_url: str) -> tuple[int, bytes]:
        return status, body.encode()

    return fetch


def test_blanket_star() -> None:
    result = rd.classify(URL, _fetch(200, "User-agent: *\nDisallow: /\n"))
    assert result.category == "blanket"
    assert result.allowed_paths == ()


def test_ua_specific_blanket() -> None:
    text = "User-agent: research-crawler\nDisallow: /\n\nUser-agent: *\nAllow: /\n"
    assert rd.classify(URL, _fetch(200, text)).category == "blanket"


def test_other_ua_blanket_is_allow() -> None:
    text = "User-agent: otherbot\nDisallow: /\n"
    assert rd.classify(URL, _fetch(200, text)).category == "allow"


def test_partial_records_allowed_paths() -> None:
    text = "User-agent: *\nAllow: /about\nAllow: /contact\nDisallow: /\n"
    result = rd.classify(URL, _fetch(200, text))
    assert result.category == "partial"
    assert set(result.allowed_paths) == {"/about", "/contact"}


def test_allow() -> None:
    result = rd.classify(URL, _fetch(200, "User-agent: *\nDisallow: /private\n"))
    assert result.category == "allow"
    assert result.status_class == "2xx"


def test_missing_404_is_unreachable_4xx() -> None:
    result = rd.classify(URL, _fetch(404))
    assert result.category == "unreachable"
    assert result.status_class == "4xx"


def test_server_error_is_unreachable_5xx() -> None:
    assert rd.classify(URL, _fetch(503)).status_class == "5xx"


def test_transport_error_is_unreachable_error() -> None:
    def boom(_url: str) -> tuple[int, bytes]:
        raise OSError("down")

    result = rd.classify(URL, boom)
    assert result.category == "unreachable"
    assert result.status_class == "error"


def test_entity_urls_read_only(tmp_path: Path) -> None:
    db = tmp_path / "x.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE entity (id INTEGER, primary_domain TEXT)")
    con.executemany("INSERT INTO entity VALUES (?, ?)", [(2, "b.test"), (1, "a.test")])
    con.commit()
    con.close()
    assert rd.entity_urls(db) == ["https://a.test/", "https://b.test/"]
    with pytest.raises(sqlite3.OperationalError):
        sqlite3.connect(f"file:{db}?mode=ro", uri=True).execute("DELETE FROM entity")


def test_main_counts(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    db = tmp_path / "x.sqlite"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE entity (id INTEGER, primary_domain TEXT)")
    con.executemany("INSERT INTO entity VALUES (?, ?)", [(1, "a.test"), (2, "b.test")])
    con.commit()
    con.close()
    out = tmp_path / "out"
    rc = rd.main(["--db", str(db), "--out", str(out)], fetch=_fetch(404))
    assert rc == 0
    printed = capsys.readouterr().out
    assert "a.test" not in printed
    assert '"unreachable": 2' in printed
    assert (out / "summary.json").exists() and (out / "hosts.jsonl").exists()


def _make_pack(
    tmp_path: Path,
    *,
    excluded: Sequence[str] = (),
    no_crawl: Sequence[str] = (),
) -> Path:
    pack = tmp_path / "pack"
    shutil.copytree(_EXAMPLE_SCOPE, pack)
    scope_path = pack / "scope.yaml"
    data = yaml.safe_load(scope_path.read_text(encoding="utf-8"))
    data["excluded_domains"] = [
        {"domain": d, "reason": "terms bar collection", "since": "2026-01-31"} for d in excluded
    ]
    data["no_crawl_domains"] = [
        {"domain": d, "reason": "refused client", "since": "2026-01-31"} for d in no_crawl
    ]
    scope_path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return pack


def _make_db(path: Path, domains: list[str]) -> Path:
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE entity (id INTEGER, primary_domain TEXT)")
    con.executemany(
        "INSERT INTO entity VALUES (?, ?)",
        [(i, d) for i, d in enumerate(domains, start=1)],
    )
    con.commit()
    con.close()
    return path


@pytest.mark.parametrize(
    "url",
    ["https://barred.test/", "https://www.barred.test/", "https://sub.barred.test/"],
)
def test_classify_excluded_domain_is_barred_without_fetch(url: str) -> None:
    calls: list[str] = []

    def fetch(robots_url: str) -> tuple[int, bytes]:
        calls.append(robots_url)
        return 200, b"User-agent: *\nAllow: /\n"

    barred = FetchBarred(ExcludedDomains(["barred.test"]), ())
    result = rd.classify(url, fetch, excluded=barred)
    assert result == rd.Diagnosis("barred", "skipped", reason="excluded")
    assert calls == []


@pytest.mark.parametrize(
    "url",
    ["https://kept.test/", "https://www.kept.test/", "https://sub.kept.test/"],
)
def test_classify_no_crawl_domain_is_barred_without_fetch(url: str) -> None:
    calls: list[str] = []

    def fetch(robots_url: str) -> tuple[int, bytes]:
        calls.append(robots_url)
        return 200, b"User-agent: *\nAllow: /\n"

    barred = FetchBarred(ExcludedDomains(), ["kept.test"])
    result = rd.classify(url, fetch, excluded=barred)
    assert result == rd.Diagnosis("barred", "skipped", reason="not crawled again")
    assert calls == []


@pytest.mark.parametrize(
    "target",
    ["https://barred.test/robots.txt", "https://www.kept.test/robots.txt"],
)
def test_classify_redirect_to_barred_host_is_not_followed(target: str) -> None:
    calls: list[str] = []

    def fetch(robots_url: str) -> tuple[int, bytes, str | None]:
        calls.append(robots_url)
        return 301, b"", target

    barred = FetchBarred(ExcludedDomains(["barred.test"]), ["kept.test"])
    result = rd.classify("https://ok.test/", fetch, excluded=barred)
    assert calls == ["https://ok.test/robots.txt"]
    assert result.category == "unreachable"
    assert result.status_class == "3xx"


def test_main_with_scope_skips_barred_hosts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    pack = _make_pack(tmp_path, excluded=["excl.test"], no_crawl=["nocrawl.test"])
    db = _make_db(
        tmp_path / "x.sqlite",
        ["ok.test", "excl.test", "www.excl.test", "nocrawl.test", "sub.nocrawl.test"],
    )
    out = tmp_path / "out"
    calls: list[str] = []

    def fetch(robots_url: str) -> tuple[int, bytes]:
        calls.append(robots_url)
        return 200, b"User-agent: *\nAllow: /\n"

    rc = rd.main(["--db", str(db), "--out", str(out), "--scope", str(pack)], fetch=fetch)
    assert rc == 0
    assert calls == ["https://ok.test/robots.txt"]
    printed = capsys.readouterr().out
    for domain in ("ok.test", "excl.test", "nocrawl.test"):
        assert domain not in printed
    summary = json.loads((out / "summary.json").read_text(encoding="utf-8"))
    assert "barred" in rd.CATEGORIES
    assert summary["counts"]["barred"] == 4
    assert summary["counts"]["allow"] == 1
    assert summary["status_classes"] == {"2xx": 1, "skipped": 4}
    rows = [
        json.loads(line) for line in (out / "hosts.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    by_url = {row["url"]: row for row in rows}
    assert by_url["https://ok.test/"]["category"] == "allow"
    assert "reason" not in by_url["https://ok.test/"]
    for url in ("https://excl.test/", "https://www.excl.test/"):
        assert by_url[url] == {
            "url": url,
            "category": "barred",
            "status_class": "skipped",
            "allowed_paths": [],
            "reason": "excluded",
        }
    for url in ("https://nocrawl.test/", "https://sub.nocrawl.test/"):
        assert by_url[url] == {
            "url": url,
            "category": "barred",
            "status_class": "skipped",
            "allowed_paths": [],
            "reason": "not crawled again",
        }


def test_main_missing_or_invalid_scope_exits_2_without_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = _make_db(tmp_path / "x.sqlite", ["ok.test"])

    missing_out = tmp_path / "out-missing"
    rc_missing = rd.main(
        ["--db", str(db), "--out", str(missing_out), "--scope", str(tmp_path / "nope")],
        fetch=_fetch(200),
    )
    assert rc_missing == 2
    assert capsys.readouterr().err.strip()
    assert not missing_out.exists()

    bad_pack = tmp_path / "bad-pack"
    bad_pack.mkdir()
    invalid_out = tmp_path / "out-invalid"
    rc_invalid = rd.main(
        ["--db", str(db), "--out", str(invalid_out), "--scope", str(bad_pack)],
        fetch=_fetch(200),
    )
    assert rc_invalid == 2
    assert capsys.readouterr().err.strip()
    assert not invalid_out.exists()
