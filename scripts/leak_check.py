#!/usr/bin/env python3
"""LG-01/LG-02/LG-742/LG-756/LG-757: refuse outgoing diffs carrying private pack ids or domains.

Collects every ``id`` / ``*_id`` value, ``domain`` / ``domains`` / ``*_domains`` value, and
normalized hostname from ``website``, ``url`` / ``*_url``, and ``urls`` / ``*_urls`` fields in the
YAML, JSON, and JSONL files and id/domain/URL columns in the CSV files of each private pack under
``scopes/*/`` (``_example`` is public and skipped; D-003), drops tokens that already occur in the
tracked public tree at ``origin/main`` (generic engine words and public domains), and checks the
added lines of a git diff for whole-word/host matches. A matched token is NEVER printed: only
file, line number and length. Exit 1 on a hit; exit 0 with "no private packs; skipped" when no
pack is present (a skipped check is not a pass).
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

TOKEN_RE = r"[A-Za-z0-9_][A-Za-z0-9_.\-]*"


def _git(repo: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=False
    )
    if check and proc.returncode not in (0, 1):
        raise SystemExit(f"leak_check: git {args[0]} failed: {proc.stderr.strip()}")
    return proc.stdout


def _normalize_domain(raw: str) -> str | None:
    host = raw.strip().lower().rstrip(".")
    if host.startswith("www."):
        host = host[4:]
    if "." in host and len(host) >= 4 and not any(c.isspace() for c in host):
        return host
    return None


def _website_host(raw: str) -> str | None:
    text = raw.strip()
    if not text or text.startswith("/"):
        return None
    if "://" in text:
        try:
            parsed = urlsplit(text)
        except ValueError:
            return None
        if parsed.scheme.lower() not in ("http", "https"):
            return None
    else:
        head = text.split("/", 1)[0]
        if ":" in head:
            _, port = head.split(":", 1)
            if not port.isdigit():
                return None
        try:
            parsed = urlsplit(f"https://{text}")
        except ValueError:
            return None
    if not parsed.hostname:
        return None
    return _normalize_domain(parsed.hostname)


def _walk_ids(node: Any, out: set[str]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str):
                if key == "id" or key.endswith("_id"):
                    if isinstance(value, (str, int)) and str(value).strip():
                        out.add(str(value).strip())
                elif key == "domain" and isinstance(value, str):
                    host = _normalize_domain(value)
                    if host:
                        out.add(host)
                elif (key == "website" or key == "url" or key.endswith("_url")) and isinstance(
                    value, str
                ):
                    host = _website_host(value)
                    if host:
                        out.add(host)
                elif (key == "domains" or key.endswith("_domains")) and isinstance(value, list):
                    for item in value:
                        if isinstance(item, str):
                            host = _normalize_domain(item)
                            if host:
                                out.add(host)
                elif (key == "urls" or key.endswith("_urls")) and isinstance(value, list):
                    for item in value:
                        if isinstance(item, str):
                            host = _website_host(item)
                            if host:
                                out.add(host)
            _walk_ids(value, out)
    elif isinstance(node, list):
        for item in node:
            _walk_ids(item, out)


def private_packs(scopes_dir: Path) -> list[Path]:
    if not scopes_dir.is_dir():
        return []
    return sorted(
        p for p in scopes_dir.iterdir() if p.is_dir() and not p.name.startswith(("_", "."))
    )


def _is_id_header(header: str) -> bool:
    return header == "id" or header.endswith("_id")


def _is_domain_header(header: str) -> bool:
    return header in ("domain", "domains") or header.endswith(("_domain", "_domains"))


def _is_url_header(header: str) -> bool:
    return header in ("website", "websites", "url", "urls") or header.endswith(("_url", "_urls"))


def _collect_csv_ids(path: Path, out: set[str]) -> None:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                for key, value in row.items():
                    if not isinstance(key, str) or not isinstance(value, str):
                        continue
                    header = key.strip().casefold()
                    if _is_id_header(header):
                        stripped = value.strip()
                        if stripped:
                            out.add(stripped)
                    elif _is_domain_header(header):
                        for item in re.split(r"[;,\s]+", value):
                            host = _normalize_domain(item)
                            if host:
                                out.add(host)
                    elif _is_url_header(header):
                        for item in re.split(r"[;,\s]+", value):
                            host = _website_host(item)
                            if host:
                                out.add(host)
    except (csv.Error, UnicodeDecodeError, OSError):
        return


def _collect_json_ids(path: Path, out: set[str]) -> None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        _walk_ids(doc, out)
    except (json.JSONDecodeError, UnicodeDecodeError, OSError, RecursionError):
        return


def _collect_jsonl_ids(path: Path, out: set[str]) -> None:
    try:
        with path.open("r", encoding="utf-8-sig") as fh:
            for line in fh:
                text = line.strip()
                if not text:
                    continue
                try:
                    doc = json.loads(text)
                    _walk_ids(doc, out)
                except (json.JSONDecodeError, RecursionError):
                    continue
    except (UnicodeDecodeError, OSError):
        return


def collect_ids(packs: list[Path]) -> set[str]:
    ids: set[str] = set()
    for pack in packs:
        for path in sorted([*pack.rglob("*.yaml"), *pack.rglob("*.yml")]):
            try:
                for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")):
                    _walk_ids(doc, ids)
            except (yaml.YAMLError, UnicodeDecodeError, OSError):
                continue
        for path in sorted(pack.rglob("*.csv")):
            _collect_csv_ids(path, ids)
        for path in sorted(pack.rglob("*.json")):
            _collect_json_ids(path, ids)
        for path in sorted(pack.rglob("*.jsonl")):
            _collect_jsonl_ids(path, ids)
    return ids


def public_tokens(repo: Path, ref: str) -> set[str]:
    out = _git(repo, "grep", "-h", "-o", "-I", "-E", TOKEN_RE, ref, "--", ".")
    tokens: set[str] = set()
    for line in out.splitlines():
        # git grep prefixes "<ref>:" on each line for tree searches.
        tok = line.split(":", 1)[1] if line.startswith(f"{ref}:") else line
        low = tok.lower()
        tokens.add(tok)
        tokens.add(low)
        norm = _normalize_domain(low)
        if norm:
            tokens.add(norm)
        tokens.update(re.findall(r"\w+", tok))
        tokens.update(t for t in re.split(r"[.\-]", tok) if t)
    return tokens


def _public_ref(repo: Path) -> str:
    for ref in ("origin/main", "HEAD"):
        if _git(repo, "rev-parse", "--verify", "-q", ref, check=False).strip():
            return ref
    return "HEAD"


def added_lines(repo: Path, diff_args: list[str]) -> list[tuple[str, int, str]]:
    out = _git(repo, "diff", "--no-color", "--no-ext-diff", "-U0", *diff_args)
    rows: list[tuple[str, int, str]] = []
    path = "?"
    lineno = 0
    for line in out.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else line[4:]
        elif line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            lineno = int(m.group(1)) if m else 0
        elif line.startswith("+"):
            rows.append((path, lineno, line[1:]))
            lineno += 1
    return rows


def find_hits(rows: list[tuple[str, int, str]], ids: set[str]) -> list[tuple[str, int, int]]:
    if not ids:
        return []
    plain = sorted((i for i in ids if "." not in i), key=len, reverse=True)
    domains = sorted((i for i in ids if "." in i), key=len, reverse=True)
    patterns: list[re.Pattern[str]] = []
    if plain:
        patterns.append(
            re.compile(r"(?<![\w])(" + "|".join(re.escape(i) for i in plain) + r")(?![\w])")
        )
    if domains:
        patterns.append(
            re.compile(
                r"(?<![\w-])(" + "|".join(re.escape(d) for d in domains) + r")(?![\w-])",
                re.IGNORECASE,
            )
        )
    hits: list[tuple[str, int, int]] = []
    for path, lineno, text in rows:
        for pattern in patterns:
            for m in pattern.finditer(text):
                hits.append((path, lineno, len(m.group(1))))
    return hits


def _default_scopes(repo: Path) -> Path:
    top = Path(_git(repo, "rev-parse", "--show-toplevel").strip() or repo)
    primary = top / "scopes"
    if private_packs(primary):
        return primary
    common = Path(_git(repo, "rev-parse", "--git-common-dir").strip() or ".git")
    if not common.is_absolute():
        common = top / common
    fallback = common.resolve().parent / "scopes"
    return fallback if private_packs(fallback) else primary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", type=Path, default=Path.cwd())
    ap.add_argument("--scopes-dir", type=Path, default=None)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--cached", action="store_true", help="check the staged diff")
    mode.add_argument("--range", dest="rng", help="check A..B (default origin/main...HEAD)")
    args = ap.parse_args(argv)

    repo: Path = args.repo
    scopes = args.scopes_dir or _default_scopes(repo)
    packs = private_packs(scopes)
    if not packs:
        print("leak_check: no private packs; skipped (skipped is not a pass: nothing was checked)")
        return 0

    ids = collect_ids(packs)
    ids -= public_tokens(repo, _public_ref(repo))
    if args.cached:
        diff_args = ["--cached"]
    elif args.rng:
        diff_args = [args.rng]
    else:
        diff_args = ["origin/main...HEAD"]
    hits = find_hits(added_lines(repo, diff_args), ids)
    for path, lineno, length in hits:
        print(f"leak_check: {path}:{lineno}: private id (length {length})")
    print(f"leak_check: {len(packs)} private pack(s), {len(ids)} private id(s), {len(hits)} hit(s)")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
