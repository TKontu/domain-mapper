"""LG-01 / LG-02: private-id and domain leak guard over outgoing diffs (fixtures only)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "leak_check.py"
PRIVATE_IDS = (
    "zqx_private_topic",
    "zqx_secret_offer",
    "zqx-barred.test",
    "zqx-vendor.test",
    "private-reg.example",
    "private-dir.example",
    "barred-priv.example",
    "feed.priv.example",
)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q", "-b", "main")
    _git(r, "config", "user.email", "t@example.com")
    _git(r, "config", "user.name", "t")
    _write(r / ".gitignore", "scopes/*\n!scopes/_example/\n")
    _write(r / "scopes/_example/rubric.yaml", "topics:\n  - id: example_topic\n")
    _write(
        r / "scopes/_example/scope.yaml",
        "excluded_domains:\n  - {domain: Barred.Example}\n",
    )
    _write(
        r / "scopes/_example/seed/entities.yaml",
        "entities:\n  - id: alpha_lingua\n    website: https://www.alpha-lingua.example/\n",
    )
    _write(
        r / "scopes/_example/sources.yaml",
        "sources:\n  - id: example_directory\n"
        '    params: {base_url: "https://directory.example/"}\n',
    )
    _write(r / "README.md", "status ids: strong weak\n")
    _git(r, "add", ".")
    _git(r, "commit", "-q", "-m", "base")
    _git(r, "update-ref", "refs/remotes/origin/main", "HEAD")
    _write(
        r / "scopes/priv/rubric.yaml",
        "status_scale:\n  - {id: strong}\n"
        "topics:\n  - id: zqx_private_topic\n    criteria:\n      - id: example_topic\n",
    )
    _write(
        r / "scopes/priv/scope.yaml",
        "offerings:\n  - id: zqx_secret_offer\n"
        "excluded_domains:\n"
        "  - {domain: WWW.ZQX-BARRED.TEST.}\n"
        "  - {domain: barred.example}\n"
        "  - {domain: a.b}\n"
        "  - {domain: localhost}\n",
    )
    _write(
        r / "scopes/priv/seed/entities.yaml",
        "entities:\n"
        "  - id: zqx_vendor_ent\n    website: https://www.zqx-vendor.test/about\n"
        "  - id: alpha_lingua\n    website: https://alpha-lingua.example/\n",
    )
    _write(
        r / "scopes/priv/sources.yaml",
        "sources:\n"
        "  - id: zqx_reg_source\n"
        "    params:\n"
        "      base_url: https://private-reg.example/api\n"
        "      url: https://www.private-dir.example/list\n"
        "      public_url: https://directory.example/api\n"
        "      rel_url: /about\n"
        "      mail_url: mailto:info@priv.example\n"
        "      file_url: file:///etc/hosts\n"
        "      ftp_url: ftp://ftp.priv.example/dump\n"
        "      bad_url: 789\n"
        "    domains:\n"
        "      - barred-priv.example\n"
        "      - 123\n"
        "      - null\n"
        "    urls:\n"
        "      - https://feed.priv.example/rss\n"
        "      - /about\n"
        "      - mailto:info@priv.example\n"
        "      - file:///etc/hosts\n"
        "      - 456\n"
        "      - null\n",
    )
    return r


def _run(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), "--repo", str(repo), *args],
        capture_output=True,
        text=True,
    )


def _commit(repo: Path, name: str, text: str) -> None:
    _write(repo / name, text)
    _git(repo, "add", name)
    _git(repo, "commit", "-q", "-m", "change")


def _assert_no_ids(proc: subprocess.CompletedProcess[str]) -> None:
    out_low = proc.stdout.lower()
    err_low = proc.stderr.lower()
    for pid in PRIVATE_IDS:
        assert pid.lower() not in out_low
        assert pid.lower() not in err_low


def test_hit_reports_file_line_and_length_only(repo: Path) -> None:
    _commit(repo, "notes.md", "one\nleaks zqx_private_topic here\n")
    proc = _run(repo)
    assert proc.returncode == 1
    assert "notes.md:2" in proc.stdout
    assert f"length {len('zqx_private_topic')}" in proc.stdout
    _assert_no_ids(proc)


def test_miss_exits_zero(repo: Path) -> None:
    _commit(repo, "notes.md", "nothing private; zqx_private_topicx is not whole-word\n")
    proc = _run(repo)
    assert proc.returncode == 0, proc.stdout
    _assert_no_ids(proc)


def test_generic_public_words_ignored(repo: Path) -> None:
    _commit(repo, "notes.md", "strong example_topic\n")
    assert _run(repo).returncode == 0


def test_cached_and_range_modes(repo: Path) -> None:
    _write(repo / "staged.md", "zqx_secret_offer\n")
    _git(repo, "add", "staged.md")
    proc = _run(repo, "--cached")
    assert proc.returncode == 1
    _assert_no_ids(proc)
    _git(repo, "commit", "-q", "-m", "c")
    proc = _run(repo, "--range", "origin/main..HEAD")
    assert proc.returncode == 1
    assert "staged.md:1" in proc.stdout


def test_no_private_pack_is_skipped_not_passed(repo: Path, tmp_path: Path) -> None:
    empty = tmp_path / "scopes_empty"
    (empty / "_example").mkdir(parents=True)
    _commit(repo, "notes.md", "zqx_private_topic\n")
    proc = _run(repo, "--scopes-dir", str(empty))
    assert proc.returncode == 0
    assert "no private packs; skipped" in proc.stdout
    assert "not a pass" in proc.stdout


def test_install_hooks_writes_pre_push(repo: Path) -> None:
    script = SCRIPT.parent / "install_hooks.py"
    subprocess.run(
        [sys.executable, str(script), "--repo", str(repo)], check=True, capture_output=True
    )
    common = Path(_git(repo, "rev-parse", "--git-common-dir").strip())
    if not common.is_absolute():
        common = repo / common
    hook = common / "hooks" / "pre-push"
    assert hook.exists()
    assert "leak_check.py" in hook.read_text()


def test_private_domain_hit(repo: Path) -> None:
    _commit(repo, "notes.md", "blocked site: zqx-barred.test\n")
    proc = _run(repo)
    assert proc.returncode == 1
    assert "notes.md:1" in proc.stdout
    assert f"length {len('zqx-barred.test')}" in proc.stdout
    _assert_no_ids(proc)


def test_private_website_host_hit_www_stripped_and_mixed_case(repo: Path) -> None:
    _commit(
        repo,
        "notes.md",
        "see https://www.zqx-vendor.test/page\nalso ZQX-VENDOR.TEST here\n",
    )
    proc = _run(repo)
    assert proc.returncode == 1
    assert "notes.md:1" in proc.stdout
    assert "notes.md:2" in proc.stdout
    assert proc.stdout.count(f"length {len('zqx-vendor.test')}") == 2
    _assert_no_ids(proc)


def test_public_domain_in_origin_main_ignored(repo: Path) -> None:
    _commit(
        repo,
        "notes.md",
        "public: barred.example and https://www.alpha-lingua.example/about\n",
    )
    proc = _run(repo)
    assert proc.returncode == 0, proc.stdout
    _assert_no_ids(proc)


def test_domain_substring_non_match_ignored(repo: Path) -> None:
    _commit(
        repo,
        "notes.md",
        "notzqx-vendor.test not-zqx-vendor.test zqx-vendor.testx a.b localhost\n",
    )
    proc = _run(repo)
    assert proc.returncode == 0, proc.stdout
    _assert_no_ids(proc)


def test_private_url_and_base_url_hosts_hit(repo: Path) -> None:
    _commit(
        repo,
        "notes.md",
        "api https://PRIVATE-REG.EXAMPLE/v1\n"
        "dir https://www.private-dir.example/items\n"
        "bare private-dir.example\n",
    )
    proc = _run(repo)
    assert proc.returncode == 1
    assert f"notes.md:1: private id (length {len('private-reg.example')})" in proc.stdout
    assert f"notes.md:2: private id (length {len('private-dir.example')})" in proc.stdout
    assert f"notes.md:3: private id (length {len('private-dir.example')})" in proc.stdout
    assert "3 hit(s)" in proc.stdout
    _assert_no_ids(proc)


def test_private_domains_and_urls_lists_hit(repo: Path) -> None:
    _commit(
        repo,
        "notes.md",
        "blocked barred-priv.example\nfeed https://FEED.PRIV.EXAMPLE/atom\n",
    )
    proc = _run(repo)
    assert proc.returncode == 1
    assert "notes.md:1" in proc.stdout
    assert "notes.md:2" in proc.stdout
    assert f"length {len('barred-priv.example')}" in proc.stdout
    assert f"length {len('feed.priv.example')}" in proc.stdout
    _assert_no_ids(proc)


def test_public_base_url_host_in_origin_main_ignored(repo: Path) -> None:
    _commit(
        repo,
        "notes.md",
        "public register: https://www.directory.example/search\n",
    )
    proc = _run(repo)
    assert proc.returncode == 0, proc.stdout
    _assert_no_ids(proc)


def test_non_http_urls_relative_paths_and_non_strings_ignored(repo: Path) -> None:
    _commit(
        repo,
        "notes.md",
        "paths /about mailto:info@priv.example priv.example file:///etc/hosts "
        "ftp://ftp.priv.example/dump 123 456 789\n",
    )
    proc = _run(repo)
    assert proc.returncode == 0, proc.stdout
    _assert_no_ids(proc)
