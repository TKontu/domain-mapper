"""Entity dossier stage 1: source bundle, token report and cost estimate (DOSSIER-1).

Builds, per entity, the input for a later one-pass long-context dossier call. No model is
called here. The pieces:

* :func:`parse_sitemap` reads ``<loc>`` entries of a sitemap or sitemap index (regex over a
  byte-capped body: no entity expansion, no XML parser).
* :func:`rank_sitemap_urls` keeps same-host URLs that are not already in the bundle, puts the
  ones whose path holds a priority-link term first (:func:`core.links.matches_link_terms`) and
  drops consent/login/job links (:func:`core.links.is_deferred_link`).
* :func:`clean_text` removes structural junk with :func:`core.content_cleaner.removed_spans`
  and drops blocks :func:`core.page_boilerplate.is_page_boilerplate` flags.
* :class:`EntityDeduper` drops exact and near-duplicate pages (64-bit simhash over word
  5-shingles, Hamming distance <= :data:`NEAR_DUP_BITS`) and blocks already emitted earlier in
  the same entity's bundle (repeated headers, footers and cookie text).
* :func:`estimate_tokens` is a stated heuristic: ``ceil(chars / CHARS_PER_TOKEN)``.
* :func:`dossier_cost_usd` prices one pass per entity.

Scale: state is per entity and bounded by its page cap (one hash per kept page and block);
pages stream to disk one at a time. Production caller: ``landscape dossier-sources``
(:func:`app.cli.run_dossier_sources`).
"""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Final
from urllib.parse import urlsplit

from core.content_cleaner import removed_spans
from core.links import is_deferred_link, is_on_host, matches_link_terms
from core.page_boilerplate import is_page_boilerplate

CHARS_PER_TOKEN: Final = 4.0
NEAR_DUP_BITS: Final = 3
MIN_BLOCK_CHARS: Final = 40  # shorter blocks are never deduplicated across pages
MAX_SITEMAP_URLS: Final = 5000  # per sitemap body

_LOC = re.compile(rb"<loc>\s*(?:<!\[CDATA\[)?\s*(.*?)\s*(?:\]\]>)?\s*</loc>", re.I | re.S)
_INDEX = re.compile(rb"<sitemapindex\b", re.I)
_PDF = re.compile(r"\.pdf$", re.I)
_BLANKS = re.compile(r"\n{3,}")
_WORD = re.compile(r"\w+", re.UNICODE)
_ENTITIES = {"&amp;": "&", "&lt;": "<", "&gt;": ">", "&quot;": '"', "&apos;": "'"}


@dataclass(frozen=True)
class Sitemap:
    """Page URLs of one sitemap body, or child sitemap URLs when it is an index."""

    urls: tuple[str, ...]
    children: tuple[str, ...]


def parse_sitemap(body: bytes) -> Sitemap:
    """Read at most :data:`MAX_SITEMAP_URLS` ``<loc>`` values from ``body``."""
    locs: list[str] = []
    for match in _LOC.finditer(body):
        text = match.group(1).decode("utf-8", errors="replace").strip()
        for entity, char in _ENTITIES.items():
            text = text.replace(entity, char)
        if text.startswith(("http://", "https://")):
            locs.append(text)
        if len(locs) >= MAX_SITEMAP_URLS:
            break
    if _INDEX.search(body[:4096]):
        return Sitemap(urls=(), children=tuple(locs))
    return Sitemap(urls=tuple(locs), children=())


def is_pdf_url(url: str) -> bool:
    """Whether the path of ``url`` ends in ``.pdf``."""
    return bool(_PDF.search(urlsplit(url).path))


def rank_sitemap_urls(
    urls: Iterable[str],
    *,
    hosts: tuple[str, ...],
    link_terms: tuple[str, ...],
    exclude: set[str],
    cap: int,
) -> list[str]:
    """At most ``cap`` URLs on ``hosts``: term matches first, then the rest, each in input order.

    ``exclude`` holds normalised keys (:func:`url_key`) already in the bundle; duplicates and
    deferred links are dropped. ``link_terms`` are folded (:func:`core.links.fold_link_term`).
    """
    if cap <= 0:
        return []
    ranked: list[str] = []
    rest: list[str] = []
    seen = set(exclude)
    for url in urls:
        key = url_key(url)
        if key in seen or not is_on_host(url, hosts) or is_deferred_link(url):
            continue
        seen.add(key)
        if matches_link_terms(url, "", link_terms):
            ranked.append(url)
            if len(ranked) >= cap:
                break
        elif len(rest) < cap:
            rest.append(url)
    return (ranked + rest)[:cap]


def url_key(url: str) -> str:
    """Scheme-, ``www.``-, query- and trailing-slash-insensitive key of ``url``."""
    parts = urlsplit(url.strip())
    host = (parts.hostname or "").lower().removeprefix("www.")
    return f"{host}{parts.path.rstrip('/') or '/'}"


def clean_text(markdown: str) -> str:
    """Main content of one page's Markdown: junk spans and boilerplate blocks removed."""
    pieces: list[str] = []
    last = 0
    for start, end in removed_spans(markdown):
        pieces.append(markdown[last:start])
        last = end
    pieces.append(markdown[last:])
    blocks = [b.strip() for b in "".join(pieces).split("\n\n")]
    kept = [b for b in blocks if b and not is_page_boilerplate(b)]
    return _BLANKS.sub("\n\n", "\n\n".join(kept)).strip()


def estimate_tokens(text: str) -> int:
    """Heuristic token count: ``ceil(len(text) / CHARS_PER_TOKEN)``."""
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def simhash(text: str) -> int:
    """64-bit simhash of the word 5-shingles of ``text`` (words, if fewer than 5)."""
    words = [w.lower() for w in _WORD.findall(text)]
    shingles = (
        [" ".join(words[i : i + 5]) for i in range(len(words) - 4)] if len(words) >= 5 else words
    )
    weights = [0] * 64
    for shingle in shingles:
        h = int.from_bytes(hashlib.blake2b(shingle.encode(), digest_size=8).digest(), "big")
        for bit in range(64):
            weights[bit] += 1 if h >> bit & 1 else -1
    return sum(1 << bit for bit in range(64) if weights[bit] > 0)


def _norm(text: str) -> str:
    return " ".join(_WORD.findall(text.lower()))


@dataclass
class EntityDeduper:
    """Per-entity duplicate state; feed pages in bundle order."""

    _pages: set[str] = field(default_factory=set)
    _hashes: list[int] = field(default_factory=list)
    _blocks: set[str] = field(default_factory=set)

    def admit(self, text: str) -> tuple[str, str | None]:
        """``(text without repeated blocks, None)``, or ``("", reason)`` for a duplicate page.

        Reasons: ``empty``, ``exact`` (same normalised text), ``near`` (simhash within
        :data:`NEAR_DUP_BITS`), ``repeated`` (every block already emitted).
        """
        norm = _norm(text)
        if not norm:
            return "", "empty"
        digest = hashlib.sha256(norm.encode()).hexdigest()
        if digest in self._pages:
            return "", "exact"
        sh = simhash(norm)
        if any(bin(sh ^ other).count("1") <= NEAR_DUP_BITS for other in self._hashes):
            return "", "near"
        kept: list[str] = []
        for block in text.split("\n\n"):
            key = _norm(block)
            if len(key) >= MIN_BLOCK_CHARS:
                bh = hashlib.sha256(key.encode()).hexdigest()
                if bh in self._blocks:
                    continue
                self._blocks.add(bh)
            kept.append(block)
        if not any(_norm(b) for b in kept):
            return "", "repeated"
        self._pages.add(digest)
        self._hashes.append(sh)
        return "\n\n".join(kept), None


@dataclass(frozen=True)
class DossierPrice:
    """A named model and its per-million-token prices (USD), with the price source."""

    model: str
    input_per_mtok: float
    output_per_mtok: float
    source: str


def dossier_cost_usd(
    input_tokens: list[int],
    price: DossierPrice,
    *,
    output_tokens: int,
    prompt_overhead: int,
    input_cap: int,
) -> float:
    """USD of one pass per entity.

    Input ``min(tokens, input_cap) + prompt_overhead``, output ``output_tokens`` per entity.
    """
    total_in = sum(min(t, input_cap) + prompt_overhead for t in input_tokens)
    total_out = len(input_tokens) * output_tokens
    return (total_in * price.input_per_mtok + total_out * price.output_per_mtok) / 1e6
