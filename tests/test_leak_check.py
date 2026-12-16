"""LG-01/LG-02/LG-742/LG-756/LG-757/LG-758: private-id, domain, and name leak guard over outgoing diffs."""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "leak_check.py"


def _load_module() -> Any:
    spec = importlib.util.spec_from_file_location("leak_check_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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


def test_csv_domain_website_and_suffix_columns_hit(repo: Path) -> None:
    csv_domains = (
        "csv-dom.test",
        "csv-alt.test",
        "csv-multi-a.test",
        "csv-multi-b.test",
        "csv-site.test",
        "csv-web-a.test",
        "csv-web-b.test",
        "csv-profile.test",
        "csv-src-a.test",
        "csv-src-b.test",
    )
    _write(
        repo / "scopes/priv/items.csv",
        "name, Domain ,alt_domain,extra_domains,Website,websites,profile_url,source_urls\n"
        'item1,WWW.CSV-DOM.TEST.,csv-alt.test,"csv-multi-a.test; csv-multi-b.test",'
        "https://www.csv-site.test/home,"
        '"https://csv-web-a.test/1, https://www.csv-web-b.test/2",'
        "https://CSV-PROFILE.TEST/p,"
        '"https://csv-src-a.test/a https://csv-src-b.test/b"\n',
    )
    _commit(
        repo,
        "notes.md",
        "\n".join(
            [
                "dom: csv-dom.test",
                "alt: CSV-ALT.TEST",
                "m1: csv-multi-a.test",
                "m2: csv-multi-b.test",
                "site: https://www.csv-site.test/about",
                "w1: csv-web-a.test",
                "w2: csv-web-b.test",
                "prof: csv-profile.test",
                "s1: https://csv-src-a.test/x",
                "s2: csv-src-b.test",
            ]
        )
        + "\n",
    )
    proc = _run(repo)
    assert proc.returncode == 1
    assert f"{len(csv_domains)} hit(s)" in proc.stdout
    for idx, dom in enumerate(csv_domains, start=1):
        assert f"notes.md:{idx}: private id (length {len(dom)})" in proc.stdout
        assert dom not in proc.stdout.lower()
        assert dom not in proc.stderr.lower()
    _assert_no_ids(proc)


def test_csv_utf8_bom_first_column_hit(repo: Path) -> None:
    bom_path = repo / "scopes/priv/bom.csv"
    bom_path.write_bytes(
        b"\xef\xbb\xbfdomain,url\ncsv-bom-dom.test,https://www.csv-bom-url.test/page\n"
    )
    _commit(repo, "notes.md", "bom1: csv-bom-dom.test\nbom2: CSV-BOM-URL.TEST\n")
    proc = _run(repo)
    assert proc.returncode == 1
    assert f"notes.md:1: private id (length {len('csv-bom-dom.test')})" in proc.stdout
    assert f"notes.md:2: private id (length {len('csv-bom-url.test')})" in proc.stdout
    for dom in ("csv-bom-dom.test", "csv-bom-url.test"):
        assert dom not in proc.stdout.lower()
        assert dom not in proc.stderr.lower()
    _assert_no_ids(proc)


def test_csv_ignores_non_domain_columns_relative_paths_and_non_http_schemes(repo: Path) -> None:
    _write(
        repo / "scopes/priv/other.csv",
        "notes,description,url,urls\n"
        "see ignored-note.test,visit https://ignored-desc.test/x,"
        "/relative/path,"
        '"mailto:info@csv-mail.test; ftp://ftp.csv-ftp.test/dump; javascript:alert(1); /local"\n',
    )
    _commit(
        repo,
        "notes.md",
        "ignored-note.test ignored-desc.test /relative/path "
        "mailto:info@csv-mail.test csv-mail.test ftp.csv-ftp.test javascript:alert(1)\n",
    )
    proc = _run(repo)
    assert proc.returncode == 0, proc.stdout
    _assert_no_ids(proc)


def test_csv_public_domains_in_origin_main_subtracted(repo: Path) -> None:
    _write(
        repo / "scopes/priv/public_overlap.csv",
        "domain,website,base_url\n"
        "barred.example,https://www.alpha-lingua.example/about,https://directory.example/list\n",
    )
    _commit(
        repo,
        "notes.md",
        "public: barred.example alpha-lingua.example directory.example\n",
    )
    proc = _run(repo)
    assert proc.returncode == 0, proc.stdout
    _assert_no_ids(proc)


def test_csv_malformed_empty_and_invalid_utf8_do_not_crash(tmp_path: Path) -> None:
    pack = tmp_path / "scopes" / "priv"
    pack.mkdir(parents=True)
    (pack / "empty.csv").write_text("", encoding="utf-8")
    (pack / "header_only.csv").write_text("domain,website\n", encoding="utf-8")
    (pack / "bad_utf8.csv").write_bytes(b"\xff\xfe\x00invalid")
    (pack / "nul_byte.csv").write_bytes(b"domain\ncsv-nul.test\x00bad\n")
    (pack / "ragged.csv").write_text(
        "domain,website\ncsv-ok.test\ncsv-ok2.test,https://csv-ragged.test/a,extra_col\n",
        encoding="utf-8",
    )
    mod = _load_module()
    ids = mod.collect_ids([pack])
    assert "csv-ok.test" in ids
    assert "csv-ok2.test" in ids
    assert "csv-ragged.test" in ids


def test_csv_id_and_suffix_id_columns_hit_with_bom_and_blank_skip(repo: Path) -> None:
    csv_ids = ("zqx_csv_row_1", "zqx_reg_99", "zqx_prov_42")
    bom_path = repo / "scopes/priv/register.csv"
    bom_path.write_bytes(
        b"\xef\xbb\xbfid,register_id,provider_id,notes\n"
        b" zqx_csv_row_1 , zqx_reg_99 ,zqx_prov_42,ignored_free_text\n"
        b" , , ,another_row\n"
    )
    _commit(
        repo,
        "notes.md",
        "id: zqx_csv_row_1\nreg: zqx_reg_99\nprov: zqx_prov_42\nfree: ignored_free_text\n",
    )
    proc = _run(repo)
    assert proc.returncode == 1
    assert f"{len(csv_ids)} hit(s)" in proc.stdout
    for idx, cid in enumerate(csv_ids, start=1):
        assert f"notes.md:{idx}: private id (length {len(cid)})" in proc.stdout
        assert cid not in proc.stdout.lower()
        assert cid not in proc.stderr.lower()
    _assert_no_ids(proc)


def test_json_nested_ids_domains_and_urls_collected_and_malformed_tolerated(
    tmp_path: Path,
) -> None:
    pack = tmp_path / "scopes" / "priv"
    pack.mkdir(parents=True)
    (pack / "records.json").write_text(
        """{
            "id": "zqx_json_root",
            "items": [
                {
                    "entity_id": "zqx_json_ent_1",
                    "domain": "WWW.JSON-DOM.TEST.",
                    "domains": ["json-list-a.test", "json-list-b.test"],
                    "website": "https://www.json-web.test/home",
                    "url": "https://json-url.test/p",
                    "source_url": "https://json-src.test/api",
                    "urls": ["https://json-u1.test/a"],
                    "extra_urls": ["https://www.json-u2.test/b", "/rel", "mailto:a@b.test"],
                    "name": "ignored_json_name"
                }
            ]
        }""",
        encoding="utf-8",
    )
    (pack / "malformed.json").write_text("{not valid json", encoding="utf-8")
    (pack / "empty.json").write_text("", encoding="utf-8")
    (pack / "bad_utf8.json").write_bytes(b"\xff\xfe\x00not_utf8")
    mod = _load_module()
    ids = mod.collect_ids([pack])
    expected = {
        "zqx_json_root",
        "zqx_json_ent_1",
        "json-dom.test",
        "json-list-a.test",
        "json-list-b.test",
        "json-web.test",
        "json-url.test",
        "json-src.test",
        "json-u1.test",
        "json-u2.test",
    }
    assert expected.issubset(ids)
    assert "ignored_json_name" not in ids


def test_jsonl_records_collected_with_blank_and_malformed_lines_tolerated(
    tmp_path: Path,
) -> None:
    pack = tmp_path / "scopes" / "priv"
    pack.mkdir(parents=True)
    (pack / "stream.jsonl").write_text(
        "\n"
        '{"id": "zqx_jsonl_1", "domain": "jsonl-one.test"}\n'
        "   \n"
        "{malformed json line\n"
        '{"provider_id": "zqx_jsonl_2", "website": "https://www.jsonl-two.test/x", '
        '"url": "https://jsonl-three.test/y", "name": "ignored_jsonl_name"}\n',
        encoding="utf-8",
    )
    (pack / "bad_utf8.jsonl").write_bytes(b"\xff\xfe\x00not_utf8")
    mod = _load_module()
    ids = mod.collect_ids([pack])
    expected = {
        "zqx_jsonl_1",
        "jsonl-one.test",
        "zqx_jsonl_2",
        "jsonl-two.test",
        "jsonl-three.test",
    }
    assert expected.issubset(ids)
    assert "ignored_jsonl_name" not in ids


def test_json_jsonl_and_csv_id_end_to_end_hit_and_public_subtraction(repo: Path) -> None:
    secrets = ("zqx_csv_reg_id", "zqx_json_leak_id", "jsonl-leak.test")
    _write(
        repo / "scopes/priv/regs.csv",
        "register_id\nzqx_csv_reg_id\nexample_topic\n",
    )
    _write(
        repo / "scopes/priv/data.json",
        '{"entity_id": "zqx_json_leak_id", "domain": "barred.example"}\n',
    )
    _write(
        repo / "scopes/priv/events.jsonl",
        '{"id": "alpha_lingua", "website": "https://www.jsonl-leak.test/p"}\n',
    )
    _commit(
        repo,
        "notes.md",
        "pub: example_topic barred.example alpha_lingua\n"
        "csv: zqx_csv_reg_id\n"
        "json: zqx_json_leak_id\n"
        "jsonl: https://JSONL-LEAK.TEST/x\n",
    )
    proc = _run(repo)
    assert proc.returncode == 1
    assert "3 hit(s)" in proc.stdout
    assert f"notes.md:2: private id (length {len('zqx_csv_reg_id')})" in proc.stdout
    assert f"notes.md:3: private id (length {len('zqx_json_leak_id')})" in proc.stdout
    assert f"notes.md:4: private id (length {len('jsonl-leak.test')})" in proc.stdout
    for secret in secrets:
        assert secret not in proc.stdout.lower()
        assert secret not in proc.stderr.lower()
    _assert_no_ids(proc)


def test_collect_names_yaml_json_jsonl_csv_and_filtering(tmp_path: Path) -> None:
    pack = tmp_path / "scopes" / "priv"
    pack.mkdir(parents=True)
    (pack / "entities.yaml").write_text(
        "entities:\n"
        '  - name: "  Zqx   Nordic\\tGroup  "\n'
        '    legal_name: "Zqx Legal Oy"\n'
        '    provider: "Zqx Provider"\n'
        '    company: "Zqx Company"\n'
        '    organization: "Zqx Org One"\n'
        '    organisation: "Zqx Org Two"\n'
        '    display_name: "Zqx Display"\n'
        '    short_name: "abc"\n'
        '    brand_name: "  ab "\n'
        '    code_name: "123456"\n'
        '    alnum_name: "1234zqx"\n'
        '    four_name: "zqx4"\n'
        "    num_name: 99999\n"
        "    null_name: null\n"
        '    notes: "ignored yaml note"\n',
        encoding="utf-8",
    )
    (pack / "bad.yaml").write_text(":\n  - [unterminated", encoding="utf-8")
    (pack / "records.json").write_text(
        '{"company": "Zqx Json Corp", "items": [{"brand_name": "Zqx  Json   Brand", '
        '"provider": {"name": "Zqx Nested Prov"}, "description": "ignored json desc"}]}',
        encoding="utf-8",
    )
    (pack / "bad.json").write_text("{broken", encoding="utf-8")
    (pack / "stream.jsonl").write_text(
        "{bad jsonl\n"
        '{"organisation": "Zqx Jsonl Org", "entity_name": "Zqx Jsonl Ent", "title": "ignored"}\n',
        encoding="utf-8",
    )
    (pack / "vendors.csv").write_bytes(
        b"\xef\xbb\xbfCompany, Legal_Name ,Provider,Organization,Organisation,Brand_Name,Notes\n"
        b'"  Zqx  Csv  Co ","Zqx Csv Legal",Zqx Csv Prov,Zqx Csv Org1,Zqx Csv Org2,Zqx Csv Brand,ignored csv\n'
        b"abc,12345, , , , ,\n"
    )
    (pack / "bad.csv").write_bytes(b"\xff\xfe\x00invalid")

    mod = _load_module()
    names = mod.collect_names([pack])
    expected = {
        "zqx nordic group",
        "zqx legal oy",
        "zqx provider",
        "zqx company",
        "zqx org one",
        "zqx org two",
        "zqx display",
        "1234zqx",
        "zqx4",
        "zqx json corp",
        "zqx json brand",
        "zqx nested prov",
        "zqx jsonl org",
        "zqx jsonl ent",
        "zqx csv co",
        "zqx csv legal",
        "zqx csv prov",
        "zqx csv org1",
        "zqx csv org2",
        "zqx csv brand",
    }
    assert expected.issubset(names)
    for excluded in (
        "abc",
        "ab",
        "123456",
        "12345",
        "99999",
        "ignored yaml note",
        "ignored json desc",
        "ignored",
        "ignored csv",
    ):
        assert excluded not in names


def test_private_names_hit_case_insensitive_and_flexible_whitespace_without_echo(
    repo: Path,
) -> None:
    _write(
        repo / "scopes/priv/names.yaml",
        'entities:\n  - name: "Zqx Nordic Group"\n    brand_name: "Zqx-Solo"\n',
    )
    _write(
        repo / "scopes/priv/names.json",
        '{"company": "Zqx & Sons (Ltd.)"}\n',
    )
    _write(
        repo / "scopes/priv/names.jsonl",
        '{"legal_name": "Zqx Jsonl Partners"}\n',
    )
    _write(
        repo / "scopes/priv/names.csv",
        "Organisation,Provider\nZqx Csv Guild,ZqxSingle\n",
    )
    _commit(
        repo,
        "notes.md",
        "line1: (ZQX   NORDIC\tGROUP) mentioned\n"
        "line2: zqx-solo here\n"
        "line3: see zqx & sons (ltd.) today\n"
        "line4: Zqx  Jsonl  Partners.\n"
        "line5: zqx csv guild and ZQXSINGLE\n",
    )
    proc = _run(repo)
    assert proc.returncode == 1
    assert "6 hit(s)" in proc.stdout
    assert f"notes.md:1: private id (length {len('ZQX   NORDIC\tGROUP')})" in proc.stdout
    assert f"notes.md:2: private id (length {len('zqx-solo')})" in proc.stdout
    assert f"notes.md:3: private id (length {len('zqx & sons (ltd.)')})" in proc.stdout
    assert f"notes.md:4: private id (length {len('Zqx  Jsonl  Partners')})" in proc.stdout
    assert f"notes.md:5: private id (length {len('zqx csv guild')})" in proc.stdout
    assert f"notes.md:5: private id (length {len('ZQXSINGLE')})" in proc.stdout
    for secret in (
        "zqx nordic",
        "zqx-solo",
        "zqx & sons",
        "zqx jsonl",
        "zqx csv guild",
        "zqxsingle",
    ):
        assert secret not in proc.stdout.lower()
        assert secret not in proc.stderr.lower()
    _assert_no_ids(proc)


def test_private_name_boundaries_prevent_substring_false_positives(repo: Path) -> None:
    _write(
        repo / "scopes/priv/names.yaml",
        'entities:\n  - name: "ZqxBrand"\n    company: "Zqx Nordic Group"\n',
    )
    _commit(
        repo,
        "notes.md",
        "xzqxbrand zqxbrandx pre-zqxbrand zqxbrand-post my_zqxbrand zqxbrand_1\n"
        "pre-zqx nordic group zqx nordic group-ltd xzqx nordic group zqx nordic groupx\n",
    )
    proc = _run(repo)
    assert proc.returncode == 0, proc.stdout
    _assert_no_ids(proc)


def test_public_names_in_origin_main_subtracted_with_boundaries(repo: Path) -> None:
    _write(
        repo / "scopes/_example/partners.yaml",
        'entities:\n  - name: "Alpha Lingua Group"\n    company: "LinguaHub"\n',
    )
    _write(repo / "README.md", "status ids: strong weak beta-zqxonly\n")
    _git(repo, "add", "scopes/_example/partners.yaml", "README.md")
    _git(repo, "commit", "-q", "-m", "add public names")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")

    _write(
        repo / "scopes/priv/overlap.yaml",
        "entities:\n"
        '  - name: "Alpha Lingua Group"\n'
        '    short_name: "Alpha Lingua"\n'
        '    company: "LinguaHub"\n'
        '    provider: "zqxonly"\n',
    )
    _commit(repo, "notes.md", "Alpha   Lingua Group and Alpha Lingua and linguahub\n")
    proc = _run(repo)
    assert proc.returncode == 0, proc.stdout

    _commit(repo, "notes2.md", "leaks ZQXONLY here\n")
    proc2 = _run(repo)
    assert proc2.returncode == 1
    assert f"notes2.md:1: private id (length {len('ZQXONLY')})" in proc2.stdout
    assert "zqxonly" not in proc2.stdout.lower()
    assert "zqxonly" not in proc2.stderr.lower()


def test_duplicate_id_and_name_not_double_counted(repo: Path) -> None:
    _write(
        repo / "scopes/priv/dup.yaml",
        'entities:\n  - id: zqx_same_tok\n    name: "zqx_same_tok"\n',
    )
    _commit(repo, "notes.md", "zqx_same_tok\n")
    proc = _run(repo)
    assert proc.returncode == 1
    assert "1 hit(s)" in proc.stdout
    assert "zqx_same_tok" not in proc.stdout.lower()
    assert "zqx_same_tok" not in proc.stderr.lower()
