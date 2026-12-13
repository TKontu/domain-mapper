"""Offline re-check of "phrase absent" silent cells with inflection-aware matching.

A silent cell is "phrase present" when one of its criterion's ``retrieval_hints`` occurs in the
entity's stored chunk text. Exact substring matching under-counts in inflected languages, so this
script re-matches with three methods and reports how many cells move:

- ``exact``: casefolded hint occurs as whole words in casefolded chunk text (the baseline);
- ``substring``: casefolded hint is a substring of the chunk text (suffixes, compound tails);
- ``lemma``: every hint token shares a lemma or stem (simplemma and Snowball, for the configured
  languages) with some chunk token inside one window of ``window`` consecutive chunk tokens;
- ``embed`` (optional): max cosine between a hint and a chunk window from a local multilingual
  sentence-embedding model on CPU reaches a threshold fixed before the run.

Chunks of pages on a domain the pack excludes are not read (SITE-710).

Read-only on the database; network-free once the model is cached. Unwired by design: an offline
audit tool (RV-01, docs/runs/RV-01.md), not part of the production matching path.

Usage::

    uv run --extra embed --with simplemma --with snowballstemmer python scripts/phrase_recheck.py \
        --db REBUILD.sqlite --pack PACK_DIR --cells CELLS.txt --out CELLS.jsonl [--embed]
"""

from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path
from typing import Any

TOKEN = re.compile(r"\w+", re.UNICODE)
MIN_HINT_TOKEN = 3
DEFAULT_LANGS = ("fi", "sv", "en")
SNOWBALL_NAMES = {"fi": "finnish", "sv": "swedish", "en": "english", "de": "german"}

Normalizer = Callable[[str], frozenset[str]]


def tokens(text: str) -> list[str]:
    """Casefolded word tokens of ``text``."""
    return [t.casefold() for t in TOKEN.findall(text)]


def exact_match(hint: str, text: str) -> bool:
    """Baseline: casefolded hint as whole words (no word character on either side)."""
    pat = r"(?<!\w)" + re.escape(hint.casefold()) + r"(?!\w)"
    return re.search(pat, text.casefold()) is not None


def substring_match(hint: str, text: str) -> bool:
    """Casefolded substring match: catches suffixed forms and compounds ending in the hint."""
    return hint.casefold() in text.casefold()


def make_normalizer(langs: Sequence[str] = DEFAULT_LANGS) -> Normalizer:
    """Return token -> set of forms (the token, its lemmas and stems in ``langs``), memoised."""
    import simplemma
    import snowballstemmer

    stemmers = [
        snowballstemmer.stemmer(SNOWBALL_NAMES[lang]) for lang in langs if lang in SNOWBALL_NAMES
    ]
    cache: dict[str, frozenset[str]] = {}

    def forms(tok: str) -> frozenset[str]:
        hit = cache.get(tok)
        if hit is None:
            out = {tok}
            for lang in langs:
                out.add(simplemma.lemmatize(tok, lang=lang).casefold())
            for st in stemmers:
                out.add(st.stemWord(tok))
            hit = cache[tok] = frozenset(out)
        return hit

    return forms


def hint_forms(hint: str, forms: Normalizer) -> list[frozenset[str]]:
    """Form sets of the hint's content tokens (tokens shorter than MIN_HINT_TOKEN dropped)."""
    return [forms(t) for t in tokens(hint) if len(t) >= MIN_HINT_TOKEN]


def lemma_match(hint: str, text: str, forms: Normalizer, window: int = 10) -> bool:
    """True when every hint token shares a form with a chunk token inside one window."""
    need = hint_forms(hint, forms)
    if not need:
        return False
    chunk_forms = [forms(t) for t in tokens(text)]
    for start in range(0, max(1, len(chunk_forms) - window + 1)):
        win = chunk_forms[start : start + window]
        if all(any(h & c for c in win) for h in need):
            return True
    return False


def windows(text: str, size: int = 40, stride: int = 20) -> Iterator[str]:
    """Overlapping token windows of ``text`` (raw tokens joined by spaces)."""
    toks = TOKEN.findall(text)
    if not toks:
        return
    last = max(0, len(toks) - size)
    for start in range(0, last + 1, stride):
        yield " ".join(toks[start : start + size])
    if last % stride:
        yield " ".join(toks[last:])


def summarize(rows: Iterable[dict[str, object]], methods: Sequence[str]) -> dict[str, object]:
    """Aggregate per-cell rows: present/absent per method, moves relative to ``exact``."""
    rows = list(rows)
    out: dict[str, object] = {"cells": len(rows)}
    for m in methods:
        out[f"present_{m}"] = sum(1 for r in rows if r[m])
    base_absent = [r for r in rows if not r["exact"]]
    out["absent_exact"] = len(base_absent)
    for m in methods:
        if m != "exact":
            out[f"moved_{m}"] = sum(1 for r in base_absent if r[m])
    textual = [m for m in methods if m not in ("exact", "embed")]
    if textual:
        moved = sum(1 for r in base_absent if any(r[m] for m in textual))
        out["moved_textual"] = moved
        out["absent_after_textual"] = len(base_absent) - moved
    if "embed" in methods:
        moved = sum(1 for r in base_absent if r["embed"] or any(r[m] for m in textual))
        out["moved_any"] = moved
        out["absent_after_any"] = len(base_absent) - moved
    return out


def _load(
    db: Path, pack: Path, cells: Path
) -> tuple[list[tuple[int, str, str]], dict[str, list[str]], list[str]]:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from core.scope_pack import load_scope_pack

    p = load_scope_pack(pack)
    hints = {k.id: list(k.retrieval_hints) for t in p.rubric.topics for k in t.criteria}
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    out = []
    for line in cells.read_text().split("\n"):
        if not line.strip():
            continue
        eid_s, cid = line.split()
        row = con.execute(
            "select status from assessment where entity_id=? and criterion_id=?"
            " order by id desc limit 1",
            (int(eid_s), cid),
        ).fetchone()
        out.append((int(eid_s), cid, row[0] if row else "missing"))
    return out, hints, [e.domain for e in p.scope.excluded_domains]


_ALLOWED = " and not is_excluded(s.url) and not is_excluded(s.final_url)"


def exclude(con: sqlite3.Connection, domains: Sequence[str]) -> None:
    """Let the chunk queries on ``con`` leave out pages on ``domains`` and their subdomains."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from adapters.crawl_policy import ExcludedDomains

    excluded = ExcludedDomains(domains)
    con.create_function("is_excluded", 1, lambda u: int(excluded.matches(u or "")))


def _retrieved_chunks(con: sqlite3.Connection, eid: int, cid: str) -> list[str]:
    q = (
        "select c.text from assessment_retrieval r join chunk c on c.id=r.chunk_id"
        " left join snapshot s on s.id=c.snapshot_id"
        " where r.assessment_id=(select max(id) from assessment"
        " where entity_id=? and criterion_id=?)" + _ALLOWED + " order by r.rank"
    )
    return [r[0] for r in con.execute(q, (eid, cid))]


def _entity_chunks(con: sqlite3.Connection, eid: int) -> list[str]:
    q = (
        "select c.text from chunk c join snapshot s on s.id=c.snapshot_id"
        " where s.entity_id=?" + _ALLOWED + " order by c.id"
    )
    return [r[0] for r in con.execute(q, (eid,))]


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--pack", type=Path, required=True)
    ap.add_argument("--cells", type=Path, required=True, help="lines 'entity_id criterion_id'")
    ap.add_argument("--out", type=Path, required=True, help="per-cell JSONL (keep private)")
    ap.add_argument("--langs", default=",".join(DEFAULT_LANGS))
    ap.add_argument("--window", type=int, default=10)
    ap.add_argument("--text", choices=("entity", "retrieved"), default="entity")
    ap.add_argument("--embed", action="store_true")
    ap.add_argument(
        "--model", default="sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    )
    ap.add_argument("--threshold", type=float, default=0.70)
    a = ap.parse_args(argv)

    cells, hints, barred = _load(a.db, a.pack, a.cells)
    con = sqlite3.connect(f"file:{a.db}?mode=ro", uri=True)
    exclude(con, barred)
    forms = make_normalizer(tuple(a.langs.split(",")))
    model = None
    if a.embed:
        from sentence_transformers import SentenceTransformer

        model = SentenceTransformer(a.model, device="cpu")
    statuses = Counter(s for _, _, s in cells)
    silent = [(e, c) for e, c, s in cells if s == "silent"]
    methods = ["exact", "substring", "lemma"] + (["embed"] if model is not None else [])
    rows: list[dict[str, object]] = []
    by_entity: dict[int, list[str]] = {}
    emb_cache: dict[str, Any] = {}  # chunk text -> window embeddings, cleared per entity
    last_eid = None
    for eid, cid in silent:
        if eid != last_eid:
            emb_cache.clear()
            last_eid = eid
        hs = hints.get(cid, [])
        chunks = _retrieved_chunks(con, eid, cid) if a.text == "retrieved" else by_entity.get(eid)
        if chunks is None:
            by_entity.clear()  # one entity's text in memory at a time (cells are entity-ordered)
            chunks = by_entity[eid] = _entity_chunks(con, eid)
        row: dict[str, object] = {"entity_id": eid, "criterion_id": cid, "hints": len(hs)}
        row["exact"] = any(exact_match(h, t) for h in hs for t in chunks)
        row["substring"] = any(substring_match(h, t) for h in hs for t in chunks)
        lem = [h for h in hs if any(lemma_match(h, t, forms, a.window) for t in chunks)]
        row["lemma"] = bool(lem)
        row["lemma_hints"] = lem
        if model is not None:
            best = 0.0
            if hs and chunks:
                import numpy as np

                hv = model.encode(hs, normalize_embeddings=True)
                for t in chunks:
                    wv = emb_cache.get(t)
                    if wv is None:
                        wins = list(windows(t))
                        wv = emb_cache[t] = (
                            model.encode(wins, normalize_embeddings=True, batch_size=64)
                            if wins
                            else np.zeros((0, hv.shape[1]))
                        )
                    if len(wv):
                        best = max(best, float(np.max(hv @ wv.T)))
            row["embed_max"] = round(best, 4)
            row["embed"] = best >= a.threshold
        rows.append(row)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    with a.out.open("w") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    summary = summarize(rows, methods)
    summary["cell_statuses"] = dict(statuses)
    summary["text"] = a.text
    summary["no_hints"] = sum(1 for r in rows if not r["hints"])
    print(json.dumps(summary, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
