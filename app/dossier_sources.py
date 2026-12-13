"""``landscape dossier-sources``: per-entity source bundles for the dossier pass (DOSSIER-1).

For each entity of a status (default ``in_scope``) the bundle holds, in order:

1. the pages already in the store (latest snapshot per URL, text rebuilt from its chunks,
   which the crawl already parsed, PDF text included, and stripped of entity boilerplate);
2. when ``web`` is given, own-site sitemap URLs not yet stored, priority-link matches first
   (:func:`core.dossier.rank_sitemap_urls`), fetched live with robots.txt respected and one
   request at a time per host (:class:`LiveWeb`).

At most ``page_cap`` pages per entity are attempted; an entity with more candidates is counted
as capped. Every page is cleaned (:func:`core.dossier.clean_text`) and deduplicated within the
entity (:class:`core.dossier.EntityDeduper`). Output under ``out``::

    <entity_id>/pages.jsonl   one line per page: url, retrieved_utc, sha256, kind, origin,
                              tokens_before, tokens_after, dropped, text (cleaned)
    <entity_id>/bundle.md     kept cleaned pages with URL headers: the dossier input
    entities.jsonl            per-entity counts
    report.json               totals, distribution and the cost estimate

Pages stream to disk one at a time; per entity only the dedupe state is held.
No model is called. Production caller: :func:`app.cli.dossier_sources_cmd`.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import statistics
from collections.abc import Callable, Iterator
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import urlsplit

from sqlalchemy import Engine, text

from adapters.crawl_policy import (
    MAX_ROBOTS_BYTES,
    ExcludedDomains,
    RefusedHosts,
    RobotsPolicy,
    SiteExcludedError,
    SiteRefusedError,
)
from core.dossier import (
    DossierPrice,
    EntityDeduper,
    clean_text,
    dossier_cost_usd,
    estimate_tokens,
    is_pdf_url,
    parse_sitemap,
    rank_sitemap_urls,
    url_key,
)
from core.entity_store import EntityRef
from core.links import www_counterpart

MAX_SITEMAP_BYTES = 5 * 1024 * 1024
MAX_CHILD_SITEMAPS = 5
FALLBACK_SITEMAPS = ("/sitemap.xml", "/sitemap_index.xml")


@dataclass(frozen=True)
class Page:
    """One retrieved page: its final URL, parsed Markdown, retrieval time and body sha256."""

    url: str
    markdown: str
    retrieved_utc: datetime
    sha256: str
    kind: str  # "html" or "pdf"


class Web(Protocol):
    """Live access used for one entity's sitemap pages."""

    def get(self, url: str) -> bytes | None:
        """Body of ``url`` (robots-checked, rate-limited, capped) or None."""

    def page(self, url: str) -> Page | None:
        """Fetch and parse ``url`` (robots-checked, rate-limited) or None."""


@dataclass
class EntityReport:
    entity_id: int
    pages: int = 0
    pdfs: int = 0
    stored_pages: int = 0
    sitemap_pages: int = 0
    sitemap_urls: int = 0
    dropped: int = 0
    failed: int = 0
    capped: bool = False
    tokens_before: int = 0
    tokens_after: int = 0


def stored_pages(engine: Engine, entity_id: int) -> Iterator[Page]:
    """Latest snapshot per URL of ``entity_id`` with chunks, homepage-like (shortest URL) first.

    Text is rebuilt from the chunks in ``seq`` order, skipping any overlap by ``char_start``
    within one ``page``: the offsets restart on each page of a PDF. Pages are joined with a block
    break; chunks without a page number (HTML) count as one page. One snapshot's chunks are read
    at a time.
    """
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT s.id, s.final_url, s.sha256, s.fetched_at, s.content_type FROM snapshot s "
                "WHERE s.entity_id = :e AND s.id = (SELECT MAX(t.id) FROM snapshot t "
                "WHERE t.entity_id = s.entity_id AND t.url = s.url) "
                "AND EXISTS (SELECT 1 FROM chunk c WHERE c.snapshot_id = s.id) "
                "ORDER BY length(s.final_url), s.id"
            ),
            {"e": entity_id},
        ).all()
    for sid, url, sha, fetched, ctype in rows:
        parts: list[str] = []
        end = 0
        last: int | None = None
        with engine.connect() as conn:
            for body, start, stop, number in conn.execute(
                text(
                    "SELECT text, char_start, char_end, page FROM chunk "
                    "WHERE snapshot_id = :s ORDER BY seq"
                ),
                {"s": sid},
            ):
                if number != last:
                    end, last = 0, number
                skip = max(0, end - start)
                if skip < len(body):
                    if parts:  # overlap: join directly; a gap keeps a block break
                        parts.append("" if start < end else "\n\n")
                    parts.append(body[skip:])
                end = max(end, stop)
        when = fetched if isinstance(fetched, datetime) else datetime.fromisoformat(str(fetched))
        kind = "pdf" if "pdf" in (ctype or "").lower() else "html"
        yield Page(url, "".join(parts), when.replace(tzinfo=when.tzinfo or UTC), sha, kind)


def sitemap_urls(web: Web, entity: EntityRef, robots_sitemaps: list[str]) -> list[str]:
    """Page URLs from the robots.txt sitemaps (else the fallback paths), one index level."""
    host = entity.primary_domain
    queue = list(robots_sitemaps) or [f"https://{host}{p}" for p in FALLBACK_SITEMAPS]
    urls: list[str] = []
    children_taken = 0
    while queue:
        body = web.get(queue.pop(0))
        if not body:
            continue
        found = parse_sitemap(body)
        urls.extend(found.urls)
        for child in found.children:
            if children_taken < MAX_CHILD_SITEMAPS:
                queue.append(child)
                children_taken += 1
        if found.urls and not robots_sitemaps:
            break  # the first fallback that answers is enough
    return urls


def build_entity(
    engine: Engine,
    entity: EntityRef,
    out: Path,
    *,
    page_cap: int,
    link_terms: tuple[str, ...],
    web: Web | None,
    robots_sitemaps: Callable[[EntityRef], list[str]] | None = None,
    excluded: ExcludedDomains | None = None,
) -> EntityReport:
    """Write ``out/<id>/pages.jsonl`` and ``bundle.md`` for ``entity``; return its counts.

    No page of an ``excluded`` domain is used, stored ones included (SITE-707).
    """
    excluded = excluded or ExcludedDomains()
    report = EntityReport(entity.id)
    directory = out / str(entity.id)
    directory.mkdir(parents=True, exist_ok=True)
    dedupe = EntityDeduper()
    seen: set[str] = set()
    with (
        (directory / "pages.jsonl").open("w", encoding="utf-8") as lines,
        (directory / "bundle.md").open("w", encoding="utf-8") as bundle,
    ):

        def emit(page: Page, origin: str) -> None:
            before = estimate_tokens(page.markdown)
            kept, dropped = dedupe.admit(clean_text(page.markdown))
            after = estimate_tokens(kept)
            report.pages += 1
            report.pdfs += page.kind == "pdf"
            report.tokens_before += before
            report.tokens_after += after
            report.dropped += dropped is not None
            if origin == "stored":
                report.stored_pages += 1
            else:
                report.sitemap_pages += 1
            record = {
                "url": page.url,
                "retrieved_utc": page.retrieved_utc.astimezone(UTC).isoformat(),
                "sha256": page.sha256,
                "kind": page.kind,
                "origin": origin,
                "tokens_before": before,
                "tokens_after": after,
                "dropped": dropped,
                "text": kept,
            }
            lines.write(json.dumps(record, ensure_ascii=False) + "\n")
            if kept:
                bundle.write(f"\n\n# Source: {page.url}\n\n{kept}\n")

        for page in stored_pages(engine, entity.id):
            if excluded.refuse(page.url):
                continue
            seen.add(url_key(page.url))
            if report.pages >= page_cap:
                report.capped = True
                continue
            emit(page, "stored")
        if web is None:
            return report
        sitemaps = robots_sitemaps(entity) if robots_sitemaps else []
        found = [u for u in sitemap_urls(web, entity, sitemaps) if not excluded.refuse(u)]
        primary = entity.primary_domain.lower()
        room = page_cap - report.pages
        candidates = rank_sitemap_urls(
            found,
            hosts=(primary, www_counterpart(primary)),
            link_terms=link_terms,
            exclude=seen,
            cap=room + 1,
        )
        report.sitemap_urls = len(candidates)
        if len(candidates) > room:
            report.capped = True
        for url in candidates[: max(room, 0)]:
            fetched = web.page(url)
            if fetched is None:
                report.failed += 1
                continue
            emit(fetched, "sitemap")
    return report


def summarise(
    reports: list[EntityReport],
    price: DossierPrice,
    *,
    page_cap: int,
    input_cap: int,
    output_tokens: int,
    prompt_overhead: int,
) -> dict[str, object]:
    """Totals, the after-cleaning token distribution and the dossier cost estimate."""
    after = sorted(r.tokens_after for r in reports)

    def q(p: float) -> int:
        return after[min(len(after) - 1, int(p * len(after)))] if after else 0

    return {
        "entities": len(reports),
        "page_cap": page_cap,
        "pages": sum(r.pages for r in reports),
        "pdfs": sum(r.pdfs for r in reports),
        "stored_pages": sum(r.stored_pages for r in reports),
        "sitemap_pages": sum(r.sitemap_pages for r in reports),
        "dropped_duplicates": sum(r.dropped for r in reports),
        "failed_fetches": sum(r.failed for r in reports),
        "capped_entities": sum(r.capped for r in reports),
        "entities_over_input_cap": sum(t > input_cap for t in after),
        "tokens_before": sum(r.tokens_before for r in reports),
        "tokens_after": sum(after),
        "tokens_after_distribution": {
            "min": after[0] if after else 0,
            "median": int(statistics.median(after)) if after else 0,
            "p90": q(0.9),
            "max": after[-1] if after else 0,
        },
        "estimate": {
            **asdict(price),
            "input_cap": input_cap,
            "prompt_overhead": prompt_overhead,
            "output_tokens": output_tokens,
            "token_heuristic": "ceil(chars / 4)",
            "usd": round(
                dossier_cost_usd(
                    after,
                    price,
                    output_tokens=output_tokens,
                    prompt_overhead=prompt_overhead,
                    input_cap=input_cap,
                ),
                4,
            ),
        },
        "spend_usd": 0,
    }


class LiveWeb:
    """:class:`Web` over the network: robots.txt per origin, one request per host at a time.

    ``wait(url)`` is the shared per-host limiter; ``fetch_html``/``fetch_pdf`` return a parsed
    :class:`Page` or raise. ``get_bytes(url, limit)`` returns ``(status, body)``.
    ``get_robots(url)`` returns ``(status, body, location)`` for one hop without following
    redirects, so :class:`RobotsPolicy` applies the RFC 9309 hop limit (DOSSIER-569 residual);
    without it robots.txt goes through ``get_bytes`` (no redirect handling of its own).
    No address on an ``excluded`` domain is requested, robots.txt included (SITE-707), and none
    on a host that is in ``refused`` (CRAWL-719). A robots.txt refusal is entered there by the
    policy; the three fetch functions enter theirs and raise :class:`SiteRefusedError`.
    """

    def __init__(
        self,
        *,
        user_agent: str,
        wait: Callable[[str], None],
        set_interval: Callable[[str, float], None],
        get_bytes: Callable[[str, int], tuple[int, bytes]],
        fetch_html: Callable[[str], Page],
        fetch_pdf: Callable[[str], Page],
        echo: Callable[[str], None],
        get_robots: Callable[[str], tuple[int, bytes, str | None]] | None = None,
        excluded: ExcludedDomains | None = None,
        refused: RefusedHosts | None = None,
    ) -> None:
        self._ua = user_agent
        self._wait = wait
        self._set_interval = set_interval
        self._get = get_bytes
        self._html = fetch_html
        self._pdf = fetch_pdf
        self._echo = echo
        self._get_robots = get_robots
        self._robots_origin = ""
        self._sitemaps: dict[str, list[str]] = {}
        self._delay_set: set[str] = set()
        self._excluded = excluded or ExcludedDomains()
        self.refused = refused or RefusedHosts()
        self._policy = RobotsPolicy(
            self._fetch_robots, user_agent, excluded=self._excluded, refused=self.refused
        )

    def _fetch_robots(self, url: str) -> tuple[int, bytes, str | None]:
        """RobotsPolicy fetch, one hop: rate-limited; records ``Sitemap:`` lines of a 2xx body.

        Lines are stored under the origin being checked (not the redirect target's), so
        :meth:`sitemaps` finds them after a robots.txt redirect.
        """
        self._wait(url)
        location: str | None = None
        if self._get_robots is not None:
            status, body, location = self._get_robots(url)
        else:
            status, body = self._get(url, MAX_ROBOTS_BYTES)
        if 200 <= status < 300:
            origin = self._robots_origin or url.removesuffix("/robots.txt")
            self._sitemaps[origin] = [
                line.split(":", 1)[1].strip()
                for line in body[:MAX_ROBOTS_BYTES].decode("utf-8", errors="replace").splitlines()
                if line.lower().startswith("sitemap:") and line.split(":", 1)[1].strip()
            ]
        return status, body, location

    def _check(self, url: str) -> bool:
        """RFC 9309 decision from the project policy; applies the host's Crawl-delay once."""
        parts = urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        self._robots_origin = origin
        try:
            allowed = self._policy.allowed(url)
        finally:
            self._robots_origin = ""
        if origin not in self._delay_set:
            self._delay_set.add(origin)
            delay = self._policy.crawl_delay(url)
            if delay:
                self._set_interval(parts.hostname or "", float(delay))
        return allowed

    def sitemaps(self, entity: EntityRef) -> list[str]:
        """``Sitemap:`` lines of the entity homepage's robots.txt."""
        url = f"https://{entity.primary_domain}/"
        self._check(url)
        return list(self._sitemaps.get(f"https://{entity.primary_domain}", []))

    def admit(self, url: str) -> bool:
        """Whether ``url`` may be requested; if so, wait for its host's turn first."""
        if self._excluded.refuse(url):
            self._echo(f"skipped {url} {self._excluded.why(url)}")
            return False
        if not self._check(url):
            reason = self.refused.leave_out(url)
            self._echo(f"skipped {url} " + (f"not asked: {reason}" if reason else "robots"))
            return False
        self._wait(url)
        return True

    def get(self, url: str) -> bytes | None:
        if not self.admit(url):
            return None
        try:
            status, body = self._get(url, MAX_SITEMAP_BYTES)
        except SiteRefusedError as exc:
            self._echo(f"skipped {url} {exc} refused")
            return None
        except Exception as exc:  # noqa: BLE001 - a missing sitemap is not fatal
            self._echo(f"skipped {url} {type(exc).__name__}")
            return None
        if not 200 <= status < 300:
            return None
        if body[:2] == b"\x1f\x8b":
            try:
                with gzip.GzipFile(fileobj=io.BytesIO(body)) as gz:
                    body = gz.read(MAX_SITEMAP_BYTES)
            except OSError:
                return None
        return body

    def page(self, url: str) -> Page | None:
        if not self.admit(url):
            return None
        try:
            fetched = (self._pdf if is_pdf_url(url) else self._html)(url)
        except SiteExcludedError as exc:
            self._echo(f"skipped {url} {exc}")
            return None
        except SiteRefusedError as exc:
            self._echo(f"skipped {url} {exc} refused")
            return None
        except Exception as exc:  # noqa: BLE001 - report and continue
            self._echo(f"error {url} {type(exc).__name__}")
            return None
        self._echo(f"ok {url}")
        return fetched


def page_from_body(url: str, body: bytes, markdown: str, kind: str) -> Page:
    """A :class:`Page` retrieved now, with the sha256 of ``body``."""
    return Page(url, markdown, datetime.now(UTC), hashlib.sha256(body).hexdigest(), kind)
