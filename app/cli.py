"""``landscape`` command-line entry point (Typer).

Each pipeline stage (ARCHITECTURE.md §4) is a subcommand sharing the same options. Stage bodies
are unwired by design until their own todo.md rows; ``--dry-run`` prints the resolved plan.
``validate`` (SP-02) and ``schema`` (SP-03) are not stages: they load/summarize a scope pack and
export its JSON Schemas.

``crawl`` (CL-01, CR-04, CR-05) runs for explicit ``--url`` values, or with none for the
homepage ``https://<primary_domain>/`` of each entity of the scope pack's id in id order (at most
``--limit`` entities, which counts entities rather than URLs), then that entity's
``crawl.priority_paths`` in listed order, stopping at ``crawl.max_pages`` distinct pages per
entity (default: homepage only). A page that repeats one already taken does not count; at most
twice ``crawl.max_pages`` pages are requested, a retry aside (CRAWL-711). ``--entity-scheme http``
builds those entity URLs as ``http://`` instead, a test/live aid for loopback fakes; it exits 2
with ``--url`` and stays ``https`` by default. Entities are paged by
:func:`core.entity_store.iter_entities` so one page is in memory.
Each URL goes through the robots.txt check (CR-02), per-host rate limit,
:class:`~adapters.firecrawl.FirecrawlFetcher` over the stdlib transport, then
:func:`~core.ingest.ingest_page` with a :class:`~adapters.blob_store.FilesystemBlobStore` rooted at
``RAW_STORE_DIR`` and the entity's id as ``entity_id``. URLs run sequentially, one body in memory
at a time. A fetched response whose status is outside 200-299 writes nothing; it prints
``skipped <url> status=<code>``, is not a failure, and the crawl continues with the next URL.
A 403, a 429 or a challenge page, robots.txt included, ends that host for the run (CRAWL-719): its
other addresses print ``skipped <url> not asked: <reason>`` and are never requested or retried.
A transient fetcher transport error prints ``retry <url> <ErrorName>: <detail>``, sleeps
:data:`CRAWL_RETRY_BACKOFF_S`, waits on the per-host limiter and fetches the URL once more; the
second outcome is handled as above (or as an error).
With ``crawl.max_documents`` above 0 (SO-01) each entity's same-site PDF links are then fetched by
:class:`~adapters.document_fetcher.DocumentFetcher` and parsed by
:class:`~adapters.mineru.MineruParser` (``MINERU_URL``; unset exits 2 before any fetch).

``rechunk`` (EQ-06) re-chunks an entity's stored snapshots from their raw blobs (no fetch; stored
PDFs go to the parser service when ``MINERU_URL`` is set) with the current chunker via
:func:`~core.rechunk.rechunk_entity`, then strips boilerplate, printing
``entity <id> snapshots S chunks_before B chunks_after A stripped K`` per entity and a total line;
an entity with chunks that an answer, profile or presence row cites is refused and a missing blob
is reported (exit 1 for either).
With ``--keep-answers`` (REPARSE-722) none is refused: unchanged chunks keep id and vector, and
citations move to the new chunk with their quote (:func:`~core.rechunk.rechunk_keeping_answers`).

``web-search`` (DS-01) runs one query against SearXNG (``SEARXNG_URL``) and prints
``<rank>\t<url>\t<title>`` per result. With ``--save`` (DS-02) each result is also written as one
``candidate`` row (channel ``search``) via :func:`~core.candidate_store.record_candidates`.

``resolve`` (RV-01) is read-only: it groups unresolved ``candidate`` rows by normalised domain via
:func:`~core.resolve.group_candidates` and prints ``<domain>\t<count>\t<name>`` lines, then
``domains N candidates M`` and, when nonzero, ``skipped K``. With ``--apply`` (RV-02) it instead
links them to ``entity`` rows of the scope pack's id via :func:`~core.resolve.apply_resolution`
and prints ``created C linked L skipped K``.

``screen`` (SC-02) streams the scope's ``unscreened`` entities in id order and classifies each
with the small local model via :func:`~core.screen.screen_entity` over that entity's stored chunk
text. One ``screen_result`` row is written and the entity status moved to ``in_scope``,
``out_of_scope``, ``borderline`` or ``insufficient_text`` (SC-06: too little text to decide) in one
transaction per entity. It prints ``ok <id> <status> <confidence> <segments>``,
``skipped <id> no-text`` for an entity without chunk text, and
``error <id> <ErrorName>: <message>`` for invalid model output or a failed call (the entity stays
``unscreened`` and the run exits 1). Spend is capped per run by ``DM_LLM_BUDGET_USD`` (LB-01):
``LlmBudgetExceeded`` stops screening, leaving that and later entities ``unscreened``; they are
no errors but counted as ``not_done`` and on one stderr line (CAP-701). The last line is
``screened S skipped K errors E``. ``--rescreen-changed`` (SC-03) also takes screened
entities whose sampled text or prompt version changed since their last verdict, and prints
``unchanged U`` before it.

``index`` (IX-02, IX-05) embeds pending chunks: settings load, the embedder builds through the
test seam :func:`_make_embedder` (``build_embedder(settings, model)``), a ``run`` row (stage
``index``) opens via :func:`_open_run`, and :func:`~core.embed_store.embed_pending_chunks` runs
with the ``--model``/``--batch-size``/``--limit`` options. On success it prints ``embedded <n>
batches <m>``; on ``EmbeddingError``/``EmbedStoreError`` it prints ``error <ErrorName>: <message>``
on stderr, closes the run ``failed`` and exits 1. A ``ValueError`` building the embedder (an
unconfigured service) prints ``error: <message>`` on stderr and exits 2 before any run row exists;
any other error or interrupt after the run opens closes it ``failed`` before propagating.

``search`` (IX-04) prints one line per BM25 hit from :func:`~core.keyword_search.search_chunks`:
``<score> chunk <chunk_id> snapshot <snapshot_id> seq <seq>`` plus `` <heading > ...`` when the
chunk has a heading path, or ``no hits`` on stdout when it has none. Read-only: no ``run`` row and
nothing is written. Exit 2 on an empty or whitespace query or a ``--limit`` below 1, before the
database is opened.

``export`` (AS-12) writes the ``assessments`` current view (AS-11) to ``--out`` as JSON Lines:
one object per latest assessment with its evidence, in :func:`~core.assessment_store.
current_assessments` order and filtered the same way. Rows are written one at a time to
``<out>.tmp``, renamed to ``<out>`` on success, then ``exported N assessments to PATH`` prints
(N may be 0, exit 0). A format other than ``json``, a missing scope or an unwritable output
directory exits 2 and leaves no ``PATH``.
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import csv
import dataclasses
import functools
import hashlib
import heapq
import io
import json
import math
import os
import re
import shlex
import sqlite3
import subprocess
import time
from collections import Counter, deque
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from functools import partial
from itertools import batched, chain, islice
from pathlib import Path
from typing import Annotated, Any, BinaryIO, Final, Literal, NoReturn, cast
from urllib.parse import unquote, urlsplit

import typer
from pydantic import ValidationError
from sqlalchemy import func, inspect, select, update
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.orm import Session, aliased

from adapters.accreditation_csv import CsvAccreditationRegister
from adapters.blob_store import BlobNotFound, BlobStoreError, FilesystemBlobStore, raw_store_root
from adapters.business_csv import CsvBusinessRegister
from adapters.certificate_search import TIMEOUT_S as CERTIFICATE_TIMEOUT_S
from adapters.certificate_search import USER_AGENT as CERTIFICATE_USER_AGENT
from adapters.certificate_search import (
    CertificateSearch,
    CertificateSearchError,
    SearchSpec,
    name_relation,
    query_text,
)
from adapters.ch_api import OGL_NOTICE, ChApiRegister
from adapters.crawl_policy import (
    ExcludedDomains,
    ExcludingFetcher,
    FetchBarred,
    HostRateLimiter,
    RefusalFetcher,
    RefusedHosts,
    RobotsPolicy,
    SiteExcludedError,
    SiteRefusedError,
    refusal,
)
from adapters.document_fetcher import DocumentFetcher, DocumentSkippedError, PageFetcher
from adapters.embedding import Embedder, EmbeddingError, Reranker, build_embedder, build_reranker
from adapters.fetcher import (
    DEFAULT_MAX_BYTES,
    Fetcher,
    FetchError,
    FetchResult,
    TransientFetchError,
)
from adapters.firecrawl import FirecrawlFetcher
from adapters.firecrawl import Transport as PostTransport
from adapters.html_parser import DEFAULT_MAX_BYTES as HTML_MAX_BYTES
from adapters.html_parser import HtmlParser
from adapters.http_transport import get_capped, get_robots, make_post_transport, probe_redirect
from adapters.llm import (
    LLM,
    BudgetedLLM,
    DbTarget,
    LlmBudgetExceeded,
    LlmError,
    LlmNoText,
    LlmSchemaError,
    LlmTruncated,
    Reasoning,
    ReasoningEffort,
    RunSpend,
    Transport,
    build_llm,
    build_named_llm,
    read_ledger_total,
    reasoning_fields,
)
from adapters.mineru import MineruError, MineruParser
from adapters.parser import ParsedDocument, ParseError
from adapters.pdf_text import TextLayerParser, TextLayerUnusable
from adapters.registers import BusinessRecord, RegisterError, TenderAward
from adapters.scb_api import ScbApiRegister
from adapters.scope_document import Page as ScopeDocumentPage
from adapters.scope_document import ScopeDocumentError, read_pages
from adapters.search import SearchError, SearchQuery
from adapters.searxng import SearxngSearch
from adapters.ted_api import MAX_BYTES as TED_MAX_BYTES
from adapters.ted_api import TedSearch
from adapters.ted_notice import MAX_BYTES as NOTICE_MAX_BYTES
from adapters.ted_notice import NoticeFiles, NoticeTransport, own_host
from adapters.ytj_api import YtjApiRegister
from app import dossier_sources
from app.compare import CompareError, render_compare
from app.market import render_market
from app.matrix import render_matrix
from app.method import render_method
from app.mosaic import (
    entity_slug,
    filter_by_layers,
    filter_by_segments,
    is_own_page,
    render_entity_page,
    render_mosaic,
    strip_marker,
)
from app.mosaic import (
    knowable_only as apply_knowable_only,
)
from core import assess as assess_mod
from core import assess_staged, cost_estimate, inventory_verify, model_routing, review_site
from core import attribute_extract as attribute_extract_mod
from core import capability_extend as capability_extend_mod
from core import capability_gaps as capability_gaps_mod
from core import capability_map as capability_map_mod
from core import cell_flag as cell_flag_mod
from core import document_owner as document_owner_mod
from core import dossier_extract as dossier_extract_mod
from core import entity_duplicates as entity_duplicates_mod
from core import entity_merge as entity_merge_mod
from core import label_judge as label_judge_mod
from core import operator_statements as operator_statements_mod
from core import presence_extract as presence_extract_module
from core import scope_lines as scope_lines_mod
from core import screen as screen_mod
from core import silent_audit as silent_audit_mod
from core import site_columns as site_columns_mod
from core import support_check as support_check_mod
from core import topic_map as topic_map_mod
from core import understand as understand_mod
from core import understand_mapreduce as mapreduce_mod
from core import unit_rows as unit_rows_mod
from core import verify as verify_mod
from core.aggregate import TopicScore, criterion_applies, score_topics
from core.assess import SILENT, AssessError, extract_criterion, moved_count, section_places
from core.assessment_store import (
    BASIS_ASSERTED,
    BASIS_STATED,
    PIPELINE_STAGED,
    AssessmentVoteRow,
    CurrentAssessment,
    CurrentEvidence,
    current_assessments,
    iter_current_assessments,
    record_assessment,
    write_assessment,
)
from core.attribute_extract import (
    AttributeExtractError,
    AttributeExtraction,
    attribute_query,
    extract_attribute,
    store_attribute_extraction,
)
from core.attribute_store import (
    AttributeValueRow,
    attribute_evidence_many,
    attribute_value_receipts_many,
    current_attribute_value_rows_many,
    current_attribute_values,
    current_attribute_values_many,
    record_attribute_value,
)
from core.attribute_store import (
    _checked_value as _checked_attribute_value,
)
from core.boilerplate import strip_entity_boilerplate
from core.brief_store import CurrentBrief, EntityBriefRow, current_briefs
from core.candidate_list import CandidateListError, load_candidate_list
from core.candidate_store import Candidate, NewCandidate, record_candidates
from core.cell_state import cell_state, row_cell_state
from core.chunk_store import PRESENT_CHUNK_SQL, ChunkRow, present_chunk
from core.chunking import Chunk
from core.claim_check import (
    CONFIRMED,
    OUTCOMES,
    RegisterCheck,
    check_entity,
    find_source,
    latest_checks,
    normalise_name,
    register_params,
    scope_filter,
    verify_claims,
)
from core.config import GATEWAY_PROVIDER, Settings, load_settings
from core.digest import DEFAULT_CAP as DIGEST_DEFAULT_CAP
from core.digest import SiteDigest, build_digest, iter_digests, same_content_as_built
from core.discovery_recall import (
    ReferenceFileError,
    discovery_recall,
    iter_candidate_urls,
    load_reference,
)
from core.dossier import DossierPrice, estimate_tokens
from core.embed_store import EmbedStats, EmbedStoreError, embed_pending_chunks, pending_chunks
from core.entity_identifier_store import (
    CONFIDENCES,
    EntityIdentifierRow,
    Identifier,
    check_identifier,
    checkable,
    identifiers_many,
    normalise_confidence,
    record_identifier,
)
from core.entity_name import is_title_form, record_name_origin, resolve_name
from core.entity_store import (
    STATUS_MERGED,
    STATUS_UNSCREENED,
    Entity,
    EntityRef,
    count_entities_by_status,
    entity_ids_with_status,
    iter_entities,
    not_merged_entity,
    scope_entity_ids,
    undecided_line,
)
from core.eval_metrics import OVERALL, CriterionMetrics, compute_metrics
from core.eval_thresholds import (
    UNGATED,
    GateReportError,
    Thresholds,
    ThresholdsError,
    check_gate,
    gate_report,
    load_gate_report,
    load_gate_verdict,
    load_thresholds,
)
from core.evidence_audit import build_report, frames, load_sample, sample_current_ids
from core.gold_adjudicate import adjudicate
from core.gold_anchor import pick_anchor, read_anchor, write_anchor
from core.gold_import import import_labels
from core.gold_pages import write_gold_pages
from core.gold_pick import (
    CLEAN_PURPOSE,
    CLEAN_SCHEMA,
    GOLD_PICK_STAGE,
    GoldPickError,
    Judge,
    make_cloud_judge,
    pick_cells,
    write_cells,
)
from core.gold_set import GoldSetError, load_gold_set
from core.implied_practice import STAGE as INFER_PRACTICES_STAGE
from core.implied_practice import infer_practices
from core.inference_store import Premise, inference_many, record_inferred
from core.ingest import IngestResult, NonSuccessStatusError, ingest_page
from core.keyword_search import search_chunks
from core.links import (
    entity_crawl_key,
    extract_anchors,
    fold_link_term,
    is_deferred_link,
    is_homepage_version,
    is_on_host,
    matches_link_terms,
    www_counterpart,
)
from core.llm_calls import CostSummaryRow, summarise_llm_calls
from core.log import configure_logging
from core.migrate import migrate_or_read
from core.page_repeats import MAX_REPEATS_IN_A_ROW, TakenPages
from core.parse_chunk import parse_and_chunk
from core.presence_extract import CompiledTerms, compile_terms, extract_presence
from core.presence_store import (
    PRESENCE_TYPES,
    check_presence,
    layer_ids_for,
    presence_evidence_many,
    presences_many,
    record_presence,
)
from core.publish import PublishError, build_bundle
from core.recall import MAX_LIMIT as RECALL_MAX_LIMIT
from core.recall import RecallError, recall_candidates, validate_request
from core.recapture import iter_candidate_observations, recapture_estimates
from core.rechunk import RechunkResult, rechunk_entity, rechunk_keeping_answers
from core.resolve import ApplySummary, apply_resolution, group_candidates, normalize_domain
from core.retrieve import (
    _with_texts,
    carried_evidence,
    chunk_labels,
    chunk_neighbours,
    retrieve_evidence,
)
from core.runs import (
    DONE,
    FAILED,
    FINISHED,
    PENDING,
    RUNNING,
    Run,
    StageRunner,
    WorkUnit,
    create_all,
    create_db_engine,
)
from core.scope_pack import (
    PRESENCE,
    PRESENCE_NOT_STATED,
    Attribute,
    CrawlPolicy,
    Criterion,
    Rubric,
    ScopePack,
    ScopePackError,
    formal_notice_ages,
    load_scope_pack,
    scope_pack_json_schemas,
)
from core.screen import ScreenError, ScreenResult, screen_entity
from core.screen_store import (
    DEFAULT_MAX_CHARS,
    SCREENED_STATUSES,
    STATUS_BORDERLINE,
    STATUS_IN_SCOPE,
    STATUS_OUT_OF_SCOPE,
    ScreenOverride,
    ScreenReview,
    is_screen_owed,
    iter_screen_reviews,
    latest_screen_segments,
    latest_screen_segments_many,
    load_entity_text,
    record_screen_result,
    reopen_owed_unit,
    set_screen_status,
)
from core.search_receipt import Receipt, search_receipts
from core.silent_breakdown import CAUSES, Breakdown, silent_breakdown
from core.snapshot_diff import SnapshotDiffError, diff_entity_runs, stale_assessments
from core.snapshot_store import SnapshotRow, latest_snapshot_ids
from core.source_catalogue import SeedSummary, Source, seed_sources
from core.source_tier import (
    SOURCE_TIERS,
    chunk_pages,
    chunk_sources,
    formal_documents,
    labels_changed,
)
from core.tender_match import (
    LEGAL_FORMS,
    AwardMatch,
    AwardOutcome,
    MatchEntity,
    award_outcome,
    in_window,
    known_notices,
    match_award,
    normalise_supplier,
    record_award_match,
    track_records_many,
    window_start,
)
from core.understand import UnderstandError, store_understanding, understand_entity
from core.verify import route, verify_extraction

STAGES: tuple[str, ...] = (
    "discover",
    "resolve",
    "screen",
    "crawl",
    "parse",
    "index",
    "assess",
    "attributes",
    "verify",
    "aggregate",
    "synthesize",
    "publish",
)

_SECRET_FIELDS = frozenset({"cloud_api_key", "llm_gateway_api_key"})

app = typer.Typer(help="Domain Mapper pipeline stages.", no_args_is_help=True)

_LOG_LEVELS = ("CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG")


@app.callback()
def _configure(
    log_level: Annotated[
        str,
        typer.Option(
            "--log-level",
            envvar="DM_LOG_LEVEL",
            help="Root log level (CRITICAL, ERROR, WARNING, INFO, DEBUG).",
        ),
    ] = "INFO",
) -> None:
    """Configure structured one-line logging to stderr once per invocation (RT-02)."""
    level = log_level.strip().upper()
    if level not in _LOG_LEVELS:
        typer.echo(f"error: invalid log level {log_level}", err=True)
        raise typer.Exit(2)
    configure_logging(level)


ScopeOpt = Annotated[Path, typer.Option("--scope", help="Scope pack directory.")]
LayerOpt = Annotated[str | None, typer.Option("--layer", help="Market layer to run.")]
LimitOpt = Annotated[int | None, typer.Option("--limit", min=1, help="Max entities to process.")]
IndexModelOpt = Annotated[
    str, typer.Option("--model", help="Embedding model name passed to the embedding service.")
]
IndexBatchSizeOpt = Annotated[
    int, typer.Option("--batch-size", min=1, help="Chunks per embed call (default 64).")
]
IndexLimitOpt = Annotated[
    int | None, typer.Option("--limit", min=0, help="Max chunks to embed; 0 embeds none.")
]
DryRunOpt = Annotated[bool, typer.Option("--dry-run", help="Print the plan and exit.")]
JobsOpt = Annotated[
    int, typer.Option("--jobs", min=1, max=8, help="Concurrent screen LLM calls (1-8).")
]


UrlOpt = Annotated[
    list[str] | None,
    typer.Option(
        "--url",
        help="URL to crawl (repeatable; without it, each entity homepage is crawled).",
    ),
]


class GateConfidence(StrEnum):
    """``assess --staged --gate-confidence`` levels (CV-14); only ``medium`` (``low`` removed)."""

    medium = "medium"


class EntityScheme(StrEnum):
    """Scheme for entity homepage and priority-path URLs (CR-13).

    ``http`` is a test/live aid for loopback fakes; remove the option once a live check can run
    against a real ``https`` host.
    """

    https = "https"
    http = "http"


EntitySchemeOpt = Annotated[
    EntityScheme | None,
    typer.Option(
        "--entity-scheme",
        help="URL scheme for entity targets; http only for loopback test fakes.",
        show_default="https",
    ),
]
DirectOpt = Annotated[
    bool,
    typer.Option(
        "--direct",
        help="No effect: a plain GET that names this client is the default (CRAWL-718). Accepted "
        "so that older commands still run.",
    ),
]
PageServiceOpt = Annotated[
    str | None,
    typer.Option(
        "--page-service",
        metavar="REASON",
        help="Exception: fetch pages with the page service (FIRECRAWL_URL), for this reason. It "
        "runs scripts but sends a browser's user agent, so the site is not told who reads it. "
        "The reason is printed.",
    ),
]
HomepageOnlyOpt = Annotated[
    bool,
    typer.Option(
        "--homepage-only",
        help="Fetch only each entity's homepage "
        "(max_pages=1, discover_links=False, max_documents=0).",
    ),
]
CrawlStatusOpt = Annotated[
    str | None,
    typer.Option(
        "--status",
        help="Crawl only entities with this status (default: all except out_of_scope).",
    ),
]

AllStatusOpt = Annotated[
    str | None,
    typer.Option(
        "--status",
        help="With --all: only entities with this screening status, merged ones left out.",
    ),
]

USER_AGENT = "research-crawler/1.0 (automated page reader, follows robots.txt)"
"""Sent with every page, document, sitemap and robots.txt request; the part before ``/`` is the
product token looked up in robots.txt. Generic: names no project, person or contact."""
CRAWL_MIN_INTERVAL_S = 1.0
"""Minimum spacing between requests to one host; a robots ``Crawl-delay`` can only raise it."""
CRAWL_RETRY_BACKOFF_S = 5.0
"""Seconds slept before the single retry of a transient fetcher transport error."""
_HTTP_TIMEOUT_S = 60.0
_ROBOTS_TIMEOUT_S = 15.0
_MINERU_TIMEOUT_DEFAULT_S = 600.0  # the server answers only when the whole document is parsed
_SOURCE_KIND = "web"


def _load(scope: Path) -> Settings:
    if not scope.is_dir():
        typer.echo(f"error: scope directory not found: {scope}", err=True)
        raise typer.Exit(2)
    try:
        return load_settings()
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None


def run_stage(stage: str, scope: Path, layer: str | None, limit: int | None, dry_run: bool) -> None:
    """Resolve the plan for ``stage``; print it on dry run, otherwise fail as not implemented."""
    settings = _load(scope)
    if not dry_run:
        typer.echo(f"error: stage '{stage}' is not implemented yet", err=True)
        raise typer.Exit(1)
    _print_plan(stage, scope, layer, limit, settings)


def _print_plan(
    stage: str, scope: Path, layer: str | None, limit: int | None, settings: Settings
) -> None:
    typer.echo(f"stage: {stage}")
    typer.echo(f"scope: {scope}")
    typer.echo(f"layer: {layer if layer is not None else '(all)'}")
    typer.echo(f"limit: {limit if limit is not None else '(none)'}")
    typer.echo("settings:")
    for f in dataclasses.fields(settings):
        if f.name not in _SECRET_FIELDS:
            value = getattr(settings, f.name)
            if f.name == "database_url":
                value = _mask_database_url(value)
            typer.echo(f"  {f.name}: {value}")


def _mask_database_url(url: str) -> str:
    """Render ``url`` with its password hidden; never echo an unparsable value."""
    try:
        return make_url(url).render_as_string(hide_password=True)
    except ArgumentError:
        return "(unparsable database URL; value hidden)"


def _check_status(status: str | None) -> None:
    """Exit 2 unless ``status`` is unset or a screening status (CR-762, STATUS-778)."""
    valid_statuses = {*SCREENED_STATUSES, STATUS_UNSCREENED}
    if status is not None and status not in valid_statuses:
        valid = ", ".join(sorted(valid_statuses))
        typer.echo(f"error: invalid --status {status!r}; valid statuses: {valid}", err=True)
        raise typer.Exit(2)


def _check_all_status(status: str | None, all_entities: bool) -> None:
    """Exit 2 on ``--status`` without ``--all`` or with an unknown value (STATUS-778)."""
    if status is not None and not all_entities:
        typer.echo("error: --status needs --all", err=True)
        raise typer.Exit(2)
    _check_status(status)


def run_crawl(
    scope: Path,
    layer: str | None,
    limit: int | None,
    dry_run: bool,
    urls: list[str],
    entity_scheme: EntityScheme | None = None,
    page_service: str | None = None,
    homepage_only: bool = False,
    status: str | None = None,
) -> None:
    """Crawl ``urls`` or, without them, one homepage per entity of ``scope``'s id.

    ``entity_scheme`` selects the entity URL scheme (default ``https``) and exits 2 when combined
    with ``urls``. ``homepage_only`` overrides the scope pack's crawl policy to fetch only the
    homepage (``max_pages=1``, ``discover_links=False``, ``max_documents=0``) and exits 2 when
    combined with ``urls``. ``status`` restricts entity mode to entities with that status (valid
    values: ``SCREENED_STATUSES`` and ``STATUS_UNSCREENED``) and exits 2 when invalid or combined
    with ``urls``. Pages are fetched with a GET that names this client; ``page_service`` is the
    reason to use the page service instead (:func:`_page_fetcher`).
    One line per URL; exit 1 if any failed, 2 on bad setup.
    """
    _check_page_service(page_service)
    if urls and entity_scheme is not None:
        typer.echo("error: --entity-scheme cannot be combined with --url", err=True)
        raise typer.Exit(2)
    if urls and homepage_only:
        typer.echo("error: --homepage-only cannot be combined with --url", err=True)
        raise typer.Exit(2)
    if urls and status is not None:
        typer.echo("error: --status cannot be combined with --url", err=True)
        raise typer.Exit(2)
    _check_status(status)
    scheme = (entity_scheme or EntityScheme.https).value
    settings = _load(scope)
    if dry_run:
        _print_plan("crawl", scope, layer, limit, settings)
        return
    if urls:
        try:
            pack = load_scope_pack(scope)
        except ScopePackError as exc:  # its exclusions are unknown, so nothing is fetched
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(1) from None
        with _fetch_barred(pack) as excluded:
            _crawl_urls(settings, urls, excluded, page_service)
        return
    _crawl_entities(
        scope,
        settings,
        limit,
        scheme,
        page_service,
        homepage_only=homepage_only,
        status=status,
    )


def _pack_exclusions(pack: ScopePack) -> ExcludedDomains:
    return ExcludedDomains(e.domain for e in pack.scope.excluded_domains)


def _echo_excluded(excluded: ExcludedDomains) -> None:
    """One stderr line counting the refused addresses, without naming a domain."""
    if excluded.refused:
        typer.echo(f"excluded domains: {excluded.refused} address(es) not used", err=True)


def _echo_not_crawled(barred: FetchBarred) -> None:
    """The same for the domains that are not crawled again (CRAWL-719)."""
    if barred.refused:
        typer.echo(f"sites not crawled again: {barred.refused} address(es) not asked", err=True)


def _echo_refused(refused: RefusedHosts) -> None:
    """One stderr line on the hosts this run stopped asking (CRAWL-719), without naming one."""
    if reasons := refused.reasons():
        listed = ", ".join(f"{reason} {count}" for reason, count in reasons.items())
        typer.echo(
            f"sites left alone for the rest of this run: {sum(reasons.values())} ({listed});"
            f" {refused.not_asked} further address(es) not asked",
            err=True,
        )


def _pack_fetch_barred(pack: ScopePack, excluded: ExcludedDomains) -> FetchBarred:
    return FetchBarred(excluded, (e.domain for e in pack.scope.no_crawl_domains))


@contextlib.contextmanager
def _fetch_barred(pack: ScopePack) -> Iterator[FetchBarred]:
    """:func:`_excluded_domains` and the domains not crawled again, for code that sends requests."""
    with _excluded_domains(pack) as excluded:
        barred = _pack_fetch_barred(pack, excluded)
        try:
            yield barred
        finally:
            _echo_not_crawled(barred)


def _site_fetcher(inner: Fetcher, excluded: ExcludedDomains, refused: RefusedHosts) -> Fetcher:
    """``inner`` without barred domains and ending a host at its first refusal (CRAWL-719)."""
    follows = isinstance(inner, FirecrawlFetcher)
    probe = (
        (lambda u: probe_redirect(u, user_agent=USER_AGENT, timeout_s=_HTTP_TIMEOUT_S))
        if follows and excluded
        else None
    )
    return RefusalFetcher(
        ExcludingFetcher(inner, excluded, probe_redirect=probe),
        refused,
        follows_redirects=follows,
    )


@contextlib.contextmanager
def _excluded_domains(pack: ScopePack) -> Iterator[ExcludedDomains]:
    """The pack's ``excluded_domains``: for discovery and, in :func:`_fetch_barred`, for requests.

    On leaving, says how many addresses were refused. Stored pages are never checked (SITE-721)."""
    excluded = _pack_exclusions(pack)
    try:
        yield excluded
    finally:
        _echo_excluded(excluded)


def _refuse_lost_labels(
    path: Path,
    doc: Mapping[str, object],
    sent: Mapping[str, Iterable[str]],
    items: Iterable[capability_map_mod.Item],
) -> None:
    """Exit 2, before any call, if a label of taxonomy ``path`` that would be sent to a model has
    lost all its items (SITE-711): the taxonomy then does not belong to these items.

    ``sent`` has the labels of the planned calls by group. Labels that the file lists without items
    are sent, with a note: a judge that rejects every pair of a label leaves it like that."""

    def named(labels: Sequence[tuple[str, str]]) -> str:
        return ", ".join(f"{group[:-1]} {label!r}" for group, label in labels)

    lost, empty = capability_map_mod.labels_without_item(doc, sent, items)
    if lost:
        typer.echo(
            f"error: {len(lost)} label(s) of {path} have no item left in --items: {named(lost)};"
            " rebuild the taxonomy with landscape capability-taxonomy",
            err=True,
        )
        raise typer.Exit(2)
    if empty:
        typer.echo(
            f"note: {len(empty)} label(s) sent that {path} lists without items: {named(empty)}"
        )


def _make_fetcher() -> FirecrawlFetcher:
    """Build the Firecrawl fetcher from the environment; a missing URL exits 2."""
    try:
        return FirecrawlFetcher.from_env(
            make_post_transport(
                max_bytes=2 * DEFAULT_MAX_BYTES + 64 * 1024, timeout_s=_HTTP_TIMEOUT_S
            )
        )
    except ValueError as exc:  # message names FIRECRAWL_URL, never its value
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None


def _check_page_service(reason: str | None) -> None:
    """Exit 2 for a ``--page-service`` without a reason."""
    if reason is not None and not reason.strip():
        typer.echo("error: --page-service needs a reason", err=True)
        raise typer.Exit(2)


def _page_fetcher(page_service: str | None, admit: Callable[[str], bool]) -> Fetcher:
    """What fetches web pages: a plain GET that sends :data:`USER_AGENT` (CRAWL-718).

    ``admit(url)`` decides on each redirect target: robots.txt, then the host's turn. Only with
    ``page_service``, the caller's reason, is it the page service, which sends a browser's user
    agent; the reason is printed on stderr, as a ``run`` row has no field for it."""
    if page_service is None:
        return PageFetcher(user_agent=USER_AGENT, accept_redirect=admit)
    fetcher = _make_fetcher()
    typer.echo(f"page service (does not name this client): {page_service.strip()}", err=True)
    return fetcher


def _mineru_timeout_s() -> float:
    """``MINERU_TIMEOUT_S`` (positive finite seconds), default 600 (LR-04).

    ``ValueError`` names the variable only; the message never echoes any environment value.
    """
    raw = os.environ.get("MINERU_TIMEOUT_S")
    if raw is None:
        return _MINERU_TIMEOUT_DEFAULT_S
    try:
        value = float(raw.strip())
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or value <= 0:
        raise ValueError("MINERU_TIMEOUT_S must be a positive number of seconds")
    return value


def _make_document_parser() -> MineruParser:
    """Build the PDF parser client from the environment; ``ValueError`` without ``MINERU_URL``
    or with an invalid ``MINERU_TIMEOUT_S``."""
    timeout_s = _mineru_timeout_s()
    return MineruParser.from_env(
        make_post_transport(max_bytes=DEFAULT_MAX_BYTES, timeout_s=timeout_s)
    )


def _open_engine(settings: Settings) -> Engine:
    """Create the schema on the configured database; any failure exits 2, URL never echoed."""
    try:
        engine = create_db_engine(settings.database_url)
        migrate_or_read(engine)
    except Exception as exc:  # noqa: BLE001 - never echo the database URL
        typer.echo(f"error: database unavailable ({type(exc).__name__})", err=True)
        raise typer.Exit(2) from None
    return engine


def _require_sqlite_file(database_url: str) -> None:
    """Raise ``FileNotFoundError`` for a missing SQLite file, which connecting would create.

    Both forms of the URL: a path, and ``file:PATH?...&uri=true``. Not for an in-memory database.
    """
    url = make_url(database_url)
    if url.get_backend_name() != "sqlite" or not url.database or ":memory:" in url.database:
        return
    name = url.database
    path = Path(unquote(name.removeprefix("file:")) if name.startswith("file:") else name)
    if not path.is_file():
        raise FileNotFoundError("no such SQLite file")


def _open_engine_unchanged(settings: Settings) -> Engine:
    """Like :func:`_open_engine` without creating or migrating anything, for a command that only
    reads: ``topic-map --names-from-store`` and ``assess --applicable-only --dry-run``."""
    try:
        _require_sqlite_file(settings.database_url)
        return create_db_engine(settings.database_url)
    except Exception as exc:  # noqa: BLE001 - never echo the database URL
        typer.echo(f"error: database unavailable ({type(exc).__name__})", err=True)
        raise typer.Exit(2) from None


def _crawl_urls(
    settings: Settings,
    urls: list[str],
    excluded: ExcludedDomains,
    page_service: str | None = None,
) -> None:
    """Crawl explicit URLs with ``entity_id`` None; exit 1 if any failed, 2 on a database error."""
    fetcher = _page_fetcher(page_service, lambda url: crawler.admit(url))
    engine = _open_engine(settings)
    run_id: int | None = None
    try:
        run_id = _open_run(engine, "crawl")
        crawler = _Crawler(engine, fetcher, run_id=run_id, excluded=excluded)
        try:
            for url in urls:
                crawler.crawl(url, None)
            failed = crawler.failed
        except SQLAlchemyError:
            raise  # closed best-effort below
        except BaseException as exc:
            # An unexpected error or interrupt must not leave the run row open (CR-14); a
            # failed close names itself and never replaces the original exception (CR-17).
            _close_run_aborting(engine, run_id, exc)
            raise
        finally:
            _echo_refused(crawler.refused)
        _close_run(engine, run_id, FAILED if failed else FINISHED)
    except SQLAlchemyError as exc:  # CR-16: like entity mode, URL never echoed
        _exit_database_unavailable(engine, run_id, exc)
    finally:
        engine.dispose()
    if failed:
        raise typer.Exit(1)


def _crawl_entities(
    scope: Path,
    settings: Settings,
    limit: int | None,
    scheme: str = "https",
    page_service: str | None = None,
    *,
    homepage_only: bool = False,
    status: str | None = None,
) -> None:
    """Crawl each entity of the scope pack id in id order, at most ``limit``, per its policy."""
    try:
        pack = load_scope_pack(scope)
    except ScopePackError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    with _fetch_barred(pack) as excluded:
        _crawl_pack_entities(
            pack,
            settings,
            limit,
            scheme,
            excluded,
            page_service,
            homepage_only=homepage_only,
            status=status,
        )


def _crawl_pack_entities(
    pack: ScopePack,
    settings: Settings,
    limit: int | None,
    scheme: str,
    excluded: ExcludedDomains,
    page_service: str | None = None,
    *,
    homepage_only: bool = False,
    status: str | None = None,
) -> None:
    """:func:`_crawl_entities` for a loaded pack and its excluded domains."""
    policy = (
        CrawlPolicy(max_pages=1, discover_links=False, max_documents=0)
        if homepage_only
        else pack.scope.crawl
    )
    engine = _open_engine(settings)
    run_id: int | None = None
    skipped = 0
    pages_by_status: dict[str, int] = {}
    try:
        # SO-11: skip screen-excluded entities by default; CR-762: --status targets one status.
        entities = (
            iter_entities(engine, pack.scope.id, limit=limit, status=status)
            if status is not None
            else iter_entities(
                engine, pack.scope.id, limit=limit, exclude_status=STATUS_OUT_OF_SCOPE
            )
        )
        try:
            first = next(entities)
        except StopIteration:
            typer.echo("entities 0")  # no work: no run row
            return
        # Built only once there is work. The fetcher is built before the run row opens, so a page
        # service without FIRECRAWL_URL exits 2 with no run row (CR-14); the run row is opened
        # before the crawler is constructed, so the snapshots the crawler writes carry the run id
        # (CR-15).
        fetcher = _page_fetcher(page_service, lambda url: crawler.admit(url))
        document_parser: MineruParser | None = None
        if policy.max_documents:
            try:
                document_parser = _make_document_parser()
            except ValueError as exc:  # names MINERU_URL or MINERU_TIMEOUT_S, never a value
                typer.echo(f"error: {exc}", err=True)
                raise typer.Exit(2) from None
        run_id = _open_run(engine, "crawl")
        crawler = _Crawler(
            engine, fetcher, run_id=run_id, document_parser=document_parser, excluded=excluded
        )
        try:
            skipped = _run_crawl_entity_units(
                engine,
                crawler,
                chain((first,), entities),
                pack.scope.id,
                policy,
                scheme,
                run_id,
                pages_by_status,
            )
        except SQLAlchemyError:
            raise  # closed best-effort below (CR-18)
        except BaseException as exc:
            # An unexpected error, interrupt or page-read failure must not leave the run
            # open; a failed close names itself and never replaces the original exception.
            _close_run_aborting(engine, run_id, exc)
            raise
        finally:
            _echo_refused(crawler.refused)
        failed = crawler.failed
        _close_run(engine, run_id, FAILED if failed else FINISHED)
    except SQLAlchemyError as exc:  # a page read failed: bad setup, URL never echoed
        _exit_database_unavailable(engine, run_id, exc)
    finally:
        engine.dispose()
    if skipped:
        typer.echo(f"skipped {skipped}")
    counts = ", ".join(f"{k} {v}" for k, v in sorted(pages_by_status.items()) if v)
    if counts:  # CR-350: pages written this run per entity screen status at crawl time
        typer.echo(f"pages by status: {counts}")
    if failed:
        raise typer.Exit(1)


class _EntityCrawlFailed(Exception):
    """Raised by the crawl unit handler so StageRunner records the entity's unit failed."""


def _run_crawl_entity_units(
    engine: Engine,
    crawler: _Crawler,
    entities: Iterable[EntityRef],
    scope_id: str,
    policy: CrawlPolicy,
    scheme: str,
    run_id: int,
    pages_by_status: dict[str, int] | None = None,
) -> int:
    """RT-01: one :class:`core.runs.StageRunner` unit per entity under the crawl run ``run_id``.

    Stage ``crawl``, unit key ``"<entity_id>"``, input hash = sha256 over the scope id, the
    entity's primary domain, the URL scheme and the canonical JSON of the crawl policy (without
    ``max_documents`` when it is 0 and ``priority_links`` when it is empty, so units done before
    SO-01 and SO-05 stay done). A unit
    already ``done`` for the same hash is skipped (nothing fetched). An entity with any failed
    URL marks its unit failed (retried next time) and sets ``crawler.failed``; the rest
    continue. Entities stream one at a time. Returns the skipped count.
    Pages written per entity are added to ``pages_by_status`` under the entity's status (CR-350).
    An entity whose own domain is excluded gets no unit, so it is crawled if that is lifted.
    """
    off = {name for name in ("max_documents", "priority_links") if not getattr(policy, name)}
    policy_json = json.dumps(policy.model_dump(mode="json", exclude=off), sort_keys=True)
    current: dict[str, EntityRef] = {}

    def units() -> Iterator[tuple[str, str]]:
        for entity in entities:
            if crawler.excluded.refuse(_homepage(entity, scheme)):
                continue
            key = str(entity.id)
            current.clear()
            current[key] = entity
            digest = hashlib.sha256(
                f"{scope_id}\0{entity.primary_domain}\0{scheme}\0{policy_json}".encode()
            ).hexdigest()
            yield key, digest

    any_failed = False

    def handle(key: str) -> None:
        nonlocal any_failed
        crawler.failed = False
        entity = current[key]
        before = crawler.pages
        try:
            _crawl_entity(crawler, entity, policy, scheme)
        finally:
            if pages_by_status is not None:
                pages_by_status[entity.status] = (
                    pages_by_status.get(entity.status, 0) + crawler.pages - before
                )
        if crawler.failed:
            any_failed = True
            raise _EntityCrawlFailed(f"entity {key} had a failed URL")

    try:
        summary = StageRunner(engine).run(
            "crawl", units(), handle, run_id=run_id, catch=(_EntityCrawlFailed,)
        )
    finally:
        crawler.failed = any_failed
    return summary.skipped


def _entity_targets(entity: EntityRef, policy: CrawlPolicy, scheme: str = "https") -> list[str]:
    """The homepage, then every priority path, of ``entity``."""
    paths = (f"{scheme}://{entity.primary_domain}{path}" for path in policy.priority_paths)
    return [_homepage(entity, scheme), *paths]


def _crawl_entity(
    crawler: _Crawler, entity: EntityRef, policy: CrawlPolicy, scheme: str = "https"
) -> None:
    """Crawl one entity: homepage and priority paths, then (if enabled) discovered links.

    With ``discover_links`` the remaining ``max_pages`` budget is filled breadth-first, in
    document order, with same-host links from this entity's successfully fetched HTML pages.
    Two tiers of discovered links wait, each in discovery order, until no ordinary link is left
    and budget remains: first other versions of the homepage (``is_homepage_version``, CR-348),
    then consent/privacy, login/account and job links (``is_deferred_link``, CR-344). Ordinary
    links found on a postponed page are taken before the next postponed one. The homepage and
    priority paths are never postponed.
    With ``priority_links`` (SO-05) ordinary links whose path or anchor text holds a term (ranked)
    are taken before the other ordinary links (unranked), each group in discovery order. The choice
    is made anew before each fetch, so a ranked link on a later page passes unranked links still
    waiting, and a waiting link becomes ranked when a later anchor of it matches. Share rule: of
    the D pages ``max_pages`` leaves after the homepage and priority paths, ranked links get at most
    D // 2 (D = 5: 2; D = 1: 0) while an unranked link waits. A group with no link waiting leaves
    its pages to the other. Postponed links stay postponed even when they match.
    Every URL counts against the budget once, fetched or not, and none is attempted twice, except
    that an HTML page which repeats one already taken in this crawl (``core.page_repeats``,
    CRAWL-711) does not count: the next waiting link gets its slot, after any priority path that
    ``max_pages`` had cut off. A slot freed by a homepage or priority path joins D, one freed by a
    ranked link goes back to the ranked share. Links on a repeat are used like any others. Bound:
    once ``max_pages`` URLs were attempted the crawl ends after ``MAX_REPEATS_IN_A_ROW`` repeats
    without a new page between them, or ``max_pages`` repeats in all. So a crawl makes at most
    twice ``max_pages`` page requests (a retry aside) and never attempts fewer than before.
    Accepted link hosts are the primary domain, its ``www.``/bare counterpart (CR-345) and the
    host the homepage fetch finally answered on (a redirect target, without its counterpart); no
    other page widens them (EQ-02). The two names of the primary domain share one seen key, so a
    page is attempted under the first name met only, even if that attempt fails. The URL fetched
    is the one discovered.
    With ``max_documents`` above 0 (SO-01) that many PDF links on the accepted hosts are fetched
    after the pages, in the order the pages were fetched and their links appear; with
    ``priority_links`` (SO-11) PDF links whose path or anchor text holds a term take the slots
    first, then the others, each group in that order (ties keep page order). They have their own
    budget, counted the same way, and do not need ``discover_links``.
    State held: at most twice ``max_pages`` URLs in the seen set, three digests per page taken,
    ``max_pages`` ranked links and as many in each postponed tier, twice as many unranked links,
    ``max_documents`` ranked and as many unranked PDF links, plus one page's links (at most
    ``MAX_HREFS_PER_PAGE``, each with ``MAX_ANCHOR_TEXT`` characters).
    """
    seen: set[str] = set()  # keys of URLs attempted or in the frontier: the budget and repeats
    frontier: deque[str] = deque()
    # Waiting links: key -> URL in discovery order; outside the budget until taken.
    ranked: dict[str, str] = {}
    unranked: dict[str, str] = {}
    versions: dict[str, str] = {}
    deferred: dict[str, str] = {}
    # key -> PDF link in discovery order; ranked by the link terms (SO-11), unranked otherwise
    documents: dict[str, str] = {}
    plain_documents: dict[str, str] = {}
    # Priority paths beyond ``max_pages``: only a slot that a repeat frees reaches them.
    cut_off: dict[str, str] = {}
    for position, url in enumerate(_entity_targets(entity, policy, scheme)):
        key = entity_crawl_key(url, entity.primary_domain) or url
        if key in seen:
            continue
        if position < policy.max_pages:
            seen.add(key)
            frontier.append(url)
        else:
            cut_off.setdefault(key, url)
    homepage = _homepage(entity, scheme)
    primary = entity.primary_domain.lower()
    hosts: tuple[str, ...] = (primary, www_counterpart(primary))
    terms = tuple(filter(None, map(fold_link_term, policy.priority_links)))
    discovered_slots = policy.max_pages - len(seen)  # D
    ranked_taken = 0
    taken = TakenPages(entity.primary_domain, _html_title_and_text)
    stopped = False
    while True:
        tier: dict[str, str] | None = None  # None: homepage or priority path within the limit
        if not frontier:
            if taken.repeats and cut_off:
                tier = cut_off
            elif ranked and (ranked_taken < discovered_slots // 2 or not unranked):
                tier = ranked
            else:
                tier = unranked or versions or deferred
            if not tier or len(seen) - taken.repeats >= policy.max_pages:
                break
            if len(seen) >= policy.max_pages and (
                taken.in_a_row >= MAX_REPEATS_IN_A_ROW or taken.repeats >= policy.max_pages
            ):
                stopped = True
                break
            ranked_taken += tier is ranked
            key = next(iter(tier))
            frontier.append(tier.pop(key))
            seen.add(key)
        url = frontier.popleft()
        repeats = taken.repeats
        result = crawler.crawl(url, entity.id, taken=taken)
        if taken.repeats > repeats:
            if tier is ranked:
                ranked_taken -= 1
            elif tier is None:
                discovered_slots += 1
        if url == homepage and result is not None:
            final_host = urlsplit(result.final_url).netloc.lower()
            if final_host and final_host not in hosts:
                hosts = (*hosts, final_host)
        want_links = policy.discover_links  # also when the budget is used: a repeat may free a slot
        want_documents = len(documents) < policy.max_documents
        if result is None or not (want_links or want_documents):
            continue
        if "html" not in result.content_type.lower():
            continue
        html = result.body_bytes.decode("utf-8", errors="replace")
        if want_documents:
            for link, text in extract_anchors(
                html, base_url=result.final_url, host=hosts, pdf=True
            ):
                if len(documents) >= policy.max_documents:
                    break
                key = entity_crawl_key(link, entity.primary_domain) or link
                if key in documents:
                    continue
                if matches_link_terms(link, text, terms):
                    documents[key] = plain_documents.pop(key, link)  # the URL first met
                elif len(plain_documents) < policy.max_documents:
                    plain_documents.setdefault(key, link)
        if not want_links:
            continue
        for link, text in extract_anchors(html, base_url=result.final_url, host=hosts):
            key = entity_crawl_key(link, entity.primary_domain) or link
            if key in seen or key in cut_off:
                continue
            cap = policy.max_pages
            if is_deferred_link(link):
                tier = deferred
            elif is_homepage_version(link):
                tier = versions
            elif key in ranked:
                continue
            elif matches_link_terms(link, text, terms):
                tier = ranked
                if len(ranked) < cap:
                    link = unranked.pop(key, link)  # the URL first met
            else:
                tier = unranked
                cap *= 2  # enough for the unranked share after up to 1.5 * cap become ranked
            if len(tier) < cap:
                tier.setdefault(key, link)
    for key, link in plain_documents.items():
        if len(documents) >= policy.max_documents:
            break
        documents.setdefault(key, link)
    if documents:
        document_fetcher = DocumentFetcher(
            user_agent=USER_AGENT,
            accept_redirect=lambda target: is_on_host(target, hosts) and crawler.admit(target),
        )
        for url in documents.values():
            crawler.crawl(url, entity.id, document_fetcher)
    if taken.repeats:
        typer.echo(
            f"repeated pages entity={entity.id} count={taken.repeats} not stored={taken.not_stored}"
            + (" stopped: too many repeats" if stopped else "")
        )
    removed = strip_entity_boilerplate(crawler.engine, entity.id)
    if removed:
        typer.echo(f"boilerplate entity={entity.id} removed={removed}")


def _homepage(entity: EntityRef, scheme: str = "https") -> str:
    """The homepage URL crawled first for every entity."""
    return f"{scheme}://{entity.primary_domain}/"


class _ParserByType:
    """A :class:`~adapters.parser.Parser`: PDFs to the text layer, then ``documents``; rest HTML.

    A PDF is first read in process by :class:`~adapters.pdf_text.TextLayerParser` (SO-01); only
    when its text layer is not usable (below ``MIN_CHARS_PER_PAGE`` or unreadable) does it go to
    ``documents`` (MinerU) when given, else to HtmlParser as before.
    """

    def __init__(self, documents: MineruParser | None) -> None:
        self._documents = documents
        self._text_layer = TextLayerParser()
        self._html = HtmlParser()

    def parse(self, body: bytes, *, content_type: str, url: str) -> ParsedDocument:
        is_pdf = content_type.split(";")[0].strip().lower() == "application/pdf"
        if is_pdf:
            try:
                return self._text_layer.parse(body, content_type=content_type, url=url)
            except TextLayerUnusable:
                pass
        parser = self._documents if is_pdf and self._documents else self._html
        return parser.parse(body, content_type=content_type, url=url)


def _html_title_and_text(body: bytes, content_type: str, url: str) -> tuple[str | None, str]:
    """The title and text by which :class:`core.page_repeats.TakenPages` compares pages."""
    page = HtmlParser().parse(body, content_type=content_type, url=url)
    return page.title, page.markdown


class _RepeatedPageError(Exception):
    """A fetched page repeats the one taken from ``first``; nothing of it was stored."""

    def __init__(self, result: FetchResult, first: str) -> None:
        super().__init__("repeated page")
        self.result = result
        self.first = first


class _RepeatFilter:
    """A :class:`~adapters.fetcher.Fetcher` that stops a repeated page before anything is stored.

    It raises :class:`_RepeatedPageError` (CRAWL-711). A repeat whose final address was not taken
    and for which ``keep(final_url)`` is true is returned like any page. ``keys`` and ``first``
    describe the last page returned; ``first`` is None for a new one."""

    def __init__(self, inner: Fetcher, taken: TakenPages, keep: Callable[[str], bool]) -> None:
        self._inner = inner
        self._taken = taken
        self._keep = keep
        self.keys: tuple[bytes, ...] = ()
        self.first: str | None = None

    def fetch(self, url: str, *, render_js: bool = False) -> FetchResult:
        self.keys, self.first = (), None
        result = self._inner.fetch(url, render_js=render_js)
        if 200 <= result.status <= 299:  # any other answer is not a page: the ingest skips it
            self.keys = self._taken.keys(result.body_bytes, result.content_type, result.final_url)
            self.first = self._taken.first(self.keys)
            if self.first is not None:
                same_address = self._taken.first(self.keys[:1]) is not None
                if same_address or not self._keep(result.final_url):
                    raise _RepeatedPageError(result, self.first)
        return result


class _Crawler:
    """Sequential fetches sharing one robots policy, per-host limiter, raw store and parser.

    ``run_id`` (CR-15), when given, is the id of the invocation's ``crawl`` run row and is
    passed to every ``ingest_page`` call, so each ``snapshot`` row written by this crawler
    carries it.

    Each URL goes through the same robots check, per-host wait and ``ingest_page`` call. A target
    failure is printed and recorded in :attr:`failed` and does not stop the rest. A non-2xx
    status is printed as a skip, writes nothing and is not recorded in :attr:`failed`. A
    transient fetcher transport error is retried once after :data:`CRAWL_RETRY_BACKOFF_S` and a
    fresh limiter wait; a second failure takes the normal error path. ``sleep`` is injected so
    tests never wait. A ``SQLAlchemyError`` (e.g. from the snapshot write) is not a target
    failure: it propagates so the caller exits 2 and closes the run ``failed`` (CR-20).

    ``document_parser`` (SO-01) parses PDF bodies, HtmlParser all others. A document that cannot
    be used (not a PDF, over the byte cap, a refused redirect) is printed as a skip; one the parser
    service fails on keeps its raw bytes and snapshot and is recorded in :attr:`failed`.

    An address on an ``excluded`` domain, or a page that redirects to one, is printed as a skip
    and nothing of it is stored (SITE-707).

    A 403, a 429 or a challenge page, robots.txt included, ends the host for this crawler
    (:attr:`refused`, CRAWL-719): its other addresses are printed as ``not asked`` with the reason.
    It is never retried. Like any non-2xx answer it is a skip and not a failure, so the entity's
    unit is done and a later run with the same settings does not ask again.
    """

    def __init__(
        self,
        engine: Engine,
        fetcher: Fetcher,
        *,
        sleep: Callable[[float], None] = time.sleep,
        run_id: int | None = None,
        document_parser: MineruParser | None = None,
        excluded: ExcludedDomains | None = None,
    ) -> None:
        self.engine = engine
        self.excluded = excluded or ExcludedDomains()
        self.fetcher = fetcher
        self.run_id = run_id
        self._sleep = sleep
        self.limiter = HostRateLimiter(CRAWL_MIN_INTERVAL_S, time.monotonic, time.sleep)
        limiter = self.limiter

        def fetch_robots(robots_url: str) -> tuple[int, bytes, str | None]:
            # Called only when RobotsPolicy actually fetches (not cached): one wait per real GET,
            # including each robots redirect hop (CR-19).
            limiter.wait(robots_url)
            return get_robots(robots_url, user_agent=USER_AGENT, timeout_s=_ROBOTS_TIMEOUT_S)

        self.refused = RefusedHosts()
        self.robots = RobotsPolicy(
            fetch_robots, USER_AGENT, excluded=self.excluded, refused=self.refused
        )
        self.blob_store = FilesystemBlobStore(raw_store_root(os.environ))
        self.parser = _ParserByType(document_parser)
        self.failed = False
        self.pages = 0  # CR-350: snapshots written by this crawler (successful ingests)

    def admit(self, url: str) -> bool:
        """Whether robots.txt allows ``url``; if so, wait for its host's turn first."""
        if not self.robots.allowed(url):
            return False
        delay = self.robots.crawl_delay(url)
        if delay is not None:
            self.limiter.set_interval(urlsplit(url).hostname or "", delay)
        self.limiter.wait(url)
        return True

    def crawl(
        self,
        url: str,
        entity_id: int | None,
        fetcher: Fetcher | None = None,
        *,
        taken: TakenPages | None = None,
    ) -> IngestResult | FetchResult | None:
        """Fetch and ingest ``url``; None if robots-skipped, non-2xx or failed.

        ``fetcher`` replaces the page fetcher for this URL (documents). With ``taken`` a page that
        repeats one of them is counted there and printed as a skip, and the fetched page is
        returned for its links; nothing of it is stored, unless an earlier crawl stored a page with
        its final address and this one did not: then it is ingested as before, so that the old text
        does not stay current (CRAWL-711)."""
        fetcher = _site_fetcher(fetcher or self.fetcher, self.excluded, self.refused)
        repeats: _RepeatFilter | None = None
        if taken is not None:
            fetcher = repeats = _RepeatFilter(
                fetcher, taken, lambda final_url: self._stored_before(entity_id, final_url)
            )
        try:
            if self.excluded.refuse(url):
                typer.echo(f"skipped {url} {self.excluded.why(url)}")
                return None
            if not self.admit(url):
                reason = self.refused.leave_out(url)
                typer.echo(f"skipped {url} " + (f"not asked: {reason}" if reason else "robots"))
                return None
            try:
                result = self._ingest(url, entity_id, fetcher)
            except TransientFetchError as exc:
                typer.echo(f"retry {url} {type(exc).__name__}: {exc}")
                self._sleep(CRAWL_RETRY_BACKOFF_S)
                self.limiter.wait(url)
                result = self._ingest(url, entity_id, fetcher)
        except NonSuccessStatusError as exc:
            typer.echo(f"skipped {url} status={exc.status}")
            return None
        except DocumentSkippedError as exc:
            typer.echo(f"skipped {url} {exc.reason}")
            return None
        except SiteExcludedError as exc:
            typer.echo(f"skipped {url} {exc}")
            return None
        except SiteRefusedError as exc:
            typer.echo(f"skipped {url} {exc} refused")
            return None
        except _RepeatedPageError as exc:
            assert taken is not None  # only _RepeatFilter raises it
            taken.repeat(stored=False)
            typer.echo(f"skipped {url} repeat of {exc.first}")
            return exc.result
        except SQLAlchemyError:  # CR-20: the database is gone, not this target; stop the crawl
            raise
        except Exception as exc:  # noqa: BLE001 - report and continue with the next URL
            self.failed = True
            detail = str(exc) if isinstance(exc, (FetchError, MineruError)) else ""
            typer.echo(f"error {url} {type(exc).__name__}{': ' + detail if detail else ''}")
            return None
        self.pages += 1
        if taken is not None and repeats is not None:
            if repeats.first is None:
                taken.take(url, repeats.keys)
            else:
                taken.repeat(stored=True)
        typer.echo(
            f"ok {url} snapshot={result.snapshot_id} chunks={result.chunks_written} "
            f"raw={result.raw_digest}"
        )
        return result

    def _stored_before(self, entity_id: int | None, final_url: str) -> bool:
        """Whether a crawl before this one stored the page ``final_url`` of ``entity_id``."""
        stmt = (
            select(SnapshotRow.id)
            .where(
                SnapshotRow.entity_id == entity_id,
                SnapshotRow.final_url == final_url,
                SnapshotRow.run_id.is_distinct_from(self.run_id),
            )
            .limit(1)
        )
        with self.engine.connect() as conn:
            return conn.execute(stmt).first() is not None

    def _ingest(self, url: str, entity_id: int | None, fetcher: Fetcher) -> IngestResult:
        return ingest_page(
            self.engine,
            fetcher=fetcher,
            parser=self.parser,
            url=url,
            entity_id=entity_id,
            source_kind=_SOURCE_KIND,
            blob_store=self.blob_store,
            run_id=self.run_id,
        )


_MISSED_TEXT_CAP = 20


def run_discovery_recall(reference: Path, channels: list[str], format: str) -> None:
    """Print discovery recall of stored candidates against ``reference``; exit 2 on bad input."""
    if format not in ("text", "json"):
        typer.echo("error: --format must be text or json", err=True)
        raise typer.Exit(2)
    try:
        domains = load_reference(reference)
    except OSError as exc:
        typer.echo(f"error: cannot read reference file ({type(exc).__name__})", err=True)
        raise typer.Exit(2) from None
    except (ReferenceFileError, UnicodeDecodeError) as exc:
        typer.echo(f"error: reference file: {exc}", err=True)
        raise typer.Exit(2) from None
    if not domains:
        typer.echo("error: reference file is empty (no domains)", err=True)
        raise typer.Exit(2)
    engine = _open_engine(load_settings())
    try:
        result = discovery_recall(domains, iter_candidate_urls(engine, channels=tuple(channels)))
    except SQLAlchemyError as exc:  # URL never echoed
        typer.echo(f"error: database unavailable ({type(exc).__name__})", err=True)
        raise typer.Exit(2) from None
    finally:
        engine.dispose()
    if format == "json":
        obj = {
            "reference": result.reference,
            "found": result.found,
            "missed": result.missed,
            "recall": result.recall,
            "by_channel": dict(result.by_channel),
            "missed_domains": list(result.missed_domains),
        }
        typer.echo(json.dumps(obj, sort_keys=True))
        return
    typer.echo(
        f"found {result.found} of {result.reference} reference domains "
        f"(recall {_fmt_metric(result.recall)}), missed {result.missed}"
    )
    for channel, count in result.by_channel.items():
        typer.echo(f"  channel {channel}: {count}")
    shown = result.missed_domains[:_MISSED_TEXT_CAP]
    for domain in shown:
        typer.echo(f"  missed {domain}")
    if len(result.missed_domains) > len(shown):
        typer.echo(f"  +{len(result.missed_domains) - len(shown)} more")


def run_candidates_load(list_file: Path, channel: str, apply: bool, scope: Path) -> None:
    """Load a candidate list as ``candidate`` rows (SC-10); exit 2 on bad input or DB error.

    Entries on a domain that ``scope`` excludes are left out (SITE-707).
    """
    if not channel.strip():
        typer.echo("error: --channel must not be blank", err=True)
        raise typer.Exit(2)
    try:
        entries = load_candidate_list(list_file)
    except OSError as exc:
        typer.echo(f"error: cannot read list file ({type(exc).__name__})", err=True)
        raise typer.Exit(2) from None
    except (CandidateListError, UnicodeDecodeError) as exc:
        typer.echo(f"error: list file: {exc}", err=True)
        raise typer.Exit(2) from None
    with _excluded_domains(_load_pack_or_exit(scope)) as excluded:
        entries = [e for e in entries if not excluded.refuse(e.url)]
    engine = _open_engine(load_settings())
    try:
        stored = {
            d for url, _ in iter_candidate_urls(engine) if (d := normalize_domain(url)) is not None
        }
        seen: set[str] = set()
        new: list[NewCandidate] = []
        existing = duplicate = 0
        now = datetime.now(UTC)
        for e in entries:
            if e.domain in stored:
                existing += 1
            elif e.domain in seen:
                duplicate += 1
            else:
                seen.add(e.domain)
                new.append(
                    NewCandidate(
                        name=e.name,
                        url=e.url,
                        channel=channel,
                        query=None,
                        found_at=now,
                        country_hint=e.country_hint,
                        segment_hint=e.segment_hint,
                    )
                )
        written = record_candidates(engine, new) if apply else 0
    except SQLAlchemyError as exc:  # URL never echoed
        typer.echo(f"error: database unavailable ({type(exc).__name__})", err=True)
        raise typer.Exit(2) from None
    finally:
        engine.dispose()
    typer.echo(
        f"lines {len(entries)}, new {len(new)}, already a candidate {existing}, "
        f"duplicate in list {duplicate}, invalid 0"
    )
    if apply:
        typer.echo(f"written {written}")
    else:
        typer.echo("dry run: nothing written (use --apply)")


def run_recall_estimate(format: str, key: str = "domain") -> None:
    """Print capture-recapture estimates per segment x country; exit 2 on bad input.

    ``key="entity"`` counts overlap on resolved entity and reports skipped unresolved rows;
    the default ``domain`` output is unchanged.
    """
    if format not in ("text", "json"):
        typer.echo("error: --format must be text or json", err=True)
        raise typer.Exit(2)
    if key not in ("domain", "entity"):
        typer.echo("error: --key must be domain or entity", err=True)
        raise typer.Exit(2)
    engine = _open_engine(load_settings())
    stats: dict[str, int] = {}
    try:
        if key == "entity":
            strata = recapture_estimates(
                iter_candidate_observations(engine, key="entity", stats=stats)
            )
        else:
            strata = recapture_estimates(iter_candidate_observations(engine))
    except SQLAlchemyError as exc:  # URL never echoed
        typer.echo(f"error: database unavailable ({type(exc).__name__})", err=True)
        raise typer.Exit(2) from None
    finally:
        engine.dispose()
    if format == "json":
        obj: dict[str, object] = {
            "strata": [
                {
                    "segment": s.stratum[0],
                    "country": s.stratum[1],
                    "observed": s.observed,
                    "pooled": s.pooled,
                    "by_channel": dict(s.by_channel),
                    "pairs": [
                        {
                            "channel_a": p.channel_a,
                            "channel_b": p.channel_b,
                            "n1": p.n1,
                            "n2": p.n2,
                            "m": p.m,
                            "estimate": p.estimate,
                            "variance": p.variance,
                            "recall": p.recall,
                            "pair_recall": p.pair_recall,
                            "reason": p.reason,
                        }
                        for p in s.pairs
                    ],
                }
                for s in strata
            ]
        }
        if key == "entity":
            obj["key"] = "entity"
            obj["skipped"] = stats.get("skipped", 0)
        typer.echo(json.dumps(obj, sort_keys=True))
        return
    if key == "entity":
        typer.echo(f"key entity: skipped {stats.get('skipped', 0)} unresolved candidate(s)")
    if not strata:
        typer.echo("no candidates")
    for s in strata:
        typer.echo(f"{s.stratum[0]} x {s.stratum[1]}: observed {s.observed}")
        if not s.pairs:
            typer.echo("  fewer than two channels: no estimate")
        for p in s.pairs:
            head = f"  {p.channel_a}/{p.channel_b} n1={p.n1} n2={p.n2} m={p.m}"
            if p.estimate is None or p.variance is None:
                typer.echo(f"{head} N=- ({p.reason})")
            else:
                typer.echo(
                    f"{head} N={p.estimate:.1f} sd={p.variance**0.5:.1f} "
                    f"recall {_fmt_metric(p.recall)} pair_recall {_fmt_metric(p.pair_recall)}"
                )


def run_resolve(
    scope: Path,
    apply: bool = False,
    *,
    channel: str | None = None,
    country: str | None = None,
    segment: str | None = None,
) -> None:
    """Print unresolved candidates grouped by normalised domain; exit 2 on a database error.

    With ``apply`` link them to entities of the scope pack id and print the write summary.
    Optional ``channel``, ``country``, and ``segment`` filter unresolved candidates in SQL.
    """
    settings = _load(scope)
    channel_value: str | None = None
    if channel is not None:
        cleaned_channel = channel.strip()
        if not cleaned_channel:
            typer.echo("error: --channel must be non-blank", err=True)
            raise typer.Exit(2)
        channel_value = cleaned_channel
    country_code: str | None = None
    if country is not None:
        cleaned_country = country.strip().upper()
        if len(cleaned_country) != 2 or not (
            cleaned_country.isascii() and cleaned_country.isalpha()
        ):
            typer.echo("error: --country must be a 2-letter ASCII country code", err=True)
            raise typer.Exit(2)
        country_code = cleaned_country
    pack = None
    if apply or segment is not None:
        try:
            pack = load_scope_pack(scope)
        except ScopePackError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(1) from None
    if segment is not None:
        assert pack is not None
        valid_segments = {s.id for s in pack.scope.segments}
        if segment not in valid_segments:
            valid_list = ", ".join(sorted(valid_segments))
            typer.echo(
                f"error: unknown --segment {segment!r}; valid: {valid_list}",
                err=True,
            )
            raise typer.Exit(2)
    if apply:
        assert pack is not None
        scope_id = pack.scope.id
        try:
            engine = create_db_engine(settings.database_url)
            try:
                create_all(engine)
                applied, skipped = _run_resolve_unit(
                    engine,
                    scope_id,
                    channel=channel_value,
                    country=country_code,
                    segment=segment,
                )
            finally:
                engine.dispose()
        except Exception as exc:  # noqa: BLE001 - never echo the database URL
            typer.echo(f"error: database unavailable ({type(exc).__name__})", err=True)
            raise typer.Exit(2) from None
        typer.echo(f"created {applied.created} linked {applied.linked} skipped {applied.skipped}")
        if skipped:
            typer.echo(f"skipped {skipped}")
        return
    try:
        engine = create_db_engine(settings.database_url)
        try:
            migrate_or_read(engine)
            summary = group_candidates(
                engine,
                channel=channel_value,
                country=country_code,
                segment=segment,
            )
        finally:
            engine.dispose()
    except Exception as exc:  # noqa: BLE001 - never echo the database URL
        typer.echo(f"error: database unavailable ({type(exc).__name__})", err=True)
        raise typer.Exit(2) from None
    for group in summary.groups:
        typer.echo(f"{group.domain}\t{group.count}\t{group.name}")
    typer.echo(f"domains {len(summary.groups)} candidates {summary.candidates}")
    if summary.skipped:
        typer.echo(f"skipped {summary.skipped}")


def _run_resolve_unit(
    engine: Engine,
    scope_id: str,
    *,
    channel: str | None = None,
    country: str | None = None,
    segment: str | None = None,
) -> tuple[ApplySummary, int]:
    """RT-01/RV-759: run ``apply_resolution`` as one :class:`core.runs.StageRunner` unit.

    Stage ``resolve``, unit key ``"<scope_id>"`` (or ``"<scope_id>|<filter-suffix>"`` when any
    filter is set), input hash = sha256 over the scope id, active filters, and the matching
    candidate count + max candidate id (one aggregate query). Unfiltered runs keep the exact
    unit key ``scope_id`` and hash ``sha256(f"{scope_id}\\0{n}\\0{top}")``. A unit already
    ``done`` for the same hash is skipped (``apply_resolution`` not called, zero summary). The
    run row is FINISHED on success; any error fails the unit and the run, then propagates.
    Returns ``(summary, skipped)``.
    """
    run_id = _open_run(engine, "resolve")
    applied = ApplySummary(created=0, linked=0, skipped=0)

    def units() -> Iterator[tuple[str, str]]:
        stmt = select(func.count(Candidate.id), func.max(Candidate.id))
        parts: list[str] = []
        if channel is not None:
            stmt = stmt.where(Candidate.channel == channel)
            parts.append(f"channel={channel}")
        if country is not None:
            stmt = stmt.where(Candidate.country_hint == country)
            parts.append(f"country={country}")
        if segment is not None:
            stmt = stmt.where(Candidate.segment_hint == segment)
            parts.append(f"segment={segment}")
        with engine.connect() as conn:
            n, top = conn.execute(stmt).one()
        if not parts:
            yield scope_id, hashlib.sha256(f"{scope_id}\0{n}\0{top}".encode()).hexdigest()
        else:
            unit_key = f"{scope_id}|{'&'.join(parts)}"
            payload = (
                f"{scope_id}\0channel={channel or ''}\0country={country or ''}"
                f"\0segment={segment or ''}\0{n}\0{top}"
            )
            yield unit_key, hashlib.sha256(payload.encode()).hexdigest()

    def handle(_key: str) -> None:
        nonlocal applied
        applied = apply_resolution(
            engine,
            scope_id,
            run_id=run_id,
            channel=channel,
            country=country,
            segment=segment,
        )

    try:
        summary = StageRunner(engine).run("resolve", units(), handle, run_id=run_id, catch=())
    except BaseException as exc:
        _close_run_aborting(engine, run_id, exc)
        raise
    _close_run(engine, run_id, FINISHED)
    return applied, summary.skipped


def _make_screen_llm(settings: Settings, db: DbTarget) -> LLM:
    """Build the small local model used for screening; the test seam for a fake adapter.

    One budget per invocation (= per run): ``settings.llm_budget_usd`` caps the run's spend.
    Calls are sent at ``screen.SCREEN_TEMPERATURE`` (SC-08).
    """
    return build_llm(
        settings,
        "local",
        db=db,
        budget_usd=settings.llm_budget_usd,
        timeout=settings.llm_timeout_s,
        max_tokens=settings.local_max_tokens,
        temperature=screen_mod.SCREEN_TEMPERATURE,
    )


SCREEN_PAID_MIN_MAX_TOKENS: Final = 4_096


def _screen_paid_max_tokens(settings: Settings) -> int:
    """Output limit of ``screen --cloud`` and ``screen --extractor-model`` (SCREENCUT-783).

    ``DM_CLOUD_MAX_TOKENS``, but at least ``SCREEN_PAID_MIN_MAX_TOKENS``: the default of 1024 cut
    off the longest replies. It is no part of the unit digest, so no stored verdict is owed again.
    """
    return max(settings.cloud_max_tokens, SCREEN_PAID_MIN_MAX_TOKENS)


def _make_screen_cloud_llm(settings: Settings, db: DbTarget) -> LLM:
    """Cloud model (``DM_CLOUD_LLM_MODEL``) for ``screen --cloud`` (SC-06); test seam.

    Goes through ``build_llm(..., "cloud")``: the CS-01 cumulative guard and ledger line, and
    ``settings.llm_budget_usd`` as the per-run cap. No temperature is sent: ``build_llm`` refuses
    sampling parameters for the cloud backend (CV-10-DT), so SC-08's temperature 0 is local-only.
    """
    return build_llm(
        settings,
        "cloud",
        db=db,
        budget_usd=settings.llm_budget_usd,
        timeout=settings.llm_timeout_s,
        max_tokens=_screen_paid_max_tokens(settings),
    )


def _make_screen_named_llm(
    settings: Settings,
    named: model_routing.NamedModel,
    db: DbTarget,
    *,
    spend: RunSpend | None = None,
) -> LLM:
    """Named model (``DM_EXTRACTOR_MODEL``) for ``screen --extractor-model`` (SCREEN-754).

    Routes through :func:`build_named_llm` at the resolved provider endpoint, priced by
    ``DM_MODEL_RATES``, guarded by the CS-01 cumulative ledger and capped per run by
    ``settings.llm_budget_usd`` on the shared ``spend`` counter. No temperature is sent.
    """
    return build_named_llm(
        settings,
        named,
        db=db,
        budget_usd=settings.llm_budget_usd,
        timeout=settings.llm_timeout_s,
        max_tokens=_screen_paid_max_tokens(settings),
        spend=spend,
    )


def _refuse_run_budget(
    projected: float, budget: float, model: str, *, basis: str | None = None, measured: bool = False
) -> NoReturn:
    """Exit 2 explaining a per-run pre-flight refusal (understand, silent-audit; BG-02).

    Only this invocation's spend counts (zero before any call), so the planned figure alone
    exceeds the budget. Cross-run protection is the CS-01 cumulative ledger cap. ``basis`` (BG-03,
    understand) adds a line naming where the figure comes from; ``measured`` says that it is not
    purely the worst case.
    """
    figure = "planned cost" if measured else "planned worst case"
    basis_line = "" if basis is None else f"  basis: {basis}\n"
    minimum = math.ceil(round(projected * 100, 6)) / 100
    typer.echo(
        f"error: budget: planned calls up to {projected:.4f} USD"
        f" exceed DM_LLM_BUDGET_USD {budget:.4f} (per-run cap)\n"
        f"  {figure} for this run on model {model}: {projected:.4f} USD\n"
        f"{basis_line}"
        f"  minimum DM_LLM_BUDGET_USD that would pass: {minimum:.2f}\n"
        "  note: this pre-flight is per-run (prior spend in this database does not count);"
        " the cross-run cap is DM_CLOUD_TOTAL_BUDGET_USD (CS-01 ledger)",
        err=True,
    )
    raise typer.Exit(2)


def _open_run(engine: Engine, stage: str) -> int:
    """Insert one ``run`` row for this invocation and return its id."""
    with Session(engine) as session, session.begin():
        run = Run(stage=stage, status=RUNNING, started_at=datetime.now(UTC))
        session.add(run)
        session.flush()
        return run.id


def _close_run(engine: Engine, run_id: int, status: str) -> None:
    """Mark the invocation's run row ``finished``/``failed`` with its end time."""
    with Session(engine) as session, session.begin():
        run = session.get(Run, run_id)
        if run is None:  # pragma: no cover - the row was just created
            raise RuntimeError(f"run {run_id} disappeared")
        run.status = status
        run.finished_at = datetime.now(UTC)


def _exit_database_unavailable(
    engine: Engine, run_id: int | None, exc: SQLAlchemyError
) -> NoReturn:
    """Close ``run_id`` FAILED best-effort, print one ``database unavailable`` line, exit 2.

    A second database failure during the close stays silent so exactly one line is printed and
    the database URL is never echoed (CR-16, CR-18).
    """
    if run_id is not None:
        try:
            _close_run(engine, run_id, FAILED)
        except SQLAlchemyError:
            pass
    typer.echo(f"error: database unavailable ({type(exc).__name__})", err=True)
    raise typer.Exit(2) from None


def _close_run_aborting(engine: Engine, run_id: int | None, exc: BaseException) -> None:
    """Best-effort FAILED close for a crawl that aborts with ``exc`` (CR-17).

    If the close raises ``SQLAlchemyError``, one stderr line names it (the database URL is
    never echoed); the caller then re-raises ``exc``, so a close failure never replaces the
    original exception.
    """
    if run_id is None:
        return
    try:
        _close_run(engine, run_id, FAILED)
    except SQLAlchemyError as close_exc:
        typer.echo(f"error: database unavailable ({type(close_exc).__name__})", err=True)


NOT_DONE_IDS_SHOWN = 20  # a longer list is given as a count only


def _not_done(what: str, count: int, ids: Iterable[object], id_kind: str = "") -> str:
    """``<what> not done: N``, with the distinct ids while they are few (CAP-700)."""
    distinct = list(dict.fromkeys(ids))
    if len(distinct) > NOT_DONE_IDS_SHOWN:
        return f"{what} not done: {count}"
    return f"{what} not done: {count} ({id_kind}{' ' if id_kind else ''}{_comma(distinct)})"


def _left(not_done: Sequence[object]) -> str:
    """The end of a count line on stdout: nothing, or `` not_done N`` after a cap stop."""
    return f" not_done {len(not_done)}" if not_done else ""


def _comma(ids: Iterable[object]) -> str:
    return ", ".join(map(str, ids))


def _echo_cap_stop(cap: float, spent: float, not_done: str, then: str) -> None:
    """The one stderr line of a run stopped by its spend cap (CAP-699 to CAP-701): what was not
    done and what to do next. The caller closes the run row ``failed`` and exits 1."""
    typer.echo(
        f"error: stopped by the spend cap: cap {cap:.4f} USD, spent {spent:.4f} USD;"
        f" {not_done}; {then}",
        err=True,
    )


def _run_spend(llm: LLM, engine: Engine, run_id: int) -> float:
    """USD counted against the cap of ``llm``; from the call log when it has no counter."""
    return llm.spent if isinstance(llm, BudgetedLLM) else cost_estimate.run_cost(engine, run_id)


def _layer_countries(pack: ScopePack, layer: str) -> tuple[str, ...]:
    """:func:`core.screen.layer_countries`; an unknown layer exits 2."""
    try:
        return screen_mod.layer_countries(pack, layer)
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None


class _ScreenBudgetStop(Exception):
    """Raised by the screen handler so StageRunner records the unit failed and stops."""


def run_screen(
    scope: Path,
    layer: str | None,
    limit: int | None,
    dry_run: bool,
    jobs: int = 1,
    rescreen_changed: bool = False,
    cloud: bool = False,
    extractor_model: bool = False,
) -> None:
    """Screen each ``unscreened`` entity of ``scope``'s id with the small local model.

    Entities in id order, at most ``limit``. Prints one line per entity and the final
    ``screened S skipped K errors E``. Exits 1 if any entity errored, 2 on bad setup.

    With ``jobs`` > 1 (LM-04) up to ``jobs`` ``screen_entity`` calls run on a bounded thread pool,
    prefetched at most ``jobs`` units ahead of the StageRunner; results, output lines and unit
    records stay on the main thread in id order. A budget stop cancels not-yet-started calls;
    running ones finish and their results are stored, as they are paid for.

    CAP-701: ``LlmBudgetExceeded`` stops the run. The refused entity and every later one this run
    would have sent to the model are ``not_done``, not errors; they are read without a call.

    ``rescreen_changed`` (SC-03) reads every entity of the scope and also screens those whose
    current text, or the prompt version, is not that of their last verdict. ``limit`` then counts
    the entities sent to the model, so unchanged ones do not use it up. A failed call keeps the
    old verdict and status. The flag is removed, and this becomes the default, after a live run has
    been read.

    ``layer`` (GAPS-782) tells the model the countries of that layer
    (:func:`core.screen.layer_countries`; a layer with ``*`` adds nothing, an unknown one exits 2).
    They join the unit digest, so a verdict counts only for the same countries: with
    ``rescreen_changed`` an entity screened for others, or for none, is asked again. An entity has
    one status for the whole scope: the last screening decides, whatever layer it was for, and a
    later run without the flag keeps it. One stderr line of a run with countries says so.

    ``cloud`` (``screen --cloud``, SC-06) screens on the cloud model via
    :func:`_make_screen_cloud_llm`: the CS-01 ledger guard refuses before any call or run row
    (exit 2), and ``settings.llm_budget_usd`` caps the run's spend.

    ``extractor_model`` (``screen --extractor-model``, SCREEN-754, opt-in) screens on the named
    ``DM_EXTRACTOR_MODEL`` (else ``DM_CLOUD_LLM_MODEL``) via :func:`_make_screen_named_llm`,
    priced by ``DM_MODEL_RATES`` and preflighted via :func:`_preflight_named` before opening the
    ``screen`` run. Mutually exclusive with ``--cloud``; requires ``DM_LLM_BUDGET_USD > 0`` and
    positive ``DM_MODEL_RATES``.
    """
    if cloud and extractor_model:
        typer.echo("error: --extractor-model is not combined with --cloud", err=True)
        raise typer.Exit(2)
    settings = _load(scope)
    if dry_run:
        if layer is not None:
            _layer_countries(_load_pack_or_exit(scope), layer)  # exits 2 like the run itself
        _print_plan("screen", scope, layer, limit, settings)
        if cloud or extractor_model:
            typer.echo(f"output limit per call: {_screen_paid_max_tokens(settings)} tokens")
        return
    pack = _load_pack_or_exit(scope)
    countries = () if layer is None else _layer_countries(pack, layer)
    named: model_routing.NamedModel | None = None
    if extractor_model:
        if settings.llm_budget_usd <= 0:
            typer.echo(
                "error: screen --extractor-model needs DM_LLM_BUDGET_USD > 0"
                " (the cap must be live)",
                err=True,
            )
            raise typer.Exit(2)
        try:
            named = model_routing.resolve(settings, model_routing.EXTRACTOR)
            model_routing.require_explicit_provider(settings, [named])
        except model_routing.ModelRoutingError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        if named.rate_in <= 0 or named.rate_out <= 0:
            typer.echo(
                f"error: {named.setting} ({named.model}) needs DM_MODEL_RATES"
                f" {named.model}=IN/OUT > 0 (the cap must be live)",
                err=True,
            )
            raise typer.Exit(2)
    named_extractor = None if named is None else f"{named.provider}/{named.model}"
    if countries:
        line = (
            f"countries of this run: {', '.join(countries)}; an entity has one status for the"
            " whole scope, from its last screening"
        )
        if not rescreen_changed:
            line += (
                "; entities already screened keep theirs, whatever layer it was for"
                " (--rescreen-changed asks again)"
            )
        typer.echo(line, err=True)
    digest_extra: dict[str, Any] = {}  # joined only when set
    if named_extractor is not None:
        digest_extra["named_extractor"] = named_extractor
    if countries:
        digest_extra["countries"] = countries

    engine = _open_engine(settings)
    run_id: int | None = None
    try:
        spend = RunSpend()
        try:
            if named is not None:
                llm = _make_screen_named_llm(settings, named, engine, spend=spend)
            elif cloud:
                llm = _make_screen_cloud_llm(settings, engine)
            else:
                llm = _make_screen_llm(settings, engine)
        except (ValueError, LlmError) as exc:  # unbuildable backend: bad setup, exit 2
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        if named is not None:  # SCREEN-754: endpoint check before opening the screen run
            typer.echo(f"preflight: {named.setting} {named.model} on provider {named.provider}")
            _preflight_named(
                settings, engine, [named], budget_usd=settings.llm_budget_usd, spend=spend
            )

        run_id = _open_run(engine, "screen")
        screened = skipped = errors = unchanged = 0
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=jobs) if jobs > 1 else None
        # Units handed to the StageRunner, keyed by unit key: entity and a result getter.
        current: dict[str, tuple[EntityRef, Callable[[], ScreenResult]]] = {}
        # Prefetch window in id order: ``(entity, None)`` is a no-text skip.
        window: deque[tuple[EntityRef, tuple[str, str, Callable[[], ScreenResult]] | None]] = (
            deque()
        )
        futures: dict[str, concurrent.futures.Future[ScreenResult]] = {}  # those in the window
        not_done: list[int] = []  # CAP-701: entity ids the spend cap left without a verdict

        def call(entity: EntityRef, text: str) -> ScreenResult:
            return screen_entity(
                llm,
                pack,
                name=entity.name,
                domain=entity.primary_domain,
                text=text,
                run_id=run_id,
                max_chars=DEFAULT_MAX_CHARS,
                countries=countries,
            )

        def units() -> Iterator[tuple[str, str]]:
            nonlocal skipped
            source = (
                iter_entities(engine, pack.scope.id)
                if rescreen_changed
                else iter_entities(engine, pack.scope.id, limit=limit, status=STATUS_UNSCREENED)
            )
            exhausted = False
            sent = 0

            def fill() -> None:
                nonlocal exhausted, sent, unchanged
                while not exhausted and sum(1 for _, u in window if u) < max(jobs, 1):
                    if limit is not None and sent >= limit:
                        exhausted = True
                        return
                    entity = next(source, None)
                    if entity is None:
                        exhausted = True
                        return
                    text = load_entity_text(engine, entity.id)
                    if not text.strip():
                        window.append((entity, None))
                        continue
                    digest = _screen_unit_digest(pack.scope.id, text, cloud=cloud, **digest_extra)
                    if rescreen_changed and not is_screen_owed(engine, entity.id, digest):
                        unchanged += 1
                        continue
                    sent += 1
                    getter: Callable[[], ScreenResult]
                    if pool is None or not_done:  # after a cap stop nothing is submitted
                        getter = functools.partial(call, entity, text)
                    else:
                        future = pool.submit(call, entity, text)
                        futures[str(entity.id)] = future
                        getter = future.result
                    window.append((entity, (str(entity.id), digest, getter)))

            while True:
                fill()
                if not window:
                    return
                entity, unit = window.popleft()
                if unit is None:
                    # Not recorded as a unit: it is retried once text arrives.
                    typer.echo(f"skipped {entity.id} no-text")
                    skipped += 1
                    continue
                key, digest, getter = unit
                current.clear()
                current[key] = (entity, getter)
                reopen_owed_unit(engine, entity.id, digest)
                yield key, digest

        def handle(key: str) -> None:
            nonlocal screened, errors
            entity, getter = current.pop(key)
            futures.pop(key, None)
            try:
                result = getter()
            except LlmBudgetExceeded as exc:
                # The run's budget is spent: stop cleanly, the rest stay unscreened.
                not_done.append(entity.id)
                raise _ScreenBudgetStop from exc
            except (ScreenError, LlmError) as exc:
                # Invalid output or a failed call keeps the entity's status, for a retry.
                typer.echo(f"error {entity.id} {type(exc).__name__}: {exc}")
                errors += 1
                raise
            status = record_screen_result(engine, entity_id=entity.id, run_id=run_id, result=result)
            segments = ",".join(result.segments) if result.segments else "-"
            typer.echo(f"ok {entity.id} {status} {result.confidence:.2f} {segments}")
            screened += 1

        try:
            work = units()

            def run_units(todo: Iterable[tuple[str, str]]) -> None:
                StageRunner(engine).run(
                    "screen", todo, handle, run_id=run_id, catch=(ScreenError, LlmError)
                )

            try:
                run_units(work)
            except _ScreenBudgetStop:
                if pool is not None:  # calls in flight end, the others are cancelled
                    pool.shutdown(wait=True, cancel_futures=True)
                for key, digest in work:  # the rest, without a further call
                    ended = futures.pop(key, None)
                    if (
                        ended is not None
                        and not ended.cancelled()
                        and not isinstance(ended.exception(), LlmBudgetExceeded)
                    ):
                        run_units([(key, digest)])
                    elif not _unit_done(engine, "screen", key, digest):
                        not_done.append(int(key))
            finally:
                if pool is not None:
                    # Not-yet-started calls are cancelled; running ones finish.
                    pool.shutdown(wait=True, cancel_futures=True)
        except SQLAlchemyError:
            raise  # the outer handler closes the run best-effort and prints one line (AB-01)
        except BaseException as exc:
            _close_run_aborting(engine, run_id, exc)
            raise
        _close_run(engine, run_id, FAILED if errors or not_done else FINISHED)
        spent = _run_spend(llm, engine, run_id) if not_done else 0.0
    except SQLAlchemyError as exc:  # a paged read or write failed: bad setup, URL never echoed
        _exit_database_unavailable(engine, run_id, exc)
    finally:
        engine.dispose()

    if rescreen_changed:
        typer.echo(f"unchanged {unchanged}")
    typer.echo(f"screened {screened} skipped {skipped} errors {errors}" + _left(not_done))
    if not_done:
        _echo_cap_stop(
            settings.llm_budget_usd,
            spent,
            _not_done("entities", len(not_done), not_done),
            ("they keep their status" if rescreen_changed else "they stay unscreened")
            + "; the same command screens them",
        )
    if errors or not_done:
        raise typer.Exit(1)


def _make_embedder(settings: Settings, model: str) -> Embedder:
    """Build the embedder for the Index stage; the test seam for a fake adapter."""
    return build_embedder(settings, model)


def _make_reranker(settings: Settings, model: str) -> Reranker:
    """Build the Assess reranker (``DM_RERANKER_URL``); the test seam for a fake adapter."""
    return build_reranker(settings, model)


def _run_index_unit(
    engine: Engine,
    run_id: int,
    embedder: Embedder,
    model: str,
    batch_size: int,
    limit: int | None,
    scope_id: str,
) -> tuple[EmbedStats, int]:
    """RT-01: run ``embed_pending_chunks`` as one :class:`core.runs.StageRunner` unit.

    Stage ``index``, unit key ``"<model>"``, input hash = sha256 over the model, the pending
    chunk count + max pending chunk id for that model (one aggregate query, the
    ``core.embed_store`` pending predicate), ``limit``, ``batch_size`` and, while any chunk is
    pending, the run id (so pending work never skips). A unit already
    ``done`` for the same hash is skipped (no embedding, zero stats). Errors fail the unit and
    propagate; the caller owns the run row. Returns ``(stats, skipped)``.
    """
    stats = EmbedStats(embedded=0, batches=0)

    def units() -> Iterator[tuple[str, str]]:
        with engine.connect() as conn:
            n, top = conn.execute(
                select(func.count(ChunkRow.id), func.max(ChunkRow.id)).where(
                    pending_chunks(model, scope_id)
                )
            ).one()
        # Pending chunks never match a done unit (a model switch can recreate an old pending
        # state); with none pending the hash is stable so an unchanged rerun skips.
        nonce = run_id if n else ""
        raw = f"{model}\0{n}\0{top}\0{limit}\0{batch_size}\0{nonce}"
        yield model, hashlib.sha256(raw.encode()).hexdigest()

    def handle(_key: str) -> None:
        nonlocal stats
        stats = embed_pending_chunks(
            engine, embedder, model=model, batch_size=batch_size, limit=limit, scope_id=scope_id
        )

    summary = StageRunner(engine).run("index", units(), handle, run_id=run_id, catch=())
    return stats, summary.skipped


def run_index(scope: Path, model: str, batch_size: int, limit: int | None) -> None:
    """Embed pending chunks via the configured embedding service inside a ``run`` row (IX-02).

    Chunks of other scopes' entities are left out (SITE-710): retrieval reads vectors per entity, so
    they are embedded with their own pack. One stderr line counts them. Pages without an entity are
    embedded with any pack.

    Prints ``embedded <n> batches <m>`` on success; ``EmbeddingError``/``EmbedStoreError`` print
    ``error <ErrorName>: <message>`` on stderr with the run ``failed`` and exit 1. The embedder is
    built before the run row opens, so an unbuildable backend (``ValueError``) exits 2 with
    ``error: <message>`` and no run row; any other error or interrupt after that closes the run
    ``failed`` before propagating (IX-05). A failed abort close prints one ``database unavailable``
    line without replacing the original exception; a ``SQLAlchemyError`` exits 2 with one such
    line and no database URL (AB-01).
    """
    if not model.strip():
        typer.echo("error: --model must be non-empty", err=True)
        raise typer.Exit(2)
    if batch_size < 1:
        typer.echo("error: --batch-size must be at least 1", err=True)
        raise typer.Exit(2)
    if limit is not None and limit < 0:
        typer.echo("error: --limit must be non-negative", err=True)
        raise typer.Exit(2)
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    engine = _open_engine(settings)
    run_id: int | None = None
    try:
        try:
            embedder = _make_embedder(settings, model)
        except ValueError as exc:  # unbuildable backend: bad setup, exit 2, no run row
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        run_id = _open_run(engine, "index")
        try:
            stats, skipped = _run_index_unit(
                engine, run_id, embedder, model, batch_size, limit, pack.scope.id
            )
            with engine.connect() as conn:
                left = conn.scalar(
                    select(func.count(ChunkRow.id)).where(
                        pending_chunks(model, pack.scope.id, other_scopes=True)
                    )
                )
        except (EmbeddingError, EmbedStoreError) as exc:
            typer.echo(f"error {type(exc).__name__}: {exc}", err=True)
            _close_run(engine, run_id, FAILED)
            raise typer.Exit(1) from None
        except SQLAlchemyError:
            raise  # the outer handler closes the run best-effort and prints one line (AB-01)
        except BaseException as exc:
            # An unexpected error or interrupt must not leave the run row open.
            _close_run_aborting(engine, run_id, exc)
            raise
        _close_run(engine, run_id, FINISHED)
        typer.echo(f"embedded {stats.embedded} batches {stats.batches}")
        if skipped:
            typer.echo(f"skipped {skipped}")
        if left:
            typer.echo(
                f"{left} chunk(s) of other scopes not embedded: run index with their packs",
                err=True,
            )
    except SQLAlchemyError as exc:  # URL never echoed; a failed close stays silent (AB-01)
        _exit_database_unavailable(engine, run_id, exc)
    finally:
        engine.dispose()


def run_search(query: str, entity_id: int | None, limit: int) -> None:
    """Print one line per BM25 hit of :func:`search_chunks`; read-only, exit 2 on bad input.

    Validation precedes :func:`_open_engine`. ``no hits`` is printed when there are none;
    ``Engine`` is disposed in ``finally`` whatever happens.
    """
    if not query.strip():
        typer.echo("error: query must be non-blank", err=True)
        raise typer.Exit(2)
    if limit < 1:
        typer.echo("error: --limit must be at least 1", err=True)
        raise typer.Exit(2)
    settings = load_settings()
    engine = _open_engine(settings)
    try:
        hits = search_chunks(engine, query, limit=limit, entity_id=entity_id)
    finally:
        engine.dispose()
    if not hits:
        typer.echo("no hits")
        return
    for hit in hits:
        line = f"{hit.score:.4f} chunk {hit.chunk_id} snapshot {hit.snapshot_id} seq {hit.seq}"
        if hit.heading_path:
            line = f"{line} {' > '.join(hit.heading_path)}"
        typer.echo(line)


def run_assessments(
    scope: Path, entity_id: int | None, criterion_id: str | None, rubric_version: str | None
) -> None:
    """Print the current view (AS-11): one line per latest assessment plus its evidence lines.

    Read-only via :func:`core.assessment_store.current_assessments`; ``no assessments`` when
    empty (exit 0); setup errors exit 2. ``scope`` is validated and loads settings; assessments
    carry no scope column, so the listing is not narrowed by it.
    """
    settings = _load(scope)
    engine = _open_engine(settings)
    try:
        rows = current_assessments(
            engine, entity_id=entity_id, criterion_id=criterion_id, rubric_version=rubric_version
        )
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    finally:
        engine.dispose()
    if not rows:
        typer.echo("no assessments")
        return
    for row in rows:
        typer.echo(
            f"assessment {row.id} entity {row.entity_id} criterion {row.criterion_id}"
            f" rubric {row.rubric_version} status {row.status} route {row.route_kind}"
            f" decided_by {row.decided_by} run {row.run_id}"
        )
        for ev in row.evidence:
            typer.echo(f"  evidence chunk {ev.chunk_id} grounded {'yes' if ev.grounded else 'no'}")


def _fmt_metric(value: float | None) -> str:
    return "-" if value is None else f"{value:.3f}"


ENGINE_THRESHOLDS = Path(__file__).resolve().parent.parent / "eval" / "thresholds.yaml"


def run_eval(
    scope: Path,
    rubric_version: str | None,
    gold: Path | None,
    gate: bool = False,
    thresholds_path: Path | None = None,
    gate_out: Path | None = None,
    abstention: bool = False,
    compare_rubric_version: str | None = None,
) -> None:
    """Score current assessments against a gold set (EV-02) and print EV-01 metrics.

    Gold labels (:func:`core.gold_set.load_gold_set`, default ``<scope>/gold/labels.jsonl``)
    are paired with the current assessment of the same (entity, criterion); entities resolve
    by (scope id, primary domain). Labels with no current assessment are counted as
    ``unmatched N`` and excluded, never auto-labelled. Prints one line per criterion (sorted),
    then ``overall``. Memory: dicts keyed by gold labels only (bounded, ~30 entities x
    criteria); entities and assessments are read in batches. With no ``--rubric-version`` and
    several versions current for one pair, the newest assessment is used. A missing gold file,
    a gold-set error, a pack error or a database error exits 2.

    EV-03 ``gate``: thresholds load before any database read from ``ENGINE_THRESHOLDS``
    (repo-root ``eval/thresholds.yaml``, located from this file, not the CWD) merged with
    ``thresholds_path`` or ``<scope>/eval/thresholds.yaml``; after the metric lines prints
    ``gate <criterion> pass|fail <reasons>`` (sorted) and ``gate overall pass|fail``, exiting 1
    on any failure. A missing engine file or a ``ThresholdsError`` exits 2.

    EV-04 ``gate_out``: after the gate lines writes :func:`core.eval_thresholds.gate_report`
    as JSON atomically (``<FILE>.tmp`` then rename), also on failure (exit stays 1).
    ``gate_out`` without ``gate`` exits 2 before any setup or database read.

    CV-02 ``abstention``: after each metric line prints
    ``<name> over_claim_rate X miss_rate Y correct_abstention Z``. ``compare_rubric_version``
    (needs ``rubric_version``, else exit 2 before any setup or database read) reads that version
    with the same batched iterator and, after the metric lines, prints per criterion (sorted)
    then overall ``paired <name> n N both_right A only_base_right B only_compare_right C
    both_wrong D`` over gold pairs matched in both versions (base = ``rubric_version``).
    """
    if gate_out is not None and not gate:
        typer.echo("error: --gate-out requires --gate", err=True)
        raise typer.Exit(2)
    if compare_rubric_version is not None and rubric_version is None:
        typer.echo("error: --compare-rubric-version requires --rubric-version", err=True)
        raise typer.Exit(2)
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    limits: Thresholds | None = None
    if gate:
        override = thresholds_path or scope / "eval" / "thresholds.yaml"
        if thresholds_path is not None and not thresholds_path.is_file():
            typer.echo(f"error: thresholds file not found: {thresholds_path}", err=True)
            raise typer.Exit(2)
        try:
            limits = load_thresholds(ENGINE_THRESHOLDS, override)
        except FileNotFoundError:
            typer.echo(f"error: thresholds file not found: {ENGINE_THRESHOLDS}", err=True)
            raise typer.Exit(2) from None
        except (ThresholdsError, OSError, UnicodeDecodeError) as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
    path = gold if gold is not None else scope / "gold" / "labels.jsonl"
    statuses = {s.id for s in pack.rubric.status_scale}
    if abstention and SILENT not in statuses:
        typer.echo(
            f"error: --abstention needs status {SILENT!r} in the pack status_scale", err=True
        )
        raise typer.Exit(2)
    valued = [s for s in pack.rubric.status_scale if s.value is not None]
    top_status = max(valued, key=lambda s: s.value or 0).id if valued else ""
    by_domain = _load_gold_by_domain(path, statuses)
    total = sum(len(v) for v in by_domain.values())
    engine = _open_engine(settings)
    versions = [rubric_version]
    if compare_rubric_version is not None:
        versions.append(compare_rubric_version)
    try:
        human, found = _collect_gold_pairs(engine, pack.scope.id, by_domain, versions)
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    finally:
        engine.dispose()
    auto = found[0]
    other = found[1] if compare_rubric_version is not None else {}
    typer.echo(f"unmatched {total - len(auto)}")
    pairs = ((key[1], row.status, human[key]) for key, row in auto.items())
    kwargs = {"top_status": top_status} if top_status else {}
    values = {s.id: s.value for s in pack.rubric.status_scale} if abstention else None
    metrics = compute_metrics(pairs, silent_status=SILENT, values=values, **kwargs)
    for m in metrics:
        name = "overall" if m.criterion_id == OVERALL else m.criterion_id
        typer.echo(
            f"{name} n {m.n} accuracy {_fmt_metric(m.accuracy)} kappa {_fmt_metric(m.kappa)}"
            f" silent_rate {_fmt_metric(m.silent_rate)}"
            f" false_strong_rate {_fmt_metric(m.false_strong_rate)}"
        )
        if abstention:
            typer.echo(
                f"{name} over_claim_rate {_fmt_metric(m.over_claim_rate)}"
                f" miss_rate {_fmt_metric(m.miss_rate)}"
                f" correct_abstention {_fmt_metric(m.correct_abstention_share)}"
            )
            typer.echo(
                f"{name} over_claim_count {m.over_claim_count}"
                f" over_claim_upper {_fmt_metric(m.over_claim_upper)}"
                f" miss_count {m.miss_count} miss_upper {_fmt_metric(m.miss_upper)}"
            )
    if compare_rubric_version is not None:
        _print_paired(human, auto, other)
    if limits is not None:
        results = check_gate(metrics, limits)
        for r in results:
            suffix = "pass" if r.passed else "fail " + ",".join(r.reasons)
            typer.echo(f"gate {r.criterion_id} {suffix}")
        ok = all(r.passed for r in results)
        typer.echo(f"gate overall {'pass' if ok else 'fail'}")
        if gate_out is not None:
            _write_atomic(gate_out, json.dumps(gate_report(results), indent=2) + "\n")
        if not ok:
            raise typer.Exit(1)


def _load_gold_by_domain(path: Path, statuses: set[str]) -> dict[str, dict[str, str]]:
    """Load gold labels as ``{primary_domain: {criterion_id: status}}``; errors exit 2."""
    by_domain: dict[str, dict[str, str]] = {}
    try:
        for label in load_gold_set(path, statuses):
            by_domain.setdefault(label.primary_domain, {})[label.criterion_id] = label.status
    except FileNotFoundError:
        typer.echo(f"error: gold file not found: {path}", err=True)
        raise typer.Exit(2) from None
    except (GoldSetError, OSError, UnicodeDecodeError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    return by_domain


def _collect_gold_pairs(
    engine: Engine,
    scope_id: str,
    by_domain: dict[str, dict[str, str]],
    versions: list[str | None],
) -> tuple[dict[tuple[int, str], str], list[dict[tuple[int, str], CurrentAssessment]]]:
    """Pair gold labels with current assessments in ``engine`` (EV-02, shared with BO-01).

    Returns ``human`` ((entity id, criterion) -> gold status) and one dict per ``versions``
    entry holding the newest current assessment per gold pair. ``SQLAlchemyError`` propagates.
    """
    human: dict[tuple[int, str], str] = {}
    found: list[dict[tuple[int, str], CurrentAssessment]] = [{} for _ in versions]
    for ref in iter_entities(engine, scope_id):
        for criterion_id, status in by_domain.get(ref.primary_domain, {}).items():
            human[(ref.id, criterion_id)] = status
    if not human:
        return human, found
    entity_ids = sorted({key[0] for key in human})
    for version, into in zip(versions, found, strict=True):
        for row in iter_current_assessments(engine, entity_ids=entity_ids, rubric_version=version):
            key = (row.entity_id, row.criterion_id)
            if key in human:
                prev = into.get(key)
                if prev is None or (row.created_at, row.id) > (prev.created_at, prev.id):
                    into[key] = row
    return human, found


def _parse_variants(variants: list[str]) -> list[tuple[str, str]]:
    """Parse ``NAME=DATABASE_URL`` options; fewer than two, malformed or duplicate exit 2."""
    parsed: list[tuple[str, str]] = []
    for text in variants:
        name, sep, url = text.partition("=")
        name = name.strip()
        if not sep or not name or not url or any(c.isspace() for c in name):
            typer.echo("error: --variant must be NAME=DATABASE_URL", err=True)
            raise typer.Exit(2)
        if any(name == n for n, _ in parsed):
            typer.echo(f"error: duplicate --variant name: {name}", err=True)
            raise typer.Exit(2)
        parsed.append((name, url))
    if len(parsed) < 2:
        typer.echo("error: bakeoff needs at least two --variant options", err=True)
        raise typer.Exit(2)
    return parsed


def _parse_since(since: str | None) -> datetime | None:
    """Parse ``--since`` as ISO 8601 (``Z`` allowed; no offset means UTC); bad value exits 2."""
    if since is None:
        return None
    try:
        return datetime.fromisoformat(since.strip())
    except ValueError:
        typer.echo("error: --since must be an ISO 8601 timestamp (UTC if no offset)", err=True)
        raise typer.Exit(2) from None


def run_bakeoff(
    scope: Path,
    gold: Path | None,
    rubric_version: str | None,
    variants: list[str],
    since: str | None = None,
    why_silent: bool = False,
) -> None:
    """Score each variant run database against one gold set and print comparable lines (BO-01).

    Each ``NAME=DATABASE_URL`` is a pre-run database (one configuration: model pair, chunk size,
    top-n, reranker). Prints ``variant NAME n N unmatched U accuracy A kappa K silent_rate S
    false_strong_rate F cost_usd C calls L`` (overall EV-01 metrics; cost and calls summed over
    that database's ``llm_call`` rows), ordered by accuracy descending (None last, ties by name),
    then ``common n M`` (gold pairs matched in every variant) and ``common NAME accuracy A kappa
    K`` per variant over only those pairs. Variant parsing errors exit 2 before any database
    read; a database error exits 2 (URL never echoed). Variants run sequentially; each engine is
    disposed before the next; memory is bounded by the gold labels per variant. With ``since``
    (BO-03) cost and calls sum only ``llm_call`` rows with ``created_at >= since`` so rows
    inherited from a copied base database are excluded; metrics are unaffected. Each variant line
    has ``miss_rate`` after ``silent_rate`` (BO-05: auto silent, gold positive, over n). With
    ``why_silent`` (BO-05) it then prints ``silent NAME n S miss M abstain A`` and one
    ``silent NAME cause C miss M abstain A`` per :data:`core.silent_breakdown.CAUSES`, read from
    the silent gold pairs' own assessment rows only.
    """
    parsed = _parse_variants(variants)
    since_at = _parse_since(since)
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    path = gold if gold is not None else scope / "gold" / "labels.jsonl"
    statuses = {s.id for s in pack.rubric.status_scale}
    valued = [s for s in pack.rubric.status_scale if s.value is not None]
    top_status = max(valued, key=lambda s: s.value or 0).id if valued else ""
    values = {s.id: s.value for s in pack.rubric.status_scale}
    by_domain = _load_gold_by_domain(path, statuses)
    total = sum(len(v) for v in by_domain.values())
    breakdowns: dict[str, Breakdown] = {}
    # Gold pairs keyed by (primary_domain, criterion) so entity ids may differ across databases.
    results: list[tuple[str, dict[tuple[str, str], tuple[str, str]], float, int]] = []
    for name, url in parsed:
        engine = _open_engine(dataclasses.replace(settings, database_url=url))
        try:
            human, found = _collect_gold_pairs(engine, pack.scope.id, by_domain, [rubric_version])
            domains = {ref.id: ref.primary_domain for ref in iter_entities(engine, pack.scope.id)}
            with Session(engine) as session:
                rows = summarise_llm_calls(session, since=since_at)
            if why_silent:
                pairs = ((r.id, human[k]) for k, r in found[0].items() if r.status == SILENT)
                breakdowns[name] = silent_breakdown(engine, pairs, SILENT)
        except SQLAlchemyError as exc:
            _exit_database_unavailable(engine, None, exc)
        finally:
            engine.dispose()
        matched = {
            (domains[key[0]], key[1]): (row.status, human[key]) for key, row in found[0].items()
        }
        results.append((name, matched, sum(r.cost for r in rows), sum(r.calls for r in rows)))

    def overall(pairs: dict[tuple[str, str], tuple[str, str]]) -> CriterionMetrics:
        items = ((key[1], auto, gold_status) for key, (auto, gold_status) in pairs.items())
        if top_status:
            metrics = compute_metrics(
                items, silent_status=SILENT, top_status=top_status, values=values
            )
        else:
            metrics = compute_metrics(items, silent_status=SILENT, values=values)
        return next(m for m in metrics if m.criterion_id == OVERALL)

    scored = [
        (name, matched, cost, calls, overall(matched)) for name, matched, cost, calls in results
    ]
    scored.sort(key=lambda r: (r[4].accuracy is None, -(r[4].accuracy or 0.0), r[0]))
    for name, matched, cost, calls, m in scored:
        typer.echo(
            f"variant {name} n {m.n} unmatched {total - len(matched)}"
            f" accuracy {_fmt_metric(m.accuracy)} kappa {_fmt_metric(m.kappa)}"
            f" silent_rate {_fmt_metric(m.silent_rate)} miss_rate {_fmt_metric(m.miss_rate)}"
            f" false_strong_rate {_fmt_metric(m.false_strong_rate)}"
            f" cost_usd {cost:.6f} calls {calls}"
        )
    for name, *_rest in scored:
        if name in breakdowns:
            b = breakdowns[name]
            typer.echo(f"silent {name} n {b.miss + b.abstain} miss {b.miss} abstain {b.abstain}")
            for cause in CAUSES:
                miss, abstain = b.cells[cause]
                typer.echo(f"silent {name} cause {cause} miss {miss} abstain {abstain}")
    common = set.intersection(*(set(r[1]) for r in scored))
    typer.echo(f"common n {len(common)}")
    for name, matched, _cost, _calls, _m in scored:
        c = overall({key: matched[key] for key in common})
        typer.echo(f"common {name} accuracy {_fmt_metric(c.accuracy)} kappa {_fmt_metric(c.kappa)}")


def _print_paired(
    human: dict[tuple[int, str], str],
    base: dict[tuple[int, str], CurrentAssessment],
    compare: dict[tuple[int, str], CurrentAssessment],
) -> None:
    """Print the CV-02 paired table over gold pairs matched in both rubric versions."""
    tables: dict[str, list[int]] = {}
    overall = [0, 0, 0, 0]
    for key in base.keys() & compare.keys():
        b = base[key].status == human[key]
        c = compare[key].status == human[key]
        cell = 0 if b and c else 1 if b else 2 if c else 3
        tables.setdefault(key[1], [0, 0, 0, 0])[cell] += 1
        overall[cell] += 1
    for name, t in [*sorted(tables.items()), ("overall", overall)]:
        typer.echo(
            f"paired {name} n {sum(t)} both_right {t[0]} only_base_right {t[1]}"
            f" only_compare_right {t[2]} both_wrong {t[3]}"
        )


def _parse_attribute_text(attribute: Attribute, text: str) -> object:
    """Parse CLI ``text`` per ``attribute.type``; raise ``ValueError`` when it does not parse.

    int uses ``int()``; float uses ``float()``; bool takes ``true``/``false`` only; enum and date
    pass the string through for :func:`core.attribute_store.record_attribute_value` to validate.
    """
    kind = attribute.type
    if kind == "int":
        try:
            return int(text)
        except ValueError:
            raise ValueError(f"attribute {attribute.id!r} expects an int, got {text!r}") from None
    if kind == "float":
        try:
            return float(text)
        except ValueError:
            raise ValueError(f"attribute {attribute.id!r} expects a float, got {text!r}") from None
    if kind == "bool":
        if text in ("true", "false"):
            return text == "true"
        raise ValueError(f"attribute {attribute.id!r} expects true or false, got {text!r}")
    return text


def _load_pack_or_exit(scope: Path) -> ScopePack:
    try:
        return load_scope_pack(scope)
    except ScopePackError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None


def run_sources(scope: Path) -> None:
    """Seed the ``source`` catalogue from the pack's sources (AD-02, AD-15) and print counts.

    One transaction via ``seed_sources``; a pack error or a database error exits 2 with one
    ``error:`` line (the database URL is never echoed).
    """
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    engine = _open_engine(settings)
    try:
        summary, skipped = _run_sources_unit(engine, pack)
    except Exception as exc:  # noqa: BLE001 - never echo the database URL
        typer.echo(f"error: database unavailable ({type(exc).__name__})", err=True)
        raise typer.Exit(2) from None
    finally:
        engine.dispose()
    typer.echo(
        f"inserted {summary.inserted} updated {summary.updated} unchanged {summary.unchanged}"
    )
    if skipped:
        typer.echo(f"skipped {skipped}")


def _run_sources_unit(engine: Engine, pack: ScopePack) -> tuple[SeedSummary, int]:
    """RT-01: run ``seed_sources`` as one :class:`core.runs.StageRunner` unit under one run.

    Stage ``sources``, unit key ``"<scope_id>"``, input hash = sha256 over the scope id, the
    canonical JSON of the pack's sources and the ``source`` row count + max id (one aggregate
    query), so a drifted table re-seeds. The hash is fixed before the seed, so a seed that
    inserts rows makes the next run one no-op pass; after that an unchanged rerun skips
    (``seed_sources`` not called, zero summary), as for ``index``.
    Any error fails the unit and the run, then propagates. Returns ``(summary, skipped)``.
    """
    scope_id = pack.scope.id
    sources_json = json.dumps(
        pack.sources.model_dump(mode="json"), sort_keys=True, separators=(",", ":")
    )

    def input_hash() -> str:
        with engine.connect() as conn:
            n, top = conn.execute(select(func.count(Source.id), func.max(Source.id))).one()
        payload = f"{scope_id}\0{sources_json}\0{n}\0{top}"
        return hashlib.sha256(payload.encode()).hexdigest()

    run_id = _open_run(engine, "sources")
    seeded = SeedSummary()

    def units() -> Iterator[tuple[str, str]]:
        yield scope_id, input_hash()

    def handle(_key: str) -> None:
        nonlocal seeded
        seeded = seed_sources(engine, pack)

    try:
        summary = StageRunner(engine).run("sources", units(), handle, run_id=run_id, catch=())
    except BaseException as exc:
        _close_run_aborting(engine, run_id, exc)
        raise
    _close_run(engine, run_id, FINISHED)
    return seeded, summary.skipped


def _open_claim_register(pack: ScopePack, source_id: str) -> RegisterCheck:
    """Open the register file of one ``verify_with`` id, or carry the reason it is refused."""
    source = find_source(pack.sources.sources, source_id, adapter="accreditation_csv")
    if isinstance(source, str):
        return RegisterCheck(refused=source)
    path, complete_for = register_params(pack.path, source)
    register = CsvAccreditationRegister(path, name=source_id, fold=normalise_name)
    return RegisterCheck(
        register=register,
        sha256=register.sha256,
        complete_for=complete_for,
        scope_filter=scope_filter(source),
    )


def run_verify_claims(scope: Path, check_date: date) -> None:
    """Check claims against the pack's register files (SO-02) and print one line of counts.

    Reads the current assessments of criteria with ``verify_with`` for the pack's version and
    appends ``claim_check`` rows via :func:`core.claim_check.verify_claims` under one
    ``verify-claims`` run row; assessments are not changed. Silent cells get receipt rows
    (``receipts``); claimed cells also carry a rule-G ``adjusted_status`` in ``details_json``.
    Every register is read before the database is opened and all stay in memory: a bad path or a
    malformed file exits 2 with one line and writes nothing. A source that is missing or lacks
    ``access`` or ``licence`` is not opened; its claims are ``not_checkable``. Outcomes do not
    change the exit code (0).
    """
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    ids = {c.verify_with for t in pack.rubric.topics for c in t.criteria if c.verify_with}
    try:
        registers = {source_id: _open_claim_register(pack, source_id) for source_id in sorted(ids)}
    except (RegisterError, ScopePackError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    engine = _open_engine(settings)
    run_id: int | None = None
    try:
        run_id = _open_run(engine, "verify-claims")
        counts = verify_claims(engine, pack, registers, check_date)
        _close_run(engine, run_id, FINISHED)
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, run_id, exc)
    except BaseException as exc:
        _close_run_aborting(engine, run_id, exc)
        raise
    finally:
        engine.dispose()
    total = counts["receipts"] + sum(counts[outcome] for outcome in OUTCOMES)
    parts = [f"{key} {counts[key]}" for key in (*OUTCOMES, "receipts", "stored")]
    typer.echo(f"assessments {total} {' '.join(parts)}")


def run_infer_practices(scope: Path) -> None:
    """Store practices implied by confirmed register checks (SO-02, Op r546 step 3); one line.

    Runs :func:`core.implied_practice.infer_practices` under one ``infer-practices`` run row:
    the pack's ``implied_practices`` rules become ``inferred`` attribute values whose inference
    premises name the confirming ``claim_check`` and the register receipt. Other outcomes imply
    nothing; a rerun stores nothing new. A rule value its attribute rejects exits 2 before the
    database is opened.
    """
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    attributes = {a.id: a for a in pack.attributes.attributes}
    for rule in pack.attributes.implied_practices:
        for attribute_id, value in rule.attributes.items():
            try:
                _checked_attribute_value(attributes[attribute_id], value)
            except ValueError as exc:
                typer.echo(f"error: implied_practices.{rule.id}: {exc}", err=True)
                raise typer.Exit(2) from None
    engine = _open_engine(settings)
    run_id: int | None = None
    try:
        run_id = _open_run(engine, INFER_PRACTICES_STAGE)
        counts = infer_practices(engine, pack, run_id)
        _close_run(engine, run_id, FINISHED)
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, run_id, exc)
    except BaseException as exc:
        _close_run_aborting(engine, run_id, exc)
        raise
    finally:
        engine.dispose()
    typer.echo(
        " ".join(f"{k} {counts[k]}" for k in ("confirmed", "other", "stored", "unchanged", "kept"))
    )


def run_attribute_set(scope: Path, entity_id: int, attribute_id: str, text: str) -> None:
    """Record one manual attribute value (AT-02) via ``record_attribute_value`` and commit.

    An attribute id not in the pack's attributes.yaml, an unparsable value or one that fails
    validation exits 2 with one line and writes nothing.
    Manual values carry no run (``run_id`` None).
    """
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    attribute = next((a for a in pack.attributes.attributes if a.id == attribute_id), None)
    if attribute is None:
        typer.echo(f"error: unknown attribute {attribute_id!r}", err=True)
        raise typer.Exit(2)
    try:
        value = _parse_attribute_text(attribute, text)
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    engine = _open_engine(settings)
    try:
        with Session(engine) as session, session.begin():
            row_id = record_attribute_value(
                session, entity_id, attribute, value, basis=BASIS_ASSERTED
            )
    except ValueError as exc:  # validation runs before the session is touched; nothing written
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    finally:
        engine.dispose()
    typer.echo(f"attribute_value {row_id} entity {entity_id} attribute {attribute_id}")


REGISTER_ATTRIBUTE_BATCH = 500
_REGISTER_FIELDS = frozenset(f.name for f in dataclasses.fields(BusinessRecord))


def _register_attributes(pack: ScopePack) -> list[Attribute]:
    """Attributes with ``register_field``; an unknown field raises :class:`ScopePackError`."""
    found = [a for a in pack.attributes.attributes if a.register_field is not None]
    for attribute in found:
        if attribute.register_field not in _REGISTER_FIELDS:
            raise ScopePackError(
                "attributes.yaml",
                f"attribute {attribute.id!r}: register_field {attribute.register_field!r} is not "
                f"one of {', '.join(sorted(_REGISTER_FIELDS))}",
            )
    return found


def _open_business_register(
    pack: ScopePack, source_id: str, *, live: bool = True
) -> CsvBusinessRegister | YtjApiRegister | ChApiRegister | ScbApiRegister:
    """Open the ``business_csv`` file or a ``ytj_api``/``ch_api``/``scb_api`` register.

    ``live=False`` opens a ``ytj_api``, ``ch_api`` or ``scb_api`` register offline (no HTTP;
    dry run).
    Raise ``ScopePackError`` when refused.
    """
    source = next((s for s in pack.sources.sources if s.id == source_id), None)
    if source is None:
        raise ScopePackError("sources.yaml", f"no source {source_id!r}")
    if source.adapter not in ("business_csv", "ytj_api", "ch_api", "scb_api"):
        raise ScopePackError(
            "sources.yaml",
            f"source {source_id!r}: adapter must be business_csv, ytj_api, ch_api or scb_api",
        )
    if not (source.access or "").strip() or not (source.licence or "").strip():
        raise ScopePackError("sources.yaml", f"source {source_id!r}: access and licence required")
    if source.adapter == "ytj_api":
        return YtjApiRegister(name=source_id, offline=not live)
    if source.adapter == "ch_api":
        return ChApiRegister(name=source_id, offline=not live)
    if source.adapter == "scb_api":
        return ScbApiRegister(name=source_id, offline=not live)
    path, _complete = register_params(pack.path, source)
    return CsvBusinessRegister(path, name=source_id, fold=normalise_name)


def _ted_transport() -> PostTransport:
    """POST transport for the TED Search API (tests replace this factory)."""
    return make_post_transport(max_bytes=TED_MAX_BYTES, timeout_s=30.0)


def _ted_notice_transport() -> NoticeTransport:
    """GET transport for award notice files, own host only (tests replace this factory)."""

    def get(url: str) -> tuple[int, bytes]:
        return get_capped(
            url,
            user_agent="Mozilla/5.0 (compatible; research)",  # names no project or contact
            timeout_s=30.0,
            limit=NOTICE_MAX_BYTES + 1,
            accept_redirect=own_host,
        )

    return get


def run_tender_awards(
    cpv: list[str],
    keyword: list[str],
    country: str | None,
    since: date | None,
    limit: int,
    out: Path | None,
) -> None:
    """Query TED award notices and emit one JSON object per award (TENDER-TED)."""
    source = TedSearch(transport=_ted_transport(), max_bytes=TED_MAX_BYTES)
    try:
        awards = source.award_notices(
            classification_codes=cpv, keywords=keyword, country=country, since=since, limit=limit
        )
    except RegisterError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    lines = [
        json.dumps(dataclasses.asdict(award), default=str, ensure_ascii=False) for award in awards
    ]
    if out is None:
        for line in lines:
            typer.echo(line)
    else:
        out.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")
        typer.echo(f"wrote {len(lines)} awards to {out}", err=True)


def _tender_today() -> date:
    """Today's UTC date for the tender track-record window (tests replace this)."""
    return datetime.now(UTC).date()


def _require_ignored_path(path: Path, option: str) -> None:
    """Exit 1 unless ``path`` is git-ignored (so private rows never land in tracked files).

    ``git check-ignore`` reports a tracked file as not ignored, and fails outside a work tree.
    """
    target = path.expanduser().resolve()
    parent = target.parent
    try:
        done = subprocess.run(
            ["git", "-C", str(parent), "check-ignore", "-q", str(target)],
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        typer.echo(f"error: {option} cannot check git ignore: {exc}", err=True)
        raise typer.Exit(1) from exc
    if not parent.is_dir() or done.returncode != 0:
        typer.echo(
            f"error: {option} {path} is not in a git-ignored location (or is tracked)", err=True
        )
        raise typer.Exit(1)


TED_SPLIT_MAX_DEPTH = 6


def _echo_older_notices(ted: TedSearch, pack: ScopePack, today: date) -> None:
    """Say on stderr how many notices without winner fields the queries skip (TENDER-714)."""
    total = 0
    missing: list[str] = []
    for source in pack.sources.sources:
        query = source.tender_query
        if query is None:
            continue
        countries: list[str | None] = list(query.countries) or [None]
        for country in countries:
            count = ted.older_notice_count(
                classification_codes=query.cpv,
                buyer_country=country,
                since=window_start(today, query.years),
            )
            if count is None:
                missing.append(country or "-")
            total += count or 0
    line = f"older notices without winner fields, not read: {total}"
    typer.echo(line + (f", not counted: {' '.join(missing)}" if missing else ""), err=True)


def _judge_awards(
    matches: Sequence[AwardMatch],
    known: Mapping[tuple[int, str], AwardOutcome],
    entities: Mapping[int, MatchEntity],
) -> list[AwardMatch]:
    """Give every match its outcome: the stored one, else from the notice file (TENDER-714).

    A notice is fetched once, only when a match on it is unresolved, and one file is held at a
    time; requests are bounded by :data:`adapters.ted_notice.MAX_REQUESTS` per run.
    """
    files = NoticeFiles(_ted_notice_transport())
    by_notice: dict[str, list[AwardMatch]] = {}
    for m in matches:
        by_notice.setdefault(m.notice_id, []).append(m)
    judged: list[AwardMatch] = []
    unreadable = 0
    for notice_id, group in by_notice.items():
        stored = [known.get((m.entity_id, notice_id), "not_known") for m in group]
        notice = None
        if "not_known" in stored:
            notice = files.read(notice_id)
            unreadable += notice is None
        for m, outcome in zip(group, stored, strict=True):
            if outcome == "not_known":
                outcome = award_outcome(notice, entities[m.entity_id], m.matched_by)
            judged.append(dataclasses.replace(m, outcome=outcome))
    typer.echo(f"notice files requested {files.requests} unreadable {unreadable}", err=True)
    return judged


def _ted_split_fetch(
    ted: TedSearch,
    cpv: Sequence[str],
    country: str | None,
    start: date,
    today: date,
    limit: int,
) -> tuple[list[TenderAward], int, int]:
    """Fetch one country's awards, bisecting the date window while capped (TEDSPLIT-591).

    The first query is exactly the unsplit one (no upper date bound). When a query returns
    ``limit`` awards, its inclusive ``[lo, hi]`` publication-date window is split in two halves and
    each half is queried, recursively, until a slice returns fewer than ``limit``, spans one day,
    or reaches depth :data:`TED_SPLIT_MAX_DEPTH`. Returns the leaf awards (a notice id repeated
    across slices kept once), the number of leaf slices, and how many leaf slices still hit
    the limit.
    """
    leaves = capped = 0

    def visit(lo: date, hi: date, until: date | None, depth: int) -> list[TenderAward]:
        nonlocal leaves, capped
        got = ted.award_notices(
            classification_codes=cpv, country=country, since=lo, until=until, limit=limit
        )
        full = len(got) >= limit
        if not full or lo >= hi or depth >= TED_SPLIT_MAX_DEPTH:
            leaves += 1
            capped += full
            return got
        mid = lo + (hi - lo) // 2
        left = visit(lo, mid, mid, depth + 1)
        right = visit(mid + timedelta(days=1), hi, hi, depth + 1)
        seen = {a.notice_id for a in left}
        return left + [a for a in right if a.notice_id not in seen]

    awards = visit(start, max(start, today), None, 0)
    return awards, leaves, capped


def run_tender_match(
    scope: Path,
    apply: bool,
    limit: int,
    show_unmatched: bool = False,
    unmatched_log: Path | None = None,
) -> None:
    """Match TED award winners to scope entities and store a track record (TENDER-MATCH, r581).

    Every ``ted_api`` source of the pack runs its ``tender_query`` through :class:`TedSearch` (once
    per country, or once without a country filter), published since the window start (``years`` back
    from today) and at most ``limit`` awards per query. An award outside the window is counted
    ``outside_window``; notices from before November 2023 have no winner fields, so they are only
    counted on stderr. Each other award is matched by :func:`core.tender_match.match_award` against
    the scope's entities: a checkable (high/medium) identifier first (the award's TED
    ``winner-identifier`` values, TMID-587), then the name with its legal form, against the stored
    name and the legal names of those identifiers (TENDER-717); an ambiguous name
    (also one whose legal form only one side states, TENDER-716, or that only equals a legal name
    without a form) is counted, reported on stderr and not stored. That field also lists losing
    bidders, so :func:`_judge_awards` reads each unresolved matched notice's file (in a dry
    run too) and counts the matches ``won``, ``lost`` or
    ``not_known`` (TENDER-714). With ``--apply`` each matched award is stored once per ``(entity,
    notice)`` as a ``third_party`` row with the notice URL and fetch UTC under one run row, so a
    rerun stores nothing new; a stored row without an outcome is checked again and ``updated`` once
    it is won or lost, if its notice is still in the query result. A dry run writes nothing; the
    transport is the injected :func:`_ted_transport`. Unless the source list is empty, one count
    line is printed. Each query also prints ``country XX awards N`` (``-`` when unfiltered) to
    stderr; ``fetched_utc`` is taken per query fetch. A repeat ``(entity, notice)`` match is counted
    ``duplicate``, not again as ``matched_by_*``. ``show_unmatched`` prints each unmatched winner
    name and its normalized form to stderr, sorted and unique (TMDIAG-586). ``unmatched_log`` writes
    each unmatched award with a winner as CSV (country, notice_id, supplier, normalised, winner_ids
    joined by ``;``); the path must be git-ignored and untracked, checked before any fetch
    (TMID-587). Rows are bounded by ``limit`` times the queries. A country query that returns
    exactly ``limit`` awards is re-run over bisected publication-date windows by
    :func:`_ted_split_fetch` (TEDSPLIT-591); its line then adds ``slices N`` and, when a slice still
    hit the limit, ``capped N``. An uncapped query is requested exactly as before.
    """
    if unmatched_log is not None:
        _require_ignored_path(unmatched_log, "--unmatched-log")
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    sources = [s for s in pack.sources.sources if s.tender_query is not None]
    if not sources:
        typer.echo("no source declares tender_query")
        return
    today = _tender_today()
    ted = TedSearch(transport=_ted_transport(), max_bytes=TED_MAX_BYTES)
    fetched: list[tuple[str, int, datetime, TenderAward]] = []
    try:
        for source in sources:
            query = source.tender_query
            assert query is not None  # filtered above
            countries: list[str | None] = list(query.countries) or [None]
            for country in countries:
                awards, slices, capped = _ted_split_fetch(
                    ted, query.cpv, country, window_start(today, query.years), today, limit
                )
                fetched_utc = datetime.now(UTC)
                line = f"country {country or '-'} awards {len(awards)}"
                if slices > 1:
                    line += f" slices {slices}" + (f" capped {capped}" if capped else "")
                elif capped:
                    line += " capped 1"
                typer.echo(line, err=True)
                fetched += [(source.id, query.years, fetched_utc, a) for a in awards]
    except RegisterError as exc:
        typer.echo(f"error: {exc} (after {ted.requests} TED requests)", err=True)
        raise typer.Exit(1) from exc
    _echo_older_notices(ted, pack, today)
    typer.echo(f"ted requests {ted.requests}", err=True)
    counts = dict.fromkeys(
        (
            "awards", "outside_window", "matched_by_id", "matched_by_name", "ambiguous",
            "unmatched", "duplicate", "won", "lost", "not_known",
        ),
        0,
    )  # fmt: skip
    unmatched_names: set[str] = set()
    unmatched_rows: list[tuple[str, str, str, str, str]] = []
    stored = updated = 0
    engine = _open_engine(settings)
    run_id: int | None = None
    try:
        refs = list(iter_entities(engine, pack.scope.id))
        idents = identifiers_many(engine, [r.id for r in refs])
        entities = []
        for r in refs:
            rows = [i for i in idents.get(r.id, ()) if checkable(i.confidence)]
            values = tuple(i.value for i in rows if i.value)
            legal_names = tuple(i.legal_name for i in rows if i.legal_name)
            entities.append(MatchEntity(r.id, r.name, values, legal_names))
        matches: list[AwardMatch] = []
        seen: set[tuple[int, str]] = set()
        for source_id, years, fetched_utc, award in fetched:
            counts["awards"] += 1
            if not in_window(award.award_date, today, years):
                counts["outside_window"] += 1
                continue
            match = match_award(
                award.supplier, award.winner_ids, entities, winner_names=award.winner_names
            )
            if match.outcome == "ambiguous":
                counts["ambiguous"] += 1
                typer.echo(
                    f"ambiguous {award.notice_id}: entities "
                    + ",".join(str(e) for e in match.entity_ids),
                    err=True,
                )
                continue
            if match.outcome == "unmatched":
                counts["unmatched"] += 1
                name = (award.supplier or "").strip()
                if name:
                    unmatched_names.add(name)
                if name or award.winner_ids:
                    unmatched_rows.append(
                        (
                            award.country, award.notice_id, name, normalise_supplier(name),
                            ";".join(award.winner_ids),
                        )
                    )  # fmt: skip
                continue
            key = (match.entity_ids[0], award.notice_id)
            if key in seen:
                counts["duplicate"] += 1
                continue
            seen.add(key)
            counts[f"matched_by_{match.outcome}"] += 1
            matches.append(
                AwardMatch(
                    entity_id=key[0], notice_id=award.notice_id, notice_url=award.source_url,
                    supplier=award.supplier, buyer=award.buyer, award_date=award.award_date,
                    matched_by=match.outcome, source=source_id, fetched_utc=fetched_utc,
                )
            )  # fmt: skip
        with Session(engine) as session:
            known = known_notices(session, [m.entity_id for m in matches])
        # No transaction is open while notice files are fetched.
        matches = _judge_awards(matches, known, {e.id: e for e in entities})
        if apply:
            run_id = _open_run(engine, "tender-match")
        with Session(engine) as session, session.begin():
            for m in matches:
                counts[m.outcome] += 1
                before = known.get((m.entity_id, m.notice_id))
                if before == m.outcome:
                    continue
                if before is None:
                    stored += 1
                else:
                    updated += 1
                if run_id is not None:
                    record_award_match(session, m, run_id)
            if run_id is None:
                session.rollback()
        if run_id is not None:
            _close_run(engine, run_id, FINISHED)
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, run_id, exc)
    except BaseException as exc:
        if run_id is not None:
            _close_run_aborting(engine, run_id, exc)
        raise
    finally:
        engine.dispose()
    if show_unmatched:
        for name in sorted(unmatched_names):
            typer.echo(f"unmatched {name} -> {normalise_supplier(name)}", err=True)
    if unmatched_log is not None:
        with unmatched_log.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle, lineterminator="\n")
            writer.writerow(("country", "notice_id", "supplier", "normalised", "winner_ids"))
            writer.writerows(unmatched_rows)
    line = " ".join(f"{k} {v}" for k, v in counts.items())
    line += f" {'stored' if apply else 'would_store'} {stored}"
    line += f" {'updated' if apply else 'would_update'} {updated}"
    typer.echo(line if apply else f"dry run: {line}")


def run_attributes_from_register(
    scope: Path,
    source_id: str,
    apply: bool,
    *,
    status: str | None = None,
) -> None:
    """Fill register-declared attributes (SO-09) from a business register file; one count line.

    An entity with a checkable (high/medium) ``entity_identifier`` whose value is a register id
    in the same country is matched to that entry (counted ``by_identifier``). Otherwise each
    entity of the pack's scope is matched to register entries by folded name
    (:func:`core.claim_check.normalise_name`, as ``verify-claims``) in a country where it has an
    ``hq`` or ``site`` presence. Exactly one entry is a match; none (or no known country) is
    unmatched, several are ambiguous; neither is guessed. For each match and attribute with
    ``register_field``, a non-empty register value equal to the entity's current value is
    unchanged, otherwise it is stored via :func:`core.attribute_store.record_attribute_value`
    with ``source_tier`` ``registry`` and basis ``stated``, so a rerun stores nothing. Without
    ``--apply`` nothing is written (no run row). Entities are read in batches of
    :data:`REGISTER_ATTRIBUTE_BATCH`, one transaction per batch, under one run row; when
    ``status`` is given, only entities with that status are processed (validated before opening
    the register or database). A bad status, source, file or ``register_field`` exits 2 before
    the database is opened. A live ``ytj_api``,
    ``ch_api`` or ``scb_api`` register is not read in a dry run: identifier lookups are counted
    ``would_fetch`` instead; ``scb_api`` identifiers failing the offline organisationsnummer
    check make no request and are counted ``invalid_ids``. A fetch error for one entity prints
    ``skipped entity N: <reason>``, is counted ``fetch_errors``, writes nothing for that
    entity and the batch continues.
    """
    if status is not None:
        valid_statuses = {*SCREENED_STATUSES, STATUS_UNSCREENED}
        if status not in valid_statuses:
            valid = ", ".join(sorted(valid_statuses))
            typer.echo(f"error: invalid --status {status!r}; valid statuses: {valid}", err=True)
            raise typer.Exit(2)
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    try:
        attributes = _register_attributes(pack)
        if not attributes:
            typer.echo("no attribute declares register_field")
            return
        register = _open_business_register(pack, source_id, live=apply)
        fetched_utc = datetime.now(UTC)  # REGTIER-02: the register bytes were read just now
    except (RegisterError, ScopePackError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    counts = dict.fromkeys(("entities", "matched", "unmatched", "ambiguous"), 0)
    counts |= dict.fromkeys(("store", "unchanged", "empty", "by_identifier", "fetch_errors"), 0)
    # REGTIER-02: a live register (ytj_api, ch_api, scb_api) gives each record its own receipt.
    receipt = (source_id, fetched_utc, getattr(register, "sha256", ""))
    engine = _open_engine(settings)
    run_id: int | None = None
    try:
        if apply:
            run_id = _open_run(engine, "attributes-from-register")
        batch: list[EntityRef] = []
        for ref in iter_entities(
            engine, pack.scope.id, status=status, batch=REGISTER_ATTRIBUTE_BATCH
        ):
            batch.append(ref)
            if len(batch) == REGISTER_ATTRIBUTE_BATCH:
                _register_batch(engine, batch, register, attributes, run_id, counts, receipt)
                batch = []
        if batch:
            _register_batch(engine, batch, register, attributes, run_id, counts, receipt)
        if run_id is not None:
            _close_run(engine, run_id, FINISHED)
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, run_id, exc)
    except BaseException as exc:
        if run_id is not None:
            _close_run_aborting(engine, run_id, exc)
        raise
    finally:
        engine.dispose()
    entity_part = " ".join(
        f"{k} {counts[k]}" for k in ("entities", "matched", "unmatched", "ambiguous")
    )
    stored = f"{'stored' if apply else 'would_store'} {counts['store']}"
    line = (
        f"{entity_part} values {stored} unchanged {counts['unchanged']} empty {counts['empty']}"
        f" by_identifier {counts['by_identifier']}"
    )
    if counts["fetch_errors"]:
        line += f" fetch_errors {counts['fetch_errors']}"
    if isinstance(register, ScbApiRegister) and register.skipped:
        line += f" invalid_ids {len(register.skipped)}"
    if isinstance(register, YtjApiRegister | ChApiRegister | ScbApiRegister) and not apply:
        line += f" would_fetch {len(register.would_fetch)}"
    if isinstance(register, ChApiRegister) and apply:
        line += f" requests {register.requests}"
    if hasattr(register, "skipped_foreign"):
        line += f" skipped_foreign {register.skipped_foreign}"
    typer.echo(line if apply else f"dry run: {line}")
    if isinstance(register, ChApiRegister):  # operator ruling r643: OGL v3.0 attribution
        typer.echo(OGL_NOTICE)


def _same_register_value(stored: object, value: object) -> bool:
    """Equal values; a date also equals its stored ISO text."""
    if isinstance(value, date) and isinstance(stored, str):
        return stored == value.isoformat()
    return stored == value


def _live_register_country(
    register: CsvBusinessRegister | YtjApiRegister | ChApiRegister | ScbApiRegister,
) -> str | None:
    """The one country a live register serves; None for a (multi-country) CSV register."""
    if isinstance(register, ChApiRegister):
        return "GB"
    if isinstance(register, ScbApiRegister):
        return "SE"
    if isinstance(register, YtjApiRegister):
        return "FI"
    return None


def _register_by_identifier(
    register: CsvBusinessRegister | YtjApiRegister | ChApiRegister | ScbApiRegister,
    idents: Sequence[EntityIdentifierRow],
) -> BusinessRecord | None:
    """The one entry a checkable identifier names in its own country; None when not exactly one.

    A single-country live register (``ytj_api`` FI, ``ch_api`` GB, ``scb_api`` SE) is only asked
    about identifiers of its own country (UK01-LIVE-645): another country's id is never sent.
    """
    own = _live_register_country(register)
    found = {
        record.register_id: record
        for ident in idents
        if checkable(ident.confidence) and ident.value.strip()
        if own is None or ident.country == own
        for record in [register.lookup(ident.value.strip())]
        if record is not None and record.country == ident.country
    }
    return next(iter(found.values())) if len(found) == 1 else None


def _register_batch(
    engine: Engine,
    refs: list[EntityRef],
    register: CsvBusinessRegister | YtjApiRegister | ChApiRegister | ScbApiRegister,
    attributes: list[Attribute],
    run_id: int | None,
    counts: dict[str, int],
    receipt: tuple[str, datetime, str],
) -> None:
    """Match and (when ``run_id`` is set) store one batch of entities in one transaction."""
    ids = [ref.id for ref in refs]
    idents = identifiers_many(engine, ids)
    with Session(engine) as session, session.begin():
        places = presences_many(session, ids)
        current = current_attribute_values_many(session, ids)
        for ref in refs:
            counts["entities"] += 1
            try:
                by_id = _register_by_identifier(register, idents.get(ref.id, ()))
            except RegisterError as exc:  # REGTIER-02: one entity's fetch error skips it only
                counts["fetch_errors"] += 1
                typer.echo(f"skipped entity {ref.id}: {exc}", err=True)
                continue
            if by_id is not None:
                counts["by_identifier"] += 1
                hits = [by_id]
            else:
                countries = sorted(
                    {c for c, kind in places.get(ref.id, ()) if kind in ("hq", "site")}
                )
                hits = [r for c in countries for r in register.named(ref.name, c)]
            if not hits:
                counts["unmatched"] += 1
                continue
            if len(hits) > 1:
                counts["ambiguous"] += 1
                continue
            counts["matched"] += 1
            record_receipt = receipt
            if isinstance(register, YtjApiRegister | ChApiRegister):
                live = register.receipt_for(hits[0].register_id)
                if live is None:  # pragma: no cover - a live hit always has a receipt
                    raise RegisterError(f"register {register.name}: no receipt")
                record_receipt = (live.url, live.fetched_utc, live.sha256)
            for attribute in attributes:
                value = getattr(hits[0], attribute.register_field or "")
                value_receipt = record_receipt
                if isinstance(register, ScbApiRegister) and value is not None and value != "":
                    # SE01-PREP: sites come from the workplace response, the rest from the entity
                    scb = register.receipt_for(hits[0].register_id, attribute.register_field)
                    if scb is None:  # pragma: no cover - a live value always has a receipt
                        raise RegisterError(f"register {register.name}: no receipt")
                    value_receipt = (scb.url, scb.fetched_utc, scb.sha256)
                if value is None or value == "":
                    counts["empty"] += 1
                elif _same_register_value(current.get(ref.id, {}).get(attribute.id), value):
                    counts["unchanged"] += 1
                else:
                    counts["store"] += 1
                    if run_id is not None:
                        record_attribute_value(
                            session, ref.id, attribute, value, run_id=run_id,
                            basis=BASIS_STATED, source_tier="registry",
                            register_receipt=value_receipt,
                        )  # fmt: skip


def _entity_in_scope(session: Session, entity_id: int, scope_id: str) -> bool:
    entity = session.get(Entity, entity_id)
    return entity is not None and entity.scope_id == scope_id


def run_presence_set(
    scope: Path, entity_id: int, country: str, presence_type: str, evidence_id: int | None = None
) -> None:
    """Record one manual market presence (MP-01) and commit, optionally citing a chunk (MP-02).

    An invalid type or country, an entity not in the scope, or an ``evidence_id`` chunk that is
    missing or whose snapshot belongs to another (or no) entity exits 2 with one line and writes
    nothing.
    """
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    try:
        check_presence(country, presence_type)
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    engine = _open_engine(settings)
    try:
        with Session(engine) as session, session.begin():
            if not _entity_in_scope(session, entity_id, pack.scope.id):
                typer.echo(f"error: unknown entity {entity_id}", err=True)
                raise typer.Exit(2)
            if evidence_id is not None:
                owner = session.scalar(
                    select(SnapshotRow.entity_id)
                    .join(ChunkRow, ChunkRow.snapshot_id == SnapshotRow.id)
                    .where(ChunkRow.id == evidence_id)
                )
                if owner != entity_id:
                    typer.echo(
                        f"error: evidence chunk {evidence_id} is not a chunk of entity {entity_id}",
                        err=True,
                    )
                    raise typer.Exit(2)
            row_id = record_presence(
                session, entity_id, country, presence_type, evidence_id, basis=BASIS_ASSERTED
            )
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    finally:
        engine.dispose()
    typer.echo(f"market_presence {row_id} entity {entity_id} {country} {presence_type}")


IDENTIFIER_COLUMNS = (
    "entity_id",
    "domain",
    "business_id",
    "country",
    "legal_name",
    "confidence",
    "method",
    "source",
    "checked_utc",
)


def _parse_identifier_csv(path: Path) -> list[Identifier]:
    """Read and validate every row of an identifiers CSV; raise ``ValueError`` on the first bad one.

    Messages name the line number and field only, never a name or value from the file.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"cannot read {path}: {exc.strerror}") from None
    reader = csv.DictReader(io.StringIO(text))
    if tuple(reader.fieldnames or ()) != IDENTIFIER_COLUMNS:
        raise ValueError(f"header must be {','.join(IDENTIFIER_COLUMNS)}")
    out: list[Identifier] = []
    lines_by_key: dict[tuple[int, str, str], list[int]] = {}
    for line, rec in enumerate(reader, start=2):
        try:
            checked = datetime.fromisoformat(rec["checked_utc"].replace("Z", "+00:00"))
            if checked.tzinfo is not None:
                checked = checked.astimezone(UTC).replace(tzinfo=None)
            ident = Identifier(
                entity_id=int(rec["entity_id"]),
                country=rec["country"].strip(),
                scheme="business_id",
                value=rec["business_id"].strip(),
                confidence=normalise_confidence(rec["confidence"]),
                method=rec["method"].strip(),
                source=rec["source"].strip(),
                checked_utc=checked,
                legal_name=rec["legal_name"].strip() or None,
            )
            check_identifier(ident)
        except (ValueError, TypeError, AttributeError) as exc:
            reason = str(exc) if isinstance(exc, ValueError) and "must" in str(exc) else "bad value"
            raise ValueError(f"line {line}: {reason}") from None
        out.append(ident)
        key = (ident.entity_id, ident.scheme, ident.country)
        lines_by_key.setdefault(key, []).append(line)
    dups = [lines for lines in lines_by_key.values() if len(lines) > 1]
    if dups:
        # record_identifier upserts on (entity, scheme, country): a repeat would silently win.
        groups = "; ".join(",".join(map(str, lines)) for lines in dups)
        raise ValueError(f"duplicate identifier key on lines {groups}")
    return out


def run_identifiers_load(scope: Path, csv_path: Path) -> None:
    """Load register identifiers (SO-10) from a CSV in one transaction; print neutral counts.

    The whole file is validated first: a bad header, row, confidence or an entity id not in the
    scope exits 2 and writes nothing. Output is counts only (D-003), never names or values.
    """
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    try:
        idents = _parse_identifier_csv(csv_path)
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    loaded = updated = 0
    by_confidence = dict.fromkeys(CONFIDENCES, 0)
    engine = _open_engine(settings)
    try:
        with Session(engine) as session, session.begin():
            known = set(
                session.scalars(
                    select(Entity.id).where(
                        Entity.scope_id == pack.scope.id,
                        Entity.id.in_({i.entity_id for i in idents}),
                    )
                )
            )
            unknown = sorted({i.entity_id for i in idents} - known)
            if unknown:
                typer.echo(f"error: unknown entity ids {unknown}", err=True)
                raise typer.Exit(2)
            for ident in idents:
                _, created = record_identifier(session, ident)
                loaded += created
                updated += not created
                by_confidence[ident.confidence] += 1
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    finally:
        engine.dispose()
    counts = " ".join(f"{k} {v}" for k, v in by_confidence.items())
    typer.echo(f"entity_identifier loaded {loaded} updated {updated}; {counts}")


def run_presences(scope: Path, entity_id: int) -> None:
    """Print ``country type`` lines (sorted) then ``layers: a, b`` via ``layer_ids_for`` (MP-01).

    An entity not in the scope exits 2 with one line.
    """
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    engine = _open_engine(settings)
    try:
        with Session(engine) as session:
            if not _entity_in_scope(session, entity_id, pack.scope.id):
                typer.echo(f"error: unknown entity {entity_id}", err=True)
                raise typer.Exit(2)
            rows = presence_evidence_many(session, [entity_id]).get(entity_id, [])
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    finally:
        engine.dispose()
    for country, presence_type, evidence_id in rows:
        suffix = f" evidence {evidence_id}" if evidence_id is not None else ""
        typer.echo(f"{country} {presence_type}{suffix}")
    layers = layer_ids_for(pack.scope.layers, {country for country, _, _ in rows})
    typer.echo(f"layers: {', '.join(layers)}")


def _kept_answer_counts(r: RechunkResult) -> dict[str, int]:
    """Counts of one ``rechunk --keep-answers`` entity, as printed (REPARSE-722)."""
    return {
        "citations_in_place": r.citations_in_place,
        "citations_moved": r.citations_moved,
        "citations_kept": len(r.citations_kept),
        "retrieval_in_place": r.retrieval_in_place,
        "retrieval_moved": r.retrieval_moved,
        "retrieval_kept": r.retrieval_kept,
        "old_chunks_kept": r.kept_chunks,
        "chunks_unchanged": r.unchanged,
        "vectors_reused": r.vectors_reused,
        "to_embed": r.to_embed,
    }


def run_rechunk(
    scope: Path, entity_ids: list[int] | None, dry_run: bool, keep_answers: bool = False
) -> None:
    """Re-chunk stored snapshots of the scope's entities (or ``--entity`` ids) from raw blobs.

    Per entity: ``entity <id> refused: N referenced chunks (...)``, which names
    ``--keep-answers``, or ``entity <id> snapshot <sid> missing raw`` / ``... parse error`` lines
    then the counts line; finally ``total entities E
    snapshots S chunks_before B chunks_after A stripped K``. ``--dry-run`` prints ``dry-run: no
    writes`` first and writes nothing (``stripped`` is 0). Exit 1 if any entity was refused or any
    blob was missing. With ``MINERU_URL`` set, stored PDFs are parsed by that service (SO-01), also
    in a dry run; without it they are parse errors and keep their chunks.

    ``keep_answers`` (REPARSE-722) uses :func:`~core.rechunk.rechunk_keeping_answers`: no entity is
    refused, each citation left on an old chunk is listed, and each counts line and the total are
    followed by one with citations, retrieval rows, vectors and chunks to embed. Its dry run does
    the same work and rolls it back, so it prints exact counts.
    """
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    try:
        parser = _ParserByType(
            _make_document_parser() if os.environ.get("MINERU_URL", "").strip() else None
        )
    except ValueError as exc:  # names MINERU_URL or MINERU_TIMEOUT_S, never a value
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    engine = _open_engine(settings)
    blob_store = FilesystemBlobStore(raw_store_root(os.environ))

    def read_raw(digest: str) -> bytes | None:
        try:
            return blob_store.get(digest)
        except BlobNotFound:
            return None

    def chunk(body: bytes, content_type: str, url: str) -> Iterator[Chunk] | None:
        try:
            return parse_and_chunk(body, content_type=content_type, url=url, parser=parser)
        except ParseError:
            return None

    failed = False
    totals = [0, 0, 0, 0, 0]
    kept_totals: Counter[str] = Counter()
    rechunk_one = rechunk_keeping_answers if keep_answers else rechunk_entity
    if dry_run:
        typer.echo("dry-run: no writes")
    try:
        ids: Iterable[int]
        if entity_ids:
            ids = sorted(set(entity_ids))
            with Session(engine) as session:
                for entity_id in ids:
                    if not _entity_in_scope(session, entity_id, pack.scope.id):
                        typer.echo(f"error: unknown entity {entity_id}", err=True)
                        raise typer.Exit(2)
        else:
            ids = (entity.id for entity in iter_entities(engine, pack.scope.id))
        for entity_id in ids:
            r = rechunk_one(engine, entity_id, read_raw=read_raw, chunk=chunk, dry_run=dry_run)
            totals[0] += 1
            if r.refused:
                typer.echo(
                    f"entity {entity_id} refused: {r.refused} referenced chunks "
                    "(--keep-answers re-chunks it and keeps its citations)"
                )
                failed = True
                continue
            for sid in r.missing:
                typer.echo(f"entity {entity_id} snapshot {sid} missing raw")
                failed = True
            for sid in r.parse_errors:
                typer.echo(f"entity {entity_id} snapshot {sid} parse error")
            typer.echo(
                f"entity {entity_id} snapshots {r.snapshots} chunks_before {r.chunks_before} "
                f"chunks_after {r.chunks_after} stripped {r.stripped}"
            )
            if keep_answers:
                for kept in r.citations_kept:
                    typer.echo(f"entity {entity_id} citation kept on old chunk: {kept}")
                counts = _kept_answer_counts(r)
                kept_totals.update(counts)
                typer.echo(f"entity {entity_id} " + " ".join(f"{k} {v}" for k, v in counts.items()))
            for i, v in enumerate(
                (r.snapshots, r.chunks_before, r.chunks_after, r.stripped), start=1
            ):
                totals[i] += v
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    finally:
        engine.dispose()
    typer.echo(
        f"total entities {totals[0]} snapshots {totals[1]} chunks_before {totals[2]} "
        f"chunks_after {totals[3]} stripped {totals[4]}"
    )
    if keep_answers:
        typer.echo("total " + " ".join(f"{k} {v}" for k, v in kept_totals.items()))
    if failed:
        raise typer.Exit(1)


def run_entity_names(scope: Path, apply: bool) -> None:
    """Replace title-form entity names from structured page data (UK01-NAME-657).

    For each unmerged entity whose name is in title form (:func:`core.entity_name.is_title_form`),
    the raw bodies of its stored snapshots are read (no fetch) and
    :func:`core.entity_name.resolve_name` derives a schema.org or og:site_name name. Prints one
    ``entity <id> renamed <origin> snapshot <sid>`` or ``entity <id> flagged <reason>`` line each
    (ids only, no names), then ``dry run: `` (unless ``--apply``) ``entities E title_form T
    renamed R flagged F missing_raw M``. With ``--apply`` a run row is opened, the name is
    replaced and one ``entity_name_origin`` row is written per title-form entity (flags too).
    """
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    engine = _open_engine(settings)
    blob_store = FilesystemBlobStore(raw_store_root(os.environ))
    counts = dict.fromkeys(("entities", "title_form", "renamed", "flagged", "missing_raw"), 0)
    run_id: int | None = None
    try:
        if apply:
            run_id = _open_run(engine, "entity-names")
        for ref in iter_entities(engine, pack.scope.id):
            counts["entities"] += 1
            if not is_title_form(ref.name):
                continue
            counts["title_form"] += 1
            with Session(engine) as session:
                snaps = list(
                    session.execute(
                        select(SnapshotRow.id, SnapshotRow.sha256)
                        .where(SnapshotRow.entity_id == ref.id)
                        .order_by(SnapshotRow.fetched_at, SnapshotRow.id)
                    )
                )

            def pages(snaps: list[Any] = snaps) -> Iterator[tuple[int, bytes]]:
                for sid, digest in snaps:
                    try:
                        yield sid, blob_store.get(digest)
                    except BlobNotFound:
                        counts["missing_raw"] += 1

            result = resolve_name(pages())
            if result.name is None:
                counts["flagged"] += 1
                typer.echo(f"entity {ref.id} flagged {result.origin}")
            else:
                counts["renamed"] += 1
                typer.echo(f"entity {ref.id} renamed {result.origin} snapshot {result.snapshot_id}")
            if run_id is not None:
                with Session(engine) as session, session.begin():
                    record_name_origin(session, ref.id, ref.name, result, run_id)
                    if result.name is not None:
                        entity = session.get(Entity, ref.id)
                        if entity is not None:
                            entity.name = result.name
        if run_id is not None:
            _close_run(engine, run_id, FINISHED)
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, run_id, exc)
    except BaseException as exc:
        if run_id is not None:
            _close_run_aborting(engine, run_id, exc)
        raise
    finally:
        engine.dispose()
    line = " ".join(f"{k} {v}" for k, v in counts.items())
    typer.echo(line if apply else f"dry run: {line}")


def _parse_extra_terms(raw: list[str] | None) -> dict[str, list[str]]:
    """Parse repeatable ``--term CC:TERM`` (UK01-GB-650); a malformed value exits 2."""
    out: dict[str, list[str]] = {}
    for item in raw or ():
        country, sep, term = item.partition(":")
        valid = len(country) == 2 and country.isascii() and country.isalpha()
        if not sep or not valid or not country.isupper() or not term.strip():
            typer.echo(f"error: --term must be CC:TERM (alpha-2), got {item!r}", err=True)
            raise typer.Exit(2)
        out.setdefault(country, []).append(term.strip())
    return out


def run_presence_extract(
    scope: Path,
    presence_type: str,
    entity_ids: list[int] | None,
    dry_run: bool,
    extra_terms: list[str] | None = None,
) -> None:
    """Record presence found by the pack's ``presence_terms`` in stored chunks (MP-03).

    Prints ``entity E country CC chunk N`` per match then ``extracted K incidental_skipped N``
    (UK01-INCID-663: matches skipped as incidental context); ``--dry-run`` prints
    the same and writes nothing. An unknown type, or a pack without ``presence_terms``, exits 2
    with one line. Without ``--entity`` every entity of the scope is scanned. Without
    ``--dry-run`` each entity is one StageRunner unit (RT-01, see
    :func:`_run_presence_extract_units`); unchanged done units are skipped and a final
    ``skipped S`` line prints when S > 0.

    ``extra_terms`` (``--term CC:TERM``, UK01-GB-650) adds literal terms for this run to the
    pack's ``presence_terms``, for packs kept in a separate private repository; matches are
    recorded with the same stated basis and cited chunk, and the terms enter the unit input hash.
    """
    extra = _parse_extra_terms(extra_terms)
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    if presence_type not in PRESENCE_TYPES:
        typer.echo(
            f"error: presence type must be one of {', '.join(PRESENCE_TYPES)}, "
            f"got {presence_type!r}",
            err=True,
        )
        raise typer.Exit(2)
    terms: dict[str, list[str]] = {c: list(t) for c, t in (pack.scope.presence_terms or {}).items()}
    for country, words in extra.items():
        terms.setdefault(country, []).extend(words)
    if not terms:
        typer.echo("error: scope pack declares no presence_terms", err=True)
        raise typer.Exit(2)
    try:
        compiled = compile_terms(terms)
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    engine = _open_engine(settings)
    if not dry_run:
        try:
            ids: Iterable[int] | None = None
            if entity_ids:
                ids = sorted(set(entity_ids))
                with Session(engine) as session:
                    for entity_id in ids:
                        if not _entity_in_scope(session, entity_id, pack.scope.id):
                            typer.echo(f"error: unknown entity {entity_id}", err=True)
                            raise typer.Exit(2)
            extracted, skipped, incidental = _run_presence_extract_units(
                engine, pack, compiled, presence_type, ids, terms
            )
        except SQLAlchemyError as exc:
            _exit_database_unavailable(engine, None, exc)
        finally:
            engine.dispose()
        typer.echo(f"extracted {extracted} incidental_skipped {incidental}")
        if skipped:
            typer.echo(f"skipped {skipped}")
        return
    try:
        with Session(engine) as session, session.begin():
            if entity_ids:
                ids = sorted(set(entity_ids))
                for entity_id in ids:
                    if not _entity_in_scope(session, entity_id, pack.scope.id):
                        typer.echo(f"error: unknown entity {entity_id}", err=True)
                        raise typer.Exit(2)
            else:
                ids = scope_entity_ids(session, pack.scope.id)
            stats: dict[str, int] = {}
            matches = extract_presence(session, compiled, ids, stats=stats)
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    finally:
        engine.dispose()
    for m in matches:
        typer.echo(f"entity {m.entity_id} country {m.country} chunk {m.chunk_id}")
    typer.echo(f"extracted {len(matches)} incidental_skipped {stats['incidental_skipped']}")


def _run_presence_extract_units(
    engine: Engine,
    pack: ScopePack,
    compiled: CompiledTerms,
    presence_type: str,
    entity_ids: Iterable[int] | None,
    presence_terms: Mapping[str, Sequence[str]] | None = None,
) -> tuple[int, int, int]:
    """RT-01: one :class:`core.runs.StageRunner` unit per entity under one run row.

    Stage ``presence-extract``, unit key ``"<entity_id>:<presence_type>"``, input hash = sha256
    over the scope id, the type, the canonical JSON of the effective ``presence_terms`` and the
    entity's chunk count + max chunk id (one aggregate query per unit), and the incidental
    markers. Entity ids stream via :func:`iter_entities` when ``entity_ids`` is ``None``. A unit
    already ``done`` for the same hash is skipped; each executed unit extracts and records
    (idempotent) in its own transaction and prints its match lines. Returns ``(extracted, skipped,
    incidental_skipped)``.
    """
    terms = json.dumps(
        pack.scope.presence_terms if presence_terms is None else presence_terms, sort_keys=True
    )
    stream: Iterable[int] = (
        entity_ids
        if entity_ids is not None
        else (entity.id for entity in iter_entities(engine, pack.scope.id))
    )
    # UK01-PRIM-664: a changed incidental filter re-executes done units.
    markers = json.dumps(presence_extract_module.INCIDENTAL_MARKERS)
    extracted = 0
    stats: dict[str, int] = {"incidental_skipped": 0}

    def units() -> Iterator[tuple[str, str]]:
        for entity_id in stream:
            with engine.connect() as conn:
                n, top = conn.execute(
                    select(func.count(ChunkRow.id), func.max(ChunkRow.id))
                    .join(SnapshotRow, SnapshotRow.id == ChunkRow.snapshot_id)
                    .where(SnapshotRow.entity_id == entity_id, present_chunk())
                ).one()
            key = f"{pack.scope.id}\0{presence_type}\0{terms}\0{n}\0{top}\0{markers}"
            digest = hashlib.sha256(key.encode()).hexdigest()
            yield f"{entity_id}:{presence_type}", digest

    def handle(key: str) -> None:
        nonlocal extracted
        entity_id = int(key.split(":", 1)[0])
        with Session(engine) as session, session.begin():
            matches = extract_presence(session, compiled, [entity_id], stats=stats)
            for m in matches:
                record_presence(
                    session, m.entity_id, m.country, presence_type, m.chunk_id, basis=BASIS_STATED
                )
        for m in matches:
            typer.echo(f"entity {m.entity_id} country {m.country} chunk {m.chunk_id}")
        extracted += len(matches)

    summary = StageRunner(engine).run("presence-extract", units(), handle, catch=())
    return extracted, summary.skipped, stats["incidental_skipped"]


def run_attributes(scope: Path, entity_id: int) -> None:
    """Print ``<attr_id> <value json> <unit or ->`` per current value (AT-02), sorted by id.

    Read-only via ``current_attribute_values``; ``no attributes`` when empty (exit 0). The unit
    is the pack attribute's; an id no longer in the pack prints ``-``.
    """
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    units = {a.id: a.unit for a in pack.attributes.attributes}
    engine = _open_engine(settings)
    try:
        with Session(engine) as session:
            values = current_attribute_values(session, entity_id)
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    finally:
        engine.dispose()
    if not values:
        typer.echo("no attributes")
        return
    for attribute_id in sorted(values):
        typer.echo(
            f"{attribute_id} {json.dumps(values[attribute_id])} {units.get(attribute_id) or '-'}"
        )


ATTRIBUTES_EXPORT_BATCH = 500
ATTRIBUTES_EXPORT_FORMATS = ("jsonl", "csv")
_CSV_ATTRIBUTE_FIELDS = ("value", "unit", "evidence_count", "grounded_count")


def run_attributes_export(scope: Path, out: Path, format: str = "jsonl") -> None:
    """Write one attributes object per entity of ``scope`` with current values to ``out`` (AT-03).

    Entities stream in ascending id via :func:`iter_entities` and are batched
    (``ATTRIBUTES_EXPORT_BATCH`` ids) into one
    :func:`core.attribute_store.current_attribute_value_rows_many` query and one
    :func:`core.attribute_store.attribute_evidence_many` query per batch (AT-04, AT-10, AT-11).
    Entities without values are skipped and counted; the rest are written one line at a time,
    attribute ids sorted, with an ``evidence`` object (attribute id -> current value's evidence
    in id order, with the stored ``source_tier`` and ``page_kind``, null when unknown: SO-04)
    and a ``units`` object (attribute id -> current row's stored unit, JSON null
    when it has none) to ``<out>.tmp``, renamed to ``out`` on success so a failure leaves no
    ``PATH``. Setup errors or an unwritable output directory exit 2. Production caller: the
    ``attributes-export`` command; consumer is the later static-site row.

    ``format`` ``jsonl`` (default) writes the objects above; ``csv`` (XP-03) writes a header
    (always) of ``entity_id`` then ``<attr_id>.value/unit/evidence_count/grounded_count`` per
    pack attribute in pack order and one row per exported entity, cells via :func:`_csv_cell`
    (XP-02 formula escaping); attributes not in the pack are dropped from CSV, an attribute
    without a current value gives four empty cells. Any other format exits 2 before setup.
    """
    if format not in ATTRIBUTES_EXPORT_FORMATS:
        typer.echo(f"error: unknown format {format!r}", err=True)
        raise typer.Exit(2)
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    tmp = Path(f"{out}.tmp")
    count = skipped = 0
    try:
        try:
            handle = tmp.open("w", encoding="utf-8", newline="")
        except OSError as exc:
            typer.echo(f"error: cannot write {out}: {exc.strerror or exc}", err=True)
            raise typer.Exit(2) from None
        with handle:
            attr_ids = [attribute.id for attribute in pack.attributes.attributes]
            writer = csv.writer(handle, lineterminator="\n") if format == "csv" else None
            if writer is not None:
                writer.writerow(
                    ["entity_id"]
                    + [f"{aid}.{field}" for aid in attr_ids for field in _CSV_ATTRIBUTE_FIELDS]
                )
            engine = _open_engine(settings)
            try:
                batch: list[int] = []

                def flush() -> None:
                    nonlocal count, skipped
                    with Session(engine) as session:
                        many = current_attribute_value_rows_many(session, batch)
                        evidence = attribute_evidence_many(
                            session,
                            [row[0] for rows in many.values() for row in rows.values()],
                        )
                    for entity_id in batch:
                        values = many.get(entity_id)
                        if not values:
                            skipped += 1
                            continue
                        keys = sorted(values)
                        obj = {
                            "entity_id": entity_id,
                            "attributes": {key: values[key][1] for key in keys},
                            "evidence": {
                                key: [
                                    {
                                        "chunk_id": e.chunk_id,
                                        "quote": e.quote,
                                        "grounded": e.grounded,
                                        "source_tier": e.source_tier,
                                        "page_kind": e.page_kind,
                                    }
                                    for e in evidence.get(values[key][0], [])
                                ]
                                for key in keys
                            },
                            "units": {key: values[key][2] for key in keys},
                            "basis": {key: values[key][3] for key in keys},
                        }
                        if writer is None:
                            handle.write(json.dumps(obj, ensure_ascii=False) + "\n")
                        else:
                            writer.writerow(_attributes_csv_row(obj, attr_ids))
                        count += 1
                    batch.clear()

                for entity in iter_entities(engine, pack.scope.id):
                    batch.append(entity.id)
                    if len(batch) >= ATTRIBUTES_EXPORT_BATCH:
                        flush()
                if batch:
                    flush()
            except SQLAlchemyError as exc:
                _exit_database_unavailable(engine, None, exc)
            finally:
                engine.dispose()
        os.replace(tmp, out)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        typer.echo(f"error: cannot write {out}: {exc.strerror or exc}", err=True)
        raise typer.Exit(2) from None
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    typer.echo(f"exported {count} entities to {out} (skipped {skipped} without attributes)")


def _attributes_csv_row(obj: Mapping[str, Any], attr_ids: Sequence[str]) -> list[str]:
    """Flatten one attributes-export object into the XP-03 CSV row for ``attr_ids`` (pack order)."""
    row = [_csv_cell(obj["entity_id"])]
    for attr_id in attr_ids:
        if attr_id not in obj["attributes"]:
            row.extend([""] * len(_CSV_ATTRIBUTE_FIELDS))
            continue
        evidence = obj["evidence"][attr_id]
        row.extend(
            [
                _csv_cell(obj["attributes"][attr_id]),
                _csv_cell(obj["units"][attr_id]),
                _csv_cell(len(evidence)),
                _csv_cell(sum(1 for e in evidence if e["grounded"])),
            ]
        )
    return row


def _entity_facts(session: Session, entity_ids: Sequence[int]) -> dict[int, dict[str, Any]]:
    """CE-03: per entity, attribute id -> ``{value, unit, basis, evidence}`` of current values.

    Reads with the attributes-export readers (:func:`current_attribute_value_rows_many`,
    :func:`attribute_evidence_many`); entities without values are absent. Read-only.
    """
    many = current_attribute_value_rows_many(session, list(dict.fromkeys(entity_ids)))
    row_ids = [row[0] for rows in many.values() for row in rows.values()]
    evidence = attribute_evidence_many(session, row_ids)
    tiers = attribute_value_receipts_many(session, row_ids)  # REGTIER-569
    inferred = inference_many(session, "attribute_value", row_ids)  # SO-02 Op r546 (3)
    return {
        entity_id: {
            key: {
                "value": value,
                "unit": unit,
                "basis": basis,
                "evidence": [
                    {
                        "chunk_id": e.chunk_id,
                        "quote": e.quote,
                        "grounded": e.grounded,
                        "source_tier": e.source_tier,
                        "page_kind": e.page_kind,
                    }
                    for e in evidence.get(row_id, [])
                ],
                **tiers.get(row_id, {}),
                **_inference_origin(inferred.get(row_id)),
            }
            for key, (row_id, value, unit, basis) in sorted(values.items())
        }
        for entity_id, values in many.items()
    }


def _inference_origin(records: Sequence[Any] | None) -> dict[str, Any]:
    """``{"inference": {rule, version, ceiling, premises}}`` of a value's newest inference record;
    empty when it has none (SO-02 Op r546 step 3: an inferred fact shows its origin)."""
    if not records:
        return {}
    r = records[-1]
    return {
        "inference": {
            "rule": r.rule_or_model,
            "version": r.version,
            "ceiling": r.ceiling,
            "premises": [{"kind": p.kind, "source_ref": p.source_ref} for p in r.premises],
        }
    }


def _facts_csv_cells(facts: Mapping[str, Any] | None, attr_ids: Sequence[str]) -> list[str]:
    """CE-03 CSV cells: the XP-03 attribute cells (:func:`_attributes_csv_row`) of ``facts``."""
    facts = facts or {}
    obj = {
        "entity_id": "",
        "attributes": {k: f["value"] for k, f in facts.items()},
        "units": {k: f["unit"] for k, f in facts.items()},
        "evidence": {k: f["evidence"] for k, f in facts.items()},
    }
    return _attributes_csv_row(obj, attr_ids)[1:]


def _fmt_ratio(value: float | None) -> str:
    return "-" if value is None else f"{value:.4f}"


def _scores_object(
    entity_id: int, segments: tuple[str, ...], version: str, scores: Iterable[TopicScore]
) -> dict[str, object]:
    """The AG-03 per-entity JSON object; shared by ``scores --format json`` and scores-export."""
    return {
        "entity_id": entity_id,
        "segments": list(segments),
        "rubric_version": version,
        "topics": [
            {
                "topic_id": score.topic_id,
                "score": score.score,
                "coverage": score.coverage,
                "applicable": score.applicable,
                "scored": score.scored,
                "evidenced": score.evidenced,
            }
            for score in scores
        ],
    }


def run_scores(
    scope: Path, entity_id: int, segments: list[str] | None, format: str = "text"
) -> None:
    """Print per-topic score and coverage for one entity (AG-02) via ``score_topics``.

    ``format`` ``text`` (default) prints the AG-02 header plus one line per topic; ``json``
    (AG-03) prints one JSON object ``{"entity_id", "segments", "rubric_version", "topics"}``
    with the topics in rubric order and ``score``/``coverage`` as unrounded floats or ``null``.
    Any other value exits 2 before setup.

    Entity segments are ``segments`` when given (each must be a scope segment id), else the
    entity's latest screen result. Assessments are the current ones at the pack's version (the
    version ``landscape assess`` stores), consumed once. Setup errors exit 2; a ``ValueError``
    from ``score_topics`` exits 1.
    """
    if format not in {"text", "json"}:
        typer.echo(f"error: unknown format {format!r}", err=True)
        raise typer.Exit(2)
    settings = _load(scope)
    try:
        pack = load_scope_pack(scope)
    except ScopePackError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    if segments:
        known = {s.id for s in pack.scope.segments}
        for segment in segments:
            if segment not in known:
                typer.echo(f"error: unknown segment {segment!r}", err=True)
                raise typer.Exit(2)
    version = pack.scope.version
    engine = _open_engine(settings)
    try:
        entity_segments = tuple(segments) if segments else latest_screen_segments(engine, entity_id)
        if entity_segments is None:
            typer.echo(f"error: entity {entity_id} has no screen result; pass --segment", err=True)
            raise typer.Exit(2)
        assessments = iter_current_assessments(engine, entity_id=entity_id, rubric_version=version)
        try:
            scores = score_topics(
                pack.rubric,
                assessments,
                entity_segments,
                score_inferred=pack.rubric.score_inferred,
            )
        except ValueError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(1) from None
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    finally:
        engine.dispose()
    if format == "json":
        typer.echo(
            json.dumps(
                _scores_object(entity_id, entity_segments, version, scores), ensure_ascii=False
            )
        )
        return
    typer.echo(f"entity {entity_id} segments {','.join(entity_segments)} rubric {version}")
    for score in scores:
        typer.echo(
            f"topic {score.topic_id} score {_fmt_ratio(score.score)}"
            f" coverage {_fmt_ratio(score.coverage)} applicable {score.applicable}"
            f" scored {score.scored} evidenced {score.evidenced}"
        )


SCORES_EXPORT_BATCH = 500


SCORES_EXPORT_FORMATS = ("jsonl", "csv")
_CSV_TOPIC_FIELDS = ("score", "coverage", "applicable", "scored", "evidenced")


_CSV_FORMULA_LEADS = ("=", "+", "-", "@", "\t", "\r")


def _csv_cell(value: object) -> str:
    """One XP-01 CSV cell: ``None`` is empty, lists join with ``;``, else ``str`` (unrounded).

    XP-02: a text cell (not int/float/bool) starting with ``= + - @`` TAB or CR gets a leading
    ``'`` so a spreadsheet does not evaluate it as a formula; numbers and booleans are unchanged.
    """
    if value is None:
        return ""
    if isinstance(value, (bool, int, float)):
        return str(value)
    text = ";".join(str(item) for item in value) if isinstance(value, list) else str(value)
    return f"'{text}" if text.startswith(_CSV_FORMULA_LEADS) else text


def _scores_csv_row(obj: Mapping[str, Any], topic_ids: Sequence[str]) -> list[str]:
    """Flatten one scores-export object into the XP-01 CSV row for ``topic_ids`` (rubric order)."""
    row = [_csv_cell(obj[key]) for key in ("entity_id", "segments", "layers", "rubric_version")]
    by_topic = {topic["topic_id"]: topic for topic in obj["topics"]}
    for topic_id in topic_ids:
        topic = by_topic.get(topic_id, {})
        row.extend(_csv_cell(topic.get(field)) for field in _CSV_TOPIC_FIELDS)
    if "stale_criteria" in obj:  # SA-08: additive last column (scores-export only)
        row.append(_csv_cell(obj["stale_criteria"]))
    return row


def _stale_criteria(
    assessments: Iterable[CurrentAssessment], hashes: Mapping[str, str]
) -> list[str]:
    """SA-08: sorted criterion ids whose stored ``criterion_sha256`` differs from the pack's.

    Rows without a stored hash (written before SA-08) and criteria no longer in the pack are not
    listed: staleness is only claimed where it can be shown.
    """
    return sorted(
        {
            a.criterion_id
            for a in assessments
            if a.criterion_sha256 is not None
            and a.criterion_id in hashes
            and a.criterion_sha256 != hashes[a.criterion_id]
        }
    )


def run_evidence_audit(
    scope: Path, out: Path, sample: int, seed: int, frames_out: Path | None = None
) -> None:
    """Write the EQ-01 evidence-audit JSON report for a seeded sample of current assessments.

    Samples at most ``sample`` current assessments of the scope's entities at the scope's rubric
    version (:func:`core.evidence_audit.sample_current_ids`, seeded by ``seed``), loads only their
    evidence, and writes neutral counts to ``out`` (no chunk text). ``frames_out`` also writes one
    JSON line per evidence row with chunk text and URL. Setup or write errors exit 2; an empty DB
    writes a zero report and exits 0. Production caller: the ``evidence-audit`` command.
    """
    settings = _load(scope)
    try:
        pack = load_scope_pack(scope)
    except ScopePackError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    engine = _open_engine(settings)
    try:
        ids = sample_current_ids(
            engine, sample, seed, scope_id=pack.scope.id, rubric_version=pack.scope.version
        )
        audited = load_sample(engine, ids)
    finally:
        engine.dispose()
    report = build_report(audited, n=sample, seed=seed)
    try:
        out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        if frames_out is not None:
            with frames_out.open("w", encoding="utf-8") as handle:
                for frame in frames(audited):
                    handle.write(json.dumps(frame, ensure_ascii=False) + "\n")
    except OSError as exc:
        typer.echo(f"error: cannot write report: {exc.strerror or exc}", err=True)
        raise typer.Exit(2) from None
    typer.echo(f"audited {report['sampled']} assessments, {report['evidence_total']} evidence rows")


def run_scores_export(scope: Path, out: Path, format: str = "jsonl") -> None:
    """Write one AG-03 scores object per screened entity of ``scope`` to ``out`` (AG-04).

    ``format`` ``jsonl`` (default) writes one JSON object per line; ``csv`` (XP-01) writes one
    RFC 4180 row per entity under a header (always written) of ``entity_id, segments, layers,
    rubric_version`` then ``<topic_id>.<field>`` per rubric topic in rubric order, lists joined
    with ``;`` and ``None`` as an empty cell. Any other value exits 2 before setup.
    SA-08: each object carries ``stale_criteria`` (and CSV a last ``stale_criteria`` column): the
    criterion ids whose stored ``criterion_sha256`` differs from the pack criterion's
    :meth:`~core.scope_pack.Criterion.canonical_sha256`; rows without a stored hash are not listed.

    Entities stream in ascending id via :func:`iter_entities` and are batched
    (``SCORES_EXPORT_BATCH`` ids) into one
    :func:`core.screen_store.latest_screen_segments_many` query and one
    :func:`core.assessment_store.iter_current_assessments` query per batch (AG-05), plus one
    :func:`core.presence_store.presences_many` query per batch whose countries give each line's
    ``layers`` (FE-04; scope layer order, ``[]`` without presence) and, in JSON Lines only,
    ``countries`` (FE-11; sorted distinct codes, read by ``landscape market``) and
    ``entity_status`` (XP-307; the stored entity status, read by ``landscape mosaic``). Entities
    without a screen result are skipped and counted; the rest are scored and written one line at
    a time to ``<out>.tmp``, renamed to ``out`` on success so a failure leaves no ``PATH``. Setup
    errors or an unwritable output directory exit 2; a ``ValueError`` from ``score_topics`` exits
    1. Production caller: the ``scores-export`` command; consumer is the later frontend row
    (JSON Lines) or an operator spreadsheet (CSV, XP-01).
    """
    if format not in SCORES_EXPORT_FORMATS:
        typer.echo(f"error: unknown format {format!r}", err=True)
        raise typer.Exit(2)
    settings = _load(scope)
    try:
        pack = load_scope_pack(scope)
    except ScopePackError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    version = pack.scope.version
    tmp = Path(f"{out}.tmp")
    count = skipped = 0
    try:
        try:
            handle = tmp.open("w", encoding="utf-8", newline="")
        except OSError as exc:
            typer.echo(f"error: cannot write {out}: {exc.strerror or exc}", err=True)
            raise typer.Exit(2) from None
        with handle:
            topic_ids = [topic.id for topic in pack.rubric.topics]
            criterion_hashes = {
                c.id: c.canonical_sha256() for t in pack.rubric.topics for c in t.criteria
            }
            writer = csv.writer(handle, lineterminator="\n") if format == "csv" else None
            if writer is not None:
                writer.writerow(
                    ["entity_id", "segments", "layers", "rubric_version"]
                    + [f"{tid}.{field}" for tid in topic_ids for field in _CSV_TOPIC_FIELDS]
                    + ["stale_criteria"]
                )
            engine = _open_engine(settings)
            try:
                batch: list[int] = []
                statuses: dict[int, str] = {}

                def flush() -> None:
                    nonlocal count, skipped
                    segments_by_entity = latest_screen_segments_many(engine, batch)
                    presences = presences_many(engine, batch)
                    grouped: dict[int, list[CurrentAssessment]] = {}
                    for assessment in iter_current_assessments(
                        engine, entity_ids=batch, rubric_version=version
                    ):
                        grouped.setdefault(assessment.entity_id, []).append(assessment)
                    for entity_id in batch:
                        segments = segments_by_entity.get(entity_id)
                        if segments is None:
                            skipped += 1
                            continue
                        try:
                            scores = score_topics(
                                pack.rubric,
                                grouped.get(entity_id, ()),
                                segments,
                                score_inferred=pack.rubric.score_inferred,
                            )
                        except ValueError as exc:
                            typer.echo(f"error: entity {entity_id}: {exc}", err=True)
                            raise typer.Exit(1) from None
                        obj = _scores_object(entity_id, segments, version, scores)
                        countries = sorted({c for c, _ in presences.get(entity_id, ())})
                        obj["layers"] = layer_ids_for(pack.scope.layers, countries)
                        obj["countries"] = countries
                        obj["entity_status"] = statuses[entity_id]
                        obj["stale_criteria"] = _stale_criteria(
                            grouped.get(entity_id, ()), criterion_hashes
                        )
                        if writer is None:
                            handle.write(json.dumps(obj, ensure_ascii=False) + "\n")
                        else:
                            writer.writerow(_scores_csv_row(obj, topic_ids))
                        count += 1
                    batch.clear()
                    statuses.clear()

                for entity in iter_entities(engine, pack.scope.id):
                    batch.append(entity.id)
                    statuses[entity.id] = entity.status
                    if len(batch) >= SCORES_EXPORT_BATCH:
                        flush()
                if batch:
                    flush()
            except SQLAlchemyError as exc:
                _exit_database_unavailable(engine, None, exc)
            finally:
                engine.dispose()
        os.replace(tmp, out)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        typer.echo(f"error: cannot write {out}: {exc.strerror or exc}", err=True)
        raise typer.Exit(2) from None
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    typer.echo(f"exported {count} entities to {out} (skipped {skipped} without screen result)")


OFFERINGS_EXPORT_BATCH = 500


def _json_list(text: str) -> list[Any]:
    """Decode a stored JSON list; anything else (as in ``core.assess_staged``) reads as empty."""
    try:
        value = json.loads(text)
    except ValueError:
        return []
    return value if isinstance(value, list) else []


def _offerings_objects(
    engine: Engine, entity_ids: Sequence[int]
) -> Iterator[tuple[bool, dict[str, object]]]:
    """Yield ``(has a brief, FE-09 export object)`` per entity id, in the order given."""
    briefs: dict[int, CurrentBrief] = {
        b.entity_id: b for b in current_briefs(engine, entity_ids, batch=len(entity_ids))
    }
    quotes = {
        o.id: [q for q in _json_list(o.markers_json) if isinstance(q, dict)]
        for b in briefs.values()
        for o in b.offerings
    }
    pages = chunk_pages(
        engine,
        (q["chunk_id"] for qs in quotes.values() for q in qs if isinstance(q.get("chunk_id"), int)),
    )

    def evidence(q: Mapping[str, Any]) -> dict[str, object]:
        url, fetched_at = pages.get(q.get("chunk_id"), (None, None))  # type: ignore[arg-type]
        return {
            "chunk_id": q.get("chunk_id"),
            "quote": q.get("quote"),
            "method": q.get("method"),
            "source_tier": q.get("source_tier"),
            "url": url,
            "fetched_at": fetched_at.isoformat() if fetched_at else None,
        }

    for entity_id in entity_ids:
        brief = briefs.get(entity_id)
        yield (
            brief is not None,
            {
                "entity_id": entity_id,
                "brief_id": brief.id if brief else None,
                "created_at": brief.created_at.isoformat() if brief else None,
                "model": brief.model if brief else None,
                "prompt_version": brief.prompt_version if brief else None,
                "offerings": [
                    {
                        "offering_id": o.offering_id,
                        "label": o.label,
                        "relation": o.relation,
                        "confidence": o.confidence,
                        "verified": bool(_json_list(o.verifier_json)),
                        "evidence": [evidence(q) for q in quotes[o.id]],
                    }
                    for o in (brief.offerings if brief else ())
                ],
            },
        )


def run_offerings_export(scope: Path, out: Path) -> None:
    """Write the current offering inventory of each entity of ``scope`` to ``out`` (FE-09).

    Entities stream in ascending id in batches of ``OFFERINGS_EXPORT_BATCH``, each with one brief
    query and one chunk/snapshot lookup. An entity without a brief is written with ``brief_id``
    null and no offerings. ``verified`` is true when the inventory verifier stored verdicts.
    Errors, exit codes and the tmp-then-rename write are those of :func:`run_attributes_export`.
    Production caller: the ``offerings-export`` command; consumers: ``landscape matrix`` and
    ``landscape market``.
    """
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    tmp = Path(f"{out}.tmp")
    with_brief = without = 0
    try:
        with tmp.open("w", encoding="utf-8", newline="") as handle:
            engine = _open_engine(settings)
            try:
                entity_ids = (entity.id for entity in iter_entities(engine, pack.scope.id))
                while batch := list(islice(entity_ids, OFFERINGS_EXPORT_BATCH)):
                    for has_brief, obj in _offerings_objects(engine, batch):
                        handle.write(json.dumps(obj, ensure_ascii=False) + "\n")
                        with_brief += has_brief
                        without += not has_brief
            except SQLAlchemyError as exc:
                _exit_database_unavailable(engine, None, exc)
            finally:
                engine.dispose()
        os.replace(tmp, out)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        typer.echo(f"error: cannot write {out}: {exc.strerror or exc}", err=True)
        raise typer.Exit(2) from None
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    typer.echo(
        f"exported {with_brief + without} entities to {out} "
        f"({with_brief} with a brief, {without} without)"
    )


def _iter_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    """Yield one JSON object per non-blank line of ``path`` (streaming)."""
    with path.open(encoding="utf-8") as handle:
        for number, line in enumerate(handle, 1):
            if line.strip():
                obj = json.loads(line)
                if not isinstance(obj, dict):
                    raise ValueError(f"{path}:{number}: not a JSON object")
                yield obj


def _write_atomic(path: Path, text: str) -> None:
    """Write ``text`` to ``<path>.tmp`` then rename; exit 2 on OSError."""
    tmp = Path(f"{path}.tmp")
    try:
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        typer.echo(f"error: cannot write {path}: {exc.strerror or exc}", err=True)
        raise typer.Exit(2) from None


def _load_page_pack(scope: Path, gate_report: Path | None, hide_experimental: bool) -> ScopePack:
    """Check the gate flags and load the pack for ``mosaic``/``compare``; exit 2 on error."""
    if hide_experimental and gate_report is None:
        typer.echo("error: --hide-experimental requires --gate-report", err=True)
        raise typer.Exit(2)
    if not scope.is_dir():
        typer.echo(f"error: scope directory not found: {scope}", err=True)
        raise typer.Exit(2)
    return _load_pack_or_exit(scope)


def _load_page_inputs(
    scores: Path, export: Path, gate_report: Path | None, hide_experimental: bool
) -> tuple[Mapping[str, str] | None, frozenset[str]]:
    """Check input files; return (release labels, hidden criterion ids); exit 2 on error."""
    for path in (scores, export):
        if not path.is_file():
            typer.echo(f"error: input file not found: {path}", err=True)
            raise typer.Exit(2)
    release: Mapping[str, str] | None = None
    hidden: frozenset[str] = frozenset()
    if gate_report is not None:
        try:
            release = load_gate_report(gate_report)
        except GateReportError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        if hide_experimental:
            hidden = frozenset(c for c, label in release.items() if label == "experimental")
    return release, hidden


_MOSAIC_PAGE = "mosaic"


def _git_ignored(path: Path) -> bool:
    """True if ``git check-ignore`` reports ``path`` ignored by the current repository, or else by
    the repository enclosing ``path`` (a nested private scope checkout counts via the outer one)."""
    probe = path.resolve()
    near = probe
    while not near.is_dir():
        near = near.parent
    for cwd in dict.fromkeys([Path.cwd(), near]):
        try:
            done = subprocess.run(
                ["git", "-C", str(cwd), "check-ignore", "-q", "--no-index", str(probe)],
                capture_output=True,
                check=False,
            )
        except OSError:
            continue
        if done.returncode == 0:
            return True
    return False


def _private_entity_names(db: Path, outputs: list[Path]) -> dict[str, tuple[str, str]]:
    """Entity id -> (name, domain) from sqlite ``db``; exit 2 unless every output is ignored."""
    for path in outputs:
        if not _git_ignored(path):
            typer.echo(
                f"error: entity names need a gitignored output; {path} is not (or --neutral-ids)",
                err=True,
            )
            raise typer.Exit(2)
    raw = str(db).removeprefix("sqlite:///")
    if not Path(raw).is_file():
        typer.echo(f"error: entity names db not found: {raw}", err=True)
        raise typer.Exit(2)
    try:
        con = sqlite3.connect(f"file:{raw}?mode=ro", uri=True)
        try:
            rows = con.execute("SELECT id, name, primary_domain FROM entity").fetchall()
        finally:
            con.close()
    except sqlite3.Error as exc:
        typer.echo(f"error: cannot read entity names: {exc}", err=True)
        raise typer.Exit(2) from None
    return {str(i): (str(n or i), str(d or "")) for i, n, d in rows}


def _is_own_page_file(path: Path) -> bool:
    """True when the page at ``path`` was written by mosaic (CAPMAP-582 generator marker)."""
    try:
        return is_own_page(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return False


def run_mosaic(
    scope: Path,
    scores: Path,
    export: Path,
    out: Path,
    entity_dir: Path | None = None,
    segments: list[str] | None = None,
    layers: list[str] | None = None,
    gate_report: Path | None = None,
    hide_experimental: bool = False,
    flag_action: str | None = None,
    *,
    statuses: list[str] | None = None,
    review_root: Path | None = None,
    entity_names_db: Path | None = None,
    neutral_ids: bool = False,
    knowable_only: bool = False,
    refresh_own: bool = False,
    unit_rows: Path | None = None,
    accepted_documents: Path | None = None,
) -> None:
    """Write the FE-01 mosaic page for ``scores`` and ``export`` JSON Lines to ``out``.

    Offline: no settings or database. Each page goes to ``<file>.tmp`` and is renamed on
    success. With ``entity_dir`` (FE-02) one page per scored entity is also written to
    ``entity_dir/<slug>.html`` and mosaic row headers link to it. A missing scope/input file,
    bad scope pack or unwritable output exits 2; a malformed JSON line exits 1. With ``segments``
    (FE-03) only scores lines whose ``segments`` include one of the ids are rendered (and get
    entity pages) and the page heading names the filter by label; an unknown id exits 2.
    ``layers`` (FE-04) filters the same way on each line's ``layers`` list (a line without one is
    dropped); with both, a line must match both. A layer is named by its label (FE-05), else its id.
    ``gate_report`` (FE-06) labels criterion headers release/experimental/ungated; with
    ``hide_experimental`` experimental criteria are omitted from mosaic and entity pages (topic
    scores stay as exported). ``hide_experimental`` without a report, or a bad report, exits 2.
    Every page says why a cell has no status and counts each class it shows (XP-307).
    Fed a gated export, withheld cells show as unverified with reason and origin; ``flag_action``
    adds a per-cell report-an-issue form posting there (RD-00 / D-017 (3)).
    ``statuses`` keeps only scores lines whose ``entity_status`` is listed (an unknown status
    exits 2). ``review_root`` (RD-00 MVP) replaces ``out``/``entity_dir``: pages go to
    ``review_root/pages/{mosaic,<slug>}.html`` with links in :mod:`app.review_server` form
    (``/p/<id>`` relative) and every page is registered in ``review_root/pages.json`` (other
    entries kept).
    ``entity_names_db`` (private review) is a sqlite entity store read for display names and
    domains; it is refused (exit 2) unless every output path is gitignored (``git check-ignore``).
    ``neutral_ids`` keeps ids anyway. Page ids, ``data-entity`` and flag values stay numeric.
    ``knowable_only`` ('Op r545') drops columns no in-scope entity has evidence for
    (:func:`app.mosaic.knowable_only`); excluded ids go to stderr and ``<out>.knowable.json``.
    With ``review_root`` an existing entity page is kept byte-identical (CAPMAP-582) unless
    ``refresh_own`` and it carries mosaic's generator marker; then it is rewritten. The summary
    line reports kept / refreshed / wrote counts.
    ``unit_rows`` (UNIT-699) is the private declaration of ``capability-map --unit-rows``: the
    declared rows show only evidence from the unit's own pages, read from ``entity_names_db``
    (:func:`core.unit_rows.filter_assessments`), and no topic score that rested on other evidence.
    A bad declaration or store exits 2 before anything is written. The mosaic and the pages of the
    declared rows carry the digest of the declaration (UNIT-701).
    With ``entity_names_db`` the document rule of ``capability-map`` holds for the evidence
    (PDF-705, :func:`_apply_page_rules`; ``accepted_documents`` as there), and an entity without
    facts in the export shows its stored ones (EXPORT-706, :func:`_facts_outside_export`).
    """
    _need_store_for_documents(accepted_documents, entity_names_db)
    known_statuses = {*SCREENED_STATUSES, STATUS_UNSCREENED, STATUS_MERGED}
    for st in statuses or []:
        if st not in known_statuses:
            typer.echo(f"error: unknown entity status: {st}", err=True)
            raise typer.Exit(2)
    if review_root is not None:
        out = review_root / "pages" / f"{_MOSAIC_PAGE}.html"
        entity_dir = review_root / "pages"
    names: dict[str, tuple[str, str]] | None = None
    if entity_names_db is not None and not neutral_ids:
        outputs = [review_root] if review_root is not None else [out, entity_dir]
        names = _private_entity_names(entity_names_db, [p for p in outputs if p is not None])
    pack = _load_page_pack(scope, gate_report, hide_experimental)
    heading: str | None = None
    parts: list[str] = []
    if segments:
        labels = {s.id: s.label for s in pack.scope.segments}
        for segment in segments:
            if segment not in labels:
                typer.echo(f"error: unknown segment id: {segment}", err=True)
                raise typer.Exit(2)
        parts.append("segment: " + ", ".join(labels[s] for s in dict.fromkeys(segments)))
    if layers:
        layer_names = {la.id: la.label or la.id for la in pack.scope.layers}
        for layer in layers:
            if layer not in layer_names:
                typer.echo(f"error: unknown layer id: {layer}", err=True)
                raise typer.Exit(2)
        parts.append("layer: " + ", ".join(layer_names[la] for la in dict.fromkeys(layers)))
    if parts:
        heading = "; ".join(parts)
    release, hidden = _load_page_inputs(scores, export, gate_report, hide_experimental)

    def score_lines() -> Iterator[Mapping[str, Any]]:
        lines: Iterator[Mapping[str, Any]] = _iter_jsonl(scores)
        if segments:
            lines = filter_by_segments(lines, segments)
        if layers:
            lines = filter_by_layers(lines, layers)
        if statuses:
            keep = set(statuses)
            lines = (line for line in lines if line.get("entity_status") in keep)
        return lines

    rules = unit_rows is not None or entity_names_db is not None
    listed = entity_dir is not None or knowable_only or rules
    declared: set[str] = set()
    held: set[str] = set()
    unit_digest: str | None = None
    try:
        if not listed:
            page = render_mosaic(
                pack,
                score_lines(),
                _iter_jsonl(export),
                heading=heading,
                release=release,
                hidden=hidden,
                flag_action=flag_action,
                names=names,
            )
        else:
            score_rows = list(score_lines())
            export_rows: list[Mapping[str, Any]] = list(_iter_jsonl(export))
            if rules:
                known = {str(r.get("entity_id")) for r in export_rows}
                known |= {str(r.get("entity_id")) for r in _iter_jsonl(scores)}
    except ValueError as exc:  # includes json.JSONDecodeError
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    if rules:
        ids = {int(e) for e in known if e.isdecimal()}
        exported = export_rows
        score_rows, export_rows, declared, unit_digest, held = _apply_page_rules(
            unit_rows, accepted_documents, entity_names_db, pack, score_rows, export_rows, ids
        )
        if entity_names_db is not None:
            on_page = sorted({unit_rows_mod.row_entity(r) for r in score_rows} - {-1})
            facts = _facts_outside_export(
                entity_names_db, on_page, exported, {int(e) for e in declared}
            )
            # first, because `export` writes empty facts on the rows of such an entity
            export_rows = [*facts, *export_rows]
    report: dict[str, Any] | None = None
    if knowable_only:
        pack, hidden, split = apply_knowable_only(pack, score_rows, export_rows, hidden)
        report = split.report()
        typer.echo("knowable-only excluded criteria: " + json.dumps(report), err=True)
    if listed and entity_dir is None:
        page = render_mosaic(
            pack,
            score_rows,
            export_rows,
            heading=heading,
            release=release,
            hidden=hidden,
            flag_action=flag_action,
            names=names,
            unit_digest=unit_digest,
        )
    if entity_dir is not None:
        rel_dir = Path(os.path.relpath(entity_dir.resolve(), out.resolve().parent)).as_posix()
        back = Path(os.path.relpath(out.resolve(), entity_dir.resolve())).as_posix()
        if review_root is not None:  # served as /p/<id>: sibling ids, no suffix
            back = _MOSAIC_PAGE
        try:
            entity_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            typer.echo(f"error: cannot create {entity_dir}: {exc.strerror or exc}", err=True)
            raise typer.Exit(2) from None
        registered: dict[str, str] = {}
        fallback: set[str] = set()  # CAPMAP-616: unnamed ids keep a served title
        with_map = (
            review_root is not None
            and (entity_dir / f"{capability_map_mod.MAP_PAGE_ID}.html").is_file()
        )
        by_entity: dict[str, dict[str, Mapping[str, Any]]] = {}
        for row in export_rows:
            by_entity.setdefault(str(row.get("entity_id")), {})[str(row.get("criterion_id"))] = row
        kept_pages: set[str] = set()  # CAPMAP-582: never overwrite an existing entity page
        refreshed = 0  # ...unless --refresh-own and mosaic wrote it (generator marker)
        for line in score_rows:
            entity = str(line.get("entity_id"))
            target = entity_dir / f"{entity_slug(entity)}.html"
            label = names[entity][0] if names and entity in names else f"entity {entity}"
            registered[entity_slug(entity)] = label
            if not (names and entity in names):
                fallback.add(entity_slug(entity))
            if review_root is not None and target.exists():
                if refresh_own and _is_own_page_file(target):
                    refreshed += 1
                else:
                    kept_pages.add(entity_slug(entity))
                    if entity in declared:
                        typer.echo(
                            f"warning: unit row {entity}: existing page kept; it may still show"
                            " evidence about the group (see --refresh-own)",
                            err=True,
                        )
                    if entity in held:
                        typer.echo(
                            f"warning: entity {entity}: existing page kept; it may still show"
                            " evidence from a held-back document (see --refresh-own)",
                            err=True,
                        )
                    continue
            text = render_entity_page(
                pack, line, by_entity.get(entity, {}), back, hidden, flag_action, names,
                unit_digest if entity in declared else None,
            )  # fmt: skip
            if with_map:  # CAPMAP-PAGE-594: keep the map link across re-renders
                text = capability_map_mod.insert_map_link(text)
            _write_atomic(target, text)
        page = render_mosaic(
            pack,
            score_rows,
            export_rows,
            lambda e: f"{entity_slug(e)}" if review_root else f"{rel_dir}/{entity_slug(e)}.html",
            heading=heading,
            release=release,
            hidden=hidden,
            flag_action=flag_action,
            names=names,
            unit_digest=unit_digest,
        )
        if with_map:
            page = capability_map_mod.insert_map_link(page)
        if review_root is not None:
            typer.echo(
                f"kept {len(kept_pages)} existing entity pages, refreshed {refreshed}, "
                f"wrote {len(registered) - len(kept_pages) - refreshed}"
            )
    _write_atomic(out, page)
    typer.echo(f"wrote mosaic to {out}")
    if report is not None:
        sidecar = json.dumps(report, indent=2) + "\n"
        _write_atomic(out.with_name(out.name + ".knowable.json"), sidecar)
    if review_root is not None:
        index = review_root / "pages.json"
        try:
            existing = json.loads(index.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            existing = {}
        if not isinstance(existing, dict):
            existing = {}
        kept = {  # CAPMAP-582: a kept page keeps its served title too
            k
            for k in kept_pages | fallback
            if isinstance(existing.get(k), str) and str(existing.get(k)).strip()
        }
        existing.update(
            {_MOSAIC_PAGE: "mosaic", **{k: v for k, v in registered.items() if k not in kept}}
        )
        ordered = dict(sorted(existing.items()))
        if capability_map_mod.MAP_PAGE_ID in ordered:  # CAPMAP-PAGE-594: map stays first
            ordered = capability_map_mod.register_map(ordered)
        _write_atomic(index, json.dumps(ordered, indent=2) + "\n")
        typer.echo(f"registered {1 + len(registered)} pages in {index}")


def run_compare(
    scope: Path,
    scores: Path,
    export: Path,
    entities: list[str],
    out: Path,
    gate_report: Path | None = None,
    hide_experimental: bool = False,
    only_differences: bool = False,
    unit_rows: Path | None = None,
    entity_names_db: Path | None = None,
    accepted_documents: Path | None = None,
) -> None:
    """Write the FE-08 page comparing 2 to 4 ``entities`` to ``out``.

    Offline: no settings or database. Inputs, gate flags and the atomic write are those of
    :func:`run_mosaic`. A bad entity selection, an id absent from ``scores``, a missing input or a
    bad pack exits 2; a malformed JSON line exits 1.
    ``unit_rows`` (UNIT-701) applies the unit-row rule of :func:`run_mosaic` to the selected
    entities, with page text from ``entity_names_db``; entities keep their ids as column heads.
    With ``entity_names_db`` the document rule holds as in :func:`run_mosaic` (PDF-705). The page
    has no facts, so stored facts are not read.
    """
    _need_store_for_documents(accepted_documents, entity_names_db)
    pack = _load_page_pack(scope, gate_report, hide_experimental)
    release, hidden = _load_page_inputs(scores, export, gate_report, hide_experimental)
    score_rows: Iterable[Mapping[str, Any]] = _iter_jsonl(scores)
    export_rows: Iterable[Mapping[str, Any]] = _iter_jsonl(export)
    reason_ids: set[str] = set()
    if unit_rows is not None or entity_names_db is not None:
        known: set[str] = set()

        def selected(lines: Iterable[Mapping[str, Any]]) -> Iterator[Mapping[str, Any]]:
            for line in lines:
                known.add(str(line.get("entity_id")))
                if str(line.get("entity_id")) in entities:
                    yield line

        try:
            score_rows, export_rows = list(selected(score_rows)), list(selected(export_rows))
        except ValueError as exc:  # json.JSONDecodeError
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(1) from None
        ids = {int(e) for e in known if e.isdecimal()}
        score_rows, export_rows, declared, _, held = _apply_page_rules(
            unit_rows, accepted_documents, entity_names_db, pack, score_rows, export_rows, ids,
            report=entities,
        )  # fmt: skip
        reason_ids = declared | held
    try:
        page = render_compare(
            pack,
            entities,
            score_rows,
            export_rows,
            release=release,
            hidden=hidden,
            only_differences=only_differences,
            reason_ids=reason_ids,
        )
    except ValueError as exc:  # CompareError, or a malformed line (json.JSONDecodeError)
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2 if isinstance(exc, CompareError) else 1) from None
    _write_atomic(out, page)
    typer.echo(f"wrote comparison to {out}")


def run_matrix(scope: Path, offerings: Path, out: Path) -> None:
    """Write the FE-09 entities x offerings page for ``offerings`` JSON Lines to ``out``.

    Offline: no settings or database. A missing scope or input file, a bad pack, a pack without
    offerings or an unwritable output exits 2; a malformed line exits 1.
    """
    pack = _load_page_pack(scope, None, False)
    if not pack.rubric.offerings:
        typer.echo("error: the scope pack declares no offerings", err=True)
        raise typer.Exit(2)
    if not offerings.is_file():
        typer.echo(f"error: input file not found: {offerings}", err=True)
        raise typer.Exit(2)
    try:
        page = render_matrix(pack, _iter_jsonl(offerings))
    except ValueError as exc:  # includes json.JSONDecodeError
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    _write_atomic(out, page)
    typer.echo(f"wrote matrix to {out}")


def _iter_named_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    """:func:`_iter_jsonl` whose decoding errors name ``path``, for pages with several inputs."""
    try:
        yield from _iter_jsonl(path)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError(f"{path}: {exc}") from None


def run_market(scope: Path, scores: Path, offerings: Path, out: Path) -> None:
    """Write the FE-11 market page for ``scores`` and ``offerings`` JSON Lines to ``out``.

    Offline: no settings or database. A missing scope or input file, a bad pack, a pack without
    offerings or an unwritable output exits 2; a malformed line exits 1.
    """
    pack = _load_page_pack(scope, None, False)
    if not pack.rubric.offerings:
        typer.echo("error: the scope pack declares no offerings", err=True)
        raise typer.Exit(2)
    for path in (scores, offerings):
        if not path.is_file():
            typer.echo(f"error: input file not found: {path}", err=True)
            raise typer.Exit(2)
    try:
        page = render_market(pack, _iter_named_jsonl(scores), _iter_named_jsonl(offerings))
    except OSError as exc:
        typer.echo(f"error: cannot read input: {exc.strerror or exc}", err=True)
        raise typer.Exit(2) from None
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    _write_atomic(out, page)
    typer.echo(f"wrote market page to {out}")


def run_method(
    scope: Path,
    out: Path,
    export: Path | None = None,
    offerings: Path | None = None,
    gate_report: Path | None = None,
    gate_basis: str | None = None,
) -> None:
    """Write the FE-10 method page of ``scope`` to ``out``.

    Offline: no settings or database. ``gate_report`` and a non-blank ``gate_basis`` go together,
    because the report does not record who built its reference labels. That rule, a missing scope
    or input file, a bad pack or report, or an unwritable output exits 2; a malformed line exits 1.
    """
    if (gate_report is None) != (gate_basis is None) or (
        gate_basis is not None and not gate_basis.strip()
    ):
        typer.echo("error: --gate-report and a non-blank --gate-basis go together", err=True)
        raise typer.Exit(2)
    pack = _load_page_pack(scope, None, False)
    for path in (export, offerings):
        if path is not None and not path.is_file():
            typer.echo(f"error: input file not found: {path}", err=True)
            raise typer.Exit(2)
    try:
        page = render_method(
            pack,
            gate=None if gate_report is None else load_gate_verdict(gate_report),
            basis=gate_basis,
            export=None if export is None else _iter_jsonl(export),
            offerings=None if offerings is None else _iter_jsonl(offerings),
        )
    except GateReportError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    except OSError as exc:
        typer.echo(f"error: cannot read input: {exc.strerror or exc}", err=True)
        raise typer.Exit(2) from None
    except ValueError as exc:  # includes json.JSONDecodeError
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    _write_atomic(out, page)
    typer.echo(f"wrote method page to {out}")


def _export_object(
    row: CurrentAssessment,
    receipt: Receipt | None = None,
    support: tuple[str, str, tuple[str, ...]] | None = None,
    votes: Sequence[str] = (),
    conditions: Mapping[int, list[dict[str, object]]] | None = None,
    unjudged: Collection[int] | None = None,
) -> dict[str, object]:
    """One JSON Lines object for a current assessment, with its evidence nested per row.

    ``receipt`` (CE-01, :mod:`core.search_receipt`) is set for silent rows, else ``None``.
    ``support`` is the RD-00 ``(verdict, judge, confirming)``
    (:func:`core.support_check.cell_supports`);
    ``None`` writes ``support`` ``unchecked`` and ``support_judge`` null.
    ``conditions`` (PARTLY-781, :func:`core.support_check.condition_answers`) holds the answers per
    evidence id: such a quote gains ``conditions``, any other has no such key.
    ``unjudged`` (JUDGERETRY-783, :func:`_quotes_not_judged`): these evidence ids gain
    ``not_judged`` true, any other has no such key; ``quotes_not_judged`` is their number.
    """
    told = conditions or {}
    missed = unjudged or ()
    return {
        "id": row.id,
        "entity_id": row.entity_id,
        "criterion_id": row.criterion_id,
        "status": row.status,
        "confidence": row.confidence,
        "rationale": row.rationale,
        "rubric_version": row.rubric_version,
        "extractor_model": row.extractor_model,
        "verifier_model": row.verifier_model,
        "decided_by": row.decided_by,
        "route_kind": row.route_kind,
        "run_id": row.run_id,
        "created_at": row.created_at.isoformat(),
        "evidence": [
            {
                "chunk_id": ev.chunk_id,
                "quote": ev.quote,
                "grounded": ev.grounded,
                "snapshot_id": ev.snapshot_id,
                "url": ev.url,
                "fetched_at": ev.fetched_at.isoformat() if ev.fetched_at else None,
                "source_tier": ev.source_tier,
                "page_kind": ev.page_kind,
                **({"conditions": told[ev.id]} if ev.id is not None and ev.id in told else {}),
                **({"not_judged": True} if ev.id in missed else {}),
            }
            for ev in row.evidence
        ],
        "abstain_reason": row.abstain_reason,
        "precap_status": row.precap_status,
        "cap_reason": row.cap_reason,
        "basis": row.basis,
        "cell_state": cell_state(row.status, row.basis),
        "receipt": None if receipt is None else receipt.to_dict(),
        "support": support[0] if support else support_check_mod.UNCHECKED,
        "support_judge": support[1] if support else None,
        "quotes_not_judged": None if unjudged is None else len(unjudged),
        "own_abstain_reason": row.own_abstain_reason,  # SA-11: SA-07 extractor reason
        "vote_statuses": list(votes),  # SA-09: per-sample statuses, [] when unvoted
    }


EXPORT_FORMATS = ("json", "csv")
RECEIPT_BATCH = 500  # current rows buffered per search-receipt query batch (CE-01)
_EXPORT_CSV_FIELDS = (
    "id",
    "entity_id",
    "criterion_id",
    "status",
    "confidence",
    "rationale",
    "rubric_version",
    "extractor_model",
    "verifier_model",
    "decided_by",
    "route_kind",
    "run_id",
)
EXPORT_CSV_HEADER = (
    *_EXPORT_CSV_FIELDS,
    "created_at",
    "evidence_count",
    "grounded_count",
    "first_url",
    "first_fetched_at",
    "abstain_reason",
    "evidence_tiers",
    "basis",
    "cell_state",
    "pages_read",
    "hint_present",
    "question_asked",
    "support",
    "support_judge",
    "own_abstain_reason",
    "quotes_not_judged",
    "vote_statuses",
)


# RD-00 / D-017 auditable: origin columns, always last (after ``release`` and the gate columns).
EXPORT_ORIGIN_HEADER = (
    "origin_url",
    "origin_snapshot_id",
    "origin_snapshot_date",
    "origin_source_tier",
    "origin_quote",
    "origin_quotes",
    "origin_model",
    "origin_run",
    "origin_cap_reason",
    "origin_precap_status",
)


def _status_evidence(row: CurrentAssessment) -> list[CurrentEvidence]:
    """The evidence a cell's status rests on: the grounded quotes, all of them when none is."""
    return [ev for ev in row.evidence if ev.grounded] or list(row.evidence)


def _export_origin(row: CurrentAssessment) -> dict[str, object] | None:
    """The origin behind a non-silent cell's status (D-017 auditable); ``None`` when there is none.

    Built from the row's already-loaded evidence (no extra query): each quote with its url,
    snapshot id and date (``fetched_at``), source tier and chunk id, plus the extractor model and
    run id. Grounded quotes are used when any exist. Silent/na cells (the receipt covers them)
    and cells with no quote traceable to a fetched page (url and snapshot) have no origin.
    A prompt version is not stored on assessments, so ``prompt_version`` is always null.
    D-018 (round 513): ``cap`` is the separate displayed limit, ``{"reason", "precap_status"}``
    when a gate ceiling or conjunct cap lowered the status (the published status stays the
    capped one), else null.
    """
    if row.status in (SILENT, "na", PRESENCE_NOT_STATED):  # PA-01: no claim
        return None
    traced = [ev for ev in _status_evidence(row) if ev.url and ev.snapshot_id is not None]
    if not traced:
        return None
    return {
        "evidence": [
            {
                "quote": ev.quote,
                "url": ev.url,
                "snapshot_id": ev.snapshot_id,
                "snapshot_date": ev.fetched_at.isoformat() if ev.fetched_at else None,
                "source_tier": ev.source_tier,
                "chunk_id": ev.chunk_id,
            }
            for ev in traced
        ],
        "model": row.extractor_model,
        "prompt_version": None,
        "run_id": row.run_id,
        "cap": (
            {"reason": row.cap_reason, "precap_status": row.precap_status}
            if row.cap_reason
            else None
        ),
    }


def _origin_csv_cells(origin: dict[str, object] | None) -> list[str]:
    """``EXPORT_ORIGIN_HEADER`` cells: the first origin quote, the quote count, model and run."""
    if origin is None:
        return [_csv_cell(None)] * len(EXPORT_ORIGIN_HEADER)
    evidence = cast(list[dict[str, object]], origin["evidence"])
    first = evidence[0]
    values = [
        first["url"],
        first["snapshot_id"],
        first["snapshot_date"],
        first["source_tier"],
        first["quote"],
        len(evidence),
        origin["model"],
        origin["run_id"],
    ]
    cap = cast(dict[str, object] | None, origin["cap"])
    values += [cap["reason"], cap["precap_status"]] if cap else [None, None]
    return [_csv_cell(v) for v in values]


def _evidence_tiers(row: CurrentAssessment) -> str:
    """Distinct tiers of the row's evidence in ``SOURCE_TIERS`` order, joined by ``;`` (SO-04).

    ``unknown`` comes last when any evidence has no stored tier; empty without evidence.
    """
    stored = {ev.source_tier for ev in row.evidence}
    tiers = [tier for tier in SOURCE_TIERS if tier in stored]
    return ";".join([*tiers, "unknown"] if None in stored else tiers)


def _export_csv_row(
    row: CurrentAssessment,
    receipt: Receipt | None = None,
    support: tuple[str, str, tuple[str, ...]] | None = None,
    votes: Sequence[str] = (),
    unjudged: Collection[int] | None = None,
) -> list[str]:
    """Flatten one current assessment into the XP-04 CSV row (``EXPORT_CSV_HEADER`` order)."""
    first = row.evidence[0] if row.evidence else None
    values: list[object] = [getattr(row, field) for field in _EXPORT_CSV_FIELDS]
    values += [
        row.created_at.isoformat(),
        len(row.evidence),
        sum(1 for ev in row.evidence if ev.grounded),
        first.url if first else None,
        first.fetched_at.isoformat() if first and first.fetched_at else None,
        row.abstain_reason,
        _evidence_tiers(row),
        row.basis,
        cell_state(row.status, row.basis),
        *(
            (None, None, None)
            if receipt is None
            else (receipt.pages_read, receipt.hint_present, receipt.question_asked)
        ),
        support[0] if support else support_check_mod.UNCHECKED,
        support[1] if support else None,
        row.own_abstain_reason,
        None if unjudged is None else len(unjudged),
        ";".join(votes),
    ]
    return [_csv_cell(value) for value in values]


def _quotes_not_judged(
    conn: Connection,
    rows: Sequence[CurrentAssessment],
    supports: Mapping[int, tuple[str, str, tuple[str, ...]]],
    versions: Mapping[str, tuple[str, str]],
) -> dict[int, list[int]]:
    """JUDGERETRY-783: per cell with a verdict, its grounded quotes (evidence ids) that the judge
    in ``support_judge`` never answered (:func:`core.support_check.judged_quotes`)."""
    judges = {r.id: supports[r.id][1] for r in rows if r.id in supports}
    judged = support_check_mod.judged_quotes(conn, judges, versions)
    return {
        r.id: [
            ev.id
            for ev in r.evidence
            if ev.grounded and ev.id is not None and ev.id not in judged.get(r.id, ())
        ]
        for r in rows
        if r.id in judges
    }


def _vote_statuses(conn: Connection) -> dict[int, list[str]]:
    """SA-09: every stored ``assessment_vote`` status by assessment id, in sample order."""
    t = AssessmentVoteRow.__table__
    out: dict[int, list[str]] = {}
    for aid, status in conn.execute(
        select(t.c.assessment_id, t.c.status).order_by(t.c.assessment_id, t.c.sample)
    ):
        out.setdefault(aid, []).append(status)
    return out


def _unit_publish_reasons(
    declared: Path,
    settings: Settings,
    entity_id: int | None,
    criterion_id: str | None,
    rubric_version: str | None,
) -> tuple[set[int], dict[int, str | None]]:
    """ASSESS-724: the declared entity ids, and what the unit rule says about their answers.

    Assessment id -> reason or ``None`` (:func:`core.unit_rows.publish_reasons`), over the current
    answers of the declared entities that state something; only their pages are read, from the
    exported store itself, which must be a sqlite file. Any error exits 2.
    """
    engine = _open_engine(settings)
    store = engine.url.database
    if engine.url.get_backend_name() != "sqlite" or store in (None, "", ":memory:"):
        engine.dispose()
        typer.echo("error: --unit-rows reads page text from a sqlite file", err=True)
        raise typer.Exit(2)

    def decide(
        units: Mapping[int, unit_rows_mod.UnitRow],
        page_text: Callable[[str, str | None, int | None], str | None],
    ) -> tuple[set[int], dict[int, str | None]]:
        current = iter_current_assessments(
            engine,
            entity_id=entity_id,
            entity_ids=sorted(units),
            criterion_id=criterion_id,
            rubric_version=rubric_version,
        )
        rows = (
            {
                "id": row.id,
                "entity_id": row.entity_id,
                "criterion_id": row.criterion_id,
                "status": row.status,
                "evidence": [
                    {"url": ev.url, "snapshot_id": ev.snapshot_id, "source_tier": ev.source_tier}
                    for ev in _status_evidence(row)
                ],
            }
            for row in current
            if row.status not in (SILENT, "na", PRESENCE_NOT_STATED)
        )
        return set(units), unit_rows_mod.publish_reasons(
            rows, units, lambda url, snapshot: page_text(url, None, snapshot)
        )

    try:
        with engine.connect() as conn:
            known = set(conn.execute(select(Entity.id)).scalars())
        return _with_unit_rows(declared, Path(str(store)), known, decide)
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    finally:
        engine.dispose()


def run_export(
    scope: Path,
    format: str,
    out: Path,
    entity_id: int | None,
    criterion_id: str | None,
    rubric_version: str | None,
    gate_report_path: Path | None = None,
    publish_gate: bool = False,
    unit_rows: Path | None = None,
) -> None:
    """Write the current view (AS-11) to ``out``; read-only, exit 2 on bad setup.

    ``format`` ``json`` writes JSON Lines; ``csv`` (XP-04) writes one RFC 4180 row per current
    assessment under ``EXPORT_CSV_HEADER`` (always written), evidence summarised as counts plus
    the first evidence row's url/fetched_at, every cell via :func:`_csv_cell`. Both carry
    ``abstain_reason`` (XP-307; null or empty when none is stored). Each JSON evidence object has
    the stored ``source_tier`` and ``page_kind`` (null when unknown) and CSV summarises the tiers
    in ``evidence_tiers`` (SO-04, :func:`_evidence_tiers`). Any other format exits 2 before setup.
    Rows go one at a time to ``<out>.tmp``, renamed to ``out`` on success, so a failed export
    leaves no ``PATH``. Bad input or an unwritable output directory exits 2; an empty view
    writes an empty file (CSV: header only) and prints ``exported 0 assessments to PATH``.

    EV-04 ``gate_report_path``: loaded (:func:`core.eval_thresholds.load_gate_report`) before
    any output; each JSON object gains ``release`` and CSV a final ``release`` column, after
    ``support``/``support_judge`` (the criterion's verdict, ``ungated`` when absent).
    A bad report exits 2 naming the file only. Without it the output is unchanged.

    RD-00: both formats carry ``support`` (confirmed/refuted/unsure/unchecked) and
    ``support_judge`` per cell, read per receipt batch on the same connection
    (:func:`core.support_check.cell_supports`); cloud interim answers are labelled
    ``cloud_interim:<model>`` and lose to local answers; a cell without answers is ``unchecked``
    with an empty judge.

    PARTLY-781: in JSON, each quote that the judge of ``support_judge`` was asked about condition by
    condition has ``conditions``: number, text, the answer that counts and the copied words
    (:func:`core.support_check.condition_answers`), at the current wording only. The key is absent
    where no such answers are stored, also when only another judge than ``support_judge`` answered
    for that quote; CSV, one row per cell, is unchanged.

    JUDGERETRY-783: the verdict rests on the judged quotes only. Both formats carry
    ``quotes_not_judged``: how many grounded quotes that judge never
    answered at the current wording (null/empty without a verdict); in JSON each such quote has
    ``not_judged`` true. It changes no publish decision.

    RD-00 ``publish_gate`` (Op r493 precision first; flag removed, then default, once the operator
    records Op r493): each row gains ``publish`` and ``withheld_reason``
    (:func:`core.support_check.publish_decision`, CSV: two final columns); a withheld row's
    ``status`` is emptied. Counts and the model-judged precision go to stderr and, for JSON, a
    final ``{"publish_summary": ...}`` line. Without it the output is unchanged. A row the gate
    would publish but that has no origin is withheld as ``no_origin`` (D-017 auditable).

    ASSESS-724 ``unit_rows``, only with ``publish_gate``: the private declaration of
    ``capability-map --unit-rows``. An answer of a declared unit that the gate would publish is
    withheld with a reason of :data:`core.unit_rows.PUBLISH_REASONS` when none of the quotes its
    status rests on is on a page of the unit, whatever the judges said; its evidence stays in the
    row. One that rests partly on such pages stays published with ``unit_reason`` (CSV: a column
    after ``withheld_reason``), the reservation that ``mosaic`` gives. Without it: unchanged.

    RD-00 origin (D-017 auditable): every JSON object ends with ``origin`` and every CSV row with
    the ``EXPORT_ORIGIN_HEADER`` columns (:func:`_export_origin`), derived from the evidence
    already read with the row; null/empty for silent/na cells and cells without traceable quotes.

    CE-02: when any rubric criterion names a ``section``, each JSON object ends with ``section``
    and CSV with a final ``section`` column (null/empty for unsectioned criteria). Rows keep the
    store's order; readers group by the column.

    CE-03: when the pack declares attributes, each JSON object ends with ``facts`` (attribute id
    -> current value, unit, basis and evidence, :func:`_entity_facts`; absent attributes omitted)
    and CSV with ``fact.<attr>.value/unit/evidence_count/grounded_count`` per pack attribute in
    pack order (XP-03 cells). Facts are never scored. A pack without attributes: unchanged.

    TENDER-MATCH (r581): a JSON object whose entity has matched TED awards dated within the last
    five years carries ``track_record`` (count, newest award with notice URL, ``third_party``
    tier; :func:`core.tender_match.track_records_many`); other objects and CSV are unchanged.

    SA-09: ``vote_statuses`` (JSON list, CSV ``;``-joined, last ``EXPORT_CSV_HEADER`` column)
    holds a voted cell's stored per-sample statuses in sample order (:func:`_vote_statuses`,
    one query per export); empty for cells without vote rows.

    SA-08: every JSON object ends with ``criterion_stale`` and every CSV row with a final
    ``criterion_stale`` column: true when the stored ``criterion_sha256`` differs from the pack
    criterion's canonical hash (:func:`_stale_criteria`); rows without a stored hash are false.
    """
    if format not in EXPORT_FORMATS:
        known = ", ".join(EXPORT_FORMATS)
        typer.echo(f"error: unsupported format {format} (known: {known})", err=True)
        raise typer.Exit(2)
    if unit_rows is not None and not publish_gate:
        typer.echo("error: --unit-rows needs --publish-gate", err=True)
        raise typer.Exit(2)
    releases: Mapping[str, str] | None = None
    if gate_report_path is not None:
        try:
            releases = load_gate_report(gate_report_path)
        except GateReportError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
    settings = _load(scope)
    try:
        pack = load_scope_pack(scope)
    except ScopePackError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    rubric = pack.rubric
    # CE-03: fact columns only when the pack declares attributes (else unchanged).
    attr_ids = [a.id for a in pack.attributes.attributes]
    hints = {c.id: list(c.retrieval_hints) for t in rubric.topics for c in t.criteria}
    # CE-02: a ``section`` field/column only when the rubric names a section (else unchanged).
    sections = {c.id: c.section for t in rubric.topics for c in t.criteria}
    sectioned = any(v is not None for v in sections.values())
    criterion_hashes = {c.id: c.canonical_sha256() for t in rubric.topics for c in t.criteria}
    versions = support_check_mod.judge_versions(rubric)  # ASSESS-725: which verdicts count
    two_judge = support_check_mod.two_judge_ids(rubric)
    conditioned = {c.id for t in rubric.topics for c in t.criteria if c.conditions}
    units: set[int] = set()
    unit_reasons: dict[int, str | None] = {}
    if unit_rows is not None:
        units, unit_reasons = _unit_publish_reasons(
            unit_rows, settings, entity_id, criterion_id, rubric_version
        )
    partly = 0
    tmp = Path(f"{out}.tmp")
    count = 0
    try:
        try:
            handle = tmp.open("w", encoding="utf-8", newline="" if format == "csv" else None)
        except OSError as exc:
            typer.echo(f"error: cannot write {out}: {exc.strerror or exc}", err=True)
            raise typer.Exit(2) from None
        with handle:
            writer = csv.writer(handle, lineterminator="\n") if format == "csv" else None
            if writer is not None:
                header = list(EXPORT_CSV_HEADER)
                if releases is not None:
                    header.append("release")
                if publish_gate:
                    header += ["publish", "withheld_reason"]
                if unit_rows is not None:
                    header.append("unit_reason")
                header += EXPORT_ORIGIN_HEADER
                if sectioned:
                    header.append("section")
                header += [f"fact.{a}.{f}" for a in attr_ids for f in _CSV_ATTRIBUTE_FIELDS]
                header.append("criterion_stale")
                writer.writerow(header)
            status_col = EXPORT_CSV_HEADER.index("status")
            summary = support_check_mod.PublishSummary() if publish_gate else None
            if summary is not None and unit_rows is not None:
                summary.withheld |= dict.fromkeys(unit_rows_mod.PUBLISH_REASONS, 0)
            engine = _open_engine(settings)
            conn: Connection | None = None
            rows: Iterator[CurrentAssessment] | None = None
            try:
                # One connection serves the row stream and the receipt reads (no second checkout).
                conn = engine.connect()
                votes = _vote_statuses(conn)  # SA-09: one query per export
                rows = iter_current_assessments(
                    conn,
                    entity_id=entity_id,
                    criterion_id=criterion_id,
                    rubric_version=rubric_version,
                )
                for batch in iter(lambda: list(islice(rows, RECEIPT_BATCH)), []):
                    silent = [r.id for r in batch if r.status == SILENT]
                    receipts: dict[int, Receipt] = {}
                    if silent:
                        receipts = search_receipts(conn, silent, hints)
                    supports = support_check_mod.cell_supports(
                        conn, [r.id for r in batch], versions
                    )
                    told = support_check_mod.condition_answers(
                        conn,
                        {
                            r.id: supports[r.id][1]
                            for r in batch
                            if writer is None and r.criterion_id in conditioned and r.id in supports
                        },
                        versions,
                    )
                    unjudged = _quotes_not_judged(conn, batch, supports, versions)
                    checks = latest_checks(conn, [r.id for r in batch])
                    facts: dict[int, dict[str, Any]] = {}
                    with Session(bind=conn) as track_session:  # TENDER-MATCH (r581)
                        tracks = track_records_many(
                            track_session, [r.entity_id for r in batch], _tender_today()
                        )
                    if attr_ids:
                        with Session(bind=conn) as fact_session:
                            facts = _entity_facts(fact_session, [r.entity_id for r in batch])
                    for row in batch:
                        receipt = receipts.get(row.id)
                        support = supports.get(row.id)
                        origin = _export_origin(row)
                        stale = bool(_stale_criteria([row], criterion_hashes))
                        gate: tuple[str, str | None] | None = None
                        reservation: str | None = None
                        if summary is not None:
                            verdict, _, judges = support or (support_check_mod.UNCHECKED, "", ())
                            grounded = (
                                any(ev.grounded for ev in row.evidence) if row.evidence else None
                            )
                            gate = support_check_mod.publish_decision(
                                row.status,
                                row.basis,
                                grounded,
                                verdict,
                                judges,
                                row.extractor_model,
                                two_judge=two_judge,
                            )
                            if gate[0] == support_check_mod.PUBLISHED and origin is None:
                                gate = (support_check_mod.UNVERIFIED, support_check_mod.NO_ORIGIN)
                            if gate[0] == support_check_mod.PUBLISHED and row.entity_id in units:
                                # an answer stored since the pages were read is not judged yet
                                reason = unit_reasons.get(row.id, unit_rows_mod.NO_EVIDENCE)
                                if reason == unit_rows_mod.PARTLY_GROUP_EVIDENCE:
                                    reservation = reason
                                    partly += 1
                                elif reason is not None:
                                    gate = (support_check_mod.UNVERIFIED, reason)
                            summary.add(*gate, verdict, judges)
                        label = (
                            None if releases is None else releases.get(row.criterion_id, UNGATED)
                        )
                        if writer is not None:
                            cells = _export_csv_row(
                                row, receipt, support, votes.get(row.id, ()), unjudged.get(row.id)
                            )
                            if label is not None:
                                cells.append(_csv_cell(label))
                            if gate is not None:
                                if gate[0] == support_check_mod.UNVERIFIED:
                                    cells[status_col] = ""
                                cells += [_csv_cell(gate[0]), _csv_cell(gate[1])]
                            if unit_rows is not None:
                                cells.append(_csv_cell(reservation))
                            cells += _origin_csv_cells(origin)
                            if sectioned:
                                cells.append(_csv_cell(sections.get(row.criterion_id)))
                            if attr_ids:
                                cells += _facts_csv_cells(facts.get(row.entity_id), attr_ids)
                            cells.append(_csv_cell(stale))
                            writer.writerow(cells)
                        else:
                            obj = _export_object(
                                row, receipt, support, votes.get(row.id, ()), told,
                                unjudged.get(row.id),
                            )  # fmt: skip
                            if label is not None:
                                obj["release"] = label
                            if gate is not None:
                                if gate[0] == support_check_mod.UNVERIFIED:
                                    obj["status"] = None
                                obj["publish"], obj["withheld_reason"] = gate
                            if reservation is not None:
                                obj["unit_reason"] = reservation
                            obj["origin"] = origin
                            if row.id in checks:  # SO-10: the cell's newest register check
                                obj["register"] = checks[row.id]
                                obj["cell_state"] = row_cell_state(obj)
                            if sectioned:
                                obj["section"] = sections.get(row.criterion_id)
                            if attr_ids:
                                obj["facts"] = facts.get(row.entity_id, {})
                            if row.entity_id in tracks:
                                obj["track_record"] = tracks[row.entity_id]
                            obj["criterion_stale"] = stale
                            handle.write(json.dumps(obj, ensure_ascii=False) + "\n")
                        count += 1
                if summary is not None and writer is None:
                    line = {"publish_summary": summary.as_dict()}
                    handle.write(json.dumps(line, ensure_ascii=False) + "\n")
            except SQLAlchemyError as exc:
                _exit_database_unavailable(engine, None, exc)
            finally:
                if conn is not None:
                    close_rows = getattr(rows, "close", None)
                    if close_rows is not None:
                        close_rows()  # end the stream's session before its connection
                    conn.close()
                engine.dispose()
        os.replace(tmp, out)
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        typer.echo(f"error: cannot write {out}: {exc.strerror or exc}", err=True)
        raise typer.Exit(2) from None
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    if summary is not None:
        typer.echo(summary.line(), err=True)
    if unit_rows is not None:
        answers = "answer rests" if partly == 1 else "answers rest"
        typer.echo(f"unit rows: {partly} published {answers} partly on group pages", err=True)
    typer.echo(f"exported {count} assessments to {out}")


def _assess_named_max_tokens(settings: Settings, named: model_routing.NamedModel) -> int:
    """Output limit of the ``assess --extractor-model`` extractor (ASSESS-778).

    ``DM_CLOUD_MAX_TOKENS``, but at least the floor of the paid ``support-check`` judges: the
    default of 1024 cut off the longest answers. On the gateway an explicit
    ``DM_LOCAL_MAX_TOKENS`` is kept as it is, as for the local extractor on the same server.
    """
    if named.provider == GATEWAY_PROVIDER and settings.local_max_tokens is not None:
        return settings.local_max_tokens
    return max(settings.cloud_max_tokens, SUPPORT_CHECK_DEFAULT_MAX_TOKENS)


def _make_assess_llm(
    settings: Settings,
    db: DbTarget,
    *,
    cloud: bool = False,
    temperature: float | None = None,
    spend: RunSpend | None = None,
    named: model_routing.NamedModel | None = None,
    named_max_tokens: int | None = None,
) -> LLM:
    """Build the assess extractor; ``cloud`` (``assess --cloud``, CV-10) uses the cloud model.

    ``named`` (``assess --extractor-model``, ASSESS-753) builds the resolved ``DM_EXTRACTOR_MODEL``
    at its provider endpoint via :func:`build_named_llm`, billed at ``DM_MODEL_RATES``.
    ``named_max_tokens`` is its output limit (``assess``: :func:`_assess_named_max_tokens`);
    without it (``attributes-extract``) the limit is ``DM_CLOUD_MAX_TOKENS``.
    ``temperature`` (``assess --temperature``, CV-10-DT, local-only) is sent when set.
    ``spend`` (LB-04) is the run's shared counter; without it the extractor has its own.
    """
    if named is not None:
        if temperature is not None:
            raise ValueError("temperature is not supported with a named extractor model")
        return build_named_llm(
            settings,
            named,
            db=db,
            budget_usd=settings.llm_budget_usd,
            timeout=settings.llm_timeout_s,
            max_tokens=named_max_tokens,
            spend=spend,
        )
    if cloud:
        return build_llm(
            settings,
            "cloud",
            db=db,
            budget_usd=settings.llm_budget_usd,
            timeout=settings.llm_timeout_s,
            temperature=temperature,
            spend=spend,
        )
    return build_llm(
        settings,
        "local",
        db=db,
        budget_usd=settings.llm_budget_usd,
        timeout=settings.llm_timeout_s,
        max_tokens=settings.local_max_tokens,
        temperature=temperature,
        spend=spend,
    )


def _make_cloud_llm(
    settings: Settings,
    db: DbTarget,
    *,
    temperature: float | None = None,
    max_tokens: int | None = None,
) -> LLM:
    """Cloud model (``DM_CLOUD_LLM_MODEL``) for ``assess --cloud``; output cap is the adapter's.

    Temperature is local-only (CV-10-DT r322); ``build_llm`` refuses it for the cloud backend.
    """
    return build_llm(
        settings,
        "cloud",
        db=db,
        budget_usd=settings.llm_budget_usd,
        timeout=settings.llm_timeout_s,
        max_tokens=settings.cloud_max_tokens if max_tokens is None else max_tokens,
        temperature=temperature,
    )


def _verifier_rates(settings: Settings, *, cloud: bool) -> tuple[float, float]:
    """The (in, out) USD/Mtok the verifier from :func:`_make_verify_llm` is charged at."""
    if cloud:
        return settings.cloud_cost_per_mtok_in, settings.cloud_cost_per_mtok_out
    return settings.local_cost_per_mtok_in, settings.local_cost_per_mtok_out


def _make_verify_llm(
    settings: Settings,
    db: DbTarget,
    *,
    cloud: bool = False,
    temperature: float | None = None,
    spend: RunSpend | None = None,
) -> LLM:
    """Build the local verifier from ``settings.verifier_model`` (§6 routing); the test seam.

    ``spend`` (LB-03) is the run's shared counter; without it the verifier has its own.
    """
    if cloud:  # CV-10: same cloud model as the extractor (residual: not a different family)
        return build_llm(
            settings,
            "cloud",
            db=db,
            budget_usd=settings.llm_budget_usd,
            timeout=settings.llm_timeout_s,
            temperature=temperature,
            spend=spend,
        )
    verifier_settings = dataclasses.replace(settings, local_model=settings.verifier_model)
    return build_llm(
        verifier_settings,
        "local",
        db=db,
        budget_usd=settings.llm_budget_usd,
        timeout=settings.llm_timeout_s,
        max_tokens=(
            settings.verifier_max_tokens
            if settings.verifier_max_tokens is not None
            else settings.local_max_tokens
        ),
        temperature=temperature,
        spend=spend,
    )


def _find_criterion(rubric: Rubric, criterion_id: str) -> Criterion | None:
    for topic in rubric.topics:
        for criterion in topic.criteria:
            if criterion.id == criterion_id:
                return criterion
    return None


class _AssessUnitFailed(Exception):
    """Raised by the assess unit handler (error already printed) so the unit and run fail."""


class _AssessUnitDeferred(Exception):
    """ASSESS-719: the stale brief lacks the offering the pair needs; nothing asked or stored."""


_ASSESS_DEFERRED = "deferred: profile is stale, rebuild it with landscape understand"


_AssessOutcome = tuple[list[Any], Any, Any, int, str | None]


_STALE_WARNED: set[int] = set()
"""Brief ids already warned about in this process (BO-10: one warning per entity brief)."""

_DIGEST_SHA: dict[tuple[int, int, int | None], str] = {}
"""BO-15: current site digest sha256 per (entity, cap, brief id), built at most once per process."""


def _current_digest_sha(
    engine: Engine, entity_id: int, cap: int = DIGEST_DEFAULT_CAP, brief: Any = None
) -> str:
    """The entity's current digest sha256; the one ``brief`` stores when only chunk ids differ
    from the digest it was built from (an identical re-crawl, SD-04)."""
    key = (entity_id, cap, None if brief is None else brief.id)
    if key not in _DIGEST_SHA:
        digest = build_digest(engine, entity_id, cap=cap)
        same = brief is not None and same_content_as_built(
            engine, digest, brief.digest_sha256, brief.created_at, cap=cap
        )
        _DIGEST_SHA[key] = brief.digest_sha256 if same else digest.sha256
    return _DIGEST_SHA[key]


def _brief_digest_cap(brief: Any) -> int:
    """BO-15: the cap ``brief`` was built with; NULL (pre-column briefs) reads as the default."""
    return getattr(brief, "digest_cap", None) or DIGEST_DEFAULT_CAP


def _brief_stale_warn(pack: ScopePack, brief: Any, digest_sha: str | None = None) -> bool:
    """BO-10: whether ``brief`` was built against another pack offering list; warns once per brief.

    BO-15: with ``digest_sha`` (the entity's current digest), a brief built from another digest
    is stale too. A brief without a stored offering hash (built before BO-10) and a matching
    digest is unknown: warn, keep the gate. The gate defers what a stale brief cannot decide
    (ASSESS-719)."""
    digest_mismatch = digest_sha is not None and assess_staged.digest_stale(brief, digest_sha)
    stale = assess_staged.brief_stale(
        brief, understand_mod.offering_hash(pack.rubric.offerings), digest_sha
    )
    if stale is not False and brief.id not in _STALE_WARNED:
        _STALE_WARNED.add(brief.id)
        why = "is stale (built against another offering list)"
        if digest_mismatch:
            why = (
                "is stale (digest mismatch: built from another site digest than the current chunks)"
            )
        elif stale is None:
            why = "has no stored offering hash (staleness unknown; inventory gate kept)"
        typer.echo(
            f"warning: entity {brief.entity_id} brief {brief.id} {why};"
            " rebuild it with landscape understand",
            err=True,
        )
    return bool(stale)


def _assess_unit_hash(
    engine: Engine,
    pack: ScopePack,
    criterion: Any,
    entity_id: int,
    n: int,
    k: int,
    embedding_model: str | None,
    rerank_model: str | None,
    *,
    neighbours: bool = False,
    staged: bool = False,
    brief: Any = None,
    batch: bool = False,
    gate_confidence: str = assess_staged.GATE_CONFIDENCE_DEFAULT,
    calibrate_weak: bool = False,
    gate_own_service: bool = False,
    calibrate_weak_skip: tuple[str, ...] = (),
    gate_ceiling: bool = False,
    subject_match: bool = False,
    conjunct_cap: bool = False,
    quote_vote: int = 1,
    temperature: float | None = None,
    partial_support: bool = False,
    entity_identity: bool = False,
    before_sd04: datetime | None = None,
    extractor_model: str | None = None,
    verifier_model: str | None = None,
    default_models: tuple[str, str] | None = None,
    named_extractor: str | None = None,
) -> tuple[str, Any]:
    """Input hash of one assess unit and, with ``staged``, its gate result (else ``None``).

    SA-10: ``extractor_model``/``verifier_model`` (the resolved model names) join only when
    different from ``default_models`` (the settings' ``local_model``/``verifier_model``, i.e.
    the models used with no override), so default-model units keep today's hash.

    With ``before_sd04`` (SD-07), the hash the code of before SD-04 gave on the chunks of that
    time: chunk ids and texts, no formal documents."""
    gated: Any = None
    if before_sd04 is None:
        chunks = _chunk_fingerprints(engine, [entity_id]).get(entity_id, "")
    else:
        chunks = _chunk_fingerprint_before_sd04(engine, entity_id, before_sd04)
    parts: list[Any] = [pack.scope.id, criterion.canonical_json(), n, k]
    parts += [embedding_model, rerank_model]
    parts.append(chunks)
    if neighbours:  # EQ-03 rank 4: hash unchanged when the flag is off
        parts.append("neighbours")
    if staged:  # CV-07 §3.6: hash unchanged when the flag is off
        gated = (
            assess_staged.GateResult(assess_staged.NO_PAGES)
            if not chunks
            else assess_staged.gate(
                criterion,
                brief,
                confidence=gate_confidence,
                own_service=gate_own_service,
                stale=_brief_stale_warn(
                    pack,
                    brief,
                    _current_digest_sha(engine, entity_id, _brief_digest_cap(brief), brief),
                ),
            )
        )
        parts.append(
            [
                "staged",
                assess_staged.PROMPT_VERSION,
                None if brief is None else brief.id,
                gated.reason,
                [item.id for item in gated.items],
            ]
        )
    if staged and criterion.answer == "presence":  # LM r530 (1): graded hash unchanged
        parts.append(["presence", assess_staged.PRESENCE_PROMPT_VERSION])
    if batch:  # hash unchanged when the flag is off
        parts.append(["batch", assess_staged.BATCH_PROMPT_VERSION])
    if staged and gate_confidence != assess_staged.GATE_CONFIDENCE_DEFAULT:  # CV-14
        parts.append(["gate_confidence", gate_confidence])
    if staged and calibrate_weak:  # CV-10: hash unchanged when the flag is off
        parts.append(["calibrate_weak", assess_staged.CALIBRATE_WEAK_VERSION])
    if staged and calibrate_weak and calibrate_weak_skip:  # CV-10: only when set
        parts.append(["calibrate_weak_skip", sorted(calibrate_weak_skip)])
    if staged and partial_support:  # BO-13: hash unchanged when the flag is off
        parts.append(["partial_support", assess_staged.PARTIAL_SUPPORT_VERSION])
    if staged and entity_identity:  # ES-01: hash unchanged when the flag is off
        parts.append(["entity_identity", assess_staged.ENTITY_IDENTITY_VERSION])
    if staged and gate_own_service:  # CV-10: hash unchanged when the flag is off
        parts.append(["gate_own_service", "cv10-gos-v1"])
    if staged and gate_ceiling:  # CV-10 Proposal 1: hash unchanged when the flag is off
        # ASSESS-721: a closed pair gets its own version, so an answer of the old rule is replaced
        closed = gated.reason == assess_staged.NOT_IN_INVENTORY
        version = (
            assess_staged.GATE_CLOSED_VERSION if closed else assess_staged.GATE_CEILING_VERSION
        )
        parts.append(["gate_ceiling", version])
        ceiling = assess_staged.gate_ceiling(pack.rubric, criterion, brief, gated)
        if ceiling is not None:  # run the extractor; the cap is applied after routing
            gated = assess_staged.GateResult(None, ceiling.items, ceiling)
    if staged and subject_match:  # CV-10 Proposal 2: hash unchanged when the flag is off
        parts.append(["subject_match", assess_staged.SUBJECT_MATCH_VERSION])
    if staged and conjunct_cap:  # CV-10 r288: hash unchanged when the flag is off
        parts.append(["conjunct_cap", assess_staged.CONJUNCT_CAP_VERSION])
    if staged and quote_vote != 1:  # CV-10 r288: hash unchanged at the default 1
        parts.append(["quote_vote", assess_staged.QUOTE_VOTE_VERSION, quote_vote])
    if temperature is not None:  # CV-10-DT: hash unchanged when unset
        parts.append(["temperature", temperature])
    if assess_mod.PROMPT_VERSION != "v1":  # PV-01: hash unchanged at the initial version
        parts.append(["prompt_version", assess_mod.PROMPT_VERSION])
    if verify_mod.PROMPT_VERSION != "v1":  # PV-02: hash unchanged at the initial version
        parts.append(["verify_prompt_version", verify_mod.PROMPT_VERSION])
    if pack.rubric.version is not None:  # PV-03: hash unchanged when unset
        parts.append(["rubric_version", pack.rubric.version])
    if default_models is not None:  # SA-10: hash unchanged at the settings' default models
        if extractor_model is not None and extractor_model != default_models[0]:
            parts.append(["extractor", extractor_model])
        if verifier_model is not None and verifier_model != default_models[1]:
            parts.append(["verifier", verifier_model])
    if named_extractor is not None:  # ASSESS-753: hash unchanged when --extractor-model is off
        parts.append(["named_extractor", named_extractor])
    formal = []
    if before_sd04 is None:
        formal = _entity_formal_documents(engine, entity_id, pack.scope.formal_documents)
    if formal:  # SO-06: hash unchanged for an entity without a formal document
        parts.append(["formal_documents", *formal])
    payload = json.dumps(parts)
    return hashlib.sha256(payload.encode()).hexdigest(), gated


def _entity_formal_documents(engine: Engine, entity_id: int, terms: Sequence[str]) -> list[str]:
    """URLs of the entity's current formal documents with chunks (SO-06); no query without terms."""
    if not terms:
        return []
    stmt = (
        select(func.min(ChunkRow.id))
        .where(ChunkRow.snapshot_id.in_(latest_snapshot_ids(entity_id)))
        .group_by(ChunkRow.snapshot_id)
    )
    with Session(engine) as session:
        first = list(session.scalars(stmt))
    return formal_documents(engine, first, terms)


def _assessment_labels_changed(
    engine: Engine, pack: ScopePack, entity_id: int, criterion_id: str
) -> bool:
    """SO-06: whether the pair's current assessment has a label that its quotes lost or gained."""
    current = current_assessments(
        engine,
        entity_id=entity_id,
        criterion_id=criterion_id,
        rubric_version=pack.scope.version,
    )
    stored = {e.chunk_id: e.source_tier for row in current for e in row.evidence}
    return labels_changed(engine, stored, pack.scope.formal_documents)


def _brief_labels_changed(engine: Engine, brief: CurrentBrief, terms: Sequence[str]) -> bool:
    """SO-06: whether the brief has a label that its quotes lost or gained."""
    quotes = json.loads(brief.roles_json)
    for row in brief.offerings:
        quotes += json.loads(row.markers_json)
    stored = {q["chunk_id"]: q.get("source_tier") for q in quotes if "chunk_id" in q}
    return labels_changed(engine, stored, terms)


def _screen_unit_digest(
    scope_id: str,
    text: str,
    *,
    cloud: bool = False,
    named_extractor: str | None = None,
    countries: Sequence[str] = (),
) -> str:
    """Screen skip-state digest; joins ``screen.PROMPT_VERSION`` only when != "v1" (PV-02).

    ``screen.SCREEN_TEMPERATURE`` always joins (SC-08), so a verdict taken with the server's
    default sampling is owed again under ``--rescreen-changed``. ``cloud`` (``screen --cloud``,
    SC-06) and ``named_extractor`` (``screen --extractor-model``, SCREEN-754) send no temperature,
    so their digests join ``temperature=None`` instead; ``named_extractor`` also appends
    ``extractor=<provider>/<model>`` so named-extractor verdicts are cache-separated from local,
    cloud and other named-extractor models. Local and cloud digests are unchanged.
    ``countries`` (``screen --layer``, GAPS-782) join only when the prompt names them.
    """
    temperature = None if (cloud or named_extractor is not None) else screen_mod.SCREEN_TEMPERATURE
    key = f"{scope_id}\0{text}\0temperature={temperature}"
    if screen_mod.PROMPT_VERSION != "v1":
        key += f"\0{screen_mod.PROMPT_VERSION}"
    if named_extractor is not None:
        key += f"\0extractor={named_extractor}"
    if countries:
        key += f"\0countries={','.join(countries)}"
    return hashlib.sha256(key.encode()).hexdigest()


def _assess_retrieve(
    engine: Engine,
    criterion: Any,
    entity_id: int,
    n: int,
    k: int,
    embedder: Any,
    embedding_model: str | None,
    reranker: Any,
) -> list[Any]:
    """Evidence retrieval of one assess unit (BM25, hybrid or reranked)."""
    if reranker is None and embedder is None:
        return retrieve_evidence(engine, criterion, entity_id=entity_id, n=n, k=k)
    if reranker is None:
        return retrieve_evidence(
            engine,
            criterion,
            entity_id=entity_id,
            n=n,
            k=k,
            embedder=embedder,
            model=embedding_model,
        )
    try:
        return retrieve_evidence(
            engine,
            criterion,
            entity_id=entity_id,
            n=n,
            k=k,
            embedder=embedder,
            model=embedding_model,
            reranker=reranker,
        )
    except ValueError as exc:  # out-of-range rerank hit (AS-08)
        typer.echo(f"error {type(exc).__name__}: {exc}", err=True)
        raise _AssessUnitFailed(str(exc)) from exc


def _run_assess_unit(
    engine: Engine,
    run_id: int,
    pack: ScopePack,
    criterion: Any,
    entity_id: int,
    n: int,
    k: int,
    *,
    llm: Any,
    verify_llm: Any,
    embedder: Any,
    embedding_model: str | None,
    reranker: Any,
    rerank_model: str | None,
    neighbours: bool = False,
    staged: bool = False,
    brief: Any = None,
    batch: bool = False,
    batched: Any = None,
    gate_confidence: str = assess_staged.GATE_CONFIDENCE_DEFAULT,
    calibrate_weak: bool = False,
    gate_own_service: bool = False,
    calibrate_weak_skip: tuple[str, ...] = (),
    gate_ceiling: bool = False,
    subject_match: bool = False,
    conjunct_cap: bool = False,
    quote_vote: int = 1,
    temperature: float | None = None,
    partial_support: bool = False,
    entity_identity: bool = False,
    carry_evidence: bool = False,
    default_models: tuple[str, str] | None = None,
    named_extractor: str | None = None,
) -> _AssessOutcome | None:
    """RT-01: retrieve/extract/verify/record one pair as one StageRunner unit under ``run_id``.

    Stage ``assess``, unit key ``"<entity_id>:<criterion_id>"``, input hash = sha256 over the
    scope id, the criterion's canonical JSON, ``n``, ``k``, the embedding and rerank models and
    the entity's chunk fingerprint (:func:`_chunk_fingerprints`). A unit already ``done`` for
    the same hash returns ``None`` (no retrieval or LLM call). ``AssessError``/``LlmError``/
    ``EmbeddingError`` or an out-of-range rerank hit print one line and raise
    :class:`_AssessUnitFailed` with the unit ``failed``; other errors fail the unit and propagate.
    With ``staged`` (CV-07) the unit runs step 7c (:mod:`core.assess_staged`) against ``brief``
    and the hash also covers the staged prompt version, the brief id, the gate outcome and the
    gated inventory item ids; without it the hash is unchanged.
    With ``batch`` (CV-07 batched criteria) the hash also covers the batch prompt version and a
    gated-in unit stores ``batched`` (a :class:`core.assess_staged.StagedOutcome` from
    :func:`core.assess_staged.assess_staged_batch`, or the exception it raised) instead of a call.
    A pair the gate defers (stale brief, ASSESS-719) raises :class:`_AssessUnitDeferred`: no unit is
    written or reopened, so the pair runs once the brief is rebuilt.
    """
    key = f"{entity_id}:{criterion.id}"
    outcome: _AssessOutcome | None = None
    gated: Any = None

    def units() -> Iterator[tuple[str, str]]:
        nonlocal gated
        digest, gated = _assess_unit_hash(
            engine, pack, criterion, entity_id, n, k, embedding_model, rerank_model,
            neighbours=neighbours, staged=staged, brief=brief, batch=batch,
            gate_confidence=gate_confidence, calibrate_weak=calibrate_weak,
            gate_own_service=gate_own_service, calibrate_weak_skip=calibrate_weak_skip,
            gate_ceiling=gate_ceiling, subject_match=subject_match,
            conjunct_cap=conjunct_cap, quote_vote=quote_vote, temperature=temperature,
            partial_support=partial_support, entity_identity=entity_identity,
            extractor_model=llm.model, verifier_model=verify_llm.model,
            default_models=default_models, named_extractor=named_extractor,
        )  # fmt: skip
        if gated is not None and gated.deferred:
            return
        digest = _owed_assess_hash(
            engine, pack, key, digest, entity_id, criterion.id, gated,
            lambda at: _assess_unit_hash(
                engine, pack, criterion, entity_id, n, k, embedding_model, rerank_model,
                neighbours=neighbours, staged=staged, brief=brief, batch=batch,
                gate_confidence=gate_confidence, calibrate_weak=calibrate_weak,
                gate_own_service=gate_own_service, calibrate_weak_skip=calibrate_weak_skip,
                gate_ceiling=gate_ceiling, subject_match=subject_match,
                conjunct_cap=conjunct_cap, quote_vote=quote_vote, temperature=temperature,
                partial_support=partial_support, entity_identity=entity_identity,
                before_sd04=at,
                extractor_model=llm.model, verifier_model=verify_llm.model,
                default_models=default_models, named_extractor=named_extractor,
            )[0],
            carry_evidence=carry_evidence,
        )  # fmt: skip
        yield key, digest

    def retrieve() -> list[Any]:
        return _assess_retrieve(
            engine, criterion, entity_id, n, k, embedder, embedding_model, reranker
        )

    def handle_staged() -> _AssessOutcome:
        chunks: list[Any] = []
        if gated.reason is not None:
            result = assess_staged.gated_outcome(gated.reason)
        elif batch:
            if isinstance(batched, BaseException):
                raise batched
            if batched is None:
                raise AssessError(f"no batched outcome for criterion {criterion.id}")
            result = batched
            chunks = list(result.chunks)
        else:
            first = _first_evidence(engine, gated, entity_id, criterion.id, carry_evidence)
            chunks = assess_staged.order_evidence(first, retrieve())
            result = assess_staged.assess_staged(
                llm,
                verify_llm,
                pack.rubric,
                criterion,
                chunks,
                brief,
                gated.items,
                run_id=run_id,
                headings=chunk_labels(engine, [cid for cid, _ in chunks]),
                calibrate_weak=calibrate_weak,
                calibrate_weak_skip=calibrate_weak_skip,
                subject_match=subject_match,
                partial_support=partial_support,
                conjunct_cap=conjunct_cap,
                quote_vote=quote_vote,
                identity=_entity_identity(engine, entity_id) if entity_identity else None,
            )
        if gated.ceiling is not None:  # CV-10 --gate-ceiling: cap and keep the gate reason
            result = assess_staged.apply_ceiling(pack.rubric, result, gated.ceiling)
        # AS-20/AS-21: the pack's omission count rides on the extraction to output and store
        shown = dataclasses.replace(result.extraction, omitted=result.omitted)
        assessment_id = _record_staged(
            engine,
            result.attribution,
            entity_id=entity_id,
            criterion_id=criterion.id,
            extraction=shown,
            route=result.route,
            rubric_version=pack.scope.version,
            extractor_model=llm.model,
            verifier_model=verify_llm.model,
            run_id=run_id,
            retrieved_chunk_ids=[chunk_id for chunk_id, _ in chunks],
            evidence_sources=chunk_sources(
                engine,
                [q.chunk_id for q in result.extraction.quotes],
                pack.scope.formal_documents,
            ),
            pipeline=PIPELINE_STAGED,
            abstain_reason=result.abstain_reason,
            entity_brief_id=None if brief is None else brief.id,
            basis=BASIS_STATED,
            precap_status=result.precap_status,
            cap_reason=result.cap_reason,
            own_abstain_reason=result.own_abstain_reason,
            vote_statuses=result.votes,
            criterion_sha256=criterion.canonical_sha256(),
        )
        return (chunks, shown, result.route, assessment_id, result.subject)

    def handle(_key: str) -> None:
        nonlocal outcome
        if staged:
            try:
                outcome = handle_staged()
            except (AssessError, LlmError, EmbeddingError) as exc:
                typer.echo(f"error {type(exc).__name__}: {exc}", err=True)
                raise _AssessUnitFailed(str(exc)) from exc
            return
        try:
            chunks = retrieve()
            ids = [chunk_id for chunk_id, _ in chunks]
            headings = chunk_labels(engine, ids)
            context = chunk_neighbours(engine, ids) if neighbours else None
            extraction = extract_criterion(
                llm,
                pack.rubric,
                criterion,
                chunks,
                run_id=run_id,
                headings=headings,
                neighbours=context,
            )
            verification = verify_extraction(
                verify_llm,
                pack.rubric,
                criterion,
                chunks,
                extraction,
                run_id=run_id,
                headings=headings,
                neighbours=context,
            )
            routed = route(extraction, verification)
            assessment_id = record_assessment(
                engine,
                entity_id=entity_id,
                criterion_id=criterion.id,
                extraction=extraction,
                route=routed,
                rubric_version=pack.scope.version,
                extractor_model=llm.model,
                verifier_model=verify_llm.model,
                run_id=run_id,
                retrieved_chunk_ids=[chunk_id for chunk_id, _ in chunks],
                evidence_sources=chunk_sources(
                    engine, [q.chunk_id for q in extraction.quotes], pack.scope.formal_documents
                ),
                basis=BASIS_STATED,
                criterion_sha256=criterion.canonical_sha256(),
            )
        except (AssessError, LlmError, EmbeddingError) as exc:
            typer.echo(f"error {type(exc).__name__}: {exc}", err=True)
            raise _AssessUnitFailed(str(exc)) from exc
        outcome = (chunks, extraction, routed, assessment_id, None)

    summary = StageRunner(engine).run("assess", units(), handle, run_id=run_id, catch=())
    if gated is not None and gated.deferred:
        raise _AssessUnitDeferred
    return None if summary.skipped else outcome


def _entity_identity(engine: Engine, entity_id: int) -> assess_staged.EntityIdentity:
    """ES-01: the entity's name and primary domain for ``--entity-identity``."""
    with Session(engine) as session:
        entity = session.get(Entity, entity_id)
        if entity is None:
            raise AssessError(f"entity {entity_id} not found")
        return assess_staged.EntityIdentity(entity.name, entity.primary_domain)


def _record_staged(engine: Engine, attribution: str | None, **kw: Any) -> int:
    """Store a staged outcome; a group-attributed one (ES-01, round 527 ruling) is written via
    :func:`core.inference_store.record_inferred` with basis ``inferred``: the unit inherits a
    group statement, one premise per quote, ceiling one step below the lowest premise (so at most
    ``medium``, D-016)."""
    if attribution != assess_staged.ATTRIBUTION_GROUP:
        return record_assessment(engine, **kw)
    sources = kw.get("evidence_sources") or {}
    premises = []
    for quote in kw["extraction"].quotes:
        tier, kind = sources.get(quote.chunk_id, (None, None))
        premises.append(
            Premise(
                "group_statement",
                tier or "marketing_page",
                source_ref=f"chunk:{quote.chunk_id}",
                page_kind=kind,
            )
        )
    kw["basis"] = None
    with Session(engine) as session, session.begin():
        value_id, _ = record_inferred(
            session,
            "assessment",
            lambda basis: write_assessment(session, **{**kw, "basis": basis}),
            rule_or_model=assess_staged.GROUP_INHERIT_RULE,
            version=assess_staged.ENTITY_IDENTITY_VERSION,
            premises=premises,
            run_id=kw.get("run_id"),
        )
    return value_id


def _with_texts_present(engine: Engine, ids: list[int]) -> list[tuple[int, str]]:
    """``(id, text)`` for the stored chunks among ``ids``, in ``ids`` order (CV-07)."""
    if not ids:
        return []
    with Session(engine) as session:
        rows = session.execute(select(ChunkRow.id, ChunkRow.text).where(ChunkRow.id.in_(ids)))
        texts = {row.id: row.text for row in rows}
    return [(cid, texts[cid]) for cid in ids if cid in texts]


def _first_evidence(
    engine: Engine, gated: Any, entity_id: int, criterion_id: str, carry_evidence: bool
) -> list[tuple[int, str]]:
    """The chunks shown before the retrieved ones: those of the gated items, then with
    ``--carry-evidence`` those of the last quoted answer (RETR-735)."""
    first = _with_texts_present(engine, assess_staged.item_chunk_ids(gated.items))
    return first + carried_evidence(engine, entity_id, criterion_id) if carry_evidence else first


def _owed_assess_hash(
    engine: Engine,
    pack: ScopePack,
    key: str,
    input_hash: str,
    entity_id: int,
    criterion_id: str,
    gated: Any,
    hash_at: Callable[[datetime], str],
    *,
    carry_evidence: bool = False,
) -> str:
    """The hash under which the assess unit ``key`` runs or is skipped, from today's ``input_hash``.

    Applies :func:`_reopen_reverted_unit` (SD-04) and :func:`_done_before_sd04` (SD-07).

    With ``carry_evidence`` (RETR-735) a pair that would be skipped, but is silent without having
    been shown a carried passage (:func:`core.assess_staged.lost_passage`), gets another hash, so
    it is asked once more. While that run is the pair's last one it stands for ``input_hash``,
    whatever it answered: the pair is not asked again. A pair that is owed anyway keeps its hash;
    it is shown the passage in that run.
    """
    relabelled = functools.partial(
        _assessment_labels_changed, engine, pack, entity_id, criterion_id
    )
    payload = json.dumps([input_hash, "carry_evidence", assess_staged.CARRY_EVIDENCE_VERSION])
    again = hashlib.sha256(payload.encode()).hexdigest()
    if carry_evidence and _last_done_hash(engine, key) == again and not relabelled():
        return again
    _reopen_reverted_unit(engine, "assess", key, input_hash, entity_id, pack, relabelled=relabelled)
    digest = _done_before_sd04(
        engine, key, input_hash, entity_id, hash_at,
        relabelled=relabelled, formal_terms=pack.scope.formal_documents,
    )  # fmt: skip
    if not carry_evidence or gated is None or gated.reason is not None:
        return digest
    if not _unit_done(engine, "assess", key, digest):
        return digest
    items = _with_texts_present(engine, assess_staged.item_chunk_ids(gated.items))
    if not assess_staged.lost_passage(engine, entity_id, criterion_id, items):
        return digest
    # Done before, but a later run without the flag lost the passage again.
    with Session(engine) as session, session.begin():
        session.execute(
            update(WorkUnit)
            .where(
                WorkUnit.stage == "assess",
                WorkUnit.unit_key == key,
                WorkUnit.input_hash == again,
                WorkUnit.status == DONE,
            )
            .values(status=PENDING)
        )
    return again


def _last_done_hash(engine: Engine, key: str) -> str | None:
    """The input hash of the assess unit last done for ``key`` (RETR-735)."""
    with Session(engine) as session:
        return session.scalar(
            select(WorkUnit.input_hash)
            .where(WorkUnit.stage == "assess", WorkUnit.unit_key == key, WorkUnit.status == DONE)
            .order_by(WorkUnit.updated_at.desc(), WorkUnit.id.desc())
            .limit(1)
        )


def _applicable_criteria(pack: ScopePack, segments: Collection[str]) -> list[Criterion]:
    """The criteria that apply to an entity in ``segments``, in rubric order (GAPS-782).

    The rule is that of the scores (:func:`core.aggregate.criterion_applies`). Without a segment
    that the pack knows, every criterion: nothing is left out on a missing or outdated verdict.
    """
    known = {s.id for s in pack.scope.segments}.intersection(segments)
    return [
        c
        for t in pack.rubric.topics
        for c in t.criteria
        if not known or criterion_applies(t, c, known)
    ]


def _not_applicable(pack: ScopePack, segments: Collection[str]) -> int:
    """How many criteria :func:`_applicable_criteria` leaves out."""
    return sum(len(t.criteria) for t in pack.rubric.topics) - len(
        _applicable_criteria(pack, segments)
    )


def _left_out(count: int) -> str:
    """`` not_applicable N`` for a count line, empty when nothing was left out (GAPS-782)."""
    return f" not_applicable {count}" if count else ""


def _refuse_not_applicable(
    engine: Engine, pack: ScopePack, criterion_id: str, entity_id: int
) -> None:
    """Exit 2 when ``--applicable-only`` contradicts the named ``--criterion``.

    Refused rather than asked with a notice: the answer would cost a paid call and the scores leave
    it out, and leaving out the option is how to ask for it anyway. Only the scores do: the mosaic
    marks a cell as not applicable only when no answer is stored, so an answer stored earlier stays
    visible in mosaic, export and topic map, and is not refreshed with the option.
    """
    segments = latest_screen_segments(engine, entity_id) or ()
    if any(c.id == criterion_id for c in _applicable_criteria(pack, segments)):
        return
    typer.echo(
        f"error: criterion {criterion_id} does not apply to entity {entity_id}"
        f" (segments: {_comma(segments)}); leave out --applicable-only to ask it anyway",
        err=True,
    )
    raise typer.Exit(2)


def _plan_applicable(
    settings: Settings,
    pack: ScopePack,
    entity_id: int | None,
    criterion_id: str | None,
    all_entities: bool,
    limit: int | None,
    status: str | None,
) -> None:
    """``assess --applicable-only --dry-run``: count what would be asked and left out, read-only.

    ``criteria`` includes answers that are already done; a run skips those.
    """
    if entity_id is None and not all_entities:
        typer.echo("applicable-only: not counted; needs --entity or --all")
        return
    engine = _open_engine_unchanged(settings)
    try:
        if entity_id is not None and criterion_id is not None:
            _refuse_not_applicable(engine, pack, criterion_id, entity_id)
            typer.echo("applicable-only: entities 1 criteria 1 not_applicable 0")
            return
        id_pages: Iterable[list[int]] = (
            [[entity_id]]
            if entity_id is not None
            else ([b.entity_id for b in page] for page in _iter_brief_pages(engine, status))
        )
        entities = asked = left_out = 0
        for ids in id_pages:
            segments = latest_screen_segments_many(engine, ids)
            for eid in ids:
                if limit is not None and entities >= limit:
                    break
                if all_entities and not _has_chunks(engine, eid):
                    continue
                entities += 1
                asked += len(_applicable_criteria(pack, segments.get(eid, ())))
                left_out += _not_applicable(pack, segments.get(eid, ()))
            if limit is not None and entities >= limit:
                break
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    finally:
        engine.dispose()
    typer.echo(f"applicable-only: entities {entities} criteria {asked} not_applicable {left_out}")


def _assess_batch_owed(
    engine: Engine,
    pack: ScopePack,
    entity_id: int,
    n: int,
    k: int,
    embedding_model: str | None,
    rerank_model: str | None,
    *,
    carry_evidence: bool = False,
    segments: Collection[str] = (),
    **hash_kw: Any,
) -> list[tuple[Any, Any]]:
    """``(criterion, gate result)`` of each criterion of the entity whose batch unit is not done.

    Deferred criteria (stale brief, ASSESS-719) are left out: this run does not do them. So are
    those that do not apply to ``segments`` (:func:`_applicable_criteria`; none given: all apply).
    No model call. ``hash_kw``: the other arguments of :func:`_assess_unit_hash`.
    """
    owed: list[tuple[Any, Any]] = []
    for criterion in _applicable_criteria(pack, segments):
        digest, gated = _assess_unit_hash(
            engine, pack, criterion, entity_id, n, k, embedding_model, rerank_model,
            staged=True, batch=True, **hash_kw,
        )  # fmt: skip
        if gated.deferred:
            continue
        key = f"{entity_id}:{criterion.id}"
        digest = _owed_assess_hash(
            engine, pack, key, digest, entity_id, criterion.id, gated,
            functools.partial(
                lambda c, at: _assess_unit_hash(
                    engine, pack, c, entity_id, n, k, embedding_model, rerank_model,
                    staged=True, batch=True, before_sd04=at, **hash_kw,
                )[0],
                criterion,
            ),
            carry_evidence=carry_evidence,
        )  # fmt: skip
        if not _unit_done(engine, "assess", key, digest):
            owed.append((criterion, gated))
    return owed


def _run_assess_batch(
    engine: Engine,
    run_id: int,
    pack: ScopePack,
    entity_id: int,
    n: int,
    k: int,
    *,
    llm: Any,
    verify_llm: Any,
    embedder: Any,
    embedding_model: str | None,
    reranker: Any,
    rerank_model: str | None,
    brief: Any,
    gate_confidence: str = assess_staged.GATE_CONFIDENCE_DEFAULT,
    calibrate_weak: bool = False,
    gate_own_service: bool = False,
    calibrate_weak_skip: tuple[str, ...] = (),
    gate_ceiling: bool = False,
    subject_match: bool = False,
    conjunct_cap: bool = False,
    quote_vote: int = 1,
    temperature: float | None = None,
    partial_support: bool = False,
    entity_identity: bool = False,
    carry_evidence: bool = False,
    default_models: tuple[str, str] | None = None,
    named_extractor: str | None = None,
    segments: Collection[str] = (),
) -> tuple[int, int, int, list[str]]:
    """``assess --staged --batch``: every criterion of one entity; the gated-in, uncached ones go
    through one :func:`core.assess_staged.assess_staged_batch` (split by its size cap).

    Gated-out criteria are stored with their abstain reason and no call; units already ``done``
    for their (batch) hash are skipped. Prints ``criterion ID skipped|failed``, ``criterion ID
    deferred: ...`` (stale brief, ASSESS-719: nothing asked or stored, not failed) or ``criterion ID
    status S route KIND assessment N omitted N`` per criterion, with ``moved N`` when N quotes were
    stored with another section than the cited one (COREQ-783), then ``skipped N``, with
    ``deferred M`` when M > 0. Returns ``(failed, adjudicated, deferred, not_done)``: the
    failed-unit count, the count of stored outcomes whose checks failed or that route
    ``adjudicate``, the count of deferred criteria, and the ids of the criteria the spend cap left
    undone; a batch ``AssessError``/``LlmError``/``EmbeddingError`` fails every gated-in unit.

    With ``segments`` (GAPS-782) the criteria that do not apply to them get no unit and no line;
    ``not_applicable N`` on the last line counts them. Their stored answers stay.

    CAP-701: after ``LlmBudgetExceeded`` the outcomes finished before it are stored, and so are
    the gated-out criteria. The others are ``not_done``: no unit, no line, not failed.
    """
    hash_kw: dict[str, Any] = dict(
        brief=brief, gate_confidence=gate_confidence, calibrate_weak=calibrate_weak,
        gate_own_service=gate_own_service, calibrate_weak_skip=calibrate_weak_skip,
        gate_ceiling=gate_ceiling, subject_match=subject_match, conjunct_cap=conjunct_cap,
        quote_vote=quote_vote, temperature=temperature, partial_support=partial_support,
        entity_identity=entity_identity, default_models=default_models,
        named_extractor=named_extractor,
    )  # fmt: skip
    criteria = _applicable_criteria(pack, segments)
    owed = _assess_batch_owed(
        engine, pack, entity_id, n, k, embedding_model, rerank_model, carry_evidence=carry_evidence,
        segments=segments, extractor_model=llm.model, verifier_model=verify_llm.model, **hash_kw,
    )  # fmt: skip
    todo = [(criterion, gated) for criterion, gated in owed if gated.reason is None]
    not_done: list[str] = []
    results: dict[str, Any] = {}
    error: BaseException | None = None
    try:
        units: list[assess_staged.BatchUnit] = []
        for criterion, gated in todo:
            first = _first_evidence(engine, gated, entity_id, criterion.id, carry_evidence)
            retrieved = _assess_retrieve(
                engine, criterion, entity_id, n, k, embedder, embedding_model, reranker
            )
            ordered = assess_staged.order_evidence(first, retrieved)
            units.append(assess_staged.BatchUnit(criterion, tuple(ordered), gated.items))
        if units:
            all_ids = [cid for u in units for cid, _ in u.chunks]
            assess_staged.assess_staged_batch(
                llm, verify_llm, pack.rubric, units, brief, run_id=run_id,
                headings=chunk_labels(engine, all_ids), calibrate_weak=calibrate_weak,
                calibrate_weak_skip=calibrate_weak_skip, subject_match=subject_match,
                partial_support=partial_support,
                conjunct_cap=conjunct_cap, quote_vote=quote_vote,
                identity=_entity_identity(engine, entity_id) if entity_identity else None,
                finished=results,
            )  # fmt: skip
    except _AssessUnitFailed as exc:
        error = exc
    except LlmBudgetExceeded:
        not_done = [criterion.id for criterion, _ in todo if criterion.id not in results]
    except (AssessError, LlmError, EmbeddingError) as exc:
        typer.echo(f"error {type(exc).__name__}: {exc}", err=True)
        error = AssessError(f"batch failed: {type(exc).__name__}")
    failed = skipped = adjudicated = deferred = 0
    for criterion in criteria:
        if criterion.id in not_done:
            continue
        try:
            outcome = _run_assess_unit(
                engine, run_id, pack, criterion, entity_id, n, k, llm=llm,
                verify_llm=verify_llm, embedder=embedder, embedding_model=embedding_model,
                reranker=reranker, rerank_model=rerank_model, staged=True, brief=brief,
                batch=True, batched=error if error is not None else results.get(criterion.id),
                gate_confidence=gate_confidence, calibrate_weak=calibrate_weak,
                gate_own_service=gate_own_service, calibrate_weak_skip=calibrate_weak_skip,
            gate_ceiling=gate_ceiling, subject_match=subject_match, conjunct_cap=conjunct_cap,
                quote_vote=quote_vote, temperature=temperature,
                partial_support=partial_support, entity_identity=entity_identity,
                carry_evidence=carry_evidence, default_models=default_models,
                named_extractor=named_extractor,
            )  # fmt: skip
        except _AssessUnitFailed:
            failed += 1
            typer.echo(f"criterion {criterion.id} failed")
            continue
        except _AssessUnitDeferred:
            deferred += 1
            typer.echo(f"criterion {criterion.id} {_ASSESS_DEFERRED}")
            continue
        if outcome is None:
            skipped += 1
            typer.echo(f"criterion {criterion.id} skipped")
            continue
        _, extraction, routed, assessment_id, _ = outcome
        if not extraction.checks_passed or routed.kind == "adjudicate":
            adjudicated += 1
        typer.echo(
            f"criterion {criterion.id} status {extraction.status} route {routed.kind} "
            f"assessment {assessment_id} omitted {extraction.omitted}"
            + (f" moved {moved}" if (moved := moved_count(extraction.quotes)) else "")
        )
    typer.echo(
        f"skipped {skipped}"
        + _deferred(deferred)
        + _left_out(_not_applicable(pack, segments))
        + _left(not_done)
    )
    return failed, adjudicated, deferred, not_done


def _deferred(count: int) -> str:
    """`` deferred N`` for a count line, empty when nothing was deferred (ASSESS-719)."""
    return f" deferred {count}" if count else ""


ASSESS_ALL_PAGE = 500  # entity ids per briefs page in ``assess --all`` (CV-07-ALL)
# Arguments of :func:`_run_assess_batch` that are not part of a unit's input hash.
_NOT_HASHED = frozenset({"llm", "verify_llm", "embedder", "reranker"})


def _has_chunks(engine: Engine, entity_id: int) -> bool:
    """Whether ``entity_id`` has any stored chunk (one indexed EXISTS query; CV-07-ALL)."""
    stmt = select(
        select(ChunkRow.id)
        .join(SnapshotRow, ChunkRow.snapshot_id == SnapshotRow.id)
        .where(SnapshotRow.entity_id == entity_id, present_chunk())
        .exists()
    )
    with engine.connect() as conn:
        return bool(conn.execute(stmt).scalar())


def _iter_brief_pages(engine: Engine, status: str | None = None) -> Iterator[list[Any]]:
    """Current briefs in entity-id order, one page of :data:`ASSESS_ALL_PAGE` entities at a time.

    Each page is read through :func:`core.brief_store.current_briefs` and fully consumed before
    it is yielded, so no read cursor stays open while the caller writes (CV-07-ALL). With
    ``status``, only unmerged entities with that status, filtered in the page query (STATUS-778).
    """
    last = 0
    while True:
        stmt = select(EntityBriefRow.entity_id).where(EntityBriefRow.entity_id > last)
        if status is not None:
            stmt = stmt.where(EntityBriefRow.entity_id.in_(entity_ids_with_status(status)))
        stmt = stmt.distinct().order_by(EntityBriefRow.entity_id).limit(ASSESS_ALL_PAGE)
        with Session(engine) as session:
            ids = list(session.scalars(stmt))
        if not ids:
            return
        yield list(current_briefs(engine, ids))
        last = ids[-1]


def _run_assess_all(
    engine: Engine,
    run_id: int,
    pack: ScopePack,
    n: int,
    k: int,
    limit: int | None,
    status: str | None = None,
    applicable_only: bool = False,
    **kw: Any,
) -> tuple[int, int, list[int]]:
    """``assess --staged --batch --all``: :func:`_run_assess_batch` per entity with a current
    brief, streamed in entity-id order inside one run (CV-07-ALL).

    An entity with a brief but no stored chunk prints ``entity ID skipped no-chunks``; entities
    without a brief are not visited, but their count prints last as ``entities without brief N``
    (omitted when N is 0). Per entity prints ``entity ID criteria N failed F
    adjudicated A``, at the end ``entities N failed F adjudicated A``, both with ``deferred D``
    when criteria were deferred (stale brief, ASSESS-719); ``limit`` caps the entities processed.
    Returns the summed ``(failed, adjudicated)`` and ``not_done``. ``status`` (STATUS-778) narrows
    all of this, the ``without brief`` count included, to the unmerged entities with that status,
    before ``limit``. ``applicable_only`` (GAPS-782) leaves out the criteria that do not apply to
    the entity's latest screened segments (one query per page): ``criteria N`` then counts the
    others, and both lines get ``not_applicable N`` when there are any.

    CAP-701: a cap stop in one entity ends the assessing. The later entities are only read, without
    a model call or an output line, to count what this run would still have done: ``not_done`` has
    the entity id once per criterion left undone.
    """
    visited = done = failed = adjudicated = deferred = left_out = 0
    not_done: list[int] = []
    owed_kw = {key: v for key, v in kw.items() if key not in _NOT_HASHED}
    models = {"extractor_model": kw["llm"].model, "verifier_model": kw["verify_llm"].model}
    for page in _iter_brief_pages(engine, status):
        page_segments = (
            latest_screen_segments_many(engine, [b.entity_id for b in page])
            if applicable_only
            else {}
        )
        for brief in page:
            if limit is not None and visited >= limit:
                break
            if not _has_chunks(engine, brief.entity_id):
                typer.echo(f"entity {brief.entity_id} skipped no-chunks")
                continue
            visited += 1
            segments = page_segments.get(brief.entity_id, ())
            if not_done:
                owed = _assess_batch_owed(
                    engine, pack, brief.entity_id, n, k, brief=brief, segments=segments,
                    **owed_kw, **models,
                )  # fmt: skip
                not_done.extend([brief.entity_id] * len(owed))
                continue
            f, a, d, left = _run_assess_batch(
                engine, run_id, pack, brief.entity_id, n, k, brief=brief, segments=segments, **kw
            )
            done, failed, adjudicated = done + 1, failed + f, adjudicated + a
            deferred += d
            out = _not_applicable(pack, segments)
            left_out += out
            typer.echo(
                f"entity {brief.entity_id} criteria {len(_applicable_criteria(pack, segments))}"
                f" failed {f} adjudicated {a}" + _deferred(d) + _left_out(out) + _left(left)
            )
            not_done.extend([brief.entity_id] * len(left))
        if limit is not None and visited >= limit:
            break
    typer.echo(
        f"entities {done} failed {failed} adjudicated {adjudicated}"
        + _deferred(deferred)
        + _left_out(left_out)
        + _left(not_done)
    )
    no_brief = _count_entities_without_brief(engine, status)
    if no_brief:
        typer.echo(f"entities without brief {no_brief}")
    return failed, adjudicated, not_done


def _count_entities_without_brief(engine: Engine, status: str | None = None) -> int:
    """Entities with no ``entity_brief`` row (one COUNT query; CV-07-ALL residual), of ``status``
    when set (STATUS-778)."""
    has_brief = select(EntityBriefRow.entity_id).where(EntityBriefRow.entity_id == Entity.id)
    stmt = select(func.count()).select_from(Entity).where(~has_brief.exists(), not_merged_entity())
    if status is not None:
        stmt = stmt.where(Entity.status == status)
    with engine.connect() as conn:
        return int(conn.execute(stmt).scalar_one())


_ASSESS_CONTINUE = (
    "the same command skips the criteria already done and runs the rest, paying again for an"
    " answer the stop left half-checked"
)


def run_assess(
    scope: Path,
    entity_id: int | None,
    criterion_id: str | None,
    n: int,
    k: int,
    dry_run: bool,
    embedding_model: str | None = None,
    rerank_model: str | None = None,
    neighbours: bool = False,
    staged: bool = False,
    batch: bool = False,
    cloud: bool = False,
    gate_confidence: str | None = None,
    calibrate_weak: bool = False,
    gate_own_service: bool = False,
    calibrate_weak_skip: tuple[str, ...] = (),
    gate_ceiling: bool = False,
    subject_match: bool = False,
    conjunct_cap: bool = False,
    quote_vote: int = 1,
    all_entities: bool = False,
    limit: int | None = None,
    temperature: float | None = None,
    partial_support: bool = False,
    entity_identity: bool = False,
    carry_evidence: bool = False,
    extractor_model: bool = False,
    status: str | None = None,
    applicable_only: bool = False,
) -> None:
    """Retrieve evidence and run the extractor for one entity × criterion inside an ``assess`` run.

    Prints ``status S checks pass|fail chunks N``, one ``quote ...`` line per quote, one
    ``failure ...`` line per failed check and ``rationale ...``. Exits 0 when checks pass, 1 when
    they fail or on ``AssessError``/``LlmError`` (run ``failed``), 2 on bad input or setup.
    Then runs the verifier (``_make_verify_llm``, ``verifier_model``; no call when silent) and
    :func:`core.verify.route`, printing ``route KIND confidence C|- reason R``; ``adjudicate``
    exits 1. Every reached outcome (accept, adjudicate or silent) appends one ``assessment`` row
    plus one ``evidence`` row per quote through :func:`core.assessment_store.record_assessment`
    before the run closes ``finished``, and prints ``assessment ID`` after the route line.
    ``AssessError``/``LlmError``/``EmbeddingError`` and setup errors write no assessment row.
    With ``embedding_model`` set (AS-07), an Embedder is built via :func:`_make_embedder` before
    the run row opens (``ValueError`` exits 2, no run row) and retrieval is hybrid with that
    stored model; ``EmbeddingError`` closes the run ``failed`` and exits 1.
    With ``rerank_model`` set (AS-09), a Reranker is built via :func:`_make_reranker` the same way
    and reranks the top-``k`` pool to ``n``; ``EmbeddingError`` or an out-of-range hit
    ``ValueError`` closes the run ``failed`` and exits 1.
    With ``neighbours`` (EQ-03 rank 4) the extractor prompt shows each packed chunk's
    same-snapshot previous/next chunk as context that cannot be quoted; the verifier prompt
    shows the same context.
    RT-01: the body runs as one StageRunner unit (:func:`_run_assess_unit`); an unchanged pair
    already ``done`` prints ``skipped 1``, exits 0 and closes the run ``finished``.
    ASSESS-719: so does a pair whose required offering is missing from a stale brief, printing
    ``deferred: ... 1``; it has no unit and no answer row, and the earlier answer stays the latest.
    CV-07: ``staged`` runs step 7c (gate, conditioned prompt, blind criterion verifier) and stores
    ``pipeline = staged`` with ``abstain_reason`` and ``entity_brief_id``. An entity with stored
    chunks but no entity brief exits 2 before any run row (run ``landscape understand`` first);
    an entity with no chunks is recorded ``silent`` with ``no_pages``. ``--neighbours`` is not
    combined with ``--staged`` (exit 2).
    ``batch`` (CV-07 batched criteria) needs ``--staged`` and ``--entity`` and no ``--criterion``
    (exit 2 otherwise) and runs :func:`_run_assess_batch` over every rubric criterion. It exits 1
    after all criteria when any unit failed (run ``failed``) or any outcome stored by this run
    failed its checks or routes ``adjudicate`` (run ``finished``, as for one criterion); skipped
    units do not count.
    ``cloud`` (CV-10 eval runs) builds extractor and verifier on the cloud model instead of the
    local gateway; the unit hash does not include the backend (as for the model today).
    ``gate_confidence`` (CV-14, ``medium`` only; ``low`` was removed after the §8.7 rerun) needs
    ``--staged`` (exit 2 otherwise); ``medium`` is the default and leaves the hash unchanged.
    ``calibrate_weak`` (CV-10, opt-in) needs ``--staged`` (exit 2 otherwise) and appends
    :data:`core.assess_staged.CALIBRATE_WEAK` to the extractor prompt (single and batch) and
    :data:`core.assess_staged.CALIBRATE_WEAK_VERSION` to the unit hash; off leaves both unchanged.
    ``calibrate_weak_skip`` (CV-10) needs ``--calibrate-weak`` (exit 2 otherwise): those criteria
    get no CALIBRATE_WEAK text; the hash covers the list only when set. ``gate_own_service``
    (CV-10) needs ``--staged``: the gate accepts own-service-marked offerings (stored markers).
    ``gate_ceiling`` (CV-10 Proposal 1, opt-in; removed or made default at CV-11) needs
    ``--staged``: a soft gate failure (:func:`core.assess_staged.gate_ceiling`: the required
    offering is listed, but weak or only mentioned) runs the extractor and the stored status is
    capped, keeping the gate reason; an offering not listed closes the question (ASSESS-721).
    ``subject_match`` (CV-10 Proposal 2, opt-in; same lifecycle) needs ``--staged`` and is not
    combined with ``--calibrate-weak`` (exit 2): the extractor returns ``subject_match`` and
    ``adjacent``/``none`` is stored silent (``subject_not_direct``). ``conjunct_cap`` (CV-10 r288,
    opt-in; same lifecycle) needs ``--staged``: for a criterion with ``partial_cap`` the verifier
    also reports coverage and a ``partial`` answer caps the status
    (:func:`core.assess_staged.conjunct_capped`).
    ``quote_vote`` N (CV-10 r288; same lifecycle) needs ``--staged`` when N != 1: N extractor
    samples (with ``--batch``: N calls per batch, SA-09), majority status (ties lower;
    :func:`core.assess_staged.vote`).
    Each adds its version to the unit hash only when set.
    ``all_entities`` (CV-07-ALL) needs ``--staged --batch`` without ``--entity`` or
    ``--criterion`` (exit 2, no run row) and runs :func:`_run_assess_all` in one run: exit 1
    after every entity when any unit failed (run ``failed``) or any outcome is adjudicated (run
    ``finished``). ``limit`` (>= 1) needs ``--all`` and caps the entities processed.
    ``status`` (STATUS-778) needs ``--all`` (exit 2) and visits only the unmerged entities with
    that screening status; it is not in the unit hash.
    ``temperature`` (CV-10-DT, 0.0..1.0, opt-in) is sent by the extractor and verifier LLMs
    (local and ``--cloud``); unset sends none. It joins the unit hash only when set.
    ``carry_evidence`` (RETR-735, opt-in) needs ``--staged`` (exit 2 otherwise): the current chunks
    with the quotes of the pair's last quoted answer (:func:`core.retrieve.carried_evidence`) are
    shown after the gated items' chunks, in addition to ``n``, and a silent pair that was not shown
    them is asked once more (:func:`_owed_assess_hash`). It becomes the default after a paid run
    shows regained answers that the judge confirms, else it is removed.
    ``extractor_model`` (``--extractor-model``, ASSESS-753, opt-in) routes the extractor through
    :func:`core.model_routing.resolve` (``DM_EXTRACTOR_MODEL``, else ``DM_CLOUD_LLM_MODEL``) and
    :func:`build_named_llm` priced by ``DM_MODEL_RATES``, preflighted via :func:`_preflight_named`
    before opening the assess run. Mutually exclusive with ``--cloud`` and ``--temperature``;
    requires ``DM_LLM_BUDGET_USD > 0`` and positive ``DM_MODEL_RATES``; joins the unit hash as
    ``provider/model`` only when set.
    ``applicable_only`` (GAPS-782, opt-in) leaves out the criteria that do not apply to the
    entity's latest screened segments (:func:`_applicable_criteria`) and counts them; a named
    ``criterion_id`` that does not apply exits 2 without a run row. With ``dry_run`` it counts from
    the store, read-only. It is not in the unit hash and no stored answer is removed. It becomes the
    default, and the option goes, once the planner has checked with the dry run and the export of
    each pack in use that no published cell belongs to a criterion that does not apply.
    The extractor and the verifier share one spend counter on every path (LB-04): once their
    billed calls, failed ones included, reach ``DM_LLM_BUDGET_USD``, neither makes another call.
    With ``batch`` the run then stops, says on one stderr line what is not done and exits 1 (run
    ``failed``, CAP-701); a single criterion fails.
    """
    _check_all_status(status, all_entities)
    if cloud and extractor_model:
        typer.echo("error: --extractor-model is not combined with --cloud", err=True)
        raise typer.Exit(2)
    if extractor_model and temperature is not None:
        typer.echo("error: --temperature is not supported with --extractor-model", err=True)
        raise typer.Exit(2)
    if cloud and temperature is not None:  # CV-10-DT r322: cloud model returns HTTP 400
        typer.echo(
            "error: --temperature is local-only; the cloud model rejects sampling parameters",
            err=True,
        )
        raise typer.Exit(2)
    settings = _load(scope)
    if dry_run:
        _print_plan("assess", scope, None, None, settings)
        if applicable_only:
            plan_pack = _load_pack_or_exit(scope)
            if criterion_id and _find_criterion(plan_pack.rubric, criterion_id) is None:
                typer.echo(f"error: unknown criterion {criterion_id}", err=True)
                raise typer.Exit(2)
            _plan_applicable(
                settings, plan_pack, entity_id, criterion_id, all_entities, limit, status
            )
        return
    if gate_confidence is not None and not staged:
        typer.echo("error: --gate-confidence needs --staged", err=True)
        raise typer.Exit(2)
    if calibrate_weak and not staged:
        typer.echo("error: --calibrate-weak needs --staged", err=True)
        raise typer.Exit(2)
    if partial_support and not staged:  # BO-13
        typer.echo("error: --partial-support needs --staged", err=True)
        raise typer.Exit(2)
    if entity_identity and not staged:  # ES-01
        typer.echo("error: --entity-identity needs --staged", err=True)
        raise typer.Exit(2)
    if carry_evidence and not staged:  # RETR-735
        typer.echo("error: --carry-evidence needs --staged", err=True)
        raise typer.Exit(2)
    if calibrate_weak_skip and not calibrate_weak:
        typer.echo("error: --calibrate-weak-skip needs --calibrate-weak", err=True)
        raise typer.Exit(2)
    if gate_own_service and not staged:
        typer.echo("error: --gate-own-service needs --staged", err=True)
        raise typer.Exit(2)
    if gate_ceiling and not staged:
        typer.echo("error: --gate-ceiling needs --staged", err=True)
        raise typer.Exit(2)
    if subject_match and not staged:
        typer.echo("error: --subject-match needs --staged", err=True)
        raise typer.Exit(2)
    if subject_match and calibrate_weak:
        typer.echo("error: --subject-match is not combined with --calibrate-weak", err=True)
        raise typer.Exit(2)
    if conjunct_cap and not staged:
        typer.echo("error: --conjunct-cap needs --staged", err=True)
        raise typer.Exit(2)
    if quote_vote < 1 or (quote_vote != 1 and not staged):
        typer.echo("error: --quote-vote needs --staged and N >= 1", err=True)
        raise typer.Exit(2)
    gate_level = gate_confidence or assess_staged.GATE_CONFIDENCE_DEFAULT
    if all_entities and (entity_id is not None or criterion_id is not None):
        typer.echo("error: --all is not combined with --entity or --criterion", err=True)
        raise typer.Exit(2)
    if all_entities and not (staged and batch):
        typer.echo("error: --all needs --staged and --batch", err=True)
        raise typer.Exit(2)
    if limit is not None and (not all_entities or limit < 1):
        typer.echo("error: --limit needs --all and N >= 1", err=True)
        raise typer.Exit(2)
    if batch and not all_entities and (not staged or entity_id is None or criterion_id is not None):
        typer.echo(
            "error: --batch needs --staged and --entity and is not combined with --criterion",
            err=True,
        )
        raise typer.Exit(2)
    if not all_entities and (entity_id is None or (criterion_id is None and not batch)):
        typer.echo("error: --entity and --criterion are required", err=True)
        raise typer.Exit(2)
    try:
        pack = load_scope_pack(scope)
    except ScopePackError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    criterion = None if batch else _find_criterion(pack.rubric, criterion_id or "")
    if criterion is None and not batch:
        typer.echo(f"error: unknown criterion {criterion_id}", err=True)
        raise typer.Exit(2)
    if n < 1:
        typer.echo("error: --n must be at least 1", err=True)
        raise typer.Exit(2)
    if k < n:
        typer.echo("error: --k must be at least --n", err=True)
        raise typer.Exit(2)
    if embedding_model is not None and not embedding_model.strip():
        typer.echo("error: --embedding-model must be non-empty", err=True)
        raise typer.Exit(2)
    if rerank_model is not None and not rerank_model.strip():
        typer.echo("error: --rerank-model must be non-empty", err=True)
        raise typer.Exit(2)
    if staged and neighbours:
        typer.echo("error: --neighbours is not supported with --staged", err=True)
        raise typer.Exit(2)
    named: model_routing.NamedModel | None = None
    if extractor_model:
        if settings.llm_budget_usd <= 0:
            typer.echo(
                "error: assess --extractor-model needs DM_LLM_BUDGET_USD > 0"
                " (the cap must be live)",
                err=True,
            )
            raise typer.Exit(2)
        try:
            named = model_routing.resolve(settings, model_routing.EXTRACTOR)
            model_routing.require_explicit_provider(settings, [named])
        except model_routing.ModelRoutingError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        if named.rate_in <= 0 or named.rate_out <= 0:
            typer.echo(
                f"error: {named.setting} ({named.model}) needs DM_MODEL_RATES"
                f" {named.model}=IN/OUT > 0 (the cap must be live)",
                err=True,
            )
            raise typer.Exit(2)
    named_extractor = None if named is None else f"{named.provider}/{named.model}"

    engine = _open_engine(settings)
    run_id: int | None = None
    brief: Any = None
    segments: tuple[str, ...] = ()
    try:
        if applicable_only and entity_id is not None:
            if criterion is not None:
                _refuse_not_applicable(engine, pack, criterion.id, entity_id)
            segments = latest_screen_segments(engine, entity_id) or ()
        if (
            staged
            and entity_id is not None
            and _chunk_fingerprints(engine, [entity_id]).get(entity_id)
        ):
            brief = next(iter(current_briefs(engine, [entity_id])), None)
            if brief is None:
                typer.echo(
                    f"error: no entity brief for entity {entity_id}; run landscape understand",
                    err=True,
                )
                raise typer.Exit(2)
        try:
            spend = RunSpend()  # LB-04: one budget for the extractor and the verifier
            assess_kw: dict[str, Any] = {
                "cloud": cloud,
                "temperature": temperature,
                "spend": spend,
            }
            if named is not None:
                assess_kw["named"] = named
                assess_kw["named_max_tokens"] = _assess_named_max_tokens(settings, named)
            llm = _make_assess_llm(settings, engine, **assess_kw)
            verify_llm = _make_verify_llm(
                settings, engine, cloud=cloud, temperature=temperature, spend=spend
            )
            default_models = (settings.local_model, settings.verifier_model)  # SA-10
            embedder = (
                _make_embedder(settings, embedding_model) if embedding_model is not None else None
            )
            reranker = _make_reranker(settings, rerank_model) if rerank_model is not None else None
        except (ValueError, LlmError) as exc:  # unbuildable backend: bad setup, exit 2
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        if named is not None:  # ASSESS-753: endpoint check before opening the assess run
            typer.echo(f"preflight: {named.setting} {named.model} on provider {named.provider}")
            _preflight_named(
                settings, engine, [named], budget_usd=settings.llm_budget_usd, spend=spend
            )
        run_id = _open_run(engine, "assess")
        if all_entities:
            try:
                failed, adjudicated, left = _run_assess_all(
                    engine, run_id, pack, n, k, limit, status, applicable_only,
                    llm=llm, verify_llm=verify_llm,
                    embedder=embedder, embedding_model=embedding_model, reranker=reranker,
                    rerank_model=rerank_model, gate_confidence=gate_level,
                    calibrate_weak=calibrate_weak, gate_own_service=gate_own_service,
                    calibrate_weak_skip=calibrate_weak_skip, gate_ceiling=gate_ceiling,
                    subject_match=subject_match, conjunct_cap=conjunct_cap,
                    quote_vote=quote_vote, temperature=temperature,
                    partial_support=partial_support, entity_identity=entity_identity,
                    carry_evidence=carry_evidence, default_models=default_models,
                    named_extractor=named_extractor,
                )  # fmt: skip
            except SQLAlchemyError:
                raise
            except BaseException as exc:
                _close_run_aborting(engine, run_id, exc)
                raise
            _close_run(engine, run_id, FAILED if failed or left else FINISHED)
            if left:
                _echo_cap_stop(
                    settings.llm_budget_usd,
                    _run_spend(llm, engine, run_id),
                    _not_done("criteria", len(left), left, "entities"),
                    _ASSESS_CONTINUE,
                )
            if failed or adjudicated or left:
                raise typer.Exit(1)
            return
        assert entity_id is not None
        if batch:
            try:
                failed, adjudicated, _, undone = _run_assess_batch(
                    engine, run_id, pack, entity_id, n, k, llm=llm, verify_llm=verify_llm,
                    embedder=embedder, embedding_model=embedding_model, reranker=reranker,
                    rerank_model=rerank_model, brief=brief, segments=segments,
                    gate_confidence=gate_level,
                    calibrate_weak=calibrate_weak, gate_own_service=gate_own_service,
                    calibrate_weak_skip=calibrate_weak_skip, gate_ceiling=gate_ceiling,
                    subject_match=subject_match, conjunct_cap=conjunct_cap,
                    quote_vote=quote_vote, temperature=temperature,
                    partial_support=partial_support, entity_identity=entity_identity,
                    carry_evidence=carry_evidence, default_models=default_models,
                    named_extractor=named_extractor,
                )  # fmt: skip
            except SQLAlchemyError:
                raise
            except BaseException as exc:
                _close_run_aborting(engine, run_id, exc)
                raise
            _close_run(engine, run_id, FAILED if failed or undone else FINISHED)
            if undone:
                _echo_cap_stop(
                    settings.llm_budget_usd,
                    _run_spend(llm, engine, run_id),
                    _not_done("criteria", len(undone), undone),
                    _ASSESS_CONTINUE,
                )
            if failed or adjudicated or undone:
                raise typer.Exit(1)
            return
        assert criterion is not None
        try:
            outcome = _run_assess_unit(
                engine,
                run_id,
                pack,
                criterion,
                entity_id,
                n,
                k,
                llm=llm,
                verify_llm=verify_llm,
                embedder=embedder,
                embedding_model=embedding_model,
                reranker=reranker,
                rerank_model=rerank_model,
                neighbours=neighbours,
                staged=staged,
                brief=brief,
                gate_confidence=gate_level,
                calibrate_weak=calibrate_weak,
                gate_own_service=gate_own_service,
                calibrate_weak_skip=calibrate_weak_skip,
                gate_ceiling=gate_ceiling,
                subject_match=subject_match,
                conjunct_cap=conjunct_cap,
                quote_vote=quote_vote,
                temperature=temperature,
                partial_support=partial_support,
                entity_identity=entity_identity,
                carry_evidence=carry_evidence,
                default_models=default_models,
                named_extractor=named_extractor,
            )
        except _AssessUnitFailed:
            _close_run(engine, run_id, FAILED)
            raise typer.Exit(1) from None
        except _AssessUnitDeferred:
            _close_run(engine, run_id, FINISHED)
            typer.echo(f"{_ASSESS_DEFERRED} 1")
            return
        except SQLAlchemyError:
            raise  # the outer handler closes the run best-effort and prints one line (AB-01)
        except BaseException as exc:
            _close_run_aborting(engine, run_id, exc)
            raise
        _close_run(engine, run_id, FINISHED)
    except SQLAlchemyError as exc:  # URL never echoed (AB-01)
        _exit_database_unavailable(engine, run_id, exc)
    finally:
        engine.dispose()

    if outcome is None:
        typer.echo("skipped 1 unchanged")  # BO-04: done for the same input hash
        return
    chunks, extraction, routed, assessment_id, subject = outcome
    checks = "pass" if extraction.checks_passed else "fail"
    typer.echo(
        f"status {extraction.status} checks {checks} chunks {len(chunks)} "
        f"omitted {extraction.omitted}"
    )
    for quote in extraction.quotes:
        grounded = "grounded" if quote.grounded else "ungrounded"
        moved = "" if quote.cited_chunk_id is None else f" moved from chunk {quote.cited_chunk_id}"
        typer.echo(
            f'quote chunk {quote.chunk_id} {grounded} {quote.method or "-"} "{quote.text}"{moved}'
        )
    for failure in extraction.failures:
        typer.echo(f"failure {failure}")
    typer.echo(f"rationale {extraction.rationale}")
    if subject_match:  # CV-10-SG-OBS: the extractor's label, shown even when silent
        typer.echo(f"subject {subject or '-'}")
    typer.echo(f"route {routed.kind} confidence {routed.confidence or '-'} reason {routed.reason}")
    typer.echo(f"assessment {assessment_id}")
    if not extraction.checks_passed or routed.kind == "adjudicate":
        raise typer.Exit(1)


@dataclasses.dataclass(frozen=True)
class _PairExtraction:
    """One entity × attribute result shared by single and ``--all`` batch modes (AT-07/AT-08)."""

    entity_id: int
    attribute_id: str
    extraction: AttributeExtraction
    num_chunks: int
    value_id: int | None


def _extract_pair(
    engine: Engine,
    llm: LLM,
    run_id: int,
    entity_id: int,
    attribute: Attribute,
    n: int,
    formal_terms: Sequence[str],
) -> _PairExtraction:
    """Per-pair work shared by single and batch modes (one code path).

    BM25 retrieves up to ``n`` of the entity's chunks for :func:`attribute_query`; the extractor
    runs via :func:`extract_attribute`; the value plus its evidence is stored by
    :func:`store_attribute_extraction` in its own committed transaction (null or failed
    extractions write nothing). The evidence gets its source tier and page kind from one
    :func:`chunk_sources` call with the pack's ``formal_terms`` (SO-04).
    ``AttributeExtractError``/``LlmError`` propagate; a pair's transaction never rolls back an
    earlier pair. ``SQLAlchemyError`` propagates.
    """
    hits = search_chunks(engine, attribute_query(attribute), limit=n, entity_id=entity_id)
    chunks = _with_texts(engine, [hit.chunk_id for hit in hits])
    places = section_places(chunk_labels(engine, [cid for cid, _ in chunks]))
    extraction = extract_attribute(llm, attribute, chunks, run_id=run_id, places=places)
    sources = chunk_sources(engine, [q.chunk_id for q in extraction.quotes], formal_terms)
    with Session(engine) as session, session.begin():
        value_id = store_attribute_extraction(
            session,
            entity_id,
            attribute,
            extraction,
            run_id=run_id,
            evidence_sources=sources,
        )
    return _PairExtraction(entity_id, attribute.id, extraction, len(chunks), value_id)


class _AttributesCapStop(Exception):
    """Raised by the batch handler so StageRunner leaves the pair undone and stops (CAP-700)."""


ATTRIBUTE_EXTRACT_PAGE = 500  # keyset page size; one current-values query per page (AT-09)


def _run_attributes_extract_batch(
    engine: Engine,
    llm: LLM,
    run_id: int,
    pack: ScopePack,
    attributes: Sequence[Attribute],
    n: int,
    limit: int | None,
    *,
    skip_existing: bool = False,
    named_extractor: str | None = None,
) -> tuple[int, int, int, int, int, int, list[str]]:
    """AT-08 batch: every ``in_scope`` entity × each attribute, sequentially.

    Entities stream in ascending id via :func:`iter_entities` keyset paging (one page in memory,
    at most ``limit`` entities); per-pair ``AttributeExtractError``/``LlmError`` is recorded and
    the batch continues. Prints one line per pair. Returns ``(pairs, stored, null, failed,
    errors, skipped, not_done)``. One committed transaction per pair; earlier pairs are never
    rolled back.

    CAP-700: ``LlmBudgetExceeded`` stops the batch. ``not_done`` then has the refused pair and every
    later one this run would have run, as ``"<entity_id>:<attribute_id>"``; they are in ``pairs``
    only. The refused pair's unit is ``failed`` (retried, like an errored one); the later pairs
    get no unit.

    AT-09 ``skip_existing``: per keyset page (<= ``ATTRIBUTE_EXTRACT_PAGE`` ids) current values
    are loaded once with :func:`core.attribute_store.current_attribute_values_many` (one extra
    query per page); an entity × attribute pair whose attribute id already has a current value
    (a stored row; null extractions are never stored, so a current value is never a stored
    null) is skipped: no retrieval or LLM call, prints ``entity E attribute A skipped existing``,
    counted in ``skipped`` and ``pairs`` (``pairs == stored + null + failed + errors +
    skipped``), and never affects the exit code.

    RT-01: every non-skipped pair runs through :class:`core.runs.StageRunner` under ``run_id``
    (unit key ``"<entity_id>:<attribute_id>"``; input hash over the scope id, the attribute's
    canonical JSON, ``n`` and the entity's :func:`_chunk_fingerprints` value, one query per page).
    A pair already ``done`` for the same hash is skipped silently and counted in ``skipped``; a
    pair whose checks fail is still ``done``; an errored pair is a ``failed`` unit, retried later.
    """
    pairs = stored = null = failed = errors = skipped = 0
    not_done: list[str] = []
    stream = iter_entities(
        engine,
        pack.scope.id,
        status=STATUS_IN_SCOPE,
        limit=limit,
        batch=ATTRIBUTE_EXTRACT_PAGE,
    )

    definitions = {attribute.id: _attribute_definition(attribute) for attribute in attributes}
    in_flight: dict[str, tuple[int, Attribute]] = {}  # the one pair the runner is handling

    def units(entities: list[EntityRef]) -> Iterator[tuple[str, str]]:
        nonlocal pairs, skipped
        current: dict[int, dict[str, Any]] = {}
        if skip_existing:
            with Session(engine) as session:
                current = current_attribute_values_many(session, [entity.id for entity in entities])
        fingerprints = _chunk_fingerprints(engine, [entity.id for entity in entities])
        for entity in entities:
            for attribute in attributes:
                pairs += 1
                if skip_existing and attribute.id in current.get(entity.id, {}):
                    skipped += 1
                    typer.echo(f"entity {entity.id} attribute {attribute.id} skipped existing")
                    continue
                key = f"{entity.id}:{attribute.id}"
                digest = _attribute_unit_hash(
                    pack.scope.id,
                    definitions[attribute.id],
                    n,
                    fingerprints.get(entity.id, ""),
                    named_extractor=named_extractor,
                )
                in_flight.clear()
                in_flight[key] = (entity.id, attribute)
                _reopen_reverted_unit(engine, "attributes_extract", key, digest, entity.id, pack)
                yield key, digest

    def handle(key: str) -> None:
        nonlocal stored, null, failed, errors
        entity_id, attribute = in_flight.pop(key)
        try:
            result = _extract_pair(
                engine, llm, run_id, entity_id, attribute, n, pack.scope.formal_documents
            )
        except LlmBudgetExceeded as exc:
            not_done.append(key)
            raise _AttributesCapStop(str(exc)) from exc
        except (AttributeExtractError, LlmError) as exc:
            errors += 1
            typer.echo(
                f"entity {entity_id} attribute {attribute.id} error {type(exc).__name__}: {exc}"
            )
            raise
        checks = "pass" if result.extraction.checks_passed else "fail"
        attribute_value = result.value_id if result.value_id is not None else "-"
        typer.echo(
            f"entity {result.entity_id} attribute {result.attribute_id} "
            f"value {json.dumps(result.extraction.value)} checks {checks} "
            f"chunks {result.num_chunks} attribute_value {attribute_value}"
            + (f" moved {moved}" if (moved := moved_count(result.extraction.quotes)) else "")
        )
        if result.value_id is not None:
            stored += 1
        elif not result.extraction.checks_passed:
            failed += 1
        else:
            null += 1

    def pages() -> Iterator[list[EntityRef]]:
        page: list[EntityRef] = []
        for entity in stream:
            page.append(entity)
            if len(page) >= ATTRIBUTE_EXTRACT_PAGE:
                yield page
                page = []
        if page:
            yield page

    # A pair already done for the same input is skipped by the runner (RT-01).
    work = chain.from_iterable(units(page) for page in pages())
    try:
        summary = StageRunner(engine).run(
            "attributes_extract",
            work,
            handle,
            run_id=run_id,
            catch=(AttributeExtractError, LlmError),
        )
        skipped += summary.skipped
    except _AttributesCapStop:
        # Read the rest without a call: what is already done is skipped, as in a full run.
        not_done.extend(
            key for key, digest in work if not _unit_done(engine, "attributes_extract", key, digest)
        )
        skipped = pairs - stored - null - failed - errors - len(not_done)
    return pairs, stored, null, failed, errors, skipped, not_done


def _page_was_left_out(engine: Engine, pack: ScopePack, entity_id: int, at: datetime) -> bool:
    """SITE-721: whether a result of ``entity_id`` given at ``at`` may be from a run without one of
    its pages.

    From 2026-12-12 the stored pages of excluded domains were not read (SITE-708), and some were
    removed for a time (SITE-719). They keep their old fetch dates, so the store does not show it.
    True for an entity with a page on a domain that the pack bars from crawling ``since`` then; a
    day is added for the time zone. Remove once every such entity has been done again."""
    entries = [*pack.scope.excluded_domains, *pack.scope.no_crawl_domains]
    day = at.date() + timedelta(days=1)
    barred = ExcludedDomains(e.domain for e in entries if e.since <= day)
    if not barred:
        return False
    stmt = select(SnapshotRow.url, SnapshotRow.final_url).where(SnapshotRow.entity_id == entity_id)
    with engine.connect() as conn:
        rows = conn.execution_options(yield_per=1000).execute(stmt)
        return any(barred.matches(final_url) or barred.matches(url) for url, final_url in rows)


def _reopen_reverted_unit(
    engine: Engine,
    stage: str,
    key: str,
    input_hash: str,
    entity_id: int,
    pack: ScopePack,
    *,
    relabelled: Callable[[], bool] = lambda: False,
) -> None:
    """SD-04: set a ``done`` unit back to ``pending`` when the text went A, B and back to A.

    The hash of A is then done, but the latest result was given on B. That is the case when the
    unit last done for ``key`` has another hash and the entity's chunks were others at that time.
    Other chunks, not another option: an option set back keeps skipping, as before. With the same
    chunks ``relabelled`` decides (SO-06): whether the latest result has a source label that is no
    longer right. So does a page that commands left out for a time (:func:`_page_was_left_out`).
    """
    ours = (WorkUnit.stage == stage, WorkUnit.unit_key == key, WorkUnit.status == DONE)
    with Session(engine) as session:
        done = session.execute(
            select(WorkUnit.input_hash, WorkUnit.updated_at)
            .where(*ours)
            .order_by(WorkUnit.updated_at.desc(), WorkUnit.id.desc())
        ).all()
    if not done or done[0].input_hash == input_hash:
        return
    if all(unit.input_hash != input_hash for unit in done):
        return
    at = done[0].updated_at
    at = at if at.tzinfo is not None else at.replace(tzinfo=UTC)  # SQLite drops the zone
    same_chunks = _chunk_fingerprints(engine, [entity_id], as_of=at) == _chunk_fingerprints(
        engine, [entity_id]
    )
    if same_chunks and not relabelled() and not _page_was_left_out(engine, pack, entity_id, at):
        return
    with Session(engine) as session, session.begin():
        session.execute(
            update(WorkUnit).where(*ours, WorkUnit.input_hash == input_hash).values(status=PENDING)
        )


def _done_before_sd04(
    engine: Engine,
    key: str,
    input_hash: str,
    entity_id: int,
    hash_at: Callable[[datetime], str],
    *,
    relabelled: Callable[[], bool] = lambda: False,
    formal_terms: Sequence[str] = (),
) -> str:
    """SD-07: the hash of the assess unit last done for ``key`` when it stands for ``input_hash``.

    A unit done before SD-04 has chunk ids in its hash, so today's hash never matches it, with or
    without a re-crawl. ``hash_at(at)`` is the hash the code of before SD-04 gives with today's
    options on the chunks of ``at``. When the done unit has that hash, today's text is the text of
    then and no label changed (SO-06), the done hash is returned; else ``input_hash``. An entity
    with a formal document today never reuses it: no such document shaped retrieval then (SO-06).
    """
    ours = (WorkUnit.stage == "assess", WorkUnit.unit_key == key, WorkUnit.status == DONE)
    with Session(engine) as session:
        done = session.execute(
            select(WorkUnit.input_hash, WorkUnit.updated_at)
            .where(*ours)
            .order_by(WorkUnit.updated_at.desc(), WorkUnit.id.desc())
            .limit(1)
        ).first()
    if done is None or done.input_hash == input_hash:
        return input_hash
    at = done.updated_at
    at = at if at.tzinfo is not None else at.replace(tzinfo=UTC)  # SQLite drops the zone
    if hash_at(at) != done.input_hash:
        return input_hash
    if _entity_formal_documents(engine, entity_id, formal_terms):
        return input_hash
    same_chunks = _chunk_fingerprints(engine, [entity_id], as_of=at) == _chunk_fingerprints(
        engine, [entity_id]
    )
    return done.input_hash if same_chunks and not relabelled() else input_hash


def _chunk_fingerprint_before_sd04(engine: Engine, entity_id: int, as_of: datetime) -> str:
    """The entity's chunk fingerprint as the code of before SD-04 gave it at ``as_of`` (SD-07).

    Every chunk of a snapshot fetched by then, by chunk id and text; "" without chunks."""
    stmt = (
        select(ChunkRow.id, ChunkRow.text)
        .join(SnapshotRow, ChunkRow.snapshot_id == SnapshotRow.id)
        .where(
            SnapshotRow.entity_id == entity_id,
            SnapshotRow.fetched_at <= as_of,
        )
        .order_by(ChunkRow.id)
        .execution_options(yield_per=500)
    )
    h = hashlib.sha256()
    found = False
    with engine.connect() as conn:
        for chunk_id, text in conn.execute(stmt):
            found = True
            body = (text or "").encode()
            h.update(f"{chunk_id}\0{len(body)}\0".encode())
            h.update(body)
    return h.hexdigest() if found else ""


def _chunk_fingerprints(
    engine: Engine, entity_ids: list[int], *, as_of: datetime | None = None
) -> dict[int, str]:
    """``entity_id -> sha256 over its current chunks`` for one page of entities (RT-01, SD-04).

    Only chunks of current snapshots count (:func:`core.snapshot_store.latest_snapshot_ids`, the
    rule retrieval uses). A chunk is its page (``final_url``), its position there, its heading
    path (shown to the model and searched) and its text, never a database id, so an identical
    re-crawl keeps the value. An entity without current chunks is absent. With ``as_of``, the
    snapshots current at that time. Rows stream in that order, one at a time.
    """
    page = aliased(SnapshotRow)  # so the subquery does not correlate to this join
    current = latest_snapshot_ids(as_of=as_of).where(SnapshotRow.entity_id.in_(entity_ids))
    stmt = (
        select(page.entity_id, page.final_url, ChunkRow.seq, ChunkRow.heading_path, ChunkRow.text)
        .join(ChunkRow, ChunkRow.snapshot_id == page.id)
        .where(page.id.in_(current), present_chunk())
        .order_by(page.entity_id, page.final_url, ChunkRow.seq)
        .execution_options(yield_per=500)
    )
    digests: dict[int, Any] = {}
    with engine.connect() as conn:
        for eid, url, seq, heading_path, text in conn.execute(stmt):
            if eid is None:
                continue
            h = digests.get(eid)
            if h is None:
                h = digests[eid] = hashlib.sha256()
            h.update(json.dumps([url, seq, heading_path or [], text or ""]).encode() + b"\n")
    return {eid: h.hexdigest() for eid, h in digests.items()}


def _attribute_definition(attribute: Attribute) -> str:
    """The attribute's canonical JSON used in ``attributes_extract`` unit hashes (RT-01)."""
    return json.dumps(attribute.model_dump(mode="json"), sort_keys=True)


def _attribute_unit_hash(
    scope_id: str,
    definition: str,
    n: int,
    chunks: str,
    *,
    named_extractor: str | None = None,
) -> str:
    """Input hash of one ``attributes_extract`` unit, shared by single and batch modes (RT-01)."""
    key = f"{scope_id}\0{definition}\0{n}\0{chunks}"
    if attribute_extract_mod.PROMPT_VERSION != "v1":  # PV-01: hash unchanged at the initial version
        key += f"\0{attribute_extract_mod.PROMPT_VERSION}"
    if named_extractor is not None:  # ATTR-756: hash unchanged when --extractor-model is off
        key += f"\0named_extractor={named_extractor}"
    return hashlib.sha256(key.encode()).hexdigest()


class _AttributeUnitFailed(Exception):
    """Raised by the single attribute unit handler (error printed) so the unit and run fail."""


def _run_attribute_unit(
    engine: Engine,
    llm: LLM,
    run_id: int,
    pack: ScopePack,
    entity_id: int,
    attribute: Attribute,
    n: int,
    *,
    named_extractor: str | None = None,
) -> _PairExtraction | None:
    """RT-01: run one single-mode pair as one StageRunner unit under ``run_id``.

    Stage ``attributes_extract``, unit key ``"<entity_id>:<attribute_id>"`` and the same input
    hash as the batch (:func:`_attribute_unit_hash`), so single and ``--all`` runs share skip
    state. A unit already ``done`` for the same hash returns ``None`` (no retrieval or LLM call).
    ``AttributeExtractError``/``LlmError`` print one line and raise :class:`_AttributeUnitFailed`
    with the unit ``failed``.
    """
    key = f"{entity_id}:{attribute.id}"
    outcome: _PairExtraction | None = None

    def units() -> Iterator[tuple[str, str]]:
        chunks = _chunk_fingerprints(engine, [entity_id]).get(entity_id, "")
        digest = _attribute_unit_hash(
            pack.scope.id,
            _attribute_definition(attribute),
            n,
            chunks,
            named_extractor=named_extractor,
        )
        _reopen_reverted_unit(engine, "attributes_extract", key, digest, entity_id, pack)
        yield key, digest

    def handle(_key: str) -> None:
        nonlocal outcome
        try:
            outcome = _extract_pair(
                engine, llm, run_id, entity_id, attribute, n, pack.scope.formal_documents
            )
        except (AttributeExtractError, LlmError) as exc:
            typer.echo(f"error {type(exc).__name__}: {exc}", err=True)
            raise _AttributeUnitFailed(str(exc)) from exc

    summary = StageRunner(engine).run(
        "attributes_extract", units(), handle, run_id=run_id, catch=()
    )
    return None if summary.skipped else outcome


def _echo_undecided(engine: Engine, scope_id: str, advice: str) -> None:
    """SC-05: one stderr line counting the entities an ``in_scope`` reader leaves out, if any."""
    line = undecided_line(
        count_entities_by_status(engine, scope_id),
        decided=(STATUS_IN_SCOPE, STATUS_OUT_OF_SCOPE),
        advice=advice,
    )
    if line is not None:
        typer.echo(line, err=True)


def run_attributes_candidates(scope: Path, attribute_id: str, limit: int, k: int) -> None:
    """AT-13: print in-scope entities ranked by best BM25 chunk score for one attribute.

    Read-only (no LLM, no run row, no writes). Entities stream via :func:`iter_entities` keyset
    pages (``ATTRIBUTE_EXTRACT_PAGE``); per entity :func:`search_chunks` retrieves up to ``k``
    hits for :func:`attribute_query` (the attributes-extract retrieval path) and the best hit is
    kept in a min-heap bounded at ``limit``. Entities with no hit are omitted. Prints ``entity E
    score X chunk C`` (score desc, ties by entity id asc) then ``entities K``. Exit 2 on an
    unknown attribute, ``--limit < 1`` or ``--k < 1``. SC-05: undecided entities of the scope are
    not ranked; one stderr line counts them per status.
    """
    settings = _load(scope)
    if limit < 1:
        typer.echo("error: --limit must be at least 1", err=True)
        raise typer.Exit(2)
    if k < 1:
        typer.echo("error: --k must be at least 1", err=True)
        raise typer.Exit(2)
    pack = _load_pack_or_exit(scope)
    attribute = next((a for a in pack.attributes.attributes if a.id == attribute_id), None)
    if attribute is None:
        typer.echo(f"error: unknown attribute {attribute_id!r}", err=True)
        raise typer.Exit(2)
    query = attribute_query(attribute)
    engine = _open_engine(settings)
    _echo_undecided(engine, pack.scope.id, "screen them again or use attributes-extract --entity")
    # heap key (score, -entity_id): the root is the worst kept (lowest score, highest id)
    heap: list[tuple[float, int, int]] = []
    for entity in iter_entities(
        engine, pack.scope.id, status=STATUS_IN_SCOPE, batch=ATTRIBUTE_EXTRACT_PAGE
    ):
        hits = search_chunks(engine, query, limit=k, entity_id=entity.id)
        if not hits:
            continue
        item = (hits[0].score, -entity.id, hits[0].chunk_id)
        if len(heap) < limit:
            heapq.heappush(heap, item)
        elif item > heap[0]:
            heapq.heapreplace(heap, item)
    ranked = sorted(heap, reverse=True)
    for score, neg_id, chunk_id in ranked:
        typer.echo(f"entity {-neg_id} score {score:.4f} chunk {chunk_id}")
    typer.echo(f"entities {len(ranked)}")


def run_attributes_extract(
    scope: Path,
    entity_id: int | None,
    attribute_id: str | None,
    n: int,
    dry_run: bool,
    *,
    all_entities: bool = False,
    limit: int | None = None,
    skip_existing: bool = False,
    cloud: bool = False,
    extractor_model: bool = False,
) -> None:
    """Extract attribute values inside one ``attributes_extract`` run (AT-07, AT-08, AT-09).

    ``cloud`` (``--cloud``) builds the extractor on the cloud model via
    ``_make_assess_llm(cloud=True)`` in both modes; ``--dry-run`` names the route, no call.

    ``extractor_model`` (``--extractor-model``, ATTR-756, opt-in) routes through the named
    ``DM_EXTRACTOR_MODEL`` (else ``DM_CLOUD_LLM_MODEL``) via ``_make_assess_llm(named=...)``,
    priced by ``DM_MODEL_RATES`` and preflighted via :func:`_preflight_named` before opening the
    ``attributes_extract`` run. Mutually exclusive with ``--cloud``; requires
    ``DM_LLM_BUDGET_USD > 0`` and positive ``DM_MODEL_RATES``. Unit hashes separate named-extractor
    runs from default-model runs while leaving default hashes unchanged.

    Single mode (AT-07, ``--entity E --attribute A``): unchanged output and behaviour.
    ``--all`` (AT-08, no ``--entity``): every ``in_scope`` entity of the scope, every pack
    attribute without ``register_field`` (SO-09: those are filled by
    ``attributes-from-register``) or only ``--attribute A``, ``--limit`` caps entities; one
    ``attributes_extract`` run covers the whole batch. Per entity × attribute: BM25 retrieves up
    to ``n`` chunks for
    :func:`attribute_query`; the extractor (``_make_assess_llm``) runs via :func:`extract_attribute`
    and :func:`store_attribute_extraction` stores in its own committed transaction; per-pair
    ``AttributeExtractError``/``LlmError`` is recorded and the batch continues. Batch prints one
    ``entity E attribute A value V checks pass|fail chunks N attribute_value ID|-`` (or ``entity E
    attribute A error <Class>: msg``) line per pair, with ``moved N`` when N quotes were stored with
    another section than the cited one (QUOTEPAGE-784), then ``pairs P stored S null U failed F
    errors X skipped K``. SC-05: undecided entities of the scope are not extracted; one stderr line
    counts them per status before the batch starts. CAP-700: when ``DM_LLM_BUDGET_USD`` stops the
    batch with pairs undone, the count line ends with ``not_done D``, one stderr line gives the
    cap, the spend and the pairs, the run closes ``failed`` and the exit is 1; the same command
    runs them.

    Single mode prints ``value V checks pass|fail chunks N``, ``quote ...``, ``failure ...`` and
    ``attribute_value ID|-``. Exit 0 when checks pass (single) / no pair failed checks or errored
    (batch), 1 otherwise (run ``finished``); single mode also exits 1 on
    ``AttributeExtractError``/``LlmError`` (run ``failed``); 2 on bad input or setup (unknown
    attribute, ``--attribute`` naming a ``register_field`` attribute, ``--n < 1``,
    ``--limit < 1``, ``--all`` with ``--entity``, neither ``--all`` nor
    ``--entity``, ``--skip-existing`` without ``--all``; no run row is opened).

    AT-09 ``--skip-existing`` (``--all`` only; with ``--entity`` exits 2, no run row): per keyset
    page, current values are loaded once with
    :func:`core.attribute_store.current_attribute_values_many`; an entity × attribute pair whose
    attribute id already has a current value is skipped (no retrieval or LLM call), prints
    ``entity E attribute A skipped existing``, adds to ``skipped K``; ``pairs P`` counts every
    entity × attribute pair considered (``pairs == stored + null + failed + errors + skipped``),
    skipped pairs do not affect the exit code; without the flag ``K`` is 0.

    RT-01: single mode runs its pair as one StageRunner unit (:func:`_run_attribute_unit`,
    same stage, key and hash as the batch); an unchanged pair already ``done`` prints
    ``skipped 1``, exits 0 and closes the run ``finished``.
    """
    if cloud and extractor_model:
        typer.echo("error: --cloud and --extractor-model cannot be combined", err=True)
        raise typer.Exit(2)
    settings = _load(scope)
    if skip_existing and not all_entities:
        typer.echo("error: --skip-existing requires --all", err=True)
        raise typer.Exit(2)
    named: model_routing.NamedModel | None = None
    if extractor_model:
        if settings.llm_budget_usd <= 0:
            typer.echo(
                "error: attributes-extract --extractor-model needs DM_LLM_BUDGET_USD > 0"
                " (the cap must be live)",
                err=True,
            )
            raise typer.Exit(2)
        try:
            named = model_routing.resolve(settings, model_routing.EXTRACTOR)
            model_routing.require_explicit_provider(settings, [named])
        except model_routing.ModelRoutingError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        if named.rate_in <= 0 or named.rate_out <= 0:
            typer.echo(
                f"error: {named.setting} ({named.model}) needs DM_MODEL_RATES"
                f" {named.model}=IN/OUT > 0 (the cap must be live)",
                err=True,
            )
            raise typer.Exit(2)
    named_extractor = None if named is None else f"{named.provider}/{named.model}"
    if dry_run:
        _print_plan("attributes-extract", scope, None, None, settings)
        if cloud:
            typer.echo(f"llm route: cloud ({settings.cloud_llm_model})")
        elif named is not None:
            typer.echo(f"llm route: {named.provider}/{named.model} ({named.setting})")
        return
    if all_entities and entity_id is not None:
        typer.echo("error: --all cannot be combined with --entity", err=True)
        raise typer.Exit(2)
    if not all_entities and entity_id is None:
        typer.echo("error: --all or --entity is required", err=True)
        raise typer.Exit(2)
    if n < 1:
        typer.echo("error: --n must be at least 1", err=True)
        raise typer.Exit(2)
    if limit is not None and limit < 1:
        typer.echo("error: --limit must be at least 1", err=True)
        raise typer.Exit(2)
    pack = _load_pack_or_exit(scope)
    attribute: Attribute | None = None
    if attribute_id is not None:
        attribute = next((a for a in pack.attributes.attributes if a.id == attribute_id), None)
        if attribute is None:
            typer.echo(f"error: unknown attribute {attribute_id!r}", err=True)
            raise typer.Exit(2)
        if attribute.register_field is not None:
            typer.echo(
                f"error: attribute {attribute_id!r} declares register_field; "
                "fill it with attributes-from-register",
                err=True,
            )
            raise typer.Exit(2)
    elif not all_entities:
        typer.echo("error: --entity and --attribute are required", err=True)
        raise typer.Exit(2)

    engine = _open_engine(settings)
    run_id: int | None = None
    try:
        spend = RunSpend()
        try:
            if named is not None:
                llm = _make_assess_llm(settings, engine, cloud=False, named=named, spend=spend)
            else:
                llm = _make_assess_llm(settings, engine, cloud=cloud)
        except (ValueError, LlmError) as exc:  # unbuildable backend: bad setup, exit 2
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        if named is not None:  # ATTR-756: endpoint check before opening attributes_extract run
            typer.echo(f"preflight: {named.setting} {named.model} on provider {named.provider}")
            _preflight_named(
                settings, engine, [named], budget_usd=settings.llm_budget_usd, spend=spend
            )
        run_id = _open_run(engine, "attributes_extract")

        if all_entities:
            attributes = (
                [attribute]
                if attribute is not None
                else [a for a in pack.attributes.attributes if a.register_field is None]
            )
            try:
                _echo_undecided(engine, pack.scope.id, "screen them again or use --entity")
                pairs, stored, null, failed, errors, skipped, not_done = (
                    _run_attributes_extract_batch(
                        engine,
                        llm,
                        run_id,
                        pack,
                        attributes,
                        n,
                        limit,
                        skip_existing=skip_existing,
                        named_extractor=named_extractor,
                    )
                )
            except SQLAlchemyError:
                raise  # the outer handler closes the run best-effort and prints one line
            except BaseException as exc:
                _close_run_aborting(engine, run_id, exc)
                raise
            _close_run(engine, run_id, FAILED if not_done else FINISHED)
            typer.echo(
                f"pairs {pairs} stored {stored} null {null} failed {failed} "
                f"errors {errors} skipped {skipped}"
                + (f" not_done {len(not_done)}" if not_done else "")
            )
            if not_done:
                _echo_cap_stop(
                    settings.llm_budget_usd,
                    _run_spend(llm, engine, run_id),
                    _not_done("pairs", len(not_done), not_done),
                    "the same command skips the pairs already done and runs the rest",
                )
            if failed or errors or not_done:
                raise typer.Exit(1)
            return

        # single-entity mode (AT-07): unchanged output
        assert entity_id is not None and attribute is not None
        try:
            pair = _run_attribute_unit(
                engine, llm, run_id, pack, entity_id, attribute, n, named_extractor=named_extractor
            )
        except _AttributeUnitFailed:
            _close_run(engine, run_id, FAILED)
            raise typer.Exit(1) from None
        except SQLAlchemyError:
            raise  # the outer handler closes the run best-effort and prints one line
        except BaseException as exc:
            _close_run_aborting(engine, run_id, exc)
            raise
        _close_run(engine, run_id, FINISHED)
    except SQLAlchemyError as exc:  # URL never echoed
        _exit_database_unavailable(engine, run_id, exc)
    finally:
        engine.dispose()

    if pair is None:
        typer.echo("skipped 1")
        return
    extraction = pair.extraction
    checks = "pass" if extraction.checks_passed else "fail"
    typer.echo(f"value {json.dumps(extraction.value)} checks {checks} chunks {pair.num_chunks}")
    for quote in extraction.quotes:
        grounded = "grounded" if quote.grounded else "ungrounded"
        moved = "" if quote.cited_chunk_id is None else f" moved from chunk {quote.cited_chunk_id}"
        typer.echo(f'quote chunk {quote.chunk_id} {grounded} "{quote.text}"{moved}')
    for failure in extraction.failures:
        typer.echo(f"failure {failure}")
    typer.echo(f"attribute_value {pair.value_id if pair.value_id is not None else '-'}")
    if not extraction.checks_passed:
        raise typer.Exit(1)


def _register(stage: str) -> None:
    if stage == "crawl":

        def crawl(
            scope: ScopeOpt,
            layer: LayerOpt = None,
            limit: LimitOpt = None,
            dry_run: DryRunOpt = False,
            url: UrlOpt = None,
            entity_scheme: EntitySchemeOpt = None,
            page_service: PageServiceOpt = None,
            direct: DirectOpt = False,
            homepage_only: HomepageOnlyOpt = False,
            status: CrawlStatusOpt = None,
        ) -> None:
            if direct and page_service is not None:
                typer.echo("error: --direct cannot be combined with --page-service", err=True)
                raise typer.Exit(2)
            run_crawl(
                scope,
                layer,
                limit,
                dry_run,
                list(url or []),
                entity_scheme,
                page_service,
                homepage_only=homepage_only,
                status=status,
            )

        app.command(
            name=stage,
            help="Run the crawl stage for each --url, or per entity by its scope's crawl policy.",
        )(crawl)
        return

    def command(
        scope: ScopeOpt,
        layer: LayerOpt = None,
        limit: LimitOpt = None,
        dry_run: DryRunOpt = False,
    ) -> None:
        run_stage(stage, scope, layer, limit, dry_run)

    app.command(name=stage, help=f"Run the {stage} stage.")(command)


for _stage in STAGES:
    # resolve, screen, index, assess and publish have their own bodies below
    if _stage not in ("resolve", "screen", "index", "assess", "publish"):
        _register(_stage)


@app.command(
    name="discovery-recall", help="Report how many reference domains stored candidates found."
)
def discovery_recall_cmd(
    reference: Annotated[
        Path, typer.Option("--reference", help="Text file: one URL or domain per line.")
    ],
    channel: Annotated[
        list[str] | None, typer.Option("--channel", help="Count only this channel (repeatable).")
    ] = None,
    format: Annotated[str, typer.Option("--format", help="text or json.")] = "text",
) -> None:
    """Print reference size, found, missed, recall and per-channel found counts."""
    run_discovery_recall(reference, channel or [], format)


@app.command(name="candidates-load", help="Record candidates from a list file (dry run default).")
def candidates_load_cmd(
    list_file: Annotated[
        Path,
        typer.Option("--list", help="UTF-8 file: URL or name<TAB>URL[<TAB>country[<TAB>segment]]."),
    ],
    scope: Annotated[
        Path, typer.Option("--scope", help="Scope pack whose excluded domains to leave out.")
    ],
    channel: Annotated[str, typer.Option("--channel", help="Channel for written rows.")] = "list",
    apply: Annotated[bool, typer.Option("--apply", help="Write the new rows.")] = False,
) -> None:
    """Print lines/new/already/duplicate/invalid counts; with --apply write the new rows."""
    run_candidates_load(list_file, channel, apply, scope)


@app.command(
    name="recall-estimate",
    help="Capture-recapture (Chapman) population and recall estimate per segment x country.",
)
def recall_estimate_cmd(
    format: Annotated[str, typer.Option("--format", help="text or json.")] = "text",
    key: Annotated[
        str, typer.Option("--key", help="Overlap key: domain (default) or entity.")
    ] = "domain",
) -> None:
    """Print per stratum: observed distinct keys and per channel-pair estimates."""
    run_recall_estimate(format, key)


@app.command(
    name="dossier-sources",
    help="Per-entity source bundle, token report and dossier cost estimate (no model call).",
)
def dossier_sources_cmd(
    scope: ScopeOpt,
    out: Annotated[Path, typer.Option("--out", help="Output directory (private data).")],
    status: Annotated[str, typer.Option("--status", help="Entity status to bundle.")] = "in_scope",
    page_cap: Annotated[int, typer.Option("--page-cap", min=1, help="Pages per entity.")] = 40,
    live: Annotated[
        bool, typer.Option("--live/--stored-only", help="Fetch own-site sitemap pages live.")
    ] = True,
    model: Annotated[str, typer.Option("--model", help="Dossier model priced.")] = (
        "deepseek-v4-flash"
    ),
    price_in: Annotated[float, typer.Option("--price-in", help="USD per Mtok input.")] = 0.5,
    price_out: Annotated[float, typer.Option("--price-out", help="USD per Mtok output.")] = 2.0,
    price_source: Annotated[str, typer.Option("--price-source", help="Price basis.")] = (
        "DM_MODEL_RATES as recorded in docs/runs/M1-05.md (2026-12-07)"
    ),
    input_cap: Annotated[int, typer.Option("--input-cap", help="Max input tokens.")] = 100_000,
    output_tokens: Annotated[int, typer.Option("--output-tokens")] = 8_000,
    prompt_overhead: Annotated[int, typer.Option("--prompt-overhead")] = 2_000,
    page_service: PageServiceOpt = None,
) -> None:
    """Write bundles under ``--out`` and print the totals; exit 2 on bad setup."""
    run_dossier_sources(
        scope,
        out,
        status=status,
        page_cap=page_cap,
        live=live,
        price=DossierPrice(model, price_in, price_out, price_source),
        input_cap=input_cap,
        output_tokens=output_tokens,
        prompt_overhead=prompt_overhead,
        page_service=page_service,
    )


def run_dossier_sources(
    scope: Path,
    out: Path,
    *,
    status: str,
    page_cap: int,
    live: bool,
    price: DossierPrice,
    input_cap: int,
    output_tokens: int,
    prompt_overhead: int,
    web: dossier_sources.Web | None = None,
    page_service: str | None = None,
) -> None:
    """DOSSIER-1: stream each entity's bundle to ``out``; write ``report.json``; spend 0.

    ``web`` replaces the live web (tests). Entities stream one at a time. ``page_service`` is the
    reason to fetch live pages with the page service; it is kept in the report.
    """
    _check_page_service(page_service)
    try:
        pack = load_scope_pack(scope)
    except ScopePackError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    settings = _load(scope)
    terms = tuple(filter(None, map(fold_link_term, pack.scope.crawl.priority_links)))
    excluded = _pack_exclusions(pack)
    barred = _pack_fetch_barred(pack, excluded)  # for requests only: stored pages are used
    if live and web is None:
        web = _live_dossier_web(barred, page_service)
    refused = getattr(web, "refused", None) or RefusedHosts()
    sitemaps = getattr(web, "sitemaps", None)
    engine = _open_engine(settings)
    out.mkdir(parents=True, exist_ok=True)
    reports: list[dossier_sources.EntityReport] = []
    try:
        with (out / "entities.jsonl").open("w", encoding="utf-8") as lines:
            for entity in iter_entities(engine, pack.scope.id, status=status):
                report = dossier_sources.build_entity(
                    engine,
                    entity,
                    out,
                    page_cap=page_cap,
                    link_terms=terms,
                    web=web if live else None,
                    robots_sitemaps=sitemaps,
                )
                reports.append(report)
                lines.write(json.dumps(dataclasses.asdict(report)) + "\n")
                typer.echo(
                    f"entity={entity.id} pages={report.pages} pdfs={report.pdfs} "
                    f"tokens={report.tokens_before}->{report.tokens_after}"
                    f"{' capped' if report.capped else ''}"
                )
    finally:
        engine.dispose()
        _echo_excluded(excluded)
        _echo_not_crawled(barred)
        _echo_refused(refused)
    summary = dossier_sources.summarise(
        reports,
        price,
        page_cap=page_cap,
        input_cap=input_cap,
        output_tokens=output_tokens,
        prompt_overhead=prompt_overhead,
    )
    if live:
        summary["refused_hosts"] = refused.reasons()
        summary["refused_not_asked"] = refused.not_asked
    if live and page_service is not None:
        summary["page_service"] = page_service.strip()
    (out / "report.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    typer.echo(json.dumps(summary, indent=2))


DOSSIER_EXTRACT_MAX_TOKENS = 16_000
DOSSIER_PAGES_PER_CALL = 8  # more filled service cells than one call (docs/runs/SPLIT-693.md)


@app.command(
    name="dossier-extract",
    help="DOSSIER-2: business model & services per entity bundle; grounded, judged (paid).",
)
def dossier_extract_cmd(
    scope: ScopeOpt,
    bundles: Annotated[Path, typer.Option("--bundles", help="Stage-1 bundle directory.")],
    out: Annotated[Path, typer.Option("--out", help="Output directory (private data).")],
    max_usd: Annotated[
        float,
        typer.Option(
            "--max-usd",
            help="Run spend cap (USD): no call starts once it is reached. The run is refused if"
            " the expected cost with its margin is above it.",
        ),
    ] = 6.0,
    input_cap: Annotated[int, typer.Option("--input-cap", help="Input tokens per entity.")] = (
        100_000
    ),
    entity: Annotated[
        list[int] | None, typer.Option("--entity", help="Only these entity ids.")
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Print the upper bound and expected cost only.")
    ] = False,
    judge_max_tokens: Annotated[
        int, typer.Option("--judge-max-tokens", min=256, help="Judge output token limit.")
    ] = 4_000,
    pages_per_call: Annotated[
        int,
        typer.Option(
            "--pages-per-call",
            min=0,
            help="Pages per extractor call (0 = all pages of an entity in one call).",
        ),
    ] = DOSSIER_PAGES_PER_CALL,
    resume: Annotated[
        bool,
        typer.Option(
            "--resume",
            help="Continue the run in --out: keep its error-free entities unpaid, run the rest.",
        ),
    ] = False,
) -> None:
    """Print both cost figures; refuse on the expected one, else extract, ground and judge."""
    run_dossier_extract(
        scope, bundles, out, max_usd=max_usd, input_cap=input_cap, entities=entity,
        dry_run=dry_run, judge_max_tokens=judge_max_tokens, pages_per_call=pages_per_call,
        resume=resume,
    )  # fmt: skip


def _make_dossier_llm(
    settings: Settings,
    db: DbTarget,
    named: model_routing.NamedModel,
    *,
    budget_usd: float,
    spend: RunSpend,
    max_tokens: int,
    reasoning: Reasoning | ReasoningEffort | None = None,
) -> LLM:
    """Named model at its provider endpoint, capped per run; the test seam."""
    return build_named_llm(
        settings, named, db=db, budget_usd=budget_usd, timeout=settings.llm_timeout_s,
        spend=spend, max_tokens=max_tokens, reasoning=reasoning,
    )  # fmt: skip


def _write_lines_atomic(path: Path, lines: Iterable[str]) -> None:
    """Stream ``lines`` to ``<path>.tmp``, sync it, then rename it over ``path``."""
    tmp = Path(f"{path}.tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        handle.writelines(lines)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def _dossier_stored(out: Path) -> tuple[dict[int, dossier_extract_mod.StoredOutcome], int]:
    """Stored outcomes of ``out`` and the intact log length; exit 2 if they cannot be resumed."""
    log = out / "outcomes.jsonl"
    items = out / "items.jsonl"
    if not log.exists() and (
        (out / "report.json").exists() or (items.exists() and items.stat().st_size > 0)
    ):
        typer.echo(
            f"error: {out} holds an earlier run without outcomes.jsonl, so its parameters and"
            " bundles cannot be checked; use a new --out (or omit --resume to overwrite)",
            err=True,
        )
        raise typer.Exit(2)
    try:
        return dossier_extract_mod.read_outcomes(log)
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None


def _dossier_keep(
    stored: Mapping[int, dossier_extract_mod.StoredOutcome],
    bundles: Path,
    digests: Mapping[int, str],
    params: Mapping[str, object],
) -> set[int]:
    """Selected entities (``digests``) whose stored outcome is reused; exit 2 on a mismatch.

    Stored entities outside the selection stay in the output, so they must match as well.
    """
    changed = [
        i for i, s in stored.items()
        if i in digests and s.summary.error is None and s.bundle != digests[i]
    ]  # fmt: skip
    rerun = {i for i in digests if i in stored and stored[i].summary.error is not None}
    carried = {i: s for i, s in stored.items() if i not in rerun and i not in changed}
    differing = {
        i: names for i, s in carried.items()
        if (names := [k for k in params if s.params.get(k) != params[k]])
    }  # fmt: skip
    if differing:
        which = ", ".join(k for k in params if any(k in v for v in differing.values()))
        if which == "pages_per_call":  # its default changed from 0 to 8 (PPC-697)
            old = sorted({str(carried[i].params.get(which)) for i in differing})
            which += f" (stored: {', '.join(old)})"
        typer.echo(
            f"error: --resume with changed {which}; stored entities: "
            + ", ".join(map(str, differing)),
            err=True,
        )
        raise typer.Exit(2)
    stale = [
        i for i, s in carried.items()
        if i not in digests and (
            not (bundles / str(i) / "pages.jsonl").exists()
            or dossier_extract_mod.bundle_digest(
                dossier_extract_mod.load_bundle(bundles / str(i))
            ) != s.bundle
        )
    ]  # fmt: skip
    if stale:
        typer.echo(
            "error: --resume with a changed or missing bundle of stored entities not selected: "
            + ", ".join(map(str, stale)),
            err=True,
        )
        raise typer.Exit(2)
    if changed:
        typer.echo("resume: bundle changed, re-running: " + ", ".join(map(str, changed)))
    return set(carried) & set(digests)


def run_dossier_extract(
    scope: Path,
    bundles: Path,
    out: Path,
    *,
    max_usd: float,
    input_cap: int,
    entities: list[int] | None = None,
    dry_run: bool = False,
    judge_max_tokens: int = 4_000,
    pages_per_call: int = DOSSIER_PAGES_PER_CALL,
    resume: bool = False,
) -> None:
    """Write ``items.jsonl`` and ``report.json`` under ``out``; exit 2 on bad setup or cost.

    The run is refused when the expected cost times ``EXPECTED_COST_MARGIN`` exceeds ``max_usd``;
    the upper bound is only reported. A started run makes no call once its spend reaches
    ``max_usd`` (extractor and judge together), so it can exceed it by one call. If that leaves
    entities undone (CAP-699), the one cut off is stored with an error, the later ones are not
    started, both files are still written (``cap_stop`` in the report), the run row closes
    ``failed``, and one stderr line names the entities, which ``resume`` runs; exit 1. Entities in
    error for another reason do not change exit 0 or ``finished``.
    Each finished entity is also appended to ``outcomes.jsonl``. With ``resume`` the stored
    error-free entities are kept and only the others run; ``items.jsonl`` and ``report.json`` are
    then replaced at the end from that log, so an interruption loses no finished entity.
    """
    try:
        pack = load_scope_pack(scope)
    except ScopePackError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    settings = _load(scope)
    try:
        judges = model_routing.check_independence(settings, model_routing.JUDGE)
        extractor = model_routing.resolve(settings, model_routing.EXTRACTOR)
        judge = judges[0]  # a second configured judge is compared, not called
        model_routing.require_explicit_provider(settings, [extractor, judge])
    except model_routing.ModelRoutingError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    if model_routing.is_anthropic(extractor):
        typer.echo("error: dossier-extract needs a non-Anthropic extractor model", err=True)
        raise typer.Exit(2)
    for m in (extractor, judge):
        if m.rate_in <= 0 or m.rate_out <= 0:
            typer.echo(f"error: {m.setting} ({m.model}) needs DM_MODEL_RATES > 0", err=True)
            raise typer.Exit(2)
    ids = sorted(int(p.name) for p in bundles.iterdir() if p.is_dir() and p.name.isdigit())
    if entities:
        ids = [i for i in ids if i in set(entities)]
    loaded = {i: dossier_extract_mod.load_bundle(bundles / str(i)) for i in ids}
    terms = tuple(filter(None, map(fold_link_term, pack.scope.crawl.priority_links)))
    digests = {i: dossier_extract_mod.bundle_digest(pages) for i, pages in loaded.items()}
    params: dict[str, object] = {
        "extractor": f"{extractor.provider}/{extractor.model}",
        "judge": f"{judge.provider}/{judge.model}",
        "input_cap": input_cap,
        "pages_per_call": pages_per_call,
        "link_terms": list(terms),
        "prompt_version": dossier_extract_mod.PROMPT_VERSION,
    }
    stored, log_end = _dossier_stored(out) if resume else ({}, 0)
    if stored:
        keep = _dossier_keep(stored, bundles, digests, params)
        loaded = {i: pages for i, pages in loaded.items() if i not in keep}
        typer.echo(f"resume: keeping {len(stored.keys() - loaded.keys())} stored entities")
    tokens = [sum(estimate_tokens(p.text) for p in pages) for pages in loaded.values()]
    calls = [
        max(1, -(-len(packed.pages) // pages_per_call)) if pages_per_call > 0 else 1
        for packed in (
            dossier_extract_mod.pack_pages(pages, link_terms=terms, input_cap=input_cap)
            for pages in loaded.values()
        )
    ]
    cost_of = functools.partial(
        dossier_extract_mod.estimate_usd, tokens, input_cap=input_cap, extract_calls=calls,
        extract_rates=(extractor.rate_in, extractor.rate_out),
        judge_rates=(judge.rate_in, judge.rate_out),
    )  # fmt: skip
    estimate = cost_of(
        extract_out=DOSSIER_EXTRACT_MAX_TOKENS, judge_out=judge_max_tokens,
        judge_calls=dossier_extract_mod.JUDGE_CALLS_PER_EXTRACT,
    )  # fmt: skip
    expected = cost_of(
        extract_out=dossier_extract_mod.EXPECTED_EXTRACT_OUT,
        judge_out=min(dossier_extract_mod.EXPECTED_JUDGE_OUT, judge_max_tokens),
        judge_calls=dossier_extract_mod.EXPECTED_JUDGE_CALLS_PER_EXTRACT,
    )
    margin = dossier_extract_mod.EXPECTED_COST_MARGIN
    needed = expected * margin
    typer.echo(
        f"estimate: {len(loaded)} entities, up to {estimate:.4f} USD; expected {expected:.4f} USD,"
        f" with margin {margin:.2f}: {needed:.4f} USD; extractor {extractor.model}"
        f" on provider {extractor.provider} (family {extractor.family}), judge {judge.model}"
        f" on provider {judge.provider} (family {judge.family});"
        f" input cap {input_cap}; cap {max_usd:.4f} USD"
    )
    if needed > max_usd:
        typer.echo(
            f"error: expected cost {expected:.4f} USD x margin {margin:.2f} = {needed:.4f} USD"
            f" exceeds --max-usd {max_usd:.4f}",
            err=True,
        )
        raise typer.Exit(2)
    if dry_run:
        return
    spend = RunSpend()
    out.mkdir(parents=True, exist_ok=True)
    log_path = out / "outcomes.jsonl"
    outcomes: list[dossier_extract_mod.OutcomeSummary] = []
    cut_off: list[int] = []  # entities the spend cap left undone, the interrupted one first
    if loaded or not stored:  # a resumed run with nothing left only rebuilds the two files
        engine = _open_engine(settings)
        try:
            try:
                ext_llm = _make_dossier_llm(
                    settings, engine, extractor, budget_usd=max_usd, spend=spend,
                    max_tokens=DOSSIER_EXTRACT_MAX_TOKENS,
                )  # fmt: skip
                judge_llm = _make_dossier_llm(
                    settings, engine, judge, budget_usd=max_usd, spend=spend,
                    max_tokens=judge_max_tokens,
                )  # fmt: skip
            except (ValueError, LlmError) as exc:
                typer.echo(f"error: {exc}", err=True)
                raise typer.Exit(2) from None
            run_id = _open_run(engine, dossier_extract_mod.EXTRACT_PURPOSE)
            with (
                dossier_extract_mod.open_outcome_log(log_path, log_end) as log,
                contextlib.nullcontext()
                if stored
                else (out / "items.jsonl").open("w", encoding="utf-8") as lines,
            ):
                for entity_id, pages in loaded.items():
                    try:
                        outcome = dossier_extract_mod.run_entity(
                            entity_id, pages, extractor=ext_llm, judge=judge_llm, run_id=run_id,
                            link_terms=terms, input_cap=input_cap, catch=(LlmError,),
                            stop=(LlmBudgetExceeded,), pages_per_call=pages_per_call,
                        )  # fmt: skip
                    except LlmError as exc:
                        outcome = dossier_extract_mod.EntityOutcome(entity_id, error=str(exc)[:200])
                    dossier_extract_mod.append_outcome(
                        log, outcome, params=params, bundle=digests[entity_id]
                    )
                    outcomes.append(dossier_extract_mod.summarise_outcome(outcome))
                    if lines is not None:
                        for item in outcome.items:
                            lines.write(json.dumps(dossier_extract_mod.item_row(item)) + "\n")
                        lines.flush()
                    typer.echo(
                        f"entity={entity_id} proposed={outcome.proposed}"
                        f" grounded={outcome.grounded} accepted={outcome.accepted}"
                        f" pages={outcome.pages_used}"
                        f" dropped_pages={outcome.pages_dropped}"
                        + (
                            f" judge_failures={outcome.judge_failures}"
                            if outcome.judge_failures
                            else ""
                        )
                        + (f" error={outcome.error}" if outcome.error else "")
                    )
                    if outcome.stopped:
                        cut_off = [i for i in loaded if i >= entity_id]  # ids run in order
                        break
            _close_run(engine, run_id, FAILED if cut_off else FINISHED)
        finally:
            engine.dispose()
    ran = {o.entity_id for o in outcomes}
    final, _ = dossier_extract_mod.read_outcomes(log_path)
    if stored:
        # an older outcome of an entity the cap kept from re-running is superseded, not current
        final = {i: s for i, s in final.items() if i in ran or i not in cut_off}
        outcomes = [s.summary for s in final.values()]
        _write_lines_atomic(
            out / "items.jsonl",
            (json.dumps(r) + "\n" for r in dossier_extract_mod.stored_item_rows(log_path, final)),
        )
    report: dict[str, object] = {
        "entities": len(outcomes),
        "extractor": extractor.model,
        "judge": judge.model,
        "input_cap": input_cap,
        "estimate_usd": round(estimate, 4),  # upper bound
        "expected_usd": round(expected, 4),
        "proposed": sum(o.proposed for o in outcomes),
        "invalid": sum(o.invalid for o in outcomes),
        "invalid_reasons": dossier_extract_mod.rejected_reasons(log_path, final),
        "grounded": sum(o.grounded for o in outcomes),
        "ungrounded_dropped": sum(o.ungrounded for o in outcomes),
        "accepted": sum(o.accepted for o in outcomes),
        "entities_with_accepted": sum(o.accepted > 0 for o in outcomes),
        "errors": sum(o.error is not None for o in outcomes),
        "judge_failures": sum(o.judge_failures for o in outcomes),
        "pages_dropped_by_cap": sum(o.pages_dropped for o in outcomes),
        "tokens_in": sum(o.tokens_in for o in outcomes),
        "tokens_out": sum(o.tokens_out for o in outcomes),
        "spend_usd": round(spend.total, 4),
        "cap_stop": {
            "cap_usd": max_usd, "spend_usd": round(spend.total, 4), "entities_not_done": cut_off,
        } if cut_off else None,
        "per_entity": [
            {"entity_id": o.entity_id, "proposed": o.proposed, "grounded": o.grounded,
             "accepted": o.accepted, "tokens_in": o.tokens_in, "tokens_out": o.tokens_out,
             "usd": round(o.cost_usd, 4), "error": o.error,
             "judge_failures": o.judge_failures,
             **({"kept": o.entity_id not in ran} if stored else {})}
            for o in outcomes
        ],
    }  # fmt: skip
    if stored:
        # spend_usd, estimate_usd and expected_usd are this invocation's;
        # kept_usd was paid by earlier ones
        report["resume"] = {
            "kept_entities": len(outcomes) - len(ran),
            "run_entities": len(ran),
            "kept_usd": round(sum(o.cost_usd for o in outcomes if o.entity_id not in ran), 4),
            "run_usd": round(sum(o.cost_usd for o in outcomes if o.entity_id in ran), 4),
        }
    _write_atomic(out / "report.json", json.dumps(report, indent=2) + "\n")
    typer.echo(json.dumps({k: v for k, v in report.items() if k != "per_entity"}, indent=2))
    if cut_off:
        failed = [o.entity_id for o in outcomes if o.entity_id in ran - {*cut_off} and o.error]
        _echo_cap_stop(
            max_usd,
            spend.total,
            f"entities not done: {_comma(cut_off)}"
            + (f"; in error for other reasons: {_comma(failed)}" if failed else ""),
            "the same command with --resume runs them",
        )
        raise typer.Exit(1)


@app.command(
    name="dossier-render",
    help="DOSSIER-2: add the Business model & services section to private entity pages.",
)
def dossier_render_cmd(
    items: Annotated[Path, typer.Option("--items", help="items.jsonl of dossier-extract.")],
    pages: Annotated[Path, typer.Option("--pages", help="Entity page directory (<id>-*.html).")],
    entity: Annotated[
        list[int] | None,
        typer.Option(
            "--entity",
            help="Only rewrite these entities' pages (repeatable); pages of listed entities"
            " without items in --items are left untouched.",
        ),
    ] = None,
) -> None:
    """Insert (or replace) the section in each ``<id>-*.html`` page; only accepted items."""
    only = set(entity or [])
    by_entity: dict[int, list[dict[str, object]]] = {}
    for line in items.read_text(encoding="utf-8").splitlines():
        if line.strip():
            row = json.loads(line)
            by_entity.setdefault(int(row["entity_id"]), []).append(row)
    written = 0
    for page in sorted(pages.glob("*-*.html")):
        head = page.name.split("-", 1)[0]
        if not head.isdigit():
            continue
        if only and (int(head) not in only or int(head) not in by_entity):
            continue
        section = dossier_extract_mod.render_section(by_entity.get(int(head), []))
        text = page.read_text(encoding="utf-8")
        page.write_text(dossier_extract_mod.insert_section(text, section), encoding="utf-8")
        written += 1
    typer.echo(f"pages updated: {written}")


_FAMILIES_MAX_TOKENS = 16_000


@app.command(
    name="capability-taxonomy",
    help="CAPMAP-582: cluster verified dossier items into services and sectors (one paid call);"
    " --families adds service families to an existing taxonomy (CAPMAP-583, one paid call);"
    " --from-raw re-validates a saved refused answer without a call (TAX-693);"
    " --extend keeps the labels of an existing taxonomy and only assigns new items, with a service"
    " call and a sector call per batch (TAX-696, TAX-699);"
    " --fill-gaps asks each provider for items under the labels it has none for (GAP-706).",
)
def capability_taxonomy_cmd(
    scope: ScopeOpt,
    out: Annotated[Path, typer.Option("--out", help="taxonomy.json (private, untracked).")],
    items: Annotated[
        Path | None,
        typer.Option(
            "--items",
            help="items.jsonl of dossier-extract. Optional with --families: a label"
            " without any item left is then refused.",
        ),
    ] = None,
    families: Annotated[
        bool, typer.Option("--families", help="Add a families mapping to the --out taxonomy.")
    ] = False,
    from_raw: Annotated[
        Path | None,
        typer.Option(
            "--from-raw",
            help="Validate this saved <out>.rejected-*.json; no model call, no spend. For a refused"
            " --extend answer also give --extend with the file that run wrote.",
        ),
    ] = None,
    extend: Annotated[
        Path | None,
        typer.Option(
            "--extend",
            help="Keep the labels and assignments of this taxonomy; ask only for items it has not"
            f" considered, in batches of {capability_extend_mod.BATCH_ITEMS}: one call for"
            " services, one for sectors. Exit 2 if a call failed, 1 if the spend cap stopped"
            " the run: run again with --extend on the new file, which asks only what is missing."
            " Refused answers are saved: --from-raw.",
        ),
    ] = None,
    fill_gaps: Annotated[
        Path | None,
        typer.Option(
            "--fill-gaps",
            help="Taxonomy with a judge record. Asks, per provider (at most"
            f" {capability_gaps_mod.CALL_ITEMS} items a call), which of its --items support the"
            " labels it has no item for. --out gets the proposed pairs only, unchecked: give it"
            " as the only --taxonomy to capability-judge. Exit 2 if a call failed, 1 if the"
            " spend cap stopped the run; --resume asks the rest.",
        ),
    ] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="With --fill-gaps: print the estimate only.")
    ] = False,
    resume: Annotated[
        bool,
        typer.Option("--resume", help="With --fill-gaps: ask only the calls missing in --out."),
    ] = False,
    reasoning: Annotated[
        Reasoning | None,
        typer.Option(
            "--reasoning",
            help="Switch the model's reasoning on or off in --extend and --fill-gaps calls."
            " Default: not sent, so"
            " the model's own default applies. Refused for a provider whose field is not known.",
        ),
    ] = None,
    max_usd: Annotated[float, typer.Option("--max-usd", help="Run spend cap (USD).")] = 1.0,
    max_tokens: Annotated[
        int | None,
        typer.Option(
            "--max-tokens",
            min=256,
            help="Output token limit of each call. Default:"
            f" {capability_map_mod.TAXONOMY_BASE_TOKENS} +"
            f" {capability_map_mod.TAXONOMY_TOKENS_PER_ITEM} per item asked;"
            f" {_FAMILIES_MAX_TOKENS} with --families.",
        ),
    ] = None,
) -> None:
    """One extractor-model call proposes labels; assignments are validated mechanically.

    A refused answer is kept beside ``out``; ``--from-raw`` validates it again for free.
    """
    if fill_gaps is not None and (families or extend is not None or from_raw is not None):
        typer.echo(
            "error: --fill-gaps cannot be combined with --families, --extend or --from-raw",
            err=True,
        )
        raise typer.Exit(2)
    if fill_gaps is None and (dry_run or resume):
        typer.echo(f"error: {'--dry-run' if dry_run else '--resume'} needs --fill-gaps", err=True)
        raise typer.Exit(2)
    if extend is not None and families:
        typer.echo("error: --extend cannot be combined with --families", err=True)
        raise typer.Exit(2)
    if reasoning is not None and fill_gaps is None and (extend is None or from_raw is not None):
        typer.echo("error: --reasoning needs --extend without --from-raw", err=True)
        raise typer.Exit(2)
    if from_raw is not None and families:
        typer.echo("error: --from-raw cannot be combined with --families", err=True)
        raise typer.Exit(2)
    if families:
        _capability_families(
            scope,
            out,
            items,
            max_usd=min(max_usd, 0.5),
            max_tokens=_FAMILIES_MAX_TOKENS if max_tokens is None else max_tokens,
        )
        return
    if items is None:
        typer.echo("error: --items is required without --families", err=True)
        raise typer.Exit(2)
    if from_raw is not None:
        if extend is not None:
            _extend_from_raw(from_raw, extend, items, out)
        else:
            _taxonomy_from_raw(from_raw, items, out)
        return
    settings = _load(scope)
    extractor = _taxonomy_extractor(settings)
    verified = capability_map_mod.load_items(items.read_text(encoding="utf-8").splitlines())
    if not verified:
        typer.echo("error: no verified items", err=True)
        raise typer.Exit(2)
    if fill_gaps is not None:
        _taxonomy_fill_gaps(
            settings, extractor, fill_gaps, verified, out,
            max_usd=max_usd, max_tokens=max_tokens, reasoning=reasoning, dry_run=dry_run,
            resume=resume,
        )  # fmt: skip
        return
    if extend is not None:
        _taxonomy_extend(
            settings, extractor, extend, verified, out,
            max_usd=max_usd, max_tokens=max_tokens, reasoning=reasoning,
        )  # fmt: skip
        return
    fitting = capability_map_mod.taxonomy_max_tokens(len(verified))
    if max_tokens is None:
        max_tokens = fitting
    elif max_tokens < fitting:
        typer.echo(
            f"warning: --max-tokens {max_tokens} is below {fitting}, the default for"
            f" {len(verified)} items; a truncated answer is paid for and lost",
            err=True,
        )
    prompt = capability_map_mod.taxonomy_prompt(verified)
    estimate = (
        estimate_tokens(prompt) * extractor.rate_in + max_tokens * extractor.rate_out
    ) / 1_000_000
    typer.echo(
        f"estimate: {len(verified)} items, up to {estimate:.4f} USD; model {extractor.model}"
        f" on provider {extractor.provider}; output limit {max_tokens} tokens;"
        f" cap {max_usd:.4f} USD"
    )
    if estimate > max_usd:
        typer.echo(f"error: estimate {estimate:.4f} USD exceeds --max-usd {max_usd:.4f}", err=True)
        raise typer.Exit(2)
    engine = _open_engine(settings)
    spend = RunSpend()
    try:
        try:
            llm = _make_dossier_llm(
                settings, engine, extractor, budget_usd=max_usd, spend=spend,
                max_tokens=max_tokens,
            )  # fmt: skip
        except (ValueError, LlmError) as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        run_id = _open_run(engine, capability_map_mod.TAXONOMY_PURPOSE)
        try:
            res = llm.complete(
                prompt,
                purpose=capability_map_mod.TAXONOMY_PURPOSE,
                run_id=run_id,
                json_schema=capability_map_mod.TAXONOMY_SCHEMA,
            )
        except LlmError as exc:
            _close_run(engine, run_id, FAILED)
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        try:
            taxonomy, dropped, ambiguous = _checked_taxonomy(res.parsed, verified)
        except capability_map_mod.TaxonomyError as exc:
            typer.echo(f"error: taxonomy rejected: {exc} (usd {res.cost:.4f})", err=True)
            raw = {
                "prompt_version": capability_map_mod.PROMPT_VERSION,
                "model": extractor.model,
                "usd": res.cost,
                "items": len(verified),
                "items_sha256": capability_map_mod.items_digest(verified),
                "answer": res.parsed,
            }
            try:
                saved = _save_rejected(out, run_id, raw)
            except OSError as err:
                typer.echo(f"error: raw answer not saved: {err}", err=True)
            else:
                typer.echo(f"raw answer saved, re-check with --from-raw {saved}", err=True)
            _close_run(engine, run_id, FAILED)
            raise typer.Exit(2) from None
        _close_run(engine, run_id, FINISHED)
    finally:
        engine.dispose()
    _write_taxonomy(
        out, taxonomy, dropped=dropped, ambiguous=ambiguous, items=verified,
        model=extractor.model, usd=res.cost,
    )  # fmt: skip


def _checked_taxonomy(
    answer: object, verified: Sequence[capability_map_mod.Item]
) -> tuple[dict[str, dict[str, list[str]]], int, int]:
    """Validated groups of a raw model answer, its dropped wrong-kind service references and its
    ambiguous service items (left without a service label)."""
    cleaned, dropped = capability_map_mod.drop_wrong_kind_services(
        capability_map_mod.resolve_refs(answer, verified), verified
    )
    cleaned, ambiguous = capability_map_mod.drop_ambiguous_services(cleaned, verified)
    return capability_map_mod.validate_taxonomy(cleaned, verified), dropped, ambiguous


def _save_rejected(out: Path, run_id: int, raw: Mapping[str, object], part: str = "") -> Path:
    """Write ``raw`` to a new ``<stem>.rejected-<run id><part>[-n].json`` beside ``out``."""
    out.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(raw, indent=2) + "\n"
    name, n = f"{out.stem}.rejected-{run_id}{part}", 1
    path = out.with_name(f"{name}.json")
    while True:  # run ids repeat across stores, so the name may be taken
        try:
            with path.open("x", encoding="utf-8") as fh:
                fh.write(text)
            return path
        except FileExistsError:
            n += 1
            path = out.with_name(f"{name}-{n}.json")


def _write_taxonomy(
    out: Path,
    taxonomy: Mapping[str, Mapping[str, Sequence[str]]],
    *,
    dropped: int,
    ambiguous: int,
    items: Sequence[capability_map_mod.Item],
    model: str,
    usd: float,
) -> None:
    """Write the ``capability-taxonomy`` document to ``out`` and print its summary line."""
    assigned = {i for ids in taxonomy["services"].values() for i in ids}
    doc = {
        "prompt_version": capability_map_mod.PROMPT_VERSION,
        "model": model,
        "usd": round(usd, 4),
        "items": len(items),
        "service_items_assigned": len(assigned),
        "service_refs_dropped": dropped,
        "service_items_ambiguous": ambiguous,  # TAX-697: left without a service label
        **taxonomy,
        "considered": [i.id for i in items],  # TAX-696: --extend does not ask these again
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    typer.echo(
        f"services={len(taxonomy['services'])} sectors={len(taxonomy['sectors'])}"
        f" assigned={len(assigned)} dropped={dropped} ambiguous={ambiguous} usd={usd:.4f}"
    )


def _taxonomy_from_raw(path: Path, items: Path, out: Path) -> None:
    """TAX-693: validate a saved refused answer against ``items``; no model, run row or spend."""

    def refuse(why: str) -> NoReturn:
        typer.echo(f"error: --from-raw {path}: {why}", err=True)
        raise typer.Exit(2)

    if path.resolve() == out.resolve():
        refuse("--out must be another file")
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        refuse(f"cannot be read: {exc}")
    if not isinstance(raw, dict) or "answer" not in raw:
        refuse("not a saved taxonomy answer")
    model, usd = raw.get("model"), raw.get("usd")
    if not isinstance(model, str):
        refuse("model is missing or malformed")
    if isinstance(usd, bool) or not isinstance(usd, int | float) or not 0 <= usd < math.inf:
        refuse("usd is missing or malformed")
    if raw.get("prompt_version") != capability_map_mod.PROMPT_VERSION:
        refuse(f"prompt version is not {capability_map_mod.PROMPT_VERSION}")
    verified = capability_map_mod.load_items(items.read_text(encoding="utf-8").splitlines())
    if raw.get("items_sha256") != capability_map_mod.items_digest(verified):
        refuse(f"answer was given for other items or another item order than {items}")
    try:
        taxonomy, dropped, ambiguous = _checked_taxonomy(raw["answer"], verified)
    except capability_map_mod.TaxonomyError as exc:
        refuse(f"taxonomy rejected: {exc}")
    _write_taxonomy(
        out, taxonomy, dropped=dropped, ambiguous=ambiguous, items=verified, model=model, usd=usd
    )


def _load_extension(
    path: Path, verified: Sequence[capability_map_mod.Item], out: Path
) -> tuple[Mapping[str, object], capability_extend_mod.Extension]:
    """Taxonomy ``path`` as the start of an extension; exit 2 if it cannot be one."""

    def refuse(why: str) -> NoReturn:
        typer.echo(f"error: --extend {path}: {why}", err=True)
        raise typer.Exit(2)

    if path.resolve() == out.resolve():
        refuse("--out must be another file")
    try:
        base = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        refuse(f"cannot be read: {exc}")
    try:
        return base, capability_extend_mod.start_extension(base, verified)
    except capability_map_mod.TaxonomyError as exc:
        refuse(f"malformed taxonomy: {exc}")


def _write_extended(
    out: Path,
    base: Mapping[str, object],
    ext: capability_extend_mod.Extension,
    verified: Sequence[capability_map_mod.Item],
    *,
    model: str | None,
    reasoning: object,
    usd: float,
    ambiguous: int,
) -> None:
    """Write the extended taxonomy; ``model`` is the one whose answer was accepted, if any."""
    models = [m for m in str(base.get("model") or "").split(", ") if m]
    if model is not None and model not in models:
        models.append(model)
    doc = {
        "prompt_version": base.get("prompt_version"),  # of the run that made the labels
        "extend_prompt_version": capability_extend_mod.EXTEND_PROMPT_VERSION,
        "extend_reasoning": reasoning,  # of this run; null = the model's default
        "model": ", ".join(models),
        "usd": round(usd, 4),  # of this run
        "items": len(verified),
        "service_items_assigned": len({i for x in ext.groups["services"].values() for i in x}),
        "service_items_ambiguous": ambiguous,  # of this run
        **ext.groups,
        "considered": [i.id for i in verified if ext.considered(i)],
        "partly_considered": ext.partly(verified),  # ids with one of their two answers, by kind
        **{k: base[k] for k in ("families", "families_prompt_version") if k in base},
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    _write_lines_atomic(out, [json.dumps(doc, indent=2) + "\n"])


def _echo_extended(
    ext: capability_extend_mod.Extension,
    verified: Sequence[capability_map_mod.Item],
    asked: Sequence[capability_map_mod.Item],
    *,
    kept: int,
    ambiguous: int,
    calls: int,
    failed: int,
    usd: float,
    not_done: int = 0,
) -> None:
    """Summary line. Each of the ``asked`` items is in at most one of ``assigned`` (has a label)
    and ``without_label`` (fully considered, no label); ``partly`` items lack one answer."""
    labelled = {i for g in ext.groups.values() for ids in g.values() for i in ids}
    without = sum(1 for i in asked if i.id not in labelled and ext.considered(i))
    partly = {i for ids in ext.partly(verified).values() for i in ids}
    typer.echo(
        f"kept={kept} left_out={ext.left_out} asked={len(asked)}"
        f" assigned={sum(1 for i in asked if i.id in labelled)} without_label={without}"
        f" partly={len(partly)} ambiguous={ambiguous} calls={calls} failed_calls={failed}"
        f" usd={usd:.4f}" + (f" not_done={not_done}" if not_done else "")
    )


def _extend_from_raw(path: Path, extend: Path, items: Path, out: Path) -> None:
    """TAX-699: validate a saved refused ``--extend`` answer again and add it to taxonomy
    ``extend``; no model, run row or spend."""

    def refuse(why: str) -> NoReturn:
        typer.echo(f"error: --from-raw {path}: {why}", err=True)
        raise typer.Exit(2)

    if path.resolve() == out.resolve():
        refuse("--out must be another file")
    verified = capability_map_mod.load_items(items.read_text(encoding="utf-8").splitlines())
    base, ext = _load_extension(extend, verified, out)
    kept = sum(1 for i in verified if ext.considered(i))
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        refuse(f"cannot be read: {exc}")
    try:
        call = capability_extend_mod.rejected_call(raw, ext, verified)
    except capability_map_mod.TaxonomyError as exc:
        refuse(str(exc))
    try:
        assigned, ambiguous = capability_extend_mod.check_call(
            call.group, raw["answer"], ext.groups, call.items
        )
    except capability_map_mod.TaxonomyError as exc:
        refuse(f"answer rejected: {exc}")
    ext.add(call, assigned)
    _write_extended(
        out, base, ext, verified,
        model=raw["model"], reasoning=raw.get("reasoning"), usd=0.0, ambiguous=ambiguous,
    )  # fmt: skip
    _echo_extended(
        ext, verified, call.items, kept=kept, ambiguous=ambiguous, calls=0, failed=0, usd=0.0
    )


def _check_reasoning(
    named: model_routing.NamedModel, reasoning: Reasoning | ReasoningEffort | None
) -> None:
    """Exit 2 when ``--reasoning`` is given and the provider's request field is not known."""
    if reasoning is not None:
        try:
            reasoning_fields(named.provider, reasoning)
        except ValueError as exc:
            typer.echo(f"error: --reasoning {reasoning}: {exc}", err=True)
            raise typer.Exit(2) from None


def _taxonomy_extend(
    settings: Settings,
    extractor: model_routing.NamedModel,
    path: Path,
    verified: Sequence[capability_map_mod.Item],
    out: Path,
    *,
    max_usd: float,
    max_tokens: int | None,
    reasoning: Reasoning | None,
) -> None:
    """TAX-696: assign the items taxonomy ``path`` has not considered to its fixed labels.

    ``out`` is written after every accepted call, so a later failure keeps what was paid for.
    A failed call does not stop the others (exit 2); the spend cap does (CAP-701, exit 1).
    """
    _check_reasoning(extractor, reasoning)
    base, ext = _load_extension(path, verified, out)
    kept = len(verified) - len(ext.ask)
    calls = capability_extend_mod.plan_calls(ext)
    _refuse_lost_labels(path, base, {c.group: ext.groups[c.group] for c in calls}, verified)
    n_batches = max((c.batch for c in calls), default=0)
    prompts = [capability_extend_mod.extend_prompt(c.group, ext.groups, c.items) for c in calls]
    fitting = [capability_map_mod.taxonomy_max_tokens(len(c.items)) for c in calls]
    limits = fitting if max_tokens is None else [max_tokens] * len(calls)
    if max_tokens is not None and max_tokens < max(fitting, default=0):
        typer.echo(
            f"warning: --max-tokens {max_tokens} is below {max(fitting)}, the default for"
            f" {max(len(c.items) for c in calls)} items; a truncated answer is paid for and lost",
            err=True,
        )
    estimate = sum(
        (estimate_tokens(p) * extractor.rate_in + limit * extractor.rate_out) / 1_000_000
        for p, limit in zip(prompts, limits, strict=True)
    )
    typer.echo(
        f"estimate: {len(ext.ask)} items in {n_batches} batches, {len(calls)} calls, up to"
        f" {estimate:.4f} USD; model {extractor.model} on provider {extractor.provider};"
        f" reasoning {reasoning or 'model default'};"
        f" output limit {max(limits, default=0)} tokens per call; cap {max_usd:.4f} USD"
    )
    if estimate > max_usd:
        typer.echo(f"error: estimate {estimate:.4f} USD exceeds --max-usd {max_usd:.4f}", err=True)
        raise typer.Exit(2)
    usd, ambiguous, failed, accepted = 0.0, 0, 0, 0
    spend = RunSpend()
    not_done: list[str] = []  # CAP-701: the calls the spend cap left, the refused one first

    def write() -> None:
        _write_extended(
            out, base, ext, verified,
            model=extractor.model if accepted else None,
            reasoning=reasoning, usd=usd, ambiguous=ambiguous,
        )  # fmt: skip

    if calls:
        engine = _open_engine(settings)
        try:
            try:  # one client per output limit; the spend counter is shared
                llms = {
                    limit: _make_dossier_llm(
                        settings, engine, extractor, budget_usd=max_usd, spend=spend,
                        max_tokens=limit, reasoning=reasoning,
                    )
                    for limit in dict.fromkeys(limits)
                }  # fmt: skip
            except (ValueError, LlmError) as exc:
                typer.echo(f"error: {exc}", err=True)
                raise typer.Exit(2) from None
            run_id = _open_run(engine, capability_extend_mod.EXTEND_PURPOSE)
            try:
                for k, (call, prompt, limit) in enumerate(zip(calls, prompts, limits, strict=True)):
                    where = f"batch {call.batch} of {n_batches}, {call.group} call"
                    try:
                        res = llms[limit].complete(
                            prompt,
                            purpose=capability_extend_mod.EXTEND_PURPOSE,
                            run_id=run_id,
                            json_schema=capability_extend_mod.call_schema(call.group),
                        )
                    except LlmBudgetExceeded:
                        not_done = [f"batch {c.batch} {c.group}" for c in calls[k:]]
                        break
                    except LlmError as exc:
                        usd += exc.cost
                        failed += 1
                        typer.echo(f"error: {where}: {exc}", err=True)
                        continue
                    usd += res.cost
                    try:
                        assigned, unclear = capability_extend_mod.check_call(
                            call.group, res.parsed, ext.groups, call.items
                        )
                    except capability_map_mod.TaxonomyError as exc:
                        failed += 1
                        typer.echo(f"error: {where}: {exc}", err=True)
                        raw = capability_extend_mod.rejected_record(
                            call, res.parsed, ext,
                            model=extractor.model, usd=res.cost, reasoning=reasoning,
                        )  # fmt: skip
                        try:
                            saved = _save_rejected(out, run_id, raw, f"-b{call.batch}-{call.group}")
                        except OSError as err:
                            typer.echo(f"error: raw answer not saved: {err}", err=True)
                        else:
                            typer.echo(
                                f"raw answer saved, re-check with --extend {out} --from-raw"
                                f" {saved} and a new --out",
                                err=True,
                            )
                        continue
                    ext.add(call, assigned)
                    ambiguous += unclear
                    accepted += 1
                    write()
            except BaseException as exc:
                _close_run_aborting(engine, run_id, exc)
                raise
            _close_run(engine, run_id, FAILED if failed or not_done else FINISHED)
        finally:
            engine.dispose()
    write()
    _echo_extended(
        ext, verified, ext.ask,
        kept=kept, ambiguous=ambiguous, calls=len(calls), failed=failed, usd=usd,
        not_done=len(not_done),
    )  # fmt: skip
    left = sum(1 for i in ext.ask if not ext.considered(i))
    if not_done:
        _echo_cap_stop(
            max_usd,
            spend.total,
            _not_done("calls", len(not_done), not_done),
            f"{left} items not fully considered; ask only what is missing with --extend {out} and"
            " a new --out",
        )
        raise typer.Exit(1)
    if failed:
        typer.echo(
            f"error: {failed} of {len(calls)} calls failed, {left} items not fully considered;"
            f" ask only what is missing with --extend {out} and a new --out",
            err=True,
        )
        raise typer.Exit(2)


def _taxonomy_fill_gaps(
    settings: Settings,
    extractor: model_routing.NamedModel,
    path: Path,
    verified: Sequence[capability_map_mod.Item],
    out: Path,
    *,
    max_usd: float,
    max_tokens: int | None,
    reasoning: Reasoning | None,
    dry_run: bool,
    resume: bool,
) -> None:
    """GAP-706: propose items for the labels of taxonomy ``path`` a provider has no item for.

    ``out`` is written after every accepted call. A failed call does not stop the others (exit 2);
    the spend cap does (exit 1). ``resume`` asks the calls ``out`` does not have yet.
    """

    def refuse(why: object) -> NoReturn:
        typer.echo(f"error: {why}", err=True)
        raise typer.Exit(2)

    _check_reasoning(extractor, reasoning)
    if path.resolve() == out.resolve():
        refuse(f"--fill-gaps {path}: --out must be another file")
    try:
        raw = path.read_bytes()
        base = json.loads(raw)
        labels, calls, left_out = capability_gaps_mod.plan_gaps(base, verified)
    except (OSError, ValueError) as exc:  # TaxonomyError is a ValueError
        refuse(f"--fill-gaps {path}: {exc}")
    params: dict[str, object] = {
        "taxonomy": hashlib.sha256(raw).hexdigest(),
        "items": capability_map_mod.items_digest(verified),
        "model": extractor.model,
        "reasoning": reasoning,
        "prompt_version": capability_gaps_mod.GAPS_PROMPT_VERSION,
        "items_per_call": capability_gaps_mod.CALL_ITEMS,
    }
    found, earlier_usd = capability_gaps_mod.Proposals(labels), 0.0
    if out.exists():
        if not resume:
            refuse(f"{out} exists; use --resume to ask only its missing calls, or a new --out")
        try:
            earlier = json.loads(out.read_text(encoding="utf-8"))
            found, earlier_usd = capability_gaps_mod.resumed(earlier, labels, calls, params)
        except (OSError, ValueError) as exc:
            refuse(f"{out}: {exc}")
    todo = [c for c in calls if c.id not in found.done]
    asked = {g: dict.fromkeys(x for c in todo for x in c.labels[g]) for g in labels}
    _refuse_lost_labels(path, base, asked, verified)
    prompts = [capability_gaps_mod.gap_prompt(c) for c in todo]
    limits = [
        capability_map_mod.taxonomy_max_tokens(len(c.items)) if max_tokens is None else max_tokens
        for c in todo
    ]
    estimate = sum(
        (estimate_tokens(p) * extractor.rate_in + limit * extractor.rate_out) / 1_000_000
        for p, limit in zip(prompts, limits, strict=True)
    )
    typer.echo(
        f"estimate: {sum(len(c.items) for c in todo)} items of {len({c.entity_id for c in todo})}"
        f" providers, {len(todo)} calls, up to {estimate:.4f} USD; model {extractor.model} on"
        f" provider {extractor.provider}; reasoning {reasoning or 'model default'};"
        f" output limit {max(limits, default=0)} tokens per call; cap {max_usd:.4f} USD"
    )
    if left_out:
        typer.echo(f"note: {left_out} item ids of the taxonomy are not in --items")
    if estimate > max_usd:
        refuse(f"estimate {estimate:.4f} USD exceeds --max-usd {max_usd:.4f}")
    if dry_run:
        return
    spend, failed = RunSpend(), 0
    not_done: list[str] = []

    def write() -> None:
        doc = {
            "prompt_version": base.get("prompt_version"),  # of the run that made the labels
            "model": extractor.model,  # proposed the pairs
            "usd": round(earlier_usd + spend.total, 4),  # of every invocation on this file
            "items": len(verified),
            **found.groups,
            "gaps": capability_gaps_mod.gaps_record(found, params),
        }
        out.parent.mkdir(parents=True, exist_ok=True)
        _write_lines_atomic(out, [json.dumps(doc, indent=2) + "\n"])

    if todo:
        engine = _open_engine(settings)
        try:
            try:  # one client per output limit; the spend counter is shared
                llms = {
                    limit: _make_dossier_llm(
                        settings, engine, extractor, budget_usd=max_usd, spend=spend,
                        max_tokens=limit, reasoning=reasoning,
                    )
                    for limit in dict.fromkeys(limits)
                }  # fmt: skip
            except (ValueError, LlmError) as exc:
                refuse(exc)
            run_id = _open_run(engine, capability_gaps_mod.GAPS_PURPOSE)
            try:
                for k, (call, prompt, limit) in enumerate(zip(todo, prompts, limits, strict=True)):
                    try:
                        res = llms[limit].complete(
                            prompt,
                            purpose=capability_gaps_mod.GAPS_PURPOSE,
                            run_id=run_id,
                            json_schema=capability_gaps_mod.ANSWER_SCHEMA,
                        )
                        capability_gaps_mod.add_answer(found, call, res.parsed)
                    except LlmBudgetExceeded:
                        not_done = [f"provider {c.entity_id} part {c.part}" for c in todo[k:]]
                        break
                    except (LlmError, capability_map_mod.TaxonomyError) as exc:
                        failed += 1
                        typer.echo(
                            f"error: provider {call.entity_id} part {call.part}: {exc}", err=True
                        )
                    write()  # also after a failed call, which can cost money
            except BaseException as exc:
                _close_run_aborting(engine, run_id, exc)
                raise
            _close_run(engine, run_id, FAILED if failed or not_done else FINISHED)
        finally:
            engine.dispose()
    write()
    count = {g: sum(map(len, found.groups[g].values())) for g in found.groups}
    dropped = " ".join(f"{k}={found.dropped[k]}" for k in capability_gaps_mod.DROPPED)
    typer.echo(
        f"providers={len({c.entity_id for c in calls})} proposed={sum(count.values())}"
        f" ({count['services']} service, {count['sectors']} sector) {dropped} calls={len(todo)}"
        f" failed_calls={failed} usd={spend.total:.4f}{_left(not_done)}"
    )
    again = "the same command with --resume asks only what is missing"
    if not_done:
        _echo_cap_stop(max_usd, spend.total, _not_done("calls", len(not_done), not_done), again)
        raise typer.Exit(1)
    if failed:
        typer.echo(f"error: {failed} of {len(todo)} calls failed; {again}", err=True)
        raise typer.Exit(2)


def _taxonomy_extractor(settings: Settings) -> model_routing.NamedModel:
    """The extractor of every ``capability-taxonomy`` call; exit 2 if unrouted or Anthropic."""
    try:
        extractor = model_routing.resolve(settings, model_routing.EXTRACTOR)
        model_routing.require_explicit_provider(settings, [extractor])
    except model_routing.ModelRoutingError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    if model_routing.is_anthropic(extractor):
        typer.echo("error: capability-taxonomy needs a non-Anthropic extractor model", err=True)
        raise typer.Exit(2)
    return extractor


def _capability_families(
    scope: Path, out: Path, items: Path | None, *, max_usd: float, max_tokens: int
) -> None:
    """Add ``families`` to taxonomy ``out``: one extractor call, validated mechanically.

    The call sends every label and no item. ``items`` only shows which labels still have one."""
    settings = _load(scope)
    extractor = _taxonomy_extractor(settings)
    if not out.exists():
        typer.echo(f"error: --families needs an existing taxonomy at {out}", err=True)
        raise typer.Exit(2)
    doc = json.loads(out.read_text(encoding="utf-8"))
    tax = {g: dict(doc.get(g) or {}) for g in ("services", "sectors")}
    if items is not None:
        verified = capability_map_mod.load_items(items.read_text(encoding="utf-8").splitlines())
        _refuse_lost_labels(out, doc, tax, verified)
    prompt = capability_map_mod.families_prompt(tax)
    estimate = (
        estimate_tokens(prompt) * extractor.rate_in + max_tokens * extractor.rate_out
    ) / 1_000_000
    typer.echo(
        f"estimate: up to {estimate:.4f} USD; model {extractor.model}"
        f" on provider {extractor.provider}; cap {max_usd:.4f}"
    )
    if estimate > max_usd:
        typer.echo(f"error: estimate {estimate:.4f} USD exceeds cap {max_usd:.4f}", err=True)
        raise typer.Exit(2)
    engine = _open_engine(settings)
    spend = RunSpend()
    try:
        try:
            llm = _make_dossier_llm(
                settings, engine, extractor, budget_usd=max_usd, spend=spend,
                max_tokens=max_tokens,
            )  # fmt: skip
        except (ValueError, LlmError) as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        run_id = _open_run(engine, capability_map_mod.FAMILIES_PURPOSE)
        try:
            res = llm.complete(
                prompt,
                purpose=capability_map_mod.FAMILIES_PURPOSE,
                run_id=run_id,
                json_schema=capability_map_mod.FAMILIES_SCHEMA,
            )
        except LlmError as exc:
            _close_run(engine, run_id, FAILED)
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        try:
            fams = capability_map_mod.validate_families(res.parsed, tax)
        except capability_map_mod.TaxonomyError as exc:
            _close_run(engine, run_id, FAILED)
            typer.echo(f"error: families rejected: {exc} (usd {res.cost:.4f})", err=True)
            raise typer.Exit(2) from None
        _close_run(engine, run_id, FINISHED)
    finally:
        engine.dispose()
    doc["families"] = fams
    doc["families_prompt_version"] = capability_map_mod.FAMILIES_PROMPT_VERSION
    doc["families_usd"] = round(res.cost, 4)
    out.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")
    typer.echo(f"families={len(fams)} usd={res.cost:.4f}")


@app.command(
    name="capability-judge",
    help="TAX-701: judge every (item, label) pair of two or more capability-taxonomy outputs twice"
    " with the judge model and write a taxonomy of the pairs supported both times (paid)."
    " --rejudge-sectors does so for the sector pairs of one judged taxonomy (TAX-705).",
)
def capability_judge_cmd(
    scope: ScopeOpt,
    items: Annotated[
        Path,
        typer.Option(
            "--items", exists=True, dir_okay=False, help="items.jsonl of dossier-extract."
        ),
    ],
    out: Annotated[
        Path,
        typer.Option(
            "--out",
            help="Judged taxonomy (private, untracked). Verdicts go to <out>.verdicts.jsonl.",
        ),
    ],
    taxonomy: Annotated[
        list[Path] | None,
        typer.Option(
            "--taxonomy",
            exists=True,
            dir_okay=False,
            help="capability-taxonomy output; give two or more with the same labels, or one that"
            " --fill-gaps wrote. An item can"
            " keep several service labels; capability-map accepts that from this command only.",
        ),
    ] = None,
    rejudge_sectors: Annotated[
        Path | None,
        typer.Option(
            "--rejudge-sectors",
            exists=True,
            dir_okay=False,
            help="Instead of --taxonomy: one taxonomy with a judge record. Only its sector pairs"
            " are judged; its service labels and other fields are written unchanged.",
        ),
    ] = None,
    skip_rejected: Annotated[
        list[Path] | None,
        typer.Option(
            "--skip-rejected",
            exists=True,
            dir_okay=False,
            help="Verdict file of an earlier run, repeatable: a pair that it did not support in"
            " every pass is neither judged nor written.",
        ),
    ] = None,
    add_to: Annotated[
        Path | None,
        typer.Option(
            "--add-to",
            exists=True,
            dir_okay=False,
            help="Judged taxonomy with the same labels: --out is this file with the supported"
            " pairs added and both sources in its judge record. With --resume on a complete"
            " verdict file there is no call.",
        ),
    ] = None,
    budget_usd: Annotated[
        float,
        typer.Option(
            "--budget-usd",
            help="Spend cap (USD) of this invocation: no call starts once it is reached. Refused"
            " if the expected cost with its margin is above it.",
        ),
    ] = 6.0,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Print calls, upper bound and expected cost only.")
    ] = False,
    resume: Annotated[
        bool,
        typer.Option("--resume", help="Ask only the batches without verdicts in the verdict file."),
    ] = False,
    drop_label: Annotated[
        list[str] | None,
        typer.Option("--drop-label", help="Leave this exact label out of judging and output."),
    ] = None,
    batch_size: Annotated[
        int, typer.Option("--batch-size", min=1, help="Pairs per call.")
    ] = label_judge_mod.BATCH_PAIRS,
    seed: Annotated[
        int, typer.Option("--seed", help="Seed of the two shuffles.")
    ] = label_judge_mod.SEED,
    max_tokens: Annotated[
        int,
        typer.Option(
            "--max-tokens",
            min=256,
            help="Output token limit of each call, reasoning included. The default is about six"
            " times the expected use of 20 pairs; a cut answer is paid for and lost.",
        ),
    ] = label_judge_mod.MAX_TOKENS,
    reasoning_effort: Annotated[
        Literal["low", "default"],
        typer.Option(
            "--reasoning-effort",
            help="Effort sent to the judge; 'default' sends nothing, so the model's own applies."
            " 'low' is refused for a provider whose field is not known.",
        ),
    ] = "low",
) -> None:
    """Print the cost figures; refuse on the expected one, else judge, store verdicts and write."""
    if (rejudge_sectors is None) == (not taxonomy):
        typer.echo("error: give either --taxonomy or --rejudge-sectors", err=True)
        raise typer.Exit(2)
    if rejudge_sectors is not None and drop_label:
        typer.echo("error: --drop-label cannot be combined with --rejudge-sectors", err=True)
        raise typer.Exit(2)
    if rejudge_sectors is not None and (skip_rejected or add_to is not None):
        typer.echo(
            "error: --skip-rejected and --add-to cannot be combined with --rejudge-sectors",
            err=True,
        )
        raise typer.Exit(2)
    run_capability_judge(
        scope, items, [rejudge_sectors] if rejudge_sectors is not None else taxonomy or [], out,
        rejudge=rejudge_sectors is not None, budget_usd=budget_usd, dry_run=dry_run, resume=resume,
        drop=drop_label or [], batch_size=batch_size, seed=seed, max_tokens=max_tokens,
        effort=None if reasoning_effort == "default" else reasoning_effort,
        skip=skip_rejected or [], add_to=add_to,
    )  # fmt: skip


def _label_judge_model(
    settings: Settings, labellers: Sequence[str], effort: ReasoningEffort | None
) -> model_routing.NamedModel:
    """The judge, of another family than the extractor and every labelling model; else exit 2."""
    try:
        # a second configured judge is compared, not called
        judge = model_routing.check_independence(settings, model_routing.JUDGE)[0]
        model_routing.require_explicit_provider(settings, [judge])
        for model in labellers:
            if model_routing.family_of(settings, model.rpartition("/")[2]) == judge.family:
                raise model_routing.ModelRoutingError(
                    f"{judge.setting} ({judge.model}) shares family {judge.family!r} with {model},"
                    " which made the labels; the judge must be another family"
                )
        if judge.rate_in <= 0 or judge.rate_out <= 0:
            raise ValueError(f"{judge.setting} ({judge.model}) needs DM_MODEL_RATES > 0")
        if effort is not None:
            try:
                reasoning_fields(judge.provider, effort)
            except ValueError as exc:
                raise ValueError(
                    f"--reasoning-effort {effort}: {exc}; 'default' sends nothing"
                ) from None
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    return judge


def run_capability_judge(
    scope: Path,
    items_path: Path,
    taxonomies: Sequence[Path],
    out: Path,
    *,
    rejudge: bool,
    budget_usd: float,
    dry_run: bool,
    resume: bool,
    drop: Sequence[str],
    batch_size: int,
    seed: int,
    max_tokens: int,
    effort: ReasoningEffort | None,
    skip: Sequence[Path],
    add_to: Path | None,
) -> None:
    """Judge the pairs of ``taxonomies`` and write the supported ones to ``out``.

    With ``rejudge`` there is one judged taxonomy: only its sector pairs are judged, and ``out`` is
    that file with the supported ones and a ``judge`` record per group. Pairs that a verdict file
    of ``skip`` rejected are left out. With ``add_to``, ``out`` is that judged taxonomy with the
    supported pairs added.

    Exit 2, before any call, on bad setup or when the expected cost times its margin exceeds
    ``budget_usd``. Each accepted batch is appended to ``<out>.verdicts.jsonl`` at once; a refused
    or failed one is asked once more after the others. If pairs stay unjudged (also because the
    spend cap or a row of failures stopped the run) ``out`` is still written and lists them, the
    run row closes ``failed`` and one stderr line names ``--resume``; exit 1.
    """

    def refuse(why: object) -> NoReturn:
        typer.echo(f"error: {why}", err=True)
        raise typer.Exit(2)

    settings = _load(scope)
    log_path = Path(f"{out}.verdicts.jsonl")
    inputs = [items_path, *taxonomies, *skip, *([add_to] if add_to is not None else [])]
    if {out.resolve(), log_path.resolve()} & {p.resolve() for p in inputs}:
        refuse("--out and its verdict file must be other files than the inputs")
    items_raw, docs, digests = items_path.read_bytes(), [], []
    for path in taxonomies:
        raw = path.read_bytes()
        digests.append(hashlib.sha256(raw).hexdigest())
        try:
            docs.append((str(path), json.loads(raw)))
        except ValueError as exc:
            refuse(f"{path}: cannot be read: {exc}")
    verified = capability_map_mod.load_items(items_raw.decode("utf-8").splitlines())
    by_id = {i.id: i for i in verified}
    try:
        if rejudge:
            runs, service_record = label_judge_mod.load_judged(*docs[0], digests[0], verified)
        else:
            runs = label_judge_mod.load_runs(docs, verified, drop)
        rejected = {p for path in skip for p in label_judge_mod.rejected_pairs(path)}
        skipped = rejected.intersection(runs.found)
        runs = dataclasses.replace(runs, found=[p for p in runs.found if p not in skipped])
        if add_to is not None:
            target_raw = add_to.read_bytes()
            try:
                target = json.loads(target_raw)
            except ValueError as exc:
                refuse(f"{add_to}: cannot be read: {exc}")
            label_judge_mod.check_target(str(add_to), target, runs)
    except label_judge_mod.LabelJudgeError as exc:
        refuse(exc)
    judge = _label_judge_model(settings, runs.models, effort)
    batches = label_judge_mod.plan(runs.found, seed=seed, batch_pairs=batch_size)
    params: dict[str, object] = {
        "items": hashlib.sha256(items_raw).hexdigest(),
        "taxonomies": digests,
        "judge": f"{judge.provider}/{judge.model}",
        "reasoning_effort": effort,
        "prompt_version": label_judge_mod.PROMPT_VERSION,
        "seed": seed,
        "batch_size": batch_size,
        "dropped_labels": sorted(set(drop)),
    }
    if skip:  # absent otherwise, so verdict files of runs without it stay as they were
        params["skipped_rejected"] = [hashlib.sha256(p.read_bytes()).hexdigest() for p in skip]
        typer.echo(f"skipped: {len(skipped)} pairs that an earlier run rejected")
    if rejudge:
        params = {"mode": label_judge_mod.REJUDGE_MODE, **params}
    if not resume and log_path.exists():
        refuse(f"{log_path} holds verdicts of an earlier run; use --resume or a new --out")
    try:
        accepted, log_end = label_judge_mod.read_verdicts(log_path, params, batches)
    except label_judge_mod.LabelJudgeError as exc:
        refuse(exc)
    todo = [b for b in batches if b.id not in accepted]
    if resume:
        typer.echo(f"resume: {len(accepted)} of {len(batches)} batches have verdicts")
    prompts = {b.id: label_judge_mod.judge_prompt(b.pairs, by_id) for b in todo}
    cost_of = functools.partial(
        label_judge_mod.estimate_usd, list(prompts.values()), rates=(judge.rate_in, judge.rate_out)
    )
    upper = 2 * cost_of([max_tokens] * len(todo))
    per_pair = label_judge_mod.EXPECTED_OUT_PER_PAIR
    expected = cost_of([min(max_tokens, per_pair * len(b.pairs)) for b in todo])
    margin = label_judge_mod.EXPECTED_COST_MARGIN
    by_group = Counter(p.group for p in runs.found)
    typer.echo(
        f"estimate: {len(runs.found)} pairs ({by_group['services']} service,"
        f" {by_group['sectors']} sector) in {label_judge_mod.PASSES} passes, {len(todo)} calls, up"
        f" to {upper:.4f} USD if every call is repeated once and uses its output limit; expected"
        f" {expected:.4f} USD, with margin {margin:.2f}: {expected * margin:.4f} USD; judge"
        f" {judge.model} on provider {judge.provider} (family {judge.family}); reasoning effort"
        f" {effort or 'model default'}; output limit {max_tokens} tokens; cap {budget_usd:.4f} USD"
    )
    typer.echo(
        f"expected cost basis: no repeats, {per_pair} output tokens per pair, from the 80 calls of"
        " TAX-700 with 20 pairs per call at low effort; another judge, effort or batch size can"
        " differ"
    )
    if expected * margin > budget_usd:
        refuse(
            f"expected cost {expected:.4f} USD x margin {margin:.2f} = {expected * margin:.4f} USD"
            f" exceeds --budget-usd {budget_usd:.4f}"
        )
    if dry_run:
        return
    spend = RunSpend()
    stopped = ""
    if todo:
        out.parent.mkdir(parents=True, exist_ok=True)
        engine = _open_engine(settings)
        try:
            try:
                llm = _make_dossier_llm(
                    settings, engine, judge, budget_usd=budget_usd, spend=spend,
                    max_tokens=max_tokens, reasoning=effort,
                )  # fmt: skip
            except (ValueError, LlmError) as exc:
                refuse(exc)
            run_id = _open_run(engine, label_judge_mod.JUDGE_PURPOSE)
            try:
                with dossier_extract_mod.open_outcome_log(log_path, log_end) as log:

                    def store(row: Mapping[str, object]) -> None:
                        log.write(json.dumps(row).encode() + b"\n")
                        log.flush()
                        os.fsync(log.fileno())

                    if not log_end:
                        store({"params": params})
                    stopped = _judge_batches(
                        llm, todo, prompts, accepted, store, run_id=run_id, spend=spend,
                        budget_usd=budget_usd,
                    )  # fmt: skip
            except BaseException as exc:
                _close_run_aborting(engine, run_id, exc)
                raise
            done = all(b.id in accepted for b in batches)
            _close_run(engine, run_id, FINISHED if done else FAILED)
        finally:
            engine.dispose()
    result = label_judge_mod.tally(runs, batches, accepted)
    counts = {
        "kept": len(result.kept),
        "rejected": len(result.rejected),
        "unjudged": len(result.unjudged),
    }
    record = {
        "model": f"{judge.provider}/{judge.model}",
        "family": judge.family,
        "prompt_version": label_judge_mod.PROMPT_VERSION,
        "passes": label_judge_mod.PASSES,
        "reasoning_effort": effort,
        "seed": seed,
        "batch_size": batch_size,
        "dropped_labels": params["dropped_labels"],
        "inputs": {"items": params["items"], "taxonomies": digests},
        "pairs": len(runs.found),
        **counts,
        "unjudged_pairs": [p.key() for p in result.unjudged],
    }
    if skip:
        record["skipped_rejected"] = {"files": params["skipped_rejected"], "pairs": len(skipped)}
    doc: dict[str, object] = {
        "prompt_version": docs[0][1].get("prompt_version"),  # of the run that made the labels
        "model": ", ".join(runs.models),  # made the labels
        "usd": round(spend.total, 4),  # of this invocation
        "items": len(verified),
    }
    if rejudge:
        doc = {
            **docs[0][1],
            **doc,
            "sectors": label_judge_mod.rejudged_sectors(docs[0][1], result),
            "judge": {"services": service_record, "sectors": record},
        }
    else:
        kept = label_judge_mod.kept_groups(runs, result)
        if add_to is None:
            doc |= {**kept, "judge": record}
        else:
            models = [m.strip() for m in target["model"].split(",")]
            doc = {
                **target,
                "model": ", ".join(dict.fromkeys([*models, *runs.models])),
                "usd": doc["usd"],
                **label_judge_mod.added_to(target, kept),
                "judge": {
                    "merged": [target["judge"], record],
                    "sources": [
                        {"taxonomy": hashlib.sha256(target_raw).hexdigest()},
                        {"taxonomies": digests},
                    ],
                },
            }
    out.parent.mkdir(parents=True, exist_ok=True)
    _write_lines_atomic(out, [json.dumps(doc, indent=2) + "\n"])
    typer.echo(
        f"pairs={len(runs.found)} "
        + " ".join(f"{k}={v}" for k, v in counts.items())
        + f" usd={spend.total:.4f}"
    )
    if result.unjudged:
        typer.echo(
            f"error: {stopped}{len(result.unjudged)} pairs unjudged"
            f" ({sum(b.id not in accepted for b in batches)} of {len(batches)} batches), listed in"
            f" {out}; the same command with --resume asks only those batches",
            err=True,
        )
        raise typer.Exit(1)


def _judge_batches(
    llm: LLM,
    todo: Sequence[label_judge_mod.Batch],
    prompts: Mapping[tuple[int, int], str],
    accepted: label_judge_mod.Accepted,
    store: Callable[[Mapping[str, object]], None],
    *,
    run_id: int,
    spend: RunSpend,
    budget_usd: float,
) -> str:
    """Ask each batch, the failed ones once more at the end; adds to ``accepted`` and ``store``.

    Returns why the run stopped early, or an empty string.
    """
    in_row = 0
    for attempt in (1, 2):
        for batch in [b for b in todo if b.id not in accepted]:
            try:
                res = llm.complete(
                    prompts[batch.id],
                    purpose=label_judge_mod.JUDGE_PURPOSE,
                    run_id=run_id,
                    json_schema=label_judge_mod.ANSWER_SCHEMA,
                )
                verdicts = label_judge_mod.check_answer(res.text, len(batch.pairs))
            except LlmBudgetExceeded:
                return (
                    f"stopped by the spend cap: cap {budget_usd:.4f} USD, spent"
                    f" {spend.total:.4f} USD; "
                )
            except (LlmError, label_judge_mod.LabelJudgeError) as exc:
                in_row += 1
                typer.echo(
                    f"warning: pass {batch.pass_no} batch {batch.number}, attempt {attempt}: {exc}",
                    err=True,
                )
                if in_row == label_judge_mod.MAX_FAILURES_IN_ROW:
                    return f"stopped after {in_row} failed calls in a row; "
                continue
            in_row = 0
            store(label_judge_mod.batch_row(batch, verdicts, usd=res.cost))
            accepted[batch.id] = verdicts
            typer.echo(
                f"pass={batch.pass_no} batch={batch.number} pairs={len(batch.pairs)}"
                f" tokens_out={res.tokens_out} spent={spend.total:.4f}"
            )
    return ""


def _identifiers(db: Path | None) -> dict[int, dict[str, str]]:
    """Entity id -> best identifier (country, confidence, source) from sqlite ``db``."""
    if db is None:
        return {}
    rank = {"high": 0, "medium": 1}
    raw = str(db).removeprefix("sqlite:///")
    try:
        con = sqlite3.connect(f"file:{raw}?mode=ro", uri=True)
        try:
            rows = con.execute(
                "SELECT entity_id, country, confidence, source FROM entity_identifier"
            ).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return {}
    out: dict[int, dict[str, str]] = {}
    for eid, country, conf, source in rows:
        cur = out.get(int(eid))
        if cur is None or rank.get(str(conf), 9) < rank.get(cur["confidence"], 9):
            out[int(eid)] = {
                "country": str(country), "confidence": str(conf), "source": str(source or ""),
            }  # fmt: skip
    return out


def _screen_statuses(db: Path) -> dict[int, tuple[str, str]]:
    """SCREENMAP-684: entity id -> (primary_domain, status) from sqlite ``db``; exit 2 if unread.

    ``record_screen_result`` moves ``entity.status`` with each verdict, so the status is the
    latest screen verdict.
    """
    raw = str(db).removeprefix("sqlite:///")
    if not Path(raw).is_file():
        typer.echo(f"error: screen db not found: {raw}", err=True)
        raise typer.Exit(2)
    try:
        con = sqlite3.connect(f"file:{raw}?mode=ro", uri=True)
        try:
            rows = con.execute("SELECT id, primary_domain, status FROM entity").fetchall()
        finally:
            con.close()
    except sqlite3.Error as exc:
        typer.echo(f"error: cannot read screen db: {exc}", err=True)
        raise typer.Exit(2) from None
    return {int(i): (str(d or ""), str(s or "")) for i, d, s in rows}


def _present_chunk_sql(con: sqlite3.Connection) -> str:
    """:data:`PRESENT_CHUNK_SQL`, or a true value for a store from before ``parsed_chunks``, which
    cannot hold kept old chunks."""
    columns = {row[1] for row in con.execute("PRAGMA table_info(snapshot)")}
    return PRESENT_CHUNK_SQL if "parsed_chunks" in columns else "1"


def _snapshot_text(con: sqlite3.Connection, snapshot_id: int | None) -> str | None:
    """Text of one snapshot; overlap of chunks is skipped within one document page.

    A repeated overlap would start inside a line and make that line look unique.
    """
    parts: list[str] = []
    end, last = 0, None
    for body, start, stop, page in con.execute(
        "SELECT text, char_start, char_end, page FROM chunk c WHERE snapshot_id = ?"
        f" AND {_present_chunk_sql(con)} ORDER BY seq",
        (snapshot_id,),
    ):
        if page != last:
            end, last = 0, page
        if parts and start >= end:
            parts.append("\n")
        parts.append(str(body)[max(0, end - start) :])
        end = max(end, stop)
    return "".join(parts) or None


def _cited_text(
    con: sqlite3.Connection, url: str, sha256: str | None, snapshot_id: int | None
) -> str | None:
    """Text of that snapshot of ``url``, else of the first one with the same content digest."""
    if snapshot_id is not None:
        cited = con.execute(
            "SELECT sha256 FROM snapshot WHERE id = :i AND (final_url = :u OR url = :u)",
            {"i": snapshot_id, "u": url},
        ).fetchone()
        if cited is None:  # not a snapshot of this page: another store
            return None
        if text := _snapshot_text(con, snapshot_id):
            return text
        sha256 = cited[0]
    if not sha256:
        return None
    (same,) = con.execute(
        "SELECT MIN(s.id) FROM snapshot s"
        " WHERE (s.final_url = :u OR s.url = :u) AND s.sha256 = :h"
        " AND EXISTS (SELECT 1 FROM chunk c WHERE c.snapshot_id = s.id"
        f" AND {_present_chunk_sql(con)})",
        {"u": url, "h": sha256},
    ).fetchone()
    return _snapshot_text(con, same)


def _with_unit_rows[T](
    declared: Path,
    db: Path | None,
    ids: Collection[int],
    apply: Callable[
        [Mapping[int, unit_rows_mod.UnitRow], Callable[[str, str | None, int | None], str | None]],
        T,
    ],
) -> T:
    """``apply(units, page_text)`` for the private declaration ``declared``; exit 2 on any error.

    ``page_text(url, sha256, snapshot_id)`` reads sqlite ``db``: the text of that snapshot when it
    is one of ``url``, else of the first snapshot of ``url`` with the same content digest, so a
    statement is judged on the page version it cites, also when that version's text is stored
    under an identical snapshot.

    UNIT-702: each unit also gets the repeated blocks of its entity's stored pages. They are read
    once per declared entity, one snapshot at a time; only line digests are kept.
    """
    if db is None:
        typer.echo("error: --unit-rows reads page text and needs --entity-names-db", err=True)
        raise typer.Exit(2)
    try:
        units = unit_rows_mod.load_unit_rows(declared.read_text(encoding="utf-8"), ids)
    except (OSError, UnicodeDecodeError, unit_rows_mod.UnitRowsError) as exc:
        typer.echo(f"error: unit rows: {exc}", err=True)
        raise typer.Exit(2) from None
    raw = str(db).removeprefix("sqlite:///")
    try:
        con = sqlite3.connect(f"file:{raw}?mode=ro", uri=True)
        try:

            def entity_pages(entity_id: int) -> Iterator[Iterator[str]]:
                """Per stored page of the entity, the texts of its versions."""
                versions: dict[str, list[int]] = {}
                for sid, url in con.execute(
                    "SELECT id, COALESCE(final_url, url) FROM snapshot WHERE entity_id = ?",
                    (entity_id,),
                ):
                    versions.setdefault(unit_rows_mod.url_key(url), []).append(sid)
                for sids in versions.values():
                    yield (text for sid in sids if (text := _snapshot_text(con, sid)))

            def page_text(url: str, sha256: str | None, snapshot_id: int | None) -> str | None:
                return _cited_text(con, url, sha256, snapshot_id)

            units = {
                eid: dataclasses.replace(
                    unit, repeated=unit_rows_mod.repeated_blocks(entity_pages(eid))
                )
                for eid, unit in units.items()
            }
            return apply(units, page_text)
        finally:
            con.close()
    except sqlite3.Error as exc:
        typer.echo(f"error: cannot read page text: {exc}", err=True)
        raise typer.Exit(2) from None


def _apply_unit_rows(
    declared: Path,
    db: Path | None,
    ids: Sequence[int],
    verified: Sequence[capability_map_mod.Item],
) -> tuple[list[capability_map_mod.Item], dict[int, dict[str, int]], str]:
    """UNIT-698: ``verified`` under the unit-row rule, its counts per row, the rule's digest."""
    (kept, counts), digest = _with_unit_rows(
        declared,
        db,
        ids,
        lambda units, page_text: (
            unit_rows_mod.filter_items(
                verified, units, lambda item: page_text(item.url, item.sha256, None)
            ),
            unit_rows_mod.declaration_digest(units),
        ),
    )
    for eid, n in sorted(counts.items()):
        typer.echo(
            f"unit row {eid}: excluded {n['items_excluded']} of {n['items']} items and"
            f" {n['pages_excluded']} of {n['pages']} pages (no stored page text:"
            f" {n['items_without_page_text']} items, {n['pages_without_text']} pages)",
            err=True,
        )
    return kept, counts, digest


_PAGE_COLUMNS: Final = {
    "snapshot": frozenset({"id", "url", "final_url", "sha256", "content_type"}),
    "chunk": frozenset({"snapshot_id", "seq", "text", "page", "char_start", "char_end"}),
}


def _need_store_for_documents(declared: Path | None, db: Path | None) -> None:
    if declared is not None and db is None:
        typer.echo("error: --accepted-documents needs --entity-names-db", err=True)
        raise typer.Exit(2)


type _CitedTypes = Callable[[str, str | None, int | None], Collection[str]]
type _CitedText = Callable[[str, str | None, int | None], str | None]
type _Accepted = Mapping[int, Collection[str]]


def _with_documents[T](
    declared: Path | None,
    db: Path,
    names: Mapping[str, tuple[str, str]],
    ids: Collection[int],
    apply: Callable[
        [Mapping[int, document_owner_mod.ProviderNames], _Accepted, _CitedTypes, _CitedText], T
    ],
) -> tuple[T | None, str, _Accepted]:
    """``apply(names, accepted, content_types, page_text)`` for the document rule (PDF-702).

    ``names`` are (name, domain) of the store, ``declared`` the accepted documents; exit 2 when
    they or the store cannot be read. The readers take the address, sha256 and snapshot id of a
    citation, as :func:`_cited_text`. A store without the page tables checks nothing: with a
    declaration that is an error, else the result is ``None`` with the reason. Also returns the
    accepted addresses.
    """
    accepted: _Accepted = {}
    if declared is not None:
        try:
            accepted = document_owner_mod.load_accepted(declared.read_text(encoding="utf-8"), ids)
        except (OSError, UnicodeDecodeError, document_owner_mod.DocumentsError) as exc:
            typer.echo(f"error: accepted documents: {exc}", err=True)
            raise typer.Exit(2) from None
    raw = str(db).removeprefix("sqlite:///")
    try:
        con = sqlite3.connect(f"file:{raw}?mode=ro", uri=True)
        try:

            def columns(table: str) -> set[str]:
                return {str(row[1]) for row in con.execute(f"PRAGMA table_info({table})")}

            missing = [
                f"{table}.{column}"
                for table, needed in _PAGE_COLUMNS.items()
                for column in sorted(needed - columns(table))
            ]
            if missing:
                reason = f"the store has no {', '.join(missing)}"
                if declared is not None:
                    typer.echo(f"error: accepted documents: {reason}", err=True)
                    raise typer.Exit(2)
                return None, reason, accepted
            legal: dict[int, list[str]] = {}
            if {"entity_id", "legal_name", "confidence"} <= columns("entity_identifier"):
                for eid, name, confidence in con.execute(
                    "SELECT entity_id, legal_name, confidence FROM entity_identifier"
                    " WHERE legal_name IS NOT NULL ORDER BY entity_id, legal_name"
                ):  # a low-confidence identifier can be another company's
                    if confidence in capability_map_mod.CHECKABLE_CONFIDENCE:
                        legal.setdefault(int(eid), []).append(str(name))

            def content_types(url: str, sha256: str | None, snapshot_id: int | None) -> set[str]:
                key, value = ("id", snapshot_id) if snapshot_id is not None else ("sha256", sha256)
                return {
                    str(kind)
                    for (kind,) in con.execute(
                        "SELECT DISTINCT content_type FROM snapshot"
                        f" WHERE (final_url = :u OR url = :u) AND {key} = :v",
                        {"u": url, "v": value},
                    )
                }

            result = apply(
                {
                    e: document_owner_mod.provider_names(*names[str(e)], legal.get(e, []))
                    for e in ids
                    if str(e) in names
                },
                accepted,
                content_types,
                lambda url, sha256, snapshot_id: _cited_text(con, url, sha256, snapshot_id),
            )
            return result, "", accepted
        finally:
            con.close()
    except sqlite3.Error as exc:
        typer.echo(f"error: cannot read page text: {exc}", err=True)
        raise typer.Exit(2) from None


def _document_line(eid: int, n: Mapping[str, int], what: str) -> str:
    """The stderr line of one provider under the document rule; ``what`` is what was judged."""
    return (
        f"documents of entity {eid}: held back {n['pdfs_held']} of {n['pdfs']} PDFs and"
        f" {n['items_held']} of {n['items_on_pdfs']} {what} on PDFs (text does not name the"
        f" provider); accepted by declaration: {n['items_accepted_by_declaration']} {what};"
        f" not checked: {n['items_not_checked']} {what}"
    )


def _unused_documents(accepted: _Accepted, cited: Collection[tuple[int, str]], what: str) -> None:
    for eid, urls in sorted(accepted.items()):
        if unused := sum(1 for url in urls if (eid, url) not in cited):
            typer.echo(
                f"warning: entity {eid}: {unused} accepted document(s) cited by no {what}", err=True
            )


def _hold_unnamed_pdfs(
    declared: Path | None,
    db: Path,
    names: Mapping[str, tuple[str, str]],
    ids: Collection[int],
    verified: Sequence[capability_map_mod.Item],
) -> tuple[
    list[capability_map_mod.Item], dict[str, object], dict[int, list[capability_map_mod.Item]]
]:
    """PDF-702: ``verified`` without items from stored PDFs that do not name the provider.

    Also returns the ``pdf_owner`` report (without its list of documents) and the held items per
    provider. Arguments and errors are those of :func:`_with_documents`; when the store checks
    nothing, a warning says so and every item is counted as not checked.
    """
    found, reason, accepted = _with_documents(
        declared,
        db,
        names,
        ids,
        lambda owners, accepted, content_types, page_text: document_owner_mod.filter_items(
            verified,
            owners,
            accepted,
            lambda item: content_types(item.url, item.sha256, None),
            lambda item: page_text(item.url, item.sha256, None),
        ),
    )
    if found is None:
        typer.echo(
            f"warning: {reason}: no cited PDF was checked for naming the provider;"
            f" {len(verified)} items are not checked",
            err=True,
        )
        unchecked = Counter(i.entity_id for i in verified)
        entities = {str(e): {"items_not_checked": n} for e, n in sorted(unchecked.items())}
        return list(verified), {"not_run": reason, "entities": entities}, {}
    kept, counts, held = found
    for eid, n in counts.items():
        typer.echo(_document_line(eid, n, "items"), err=True)
    cited = {(i.entity_id, unit_rows_mod.url_key(i.url)) for i in verified}
    _unused_documents(accepted, cited, "item")
    by_entity: dict[int, list[capability_map_mod.Item]] = {}
    for item in held:
        by_entity.setdefault(item.entity_id, []).append(item)
    return kept, {"entities": {str(e): n for e, n in counts.items()}}, by_entity


def _held_documents(
    held: Mapping[int, Sequence[capability_map_mod.Item]], lines: Iterable[str]
) -> list[dict[str, object]]:
    """Per held-back document: provider, address, statements read from it, accepted ones held."""
    accepted = Counter(
        (eid, unit_rows_mod.url_key(i.url)) for eid, items in held.items() for i in items
    )
    versions = {(eid, i.url, i.sha256) for eid, items in held.items() for i in items}
    rows: Counter[tuple[int, str]] = Counter()
    for line in lines:
        row = json.loads(line) if line.strip() else {}
        if not row:
            continue
        eid, url = int(row["entity_id"]), str(row.get("url", ""))
        if (eid, url, str(row.get("sha256") or "")) in versions:
            rows[eid, unit_rows_mod.url_key(url)] += 1
    return [
        {"entity_id": eid, "url": url, "items": rows[eid, url], "items_accepted": n}
        for (eid, url), n in sorted(accepted.items())
    ]


def _unit_page_warning(page: str, option: str, found: str | None, expected: str | None) -> None:
    """UNIT-701: warn when ``page`` carries another unit-row digest than ``expected``."""
    if found == expected:
        return
    how = (
        "without the unit-row rule; it may show evidence about the group"
        if found is None
        else "with a different declaration; its evidence may not follow this one"
    )
    typer.echo(
        f"warning: unit rows: {page} ({option}) was rendered {how}"
        " (render it again with mosaic --unit-rows and this declaration)",
        err=True,
    )


def _apply_unit_assessments(
    declared: Path,
    db: Path | None,
    pack: ScopePack,
    score_rows: Sequence[Mapping[str, Any]],
    export_rows: Sequence[Mapping[str, Any]],
    ids: Collection[int],
    report: Collection[str] | None = None,
) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]], set[str], str]:
    """UNIT-699: scores and export rows under the rule, the declared entity ids, the rule's digest.

    The counts go to stderr; ``report`` limits them to these entity ids.
    """
    criteria = [(t.id, c) for t in pack.rubric.topics for c in t.criteria]
    presence = {c.id for _, c in criteria if c.answer == PRESENCE}
    (rows, counts, hit), digest = _with_unit_rows(
        declared,
        db,
        ids,
        lambda units, page_text: (
            unit_rows_mod.filter_assessments(
                export_rows, units, lambda url, snapshot: page_text(url, None, snapshot), presence
            ),
            unit_rows_mod.declaration_digest(units),
        ),
    )
    for eid, n in sorted(counts.items()):
        if report is not None and str(eid) not in report:
            continue
        typer.echo(
            f"unit row {eid}: excluded {n['criteria_excluded']} of {n['criteria']} criteria and"
            f" {n['evidence_excluded']} of {n['evidence']} evidence rows (no stored page text:"
            f" {n['criteria_without_text']} criteria, {n['evidence_without_text']} evidence rows);"
            f" {n['criteria_partly']} criteria keep a status with part of their evidence;"
            f" {n['facts_excluded']} facts excluded",
            err=True,
        )
    scores = unit_rows_mod.withhold_scores(score_rows, hit, {c.id: t for t, c in criteria})
    return scores, rows, {str(eid) for eid in counts}, digest


def _apply_page_rules(
    unit_rows: Path | None,
    documents: Path | None,
    db: Path | None,
    pack: ScopePack,
    score_rows: Sequence[Mapping[str, Any]],
    export_rows: Sequence[Mapping[str, Any]],
    ids: Collection[int],
    report: Collection[str] | None = None,
) -> tuple[list[Mapping[str, Any]], list[Mapping[str, Any]], set[str], str | None, set[str]]:
    """Scores and export rows of ``mosaic`` and ``compare`` under the unit rule and, after it, the
    document rule (PDF-705), so that an evidence row is removed and counted once.

    Also returns the declared entity ids, the digest of their declaration, and the ids that lost
    evidence to the document rule. That rule needs ``db``, reads only the entities of
    ``score_rows`` and writes its counts to stderr; ``ids`` are those a declaration may name.
    """
    scores, rows = list(score_rows), list(export_rows)
    declared: set[str] = set()
    digest: str | None = None
    if unit_rows is not None:
        scores, rows, declared, digest = _apply_unit_assessments(
            unit_rows, db, pack, scores, rows, ids, report
        )
    if db is None:
        return scores, rows, declared, digest, set()
    criteria = [(t.id, c) for t in pack.rubric.topics for c in t.criteria]
    presence = {c.id for _, c in criteria if c.answer == PRESENCE}
    on_page = {unit_rows_mod.row_entity(r) for r in scores} - {-1}
    found, reason, accepted = _with_documents(
        documents,
        db,
        _private_entity_names(db, []),  # only to look for them in the text; not shown here
        ids,
        lambda owners, accepted, content_types, page_text: document_owner_mod.filter_assessments(
            rows, on_page, owners, accepted, content_types, page_text, presence
        ),
    )
    cited = [
        (eid, unit_rows_mod.url_key(str(ev.get("url") or "")))
        for r in rows
        if (eid := unit_rows_mod.row_entity(r)) in on_page
        for ev in r.get("evidence") or []
    ]
    if found is None:
        typer.echo(
            f"warning: {reason}: no cited PDF was checked for naming the provider;"
            f" {len(cited)} evidence rows are not checked",
            err=True,
        )
        return scores, rows, declared, digest, set()
    rows, counts, hit = found
    for eid, n in counts.items():
        typer.echo(
            f"{_document_line(eid, n, 'evidence rows')}; {n['criteria_excluded']} criteria"
            f" left without evidence, {n['criteria_partly']} with part of it",
            err=True,
        )
    _unused_documents(
        {e: urls for e, urls in accepted.items() if e in on_page}, set(cited), "evidence row"
    )
    topic_of = {c.id: t for t, c in criteria}
    scores = unit_rows_mod.withhold_scores(scores, hit, topic_of, "document_withheld")
    return scores, rows, declared, digest, {str(eid) for eid in hit}


def _stored_facts(db: Path, ids: Sequence[int]) -> dict[int, dict[str, Any]]:
    """EXPORT-705: current facts of ``ids`` from sqlite ``db``, as ``export`` writes them.

    Read-only, one query batch (:func:`_entity_facts`); a store without the fact table has none.
    A store that cannot be read exits 2: its facts would be missing without a sign.
    """
    raw = str(db).removeprefix("sqlite:///")
    engine = create_db_engine(f"sqlite:///file:{Path(raw).resolve()}?mode=ro&uri=true")
    try:
        with Session(engine) as session:
            if not inspect(session.connection()).has_table(AttributeValueRow.__tablename__):
                return {}
            return _entity_facts(session, ids)
    except SQLAlchemyError as exc:
        typer.echo(
            f"error: cannot read stored facts: {getattr(exc, 'orig', None) or exc}", err=True
        )
        raise typer.Exit(2) from None
    finally:
        engine.dispose()


def _facts_outside_export(
    db: Path, ids: Sequence[int], rows: Iterable[Mapping[str, Any]], units: Collection[int]
) -> list[Mapping[str, Any]]:
    """EXPORT-705: ``{entity_id, facts}`` rows for the entities of ``ids`` without export facts.

    ``export`` writes facts only on assessment rows, so an entity without any has its stored facts
    nowhere else. An entity with facts in the export keeps exactly those; when the store has other
    values for it, a warning says so and nothing is merged. Entities in ``units`` (declared unit
    rows) get only register facts (:func:`core.unit_rows.filter_facts`); ``rows`` are the export
    rows before that rule. The result has no criterion and no status: it is no assessment.
    """

    def shown(facts: Mapping[str, Any]) -> dict[str, tuple[object, object, object]]:
        return {
            k: (f.get("value"), f.get("unit"), f.get("basis") or "stated") for k, f in facts.items()
        }

    exported: dict[int, dict[str, Any]] = {}
    for row in rows:
        if isinstance(row.get("facts"), Mapping):
            for key, fact in row["facts"].items():  # the first one is shown, as in fact_columns
                if isinstance(fact, Mapping):
                    exported.setdefault(unit_rows_mod.row_entity(row), {}).setdefault(key, fact)
    stored = _stored_facts(db, ids)
    differ = sum(1 for e, f in stored.items() if e in exported and shown(f) != shown(exported[e]))
    if differ:
        typer.echo(
            f"warning: stored facts of {differ} provider(s) differ from the export;"
            " those of the export are shown",
            err=True,
        )
    missing = [{"entity_id": e, "facts": f} for e, f in sorted(stored.items()) if e not in exported]
    kept, counts = unit_rows_mod.filter_facts(missing, units)
    added = [r for r in kept if r["facts"]]
    left_out = sum(counts.values())
    if missing:
        typer.echo(
            f"stored facts: {sum(len(r['facts']) for r in added)} added for {len(added)}"
            f" provider(s) without facts in the export; {left_out} left out of unit rows"
            " (not from a register)",
            err=True,
        )
    return added


def _load_scope_lines(
    lines: Path | None, rules: Path | None
) -> (
    tuple[
        scope_lines_mod.ScopeFile,
        list[scope_lines_mod.ColumnRule],
        scope_lines_mod.LinkCheck | None,
    ]
    | None
):
    """SCOPE-707: both files of the register's scope documents, or neither; exit 2 otherwise.

    The last value is how the links were checked, None when the rules file does not say.
    """
    if lines is None and rules is None:
        return None
    if lines is None or rules is None:
        typer.echo("error: --scope-lines and --scope-columns need each other", err=True)
        raise typer.Exit(2)
    try:
        with lines.open(encoding="utf-8") as rows:
            found = scope_lines_mod.load_scope_file(rows)
        text = rules.read_text(encoding="utf-8")
        return (
            found,
            scope_lines_mod.load_column_rules(text),
            scope_lines_mod.load_link_check(text),
        )
    except (OSError, UnicodeDecodeError, scope_lines_mod.ScopeLinesError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None


@app.command(
    name="scope-lines",
    help="SCOPE-707: read the stored scope documents of every active accreditation into lines.",
)
def scope_lines_cmd(
    scope: Annotated[Path, typer.Option("--scope", help="Scope pack with the register source.")],
    source: Annotated[str, typer.Option("--source", help="Register source id (sources.yaml).")],
    entity_names_db: Annotated[
        Path,
        typer.Option("--entity-names-db", help="sqlite store (names, identifiers), read-only."),
    ],
    documents: Annotated[Path, typer.Option("--documents", help="Folder with the stored PDFs.")],
    receipts: Annotated[
        Path, typer.Option("--receipts", help="CSV file,url,retrieved_utc,sha256 of the PDFs.")
    ],
    layout: Annotated[
        Path, typer.Option("--layout", help="Private JSON: the words of the register's tables.")
    ],
    check_date: Annotated[str, typer.Option("--check-date", help="YYYY-MM-DD of the check.")],
    out: Annotated[Path, typer.Option("--out", help="Output JSON Lines (private).")],
) -> None:
    """One ``provider`` row per entity (register outcome) and one ``line`` row per scope line.

    Entities are matched by :func:`core.claim_check.check_entity`, the rule of ``verify-claims``,
    for every standard: an entry of another legal entity is not a match. A document belongs to a
    matched entry when its file name starts with the entry's id (the part before ``/``). It must
    have its recorded sha256 and name the id in its text; else exit 2, and nothing is written. One
    document is in memory at a time.
    """

    def refuse(why: object) -> NoReturn:
        typer.echo(f"error: {why}", err=True)
        raise typer.Exit(2)

    pack = _load_pack_or_exit(scope)
    try:
        day = date.fromisoformat(check_date)
        check = _open_claim_register(pack, source)
        rules = scope_lines_mod.load_layout(layout.read_text(encoding="utf-8"))
        with receipts.open(encoding="utf-8", newline="") as file:
            stored = [(Path(r["file"]).name, r) for r in csv.DictReader(file)]
    except (RegisterError, ScopePackError, OSError, KeyError, ValueError) as exc:
        refuse(exc)
    if check.register is None:
        refuse(f"register {source}: {check.refused}")
    raw = str(entity_names_db).removeprefix("sqlite:///")
    engine = create_db_engine(f"sqlite:///file:{Path(raw).resolve()}?mode=ro&uri=true")
    rows: list[dict[str, object]] = []
    totals: Counter[str] = Counter()
    try:
        for page in batched(iter_entities(engine, pack.scope.id), 500):
            ids = [e.id for e in page]
            presences, identifiers = presences_many(engine, ids), identifiers_many(engine, ids)
            for entity in page:
                outcome, details = check_entity(
                    check,
                    entity.name,
                    presences.get(entity.id, ()),
                    identifiers.get(entity.id, ()),
                    day,
                )
                rows.append({
                    "kind": scope_lines_mod.PROVIDER, "entity_id": entity.id, "outcome": outcome,
                    "reason": details["reason"], "check_date": check_date,
                    "register_sha256": check.sha256,
                })  # fmt: skip
                totals[outcome] += 1
                if outcome != CONFIRMED:
                    continue
                active = {
                    str(m["register_id"]).split("/")[0]: m for m in details["matches"]
                    if m["status"] == "active"
                    and day.isoformat() <= (m["valid_until"] or day.isoformat())
                    and (m["valid_from"] or "") <= day.isoformat()
                }  # fmt: skip
                for register_id, match in sorted(active.items()):
                    own = [
                        (n, r) for n, r in stored if re.split(r"[^0-9A-Za-z-]", n)[0] == register_id
                    ]
                    if not own:
                        totals["accreditations_without_document"] += 1
                    for name, receipt in own:
                        rows += _scope_document_rows(
                            documents / name, receipt, rules, register_id, totals,
                            {"entity_id": entity.id, "register": match["register"],
                             "standard": match["scope"]},
                        )  # fmt: skip
    except SQLAlchemyError as exc:
        refuse(f"cannot read the store: {getattr(exc, 'orig', None) or exc}")
    except (OSError, ScopeDocumentError, scope_lines_mod.ScopeLinesError) as exc:
        refuse(exc)
    finally:
        engine.dispose()
    out.parent.mkdir(parents=True, exist_ok=True)
    _write_lines_atomic(out, [json.dumps(r, ensure_ascii=False) + "\n" for r in rows])
    typer.echo(" ".join(f"{k}={v}" for k, v in totals.items()))


def _scope_document_rows(
    path: Path,
    receipt: Mapping[str, str],
    layout: scope_lines_mod.Layout,
    register_id: str,
    totals: Counter[str],
    common: Mapping[str, object],
) -> list[dict[str, object]]:
    """The ``line`` rows of one stored document; one stderr line with its counts."""
    body = path.read_bytes()
    if hashlib.sha256(body).hexdigest() != receipt["sha256"]:
        raise scope_lines_mod.ScopeLinesError(f"{path.name}: sha256 differs from its receipt")
    named = False

    def pages() -> Iterator[ScopeDocumentPage]:
        nonlocal named
        for page in read_pages(io.BytesIO(body)):
            named = named or register_id in page[1]
            yield page

    found = scope_lines_mod.parse_pages(pages(), layout, register_id)
    if not named:
        raise scope_lines_mod.ScopeLinesError(f"{path.name}: does not name {register_id}")
    typer.echo(
        f"{path.name}: entity {common['entity_id']}, {found.pages} pages, {found.pages_used} of the"
        f" language read, {found.pages_with_table} with a table, {len(found.lines)} lines,"
        f" {found.ungrounded} not verbatim and dropped",
        err=True,
    )
    totals["documents"] += 1
    totals["documents_without_lines"] += not found.lines
    totals["lines"] += len(found.lines)
    totals["ungrounded"] += found.ungrounded
    return [
        {
            "kind": scope_lines_mod.LINE, **common, "register_id": register_id,
            "url": receipt["url"], "sha256": receipt["sha256"],
            "retrieved_utc": receipt["retrieved_utc"], **dataclasses.asdict(line),
        }
        for line in found.lines
    ]  # fmt: skip


_OWN_PAGES_SQL: Final = (  # every version of every own page, newest first
    "SELECT COALESCE(final_url, url), sha256, MAX(fetched_at) FROM snapshot"
    " WHERE entity_id = ? AND source_kind = ? GROUP BY 1, 2 ORDER BY 3 DESC, 1"
)


def _newest_pages(con: sqlite3.Connection, entity_id: int) -> Iterator[tuple[int, str, str, str]]:
    """(snapshot with the text, address, sha256, date) of the newest stored text of each own page.

    An identical later snapshot has no text of its own: the text is then read from the earlier one
    and dated by the later one. A page whose newest content has no text gives its older one.
    """
    done: set[str] = set()
    present = _present_chunk_sql(con)
    for url, sha, fetched in con.execute(_OWN_PAGES_SQL, (entity_id, _SOURCE_KIND)).fetchall():
        key = unit_rows_mod.url_key(url)
        if key in done:
            continue
        (with_text,) = con.execute(
            "SELECT MIN(s.id) FROM snapshot s WHERE COALESCE(s.final_url, s.url) = ?"
            " AND s.sha256 = ? AND EXISTS"
            f" (SELECT 1 FROM chunk c WHERE c.snapshot_id = s.id AND {present})",
            (url, sha),
        ).fetchone()
        if with_text is not None:
            done.add(key)
            yield int(with_text), str(url), str(sha), str(fetched)


def _page_passages(
    con: sqlite3.Connection, entity_id: int, seen: Counter[str]
) -> Iterator[dossier_extract_mod.BundlePage]:
    """The stored passages of the newest version of each own page; ``seen`` counts them."""
    for sid, url, sha, fetched in _newest_pages(con, entity_id):
        seen["pages"] += 1
        for (text,) in con.execute(
            "SELECT text FROM chunk c WHERE snapshot_id = ?"
            f" AND {_present_chunk_sql(con)} ORDER BY seq",
            (sid,),
        ):
            seen["passages"] += 1
            seen["chars"] += len(text)
            yield dossier_extract_mod.BundlePage(url, fetched, sha, str(text))


def _own_pages(con: sqlite3.Connection, entity_id: int) -> list[dict[str, object]]:
    """The newest version of each stored page: address, digest, date, ``own_site`` and ``read``.

    ``own_site`` is True on the entity's primary domain; a stored page can also be a register's.

    ``read`` is False when that version has no stored text, also where :func:`_newest_pages` gives
    an older one.
    """
    with_text = {(url, sha) for _, url, sha, _ in _newest_pages(con, entity_id)}
    row = con.execute("SELECT primary_domain FROM entity WHERE id = ?", (entity_id,)).fetchone()
    domain = str(row[0] or "").lower() if row else ""
    done: set[str] = set()
    pages: list[dict[str, object]] = []
    for url, sha, fetched in con.execute(_OWN_PAGES_SQL, (entity_id, _SOURCE_KIND)):
        key = unit_rows_mod.url_key(url)
        if key in done:
            continue
        done.add(key)
        read = (url, sha) in with_text
        own_site = site_columns_mod.on_site(url, domain)
        pages.append(
            {"url": url, "sha256": sha, "retrieved_utc": fetched, "own_site": own_site,
             "read": read}
        )  # fmt: skip
    return pages


def _mark_repeat_pages(
    pages: Sequence[dict[str, object]],
    text: Iterable[dossier_extract_mod.BundlePage],
    con: sqlite3.Connection,
) -> None:
    """Set ``read`` and ``repeats`` on unread ``pages`` whose every paragraph is in ``text``.

    The repeat removal leaves such a page without stored text. Its raw file is parsed again; a page
    that cannot be read, has no text or has a paragraph of its own stays unread.
    """

    def paragraphs(texts: Iterable[str]) -> set[str]:
        parts = (" ".join(p.split()).casefold() for t in texts for p in t.split("\n\n"))
        return {p for p in parts if p}

    blobs = FilesystemBlobStore(raw_store_root(os.environ))
    parser = _ParserByType(None)
    asked = paragraphs(p.text for p in text)
    for page in pages:
        url, sha = str(page["url"]), str(page["sha256"])
        if page["read"]:
            continue
        (kind,) = con.execute(
            "SELECT content_type FROM snapshot WHERE sha256 = ?"
            " AND COALESCE(final_url, url) = ? LIMIT 1",
            (sha, url),
        ).fetchone()
        try:
            chunks = parse_and_chunk(blobs.get(sha), content_type=kind, url=url, parser=parser)
            own = paragraphs(c.text for c in chunks)
        except (BlobStoreError, ValueError, ParseError):
            continue
        if own and own <= asked:
            page["read"] = page["repeats"] = True


def _check_own_pages(
    con: sqlite3.Connection,
    entity_id: int,
    pages: Sequence[dict[str, object]],
    blobs: FilesystemBlobStore,
) -> site_columns_mod.MissingLinks:
    """GRID-720: compare the stored text of ``pages`` with their raw files, one file at a time.

    TEXT-723: the result has the links of the same files to own pages that are not stored, and
    TEXT-725 those that a page says lead to the answer and the missing entries of its listings.
    """
    row = con.execute("SELECT primary_domain FROM entity WHERE id = ?", (entity_id,)).fetchone()
    stored = con.execute(
        "SELECT url, COALESCE(final_url, url) FROM snapshot"
        " WHERE entity_id = ? AND source_kind = ?",
        (entity_id, _SOURCE_KIND),
    )
    links = site_columns_mod.MissingLinks(
        str(row[0] or "").lower() if row else "", (str(u) for both in stored for u in both)
    )

    def raw_html(url: str, sha: str) -> tuple[str, str]:
        row = con.execute(
            "SELECT content_type FROM snapshot WHERE sha256 = ?"
            " AND COALESCE(final_url, url) = ? LIMIT 1",
            (sha, url),
        ).fetchone()
        kind, _, rest = str(row[0] if row else "").lower().partition(";")
        if kind.strip() not in ("text/html", "application/xhtml+xml"):
            return "", site_columns_mod.NOT_CHECKABLE
        try:
            body = blobs.get(sha)
        except BlobStoreError:
            return "", site_columns_mod.RAW_MISSING
        if len(body) > HTML_MAX_BYTES or body.startswith(b"%PDF"):
            return "", site_columns_mod.NOT_CHECKABLE
        charset = re.search(r"charset\s*=\s*[\"']?([^\s;\"']+)", rest)  # as HtmlParser reads it
        try:
            html = body.decode(charset[1] if charset else "utf-8", "replace")
        except LookupError:
            return "", site_columns_mod.NOT_CHECKABLE
        links.add(url, html)
        return html, ""

    text = _page_passages(con, entity_id, Counter())
    site_columns_mod.check_pages(pages, text, raw_html)
    return links


def _check_search_file(path: Path, store: Path, out: Path) -> None:
    """GRID-720: ``out``/search.jsonl is ``path`` with the page check of every record done again.

    No model is asked. A record of other pages or another text than the store has now is left
    without a check, so that it gives no state. Nothing else of a record is changed.
    """
    target = out / "search.jsonl"
    try:
        records = site_columns_mod.load_searches(path.read_text(encoding="utf-8").splitlines())
        blobs = FilesystemBlobStore(raw_store_root(os.environ))
        if target.exists():
            raise ValueError(f"{target} exists; use a new --out")
        by_entity: dict[int, list[dict[str, Any]]] = {}
        for (eid, _), record in records.items():
            by_entity.setdefault(eid, []).append(record)
        with contextlib.closing(
            sqlite3.connect(f"file:{str(store).removeprefix('sqlite:///')}?mode=ro", uri=True)
        ) as con:
            for eid, of_one in sorted(by_entity.items()):
                pages = _own_pages(con, eid)
                links = _check_own_pages(con, eid, pages, blobs)
                found = {(p["url"], p["sha256"]): p for p in pages}
                text = _page_passages(con, eid, Counter())
                now = site_columns_mod.text_digest(text)
                for record in of_one:
                    asked = record.get("pages") or []
                    stale = record.get("text_sha256") != now or (
                        {(p.get("url"), p.get("sha256")) for p in asked} != found.keys()
                    )
                    for page in asked:
                        checked = {} if stale else found[page["url"], page["sha256"]]
                        for key in ("text_check", "own_chars", "lost_chars"):
                            page.pop(key, None)
                            if key in checked:
                                page[key] = checked[key]
                    record["page_checks"] = site_columns_mod.count_checks(asked)
                    record["missing_links"] = None if stale else links.record(record["kind"])
                    typer.echo(
                        f"entity={eid} {record['kind']}: "
                        + ("not checked, the store has changed since the search" if stale
                           else json.dumps(record["page_checks"]))
                    )  # fmt: skip
    except (OSError, ValueError, BlobStoreError, sqlite3.Error) as exc:
        typer.echo(f"error: --check-pages: {exc}", err=True)
        raise typer.Exit(2) from None
    out.mkdir(parents=True, exist_ok=True)
    _write_lines_atomic(
        target, (json.dumps(r, ensure_ascii=False) + "\n" for r in records.values())
    )


def _units_of_search(
    declared: Path, store: Path, con: sqlite3.Connection, known: Collection[int]
) -> dict[int, tuple[str, int]]:
    """Per declared unit row: the digest of its declaration, and its own-site pages that count."""

    def count(
        units: Mapping[int, unit_rows_mod.UnitRow],
        page_text: Callable[[str, str | None, int | None], str | None],
    ) -> dict[int, tuple[str, int]]:
        found = {}
        for eid, unit in units.items():
            pages = [
                (str(p["url"]), str(p["sha256"]))
                for p in _own_pages(con, eid)
                if p["read"] and p["own_site"]
            ]
            n = sum(unit.counts(u, partial(page_text, u, sha, None)) is True for u, sha in pages)
            found[eid] = (unit_rows_mod.declaration_digest({eid: unit}), n)
        return found

    return _with_unit_rows(declared, store, known, count)


SITE_EXTRACT_MAX_TOKENS = 16_000
SITE_CONFIRM_MAX_TOKENS = 8_000  # as in the known-cell test of the confirming model
# Expected cost basis: means per extractor call of the first run (37 extractor and 9 judge calls,
# docs/runs/GRID-708.md), rounded up. Other models or sites with more prices can cost more.
SITE_EXPECTED_EXTRACT_OUT = 700
SITE_EXPECTED_JUDGE_IN = 500
SITE_EXPECTED_JUDGE_OUT = 150


@app.command(
    name="site-columns",
    help="GRID-708: find stated turnaround times and service prices in the stored own pages of the"
    " providers, for capability-map --site-columns. A dry run unless --live (paid).",
)
def site_columns_cmd(
    scope: ScopeOpt,
    store: Annotated[
        Path, typer.Option("--store", help="sqlite store with the page text (opened read-only).")
    ],
    out: Annotated[Path, typer.Option("--out", help="Output directory (gitignored).")],
    entity: Annotated[
        list[int] | None,
        typer.Option(
            "--entity",
            help="Ask only these entity ids. With --resume the others stored in --out stay in its"
            " files.",
        ),
    ] = None,
    live: Annotated[
        bool, typer.Option("--live", help="Call the models; else print calls and cost only.")
    ] = False,
    max_usd: Annotated[
        float,
        typer.Option(
            "--max-usd",
            help="Spend cap (USD) of this invocation: no call starts once it is reached. Refused"
            " if the expected cost is above it.",
        ),
    ] = 1.0,
    passages_per_call: Annotated[
        int, typer.Option("--passages-per-call", min=1, help="Passages per extractor call.")
    ] = 10,
    chars_per_call: Annotated[
        int, typer.Option("--chars-per-call", min=1_000, help="Characters per extractor call.")
    ] = 24_000,
    judge_max_tokens: Annotated[
        int, typer.Option("--judge-max-tokens", min=256, help="Judge output token limit.")
    ] = 8_000,
    resume: Annotated[
        bool,
        typer.Option(
            "--resume",
            help="Continue the run in --out: the answers of error-free providers are kept unpaid,"
            " and the files hold every provider stored there, whatever --entity selects.",
        ),
    ] = False,
    search: Annotated[
        bool,
        typer.Option(
            "--search",
            help="GRID-716: put the question to all stored text, not only to passages with a time"
            " or an amount, and a second time to DM_VERIFIER_MODEL (a family of its own). Writes"
            " search.jsonl for capability-map --site-search. --resume keeps every single answer.",
        ),
    ] = False,
    unit_rows: Annotated[
        Path | None,
        typer.Option(
            "--unit-rows",
            exists=True,
            help="With --search: the declaration that capability-map will get, so that the record"
            " states the unit rule of a declared row.",
        ),
    ] = None,
    repeat_pages: Annotated[
        list[int] | None,
        typer.Option(
            "--repeat-pages",
            help="With --search: an entity id whose stored pages without text may count as read if"
            " their raw file only repeats text that was searched. Declare it only after checking"
            " that the site did not answer other addresses with its start page.",
        ),
    ] = None,
    check_pages: Annotated[
        Path | None,
        typer.Option(
            "--check-pages",
            help="GRID-720: only compare the stored text of the pages of this search.jsonl with"
            " their raw files (RAW_STORE_DIR) and write it with the outcomes to a new --out. No"
            " model is asked. A record without this check gives no 'not disclosed'.",
        ),
    ] = None,
) -> None:
    """Write ``statements.jsonl``, ``outcomes.jsonl`` and ``report.json`` under ``--out``.

    With ``--search`` also ``answers.jsonl``, every model answer, and ``search.jsonl``, one record
    per provider and column (:func:`core.site_columns.search_record`). One provider's passages are
    in memory at a time. Exit 2 on bad setup or cost, 1 when the spend cap or a failed call left a
    provider undone; ``--resume`` then asks only those.

    With ``--resume`` the files hold the latest outcome of every provider in ``outcomes.jsonl``,
    whatever ``--entity`` selects. ``resume`` in the report counts those selected, ran and kept, and
    names the kept ones whose stored text is no longer what was read, or whose outcome has an error:
    their statements stay. ``spend_usd`` and ``not_done`` are of this invocation.
    """

    def refuse(why: object) -> NoReturn:
        typer.echo(f"error: {why}", err=True)
        raise typer.Exit(2)

    if check_pages is not None:
        if live or search or resume or entity or unit_rows or repeat_pages:
            refuse("--check-pages takes only --scope, --store and --out")
        _private_entity_names(store, [out])
        return _check_search_file(check_pages, store, out)
    _load_pack_or_exit(scope)
    settings = _load(scope)
    try:
        blobs = FilesystemBlobStore(raw_store_root(os.environ)) if search and live else None
    except BlobStoreError as exc:
        refuse(exc)
    try:
        judge = model_routing.check_independence(settings, model_routing.JUDGE)[0]
        extractor = model_routing.resolve(settings, model_routing.EXTRACTOR)
        confirmer = model_routing.resolve(settings, model_routing.VERIFIER) if search else None
        model_routing.require_explicit_provider(
            settings, [m for m in (extractor, judge, confirmer) if m is not None]
        )
    except model_routing.ModelRoutingError as exc:
        refuse(exc)
    if confirmer is not None and confirmer.family in ("", extractor.family, judge.family):
        refuse(
            f"{confirmer.setting} ({confirmer.model}) needs a family of its own, not"
            f" {confirmer.family or '?'!r}; extractor {extractor.family}, judge {judge.family}"
        )
    if (unit_rows is not None or repeat_pages) and not search:
        refuse("--unit-rows and --repeat-pages need --search")
    paid = [extractor, judge]
    if confirmer is not None and confirmer.provider != GATEWAY_PROVIDER:
        paid.append(confirmer)
    for m in paid:
        if m.rate_in <= 0 or m.rate_out <= 0:
            refuse(f"{m.setting} ({m.model}) needs DM_MODEL_RATES > 0")
    names = _private_entity_names(store, [out])
    unknown = sorted(set(entity or ()) - set(map(int, names)))
    if unknown:
        refuse(f"not in the store: entity {_comma(unknown)}")
    ids = sorted(set(entity or map(int, names)))
    params: dict[str, object] = {
        "extractor": f"{extractor.provider}/{extractor.model}",
        "judge": f"{judge.provider}/{judge.model}",
        "prompt_version": site_columns_mod.PROMPT_VERSION,
        "passages_per_call": passages_per_call,
        "chars_per_call": chars_per_call,
    }
    if confirmer is not None:
        params |= {
            "confirmer": f"{confirmer.provider}/{confirmer.model}",
            "confirm_passages_per_call": site_columns_mod.CONFIRM_PASSAGES,
            "confirm_chars_per_call": site_columns_mod.CONFIRM_CHARS,
            "repeat_pages": sorted(set(repeat_pages or ())),
            "unit_rows": unit_rows and hashlib.sha256(unit_rows.read_bytes()).hexdigest(),
        }
    log_path = out / "outcomes.jsonl"
    search_path, answers_path = out / "search.jsonl", out / "answers.jsonl"
    if live and not resume and (log_path.exists() or answers_path.exists()):
        refuse(f"{out} holds an earlier run; use --resume or a new --out")
    stored, log_end = _dossier_stored(out) if resume else ({}, 0)
    if any(s.params != params for s in stored.values()):
        refuse("--resume with other models, prompt or call sizes than the stored answers")
    con = sqlite3.connect(f"file:{str(store).removeprefix('sqlite:///')}?mode=ro", uri=True)
    try:

        def calls_of(
            entity_id: int, seen: Counter[str]
        ) -> list[list[dossier_extract_mod.BundlePage]]:
            stored_text = _page_passages(con, entity_id, seen)
            choose = (
                site_columns_mod.distinct_passages
                if search
                else site_columns_mod.passages_with_figures
            )
            return list(
                site_columns_mod.batches(
                    choose(stored_text), per_call=passages_per_call, max_chars=chars_per_call
                )
            )

        def confirm_calls(
            groups: Sequence[Sequence[dossier_extract_mod.BundlePage]],
        ) -> list[list[dossier_extract_mod.BundlePage]]:
            return list(
                site_columns_mod.batches(
                    (p for g in groups for p in g),
                    per_call=site_columns_mod.CONFIRM_PASSAGES,
                    max_chars=site_columns_mod.CONFIRM_CHARS,
                )
            )

        seen: Counter[str] = Counter()
        tokens: list[int] = []
        calls: list[int] = []
        digests: dict[int, str] = {}  # providers still to ask
        changed: set[int] = set()  # stored providers whose text is not what was read
        second: list[int] = []
        full_calls = 0
        for eid in ids:
            before = seen["chars"]
            groups = calls_of(eid, seen)
            full_calls += -(-(seen["chars"] - before) // chars_per_call)
            digest = dossier_extract_mod.bundle_digest([p for g in groups for p in g])
            old = stored.get(eid)
            if old is not None and old.bundle != digest:
                changed.add(eid)
            elif old is not None and old.summary.error is None:
                continue
            digests[eid] = digest
            seen["asked"] += sum(map(len, groups))
            tokens.append(sum(estimate_tokens(p.text) for g in groups for p in g))
            calls.append(len(groups))
            second.append(len(confirm_calls(groups)) if search else 0)
        rates = {
            "extract_rates": (extractor.rate_in, extractor.rate_out),
            "judge_rates": (judge.rate_in, judge.rate_out),
        }

        def cost_of(*, ext_out: int, judge_in: int, judge_out: int, judged: int) -> float:
            return dossier_extract_mod.estimate_usd(
                tokens, input_cap=10**9, prompt_overhead=800, extract_calls=calls,
                extract_out=ext_out, judge_out=judge_out, judge_calls=judged, judge_in=judge_in,
                **rates,
            )  # fmt: skip

        def confirm_cost(*, out_tokens: int) -> float:
            if confirmer is None:
                return 0.0
            return (
                (sum(tokens) + 800 * sum(second)) * confirmer.rate_in
                + sum(second) * out_tokens * confirmer.rate_out
            ) / 1e6

        upper = cost_of(
            ext_out=SITE_EXTRACT_MAX_TOKENS, judge_in=2_500, judge_out=judge_max_tokens,
            judged=site_columns_mod.JUDGE_CALLS_PER_EXTRACT * (2 if search else 1),
        ) + confirm_cost(out_tokens=SITE_CONFIRM_MAX_TOKENS)  # fmt: skip
        expected = cost_of(
            ext_out=SITE_EXPECTED_EXTRACT_OUT, judge_in=SITE_EXPECTED_JUDGE_IN,
            judge_out=SITE_EXPECTED_JUDGE_OUT, judged=1,
        ) + confirm_cost(out_tokens=SITE_EXPECTED_EXTRACT_OUT)  # fmt: skip
        which = "passages, all distinct ones," if search else "passages with a time or an amount,"
        typer.echo(
            f"{len(ids)} providers, {seen['pages']} pages, {seen['passages']} passages"
            f" ({seen['chars']} characters); to ask: {len(digests)} providers, {seen['asked']}"
            f" {which} {sum(calls)} extractor calls"
            + (f", {sum(second)} confirmer calls ({params['confirmer']})" if search else "")
            + " and"
            f" judge calls for what they find; up to {upper:.4f} USD, expected {expected:.4f} USD;"
            f" extractor {params['extractor']} (family {extractor.family}), judge"
            f" {params['judge']} (family {judge.family}); cap {max_usd:.4f} USD. All"
            f" stored text would be about {full_calls} extractor calls"
        )
        if not live:
            return
        if expected > max_usd:
            refuse(f"expected cost {expected:.4f} USD exceeds --max-usd {max_usd:.4f}")
        for eid in stored.keys() - set(ids):  # kept as well; one provider's text at a time
            text = [p for g in calls_of(eid, Counter()) for p in g]
            if dossier_extract_mod.bundle_digest(text) != stored[eid].bundle:
                changed.add(eid)
        spend = RunSpend()
        out.mkdir(parents=True, exist_ok=True)
        ran: set[int] = set()
        left: list[int] = []
        if digests:
            engine = _open_engine(settings)
            try:
                try:
                    ext_llm = _make_dossier_llm(
                        settings, engine, extractor, budget_usd=max_usd, spend=spend,
                        max_tokens=SITE_EXTRACT_MAX_TOKENS,
                    )  # fmt: skip
                    judge_llm = _make_dossier_llm(
                        settings, engine, judge, budget_usd=max_usd, spend=spend,
                        max_tokens=judge_max_tokens,
                    )  # fmt: skip
                    confirm_llm = (
                        None
                        if confirmer is None
                        else _make_dossier_llm(
                            settings, engine, confirmer, budget_usd=max_usd, spend=spend,
                            max_tokens=SITE_CONFIRM_MAX_TOKENS,
                        )
                    )  # fmt: skip
                except (ValueError, LlmError) as exc:
                    refuse(exc)
                units: dict[int, tuple[str, int]] = {}
                if unit_rows is not None:
                    units = _units_of_search(unit_rows, store, con, set(map(int, names)))
                answers: site_columns_mod.AnswerLog | None = None
                records: BinaryIO | None = None
                run_id = _open_run(engine, site_columns_mod.EXTRACT_PURPOSE)

                def ask(eid: int) -> dossier_extract_mod.EntityOutcome:
                    groups = calls_of(eid, Counter())
                    if answers is None or records is None or confirm_llm is None:
                        return site_columns_mod.run_provider(
                            eid, groups, extractor=ext_llm, judge=judge_llm, run_id=run_id,
                            catch=(LlmError,), stop=(LlmBudgetExceeded,),
                        )  # fmt: skip
                    outcome, passes = site_columns_mod.search_provider(
                        eid, groups, confirm_calls(groups), extractor=answers.wrap(ext_llm),
                        confirmer=answers.wrap(confirm_llm), judge=answers.wrap(judge_llm),
                        run_id=run_id, catch=(LlmError,), stop=(LlmBudgetExceeded,),
                    )  # fmt: skip
                    text = [p for g in groups for p in g]
                    pages = _own_pages(con, eid)
                    if eid in (repeat_pages or ()):
                        _mark_repeat_pages(pages, text, con)
                    links = None if blobs is None else _check_own_pages(con, eid, pages, blobs)
                    for column in site_columns_mod.COLUMNS:
                        # before the outcome, so that a provider kept by --resume has its records
                        record = site_columns_mod.search_record(
                            eid, column, searched_utc=datetime.now(UTC).isoformat(),
                            pages=pages, text=text,
                            passes=passes, judge_model=judge.model, unit=units.get(eid),
                            missing_links=links.record(column) if links else None,
                        )  # fmt: skip
                        records.write(json.dumps(record, ensure_ascii=False).encode() + b"\n")
                    records.flush()
                    os.fsync(records.fileno())
                    return outcome

                try:
                    with contextlib.ExitStack() as files:
                        if search:
                            raw = answers_path.read_bytes() if answers_path.exists() else b""
                            kept_answers, end = site_columns_mod.AnswerLog.read(raw)
                            answers = site_columns_mod.AnswerLog(
                                files.enter_context(
                                    dossier_extract_mod.open_outcome_log(answers_path, end)
                                ),
                                kept_answers,
                            )
                            raw = search_path.read_bytes() if search_path.exists() else b""
                            records = files.enter_context(
                                dossier_extract_mod.open_outcome_log(
                                    search_path, raw.rfind(b"\n") + 1
                                )
                            )
                        log = files.enter_context(
                            dossier_extract_mod.open_outcome_log(log_path, log_end)
                        )
                        for eid, digest in digests.items():
                            outcome = ask(eid)
                            dossier_extract_mod.append_outcome(
                                log, outcome, params=params, bundle=digest
                            )
                            ran.add(eid)
                            typer.echo(
                                f"entity={eid} proposed={outcome.proposed}"
                                f" grounded={outcome.grounded} accepted={outcome.accepted}"
                                + (f" error={outcome.error}" if outcome.error else "")
                            )
                            if outcome.error:
                                left.append(eid)
                            if outcome.stopped:
                                left += [e for e in digests if e > eid]
                                break
                except BaseException as exc:
                    _close_run_aborting(engine, run_id, exc)
                    raise
                _close_run(engine, run_id, FAILED if left else FINISHED)
            finally:
                engine.dispose()
    except sqlite3.Error as exc:
        refuse(f"cannot read page text: {exc}")
    finally:
        con.close()
    final, _ = dossier_extract_mod.read_outcomes(log_path)
    _write_lines_atomic(
        out / "statements.jsonl",
        (
            json.dumps(r, ensure_ascii=False) + "\n"
            for r in dossier_extract_mod.stored_item_rows(log_path, final)
        ),
    )
    done = [s.summary for s in final.values()]
    answers_usd: dict[str, object] = {}
    if search:
        raw = answers_path.read_bytes() if answers_path.exists() else b""
        paid_answers, _ = site_columns_mod.AnswerLog.read(raw)
        answers_usd["answers_usd"] = round(sum(a.cost for a in paid_answers.values()), 4)
        asked = site_columns_mod.load_searches(
            search_path.read_text(encoding="utf-8").splitlines() if search_path.exists() else ()
        )
        _write_lines_atomic(
            search_path,
            # a stop can leave records without an outcome: that provider is asked again
            (json.dumps(r, ensure_ascii=False) + "\n" for k, r in asked.items() if k[0] in final),
        )
    report: dict[str, object] = {
        **params,
        "providers": len(done),
        "proposed": sum(o.proposed for o in done),
        "invalid": sum(o.invalid for o in done),
        "grounded": sum(o.grounded for o in done),
        "accepted": sum(o.accepted for o in done),
        "tokens_in": sum(o.tokens_in for o in done),
        "tokens_out": sum(o.tokens_out for o in done),
        "spend_usd": round(spend.total, 4),
        **answers_usd,
        "not_done": left,
    }
    kept = [e for e in final if e not in ran]
    other_text = [e for e in kept if e in changed]
    in_error = [e for e in kept if final[e].summary.error is not None]
    if stored:
        report["resume"] = {
            "selected": len(ids),
            "ran": len(ran),
            "kept": len(kept),
            "kept_text_changed": other_text,
            "kept_in_error": in_error,
        }
    _write_atomic(out / "report.json", json.dumps(report, indent=2) + "\n")
    typer.echo(json.dumps(report, indent=2))
    for why, some in (
        ("kept, but the stored text has changed since", other_text),
        ("kept with an error", in_error),
    ):
        if some:
            typer.echo(
                f"warning: {why}: entity {_comma(some)}; --resume with these ids asks them",
                err=True,
            )
    if left:
        typer.echo(f"error: not done: entity {_comma(left)}; --resume asks them again", err=True)
        raise typer.Exit(1)


def _mark_site_search(
    path: Path,
    store: Path,
    unit_rows: Path | None,
    columns: Sequence[capability_map_mod.Column],
    ids: Sequence[int],
) -> dict[str, object]:
    """GRID-716: 'not disclosed' in the empty cells of ``columns`` that ``path`` shows searched."""
    try:
        searches = site_columns_mod.load_searches(path.read_text(encoding="utf-8").splitlines())
    except (OSError, ValueError) as exc:
        typer.echo(f"error: --site-search: {exc}", err=True)
        raise typer.Exit(2) from None
    shown = set(ids)
    searches = {k: r for k, r in searches.items() if k[0] in shown}
    declarations: dict[int, str] = {}
    if unit_rows is not None:
        declarations = _with_unit_rows(
            unit_rows,
            store,
            ids,
            lambda units, _text: {
                e: unit_rows_mod.declaration_digest({e: u}) for e, u in units.items()
            },
        )
    try:
        with contextlib.closing(
            sqlite3.connect(f"file:{str(store).removeprefix('sqlite:///')}?mode=ro", uri=True)
        ) as con:

            def stored(entity_id: int) -> tuple[set[tuple[str, str]], str]:
                pages = _own_pages(con, entity_id)
                text = _page_passages(con, entity_id, Counter())
                return (
                    {(unit_rows_mod.url_key(str(p["url"])), str(p["sha256"])) for p in pages},
                    site_columns_mod.text_digest(text),
                )

            return site_columns_mod.mark_not_disclosed(
                columns, searches, stored=stored, declarations=declarations
            )
    except sqlite3.Error as exc:
        typer.echo(f"error: --site-search: cannot read the stored pages: {exc}", err=True)
        raise typer.Exit(2) from None


def _map_site_columns(
    path: Path,
    unit_rows: Path | None,
    accepted_documents: Path | None,
    entity_names_db: Path | None,
    names: Mapping[str, tuple[str, str]],
    ids: Sequence[int],
) -> tuple[list[capability_map_mod.Column], dict[str, object]]:
    """The two columns of a ``site-columns`` file for the providers ``ids``, and their report.

    The unit rule and the document rule apply to its statements as to dossier items.
    """
    try:
        found, values = site_columns_mod.load_statements(
            path.read_text(encoding="utf-8").splitlines()
        )
    except (OSError, ValueError) as exc:
        typer.echo(f"error: --site-columns: {exc}", err=True)
        raise typer.Exit(2) from None
    shown = set(ids)
    found = [i for i in found if i.entity_id in shown]
    report: dict[str, object] = {"accepted": len(found)}
    if unit_rows is not None:
        found, report["unit_rows"], _ = _apply_unit_rows(unit_rows, entity_names_db, ids, found)
    if entity_names_db is not None:
        found, report["pdf_owner"], held = _hold_unnamed_pdfs(
            accepted_documents, entity_names_db, names, ids, found
        )
        report["held"] = sum(map(len, held.values()))
    columns = site_columns_mod.site_columns(found, values)
    report["counted"] = len(found)
    report["providers"] = {c.key: len(c.cells) for c in columns}
    return columns, report


@app.command(
    name="capability-map",
    help="CAPMAP-582: write the buyer capability map grid and entity-page profiles.",
)
def capability_map_cmd(
    items: Annotated[Path, typer.Option("--items", help="items.jsonl of dossier-extract.")],
    taxonomy: Annotated[Path, typer.Option("--taxonomy", help="capability-taxonomy output.")],
    export: Annotated[Path, typer.Option("--export", help="export JSON Lines (facts, register).")],
    out: Annotated[Path, typer.Option("--out", help="Output directory (gitignored).")],
    entity_pages: Annotated[
        Path | None, typer.Option("--entity-pages", help="Existing <id>-*.html pages to extend.")
    ] = None,
    entity_names_db: Annotated[
        Path | None,
        typer.Option(
            "--entity-names-db",
            help="sqlite store (private): names, identifiers and the stored facts of providers"
            " without facts in the export.",
        ),
    ] = None,
    before_mosaic: Annotated[
        Path | None, typer.Option("--before-mosaic", help="Old mosaic page for fill before.")
    ] = None,
    screen_db: Annotated[
        Path | None,
        typer.Option(
            "--screen-db", help="sqlite store: keep only providers whose screen status is in_scope."
        ),
    ] = None,
    unit_rows: Annotated[
        Path | None,
        typer.Option(
            "--unit-rows",
            help='Private JSON {"<entity id>": {"names": [..], "pages": [..]}}: these rows count'
            " only dossier items whose stored page (--entity-names-db) names the unit or is"
            " listed as checked.",
        ),
    ] = None,
    accepted_documents: Annotated[
        Path | None,
        typer.Option(
            "--accepted-documents",
            help='Private JSON {"<entity id>": {"accept": {"<address>": "<reason>"}}}: stored PDFs'
            " that count although their text does not name the provider. Other such PDFs are held"
            " back and listed in fill.json whenever --entity-names-db is given.",
        ),
    ] = None,
    scope_lines: Annotated[
        Path | None,
        typer.Option(
            "--scope-lines",
            help="scope-lines output: fills service cells and the accredited-capability group from"
            " the register's scope documents (needs --scope-columns).",
        ),
    ] = None,
    scope_columns: Annotated[
        Path | None,
        typer.Option(
            "--scope-columns",
            help='Private JSON {"columns": [{"label", "group": "services"|"scope", "any": [terms],'
            ' "not": [terms], "in": [fields], "where": {field: [terms]}}]}: which words of a line'
            ' support which column. Optional beside "columns": "links_checked": {"judges": number'
            ' of LLM judges, "expert": true|false, "links": number, "not_supported": number},'
            " which the method page states (the two figures together or not at all).",
        ),
    ] = None,
    site_columns: Annotated[
        Path | None,
        typer.Option(
            "--site-columns",
            help="statements.jsonl of site-columns: adds the stated turnaround time and service"
            " price as two columns, under the same unit and document rules as --items.",
        ),
    ] = None,
    site_search: Annotated[
        Path | None,
        typer.Option(
            "--site-search",
            help="search.jsonl of site-columns --search: an empty cell of the two --site-columns"
            " columns says 'not disclosed' when its record is complete and no stored page is newer"
            " (needs --entity-names-db). It still counts as blank.",
        ),
    ] = None,
    operator_statements: Annotated[
        Path | None,
        typer.Option(
            "--operator-statements",
            help="Private JSON Lines, one statement of the operator per row: entity_id, column (key"
            " or label), answer (Y, N or ?), verbatim, date, receipt (file, seen from this file's"
            " folder), sha256 of the receipt; optional value, unit, detail. Shown apart from the"
            " evidence, which it never replaces; it does not decide which columns are shown.",
        ),
    ] = None,
) -> None:
    """Grid ``capability-map.html``, profiled entity pages and ``fill.json`` under ``--out``."""
    _need_store_for_documents(accepted_documents, entity_names_db)
    if site_search is not None and (site_columns is None or entity_names_db is None):
        typer.echo("error: --site-search needs --site-columns and --entity-names-db", err=True)
        raise typer.Exit(2)
    said: list[operator_statements_mod.Statement] = []
    if operator_statements is not None:  # OPFACT-721
        if not _git_ignored(out):
            typer.echo(
                f"error: operator statements need a gitignored output; {out} is not", err=True
            )
            raise typer.Exit(2)
        try:
            said = operator_statements_mod.load_statements(operator_statements)
        except operator_statements_mod.OperatorStatementsError as exc:
            typer.echo(f"error: --operator-statements: {exc}", err=True)
            raise typer.Exit(2) from None
    register_scope = _load_scope_lines(scope_lines, scope_columns)
    verified = capability_map_mod.load_items(items.read_text(encoding="utf-8").splitlines())
    tax = json.loads(taxonomy.read_text(encoding="utf-8"))
    try:  # re-validate: the file may be stale against the items
        groups = capability_map_mod.validate_taxonomy(
            {g: [{"label": k, "item_ids": v} for k, v in dict(tax.get(g) or {}).items()]
             for g in ("services", "sectors")},
            verified,
            # TAX-702: capability-judge checked each label of an item on its own
            several_services=isinstance(tax.get("judge"), dict),
        )  # fmt: skip
    except capability_map_mod.TaxonomyError as exc:
        typer.echo(f"error: taxonomy does not match items: {exc}", err=True)
        raise typer.Exit(2) from None
    rows = [json.loads(x) for x in export.read_text(encoding="utf-8").splitlines() if x.strip()]
    rows = [r for r in rows if "publish_summary" not in r]  # last line of a gated export
    ids = sorted({int(r["entity_id"]) for r in rows} | {i.entity_id for i in verified})
    names = _private_entity_names(entity_names_db, [out]) if entity_names_db is not None else {}
    if screen_db is not None:  # SCREENMAP-684: drop providers not in_scope in the screen store
        status = _screen_statuses(screen_db)
        if names:  # cross-lineage join by id is checked on primary_domain
            bad = [e for e in ids if e in status and names.get(str(e), ("", ""))[1]
                   and names[str(e)][1] != status[e][0]]  # fmt: skip
            if bad:
                typer.echo(
                    f"error: screen db primary_domain differs for {len(bad)} provider(s); "
                    "stores cannot be joined by id",
                    err=True,
                )
                raise typer.Exit(2)
        keep = [e for e in ids if status.get(e, ("", ""))[1] == STATUS_IN_SCOPE]
        missing = sum(1 for e in ids if e not in status)
        typer.echo(
            f"screen filter: kept {len(keep)} of {len(ids)} providers "
            f"(not in_scope {len(ids) - len(keep) - missing}, no verdict {missing})",
            err=True,
        )
        kept_ids = set(keep)
        ids = keep
        verified = [i for i in verified if i.entity_id in kept_ids]
        rows = [r for r in rows if int(r["entity_id"]) in kept_ids]
    with_items = {i.entity_id for i in verified}
    unit_counts: dict[int, dict[str, int]] = {}
    unit_digest: str | None = None
    if unit_rows is not None:  # UNIT-698: a unit's row counts only the unit's own pages
        verified, unit_counts, unit_digest = _apply_unit_rows(
            unit_rows, entity_names_db, ids, verified
        )
    # PDF-702: after the unit rule, so that an item is excluded and counted once
    held: dict[int, list[capability_map_mod.Item]] = {}
    pdf_owner: dict[str, object] | None = None
    if entity_names_db is not None:
        verified, pdf_owner, held = _hold_unnamed_pdfs(
            accepted_documents, entity_names_db, names, ids, verified
        )
        with items.open(encoding="utf-8") as lines:
            pdf_owner["held"] = _held_documents(held, lines if held else ())
    elif verified:
        typer.echo(
            "note: cited PDFs were not checked for naming the provider (--entity-names-db)",
            err=True,
        )
    out.mkdir(parents=True, exist_ok=True)
    pages_out = out / "pages"
    page_of: dict[int, str] = {}
    sources: dict[int, Path] = {}
    if entity_pages is not None:
        pages_out.mkdir(exist_ok=True)
        for page in sorted(entity_pages.glob("*-*.html")):
            head = page.name.split("-", 1)[0]
            if head.isdigit() and int(head) in ids:
                sources[int(head)] = page
                page_of[int(head)] = f"pages/{page.name}"
    minimal: dict[int, str] = {}  # CAPMAP-PAGE-603: verified items, no rubric page
    if entity_pages is not None:
        # also a unit row that lost every item: its page of an earlier render must be replaced
        for e in sorted(with_items - set(sources)):
            minimal[e] = f"{e}-profile.html"
            page_of[e] = f"pages/{minimal[e]}"
    providers = [
        capability_map_mod.Provider(
            e,
            (named := names.get(str(e), (f"entity {e}", "")))[0],
            page_of.get(e, ""),
            named[1],
        )
        for e in ids
    ]
    identifiers = _identifiers(entity_names_db)
    if not identifiers and any(isinstance(r.get("register"), dict) for r in rows):
        # ACCRED-675: 'checked, not listed' and country need identifier confidence
        typer.echo(
            "warning: export has register checks but no identifiers (--entity-names-db); "
            "'checked, not listed' and country cells stay blank",
            err=True,
        )
    stored_facts: list[Mapping[str, Any]] = []
    if entity_names_db is not None:  # EXPORT-705: `export` has no row without an assessment
        stored_facts = _facts_outside_export(entity_names_db, ids, rows, unit_counts)
    rows, facts_left_out = unit_rows_mod.filter_facts(rows, unit_counts)
    for eid, n in facts_left_out.items():
        typer.echo(
            f"unit row {eid}: {n} fact(s) of the export left out (not from a register)", err=True
        )
    columns = (
        capability_map_mod.service_columns(groups, verified, "services")
        + capability_map_mod.service_columns(groups, verified, "sectors")
        + capability_map_mod.fact_columns([*rows, *stored_facts], identifiers)
        + capability_map_mod.accreditation_columns(rows, identifiers)
    )
    scope_report: dict[str, object] | None = None
    if register_scope is not None:
        scope_file, rules, _ = register_scope
        shown = set(ids)
        on_map = scope_lines_mod.ScopeFile(
            {e: p for e, p in scope_file.providers.items() if e in shown},
            [x for x in scope_file.lines if int(x["entity_id"]) in shown],
        )
        try:
            new_columns, scope_report = scope_lines_mod.apply_scope(columns, on_map, rules)
        except scope_lines_mod.ScopeLinesError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        columns += new_columns
    site_report: dict[str, object] | None = None
    if site_columns is not None:
        new_columns, site_report = _map_site_columns(
            site_columns, unit_rows, accepted_documents, entity_names_db, names, ids
        )
        columns += new_columns
    capability_map_mod.assign_families(columns, dict(tax.get("families") or {}))
    kept = capability_map_mod.select_columns(columns, providers)
    if site_search is not None and entity_names_db is not None and site_report is not None:
        site_report["search"] = _mark_site_search(
            site_search, entity_names_db, unit_rows, kept, ids
        )
    evidence = kept  # the columns without the operator's statements
    operator_report: dict[str, object] | None = None
    if operator_statements is not None:  # last, so that no rule above sees a statement
        try:
            kept, operator_report = operator_statements_mod.apply_statements(
                columns, evidence, said, set(ids)
            )
        except operator_statements_mod.OperatorStatementsError as exc:
            typer.echo(f"error: --operator-statements: {exc}", err=True)
            raise typer.Exit(2) from None
    searched = site_report.get("search") if site_report is not None else None
    left_blank = searched.get("left_blank") if isinstance(searched, dict) else None
    reasons = site_columns_mod.blank_reasons(kept, left_blank or {})  # TEXT-725
    # providers that lost items to the unit rule or the PDF rule
    section_items: dict[int, list[dict[str, object]]] = {e: [] for e in {*unit_counts, *held}}
    if section_items:  # raw rows of the items that count, for a pre-rendered dossier section
        counted = {i.id for i in verified if i.entity_id in section_items}
        for line in items.read_text(encoding="utf-8").splitlines():
            row = json.loads(line) if line.strip() else {}
            if row and capability_map_mod.is_verified(row):
                iid = capability_map_mod.item_id(row)
                if iid in counted:
                    counted.discard(iid)
                    section_items[int(row["entity_id"])].append(row)
    for eid, page in sources.items():  # STYLE-597: profile, map evidence and the site shell
        profile = capability_map_mod.render_profile(verified, eid)
        source = page.read_text(encoding="utf-8")
        if unit_digest is not None:
            _unit_page_warning(
                f"the page of entity {eid}",
                "--entity-pages",
                unit_rows_mod.marked_digest(source),
                unit_digest if eid in unit_counts else None,
            )
        text = capability_map_mod.insert_profile(
            strip_marker(source), profile
        )  # CAPMAP-582: a capability-map page is never a mosaic-owned page
        if eid in section_items and dossier_extract_mod.SECTION_MARKER in text:
            text = dossier_extract_mod.insert_section(
                text, dossier_extract_mod.render_section(section_items[eid])
            )  # UNIT-698: `dossier-render` wrote every accepted item, group pages included
        text = review_site.entity_page(
            capability_map_mod.insert_map_link(text), kept, eid,
            domain=names.get(str(eid), ("", ""))[1],
        )  # fmt: skip
        (pages_out / page.name).write_text(text, encoding="utf-8")
    for p in providers:
        if p.entity_id in minimal:
            text = capability_map_mod.minimal_entity_page(p.name, verified, p.entity_id)
            text = review_site.entity_page(
                capability_map_mod.insert_map_link(text), kept, p.entity_id, domain=p.domain
            )
            (pages_out / minimal[p.entity_id]).write_text(text, encoding="utf-8")
    mosaics = [p for p in (entity_pages, pages_out) if p is not None]
    for mosaic in dict.fromkeys(d / f"{_MOSAIC_PAGE}.html" for d in mosaics):
        if mosaic.is_file():
            pages_out.mkdir(exist_ok=True)
            source = mosaic.read_text(encoding="utf-8")
            if unit_digest is not None:
                where = "--entity-pages" if mosaic.parent == entity_pages else "--out"
                found = unit_rows_mod.marked_digest(source)
                _unit_page_warning("the mosaic", where, found, unit_digest)
            text = capability_map_mod.insert_map_link(source)
            text = review_site.wrap(text, _MOSAIC_PAGE)
            (pages_out / mosaic.name).write_text(text, encoding="utf-8")
            break

    def with_reasons(name: str, text: str, *, grid: bool, data: bool) -> str:
        text, lost = site_columns_mod.with_blank_reasons(text, reasons, grid=grid, data=data)
        if lost:
            typer.echo(
                f"warning: {lost} of {len(reasons)} reasons for blank cells could not be shown"
                f" on {name}",
                err=True,
            )
        return text

    (out / "capability-map.html").write_text(
        with_reasons(
            "capability-map.html", capability_map_mod.render_map(kept, providers),
            grid=True, data=False,
        ),
        encoding="utf-8",
    )  # fmt: skip
    # CAPMAP-PAGE-594 / STYLE-597: the served site (/p/<id>, sibling ids): small-multiples map,
    # matrix, compare and method pages
    served = [dataclasses.replace(p, page=Path(p.page).stem if p.page else "") for p in providers]
    pages_out.mkdir(exist_ok=True)
    rule = (
        f"services/sectors >= {capability_map_mod.MIN_PROVIDERS} providers;"
        f" facts/accreditation min_share {capability_map_mod.MIN_SHARE}"
    )
    if site_report is not None:
        rule += f"; turnaround time/service price >= {capability_map_mod.MIN_PROVIDERS} providers"
    if scope_report is not None:
        rule += f"; accredited capabilities >= {capability_map_mod.MIN_PROVIDERS} accredited"
    method_report: dict[str, object] = {
        **tax, "rule": rule, "unit_rows": len(unit_counts), "pdf_owner": pdf_owner,
    }  # fmt: skip
    method_report.pop("link_check", None)  # only the rules file may state a check of the links
    if register_scope is not None:  # PAGE-715
        method_report["link_check"] = register_scope[2]
    site_pages = {
        capability_map_mod.MAP_PAGE_ID: review_site.render_cards(kept, served),
        review_site.MATRIX_ID: review_site.matrix_page(
            capability_map_mod.render_map(kept, served, title="Matrix"), kept, served
        ),
        review_site.COMPARE_ID: review_site.render_compare(kept, served),
        review_site.METHOD_ID: review_site.render_method(kept, served, method_report),
    }
    for page_id, text in site_pages.items():
        if page_id != review_site.METHOD_ID:  # it has no cells
            grid = page_id == review_site.MATRIX_ID
            text = with_reasons(f"pages/{page_id}.html", text, grid=grid, data=True)
        (pages_out / f"{page_id}.html").write_text(text, encoding="utf-8")
    index_path = out / "pages.json"
    try:
        index = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        index = {}
    if not isinstance(index, dict):
        index = {}
    index.update(
        {Path(p).stem: Path(p).stem for p in page_of.values() if Path(p).stem not in index}
    )
    index.update(
        {review_site.MATRIX_ID: "Matrix", review_site.COMPARE_ID: "Compare",
         review_site.METHOD_ID: "Method"}
    )  # fmt: skip
    _write_atomic(index_path, json.dumps(capability_map_mod.register_map(index), indent=2) + "\n")
    report: dict[str, object] = {
        "rule": rule,
        "columns_considered": len(columns),
        "columns_excluded": {
            g: sum(1 for c in columns if c.group == g and c not in evidence)
            for g in capability_map_mod.GROUPS
        },
        "after": capability_map_mod.fill(kept, providers),
        "entity_pages": len(page_of),
    }
    if scope_report is not None:  # SCOPE-707: comparable with a map without the new group
        group = [c for c in kept if c.group == capability_map_mod.SCOPE_GROUP]
        states = Counter(c.cells[e].state for c in group for e in ids if e in c.cells)
        report["scope_lines"] = {**scope_report, "scope_group_cells": dict(states)}
        without = [c for c in kept if c.group != capability_map_mod.SCOPE_GROUP]
        report["after_without_scope_group"] = capability_map_mod.fill(without, providers)["overall"]
    if operator_report is not None:
        without_said = capability_map_mod.fill(evidence, providers)
        report["after_without_operator_statements"] = without_said
        report["operator_statements"] = operator_report
    if site_report is not None:
        report["site_columns"] = site_report
    if unit_counts:
        report["unit_rows"] = {str(e): n for e, n in sorted(unit_counts.items())}
    if pdf_owner is not None:
        report["pdf_owner"] = pdf_owner
    if before_mosaic is not None:
        report["before"] = capability_map_mod.fill_from_mosaic(
            before_mosaic.read_text(encoding="utf-8")
        )
    (out / "fill.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    typer.echo(json.dumps(report, indent=2))


def _live_dossier_web(
    excluded: ExcludedDomains, page_service: str | None = None
) -> dossier_sources.LiveWeb:
    """The live :class:`app.dossier_sources.LiveWeb`: direct GETs that name this client; HTML
    through the page service only for the reason ``page_service``.

    No redirect to an ``excluded`` domain is followed or, for HTML, used (SITE-707). A refusal
    ends the host that answered, for pages, documents, sitemaps and robots.txt (CRAWL-719).
    """
    refused = RefusedHosts()
    fetcher = _page_fetcher(page_service, lambda url: web.admit(url))
    parser = _ParserByType(None)
    limiter = HostRateLimiter(CRAWL_MIN_INTERVAL_S, time.monotonic, time.sleep)

    def get_bytes(url: str, limit: int) -> tuple[int, bytes]:
        answering = url

        def accept(target: str) -> bool:
            nonlocal answering
            if excluded.refuse(target) or refused.reason(target):
                return False
            answering = target
            return True

        status, body = get_capped(
            url,
            user_agent=USER_AGENT,
            timeout_s=_ROBOTS_TIMEOUT_S,
            limit=limit,
            accept_redirect=accept,
        )
        if reason := refusal(status, body):
            refused.end(answering, reason)
            raise SiteRefusedError(reason)
        return status, body

    def parsed(url: str, f: Fetcher, kind: str) -> dossier_sources.Page:
        result = _site_fetcher(f, excluded, refused).fetch(url)
        if not 200 <= result.status < 300:
            raise NonSuccessStatusError(result.status)
        doc = parser.parse(result.body_bytes, content_type=result.content_type, url=url)
        return dossier_sources.page_from_body(
            result.final_url, result.body_bytes, doc.markdown, kind
        )

    def pdf(url: str) -> dossier_sources.Page:
        host = (urlsplit(url).hostname or "").lower()
        documents = DocumentFetcher(
            user_agent=USER_AGENT,
            accept_redirect=lambda target: (
                is_on_host(target, (host, www_counterpart(host)))
                and not excluded.refuse(target)
                and refused.reason(target) is None
            ),
        )
        return parsed(url, documents, "pdf")

    web = dossier_sources.LiveWeb(
        user_agent=USER_AGENT,
        wait=limiter.wait,
        set_interval=limiter.set_interval,
        get_bytes=get_bytes,
        fetch_html=lambda url: parsed(url, fetcher, "html"),
        fetch_pdf=pdf,
        echo=typer.echo,
        get_robots=lambda url: get_robots(url, user_agent=USER_AGENT, timeout_s=_ROBOTS_TIMEOUT_S),
        excluded=excluded,
        refused=refused,
    )
    return web


@app.command(name="resolve", help="Group unresolved candidates by normalised domain.")
def resolve(
    scope: ScopeOpt,
    apply: Annotated[
        bool, typer.Option("--apply", help="Create/link entity rows per normalised domain.")
    ] = False,
    channel: Annotated[
        str | None, typer.Option("--channel", help="Filter candidates by discovery channel.")
    ] = None,
    country: Annotated[
        str | None,
        typer.Option("--country", help="Filter candidates by 2-letter ISO country code."),
    ] = None,
    segment: Annotated[
        str | None, typer.Option("--segment", help="Filter candidates by scope segment id.")
    ] = None,
) -> None:
    """Group unresolved ``candidate`` rows by normalised domain; ``--apply`` links entities."""
    run_resolve(scope, apply, channel=channel, country=country, segment=segment)


@app.command(name="screen", help="Screen unscreened entities with the small local model.")
def screen(
    scope: ScopeOpt,
    layer: Annotated[
        str | None,
        typer.Option(
            "--layer",
            help="Market layer to run: its countries are told to the model (none for a layer with"
            " '*'). Entities are not filtered. An entity has one status for the whole scope, from"
            " its last screening, whatever layer that was for; a later run keeps it unless"
            " --rescreen-changed is given.",
        ),
    ] = None,
    limit: LimitOpt = None,
    dry_run: DryRunOpt = False,
    jobs: JobsOpt = 1,
    rescreen_changed: Annotated[
        bool,
        typer.Option(
            "--rescreen-changed",
            help="Also screen entities whose stored text changed since their last verdict"
            " (opt-in until a live run has been read, then the default).",
        ),
    ] = False,
    cloud: Annotated[
        bool,
        typer.Option("--cloud", help="Screen on the cloud model (DM_CLOUD_LLM_MODEL, SC-06)."),
    ] = False,
    extractor_model: Annotated[
        bool,
        typer.Option(
            "--extractor-model",
            help=(
                "RD-00 opt-in: screen on the named DM_EXTRACTOR_MODEL (else"
                " DM_CLOUD_LLM_MODEL) at its provider endpoint, priced by DM_MODEL_RATES and"
                " preflighted; not combined with --cloud."
            ),
        ),
    ] = False,
) -> None:
    """Classify each ``unscreened`` entity of the scope from its stored chunk text."""
    run_screen(
        scope,
        layer,
        limit,
        dry_run,
        jobs,
        rescreen_changed,
        cloud,
        extractor_model=extractor_model,
    )


_SCREEN_LIST_STATUSES: Final = frozenset({*SCREENED_STATUSES, STATUS_UNSCREENED})


def _tsv_cell(text: str | None) -> str:
    if text is None:
        return "-"
    return " ".join(text.split())


def _format_screen_review_tsv(review: ScreenReview) -> str:
    confidence_str = "-" if review.confidence is None else f"{review.confidence:.2f}"
    segments_csv = ",".join(review.segments) if review.segments else "-"
    return "\t".join(
        (
            str(review.entity_id),
            review.status,
            confidence_str,
            _tsv_cell(review.primary_domain),
            _tsv_cell(review.name),
            segments_csv,
            _tsv_cell(review.reason),
        )
    )


def _screen_review_json(review: ScreenReview) -> str:
    payload = {
        "entity_id": review.entity_id,
        "primary_domain": review.primary_domain,
        "name": review.name,
        "status": review.status,
        "in_scope": review.in_scope,
        "segments": list(review.segments),
        "confidence": review.confidence,
        "reason": review.reason,
        "borderline": review.borderline,
        "enough_text": review.enough_text,
        "screened_at": (
            None if review.screened_at is None else review.screened_at.astimezone(UTC).isoformat()
        ),
    }
    return json.dumps(payload, ensure_ascii=False)


def run_screen_list(
    scope: Path,
    *,
    status: str | None = STATUS_BORDERLINE,
    limit: int | None = None,
    as_json: bool = False,
) -> None:
    """List screened entities of ``scope`` with their latest verdict (TRIAGE-771).

    Read-only via :func:`core.screen_store.iter_screen_reviews`. Validates ``status`` and
    ``limit`` before loading settings or opening the database (exit 2 on invalid input).
    Emits one TSV line per entity by default, or one JSON object per line with ``as_json``.
    """
    if status is not None and status not in _SCREEN_LIST_STATUSES:
        valid = ", ".join(["all", *sorted(_SCREEN_LIST_STATUSES)])
        typer.echo(f"error: invalid --status {status!r}; expected one of: {valid}", err=True)
        raise typer.Exit(2)
    if limit is not None and (isinstance(limit, bool) or limit < 1):
        typer.echo(f"error: --limit must be >= 1, got {limit!r}", err=True)
        raise typer.Exit(2)
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    engine = _open_engine(settings)
    try:
        for review in iter_screen_reviews(engine, pack.scope.id, status=status, limit=limit):
            typer.echo(
                _screen_review_json(review) if as_json else _format_screen_review_tsv(review)
            )
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    finally:
        engine.dispose()


@app.command(
    name="screen-list",
    help="List screened entities and their latest verdict (default: borderline).",
)
def screen_list(
    scope: ScopeOpt,
    status: Annotated[
        str,
        typer.Option(
            "--status",
            help=(
                "Filter by entity status: borderline (default), in_scope, out_of_scope,"
                " insufficient_text, unscreened, or all."
            ),
        ),
    ] = STATUS_BORDERLINE,
    limit: LimitOpt = None,
    as_json: Annotated[
        bool,
        typer.Option("--json", help="Emit one JSON object per line instead of TSV."),
    ] = False,
) -> None:
    """List screened entities and their latest screening verdict."""
    resolved_status = None if status == "all" else status
    run_screen_list(scope, status=resolved_status, limit=limit, as_json=as_json)


def run_screen_set(
    scope: Path,
    *,
    entity_id: int,
    status: str,
    reason: str,
    segments: Sequence[str] | None = None,
) -> None:
    """Manually override an entity's screening status with an auditable verdict (TRIAGE-772).

    Validates ``entity_id``, ``status`` and ``reason`` before loading settings or opening the
    database, and validates any ``--segment`` values against the scope pack before opening the
    database. Exits 2 on invalid input or a missing, wrong-scope, or merged entity.
    """
    if isinstance(entity_id, bool) or entity_id < 1:
        typer.echo(f"error: --entity must be >= 1, got {entity_id!r}", err=True)
        raise typer.Exit(2)
    if status not in SCREENED_STATUSES:
        valid = ", ".join(sorted(SCREENED_STATUSES))
        typer.echo(f"error: invalid --status {status!r}; expected one of: {valid}", err=True)
        raise typer.Exit(2)
    if not isinstance(reason, str) or not reason.strip() or "\r" in reason or "\n" in reason:
        typer.echo("error: --reason must be a non-blank single-line string", err=True)
        raise typer.Exit(2)

    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    resolved_segments: list[str] | None = None
    if segments is not None:
        known_segments = {s.id for s in pack.scope.segments}
        resolved_segments = []
        for seg in segments:
            if not isinstance(seg, str) or not seg.strip() or "\r" in seg or "\n" in seg:
                typer.echo(f"error: invalid --segment {seg!r}; must be non-blank", err=True)
                raise typer.Exit(2)
            clean_seg = seg.strip()
            if clean_seg not in known_segments:
                valid_segs = ", ".join(sorted(known_segments))
                typer.echo(
                    f"error: unknown --segment {clean_seg!r}; expected one of: {valid_segs}",
                    err=True,
                )
                raise typer.Exit(2)
            resolved_segments.append(clean_seg)

    engine = _open_engine(settings)
    try:
        override: ScreenOverride = set_screen_status(
            engine,
            scope_id=pack.scope.id,
            entity_id=entity_id,
            status=status,
            reason=reason,
            segments=resolved_segments,
        )
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    finally:
        engine.dispose()

    typer.echo(
        f"entity {override.entity_id} ({override.primary_domain}): "
        f"{override.previous_status} -> {override.status} "
        f"(result {override.screen_result_id}, run {override.run_id})"
    )


@app.command(
    name="screen-set",
    help="Manually override an entity's screening status with an auditable verdict.",
)
def screen_set(
    scope: ScopeOpt,
    entity_id: Annotated[int, typer.Option("--entity", help="Entity id to override.")],
    status: Annotated[
        str,
        typer.Option(
            "--status",
            help="New screening status: in_scope, out_of_scope, borderline, or insufficient_text.",
        ),
    ],
    reason: Annotated[
        str,
        typer.Option("--reason", help="Single-line operator rationale for the override."),
    ],
    segment: Annotated[
        list[str] | None,
        typer.Option(
            "--segment",
            help="Override scope segments (repeatable). Omit to keep the entity's latest segments.",
        ),
    ] = None,
) -> None:
    """Manually override an entity's screening status with an auditable verdict."""
    run_screen_set(
        scope,
        entity_id=entity_id,
        status=status,
        reason=reason,
        segments=segment,
    )


@app.command(name="assess", help="Assess one entity against one rubric criterion.")
def assess(
    scope: ScopeOpt,
    entity_id: Annotated[int | None, typer.Option("--entity", help="Entity id.")] = None,
    criterion: Annotated[str | None, typer.Option("--criterion", help="Criterion id.")] = None,
    n: Annotated[int, typer.Option("--n", help="Evidence chunks sent to the extractor.")] = 6,
    k: Annotated[int, typer.Option("--k", help="BM25 candidates considered (>= --n).")] = 24,
    dry_run: DryRunOpt = False,
    embedding_model: Annotated[
        str | None,
        typer.Option("--embedding-model", help="Stored embedding model; enables hybrid retrieval."),
    ] = None,
    rerank_model: Annotated[
        str | None,
        typer.Option("--rerank-model", help="Reranker model (DM_RERANKER_URL) over the top-k."),
    ] = None,
    neighbours: Annotated[
        bool,
        typer.Option(
            "--neighbours",
            help="Show previous/next chunk as unquotable context (extractor, verifier).",
        ),
    ] = False,
    staged: Annotated[
        bool | None,
        typer.Option(
            "--staged/--no-staged",
            help="Step 7c staged chain (default, CV-15); --no-staged runs the flat chain. "
            "--staged is a deprecated no-op alias.",
        ),
    ] = None,
    batch: Annotated[
        bool,
        typer.Option(
            "--batch",
            help="With --staged --entity: all criteria in one extractor call (size-capped).",
        ),
    ] = False,
    cloud: Annotated[
        bool,
        typer.Option(
            "--cloud", help="Extractor and verifier on the cloud model (CV-10 eval runs)."
        ),
    ] = False,
    gate_confidence: Annotated[
        GateConfidence | None,
        typer.Option(
            "--gate-confidence",
            help="With --staged: minimum accepted inventory confidence (default medium; CV-14).",
        ),
    ] = None,
    calibrate_weak: Annotated[
        bool,
        typer.Option(
            "--calibrate-weak",
            help="With --staged: a plain self-claim on own pages is weak, not silent (CV-10).",
        ),
    ] = False,
    calibrate_weak_skip: Annotated[
        str | None,
        typer.Option(
            "--calibrate-weak-skip",
            help="With --calibrate-weak: comma-separated criterion ids without it (CV-10).",
        ),
    ] = None,
    gate_own_service: Annotated[
        bool,
        typer.Option(
            "--gate-own-service",
            help="With --staged: gate accepts offerings with own-service markers (CV-10).",
        ),
    ] = False,
    gate_ceiling: Annotated[
        bool | None,
        typer.Option(
            "--gate-ceiling/--no-gate-ceiling",
            help="With --staged: a required offering listed but weak or only mentioned caps the "
            "status instead of abstaining; one not listed abstains either way (CV-10).",
        ),
    ] = None,
    subject_match: Annotated[
        bool | None,
        typer.Option(
            "--subject-match/--no-subject-match",
            help="With --staged: adjacent or no subject match is stored silent (CV-10).",
        ),
    ] = None,
    conjunct_cap: Annotated[
        bool | None,
        typer.Option(
            "--conjunct-cap/--no-conjunct-cap",
            help="With --staged: partial coverage of a partial_cap criterion caps it (CV-10).",
        ),
    ] = None,
    quote_vote: Annotated[
        int | None,
        typer.Option(
            "--quote-vote",
            help="With --staged: N extractor samples (--batch: N calls per batch), majority "
            "status (default 3 staged single-criterion, else 1; CV-15).",
        ),
    ] = None,
    all_entities: Annotated[
        bool,
        typer.Option(
            "--all",
            help="With --staged --batch: every entity with chunks and a brief, one at a time.",
        ),
    ] = False,
    limit: Annotated[
        int | None, typer.Option("--limit", help="With --all: at most N entities.")
    ] = None,
    status: AllStatusOpt = None,
    temperature: Annotated[
        float | None,
        typer.Option(
            "--temperature",
            min=0.0,
            max=1.0,
            help="Sampling temperature 0.0-1.0 for extractor and verifier; local only (CV-10-DT).",
        ),
    ] = None,
    partial_support: Annotated[
        bool,
        typer.Option(
            "--partial-support",
            help="With --staged: partial support on own pages is the lowest non-silent status "
            "(BO-13).",
        ),
    ] = False,
    entity_identity: Annotated[
        bool,
        typer.Option(
            "--entity-identity",
            help="With --staged: the extractor gets the entity's name and primary domain and "
            "marks each quote's actor (unit/group/other); group statements are stored "
            "'inferred' (medium at most), other organisations' statements are not evidence "
            "(ES-01).",
        ),
    ] = False,
    carry_evidence: Annotated[
        bool,
        typer.Option(
            "--carry-evidence",
            help="With --staged: also show the passage of the last quoted answer if its text is "
            "still on a current page, and ask a silent pair that was not shown it once more "
            "(RETR-735; the default once a paid run confirms regained answers, else removed).",
        ),
    ] = False,
    extractor_model: Annotated[
        bool,
        typer.Option(
            "--extractor-model",
            help=(
                "RD-00 opt-in: extractor on the named DM_EXTRACTOR_MODEL (else"
                " DM_CLOUD_LLM_MODEL) at its provider endpoint, priced by DM_MODEL_RATES and"
                " preflighted; not combined with --cloud."
            ),
        ),
    ] = False,
    applicable_only: Annotated[
        bool,
        typer.Option(
            "--applicable-only",
            help="Leave out criteria whose applies_to shares no segment with the entity's latest "
            "screening, and count them; without a known segment every criterion is asked. A named "
            "--criterion that does not apply is refused. With --dry-run: only count (GAPS-782; "
            "the default once no pack in use publishes such a cell).",
        ),
    ] = False,
) -> None:
    """Retrieve evidence for the entity and run the local extractor for the criterion.

    Budget: ``DM_LLM_BUDGET_USD`` caps this run only; prior spend logged in the DB is not
    counted (LB-01). ``understand``/``silent-audit`` pre-flight per run too (BG-02).

    CV-15 (D-013 option a): staged is the default with ``--gate-ceiling --subject-match
    --conjunct-cap --quote-vote 3``; ``--no-staged`` passes exactly the old flat-default values.
    Unset sub-flags follow the staged setting (``--subject-match`` stays off with
    ``--calibrate-weak``; ``--quote-vote`` stays 1 with ``--batch``); explicit values win.
    """
    if staged is True:  # flag lifecycle: alias removed by a later row
        typer.echo("warning: --staged is deprecated (staged is the default; CV-15)", err=True)
    staged = staged is not False
    if gate_ceiling is None:
        gate_ceiling = staged
    if subject_match is None:
        subject_match = staged and not calibrate_weak
    if conjunct_cap is None:
        conjunct_cap = staged
    if quote_vote is None:
        quote_vote = 3 if staged and not batch else 1
    run_assess(
        scope,
        entity_id,
        criterion,
        n,
        k,
        dry_run,
        embedding_model,
        rerank_model,
        neighbours,
        staged,
        batch,
        cloud,
        None if gate_confidence is None else gate_confidence.value,
        calibrate_weak,
        gate_own_service,
        tuple(c.strip() for c in (calibrate_weak_skip or "").split(",") if c.strip()),
        gate_ceiling,
        subject_match,
        conjunct_cap,
        quote_vote,
        all_entities,
        limit,
        temperature,
        partial_support=partial_support,
        entity_identity=entity_identity,
        carry_evidence=carry_evidence,
        extractor_model=extractor_model,
        status=status,
        applicable_only=applicable_only,
    )


@app.command(name="index", help="Embed pending chunks with the configured embedding service.")
def index(
    scope: ScopeOpt,
    model: IndexModelOpt,
    batch_size: IndexBatchSizeOpt = 64,
    limit: IndexLimitOpt = None,
) -> None:
    """Embed pending chunks via ``embed_pending_chunks``; prints ``embedded <n> batches <m>``."""
    run_index(scope, model, batch_size, limit)


@app.command(name="search", help="Search stored chunks with BM25 and print one line per hit.")
def search(
    query: Annotated[str, typer.Argument(help="Search text.")],
    entity_id: Annotated[
        int | None, typer.Option("--entity", help="Restrict hits to this entity id.")
    ] = None,
    limit: Annotated[int, typer.Option("--limit", help="Max hits to print.")] = 10,
) -> None:
    """Print ``score chunk C snapshot S seq N`` per hit, plus the heading tail when nonempty."""
    run_search(query, entity_id, limit)


@app.command(name="assessments", help="List the current assessment per entity and criterion.")
def assessments(
    scope: ScopeOpt,
    entity_id: Annotated[int | None, typer.Option("--entity", help="Entity id.")] = None,
    criterion: Annotated[str | None, typer.Option("--criterion", help="Criterion id.")] = None,
    rubric_version: Annotated[
        str | None, typer.Option("--rubric-version", help="Rubric version.")
    ] = None,
) -> None:
    """Print the latest assessment per (entity, criterion, rubric version) and its evidence."""
    run_assessments(scope, entity_id, criterion, rubric_version)


@app.command(name="eval", help="Score current assessments against a gold set (EV-01 metrics).")
def eval_(
    scope: ScopeOpt,
    rubric_version: Annotated[
        str | None, typer.Option("--rubric-version", help="Rubric version.")
    ] = None,
    gold: Annotated[
        Path | None, typer.Option("--gold", help="Gold JSONL; default <scope>/gold/labels.jsonl.")
    ] = None,
    gate: Annotated[
        bool, typer.Option("--gate", help="Check thresholds; exit 1 if any criterion fails.")
    ] = False,
    thresholds: Annotated[
        Path | None,
        typer.Option("--thresholds", help="Override file; default <scope>/eval/thresholds.yaml."),
    ] = None,
    gate_out: Annotated[
        Path | None,
        typer.Option(
            "--gate-out", help="Write the per-criterion gate verdict JSON (needs --gate)."
        ),
    ] = None,
    abstention: Annotated[
        bool,
        typer.Option("--abstention", help="Also print over-claim, miss, correct-abstention."),
    ] = False,
    compare_rubric_version: Annotated[
        str | None,
        typer.Option(
            "--compare-rubric-version",
            help="Paired right/wrong table vs. this version (needs --rubric-version).",
        ),
    ] = None,
) -> None:
    """Print per-criterion and overall metrics of current assessments vs. gold labels."""
    run_eval(
        scope, rubric_version, gold, gate, thresholds, gate_out, abstention, compare_rubric_version
    )


@app.command(name="bakeoff", help="Compare variant run databases on one gold set (BO-01).")
def bakeoff(
    scope: ScopeOpt,
    variant: Annotated[
        list[str],
        typer.Option("--variant", help="NAME=DATABASE_URL of one variant run; repeat (>= 2)."),
    ],
    gold: Annotated[
        Path | None, typer.Option("--gold", help="Gold JSONL; default <scope>/gold/labels.jsonl.")
    ] = None,
    rubric_version: Annotated[
        str | None, typer.Option("--rubric-version", help="Rubric version.")
    ] = None,
    since: Annotated[
        str | None,
        typer.Option("--since", help="ISO UTC timestamp; cost/calls count only newer llm_calls."),
    ] = None,
    why_silent: Annotated[
        bool,
        typer.Option("--why-silent", help="Break silent gold pairs down by stored cause (BO-05)."),
    ] = False,
) -> None:
    """Print one comparable metric/cost line per variant plus common-pair accuracy."""
    run_bakeoff(scope, gold, rubric_version, variant, since, why_silent)


@app.command(name="attribute-set", help="Record one manual attribute value for an entity.")
def attribute_set(
    scope: ScopeOpt,
    entity_id: Annotated[int, typer.Option("--entity", help="Entity id.")],
    attribute: Annotated[str, typer.Option("--attribute", help="Pack attribute id.")],
    value: Annotated[str, typer.Option("--value", help="Value text, parsed per the type.")],
) -> None:
    """Parse, validate and store one attribute value; print its row id."""
    run_attribute_set(scope, entity_id, attribute, value)


@app.command(name="sources", help="Seed the source catalogue from the scope pack.")
def sources(scope: ScopeOpt) -> None:
    """Upsert the pack's sources into the ``source`` table and print the counts."""
    run_sources(scope)


@app.command(name="verify-claims", help="Check claims against the pack's register files.")
def verify_claims_cmd(
    scope: ScopeOpt,
    check_date: Annotated[
        datetime | None,
        typer.Option(
            "--check-date", formats=["%Y-%m-%d"], help="Date validity is judged at (default today)."
        ),
    ] = None,
) -> None:
    """Store one ``claim_check`` row per checked assessment and print the counts."""
    run_verify_claims(scope, (check_date or datetime.now(UTC)).date())


@app.command(name="identifiers-load", help="Load entity register identifiers from a CSV.")
def identifiers_load(
    scope: ScopeOpt,
    csv_path: Annotated[Path, typer.Option("--csv", help="Identifiers CSV path.")],
) -> None:
    """Validate the whole CSV, then store every row in one transaction; print counts."""
    run_identifiers_load(scope, csv_path)


@app.command(name="presence-set", help="Record one manual market presence for an entity.")
def presence_set(
    scope: ScopeOpt,
    entity_id: Annotated[int, typer.Option("--entity", help="Entity id.")],
    country: Annotated[str, typer.Option("--country", help="ISO-3166 alpha-2, uppercase.")],
    presence_type: Annotated[
        str, typer.Option("--type", help="hq, site, field_service, sales or remote.")
    ],
    evidence_id: Annotated[
        int | None, typer.Option("--evidence", help="Chunk id of this entity citing it.")
    ] = None,
) -> None:
    """Validate and store one presence row; print its id."""
    run_presence_set(scope, entity_id, country, presence_type, evidence_id)


@app.command(name="rechunk", help="Re-chunk stored snapshots from raw blobs (no fetch).")
def rechunk(
    scope: ScopeOpt,
    entity_ids: Annotated[
        list[int] | None, typer.Option("--entity", help="Entity id (repeatable).")
    ] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Print the plan only.")] = False,
    keep_answers: Annotated[
        bool,
        typer.Option(
            "--keep-answers",
            help="Also re-chunk entities with answers: citations move to the new chunk that holds "
            "their quote, unchanged chunks keep their vector.",
        ),
    ] = False,
) -> None:
    """Re-chunk each entity's snapshots with the current chunker, then strip boilerplate."""
    run_rechunk(scope, entity_ids, dry_run, keep_answers)


@app.command(name="entity-names", help="Replace title-form entity names from page metadata.")
def entity_names(
    scope: ScopeOpt,
    apply: Annotated[bool, typer.Option("--apply", help="Write names and origins.")] = False,
) -> None:
    """Replace title-form names with schema.org / og:site_name names; flag the rest."""
    run_entity_names(scope, apply)


@app.command(name="presence-extract", help="Extract market presence from stored chunks.")
def presence_extract(
    scope: ScopeOpt,
    presence_type: Annotated[
        str, typer.Option("--type", help="hq, site, field_service, sales or remote.")
    ],
    entity_ids: Annotated[
        list[int] | None, typer.Option("--entity", help="Entity id (repeatable).")
    ] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Print matches only.")] = False,
    extra_terms: Annotated[
        list[str] | None,
        typer.Option(
            "--term",
            help="CC:TERM literal term added to the pack's presence_terms (repeatable).",
        ),
    ] = None,
) -> None:
    """Match the pack's presence_terms in each entity's chunks and record presence."""
    run_presence_extract(scope, presence_type, entity_ids, dry_run, extra_terms)


@app.command(name="presences", help="List an entity's market presence and derived layers.")
def presences(
    scope: ScopeOpt,
    entity_id: Annotated[int, typer.Option("--entity", help="Entity id.")],
) -> None:
    """Print presence rows and the layers they place the entity in."""
    run_presences(scope, entity_id)


@app.command(name="tender-awards", help="Query TED award notices and print them as JSON Lines.")
def tender_awards(
    cpv: Annotated[list[str] | None, typer.Option("--cpv", help="CPV code (repeatable).")] = None,
    keyword: Annotated[
        list[str] | None, typer.Option("--keyword", help="Full-text keyword (repeatable, OR).")
    ] = None,
    country: Annotated[
        str | None, typer.Option("--country", help="Winner country, ISO alpha-2/alpha-3.")
    ] = None,
    since: Annotated[
        datetime | None,
        typer.Option("--since", formats=["%Y-%m-%d"], help="Published on/after YYYY-MM-DD."),
    ] = None,
    limit: Annotated[int, typer.Option("--limit", min=1, help="Maximum awards.")] = 25,
    out: Annotated[Path | None, typer.Option("--out", help="Write JSON Lines here.")] = None,
) -> None:
    """Print matching award notices; entity matching is not done here."""
    run_tender_awards(
        cpv or [], keyword or [], country, since.date() if since else None, limit, out
    )


@app.command(
    name="tender-match",
    help="Match TED award winners to scope entities as a third-party track record (dry run by"
    " default).",
)
def tender_match(
    scope: ScopeOpt,
    apply: Annotated[bool, typer.Option("--apply", help="Store the matched awards.")] = False,
    limit: Annotated[int, typer.Option("--limit", min=1, help="Maximum awards per query.")] = 250,
    show_unmatched: Annotated[
        bool,
        typer.Option(
            "--show-unmatched", help="Print unmatched winner names and normalized forms to stderr."
        ),
    ] = False,
    unmatched_log: Annotated[
        Path | None,
        typer.Option(
            "--unmatched-log",
            help="Write unmatched winners as CSV to this git-ignored, untracked path.",
        ),
    ] = None,
) -> None:
    """Run the pack's tender queries, match winners to entities and print counts."""
    run_tender_match(scope, apply, limit, show_unmatched, unmatched_log)


@app.command(
    name="attributes-from-register",
    help="Fill register-declared attributes from a business register file or live API (dry run"
    " by default; a dry run makes no live register request and reports would_fetch).",
)
def attributes_from_register(
    scope: ScopeOpt,
    source: Annotated[
        str,
        typer.Option(
            "--source", help="Source id of a business_csv, ytj_api, ch_api or scb_api source."
        ),
    ],
    apply: Annotated[bool, typer.Option("--apply", help="Store the values.")] = False,
    status: Annotated[
        str | None,
        typer.Option("--status", help="Only process entities with this status (default: all)."),
    ] = None,
) -> None:
    """Print matched/unmatched/ambiguous counts; with --apply, store new values (tier registry)."""
    run_attributes_from_register(scope, source, apply, status=status)


@app.command(
    name="infer-practices",
    help="Store practices implied by confirmed register checks as inferred values.",
)
def infer_practices_cmd(scope: ScopeOpt) -> None:
    """Print confirmed/other cells and stored/unchanged values."""
    run_infer_practices(scope)


@app.command(name="attributes", help="List the current attribute values of one entity.")
def attributes(
    scope: ScopeOpt,
    entity_id: Annotated[int, typer.Option("--entity", help="Entity id.")],
) -> None:
    """Print the latest value per attribute for one entity."""
    run_attributes(scope, entity_id)


@app.command(
    name="attributes-export",
    help="Export current attribute values per entity as JSON Lines or CSV.",
)
def attributes_export(
    scope: ScopeOpt,
    out: Annotated[Path, typer.Option("--out", help="Output file path.")],
    format: Annotated[
        str, typer.Option("--format", help="Output format: jsonl (default) or csv.")
    ] = "jsonl",
) -> None:
    """Write one attributes object per entity of the scope to ``--out``."""
    run_attributes_export(scope, out, format)


@app.command(
    name="attributes-extract", help="Extract one attribute value for an entity with evidence."
)
def attributes_extract(
    scope: ScopeOpt,
    entity_id: Annotated[int | None, typer.Option("--entity", help="Entity id.")] = None,
    attribute: Annotated[str | None, typer.Option("--attribute", help="Pack attribute id.")] = None,
    n: Annotated[int, typer.Option("--n", help="Evidence chunks sent to the extractor.")] = 6,
    dry_run: DryRunOpt = False,
    all_entities: Annotated[
        bool,
        typer.Option(
            "--all",
            help="Extract every pack attribute for every in-scope entity (not with --entity).",
        ),
    ] = False,
    limit: Annotated[
        int | None, typer.Option("--limit", help="Max in-scope entities to process (--all).")
    ] = None,
    skip_existing: Annotated[
        bool,
        typer.Option(
            "--skip-existing",
            help=(
                "Skip entity x attribute pairs that already have a current value "
                "(batch --all only; one query per page)."
            ),
        ),
    ] = False,
    cloud: Annotated[
        bool,
        typer.Option("--cloud", help="Extractor on the cloud model (DM_CLOUD_LLM_MODEL)."),
    ] = False,
    extractor_model: Annotated[
        bool,
        typer.Option(
            "--extractor-model",
            help=(
                "RD-00 opt-in: extractor on the named DM_EXTRACTOR_MODEL (else"
                " DM_CLOUD_LLM_MODEL) at its provider endpoint, priced by DM_MODEL_RATES and"
                " preflighted; not combined with --cloud."
            ),
        ),
    ] = False,
) -> None:
    """Retrieve BM25 evidence and extract typed values; ``--all`` batches over in-scope entities."""
    run_attributes_extract(
        scope,
        entity_id,
        attribute,
        n,
        dry_run,
        all_entities=all_entities,
        limit=limit,
        skip_existing=skip_existing,
        cloud=cloud,
        extractor_model=extractor_model,
    )


@app.command(
    name="attributes-candidates",
    help="Rank in-scope entities by best BM25 chunk score for one attribute (read-only).",
)
def attributes_candidates(
    scope: ScopeOpt,
    attribute: Annotated[str, typer.Option("--attribute", help="Pack attribute id.")],
    limit: Annotated[int, typer.Option("--limit", help="Max entities printed.")] = 20,
    k: Annotated[int, typer.Option("--k", help="BM25 hits retrieved per entity.")] = 24,
) -> None:
    """Print entities likely to state ``--attribute``; no LLM, no run row, no writes."""
    run_attributes_candidates(scope, attribute, limit, k)


@app.command(name="scores", help="Print per-topic score and coverage for one entity.")
def scores(
    scope: ScopeOpt,
    entity_id: Annotated[int, typer.Option("--entity", help="Entity id.")],
    segment: Annotated[
        list[str] | None,
        typer.Option("--segment", help="Entity segment id (repeatable); default: latest screen."),
    ] = None,
    format: Annotated[
        str, typer.Option("--format", help="Output format: text (default) or json.")
    ] = "text",
) -> None:
    """Score each rubric topic for one entity over its current assessments."""
    run_scores(scope, entity_id, segment, format)


@app.command(
    name="evidence-audit", help="Audit evidence of a seeded sample of current assessments."
)
def evidence_audit(
    scope: ScopeOpt,
    out: Annotated[Path, typer.Option("--out", help="Report JSON path.")],
    sample: Annotated[int, typer.Option("--sample", min=0, help="Sample size N.")],
    seed: Annotated[int, typer.Option("--seed", help="Random seed.")],
    frames_out: Annotated[
        Path | None, typer.Option("--frames", help="Optional JSONL of chunk text and URL.")
    ] = None,
) -> None:
    """Write neutral evidence counts for a deterministic sample of current assessments."""
    run_evidence_audit(scope, out, sample, seed, frames_out)


@app.command(
    name="scores-export", help="Export topic scores per screened entity as JSON Lines or CSV."
)
def scores_export(
    scope: ScopeOpt,
    out: Annotated[Path, typer.Option("--out", help="Output file path.")],
    format: Annotated[
        str, typer.Option("--format", help="Output format: jsonl (default) or csv.")
    ] = "jsonl",
) -> None:
    """Write one AG-03 scores object per screened entity of the scope to ``--out``."""
    run_scores_export(scope, out, format)


@app.command(name="mosaic", help="Write a static HTML mosaic page from scores and export.")
def mosaic(
    scope: ScopeOpt,
    scores: Annotated[Path, typer.Option("--scores", help="scores-export JSON Lines file.")],
    export: Annotated[Path, typer.Option("--export", help="export JSON Lines file.")],
    out: Annotated[
        Path | None, typer.Option("--out", help="Output HTML file path (or --review-root).")
    ] = None,
    entity_dir: Annotated[
        Path | None,
        typer.Option("--entity-dir", help="Also write one HTML page per entity into DIR."),
    ] = None,
    review_root: Annotated[
        Path | None,
        typer.Option(
            "--review-root",
            help="Write mosaic + entity pages and pages.json into this review-server root.",
        ),
    ] = None,
    status: Annotated[
        list[str] | None,
        typer.Option("--status", help="Keep only entities with this entity_status (repeatable)."),
    ] = None,
    segment: Annotated[
        list[str] | None,
        typer.Option("--segment", help="Keep only entities in this segment id (repeatable)."),
    ] = None,
    layer: Annotated[
        list[str] | None,
        typer.Option("--layer", help="Keep only entities in this layer id (repeatable)."),
    ] = None,
    gate_report: Annotated[
        Path | None,
        typer.Option("--gate-report", help="EV-04 gate report JSON; label criterion headers."),
    ] = None,
    hide_experimental: Annotated[
        bool,
        typer.Option("--hide-experimental", help="Omit experimental criteria (needs report)."),
    ] = False,
    flag_action: Annotated[
        str | None,
        typer.Option(
            "--flag-action",
            help="Add a per-cell report-an-issue form posting here (review server /api/flag).",
        ),
    ] = None,
    entity_names_db: Annotated[
        Path | None,
        typer.Option(
            "--entity-names-db",
            help="Private review: sqlite entity store for display names (gitignored output only),"
            " facts that the export lacks, and the text of cited PDFs: one that does not name the"
            " provider is held back as evidence.",
        ),
    ] = None,
    neutral_ids: Annotated[
        bool, typer.Option("--neutral-ids", help="Keep neutral ids even with --entity-names-db.")
    ] = False,
    knowable_only: Annotated[
        bool,
        typer.Option("--knowable-only", help="Drop columns no in-scope entity has evidence for."),
    ] = False,
    refresh_own: Annotated[
        bool,
        typer.Option(
            "--refresh-own",
            help="With --review-root: rewrite existing entity pages mosaic wrote (others kept).",
        ),
    ] = False,
    unit_rows: Annotated[
        Path | None,
        typer.Option(
            "--unit-rows",
            help="Private JSON as for capability-map: these rows show only assessment evidence"
            " whose stored page (--entity-names-db) names the unit or is listed as checked.",
        ),
    ] = None,
    accepted_documents: Annotated[
        Path | None,
        typer.Option(
            "--accepted-documents",
            help="Private JSON as for capability-map: stored PDFs that count as evidence although"
            " their text does not name the provider (--entity-names-db).",
        ),
    ] = None,
) -> None:
    """Write one self-contained mosaic HTML page (FE-01) to ``--out``; entity pages (FE-02)."""
    if refresh_own and review_root is None:
        typer.echo("error: --refresh-own needs --review-root", err=True)
        raise typer.Exit(2)
    if (out is None) == (review_root is None):
        typer.echo("error: give exactly one of --out or --review-root", err=True)
        raise typer.Exit(2)
    if review_root is not None and entity_dir is not None:
        typer.echo("error: --entity-dir is implied by --review-root", err=True)
        raise typer.Exit(2)
    run_mosaic(
        scope,
        scores,
        export,
        out if out is not None else Path(),
        entity_dir,
        segment,
        layer,
        gate_report,
        hide_experimental,
        flag_action,
        statuses=status,
        review_root=review_root,
        entity_names_db=entity_names_db,
        neutral_ids=neutral_ids,
        knowable_only=knowable_only,
        refresh_own=refresh_own,
        unit_rows=unit_rows,
        accepted_documents=accepted_documents,
    )


@app.command(name="compare", help="Write a static HTML page comparing 2 to 4 entities.")
def compare(
    scope: ScopeOpt,
    scores: Annotated[Path, typer.Option("--scores", help="scores-export JSON Lines file.")],
    export: Annotated[Path, typer.Option("--export", help="export JSON Lines file.")],
    out: Annotated[Path, typer.Option("--out", help="Output HTML file path.")],
    entity: Annotated[
        list[str] | None,
        typer.Option("--entity", help="Entity id; repeat 2 to 4 times, in column order."),
    ] = None,
    gate_report: Annotated[
        Path | None,
        typer.Option("--gate-report", help="EV-04 gate report JSON; label criterion headers."),
    ] = None,
    hide_experimental: Annotated[
        bool,
        typer.Option("--hide-experimental", help="Omit experimental criteria (needs report)."),
    ] = False,
    only_differences: Annotated[
        bool,
        typer.Option("--only-differences", help="Omit criteria where all statuses are equal."),
    ] = False,
    unit_rows: Annotated[
        Path | None,
        typer.Option(
            "--unit-rows",
            help="Private JSON as for mosaic: these entities show only assessment evidence"
            " whose stored page (--entity-names-db) names the unit or is listed as checked.",
        ),
    ] = None,
    entity_names_db: Annotated[
        Path | None,
        typer.Option(
            "--entity-names-db",
            help="sqlite entity store with the page text for --unit-rows and of cited PDFs: one"
            " that does not name the provider is held back as evidence.",
        ),
    ] = None,
    accepted_documents: Annotated[
        Path | None,
        typer.Option(
            "--accepted-documents",
            help="Private JSON as for capability-map: stored PDFs that count as evidence although"
            " their text does not name the provider (--entity-names-db).",
        ),
    ] = None,
) -> None:
    """Write one self-contained comparison HTML page (FE-08) to ``--out``."""
    run_compare(
        scope, scores, export, entity or [], out, gate_report, hide_experimental, only_differences,
        unit_rows, entity_names_db, accepted_documents,
    )  # fmt: skip


@app.command(
    name="offerings-export", help="Export current offering inventories per entity as JSON Lines."
)
def offerings_export(
    scope: ScopeOpt,
    out: Annotated[Path, typer.Option("--out", help="Output file path.")],
) -> None:
    """Write one offering-inventory object per entity of the scope to ``--out``."""
    run_offerings_export(scope, out)


@app.command(name="matrix", help="Write a static HTML entities x offerings matrix page.")
def matrix(
    scope: ScopeOpt,
    offerings: Annotated[
        Path, typer.Option("--offerings", help="offerings-export JSON Lines file.")
    ],
    out: Annotated[Path, typer.Option("--out", help="Output HTML file path.")],
) -> None:
    """Write one self-contained capability matrix HTML page (FE-09) to ``--out``."""
    run_matrix(scope, offerings, out)


@app.command(name="market", help="Write a static HTML market page: counts, coverage and gaps.")
def market(
    scope: ScopeOpt,
    scores: Annotated[Path, typer.Option("--scores", help="scores-export JSON Lines file.")],
    offerings: Annotated[
        Path, typer.Option("--offerings", help="offerings-export JSON Lines file.")
    ],
    out: Annotated[Path, typer.Option("--out", help="Output HTML file path.")],
) -> None:
    """Write one self-contained market HTML page (FE-11) to ``--out``."""
    run_market(scope, scores, offerings, out)


@app.command(name="method", help="Write a static HTML method page from the scope pack.")
def method(
    scope: ScopeOpt,
    out: Annotated[Path, typer.Option("--out", help="Output HTML file path.")],
    export: Annotated[
        Path | None, typer.Option("--export", help="export JSON Lines file; adds versions.")
    ] = None,
    offerings: Annotated[
        Path | None,
        typer.Option("--offerings", help="offerings-export JSON Lines file; adds versions."),
    ] = None,
    gate_report: Annotated[
        Path | None,
        typer.Option("--gate-report", help="EV-04 gate report JSON (needs --gate-basis)."),
    ] = None,
    gate_basis: Annotated[
        str | None,
        typer.Option("--gate-basis", help="Who built the report's reference labels."),
    ] = None,
) -> None:
    """Write one self-contained method HTML page (FE-10) to ``--out``."""
    run_method(scope, out, export, offerings, gate_report, gate_basis)


@app.command(name="export", help="Export the current assessment view as JSON Lines or CSV.")
def export(
    scope: ScopeOpt,
    format: Annotated[str, typer.Option("--format", help="Output format: json or csv.")],
    out: Annotated[Path, typer.Option("--out", help="Output file path.")],
    entity_id: Annotated[int | None, typer.Option("--entity", help="Entity id.")] = None,
    criterion: Annotated[str | None, typer.Option("--criterion", help="Criterion id.")] = None,
    rubric_version: Annotated[
        str | None, typer.Option("--rubric-version", help="Rubric version.")
    ] = None,
    gate_report_file: Annotated[
        Path | None,
        typer.Option("--gate-report", help="Gate report JSON; label rows release/experimental."),
    ] = None,
    publish_gate: Annotated[
        bool,
        typer.Option(
            "--publish-gate",
            help="RD-00: publish only grounded cells confirmed by another-family judge.",
        ),
    ] = False,
    unit_rows: Annotated[
        Path | None,
        typer.Option(
            "--unit-rows",
            help="With --publish-gate: private JSON of rows named after a legal unit, as for"
            " capability-map; an answer that rests only on pages of the group is withheld.",
        ),
    ] = None,
) -> None:
    """Write one JSON Lines object or CSV row per current assessment to ``--out``."""
    run_export(
        scope,
        format,
        out,
        entity_id,
        criterion,
        rubric_version,
        gate_report_file,
        publish_gate,
        unit_rows,
    )


def run_publish(
    scope: Path, export_path: Path, gate_path: Path, out: Path, hide_experimental: bool
) -> None:
    """EV-05: write a publish bundle from a labelled export (:func:`core.publish.build_bundle`).

    Exit 2 when the scope pack is invalid or declares no ``purpose`` (ARCHITECTURE §9); exit 1
    for a missing/unreadable/empty gate report or a bad export. Offline; written atomically.
    """
    if not scope.is_dir():
        typer.echo(f"error: scope directory not found: {scope}", err=True)
        raise typer.Exit(2)
    pack = _load_pack_or_exit(scope)
    purpose = pack.scope.purpose
    if not purpose:
        typer.echo(f"error: scope pack {scope} declares no purpose; refusing to publish", err=True)
        raise typer.Exit(2)
    try:
        bundle = build_bundle(
            export_path, gate_path, purpose=purpose, hide_experimental=hide_experimental
        )
    except PublishError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    _write_atomic(out, json.dumps(bundle, ensure_ascii=False, indent=2) + "\n")
    typer.echo(f"published {len(bundle['rows'])} rows to {out}")


@app.command(name="publish", help="Apply the release gate to a labelled export (EV-05).")
def publish(
    scope: ScopeOpt,
    export_file: Annotated[
        Path, typer.Option("--export", help="JSON Lines from export --gate-report.")
    ],
    gate_report_file: Annotated[
        Path, typer.Option("--gate-report", help="Gate report JSON from eval --gate-out.")
    ],
    out: Annotated[Path, typer.Option("--out", help="Publish bundle JSON path.")],
    hide_experimental: Annotated[
        bool, typer.Option("--hide-experimental", help="Drop experimental rows.")
    ] = False,
) -> None:
    """Keep release rows, mark or drop experimental rows, drop ungated rows."""
    run_publish(scope, export_file, gate_report_file, out, hide_experimental)


@app.command(name="validate", help="Validate a scope pack and print a summary.")
def validate(scope: ScopeOpt) -> None:
    """Load ``scope`` with ``load_scope_pack``; exit 1 on an invalid pack, 2 if missing."""
    if not scope.is_dir():
        typer.echo(f"error: scope directory not found: {scope}", err=True)
        raise typer.Exit(2)
    try:
        pack = load_scope_pack(scope)
    except ScopePackError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    topics = pack.rubric.topics
    typer.echo(f"scope: {pack.scope.id}")
    typer.echo(f"segments: {len(pack.scope.segments)}")
    typer.echo(f"layers: {len(pack.scope.layers)}")
    typer.echo(f"topics: {len(topics)}")
    typer.echo(f"criteria: {sum(len(t.criteria) for t in topics)}")
    typer.echo(f"offerings: {len(pack.rubric.offerings)}")
    optional = {
        "vocabulary": len(pack.vocabulary.entries),
        "sources": len(pack.sources.sources),
        "attributes": len(pack.attributes.attributes),
        "profiles": len(pack.profiles.profiles),
        "views": len(pack.views.views),
    }
    for name, count in optional.items():
        present = (scope / f"{name}.yaml").is_file()
        typer.echo(f"{name}: {count if present else 'absent'}")


@app.command(name="schema", help="Export scope-pack JSON Schemas for editor autocompletion.")
def schema(
    out: Annotated[
        Path | None, typer.Option("--out", help="Write <file stem>.schema.json files here.")
    ] = None,
    file: Annotated[
        str, typer.Option("--file", help="Pack file to print when --out is not given.")
    ] = "scope.yaml",
) -> None:
    """Write every schema to ``out``, or print the one for ``file``; unknown file exits 2."""
    schemas = scope_pack_json_schemas()
    if out is None:
        if file not in schemas:
            known = ", ".join(schemas)
            typer.echo(f"error: unknown scope-pack file: {file} (known: {known})", err=True)
            raise typer.Exit(2)
        typer.echo(json.dumps(schemas[file], indent=2))
        return
    out.mkdir(parents=True, exist_ok=True)
    for name, body in schemas.items():
        target = out / f"{Path(name).stem}.schema.json"
        target.write_text(json.dumps(body, indent=2) + "\n", encoding="utf-8")
        typer.echo(str(target))


@app.command(name="web-search", help="Run one SearXNG web search and print ranked results.")
def web_search(
    scope: ScopeOpt,
    query: Annotated[str, typer.Option("--query", help="Search text.")],
    limit: Annotated[int, typer.Option("--limit", min=1, max=100, help="Max results.")] = 10,
    language: Annotated[str | None, typer.Option("--language", help="Language code.")] = None,
    country: Annotated[
        str | None, typer.Option("--country", help="2-letter ISO country code.")
    ] = None,
    segment: Annotated[str | None, typer.Option("--segment", help="Scope segment id.")] = None,
    site: Annotated[str | None, typer.Option("--site", help="Restrict to host.")] = None,
    save: Annotated[
        bool, typer.Option("--save", help="Persist results as candidate rows.")
    ] = False,
    dedupe: Annotated[
        bool,
        typer.Option(
            "--dedupe",
            help="With --save, skip results whose domain is already stored or duplicated.",
        ),
    ] = False,
) -> None:
    """Print one ``rank\turl\ttitle`` line per result; exit 1 on SearchError, 2 on bad setup."""
    settings = _load(scope)
    if not query.strip():
        typer.echo("error: --query must be non-blank", err=True)
        raise typer.Exit(2)
    if dedupe and not save:
        typer.echo("error: --dedupe requires --save", err=True)
        raise typer.Exit(2)
    country_code: str | None = None
    if country is not None:
        cleaned = country.strip().upper()
        if len(cleaned) != 2 or not (cleaned.isascii() and cleaned.isalpha()):
            typer.echo("error: --country must be a 2-letter ASCII country code", err=True)
            raise typer.Exit(2)
        country_code = cleaned
    pack = _load_pack_or_exit(scope)
    if segment is not None:
        valid_segments = {s.id for s in pack.scope.segments}
        if segment not in valid_segments:
            valid_list = ", ".join(sorted(valid_segments))
            typer.echo(
                f"error: unknown --segment {segment!r}; valid: {valid_list}",
                err=True,
            )
            raise typer.Exit(2)
    try:
        search = SearxngSearch.from_env()
    except ValueError as exc:  # names SEARXNG_URL, never its value
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    try:
        results, returned = search.search_counted(
            SearchQuery(text=query, limit=limit, language=language, country=country_code, site=site)
        )
    except SearchError as exc:  # message omits base URL and query
        typer.echo(f"error {type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(1) from None
    with _excluded_domains(pack) as excluded:
        results = [r for r in results if not excluded.refuse(r.url)]
    for r in results:
        typer.echo(f"{r.rank}\t{r.url}\t{r.title}")
    if not save:
        return
    meta = {"returned": returned, "kept": len(results)}
    typer.echo(f"search returned {returned} kept {len(results)}")
    found_at = datetime.now(UTC)
    rows = [
        NewCandidate(
            name=r.title,
            url=r.url,
            channel="search",
            query=query,
            found_at=found_at,
            country_hint=country_code,
            segment_hint=segment,
            search_meta=meta,
        )
        for r in sorted(results, key=lambda r: r.rank)
    ]
    existing = duplicate = 0
    try:
        engine = create_db_engine(settings.database_url)
        try:
            create_all(engine)
            if dedupe:
                stored = {
                    d if (d := normalize_domain(url)) is not None else url
                    for url, _ in iter_candidate_urls(engine)
                }
                seen: set[str] = set()
                unique_rows: list[NewCandidate] = []
                for row in rows:
                    key = d if (d := normalize_domain(row.url)) is not None else row.url
                    if key in stored:
                        existing += 1
                    elif key in seen:
                        duplicate += 1
                    else:
                        seen.add(key)
                        unique_rows.append(row)
                rows = unique_rows
            saved = record_candidates(engine, rows)
        finally:
            engine.dispose()
    except Exception as exc:  # noqa: BLE001 - never echo the database URL
        typer.echo(f"error: database unavailable ({type(exc).__name__})", err=True)
        raise typer.Exit(2) from None
    if dedupe:
        typer.echo(f"dedupe existing {existing} duplicate {duplicate}")
    typer.echo(f"saved {saved} candidates")


def _make_recall_llm(
    settings: Settings,
    db: DbTarget,
    *,
    cloud: bool = False,
    max_tokens: int | None = None,
) -> LLM:
    """Build the model used for LLM recall (DS-03); the test seam for a fake adapter.

    ``cloud`` routes to :func:`_make_cloud_llm` (same budget cap and ``llm_call`` logging).
    """
    if cloud:
        return _make_cloud_llm(settings, db, max_tokens=max_tokens)
    return build_llm(
        settings,
        "local",
        db=db,
        budget_usd=settings.llm_budget_usd,
        timeout=settings.llm_timeout_s,
        max_tokens=max_tokens if max_tokens is not None else settings.local_max_tokens,
    )


def _make_recall_named_llm(
    settings: Settings,
    named: model_routing.NamedModel,
    db: DbTarget,
    *,
    spend: RunSpend | None = None,
    max_tokens: int | None = None,
    reasoning: Reasoning | ReasoningEffort | None = None,
) -> LLM:
    """Named model (``DM_EXTRACTOR_MODEL``) for ``recall --extractor-model`` (RECALL-755).

    Routes through :func:`build_named_llm` at the resolved provider endpoint, priced by
    ``DM_MODEL_RATES``, guarded by the CS-01 cumulative ledger and capped per run by
    ``settings.llm_budget_usd`` on the shared ``spend`` counter.
    """
    resolved_max_tokens = (
        max_tokens
        if max_tokens is not None
        else (settings.local_max_tokens if named.provider == GATEWAY_PROVIDER else None)
    )
    return build_named_llm(
        settings,
        named,
        db=db,
        budget_usd=settings.llm_budget_usd,
        timeout=settings.llm_timeout_s,
        max_tokens=resolved_max_tokens,
        spend=spend,
        reasoning=reasoning,
    )


def run_recall(
    scope: Path,
    segment: str,
    country: str,
    limit: int,
    save: bool,
    cloud: bool = False,
    extractor_model: bool = False,
    max_tokens: int | None = None,
    reasoning: Reasoning | ReasoningEffort | None = None,
) -> None:
    """One ``recall`` LLM call; print ``name\turl`` lines; with ``save`` store candidate rows.

    Exits 2 on bad input/setup before any LLM call, 1 on invalid model output or a failed call
    (nothing saved). The call is logged under its own ``recall`` run row, like ``screen``.

    ``extractor_model`` (``recall --extractor-model``, RECALL-755, opt-in) routes through the
    named ``DM_EXTRACTOR_MODEL`` (else ``DM_CLOUD_LLM_MODEL``) via :func:`_make_recall_named_llm`,
    priced by ``DM_MODEL_RATES`` and preflighted via :func:`_preflight_named` before opening the
    ``recall`` run. Mutually exclusive with ``--cloud``; requires ``DM_LLM_BUDGET_USD > 0`` and
    positive ``DM_MODEL_RATES``.
    """
    if cloud and extractor_model:
        typer.echo("error: --cloud and --extractor-model cannot be combined", err=True)
        raise typer.Exit(2)
    if max_tokens is not None and max_tokens < 1:
        typer.echo("error: --max-tokens must be >= 1", err=True)
        raise typer.Exit(2)
    if reasoning is not None and not extractor_model:
        typer.echo("error: --reasoning requires --extractor-model", err=True)
        raise typer.Exit(2)
    if reasoning is not None and reasoning not in ("on", "off", "low"):
        typer.echo("error: --reasoning must be one of on, off, low", err=True)
        raise typer.Exit(2)
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    try:
        validate_request(pack, segment=segment, country=country, limit=limit)
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    named: model_routing.NamedModel | None = None
    if extractor_model:
        if settings.llm_budget_usd <= 0:
            typer.echo(
                "error: recall --extractor-model needs DM_LLM_BUDGET_USD > 0"
                " (the cap must be live)",
                err=True,
            )
            raise typer.Exit(2)
        try:
            named = model_routing.resolve(settings, model_routing.EXTRACTOR)
            model_routing.require_explicit_provider(settings, [named])
        except model_routing.ModelRoutingError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        if named.rate_in <= 0 or named.rate_out <= 0:
            typer.echo(
                f"error: {named.setting} ({named.model}) needs DM_MODEL_RATES"
                f" {named.model}=IN/OUT > 0 (the cap must be live)",
                err=True,
            )
            raise typer.Exit(2)

    engine = _open_engine(settings)
    run_id: int | None = None
    saved: int | None = None
    try:
        spend = RunSpend()
        try:
            if named is not None:
                llm = _make_recall_named_llm(
                    settings,
                    named,
                    engine,
                    spend=spend,
                    max_tokens=max_tokens,
                    reasoning=reasoning,
                )
            elif max_tokens is not None:
                llm = _make_recall_llm(settings, engine, cloud=cloud, max_tokens=max_tokens)
            else:
                llm = _make_recall_llm(settings, engine, cloud=cloud)
        except (ValueError, LlmError) as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        if named is not None:  # RECALL-755: endpoint check before opening the recall run
            typer.echo(f"preflight: {named.setting} {named.model} on provider {named.provider}")
            _preflight_named(
                settings, engine, [named], budget_usd=settings.llm_budget_usd, spend=spend
            )
        run_id = _open_run(engine, "recall")
        try:
            try:
                rows = recall_candidates(
                    llm, pack, segment=segment, country=country, limit=limit, run_id=run_id
                )
            except (RecallError, LlmError) as exc:  # messages never carry model output
                _close_run(engine, run_id, FAILED)
                typer.echo(f"error {type(exc).__name__}: {exc}", err=True)
                raise typer.Exit(1) from None
            with _excluded_domains(pack) as excluded:
                rows = [row for row in rows if not excluded.refuse(row.url)]
            for row in rows:
                typer.echo(f"{row.name}\t{row.url}")
            saved = record_candidates(engine, rows) if save else None
        except (SQLAlchemyError, typer.Exit):
            raise
        except BaseException as exc:  # AB-02: any other abort closes the row FAILED
            _close_run_aborting(engine, run_id, exc)
            raise
        _close_run(engine, run_id, FINISHED)
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, run_id, exc)
    finally:
        engine.dispose()
    if saved is not None:
        typer.echo(f"saved {saved} candidates")


@app.command(name="recall", help="Ask the LLM for candidate providers (unverified channel).")
def recall(
    scope: ScopeOpt,
    segment: Annotated[str, typer.Option("--segment", help="Scope segment id.")],
    country: Annotated[str, typer.Option("--country", help="Country code in the scope.")],
    limit: Annotated[int, typer.Option("--limit", help="Max candidates (1-100).")] = 20,
    save: Annotated[
        bool, typer.Option("--save", help="Persist results as candidate rows.")
    ] = False,
    cloud: Annotated[
        bool, typer.Option("--cloud", help="Use the cloud model (DM_CLOUD_LLM_MODEL).")
    ] = False,
    extractor_model: Annotated[
        bool,
        typer.Option(
            "--extractor-model",
            help="RD-00 opt-in: recall on the named DM_EXTRACTOR_MODEL (else DM_CLOUD_LLM_MODEL).",
        ),
    ] = False,
    max_tokens: Annotated[
        int | None,
        typer.Option(
            "--max-tokens",
            help="Max output tokens for the recall call (default: provider setting).",
        ),
    ] = None,
    reasoning: Annotated[
        Literal["on", "off", "low"] | None,
        typer.Option(
            "--reasoning",
            help="Control model reasoning (on, off, low); requires --extractor-model."
            " Default: not sent. Refused for providers without a known field.",
        ),
    ] = None,
) -> None:
    """Print one ``name\turl`` line per recalled candidate (DS-03)."""
    if not 1 <= limit <= RECALL_MAX_LIMIT:
        typer.echo(f"error: --limit must be between 1 and {RECALL_MAX_LIMIT}", err=True)
        raise typer.Exit(2)
    run_recall(
        scope,
        segment,
        country,
        limit,
        save,
        cloud,
        extractor_model=extractor_model,
        max_tokens=max_tokens,
        reasoning=reasoning,
    )


def _cost_line(row: CostSummaryRow) -> str:
    return (
        f"calls {row.calls} ok {row.ok} error {row.error} tokens_in {row.tokens_in}"
        f" tokens_out {row.tokens_out} cost {row.cost:.6f}"
        f" mean_latency_ms {row.mean_latency_ms:.1f} max_latency_ms {row.max_latency_ms}"
    )


def run_cost_report(run_id: int | None, since: str | None = None) -> None:
    """Print one line per (stage, purpose, model) from ``llm_call`` plus a ``total`` line (CO-01).

    Aggregation happens in SQL via :func:`core.llm_calls.summarise_llm_calls`; ``since`` (an
    ISO-8601 timestamp, UTC when it has no offset) keeps only calls created at or after it. A
    bad ``since`` exits 2 with ``error: --since must be an ISO-8601 timestamp``; an unknown
    ``run_id`` exits 2 with ``error: run <ID> not found``; database errors exit 2.
    """
    cutoff: datetime | None = None
    if since is not None:
        try:
            parsed = datetime.fromisoformat(since)
            # OverflowError: an offset can push year 1 or 9999 out of range in UTC.
            cutoff = parsed.astimezone(UTC) if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        except (ValueError, OverflowError):
            typer.echo("error: --since must be an ISO-8601 timestamp", err=True)
            raise typer.Exit(2) from None
    try:
        settings = load_settings()
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    engine = _open_engine(settings)
    try:
        with Session(engine) as session:
            if run_id is not None and session.get(Run, run_id) is None:
                typer.echo(f"error: run {run_id} not found", err=True)
                raise typer.Exit(2)
            rows = summarise_llm_calls(session, run_id=run_id, since=cutoff)
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    finally:
        engine.dispose()
    for row in rows:
        typer.echo(f"stage {row.stage} purpose {row.purpose} model {row.model} {_cost_line(row)}")
    calls = sum(r.calls for r in rows)
    total = CostSummaryRow(
        stage="",
        purpose="",
        model="",
        calls=calls,
        ok=sum(r.ok for r in rows),
        error=sum(r.error for r in rows),
        tokens_in=sum(r.tokens_in for r in rows),
        tokens_out=sum(r.tokens_out for r in rows),
        cost=sum(r.cost for r in rows),
        mean_latency_ms=(sum(r.mean_latency_ms * r.calls for r in rows) / calls if calls else 0.0),
        max_latency_ms=max((r.max_latency_ms for r in rows), default=0),
    )
    typer.echo(f"total {_cost_line(total)}")


@app.command(name="cost-report", help="Print LLM call cost and latency per stage, purpose, model.")
def cost_report(
    run_id: Annotated[int | None, typer.Option("--run", help="Only this run id.")] = None,
    since: Annotated[
        str | None,
        typer.Option(
            "--since",
            metavar="ISO_TIMESTAMP",
            help="Only calls created at or after this ISO-8601 time (UTC if no offset).",
        ),
    ] = None,
) -> None:
    """Aggregate ``llm_call`` rows per (run.stage, purpose, model); read-only (CO-01).

    ``--since`` excludes earlier rows, e.g. those a copied database inherited.
    """
    run_cost_report(run_id, since)


@app.command(name="cloud-spend", help="Print cumulative cloud spend from the CS-01 ledger.")
def cloud_spend(
    output_format: Annotated[
        str, typer.Option("--format", help="Output format: text or json.")
    ] = "text",
) -> None:
    """Print ledger total, cap, headroom and entry count; read-only (CS-01).

    Exits 2 when ``DM_CLOUD_SPEND_LEDGER`` is unset, the format is unknown, or a ledger line is
    malformed (the message names the line number).
    """
    if output_format not in ("text", "json"):
        typer.echo("error: --format must be text or json", err=True)
        raise typer.Exit(2)
    try:
        settings = load_settings()
        ledger = settings.cloud_spend_ledger
        if ledger is None:
            raise ValueError("DM_CLOUD_SPEND_LEDGER is not set")
        summary = read_ledger_total(ledger)
    except ValueError as exc:  # includes CloudSpendRefused
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    cap = settings.cloud_cumulative_cap_usd
    headroom = cap - summary.total_usd
    if output_format == "json":
        typer.echo(
            json.dumps(
                {
                    "total_usd": round(summary.total_usd, 6),
                    "cap_usd": cap,
                    "headroom_usd": round(headroom, 6),
                    "entries": summary.entries,
                }
            )
        )
        return
    typer.echo(
        f"total {summary.total_usd:.4f} USD cap {cap:.4f} USD"
        f" headroom {headroom:.4f} USD entries {summary.entries}"
    )


def _gold_pick_transport() -> Transport | None:
    """HTTP transport for the gold-pick cloud judge; ``None`` is urllib. The test seam."""
    return None


def run_gold_pick(
    scope: Path,
    db: str | None,
    out: Path,
    entities: int,
    per_entity: int,
    clean: bool,
    backend: str,
    min_evidence_chars: int = 0,
) -> None:
    """Write blind ``cells.jsonl`` and ``cells.key.jsonl`` from current assessments (GS-01).

    Read-only without ``--clean``. With ``--clean`` one cloud call judges each candidate (at most
    2 x entities x per-entity calls), each logged as an ``llm_call`` row under one ``gold-pick``
    run row (the FK target ``cost-report`` groups by). Before every call this run's logged
    spend plus the call's worst case must stay within ``DM_LLM_BUDGET_USD``; a zero budget or
    zero cloud rates refuse to start. Argument, budget and pack errors exit 2; nothing is
    written on a refusal.
    """
    settings = _load(scope)
    if db is not None:
        settings = dataclasses.replace(settings, database_url=db)
    pack = _load_pack_or_exit(scope)
    if entities < 1 or per_entity < 1:
        typer.echo("error: --entities and --per-entity must be at least 1", err=True)
        raise typer.Exit(2)
    criteria = {c.id: c.question for t in pack.rubric.topics for c in t.criteria}
    engine = _open_engine(settings)
    run_id: int | None = None
    try:
        judge: Judge | None = None
        if clean:
            if backend.strip().lower() not in ("cloud", "anthropic", "claude"):
                raise GoldPickError("--clean uses the cloud backend only (--backend cloud)")
            llm = build_llm(
                settings,
                "cloud",
                db=engine,
                transport=_gold_pick_transport(),
                timeout=settings.llm_timeout_s,
            )
            holder: dict[str, int] = {}

            def complete(prompt: str) -> dict[str, object] | None:
                return llm.complete(
                    prompt, purpose=CLEAN_PURPOSE, run_id=holder["run"], json_schema=CLEAN_SCHEMA
                ).parsed

            judge = make_cloud_judge(
                complete,
                engine,
                model=llm.model,
                budget_usd=settings.llm_budget_usd,
                rate_in=settings.cloud_cost_per_mtok_in,
                rate_out=settings.cloud_cost_per_mtok_out,
                max_tokens=settings.cloud_max_tokens,
                run_id=lambda: holder["run"],
            )
            run_id = _open_run(engine, GOLD_PICK_STAGE)
            holder["run"] = run_id
        result = pick_cells(
            engine,
            pack.scope.id,
            criteria,
            entities=entities,
            per_entity=per_entity,
            judge=judge,
            max_judge_calls=2 * entities * per_entity if clean else None,
            min_evidence_chars=min_evidence_chars,
        )
    except (GoldPickError, ValueError) as exc:
        if run_id is not None:
            _close_run(engine, run_id, FAILED)
        engine.dispose()
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    except LlmError as exc:
        if run_id is not None:
            _close_run(engine, run_id, FAILED)
        engine.dispose()
        typer.echo(f"error: cloud judge failed ({type(exc).__name__}: {exc})", err=True)
        raise typer.Exit(1) from None
    except SQLAlchemyError as exc:
        try:
            _exit_database_unavailable(engine, run_id, exc)
        finally:
            engine.dispose()
    except BaseException as exc:  # any other abort: close the row FAILED, keep exc (AB-03)
        try:
            _close_run_aborting(engine, run_id, exc)
        finally:
            engine.dispose()
        raise
    if run_id is not None:
        _close_run(engine, run_id, FINISHED)
    engine.dispose()
    try:
        write_cells(out, result.cells)
    except OSError as exc:
        typer.echo(f"error: cannot write {out}: {exc.strerror or exc}", err=True)
        raise typer.Exit(2) from None
    statuses = len({c.status for c in result.cells})
    typer.echo(
        f"cells {len(result.cells)} entities {len({c.primary_domain for c in result.cells})}"
        f" statuses {statuses} judged {result.judged} rejected {result.rejected}"
        f" too_short {result.too_short}"
    )
    if result.exhausted_calls:
        typer.echo("warning: cloud call bound (2 x target) reached before the target was met")


@app.command(name="gold-pick", help="Pick and freeze a blind gold-set cell file (GS-01).")
def gold_pick(
    scope: ScopeOpt,
    out: Annotated[Path, typer.Option("--out", help="Output directory.")],
    db: Annotated[
        str | None, typer.Option("--db", help="Database URL; default DM_DATABASE_URL.")
    ] = None,
    entities: Annotated[int, typer.Option("--entities", help="Entities to sample.")] = 8,
    per_entity: Annotated[int, typer.Option("--per-entity", help="Cells per entity.")] = 5,
    clean: Annotated[
        bool, typer.Option("--clean/--no-clean", help="Cloud-judge each candidate cell.")
    ] = False,
    backend: Annotated[str, typer.Option("--backend", help="Judge backend (cloud).")] = "cloud",
    min_evidence_chars: Annotated[
        int,
        typer.Option(
            "--min-evidence-chars",
            help="Skip cells whose summed evidence chunk text is shorter (0 = keep all).",
        ),
    ] = 0,
) -> None:
    """Write cells.jsonl (blind) and cells.key.jsonl (model status) for labelling."""
    run_gold_pick(scope, db, out, entities, per_entity, clean, backend, min_evidence_chars)


@app.command(name="gold-pages", help="Write blind review pages for a gold-set cells file (GS-03).")
def gold_pages(
    scope: ScopeOpt,
    cells: Annotated[Path, typer.Option("--cells", help="GS-01 cells.jsonl (blind file).")],
    root: Annotated[Path, typer.Option("--root", help="GS-02 review-server root to write.")],
    anchor: Annotated[
        Path | None,
        typer.Option("--anchor", help="GS-06 anchor JSON: mark those cells and list them first."),
    ] = None,
) -> None:
    """Write pages/<cell_id>.html, pages.json and INSTRUCTIONS.md; never reads the key file."""
    pack = _load_pack_or_exit(scope)
    try:
        ids = read_anchor(anchor) if anchor is not None else None
        registry = write_gold_pages(pack, cells, root, anchor=ids)
    except (OSError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    typer.echo(f"wrote {len(registry)} pages to {root}")


@app.command(name="gold-anchor", help="Pick a stratified anchor subset of gold cells (GS-06).")
def gold_anchor(
    cells: Annotated[Path, typer.Option("--cells", help="GS-01 cells.jsonl (blind file).")],
    key: Annotated[Path, typer.Option("--key", help="GS-01 cells.key.jsonl (model status).")],
    out: Annotated[Path, typer.Option("--out", help="Anchor JSON to write.")],
    n: Annotated[int, typer.Option("--n", help="Cells to pick (capped at the cell count).")] = 15,
    seed: Annotated[int, typer.Option("--seed", help="Random seed.")] = 1,
) -> None:
    """Write {cell_ids, n, seed, strata}; prints only the count (no status text)."""
    try:
        result = pick_anchor(cells, key, n=n, seed=seed)
        write_anchor(out, result)
    except (OSError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    typer.echo(f"wrote {result['n']} anchor cells to {out}")


@app.command(name="gold-import", help="Import GS-02 review answers as gold labels (GS-04).")
def gold_import(
    scope: ScopeOpt,
    root: Annotated[Path, typer.Option("--root", help="GS-02 review root with answers.json.")],
    cells: Annotated[Path, typer.Option("--cells", help="GS-01 cells.jsonl (blind file).")],
    out: Annotated[Path, typer.Option("--out", help="Directory for labels.jsonl + notes.")],
    force: Annotated[
        bool, typer.Option("--force", help="Overwrite an existing labels.jsonl.")
    ] = False,
) -> None:
    """Write <out>/labels.jsonl (core.gold_set format) and <out>/label_notes.jsonl."""
    pack = _load_pack_or_exit(scope)
    statuses = {s.id for s in pack.rubric.status_scale}
    try:
        summary = import_labels(root, cells, out, statuses, force=force)
    except (OSError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    typer.echo(
        f"imported {summary.imported} unanswered {summary.unanswered}"
        f" cant_judge {summary.cant_judge} to {out}"
    )


@app.command(name="gold-adjudicate", help="Split two judges' answers into agreed/disputed.")
def gold_adjudicate(
    a: Annotated[Path, typer.Option("--a", help="Judge A answers.json.")],
    b: Annotated[Path, typer.Option("--b", help="Judge B answers.json.")],
    cells: Annotated[Path, typer.Option("--cells", help="GS-01 cells.jsonl (blind file).")],
    out: Annotated[Path, typer.Option("--out", help="Output directory.")],
    resolved: Annotated[
        Path | None, typer.Option("--resolved", help="Adjudicator answers.json for disputes.")
    ] = None,
    force: Annotated[bool, typer.Option("--force", help="Overwrite existing outputs.")] = False,
) -> None:
    """Write <out>/agreed.json + disputed.jsonl; with --resolved also <out>/answers.json (GS-07)."""
    try:
        s = adjudicate(a, b, cells, out, resolved_path=resolved, force=force)
    except (OSError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    line = f"agreed {s.agreed} disputed {s.disputed} unjudged {s.unjudged}"
    if resolved is not None:
        line += f" resolved {s.resolved} open {s.open}"
    typer.echo(f"{line} to {out}")


def run_snapshot_diff(entity_id: int, base_run_id: int | None, head_run_id: int | None) -> None:
    """Print one ``<status>\turl`` line per URL plus a ``total`` line (SD-01); read-only."""
    try:
        settings = load_settings()
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    engine = _open_engine(settings)
    try:
        diff = diff_entity_runs(engine, entity_id, base_run_id, head_run_id)
    except SnapshotDiffError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    finally:
        engine.dispose()
    for item in diff.urls:
        typer.echo(f"{item.status}\t{item.url}")
    counts = diff.counts()
    typer.echo("total " + " ".join(f"{k} {v}" for k, v in counts.items()))


@app.command(name="snapshot-diff", help="Compare one entity's snapshots per URL across two runs.")
def snapshot_diff(
    entity_id: Annotated[int, typer.Option("--entity", help="Entity id.")],
    base_run: Annotated[int | None, typer.Option("--base-run", help="Base run id.")] = None,
    head_run: Annotated[int | None, typer.Option("--head-run", help="Head run id.")] = None,
) -> None:
    """Classify URLs as changed/unchanged/added/removed by page text, else sha256 (SD-05)."""
    run_snapshot_diff(entity_id, base_run, head_run)


def run_reassess_plan(entity_id: int, base_run_id: int | None, head_run_id: int | None) -> None:
    """Print one line per current assessment a snapshot diff makes stale, then a total (SD-02)."""
    try:
        settings = load_settings()
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    engine = _open_engine(settings)
    try:
        plan = stale_assessments(engine, entity_id, base_run_id, head_run_id)
    except SnapshotDiffError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    finally:
        engine.dispose()
    for item in plan.stale:
        urls = ",".join(f"{u.status}:{u.url}" for u in item.urls)
        typer.echo(f"{item.criterion_id}\t{item.rubric_version}\t{item.assessment_id}\t{urls}")
    typer.echo(f"total stale {len(plan.stale)} current {plan.current}")


@app.command(name="reassess-plan", help="List current assessments a re-crawl makes stale.")
def reassess_plan(
    entity_id: Annotated[int, typer.Option("--entity", help="Entity id.")],
    base_run: Annotated[int | None, typer.Option("--base-run", help="Base run id.")] = None,
    head_run: Annotated[int | None, typer.Option("--head-run", help="Head run id.")] = None,
) -> None:
    """Read-only plan of stale assessments from a snapshot diff (SD-02); no re-assessment."""
    run_reassess_plan(entity_id, base_run, head_run)


@app.command(name="digest", help="Print a deterministic per-entity site digest (CV-01).")
def digest(
    entity_id: Annotated[int | None, typer.Option("--entity", help="Entity id.")] = None,
    all_entities: Annotated[bool, typer.Option("--all", help="Every entity.")] = False,
    stats: Annotated[bool, typer.Option("--stats", help="With --all: stats lines.")] = False,
    text: Annotated[bool, typer.Option("--text", help="With --entity: print the text.")] = False,
    cap: Annotated[int, typer.Option("--cap", min=0, help="Character cap per entity.")] = (
        DIGEST_DEFAULT_CAP
    ),
) -> None:
    """``--entity ID [--text]`` or ``--all --stats``; read-only, no model call."""
    if (entity_id is None) == (not all_entities) or (all_entities and not stats):
        typer.echo("error: give --entity ID or --all --stats", err=True)
        raise typer.Exit(2)
    try:
        settings = load_settings()
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    engine = _open_engine(settings)
    try:
        if entity_id is not None:
            d = build_digest(engine, entity_id, cap=cap)
            typer.echo(
                f"entity {d.entity_id} pages {d.pages_included} omitted {d.pages_omitted}"
                f" chars {d.chars} sha256 {d.sha256}"
            )
            if text:
                typer.echo(d.text)
            return
        sizes: list[int] = []
        for d in iter_digests(engine, cap=cap):
            sizes.append(d.chars)
            typer.echo(
                f"entity {d.entity_id} pages {d.pages_included} omitted {d.pages_omitted}"
                f" chars {d.chars}"
            )
        sizes.sort()
        median = sizes[(len(sizes) - 1) // 2] if sizes else 0
        typer.echo(f"entities {len(sizes)} median_chars {median} max_chars {max(sizes, default=0)}")
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    finally:
        engine.dispose()


def _make_understand_llm(
    settings: Settings,
    db: DbTarget,
    *,
    spend: RunSpend | None = None,
    named: model_routing.NamedModel | None = None,
) -> LLM:
    """Build the extractor for ``landscape understand`` (CV-05 long path); the test seam.

    Default: the cloud model. ``named`` (``--extractor-model``, RD-00 round 509): the resolved
    ``DM_EXTRACTOR_MODEL`` at its provider endpoint via :func:`build_named_llm`, with the same
    budget, timeout and spend counter, its ``DM_MODEL_RATES`` and the CS-01 ledger.
    """
    if named is not None:
        return build_named_llm(
            settings, named, db=db, budget_usd=settings.llm_budget_usd,
            timeout=settings.llm_timeout_s, spend=spend,
        )  # fmt: skip
    return build_llm(
        settings,
        "cloud",
        db=db,
        budget_usd=settings.llm_budget_usd,
        timeout=settings.llm_timeout_s,
        spend=spend,
    )


def _unit_done(engine: Engine, stage: str, key: str, input_hash: str) -> bool:
    with Session(engine) as session:
        status = session.scalar(
            select(WorkUnit.status).where(
                WorkUnit.stage == stage,
                WorkUnit.unit_key == key,
                WorkUnit.input_hash == input_hash,
            )
        )
    return status == DONE


def _brief_has_content(engine: Engine, brief: CurrentBrief, digest: SiteDigest, cap: int) -> bool:
    """SD-06: whether ``brief`` was built from today's content; ``digest`` is today's at ``cap``.

    The rule of the staged staleness check (:func:`_current_digest_sha`), at the brief's own cap.
    A brief from before that column is read at ``cap``."""
    if brief.digest_sha256 == digest.sha256:
        return True
    own = brief.digest_cap or cap
    if own != cap:
        digest = build_digest(engine, digest.entity_id, cap=own)
    return same_content_as_built(engine, digest, brief.digest_sha256, brief.created_at, cap=own)


class _UnderstandCapStop(Exception):
    """Raised by the handler so StageRunner leaves the entity undone and stops (CAP-701)."""


def run_understand(
    scope: Path,
    entity_id: int | None,
    all_entities: bool,
    cap: int,
    path: str = "long",
    verify: bool = True,
    cloud_verifier: bool = False,
    checklist: bool = False,
    extractor_model: bool = False,
    status: str | None = None,
) -> None:
    """Steps 7a+7b, long path: one cloud call per entity over its digest (CV-05).

    ``path="map-reduce"`` (CV-09, :mod:`core.understand_mapreduce`): one map call per uncached
    page plus one reduce call; its own input hash, pre-flight via
    :func:`core.understand_mapreduce.plan_cost`, briefs marked ``map_reduce``.

    ``--entity ID`` or ``--all`` (digests streamed one at a time). Each entity is one StageRunner
    unit of stage ``understand`` keyed by entity id with :func:`core.understand.cache_hash`
    (digest content hash, pack offering hash, prompt version, model) as input hash: an unchanged
    entity is skipped with no call, also after an identical re-crawl (SD-06). A done unit counts
    only while the entity's current brief is from today's content, so a text that went A, B and
    back to A runs again; a unit done before SD-06 is found through that brief.
    Pre-flight (§4.3 rule 1, per run; BG-02): the planned cost of every
    uncached call, measured on stored calls of the same model and purpose or else the worst case
    (BG-03, :mod:`core.cost_estimate`), must stay within ``DM_LLM_BUDGET_USD`` (prior DB
    spend does not count; the CS-01 ledger caps across runs), and budget and cloud rates must be
    above zero; otherwise exit 2 before any call or run row. During the run the extractor and
    the verifier share one spend counter (LB-03): once their billed calls, failed ones included,
    reach the budget, neither makes another call. Per entity: one ``entity_brief`` and its
    ``offering`` rows in one transaction. Prints ``entity N brief B items I roles R site_kind K
    abstain A`` per stored entity, with ``moved_quotes N`` when N kept quotes stand in another
    section than the cited one (QUOTEPAGE-784), ``cost planned P USD actual A USD (basis: ...)``
    (actual from this run's ``llm_call`` rows) and ``understood X skipped Y failed Z``; any
    failed unit exits 1. CAP-701: the budget refusing a call (``LlmBudgetExceeded``) stops the run
    (``failed``, exit 1): the refused entity and the later ones this run would have done are
    ``not_done``, not failed, and one stderr line names them; they are read without a call.

    ``verify`` (default on; ``--no-verify`` turns it off) adds the CV-06 blind inventory
    verifier: one call per entity with a nonempty inventory on the local verifier model
    (``_make_verify_llm``, ``DM_VERIFIER_MODEL``). Its model joins the cache key and its planned
    cost (:func:`core.inventory_verify.preflight_prompt`, its own measured profile, priced at the
    rates its calls are charged at: ``DM_LOCAL_COST_PER_MTOK_IN/OUT``, or the cloud rates with
    ``--cloud-verifier``; those rates must be above zero, else exit 2 before any call or run row)
    joins the pre-flight. Both paths: on ``path="map-reduce"`` it runs on the reduced
    inventory exactly as on the long path and joins the map-reduce cache key and pre-flight the
    same way.
    ``cloud_verifier`` (``--cloud-verifier``, CV-10) builds that verifier on the cloud model
    instead; its model joins the cache key the same way. No effect when no verifier is built.
    ``checklist`` (``--checklist``, CV-10, off by default) adds the per-offering present/absent
    step (:func:`core.understand.build_prompt`); it joins the cache key and the stored prompt
    version. Long path only: with ``path="map-reduce"`` it exits 2.
    ``extractor_model`` (``--extractor-model``, RD-00 follow-up, off by default) runs the
    extractor on the named ``DM_EXTRACTOR_MODEL`` (:func:`core.model_routing.resolve`, else
    ``DM_CLOUD_LLM_MODEL``) at its provider endpoint instead of the Anthropic cloud backend; its
    ``DM_MODEL_RATES`` price the extractor's pre-flight and must be above zero. A resolve error,
    an unprefixed name of a configured provider's family (ROUTE-692) or missing rates exit 2
    before any call or run row; the verifier's own rates (above) are then still required whenever
    a verifier is built; ``--no-verify`` runs without. After the budget pre-flight the model and
    its provider are printed and one tiny call checks the endpoint (``preflight`` run, as
    ``support-check``); failure exits 2.
    ``status`` (STATUS-778) needs ``--all`` (exit 2): the pre-flight and the run take only the
    unmerged entities with that screening status; it is not in the cache key.
    """
    _check_all_status(status, all_entities)
    if (entity_id is None) == (not all_entities):
        typer.echo("error: give --entity ID or --all", err=True)
        raise typer.Exit(2)
    if checklist and path == "map-reduce":
        typer.echo("error: --checklist is long path only", err=True)
        raise typer.Exit(2)
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    if settings.llm_budget_usd <= 0:
        typer.echo("error: understand needs DM_LLM_BUDGET_USD > 0 (the cap must be live)", err=True)
        raise typer.Exit(2)
    named: model_routing.NamedModel | None = None
    if extractor_model:
        try:
            named = model_routing.resolve(settings, model_routing.EXTRACTOR)
            model_routing.require_explicit_provider(settings, [named])
        except model_routing.ModelRoutingError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        if named.rate_in <= 0 or named.rate_out <= 0:
            typer.echo(
                f"error: {named.setting} ({named.model}) needs DM_MODEL_RATES"
                f" {named.model}=IN/OUT > 0 (the cap must be live)",
                err=True,
            )
            raise typer.Exit(2)
    # The default extractor is the cloud backend; the verifier is charged at its own backend's
    # rates (local unless --cloud-verifier), so each is checked at the rates it is billed at.
    if named is None or (verify and cloud_verifier):
        if settings.cloud_cost_per_mtok_in <= 0 or settings.cloud_cost_per_mtok_out <= 0:
            typer.echo(
                "error: understand needs DM_CLOUD_COST_PER_MTOK_IN/OUT > 0 (the cap must be live)",
                err=True,
            )
            raise typer.Exit(2)
    v_in, v_out = _verifier_rates(settings, cloud=cloud_verifier)
    if verify and not cloud_verifier and (v_in <= 0 or v_out <= 0):
        typer.echo(
            "error: understand's local verifier needs DM_LOCAL_COST_PER_MTOK_IN/OUT > 0"
            " (the cap must be live; --no-verify runs without)",
            err=True,
        )
        raise typer.Exit(2)
    offerings = pack.rubric.offerings
    offer_hash = understand_mod.offering_hash(offerings)
    formal_terms = pack.scope.formal_documents
    formal_notices = formal_notice_ages(pack)  # SO-09: {} unless a criterion is flagged
    engine = _open_engine(settings)
    run_id: int | None = None

    def digests() -> Iterator[SiteDigest]:
        if entity_id is not None:
            yield build_digest(engine, entity_id, cap=cap)
        else:
            yield from iter_digests(engine, cap=cap, status=status)

    try:
        spend = RunSpend()  # LB-03: one budget for the extractor and the verifier
        try:
            llm = _make_understand_llm(settings, engine, spend=spend, named=named)
        except (ValueError, LlmError) as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        model = llm.model
        mr = path == "map-reduce"
        verifier: LLM | None = None
        if verify:  # CV-06 verifier, both paths
            try:
                verifier = _make_verify_llm(settings, engine, cloud=cloud_verifier, spend=spend)
            except (ValueError, LlmError) as exc:
                typer.echo(f"error: {exc}", err=True)
                raise typer.Exit(2) from None
        vmodel = verifier.model if verifier is not None else None

        def hash_fn(eid: int, digest_hash: str, formal: Sequence[str]) -> str:
            if mr:
                return mapreduce_mod.cache_hash(
                    eid,
                    digest_hash,
                    offer_hash,
                    model,
                    verifier_model=vmodel,
                    formal_documents=formal,
                )
            return understand_mod.cache_hash(
                eid,
                digest_hash,
                offer_hash,
                model,
                verifier_model=vmodel,
                checklist=checklist,
                formal_documents=formal,
            )

        # One small entry per entity, so the run does not repeat the pre-flight's digest build.
        reusable: dict[tuple[int, str], bool] = {}

        def unit_state(d: SiteDigest) -> tuple[str, bool]:
            """The unit's input hash and whether a model call is owed (SD-06); read-only."""
            eid = d.entity_id
            # SO-06: of the pages the model reads; a page cut off by the cap has no say.
            first = [page.chunk_ids[0] for page in d.pages if page.chunk_ids]
            formal = formal_documents(engine, first, formal_terms)
            h = hash_fn(eid, d.content_sha256, formal)
            if d.pages_included == 0:
                return h, False
            brief = next(iter(current_briefs(engine, [eid])), None)
            if brief is None:
                return h, True
            # The last two are the keys of before SD-06: today's chunk ids, then the brief's.
            for digest_hash in (d.content_sha256, d.sha256, brief.digest_sha256):
                done = hash_fn(eid, digest_hash, formal)
                if not _unit_done(engine, understand_mod.STAGE, str(eid), done):
                    continue
                key = (brief.id, d.sha256)
                if key not in reusable:
                    reusable[key] = _brief_has_content(
                        engine, brief, d, cap
                    ) and not _brief_labels_changed(engine, brief, formal_terms)
                return (done, False) if reusable[key] else (h, True)
            return h, True

        # BG-03: measured figures of earlier calls, else the worst case; read once per run.
        profile = cost_estimate.load_profile(engine, model, understand_mod.PURPOSE)
        basis = f"extractor {profile.basis}"
        measured = profile.measured
        vprofile = cost_estimate.UNMEASURED
        if vmodel is not None:
            vprofile = cost_estimate.load_profile(engine, vmodel, inventory_verify.PURPOSE)
            basis += f"; verifier {vprofile.basis}"
            measured = measured or vprofile.measured

        # The named extractor is priced at its DM_MODEL_RATES; the verifier at its own rates.
        x_in = named.rate_in if named is not None else settings.cloud_cost_per_mtok_in
        x_out = named.rate_out if named is not None else settings.cloud_cost_per_mtok_out

        def planned(
            prompt: str, prof: cost_estimate.CostProfile, *, extractor: bool = False
        ) -> float:
            return cost_estimate.estimate_cost(
                len(prompt.encode("utf-8")),
                prof,
                rate_in=x_in if extractor else v_in,
                rate_out=x_out if extractor else v_out,
                max_tokens=settings.cloud_max_tokens,
            )

        projected = 0.0
        for d in digests():
            if not unit_state(d)[1]:
                continue
            if mr:
                projected += mapreduce_mod.plan_cost(
                    engine,
                    d,
                    offerings,
                    offer_hash,
                    model,
                    rate_in=x_in,
                    rate_out=x_out,
                    max_tokens=settings.cloud_max_tokens,
                    profile=profile,
                )
            else:
                projected += planned(
                    understand_mod.build_prompt(d.text, offerings, checklist=checklist),
                    profile,
                    extractor=True,
                )
            if verifier is not None:
                projected += planned(inventory_verify.preflight_prompt(d.text, offerings), vprofile)
        if projected > settings.llm_budget_usd:  # per-run: this run has spent 0 (BG-02)
            _refuse_run_budget(
                projected, settings.llm_budget_usd, model, basis=basis, measured=measured
            )
        if named is not None:  # endpoint check, as support-check (one tiny logged call)
            typer.echo(
                f"preflight: {named.setting} {named.model} on provider {named.provider};"
                f" planned up to {projected:.4f} USD"
            )
            _preflight_named(
                settings, engine, [named], budget_usd=settings.llm_budget_usd, spend=spend
            )

        run_id = _open_run(engine, understand_mod.STAGE)
        current: dict[str, SiteDigest] = {}
        seen = understood = failed = 0
        not_done: list[int] = []

        def units() -> Iterator[tuple[str, str]]:
            nonlocal seen
            for d in digests():
                seen += 1
                current.clear()
                current[str(d.entity_id)] = d
                key = str(d.entity_id)
                input_hash, owed = unit_state(d)
                # A done unit is owed when the current brief has other content or other labels.
                if owed:
                    with Session(engine) as session, session.begin():
                        session.execute(
                            update(WorkUnit)
                            .where(
                                WorkUnit.stage == understand_mod.STAGE,
                                WorkUnit.unit_key == key,
                                WorkUnit.input_hash == input_hash,
                                WorkUnit.status == DONE,
                            )
                            .values(status=PENDING)
                        )
                yield key, input_hash

        def handle(key: str) -> None:
            nonlocal understood, failed
            try:
                understand_one(key)
            except LlmBudgetExceeded as exc:
                not_done.append(int(key))
                raise _UnderstandCapStop(str(exc)) from exc
            except (UnderstandError, LlmError):
                failed += 1
                raise
            understood += 1

        def understand_one(key: str) -> None:
            d = current[key]
            if d.pages_included == 0:
                typer.echo(f"entity {d.entity_id} no_pages")
                return
            assert run_id is not None
            if mr:
                u = mapreduce_mod.understand_entity_mapreduce(
                    engine,
                    llm,
                    run_id,
                    d,
                    offerings,
                    offer_hash,
                    model,
                    verifier=verifier,
                    formal_terms=formal_terms,
                    formal_notices=formal_notices,
                ).understanding
                brief_id = mapreduce_mod.store_understanding(
                    engine,
                    u,
                    d.sha256,
                    model=model,
                    run_id=run_id,
                    offering_hash=offer_hash,
                    digest_cap=cap,
                )
            else:
                u = understand_entity(
                    engine,
                    llm,
                    run_id,
                    d,
                    offerings,
                    verifier=verifier,
                    checklist=checklist,
                    formal_terms=formal_terms,
                    formal_notices=formal_notices,
                )
                version = (
                    understand_mod.CHECKLIST_PROMPT_VERSION
                    if checklist
                    else understand_mod.PROMPT_VERSION
                )
                brief_id = store_understanding(
                    engine,
                    u,
                    d.sha256,
                    model=model,
                    run_id=run_id,
                    prompt_version=version,
                    offering_hash=offer_hash,
                    digest_cap=cap,
                )
            typer.echo(
                f"entity {d.entity_id} brief {brief_id} items {len(u.items)}"
                f" roles {','.join(u.roles)} site_kind {u.site_kind}"
                f" abstain {u.abstain_reason or '-'} dropped_quotes {u.dropped_quotes}"
                f" dropped_items {u.dropped_items}"
                f" proposed_items {u.coverage.get('proposed_items', '-')}"
                + (f" moved_quotes {u.moved_quotes}" if u.moved_quotes else "")
            )

        work = units()
        try:
            try:
                StageRunner(engine).run(
                    understand_mod.STAGE,
                    work,
                    handle,
                    run_id=run_id,
                    catch=(UnderstandError, LlmError),
                )
            except _UnderstandCapStop:
                # Read the rest without a call: what is already done is skipped, as in a full run.
                not_done.extend(
                    int(key)
                    for key, input_hash in work
                    if not _unit_done(engine, understand_mod.STAGE, key, input_hash)
                )
        except SQLAlchemyError:
            raise
        except BaseException as exc:
            _close_run_aborting(engine, run_id, exc)
            raise
        _close_run(engine, run_id, FAILED if failed or not_done else FINISHED)
        spent = _run_spend(llm, engine, run_id) if not_done else 0.0
        actual = cost_estimate.run_cost(engine, run_id)
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, run_id, exc)
    finally:
        engine.dispose()
    typer.echo(f"cost planned {projected:.4f} USD actual {actual:.4f} USD (basis: {basis})")
    typer.echo(
        f"understood {understood} skipped {seen - understood - failed - len(not_done)}"
        f" failed {failed}" + _left(not_done)
    )
    if not_done:
        _echo_cap_stop(
            settings.llm_budget_usd,
            spent,
            _not_done("entities", len(not_done), not_done),
            "the same command skips the entities already done and runs the rest, paying again for"
            " an answer the stop left half-checked",
        )
    if failed or not_done:
        raise typer.Exit(1)


class UnderstandPath(StrEnum):
    long = "long"
    map_reduce = "map-reduce"


@app.command(
    name="understand",
    help=(
        "Steps 7a+7b (CV-05): one cloud call per entity over its site digest; stores an"
        " entity brief and its offering inventory. Refuses before any call when this run's"
        " planned calls would exceed DM_LLM_BUDGET_USD (per run); unchanged entities are"
        " skipped with no call. --verify (default) adds one blind inventory verifier call"
        " per entity on DM_VERIFIER_MODEL that may lower relations (both paths);"
        " --no-verify skips it. --cloud-verifier runs that verifier on the cloud model."
        " --extractor-model runs the extractor on DM_EXTRACTOR_MODEL at its provider endpoint."
    ),
)
def understand(
    scope: ScopeOpt,
    entity_id: Annotated[int | None, typer.Option("--entity", help="Entity id.")] = None,
    all_entities: Annotated[
        bool, typer.Option("--all", help="Every entity with snapshots, one at a time.")
    ] = False,
    status: AllStatusOpt = None,
    cap: Annotated[int, typer.Option("--cap", min=0, help="Digest character cap.")] = (
        DIGEST_DEFAULT_CAP
    ),
    path: Annotated[
        UnderstandPath,
        typer.Option(
            "--path",
            help="long: one call per entity; map-reduce: one call per page plus one merge.",
        ),
    ] = UnderstandPath.long,
    verify: Annotated[
        bool,
        typer.Option(
            "--verify/--no-verify",
            help=(
                "Blind inventory verifier (CV-06) on DM_VERIFIER_MODEL (or the cloud model with"
                " --cloud-verifier); both paths."
            ),
        ),
    ] = True,
    cloud_verifier: Annotated[
        bool,
        typer.Option(
            "--cloud-verifier",
            help=(
                "Inventory verifier on the cloud model (DM_CLOUD_LLM_MODEL); no effect with"
                " --no-verify."
            ),
        ),
    ] = False,
    checklist: Annotated[
        bool,
        typer.Option(
            "--checklist",
            help=(
                "CV-10 opt-in: the prompt also asks present/absent with a quote for every pack"
                " offering; long path only. Off by default."
            ),
        ),
    ] = False,
    extractor_model: Annotated[
        bool,
        typer.Option(
            "--extractor-model",
            help=(
                "RD-00 opt-in: extractor on the named DM_EXTRACTOR_MODEL (else"
                " DM_CLOUD_LLM_MODEL) at its provider endpoint, priced by DM_MODEL_RATES and"
                " preflighted; default is the cloud backend."
            ),
        ),
    ] = False,
) -> None:
    """``--entity ID`` or ``--all``; writes entity_brief + offering rows."""
    run_understand(
        scope, entity_id, all_entities, cap, path.value, verify, cloud_verifier, checklist,
        extractor_model, status,
    )  # fmt: skip


def _make_silent_audit_llm(settings: Settings, db: DbTarget) -> LLM:
    """Build the cloud model for ``landscape silent-audit`` (CV-13); the test seam."""
    return build_llm(
        settings,
        "cloud",
        db=db,
        budget_usd=settings.llm_budget_usd,
        timeout=settings.llm_timeout_s,
    )


def _make_silent_audit_named_llm(
    settings: Settings,
    db: DbTarget,
    named: model_routing.NamedModel,
    *,
    spend: RunSpend | None = None,
) -> LLM:
    """Build the named extractor model for ``silent-audit --extractor-model`` (AUDIT-757)."""
    return build_named_llm(
        settings,
        named,
        db=db,
        budget_usd=settings.llm_budget_usd,
        timeout=settings.llm_timeout_s,
        max_tokens=settings.cloud_max_tokens,
        spend=spend,
    )


def run_silent_audit(
    scope: Path,
    run: int,
    sample: int,
    seed: int,
    out: Path | None = None,
    *,
    extractor_model: bool = False,
) -> None:
    """CV-13: seeded sample of staged gated-out cells of assess run ``run``; counts only.

    :func:`core.silent_audit.sample_cells` draws up to ``sample`` cells with
    ``route_kind='silent'`` and a non-null ``abstain_reason`` (SQL seeded-hash order, bounded
    batches); :func:`core.silent_audit.prepare` retrieves each cell's most similar chunks (BM25).
    Pre-flight like ``understand`` (per run; BG-02): the worst-case cost of every planned call
    must stay within ``DM_LLM_BUDGET_USD`` (budget and rates above zero), otherwise exit 2
    before any call or run row. ``extractor_model`` (``--extractor-model``, AUDIT-757, opt-in)
    routes through ``DM_EXTRACTOR_MODEL`` (:func:`core.model_routing.resolve`, else
    ``DM_CLOUD_LLM_MODEL``) via :func:`_make_silent_audit_named_llm`, priced by ``DM_MODEL_RATES``
    and preflighted via :func:`_preflight_named` after the budget check and before opening the
    ``silent_audit`` run. Then one run row of stage ``silent_audit`` and one call per cell
    (purpose ``silent_audit`` in the LLM call log). Prints ``sampled S yes Y no N ungrounded U
    errors E no_evidence X`` and one ``reason R ...`` line per abstain reason; no assessment row
    changes and no page text is printed. With ``out``, after the run closes and the
    lines are printed, writes one JSON record (assess run id, silent-audit run id, sample, seed,
    counts) atomically (``<out>.tmp`` then rename); nothing is written on refusal or abort.
    CAP-700: when the spend cap stops the run with cells undone, the counts so far are printed and
    written as usual (the line ends with ``not_done D``, the record has ``cap_stop``), the run
    closes ``failed``, one stderr line gives the cap, the spend and the cells, and the exit is 1.
    Answers are not stored, so there is no resume: a rerun audits the sample from its start.
    """
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    if settings.llm_budget_usd <= 0:
        typer.echo(
            "error: silent-audit needs DM_LLM_BUDGET_USD > 0 (the cap must be live)", err=True
        )
        raise typer.Exit(2)
    named: model_routing.NamedModel | None = None
    if extractor_model:
        try:
            named = model_routing.resolve(settings, model_routing.EXTRACTOR)
            model_routing.require_explicit_provider(settings, [named])
        except model_routing.ModelRoutingError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        if named.rate_in <= 0 or named.rate_out <= 0:
            typer.echo(
                f"error: {named.setting} ({named.model}) needs DM_MODEL_RATES"
                f" {named.model}=IN/OUT > 0 (the cap must be live)",
                err=True,
            )
            raise typer.Exit(2)
        rate_in, rate_out = named.rate_in, named.rate_out
    else:
        if settings.cloud_cost_per_mtok_in <= 0 or settings.cloud_cost_per_mtok_out <= 0:
            typer.echo(
                "error: silent-audit needs DM_CLOUD_COST_PER_MTOK_IN/OUT > 0"
                " (the cap must be live)",
                err=True,
            )
            raise typer.Exit(2)
        rate_in, rate_out = settings.cloud_cost_per_mtok_in, settings.cloud_cost_per_mtok_out
    engine = _open_engine(settings)
    run_id: int | None = None
    try:
        spend = RunSpend() if named is not None else None
        try:
            if named is not None:
                llm = _make_silent_audit_named_llm(settings, engine, named, spend=spend)
            else:
                llm = _make_silent_audit_llm(settings, engine)
        except (ValueError, LlmError) as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        cells = silent_audit_mod.sample_cells(engine, run, sample, seed)
        items = silent_audit_mod.prepare(engine, pack.rubric, cells)
        projected = sum(
            understand_mod.worst_case_cost(
                silent_audit_mod.build_prompt(crit, chunks),
                rate_in=rate_in,
                rate_out=rate_out,
                max_tokens=settings.cloud_max_tokens,
            )
            for _, crit, chunks in items
            if crit is not None and chunks
        )
        if projected > settings.llm_budget_usd:  # per-run: this run has spent 0 (BG-02)
            _refuse_run_budget(projected, settings.llm_budget_usd, llm.model)
        if named is not None:  # AUDIT-757: endpoint check after budget check, before audit run
            assert spend is not None
            typer.echo(f"preflight: {named.setting} {named.model} on provider {named.provider}")
            _preflight_named(
                settings, engine, [named], budget_usd=settings.llm_budget_usd, spend=spend
            )
        run_id = _open_run(engine, silent_audit_mod.STAGE)
        try:
            counts = silent_audit_mod.audit(
                llm, items, run_id=run_id, catch=(LlmError,), stop=(LlmBudgetExceeded,)
            )
        except SQLAlchemyError:
            raise
        except BaseException as exc:
            _close_run_aborting(engine, run_id, exc)
            raise
        _close_run(engine, run_id, FAILED if counts.not_done else FINISHED)
        spent = _run_spend(llm, engine, run_id) if counts.not_done else 0.0
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, run_id, exc)
    finally:
        engine.dispose()
    typer.echo(counts.line())
    for reason in sorted(counts.by_reason):
        per = counts.by_reason[reason]
        typer.echo(f"reason {reason} " + " ".join(f"{k} {v}" for k, v in per.items()))
    if out is not None:
        record = {
            "assess_run_id": run,
            "silent_audit_run_id": run_id,
            "sample": sample,
            "seed": seed,
            "counts": counts.to_dict(),
        }
        if counts.not_done:
            record["cap_stop"] = {
                "cap_usd": settings.llm_budget_usd,
                "spend_usd": round(spent, 4),
                "cells_not_done": len(counts.not_done),
                "assessments_not_done": counts.not_done,
            }
        _write_atomic(out, json.dumps(record, indent=2) + "\n")
    if counts.not_done:
        _echo_cap_stop(
            settings.llm_budget_usd,
            spent,
            _not_done("cells", len(counts.not_done), counts.not_done, "assessments"),
            "silent-audit has no resume: a rerun audits and pays for the whole sample again;"
            " raise DM_LLM_BUDGET_USD or lower --sample",
        )
        raise typer.Exit(1)


@app.command(
    name="silent-audit",
    help=(
        "CV-13: seeded sample of staged gated-out (silent, abstained) cells of one assess run;"
        " one cloud call per cell asks whether a careful reader would find delivery evidence"
        " and grounds the quote. Prints counts only; changes no assessment. Refuses (exit 2)"
        " before any call when spend plus planned calls would exceed DM_LLM_BUDGET_USD."
    ),
)
def silent_audit(
    scope: ScopeOpt,
    run: Annotated[int, typer.Option("--run", help="Assess run id.")],
    sample: Annotated[int, typer.Option("--sample", min=0, help="Sample size N.")] = 20,
    seed: Annotated[int, typer.Option("--seed", min=0, help="Sample seed.")] = 0,
    out: Annotated[
        Path | None,
        typer.Option("--out", help="Also write the counts as JSON here (after the run closes)."),
    ] = None,
    extractor_model: Annotated[
        bool,
        typer.Option(
            "--extractor-model",
            help=(
                "RD-00 opt-in: audit on the named DM_EXTRACTOR_MODEL (else DM_CLOUD_LLM_MODEL)"
                " at its provider endpoint, priced by DM_MODEL_RATES and preflighted before"
                " opening the run."
            ),
        ),
    ] = False,
) -> None:
    """``--run ID --sample N --seed S [--out PATH] [--extractor-model]``; counts only."""
    run_silent_audit(scope, run, sample, seed, out, extractor_model=extractor_model)


SUPPORT_CHECK_DEFAULT_MAX_TOKENS = 4_096


def _make_support_check_llm(
    settings: Settings, db: DbTarget, *, max_tokens: int | None = None
) -> LLM:
    """Build the local judge for ``landscape support-check`` (RD-00 stage 2); the test seam."""
    if max_tokens is not None:
        settings = dataclasses.replace(settings, verifier_max_tokens=max_tokens)
    return _make_verify_llm(settings, db)


def _make_support_check_cloud_llm(
    settings: Settings, db: DbTarget, *, budget_usd: float, max_tokens: int | None = None
) -> LLM:
    """RD-02 interim cloud judge (same family as the extractor); the test seam.

    ``budget_usd`` is the hard per-run cap (``BudgetedLLM``) and the CS-01 cumulative-guard
    estimate. Removed with ``--judge cloud`` once the local verifier has rerun.
    """
    return build_llm(
        settings,
        "cloud",
        db=db,
        budget_usd=budget_usd,
        timeout=settings.llm_timeout_s,
        max_tokens=max_tokens,
    )


def _make_support_check_named_llm(
    settings: Settings,
    db: DbTarget,
    named: model_routing.NamedModel,
    *,
    budget_usd: float,
    spend: RunSpend | None = None,
    max_tokens: int | None = None,
    reasoning: Reasoning | ReasoningEffort | None = None,
) -> LLM:
    """RD-00 named judge (Op r500) at its provider endpoint, capped per run; the test seam."""
    return build_named_llm(
        settings, named, db=db, budget_usd=budget_usd, timeout=settings.llm_timeout_s,
        spend=spend, max_tokens=max_tokens, reasoning=reasoning,
    )  # fmt: skip


PREFLIGHT_PROMPT = "Reply with the single word OK."
PREFLIGHT_STAGE = "preflight"
# Room for a thinking model to finish its reasoning before the one-word reply (PREFLIGHT-733).
PREFLIGHT_MAX_TOKENS = 256


def _preflight_named(
    settings: Settings,
    engine: Engine,
    judges: list[model_routing.NamedModel],
    *,
    budget_usd: float,
    spend: RunSpend,
) -> None:
    """One tiny call per configured judge endpoint under one ``preflight`` run.

    Exits 1 on a spend-cap stop (:class:`LlmBudgetExceeded`) via :func:`_echo_cap_stop` without
    calling remaining endpoints, and exits 2 on any other failure. Calls are logged to
    ``llm_call`` with their model and cost and count against ``spend``. A reply cut at the output
    limit before any text (:class:`LlmTruncated`) is a pass: the endpoint answered and billed.
    Its ``llm_call`` row still has status ``error``. Error text names the setting, provider and
    error type only (never a key or URL).
    """
    run_id = _open_run(engine, PREFLIGHT_STAGE)
    failed: list[str] = []
    for idx, named in enumerate(judges):
        note = ""
        llm: LLM | None = None
        try:
            llm = _make_support_check_named_llm(
                settings, engine, named, budget_usd=budget_usd, spend=spend,
                max_tokens=PREFLIGHT_MAX_TOKENS,
            )  # fmt: skip
            llm.complete(PREFLIGHT_PROMPT, purpose=PREFLIGHT_STAGE, run_id=run_id)
        except LlmTruncated:
            note = " (reachable; reply cut at the output limit before any text)"
        except LlmBudgetExceeded:
            _close_run(engine, run_id, FAILED)
            remaining = [j.setting for j in judges[idx:]]
            spent = (
                max(spend.total, _run_spend(llm, engine, run_id))
                if llm is not None
                else spend.total
            )
            _echo_cap_stop(
                budget_usd,
                spent,
                _not_done("preflight endpoints", len(remaining), remaining),
                "no main work ran; raise the spend cap and run the same command again",
            )
            raise typer.Exit(1) from None
        except (ValueError, LlmError) as exc:
            failed.append(
                f"{named.setting} ({named.model} on provider {named.provider}):"
                f" {type(exc).__name__}"
            )
            continue
        typer.echo(
            f"preflight ok: {named.setting} {named.model} on provider {named.provider}{note}"
        )
    _close_run(engine, run_id, FAILED if failed else FINISHED)
    if failed:
        for line in failed:
            typer.echo(f"error: preflight failed for {line}", err=True)
        raise typer.Exit(2)


REPEAT_REASONING: Final = "low"
"""JUDGERETRY-783: setting of the one repeat of a judge call without a usable answer; at this
setting no call of docs/runs/JUDGECUT-783.md was left without one."""


def _documents_repeat(
    named: model_routing.NamedModel, reasoning: Reasoning | ReasoningEffort | None
) -> bool:
    """Whether a run at ``reasoning`` can repeat a call at :data:`REPEAT_REASONING`: not when it
    is that setting already, nor when the judge's provider does not document it."""
    if reasoning == REPEAT_REASONING:
        return False
    try:
        reasoning_fields(named.provider, REPEAT_REASONING)
    except ValueError:
        return False
    return True


class _NoCallLLM:
    """Judge stand-in when every pending quote was withheld (same family): never called."""

    def __init__(self, model: str) -> None:
        self.model = model

    def complete(self, prompt: str, **_: Any) -> Any:
        raise AssertionError("support-check: no quote should reach the judge")


def run_support_check(
    scope: Path,
    limit: int | None = None,
    rubric_version: str | None = None,
    out: Path | None = None,
    judge: str = "local",
    max_usd: float | None = None,
    cells: Sequence[int] | None = None,
    max_tokens: int | None = None,
    reasoning: Reasoning | ReasoningEffort | None = None,
    proof: Literal["quote", "passage"] = "quote",
) -> None:
    """RD-00 stage 2: judge every grounded quote of the current evidenced cells; append answers.

    ``judge='local'`` (default): the local verifier model (``DM_VERIFIER_MODEL``, another family
    than the extractor ``DM_LOCAL_MODEL``); refuses (exit 2) when both name the same model; no
    cloud call. ``judge='cloud'`` (RD-02 interim): the cloud model, same family as the extractor,
    so not independent; needs ``max_usd`` and live cloud rates. Before any call it prints the
    estimate (:mod:`core.cost_estimate`, measured on earlier calls else worst case) and refuses
    (exit 2) when it exceeds ``max_usd`` or ``DM_LLM_BUDGET_USD``; the CS-01 cumulative cap is
    checked when the client is built, and ``min(max_usd, DM_LLM_BUDGET_USD)`` is the hard
    per-run cap. Cloud answers are stored with ``decided_by='cloud_interim'``.
    ``judge='model'``/``'model2'`` (RD-00, Op r500): the named judge ``DM_JUDGE_MODEL`` /
    ``DM_JUDGE2_MODEL`` at its provider endpoint (:mod:`core.model_routing`); refuses (exit 2)
    when a judge shares a family with the extractor (``DM_EXTRACTOR_MODEL``, else
    ``DM_CLOUD_LLM_MODEL``) or, both set, the two judges share a family; needs live
    ``DM_MODEL_RATES``; same estimate and caps as cloud; one tiny preflight call per configured
    judge endpoint before the run refuses (exit 2) on failure. Answers carry
    ``decided_by=<judge model>``. Per cell (r510): a quote whose cell's stored
    ``extractor_model`` shares the judge's family (:func:`core.support_check.model_family`) is not
    sent to the judge nor estimated; it is counted ``skipped same_family N`` (printed and
    ``skipped_same_family`` in ``out``). Cells with no recorded extractor are judged and counted
    ``extractor_unknown``. When no quote is left to send, no preflight or judge call is made and
    the run closes FINISHED with zero answers.
    ``cells`` (r512, ``--cell ID`` repeatable): only quotes of these assessment ids are estimated
    and judged (e.g. a second judge on cells withheld ``needs_second_judge``/``unchecked``); an id
    that is not a current cell with a grounded quote refuses (exit 2) before any call or run row.
    One run row of stage ``support_check``; answers go to ``support_check`` (append-only); a
    quote already answered by this judge and prompt version is skipped. A criterion with
    ``conditions`` has each condition answered separately, with the words of the quote that meet it;
    code turns down a "yes" without such words and combines the answers (QUOTE-780: such a run's
    count line and record give ``yes_without_words N``). Prints the answer counts, the cell verdict
    counts and one ``refuted assessment A criterion C`` line per refuted cell for review; no
    assessment changes. With ``out`` writes the counts and the refuted list as JSON atomically
    after the run closes.
    CAP-700: when the spend cap stops the run with quotes undone, the answers so far are kept and
    everything is printed and written as usual (the count line ends with ``not_done D``, the record
    has ``cap_stop``), the run closes ``failed``, one stderr line gives the cap, the spend and the
    cells, and the exit is 1. The same command judges the rest.
    ``reasoning`` (JUDGECUT-781, ``--reasoning``): sent with every quote to the named judge; by
    default nothing is sent. Refused (exit 2) before any call for another judge and for a value the
    judge's provider does not document (:func:`adapters.llm.reasoning_fields`). It is printed, in
    ``out`` and on each ``llm_call`` row of the run, which ``support_check.run_id`` names, so the
    answers of both settings can be told apart. It is no part of the resume rule or of any verdict:
    a quote answered with either setting is skipped, and both count alike.
    JUDGERETRY-783: a call of a named judge that was cut at the output limit, or whose reply cannot
    be used, is repeated once, at once, with ``low`` (:class:`core.support_check.Repeat`), when the
    judge's provider documents it and the run does not use it already. The repeats are a run of
    their own (``repeat.run_id`` in ``out``), so each answer's setting stays readable as above; they
    count against the same cap, and costs, counts and verdicts cover both runs. The count line gives
    ``repeated N repeat_answered M``; one line per cell names a verdict of this judge that the first
    calls alone would not have given (``confirmed`` is the one that :func:`run_export` can publish).
    ``proof`` (COREQ-783 c, ``--proof``, a trial): with ``passage`` the words that meet a condition
    may also stand in the chunk or the stored context (:data:`core.support_check.PROOFS`). The skip
    rule and the verdicts printed and written here are then those of that setting; every other
    reader stays on ``quote``. ``out`` names the setting; with ``passage`` the estimate and count
    lines do too, and ``met_outside_quote N`` counts the conditions met by words outside the quote.
    Quotes of criteria without ``conditions`` are then neither estimated, sent nor stored
    (``without_conditions N``; the verdict lines still show today's answers for them), and a
    ``--cell`` of such a criterion refuses (exit 2) before any call or run row.
    Removed after the comparison run of COREQ-783 (c), with the wording that loses.
    """
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    if judge not in ("local", "cloud", "model", "model2"):
        typer.echo("error: --judge must be local, cloud, model or model2", err=True)
        raise typer.Exit(2)
    versions = support_check_mod.judge_versions(pack.rubric, proof)
    named_mode = judge in ("model", "model2")
    if reasoning is not None and not named_mode:
        typer.echo("error: --reasoning requires --judge model or model2", err=True)
        raise typer.Exit(2)
    cloud = judge == "cloud"
    cap = 0.0
    named: model_routing.NamedModel | None = None
    judges: list[model_routing.NamedModel] = []
    if named_mode:
        if max_usd is None or max_usd <= 0:
            typer.echo(f"error: --judge {judge} needs --max-usd > 0", err=True)
            raise typer.Exit(2)
        if settings.llm_budget_usd <= 0:
            typer.echo(f"error: --judge {judge} needs DM_LLM_BUDGET_USD > 0", err=True)
            raise typer.Exit(2)
        role = model_routing.JUDGE if judge == "model" else model_routing.JUDGE2
        try:
            judges = model_routing.check_independence(settings, role)
            model_routing.require_explicit_provider(settings, judges)  # all are preflighted
        except model_routing.ModelRoutingError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        named = judges[0]
        for j in judges:
            if j.rate_in <= 0 or j.rate_out <= 0:
                typer.echo(
                    f"error: {j.setting} ({j.model}) needs DM_MODEL_RATES {j.model}=IN/OUT > 0"
                    " (cap must be live)",
                    err=True,
                )
                raise typer.Exit(2)
        _check_reasoning(named, reasoning)
        cap = min(max_usd, settings.llm_budget_usd)
    elif cloud:
        if max_usd is None or max_usd <= 0:
            typer.echo("error: --judge cloud needs --max-usd > 0", err=True)
            raise typer.Exit(2)
        if settings.llm_budget_usd <= 0:
            typer.echo("error: --judge cloud needs DM_LLM_BUDGET_USD > 0", err=True)
            raise typer.Exit(2)
        if settings.cloud_cost_per_mtok_in <= 0 or settings.cloud_cost_per_mtok_out <= 0:
            typer.echo(
                "error: --judge cloud needs DM_CLOUD_COST_PER_MTOK_IN/OUT > 0 (cap must be live)",
                err=True,
            )
            raise typer.Exit(2)
        cap = min(max_usd, settings.llm_budget_usd)
    elif settings.verifier_model == settings.local_model:
        typer.echo(
            "error: support-check needs DM_VERIFIER_MODEL to differ from DM_LOCAL_MODEL", err=True
        )
        raise typer.Exit(2)
    engine = _open_engine(settings)
    run_id: int | None = None
    estimate: float | None = None
    cost: float | None = None
    judge_max_tokens: int | None = max_tokens
    spend = RunSpend()
    exclude_family = named.family if named is not None else None
    # Same resolver as named.family (DM_MODEL_FAMILIES first) for the per-cell extractor side.
    family_fn = (lambda m: model_routing.family_of(settings, m)) if named is not None else None
    pre_counts = support_check_mod.Counts()
    reasoning_note = f"; reasoning {reasoning or 'model default'}" if named is not None else ""
    repeating = named is not None and _documents_repeat(named, reasoning)
    repeat_runs: list[int] = []  # at most one run; opened by the first repeat
    changed: list[tuple[int, str, str, str]] = []
    repeat_cost = 0.0
    judge_label = (
        support_check_mod.JUDGE_LABEL
        if cloud
        else f"named judge {named.model} (family {named.family})"
        if named is not None
        else "local verifier"
    )
    try:
        if cells:
            known = {
                i.assessment_id: i.criterion_id
                for i in support_check_mod.iter_items(engine, rubric_version=rubric_version)
            }
            unknown = sorted(set(cells) - known.keys())
            if unknown:
                typer.echo(
                    "error: --cell not a current cell with a grounded quote: "
                    + " ".join(str(u) for u in unknown),
                    err=True,
                )
                raise typer.Exit(2)
            plain = {c.id for t in pack.rubric.topics for c in t.criteria if not c.conditions}
            left_out = sorted(i for i in set(cells) if known[i] in plain)
            if proof == support_check_mod.PASSAGE_PROOF and left_out:
                typer.echo(
                    f"error: --proof {proof} asks about conditions only; --cell whose criterion has"
                    " no conditions: " + " ".join(str(i) for i in left_out),
                    err=True,
                )
                raise typer.Exit(2)
        if cloud or named is not None:
            paid_max_tokens = (
                max_tokens
                if max_tokens is not None
                else max(settings.cloud_max_tokens, SUPPORT_CHECK_DEFAULT_MAX_TOKENS)
            )
            judge_max_tokens = paid_max_tokens
            model = named.model if named is not None else settings.cloud_llm_model
            rate_in = named.rate_in if named is not None else settings.cloud_cost_per_mtok_in
            rate_out = named.rate_out if named is not None else settings.cloud_cost_per_mtok_out
            profile = cost_estimate.load_profile(
                engine, model, support_check_mod.PURPOSE, reasoning=reasoning
            )
            calls = 0
            estimate = 0.0
            for prompt in support_check_mod.pending_prompts(
                engine, pack.rubric, model, rubric_version=rubric_version, limit=limit,
                exclude_family=exclude_family, counts=pre_counts, family=family_fn,
                cells=cells or None, proof=proof,
            ):  # fmt: skip
                calls += 1
                estimate += cost_estimate.estimate_cost(
                    len(prompt.encode("utf-8")),
                    profile,
                    rate_in=rate_in,
                    rate_out=rate_out,
                    max_tokens=paid_max_tokens,
                )
            typer.echo(
                f"estimate: {calls} calls up to {estimate:.4f} USD on model {model}"
                f" ({profile.basis}); cap {cap:.4f} USD; judge: {judge_label}"
                + (
                    f"; skipped same_family {pre_counts.same_family}"
                    if exclude_family is not None
                    else ""
                )
                + "".join(f"; {j.setting} {j.model} on provider {j.provider}" for j in judges)
                + reasoning_note
                + (
                    f"; proof {proof}, without_conditions {pre_counts.without_conditions} not asked"
                    if proof == support_check_mod.PASSAGE_PROOF
                    else ""
                )
                + (
                    f"; a call without a usable answer is repeated once with reasoning"
                    f" {REPEAT_REASONING}: not in the estimate, as their number is known only"
                    " afterwards, but under the cap"
                    if repeating
                    else ""
                )
            )
            if estimate > max_usd:  # type: ignore[operator]
                typer.echo(
                    f"error: estimate {estimate:.4f} USD exceeds --max-usd {max_usd:.4f}", err=True
                )
                raise typer.Exit(2)
            if estimate > settings.llm_budget_usd:
                _refuse_run_budget(
                    estimate, settings.llm_budget_usd, model, basis=profile.basis,
                    measured=profile.measured,
                )  # fmt: skip
        no_call = named is not None and calls == 0
        if named is not None and not no_call:
            _preflight_named(settings, engine, judges, budget_usd=cap, spend=spend)
        repeat: support_check_mod.Repeat | None = None

        def open_repeat_run() -> int:
            repeat_runs.append(_open_run(engine, support_check_mod.STAGE))
            return repeat_runs[-1]

        try:
            if no_call:
                assert named is not None
                llm: LLM = cast(LLM, _NoCallLLM(named.model))
            elif named is not None:
                llm = _make_support_check_named_llm(
                    settings, engine, named, budget_usd=cap, spend=spend,
                    max_tokens=judge_max_tokens, reasoning=reasoning,
                )  # fmt: skip
                if repeating:  # the same ``spend``: one cap for both
                    again = _make_support_check_named_llm(
                        settings, engine, named, budget_usd=cap, spend=spend,
                        max_tokens=judge_max_tokens, reasoning=REPEAT_REASONING,
                    )  # fmt: skip
                    repeat = support_check_mod.Repeat(
                        again, open_repeat_run, (LlmSchemaError, LlmNoText)
                    )
            elif cloud:
                llm = _make_support_check_cloud_llm(
                    settings, engine, budget_usd=cap, max_tokens=judge_max_tokens
                )
            else:
                llm = (
                    _make_support_check_llm(settings, engine, max_tokens=max_tokens)
                    if max_tokens is not None
                    else _make_support_check_llm(settings, engine)
                )
        except (ValueError, LlmError) as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(2) from None
        run_id = _open_run(engine, support_check_mod.STAGE)
        try:
            counts = support_check_mod.check(
                engine,
                llm,
                pack.rubric,
                run_id=run_id,
                rubric_version=rubric_version,
                limit=limit,
                catch=(LlmError,),
                stop=(LlmBudgetExceeded,),
                exclude_family=exclude_family,
                family=family_fn,
                cells=cells or None,
                decided_by=(
                    support_check_mod.CLOUD_INTERIM
                    if cloud
                    else llm.model
                    if named is not None
                    else support_check_mod.DECIDED_BY_JUDGE
                ),
                repeat=repeat,
                proof=proof,
            )
        except SQLAlchemyError:
            raise
        except BaseException as exc:
            for open_id in (run_id, *repeat_runs):
                _close_run_aborting(engine, open_id, exc)
            raise
        for open_id in (run_id, *repeat_runs):
            _close_run(engine, open_id, FAILED if counts.not_done else FINISHED)
        run_cap = cap if (cloud or named is not None) else settings.llm_budget_usd
        spent = _run_spend(llm, engine, run_id) if counts.not_done else 0.0
        summary = support_check_mod.summarise(
            engine, llm.model, rubric_version=rubric_version, versions=versions
        )
        prompt_versions = support_check_mod.run_prompt_versions(engine, run_id)
        if cloud or named is not None:
            cost = cost_estimate.run_cost(engine, run_id)
        for repeat_id in repeat_runs:
            repeat_cost += cost_estimate.run_cost(engine, repeat_id)
            cost = (cost or 0.0) + repeat_cost
            used = support_check_mod.run_prompt_versions(engine, repeat_id)
            prompt_versions = sorted({*prompt_versions, *used})
            changed = support_check_mod.repeat_changes(
                engine, llm.model, repeat_id, versions=versions
            )
    except SQLAlchemyError as exc:
        for repeat_id in repeat_runs:
            with contextlib.suppress(SQLAlchemyError):  # reported once, for the first run
                _close_run(engine, repeat_id, FAILED)
        _exit_database_unavailable(engine, run_id, exc)
    finally:
        engine.dispose()
    typer.echo(counts.line())
    typer.echo(summary.line())
    if cloud or named is not None:
        of_it = f" ({repeat_cost:.4f} USD of it for repeats)" if repeat_runs else ""
        typer.echo(f"judge: {judge_label}; run cost {cost or 0.0:.4f} USD{of_it}{reasoning_note}")
    if repeat_runs:
        typer.echo(f"verdicts changed by repeats: {len(changed)}")
    for aid, crit, before, after in changed:
        typer.echo(f"changed by repeat: assessment {aid} criterion {crit} {before} -> {after}")
    for aid, crit in summary.refuted:
        typer.echo(f"refuted assessment {aid} criterion {crit}")
    if out is not None:
        record = {
            "support_check_run_id": run_id,
            "judge": judge,
            "judge_label": judge_label,
            "judge_model": llm.model,
            "judge_family": named.family if named is not None else None,
            "decided_by": (
                support_check_mod.CLOUD_INTERIM
                if cloud
                else llm.model
                if named is not None
                else support_check_mod.DECIDED_BY_JUDGE
            ),
            "cap_usd": cap if (cloud or named is not None) else None,
            "max_tokens": judge_max_tokens,
            "reasoning": reasoning,  # null = not sent, the model's default
            "proof": proof,
            "prompt_version": support_check_mod.PROMPT_VERSION,
            "prompt_versions": prompt_versions,
            "estimate_usd": estimate,
            "cost_usd": cost,
            "quotes": counts.quotes,
            "skipped": counts.skipped,
            "skipped_same_family": counts.same_family if exclude_family is not None else None,
            "extractor_unknown": counts.extractor_unknown if exclude_family is not None else None,
            "errors": counts.errors,
            "answers": counts.answers,
            "cells": summary.cells,
            "verdicts": summary.verdicts,
            "refuted": [{"assessment_id": a, "criterion_id": c} for a, c in summary.refuted],
            "repeat": {  # JUDGERETRY-783; its answers and cost are in the figures above
                "reasoning": REPEAT_REASONING,
                "run_id": repeat_runs[0] if repeat_runs else None,
                "repeated": counts.repeated or 0,
                "answered": counts.repeat_answered,
                "cost_usd": repeat_cost,
                "verdicts_changed": [
                    {"assessment_id": a, "criterion_id": c, "first_pass": b, "with_repeats": w}
                    for a, c, b, w in changed
                ],
            }
            if repeating
            else None,
        }
        if counts.yes_without_words is not None:
            record["yes_without_words"] = counts.yes_without_words
        if counts.met_outside_quote is not None:
            record["met_outside_quote"] = counts.met_outside_quote
            record["without_conditions"] = counts.without_conditions
        if counts.not_done:
            record["cap_stop"] = {
                "cap_usd": run_cap,
                "spend_usd": round(spent, 4),
                "quotes_not_done": len(counts.not_done),
                "assessments_not_done": list(dict.fromkeys(counts.not_done)),
            }
        _write_atomic(out, json.dumps(record, indent=2) + "\n")
    if counts.not_done:
        _echo_cap_stop(
            run_cap,
            spent,
            _not_done("quotes", len(counts.not_done), counts.not_done, "assessments"),
            "the same command skips the answered quotes and judges the rest",
        )
        raise typer.Exit(1)


@app.command(
    name="support-check",
    help=(
        "RD-00 stage 2: for every grounded quote of the current evidenced cells, the local"
        " verifier model answers yes/no/unsure to 'does the quote support the stored value?'"
        " and 'is the quote about the entity itself?'. Appends answers; lists refuted cells"
        " for review; changes no assessment. Local verifier by default; --judge cloud is the"
        " RD-02 interim judge (same family as the extractor), estimated first and capped by"
        " --max-usd."
    ),
)
def support_check(
    scope: ScopeOpt,
    limit: Annotated[
        int | None,
        typer.Option("--limit", min=0, help="Cap on model calls this run, repeats not counted."),
    ] = None,
    rubric_version: Annotated[
        str | None, typer.Option("--rubric-version", help="Only this rubric version.")
    ] = None,
    out: Annotated[
        Path | None,
        typer.Option("--out", help="Also write counts and refuted cells as JSON."),
    ] = None,
    judge: Annotated[
        str,
        typer.Option(
            "--judge",
            help=(
                "local (verifier, default), cloud (RD-02 interim, same family as extractor),"
                " model (DM_JUDGE_MODEL) or model2 (DM_JUDGE2_MODEL): named judges of another"
                " family, preflighted, estimated and capped by --max-usd; quotes of cells whose"
                " stored extractor shares the judge's family are skipped (same_family)."
            ),
        ),
    ] = "local",
    max_usd: Annotated[
        float | None,
        typer.Option("--max-usd", help="Cloud judge: refuse when the estimate exceeds this."),
    ] = None,
    cell: Annotated[
        list[int] | None,
        typer.Option(
            "--cell",
            help=(
                "Only judge quotes of this assessment id (repeatable); estimate and run filter"
                " alike; an unknown id refuses (exit 2)."
            ),
        ),
    ] = None,
    max_tokens: Annotated[
        int | None,
        typer.Option(
            "--max-tokens",
            min=1,
            help=(
                "Output token cap per judge call (default: max(DM_CLOUD_MAX_TOKENS, 4096) for"
                " cloud/named judges; verifier/local default for local)."
            ),
        ),
    ] = None,
    reasoning: Annotated[
        Literal["on", "off", "low"] | None,
        typer.Option(
            "--reasoning",
            help="Control the named judge's reasoning (on, off, low); requires --judge model or"
            " model2. Default: not sent, so the model's own default applies. Refused when the"
            " judge's provider does not document the value. Quotes this judge has already"
            " answered are not asked again. Where the provider documents low, a call without a"
            " usable answer is repeated once with it.",
        ),
    ] = None,
    proof: Annotated[
        Literal["quote", "passage"],
        typer.Option(
            "--proof",
            help="For criteria with conditions: where the words that meet a condition may stand."
            " quote (default): in the quote. passage (a trial): in the quote, its chunk or the"
            " context before it; criteria without conditions are not asked, and a --cell of one"
            " refuses (exit 2); its answers count in this command only, so export and"
            " support-review do not change. Removed after the comparison run of COREQ-783 (c),"
            " when one of the two wordings goes.",
        ),
    ] = "quote",
) -> None:
    """``[--limit N] [--rubric-version V] [--out PATH] [--judge local|cloud|model|model2
    --max-usd X] [--cell ID ...] [--max-tokens N] [--reasoning on|off|low]
    [--proof quote|passage]``; ``--cell`` restricts judging to the named cells."""
    run_support_check(
        scope, limit, rubric_version, out, judge, max_usd, cell, max_tokens, reasoning, proof
    )


def run_support_review(
    scope: Path,
    out: Path,
    verdict: str = support_check_mod.REFUTED,
    rubric_version: str | None = None,
) -> None:
    """RD-00 stage 2 review sheet: read-only; writes a local Markdown sheet of the current cells
    whose support verdict is ``verdict`` (:func:`core.support_check.iter_review`) with an
    independence header (judge vs extractor family). Opens no write transaction; runs no model."""
    settings = _load(scope)
    versions = support_check_mod.judge_versions(_load_pack_or_exit(scope).rubric)
    allowed = (support_check_mod.REFUTED, support_check_mod.UNSURE, support_check_mod.CONFIRMED)
    if verdict not in allowed:
        typer.echo("error: --verdict must be one of " + ", ".join(allowed), err=True)
        raise typer.Exit(2)
    engine = _open_engine(settings)
    try:
        cells = list(
            support_check_mod.iter_review(
                engine, verdict, rubric_version=rubric_version, versions=versions
            )
        )
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    finally:
        engine.dispose()
    _write_atomic(out, support_check_mod.review_markdown(cells, verdict))
    judges = sorted({j for c in cells for j in c.judge_models})
    flag = (
        support_check_mod.independence(judges, [c.extractor_model for c in cells])
        if cells
        else support_check_mod.UNKNOWN
    )
    typer.echo(f"cells {len(cells)} verdict {verdict} independence {flag}")


@app.command(
    name="support-review",
    help=(
        "RD-00 stage 2: read-only Markdown review sheet of the cells with one support verdict"
        " (default refuted): quotes in chunk context, both judge answers, an empty reviewer"
        " ruling line, and a verifier-independence header. Runs no model, changes nothing."
    ),
)
def support_review(
    scope: ScopeOpt,
    out: Annotated[Path, typer.Option("--out", help="Markdown file to write (local, private).")],
    verdict: Annotated[
        str, typer.Option("--verdict", help="refuted (default), unsure or confirmed.")
    ] = support_check_mod.REFUTED,
    rubric_version: Annotated[
        str | None, typer.Option("--rubric-version", help="Only this rubric version.")
    ] = None,
) -> None:
    """``--out FILE [--verdict refuted|unsure|confirmed] [--rubric-version V]``."""
    run_support_review(scope, out, verdict, rubric_version)


flag_app = typer.Typer(
    help=(
        "RD-00 / D-017: per-cell flag queue for in-production correction. Flags and resolutions"
        " are append-only; no command changes a stored cell value."
    ),
    no_args_is_help=True,
)
app.add_typer(flag_app, name="flag")


def _flag_engine(scope: Path) -> tuple[Engine, str]:
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    return _open_engine(settings), pack.scope.id


@flag_app.command(name="add", help="Append one flag on one cell (entity x criterion).")
def flag_add(
    scope: ScopeOpt,
    entity: Annotated[str, typer.Option("--entity", help="Entity id or exact name.")],
    criterion: Annotated[str, typer.Option("--criterion", help="Rubric criterion id.")],
    reason: Annotated[str, typer.Option("--reason", help="Why the cell may be wrong.")],
    source: Annotated[
        str, typer.Option("--source", help="Who or what raised the flag.")
    ] = cell_flag_mod.DEFAULT_SOURCE,
) -> None:
    """``--entity E --criterion C --reason TEXT [--source S]``; prints the flag id."""
    pack = _load_pack_or_exit(scope)
    criteria = {c.id for t in pack.rubric.topics for c in t.criteria}
    engine, scope_id = _flag_engine(scope)
    try:
        flag_id = cell_flag_mod.add_flag(
            engine, scope_id, entity, criterion, criteria, reason, source
        )
    except cell_flag_mod.FlagError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    finally:
        engine.dispose()
    typer.echo(f"flag {flag_id} entity {entity} criterion {criterion}")


@flag_app.command(name="list", help="Print the triage queue (cell, status, reason, age, count).")
def flag_list(
    scope: ScopeOpt,
    open_only: Annotated[bool, typer.Option("--open", help="Only unresolved flags.")] = False,
    out: Annotated[Path | None, typer.Option("--out", help="Also write the queue as JSON.")] = None,
) -> None:
    """``[--open] [--out FILE]``; read-only."""
    engine, scope_id = _flag_engine(scope)
    try:
        items = cell_flag_mod.queue(engine, scope_id, open_only=open_only)
    finally:
        engine.dispose()
    for item in items:
        typer.echo(item.line())
    typer.echo(f"flags {len(items)}")
    if out is not None:
        record = {"flags": [i.as_dict() for i in items]}
        _write_atomic(out, json.dumps(record, indent=2) + "\n")


@flag_app.command(name="resolve", help="Close one flag with a recorded resolution note.")
def flag_resolve(
    scope: ScopeOpt,
    flag_id: Annotated[int, typer.Argument(help="Flag id.")],
    note: Annotated[str, typer.Option("--note", help="The resolution.")],
    source: Annotated[
        str, typer.Option("--source", help="Who or what resolved it.")
    ] = cell_flag_mod.DEFAULT_SOURCE,
) -> None:
    """``ID --note TEXT [--source S]``; refuses an unknown or already resolved flag."""
    engine, scope_id = _flag_engine(scope)
    try:
        cell_flag_mod.resolve_flag(engine, flag_id, note, source, scope_id=scope_id)
    except cell_flag_mod.FlagError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    finally:
        engine.dispose()
    typer.echo(f"flag {flag_id} resolved")


@app.command(name="entity-merge", help="Fold one entity into another (dry run by default).")
def entity_merge(
    scope: ScopeOpt,
    source: Annotated[int, typer.Option("--source", help="Entity id to fold away.")],
    into: Annotated[int, typer.Option("--into", help="Entity id that is kept.")],
    apply: Annotated[bool, typer.Option("--apply", help="Write the merge.")] = False,
    out: Annotated[Path | None, typer.Option("--out", help="Also write the plan as JSON.")] = None,
) -> None:
    """RD-00 ``--source S --into T [--apply] [--out FILE]`` (:mod:`core.entity_merge`).

    Prints the rows moved per table, rows kept on the source and one line per conflicting cell.
    A refused merge (same, unknown, merged or out-of-scope entity) exits 2 and writes nothing.
    """
    two_judge = support_check_mod.two_judge_ids(_load_pack_or_exit(scope).rubric)
    engine, scope_id = _flag_engine(scope)
    try:
        plan = entity_merge_mod.merge_entities(
            engine, scope_id, source, into, apply=apply, two_judge=two_judge
        )
    except entity_merge_mod.MergeError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    finally:
        engine.dispose()
    moved = " ".join(f"{k} {v}" for k, v in plan.moved.items())
    kept = " ".join(f"{k} {v}" for k, v in plan.kept_on_source.items())
    typer.echo(f"{'applied' if plan.applied else 'dry run'}: entity {source} into {into}")
    typer.echo(f"moved: {moved}")
    typer.echo(f"kept on source: {kept}")
    for conflict in plan.conflicts:
        typer.echo(conflict.line())
    typer.echo(f"conflicts {len(plan.conflicts)}")
    if out is not None:
        _write_atomic(out, json.dumps(plan.as_dict(), indent=2) + "\n")


@app.command(
    name="entity-duplicates", help="List pairs of entities with the same page text (read-only)."
)
def entity_duplicates(
    scope: ScopeOpt,
    status: Annotated[
        str | None, typer.Option("--status", help="Only pairs where a side has this status.")
    ] = None,
    min_shared: Annotated[
        int, typer.Option("--min-shared", help="Fewest distinct texts both must have.")
    ] = entity_duplicates_mod.DEFAULT_MIN_SHARED,
    min_share: Annotated[
        float, typer.Option("--min-share", help="Least share of the smaller entity's texts, 0-1.")
    ] = entity_duplicates_mod.DEFAULT_MIN_SHARE,
    out: Annotated[Path | None, typer.Option("--out", help="Also write the pairs as JSON.")] = None,
) -> None:
    """DEDUPE-778 report (:mod:`core.entity_duplicates`); merges nothing.

    Two lines per pair, strongest first: ids, statuses, shared and distinct text counts and share,
    then the dry-run ``entity-merge`` command that folds the side with less text. The last line is
    ``pairs N``. The database is opened as it is: no table or column is created, so a missing or
    older store exits 2, like a bad argument.
    """
    try:
        entity_duplicates_mod.check_options(min_shared, min_share, status)
    except ValueError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    settings = _load(scope)
    scope_id = _load_pack_or_exit(scope).scope.id
    try:
        url = make_url(settings.database_url)
        path = url.database if url.get_backend_name() == "sqlite" else None
        # SQLite would create a missing file; a ``file:`` URI says itself whether it may.
        if path and not path.startswith("file:") and not Path(path).exists():
            typer.echo("error: the database file does not exist", err=True)
            raise typer.Exit(2)
        engine = create_db_engine(settings.database_url)
        try:
            pairs = entity_duplicates_mod.find_duplicates(
                engine, scope_id, min_shared=min_shared, min_share=min_share, status=status
            )
        finally:
            engine.dispose()
    except SQLAlchemyError as exc:  # URL never echoed
        typer.echo(f"error: database unavailable ({type(exc).__name__})", err=True)
        raise typer.Exit(2) from None
    records: list[dict[str, Any]] = []
    for p in pairs:
        hint = (
            f"uv run landscape entity-merge --scope {shlex.quote(str(scope))}"
            f" --source {p.source} --into {p.into}"
        )
        typer.echo(
            f"entities {p.first} {p.second} status {p.first_status} {p.second_status}"
            f" shared {p.shared} distinct {p.first_texts} {p.second_texts} share {p.share:.3f}"
        )
        typer.echo(f"  dry run: {hint}")
        records.append(
            {
                "entities": [p.first, p.second],
                "statuses": [p.first_status, p.second_status],
                "shared": p.shared,
                "distinct": [p.first_texts, p.second_texts],
                "share": p.share,
                "merge_dry_run": hint,
            }
        )
    typer.echo(f"pairs {len(pairs)}")
    if out is not None:
        _write_atomic(out, json.dumps({"pairs": records}, indent=2) + "\n")


# --- certificate-lookup (CERT-715) ------------------------------------------------------------

CERTIFICATE_ADAPTER: Final = "certificate_search"


def _certificate_transports(
    spec: SearchSpec,
) -> tuple[
    PostTransport,
    Callable[[str], tuple[int, bytes]],
    Callable[[str], tuple[int, bytes, str | None]],
]:
    """POST, GET and robots.txt transports for one certificate source (tests replace this)."""
    agent, timeout = CERTIFICATE_USER_AGENT, CERTIFICATE_TIMEOUT_S
    return (
        make_post_transport(max_bytes=spec.max_bytes, timeout_s=timeout),
        functools.partial(
            get_capped, user_agent=agent, timeout_s=timeout, limit=spec.max_bytes + 1,
            accept_redirect=lambda _url: False,
        ),
        functools.partial(get_robots, user_agent=agent, timeout_s=timeout),
    )  # fmt: skip


def _certificate_sources(pack: ScopePack, wanted: list[str]) -> dict[str, SearchSpec]:
    """The pack's certificate sources (only ``wanted`` when given); a bad one raises."""
    declared = {s.id: s for s in pack.sources.sources if s.adapter == CERTIFICATE_ADAPTER}
    unknown = sorted(set(wanted) - set(declared))
    if unknown:
        raise ScopePackError(
            "sources.yaml", f"no {CERTIFICATE_ADAPTER} source {', '.join(unknown)}"
        )
    specs: dict[str, SearchSpec] = {}
    for source_id, source in declared.items():
        if wanted and source_id not in wanted:
            continue
        if not (source.access or "").strip() or not (source.licence or "").strip():
            raise ScopePackError(
                "sources.yaml", f"source {source_id!r}: access and licence required"
            )
        try:
            specs[source_id] = SearchSpec.model_validate(source.params)
        except ValidationError as exc:
            problem = "; ".join(
                f"{'.'.join(map(str, e['loc'])) or 'params'}: {e['msg']}" for e in exc.errors()
            )
            raise ScopePackError("sources.yaml", f"source {source_id!r}: {problem}") from None
    return specs


def _certificate_names(
    engine: Engine, scope_id: str, names_file: Path | None
) -> dict[int, list[str]]:
    """Entity id -> the names to ask: legal names, the stored name, then ``names_file`` rows.

    A legal name counts only with a checkable identifier, a stored name only when it is not a
    page title. Names that fold alike are kept once.
    """
    refs = list(iter_entities(engine, scope_id))
    idents = identifiers_many(engine, [r.id for r in refs])
    names: dict[int, list[str]] = {}
    for ref in refs:
        legal = [i.legal_name for i in idents.get(ref.id, ()) if checkable(i.confidence)]
        names[ref.id] = [n for n in legal if n]
        if not is_title_form(ref.name):
            names[ref.id].append(ref.name)
    if names_file is not None:
        with names_file.open(newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                names[int(row["entity_id"])].append(row["name"].strip())
    for entity_id, found in names.items():
        by_fold = {normalise_supplier(n): n for n in reversed(found) if normalise_supplier(n)}
        names[entity_id] = list(reversed(by_fold.values()))
    return names


def run_certificate_lookup(
    scope: Path,
    live: bool,
    out: Path | None,
    entity_ids: list[int],
    source_ids: list[str],
    names_file: Path | None,
) -> None:
    """Ask the pack's certificate databases for its entities, one receipt per lookup (CERT-715).

    Every ``certificate_search`` source is asked for every name of every selected entity. A dry
    run (the default) sends nothing and prints the number of lookups. ``--live`` writes
    ``receipts.jsonl`` and ``answers/<sha256>.json`` under ``out``, which must be git-ignored and
    hold no earlier receipts. Nothing is written to the database.

    A listed holder is a ``match`` only when its folded name equals a name of that entity and of
    no other entity of the scope; names that contain one another, or that differ only in legal
    form, are ``ambiguous``. An empty answer is ``not found in this source``, never "has none",
    and an answer that was cut without a match is ``inconclusive``. A failing source gets one
    ``failed`` receipt and no further request; the other sources still run and the command exits
    1. Bounds: one open source at a time, requests per source as in
    :mod:`adapters.certificate_search`.
    """
    settings = _load(scope)
    pack = _load_pack_or_exit(scope)
    try:
        specs = _certificate_sources(pack, source_ids)
    except ScopePackError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None
    if not specs:
        typer.echo(f"no source uses adapter {CERTIFICATE_ADAPTER}")
        return
    if live:
        if out is None:
            typer.echo("error: --live needs --out", err=True)
            raise typer.Exit(2)
        _require_ignored_path(out, "--out")
        if (out / "receipts.jsonl").exists():
            typer.echo("error: --out already holds receipts", err=True)
            raise typer.Exit(2)
    engine = _open_engine(settings)
    try:
        names = _certificate_names(engine, pack.scope.id, names_file)
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    except (OSError, KeyError, ValueError, AttributeError) as exc:
        typer.echo(f"error: --names cannot be used ({type(exc).__name__})", err=True)
        raise typer.Exit(2) from None
    finally:
        engine.dispose()
    unknown = sorted(set(entity_ids) - set(names))
    if unknown:
        typer.echo(f"error: no entity {', '.join(map(str, unknown))}", err=True)
        raise typer.Exit(2)
    owners: dict[str, set[int]] = {}
    for entity_id, found in names.items():
        for name in found:
            owners.setdefault(normalise_supplier(name), set()).add(entity_id)
    lookups: list[tuple[int, str, str]] = []
    for entity_id in sorted(set(entity_ids) or names):
        queries_of = [(n, query_text(n, LEGAL_FORMS)) for n in names[entity_id]]
        usable = [(n, q) for n, q in queries_of if len(q) >= 3]
        if not usable:
            typer.echo(f"entity {entity_id} skipped no-name")
        lookups += [(entity_id, name, query) for name, query in usable]
    if not live or out is None:
        for source_id, spec in specs.items():
            queries = len({q for _, _, q in lookups}) if spec.kind == "search" else 1
            typer.echo(
                f"dry run: source {source_id} would_look_up {len(lookups)} queries {queries}"
                f" max_requests {spec.max_requests}"
            )
        return
    (out / "answers").mkdir(parents=True, exist_ok=True)
    failed = False
    with (out / "receipts.jsonl").open("x", encoding="utf-8") as receipts:
        for source_id, spec in specs.items():
            post, get, robots = _certificate_transports(spec)
            source = CertificateSearch(name=source_id, spec=spec, post=post, get=get, robots=robots)
            counts: Counter[str] = Counter()
            for entity_id, name, query in lookups:
                receipt: dict[str, Any] = {
                    "source": source_id, "entity_id": entity_id, "name": name, "query": query,
                    "url": spec.url,
                }  # fmt: skip
                try:
                    answer = source.lookup(query)
                except CertificateSearchError as exc:
                    failed = True
                    receipt |= {
                        "fetched_utc": datetime.now(UTC).isoformat(), "outcome": "failed",
                        "error": str(exc), "results": [],
                    }  # fmt: skip
                    counts["failed"] += 1
                    receipts.write(json.dumps(receipt, ensure_ascii=False) + "\n")
                    typer.echo(f"error: {exc}", err=True)
                    break
                results: list[dict[str, Any]] = []
                for certificate in answer.certificates:
                    relations = {
                        name_relation(certificate.holder, n, normalise_supplier, LEGAL_FORMS)
                        for n in names[entity_id]
                    }
                    if relations == {"other"}:
                        continue
                    sole = owners.get(normalise_supplier(certificate.holder)) == {entity_id}
                    relation = "match" if "match" in relations and sole else "ambiguous"
                    results.append({"relation": relation, **dataclasses.asdict(certificate)})
                kinds = {r["relation"] for r in results}
                if "match" in kinds:
                    outcome = "found"
                elif kinds:
                    outcome = "ambiguous"
                elif answer.complete:
                    outcome = "not found in this source"
                else:
                    outcome = "inconclusive: more hits than the source shows"
                counts[outcome.partition(":")[0]] += 1
                (out / "answers" / f"{answer.sha256}.json").write_bytes(answer.stored)
                receipt |= {
                    "fetched_utc": answer.fetched_utc.isoformat(), "status": answer.status,
                    "sha256": answer.sha256, "raw_sha256": answer.raw_sha256,
                    "complete": answer.complete, "outcome": outcome, "results": results,
                    "other_hits": len(answer.certificates) - len(results),
                }  # fmt: skip
                receipts.write(json.dumps(receipt, ensure_ascii=False) + "\n")
                receipts.flush()
            line = " ".join(f"{k.replace(' ', '_')} {v}" for k, v in sorted(counts.items()))
            typer.echo(f"source {source_id} requests {source.requests} {line}")
    if failed:
        raise typer.Exit(1)


@app.command(
    name="certificate-lookup",
    help="Look the scope's entities up in its public certificate databases, one receipt per"
    " lookup (dry run by default; a dry run sends nothing).",
)
def certificate_lookup(
    scope: ScopeOpt,
    live: Annotated[bool, typer.Option("--live", help="Send the requests.")] = False,
    out: Annotated[
        Path | None,
        typer.Option("--out", help="Git-ignored directory for receipts and answers (--live)."),
    ] = None,
    entity: Annotated[
        list[int] | None, typer.Option("--entity", help="Only this entity id (repeatable).")
    ] = None,
    source: Annotated[
        list[str] | None, typer.Option("--source", help="Only this source id (repeatable).")
    ] = None,
    names: Annotated[
        Path | None,
        typer.Option("--names", help="CSV entity_id,name with more legal or trade names."),
    ] = None,
) -> None:
    """Print lookups per source; with --live, ask and store the receipts."""
    run_certificate_lookup(scope, live, out, entity or [], source or [], names)


_TOPIC_MAP_PREVIEW_BANNER: Final = "Preview: read by an LLM; not through the answer check."


def _split_csv_flags(values: Sequence[str] | None) -> list[str]:
    keys: list[str] = []
    for item in values or ():
        for part in item.split(","):
            stripped = part.strip()
            if stripped:
                keys.append(stripped)
    return keys


def _normalize_topic_keys(keys: Sequence[str], valid_keys: Collection[str]) -> list[str]:
    out: list[str] = []
    for k in keys:
        if k in valid_keys:
            out.append(k)
        elif f"topic:{k}" in valid_keys:
            out.append(f"topic:{k}")
        else:
            out.append(k)
    return out


def _iter_rows_json(path: Path) -> Iterator[dict[str, Any]]:
    """Stream JSONL objects or iterate a JSON array of objects from ``path``."""
    with path.open(encoding="utf-8") as handle:
        first_char = ""
        while True:
            ch = handle.read(1)
            if not ch:
                break
            if not ch.isspace():
                first_char = ch
                break
    if first_char == "[":
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            raise ValueError(f"{path}: expected a JSON array of objects")
        for idx, entry in enumerate(raw, 1):
            if not isinstance(entry, dict):
                raise ValueError(f"{path}[{idx}]: not a JSON object")
            yield entry
        return
    yield from _iter_jsonl(path)


def _load_providers_json(path: Path) -> dict[int, capability_map_mod.Provider]:
    """Load provider metadata from a JSON list, ``{"providers": [...]}``, or id-keyed mapping."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    items: list[Mapping[str, object]] = []
    if isinstance(raw, Mapping):
        if isinstance(raw.get("providers"), list):
            items = [e for e in raw["providers"] if isinstance(e, Mapping)]
        else:
            for k, v in raw.items():
                if isinstance(v, Mapping):
                    items.append({"entity_id": int(str(k)), **v})
    elif isinstance(raw, list):
        items = [e for e in raw if isinstance(e, Mapping)]
    else:
        raise ValueError(f"{path}: expected a JSON list or object of providers")

    out: dict[int, capability_map_mod.Provider] = {}
    for entry in items:
        raw_eid = entry.get("entity_id")
        if isinstance(raw_eid, bool) or not isinstance(raw_eid, int):
            raise ValueError(f"{path}: provider missing integer entity_id: {raw_eid!r}")
        name = (
            str(
                entry.get("name") or entry.get("provider") or entry.get("entity_name") or ""
            ).strip()
            or f"Entity {raw_eid}"
        )
        page = str(entry.get("page") or "").strip()
        domain = str(entry.get("domain") or "").strip()
        out[raw_eid] = capability_map_mod.Provider(
            entity_id=raw_eid, name=name, page=page, domain=domain
        )
    return out


STORE_NAMES_BATCH = 500  # ids per query of ``topic-map --names-from-store``


def _unnamed(provider: capability_map_mod.Provider) -> bool:
    """Whether the rows or ``--providers-json`` gave no name, so that it has the placeholder."""
    return provider.name == f"Entity {provider.entity_id}"


def _fill_provider(
    provider: capability_map_mod.Provider, name: str, domain: str
) -> capability_map_mod.Provider:
    """``provider`` with ``name`` and ``domain`` where it has none of its own."""
    return dataclasses.replace(
        provider,
        name=(name.strip() or provider.name) if _unnamed(provider) else provider.name,
        domain=provider.domain or domain,
    )


def _with_store_names(
    settings: Settings, scope_id: str, providers: Collection[capability_map_mod.Provider]
) -> list[capability_map_mod.Provider]:
    """``providers`` with the name and domain of the store where they have none (GAPS-782).

    Read-only, :data:`STORE_NAMES_BATCH` ids per query, entities of ``scope_id`` only. Only those
    that lack one are looked up; an id that the store does not have keeps its placeholder, and one
    stderr line counts those.
    """
    engine = _open_engine_unchanged(settings)
    found: dict[int, tuple[str, str]] = {}
    ids = [p.entity_id for p in providers if _unnamed(p) or not p.domain]
    try:
        with Session(engine) as session:
            for start in range(0, len(ids), STORE_NAMES_BATCH):
                stmt = select(Entity.id, Entity.name, Entity.primary_domain).where(
                    Entity.id.in_(ids[start : start + STORE_NAMES_BATCH]),
                    Entity.scope_id == scope_id,
                )
                found.update((eid, (name, domain)) for eid, name, domain in session.execute(stmt))
    except SQLAlchemyError as exc:
        _exit_database_unavailable(engine, None, exc)
    finally:
        engine.dispose()
    if len(found) < len(ids):
        typer.echo(
            f"names-from-store: {len(ids) - len(found)} of {len(ids)} entities not in the store",
            err=True,
        )
    return [_fill_provider(p, *found.get(p.entity_id, ("", ""))) for p in providers]


_TOPIC_MAP_RESERVED_SLUGS: frozenset[str] = frozenset(
    {
        "index",
        capability_map_mod.MAP_PAGE_ID,
        review_site.MATRIX_ID,
        review_site.COMPARE_ID,
        review_site.METHOD_ID,
        "pages",
    }
)


def _provider_slug(provider: capability_map_mod.Provider) -> str:
    if provider.page:
        stem = Path(provider.page).stem.strip()
        if (
            stem
            and stem not in (".", "..")
            and "/" not in stem
            and "\\" not in stem
            and stem.casefold() not in _TOPIC_MAP_RESERVED_SLUGS
        ):
            return stem
    return f"entity-{provider.entity_id}"


def _assign_provider_slugs(
    providers: Sequence[capability_map_mod.Provider],
) -> list[tuple[capability_map_mod.Provider, str]]:
    used: set[str] = set(_TOPIC_MAP_RESERVED_SLUGS)
    assigned: list[tuple[capability_map_mod.Provider, str]] = []
    for provider in providers:
        slug = _provider_slug(provider)
        if slug.casefold() in used:
            fallback = f"entity-{provider.entity_id}"
            slug = fallback
            suffix = 2
            while slug.casefold() in used:
                slug = f"{fallback}-{suffix}"
                suffix += 1
        used.add(slug.casefold())
        assigned.append((provider, slug))
    return assigned


_BACK_TO_MOSAIC_RE = re.compile(r'<p><a href="[^"]*">back to mosaic</a></p>\n?')
# One tag at a time, never a pair: an unclosed element must not make the search rescan the page.
_LINK_TAG_RE = re.compile(
    r"(?P<script><script\b)|(?P<endscript></script\b)"
    r"|(?P<a><a(?=[\s/>])[^>]*(?:>|\Z))|(?P<enda></a\s*>)",
    re.I,
)
_ATTR_RE = re.compile(
    r"""(?P<name>[^\s"'>/=]+)(?:\s*=\s*(?:"(?P<dq>[^"]*)"|'(?P<sq>[^']*)'|(?P<bare>[^\s"'>]+)))?"""
)
_EXTERNAL_URL_RE = re.compile(r"[a-z][a-z0-9+.-]*:|//|#", re.I)
_SITE_PAGE_RE = re.compile(r"(?:/p/|(?:\.\.?/)*)([^/?#]+?)(?:\.html)?([?#].*)?")


def _relink_entity_page(page_html: str, page_ids: Collection[str], suffix: str) -> str:
    """MAPNAV-779: the local links of an imported entity page, made to fit the topic-map site.

    A link to a page in ``page_ids`` gets this site's form (``<id><suffix>``); any other local link
    keeps only its text, and the link back to the mosaic, which this site lacks, goes entirely.
    Scripts are left alone. The time is linear in the page, also with unclosed tags.
    """
    in_script = dropped = False  # dropped: the open anchor lost its tag, so its </a> goes too

    def _open_anchor(tag: str) -> str:
        attrs = _ATTR_RE.finditer(tag, 2)
        attr = next((a for a in attrs if a["name"].lower() == "href"), None)
        group = attr and next((g for g in ("dq", "sq", "bare") if attr[g] is not None), None)
        if not attr or not group or _EXTERNAL_URL_RE.match(attr[group]):
            return tag  # not a link to a page here
        page = _SITE_PAGE_RE.fullmatch(attr[group])
        if page is None or page[1] not in page_ids:
            return ""
        target = f"{page[1]}{suffix}{page[2] or ''}"
        return tag[: attr.start(group)] + target + tag[attr.end(group) :]

    def _fix(m: re.Match[str]) -> str:
        nonlocal in_script, dropped
        if m["script"] or m["endscript"]:
            in_script = bool(m["script"])
        elif not in_script and m["a"]:
            tag = _open_anchor(m[0])
            dropped = not tag
            return tag
        elif not in_script and dropped:
            dropped = False
            return ""
        return m[0]

    return _LINK_TAG_RE.sub(_fix, _BACK_TO_MOSAIC_RE.sub("", page_html))


@app.command(
    name="topic-map",
    help="Render a static rubric-topic review site from rubric rows or pre-read topic-fill JSONL.",
)
def topic_map_cmd(
    out: Annotated[
        Path, typer.Option("--out", help="Output directory for the static review site.")
    ],
    scope: Annotated[
        Path | None,
        typer.Option("--scope", help="Scope pack directory (loads rubric topics)."),
    ] = None,
    topics_json: Annotated[
        Path | None,
        typer.Option("--topics-json", help="JSON topic specification file (overrides --scope)."),
    ] = None,
    fill_jsonl: Annotated[
        Path | None,
        typer.Option(
            "--fill-jsonl", help="Pre-read topic-fill JSONL file (exclusive with --rows-json)."
        ),
    ] = None,
    rows_json: Annotated[
        Path | None,
        typer.Option(
            "--rows-json",
            help="Rubric assessment/export JSONL or JSON array (exclusive with --fill-jsonl).",
        ),
    ] = None,
    providers_json: Annotated[
        Path | None,
        typer.Option("--providers-json", help="Optional provider metadata JSON for --rows-json."),
    ] = None,
    names_from_store: Annotated[
        bool,
        typer.Option(
            "--names-from-store",
            help="With --rows-json and --scope: provider names and domains that the rows lack come "
            "from the store (DM_DATABASE_URL, read-only); what --providers-json gives wins.",
        ),
    ] = False,
    show_some_proven: Annotated[
        bool,
        typer.Option(
            "--show-some-proven",
            help="With --rows-json: also show withheld cells with at least one proven condition, "
            "as 'some conditions proven' with the open conditions; never counted as filled.",
        ),
    ] = False,
    row_filter_topic: Annotated[
        str,
        typer.Option(
            "--row-filter-topic",
            help="Topic id or topic:<id> key used as the overview/matrix row filter.",
        ),
    ] = "",
    banner: Annotated[
        str | None,
        typer.Option("--banner", help="Optional notice banner shown at the top of review pages."),
    ] = None,
    off_map_keys: Annotated[
        list[str] | None,
        typer.Option(
            "--off-map-keys",
            help="Column keys to move off the overview map onto entity pages (repeatable/CSV).",
        ),
    ] = None,
    drop_keys: Annotated[
        list[str] | None,
        typer.Option(
            "--drop-keys",
            help="Column keys to drop from both map and entity pages (repeatable/CSV).",
        ),
    ] = None,
    entity_pages: Annotated[
        Path | None,
        typer.Option(
            "--entity-pages",
            help="Optional directory of existing entity HTML pages to enrich.",
        ),
    ] = None,
    title: Annotated[
        str,
        typer.Option("--title", help="Site and map title."),
    ] = "Topic map",
    served_links: Annotated[
        bool,
        typer.Option(
            "--served-links/--static-links",
            help="Use served /p/<id> sibling links instead of static <id>.html links.",
        ),
    ] = False,
) -> None:
    """Build and write a static rubric-topic review site under ``--out``.

    PARTLY-781 ``--show-some-proven``: off because most of such cells do not meet their rule
    (docs/runs/QUOTE-781.md). It goes, or becomes the default, once the operator has chosen on the
    map version of PARTLY-781 (c).
    """
    if topics_json is None and scope is None:
        typer.echo("error: provide --topics-json or --scope", err=True)
        raise typer.Exit(2)
    if (fill_jsonl is None) == (rows_json is None):
        typer.echo("error: provide exactly one of --fill-jsonl or --rows-json", err=True)
        raise typer.Exit(2)
    if names_from_store and (rows_json is None or scope is None):
        typer.echo("error: --names-from-store needs --rows-json and --scope", err=True)
        raise typer.Exit(2)
    if show_some_proven and rows_json is None:
        typer.echo("error: --show-some-proven needs --rows-json", err=True)
        raise typer.Exit(2)

    try:
        if topics_json is not None:
            raw_topics = json.loads(topics_json.read_text(encoding="utf-8"))
            topics = topic_map_mod.load_topic_specs(raw_topics)
        else:
            assert scope is not None
            pack = load_scope_pack(scope)
            topics = topic_map_mod.rubric_topics_from_pack(pack)

        if fill_jsonl is not None:
            columns, providers, group_labels = topic_map_mod.fill_jsonl_columns(
                topics, _iter_jsonl(fill_jsonl)
            )
        else:
            assert rows_json is not None
            providers_by_id: dict[int, capability_map_mod.Provider] = {}

            def _stream_rows_and_providers() -> Iterator[Mapping[str, object]]:
                for row in _iter_rows_json(rows_json):
                    raw_eid = row.get("entity_id")
                    if not isinstance(raw_eid, bool) and isinstance(raw_eid, int):
                        if raw_eid not in providers_by_id:
                            name = (
                                str(
                                    row.get("provider")
                                    or row.get("name")
                                    or row.get("entity_name")
                                    or ""
                                ).strip()
                                or f"Entity {raw_eid}"
                            )
                            page = str(row.get("page") or "").strip()
                            domain = str(row.get("domain") or "").strip()
                            providers_by_id[raw_eid] = capability_map_mod.Provider(
                                entity_id=raw_eid, name=name, page=page, domain=domain
                            )
                    yield row

            columns, group_labels = topic_map_mod.rubric_topic_columns(
                topics, _stream_rows_and_providers(), some_proven=show_some_proven
            )
            given = {} if providers_json is None else _load_providers_json(providers_json)
            for eid, p in given.items():
                row_of = providers_by_id.get(eid) if names_from_store else None
                providers_by_id[eid] = (
                    _fill_provider(p, row_of.name, row_of.domain) if row_of else p
                )
            if names_from_store:  # the file wins, then the rows, then the store
                assert scope is not None
                scope_id = load_scope_pack(scope).scope.id
                for p in _with_store_names(_load(scope), scope_id, providers_by_id.values()):
                    providers_by_id[p.entity_id] = p
            providers = sorted(
                providers_by_id.values(), key=lambda p: (p.name.casefold(), p.entity_id)
            )

        all_keys = {c.key for c in columns}
        move_list = _normalize_topic_keys(_split_csv_flags(off_map_keys), all_keys)
        drop_list = _normalize_topic_keys(_split_csv_flags(drop_keys), all_keys)
        kept, moved = topic_map_mod.partition_off_map(
            columns, move_keys=move_list, drop_keys=drop_list
        )
    except (OSError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None

    kept_keys = {c.key for c in kept}
    resolved_filter_key = ""
    if row_filter_topic.strip():
        candidate = row_filter_topic.strip()
        if candidate in kept_keys:
            resolved_filter_key = candidate
        elif f"topic:{candidate}" in kept_keys:
            resolved_filter_key = f"topic:{candidate}"
        else:
            resolved_filter_key = candidate

    if banner is not None:
        resolved_banner = banner
    elif fill_jsonl is not None:
        resolved_banner = _TOPIC_MAP_PREVIEW_BANNER
    else:
        resolved_banner = ""

    suffix = "" if served_links else ".html"

    def href(page_id: str) -> str:  # no mosaic page here, so no tab for it (MAPNAV-779)
        return "" if page_id == _MOSAIC_PAGE else f"{page_id}{suffix}"

    provider_slugs = _assign_provider_slugs(providers)
    linked_providers = [
        dataclasses.replace(p, page=f"{slug}{suffix}") for p, slug in provider_slugs
    ]
    pages_index: dict[str, str] = {
        capability_map_mod.MAP_PAGE_ID: title,
        review_site.MATRIX_ID: "Matrix",
        review_site.COMPARE_ID: "Compare",
        review_site.METHOD_ID: "Method",
        **{slug: p.name for p, slug in provider_slugs},
    }

    try:
        out.mkdir(parents=True, exist_ok=True)

        cards_html = review_site.render_cards(
            kept,
            linked_providers,
            title=title,
            product=title,
            href=href,
            row_filter_key=resolved_filter_key,
            banner=resolved_banner,
        )
        _write_atomic(out / "capability-map.html", cards_html)
        _write_atomic(out / "index.html", cards_html)

        matrix_table = capability_map_mod.render_map(
            kept,
            linked_providers,
            title=f"{title} — Matrix",
            group_labels=group_labels,
            row_filter_key=resolved_filter_key,
        )
        matrix_html = review_site.matrix_page(
            matrix_table,
            kept,
            linked_providers,
            product=title,
            href=href,
            row_filter_key=resolved_filter_key,
            banner=resolved_banner,
        )
        _write_atomic(out / "capability-matrix.html", matrix_html)

        compare_html = review_site.render_compare(
            kept,
            linked_providers,
            product=title,
            href=href,
            banner=resolved_banner,
        )
        _write_atomic(out / "compare.html", compare_html)

        method_report: dict[str, object] = {
            "rule": "rubric topic columns (COLUMNS-732)",
        }
        method_html = review_site.render_method(
            kept,
            linked_providers,
            method_report,
            product=title,
            href=href,
            banner=resolved_banner,
        )
        _write_atomic(out / "method.html", method_html)

        for p, slug in provider_slugs:
            existing_page = entity_pages / f"{slug}.html" if entity_pages is not None else None
            if existing_page is not None and existing_page.is_file():
                base_html = _relink_entity_page(
                    existing_page.read_text(encoding="utf-8"), pages_index, suffix
                )
            else:
                base_html = capability_map_mod.minimal_entity_page(p.name, (), p.entity_id)
            ep_html = review_site.entity_page(
                base_html,
                kept,
                p.entity_id,
                domain=p.domain,
                product=title,
                href=href,
                off_map_columns=moved,
                banner=resolved_banner,
            )
            _write_atomic(out / f"{slug}.html", ep_html)

        _write_atomic(out / "pages.json", json.dumps(pages_index, indent=2) + "\n")

        report: dict[str, object] = {
            "topics": len(topics),
            "columns_on_map": len(kept),
            "columns_off_map": len(moved),
            "columns_dropped": len(columns) - len(kept) - len(moved),
            "providers": len(providers),
            "unverified_llm": fill_jsonl is not None,
            "fill": capability_map_mod.fill(kept, providers),
        }
        _write_atomic(out / "fill.json", json.dumps(report, indent=2) + "\n")
    except OSError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from None

    typer.echo(json.dumps(report, indent=2))


def main() -> None:
    """Console-script entry point for ``landscape``."""
    app()


if __name__ == "__main__":
    main()
