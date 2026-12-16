#!/usr/bin/env python3
"""LG-01/LG-02/LG-742/LG-756/LG-757/LG-758: refuse outgoing diffs carrying private pack data.

Collects every ``id`` / ``*_id`` value, ``domain`` / ``domains`` / ``*_domains`` value, normalized
hostname from ``website``, ``url`` / ``*_url``, and ``urls`` / ``*_urls`` fields, and entity or
provider names from ``name`` / ``legal_name`` / ``provider`` / ``company`` / ``organization`` /
``organisation`` / ``*_name`` fields in the YAML, JSON, JSONL, and CSV files of each private pack
under ``scopes/*/`` (``_example`` is public and skipped; D-003), drops tokens and names that already
occur in the tracked public tree at ``origin/main`` (generic engine words, public domains, and
public names), and checks the added lines of a git diff for whole-word/host/phrase matches. A
matched token is NEVER printed: only file, line number and length. Exit 1 on a hit; exit 0 with
"no private packs; skipped" when no pack is present (a skipped check is not a pass).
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
NAME_KEYS = frozenset({"name", "legal_name", "provider", "company", "organization", "organisation"})
NAME_BATCH_SIZE = 250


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


def _is_name_key(key: str) -> bool:
    return key in NAME_KEYS or key.endswith("_name")


def _normalize_name(raw: str) -> str | None:
    cleaned = " ".join(raw.split())
    if len(cleaned) < 4 or cleaned.isdigit():
        return None
    return cleaned.lower()


def _walk_node(node: Any, ids: set[str] | None, names: set[str] | None) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if isinstance(key, str):
                if ids is not None:
                    if key == "id" or key.endswith("_id"):
                        if isinstance(value, (str, int)) and str(value).strip():
                            ids.add(str(value).strip())
                    elif key == "domain" and isinstance(value, str):
                        host = _normalize_domain(value)
                        if host:
                            ids.add(host)
                    elif (key == "website" or key == "url" or key.endswith("_url")) and isinstance(
                        value, str
                    ):
                        host = _website_host(value)
                        if host:
                            ids.add(host)
                    elif (key == "domains" or key.endswith("_domains")) and isinstance(value, list):
                        for item in value:
                            if isinstance(item, str):
                                host = _normalize_domain(item)
                                if host:
                                    ids.add(host)
                    elif (key == "urls" or key.endswith("_urls")) and isinstance(value, list):
                        for item in value:
                            if isinstance(item, str):
                                host = _website_host(item)
                                if host:
                                    ids.add(host)
                if names is not None and _is_name_key(key) and isinstance(value, str):
                    name = _normalize_name(value)
                    if name:
                        names.add(name)
            _walk_node(value, ids, names)
    elif isinstance(node, list):
        for item in node:
            _walk_node(item, ids, names)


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


def _collect_csv(path: Path, ids: set[str] | None, names: set[str] | None) -> None:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            for row in csv.DictReader(fh):
                for key, value in row.items():
                    if not isinstance(key, str) or not isinstance(value, str):
                        continue
                    header = key.strip().casefold()
                    if ids is not None:
                        if _is_id_header(header):
                            stripped = value.strip()
                            if stripped:
                                ids.add(stripped)
                        elif _is_domain_header(header):
                            for item in re.split(r"[;,\s]+", value):
                                host = _normalize_domain(item)
                                if host:
                                    ids.add(host)
                        elif _is_url_header(header):
                            for item in re.split(r"[;,\s]+", value):
                                host = _website_host(item)
                                if host:
                                    ids.add(host)
                    if names is not None and _is_name_key(header):
                        name = _normalize_name(value)
                        if name:
                            names.add(name)
    except (csv.Error, UnicodeDecodeError, OSError):
        return


def _collect_json(path: Path, ids: set[str] | None, names: set[str] | None) -> None:
    try:
        doc = json.loads(path.read_text(encoding="utf-8-sig"))
        _walk_node(doc, ids, names)
    except (json.JSONDecodeError, UnicodeDecodeError, OSError, RecursionError):
        return


def _collect_jsonl(path: Path, ids: set[str] | None, names: set[str] | None) -> None:
    try:
        with path.open("r", encoding="utf-8-sig") as fh:
            for line in fh:
                text = line.strip()
                if not text:
                    continue
                try:
                    doc = json.loads(text)
                    _walk_node(doc, ids, names)
                except (json.JSONDecodeError, RecursionError):
                    continue
    except (UnicodeDecodeError, OSError):
        return


def _collect_pack_tokens(
    packs: list[Path],
    *,
    collect_id_tokens: bool = True,
    collect_name_tokens: bool = True,
) -> tuple[set[str], set[str]]:
    ids: set[str] | None = set() if collect_id_tokens else None
    names: set[str] | None = set() if collect_name_tokens else None
    for pack in packs:
        for path in sorted([*pack.rglob("*.yaml"), *pack.rglob("*.yml")]):
            try:
                for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")):
                    _walk_node(doc, ids, names)
            except (yaml.YAMLError, UnicodeDecodeError, OSError):
                continue
        for path in sorted(pack.rglob("*.csv")):
            _collect_csv(path, ids, names)
        for path in sorted(pack.rglob("*.json")):
            _collect_json(path, ids, names)
        for path in sorted(pack.rglob("*.jsonl")):
            _collect_jsonl(path, ids, names)
    return ids or set(), names or set()


def collect_ids(packs: list[Path]) -> set[str]:
    ids, _ = _collect_pack_tokens(packs, collect_id_tokens=True, collect_name_tokens=False)
    return ids


def collect_names(packs: list[Path]) -> set[str]:
    _, names = _collect_pack_tokens(packs, collect_id_tokens=False, collect_name_tokens=True)
    return names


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
        tokens.update(re.findall(r"\w+", low))
        tokens.update(t for t in re.split(r"[.\-]", tok) if t)
    return tokens


def _trie_regex(node: dict[str, Any]) -> str:
    prefix: list[str] = []
    while "" not in node and len(node) == 1:
        atom, nxt = next(iter(node.items()))
        prefix.append(atom)
        node = nxt
    has_end = "" in node
    children = sorted(k for k in node if k != "")
    if not children:
        return "".join(prefix)
    parts = [atom + _trie_regex(node[atom]) for atom in children]
    body = parts[0] if len(parts) == 1 else "|".join(parts)
    if has_end:
        tail = f"(?:{body})?"
    elif len(parts) > 1:
        tail = f"(?:{body})"
    else:
        tail = body
    return "".join(prefix) + tail


def _compile_name_patterns(
    names: set[str], batch_size: int = NAME_BATCH_SIZE
) -> list[re.Pattern[str]]:
    if not names:
        return []
    ordered = sorted(names)
    patterns: list[re.Pattern[str]] = []
    for start in range(0, len(ordered), batch_size):
        chunk = ordered[start : start + batch_size]
        root: dict[str, Any] = {}
        for name in chunk:
            cur = root
            for ch in name:
                atom = r"\s+" if ch == " " else re.escape(ch)
                cur = cur.setdefault(atom, {})
            cur[""] = True
        expr = _trie_regex(root)
        patterns.append(re.compile(rf"(?<![\w-])({expr})(?![\w-])", re.IGNORECASE))
    return patterns


def public_names_in_tree(repo: Path, ref: str, names: set[str], pub_tokens: set[str]) -> set[str]:
    if not names:
        return set()
    candidates: set[str] = set()
    for name in names:
        words = re.findall(r"[a-z0-9_]+", name)
        if words and not all(w in pub_tokens for w in words):
            continue
        candidates.add(name)
    if not candidates:
        return set()

    patterns = _compile_name_patterns(candidates)
    found: set[str] = set()
    prefix = f"{ref}:"
    proc = subprocess.Popen(
        ["git", "-C", str(repo), "grep", "-h", "-I", "-e", "", ref, "--", "."],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
    )
    assert proc.stdout is not None and proc.stderr is not None
    try:
        for raw_line in proc.stdout:
            line = raw_line[len(prefix) :] if raw_line.startswith(prefix) else raw_line
            for pat in patterns:
                pos = 0
                while True:
                    m = pat.search(line, pos)
                    if m is None:
                        break
                    norm = " ".join(m.group(1).split()).lower()
                    if norm in candidates:
                        found.add(norm)
                    pos = m.start(1) + 1
    finally:
        stderr_text = proc.stderr.read()
        proc.stdout.close()
        proc.stderr.close()
        rc = proc.wait()
    if rc not in (0, 1):
        raise SystemExit(f"leak_check: git grep failed: {stderr_text.strip()}")

    remaining = candidates - found
    frontier = list(found)
    while frontier and remaining:
        rem_patterns = _compile_name_patterns(remaining)
        newly_found: set[str] = set()
        for text in frontier:
            for pat in rem_patterns:
                pos = 0
                while True:
                    m = pat.search(text, pos)
                    if m is None:
                        break
                    norm = " ".join(m.group(1).split()).lower()
                    if norm in remaining:
                        newly_found.add(norm)
                    pos = m.start(1) + 1
        if not newly_found:
            break
        found.update(newly_found)
        remaining -= newly_found
        frontier = list(newly_found)

    return found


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


def find_hits(
    rows: list[tuple[str, int, str]],
    ids: set[str],
    names: set[str] | None = None,
) -> list[tuple[str, int, int]]:
    if not ids and not names:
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
    if names:
        patterns.extend(_compile_name_patterns(names))
    hits: list[tuple[str, int, int]] = []
    seen_spans: set[tuple[str, int, int, int]] = set()
    for path, lineno, text in rows:
        for pattern in patterns:
            for m in pattern.finditer(text):
                span = (path, lineno, m.start(1), m.end(1))
                if span in seen_spans:
                    continue
                seen_spans.add(span)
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

    ids, names = _collect_pack_tokens(packs)
    ref = _public_ref(repo)
    pub = public_tokens(repo, ref)
    ids -= pub
    names -= public_names_in_tree(repo, ref, names, pub)
    if args.cached:
        diff_args = ["--cached"]
    elif args.rng:
        diff_args = [args.rng]
    else:
        diff_args = ["origin/main...HEAD"]
    hits = find_hits(added_lines(repo, diff_args), ids, names)
    for path, lineno, length in hits:
        print(f"leak_check: {path}:{lineno}: private id (length {length})")
    print(
        f"leak_check: {len(packs)} private pack(s), {len(ids)} private id(s), "
        f"{len(names)} private name(s), {len(hits)} hit(s)"
    )
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
