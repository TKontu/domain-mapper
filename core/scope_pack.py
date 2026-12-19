"""Scope pack models and loader (ARCHITECTURE.md §3).

`load_scope_pack` is called by `landscape validate` (SP-02); `scope_pack_json_schemas` is called
by `landscape schema` (SP-03).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from collections.abc import Iterable
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Final, Literal

import yaml
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    ValidationError,
    field_validator,
)

from core.links import fold_link_term
from core.presence_extract import MAX_PRESENCE_TERM_CHARS, MAX_PRESENCE_TERMS


class ScopePackError(ValueError):
    """A scope pack file is missing, unparsable or inconsistent."""

    def __init__(self, file: str, message: str) -> None:
        self.file = file
        super().__init__(f"{file}: {message}")


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


# --- scope.yaml ---------------------------------------------------------------


class Segment(_Model):
    id: str
    label: str
    definition: str
    subtypes: list[str] = Field(default_factory=list)


class Layer(_Model):
    id: str
    label: str | None = None  # FE-05: shown in the mosaic heading; the id when unset
    countries: list[str] = Field(min_length=1)
    discovery_target: Literal["exhaustive", "near_exhaustive", "notable"]
    rubric_depth: Literal["full", "core"]


# SO-05, SO-06: literal terms; the rules are those of ``core.links.fold_link_term``.
_Terms = Annotated[list[Annotated[str, Field(max_length=60)]], Field(max_length=100)]


def _check_terms(terms: list[str], what: str) -> list[str]:
    """Refuse a term that cannot match and two that match the same; ``what`` names one term."""
    seen: set[str] = set()
    for term in terms:
        folded = fold_link_term(term)
        if folded is None:
            raise ValueError(f"{what} needs a word, and '*' only at its end: {term!r}")
        if folded in seen:
            raise ValueError(f"duplicate {what}: {term!r}")
        seen.add(folded)
    return terms


class CrawlPolicy(_Model):
    """Per-entity crawl policy (ARCHITECTURE.md §4 stage 4; CR-05).

    ``max_pages`` bounds the distinct pages per entity: a page that repeats one already taken in the
    same crawl does not count (CRAWL-711), a URL that failed does. A crawl makes at most twice
    ``max_pages`` page requests, a retry aside. ``priority_paths`` are absolute paths on the
    entity's primary domain, crawled after its homepage in listed order.
    """

    max_pages: int = Field(default=1, ge=1, le=50)
    priority_paths: list[str] = Field(default_factory=list)
    # CR-06: fill the rest of ``max_pages`` with same-host links from fetched pages, breadth-first.
    discover_links: bool = False
    # SO-01: same-site PDF links found on the fetched pages, a budget beside ``max_pages``; 0 = off.
    # Needs ``MINERU_URL``. Independent of ``discover_links``.
    max_documents: int = Field(default=0, ge=0, le=50)

    # SO-05: terms; a discovered link with one in its path or anchor text is fetched before the
    # others, for at most half of the discovered-link budget while others wait. Empty = off. Needs
    # ``discover_links``.
    priority_links: _Terms = Field(default_factory=list)

    @field_validator("priority_links")
    @classmethod
    def _valid_link_terms(cls, terms: list[str]) -> list[str]:
        return _check_terms(terms, "priority link")

    @field_validator("priority_paths")
    @classmethod
    def _valid_paths(cls, paths: list[str]) -> list[str]:
        seen: set[str] = set()
        for path in paths:
            if not path.startswith("/"):
                raise ValueError(f"priority path must start with '/': {path!r}")
            if path.startswith("//"):
                raise ValueError(f"priority path must not name a host: {path!r}")
            if "?" in path or "#" in path:
                raise ValueError(f"priority path must not have a query or fragment: {path!r}")
            if path == "/":
                raise ValueError("priority path '/' duplicates the homepage")
            if path in seen:
                raise ValueError(f"duplicate priority path: {path!r}")
            seen.add(path)
        return paths


_HOST_LABEL: Final = re.compile(r"(?!-)[^\W_](?:[\w-]*[^\W_])?")


class ExcludedDomain(_Model):
    """A registrable domain that no request goes to, with all its subdomains (SITE-707, CRAWL-719):
    the shape of ``excluded_domains`` and of ``no_crawl_domains``."""

    domain: str
    reason: str
    since: date

    @field_validator("domain")
    @classmethod
    def _valid_domain(cls, value: str) -> str:
        domain = value.strip().removesuffix(".").lower()
        labels = domain.split(".")
        if (
            len(labels) < 2
            or labels[0] == "www"
            or labels[-1].isdigit()
            or not all(_HOST_LABEL.fullmatch(label) for label in labels)
        ):
            raise ValueError(f"not a bare registrable domain such as example.org: {value!r}")
        return domain

    @field_validator("reason")
    @classmethod
    def _valid_reason(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("an excluded domain needs a reason")
        return value


class Scope(_Model):
    id: str
    version: str
    title: str
    purpose: str | None = None
    perspective: str
    segments: list[Segment] = Field(min_length=1)
    layers: list[Layer] = Field(min_length=1)
    languages: dict[str, list[str]] = Field(default_factory=dict)
    crawl: CrawlPolicy = Field(default_factory=CrawlPolicy)
    # MP-03: optional country -> literal terms for deterministic presence extraction.
    presence_terms: dict[str, list[str]] | None = None
    # SO-06: terms; an own-site PDF with one in its file name or title has the source tier
    # ``formal_document`` (``core.source_tier``). Empty = off.
    formal_documents: _Terms = Field(default_factory=list)

    # Both lists: no request goes there; pages already stored are used like any other (SITE-721).
    # SITE-707: sites whose terms bar collection; also never a new candidate. Empty = off.
    excluded_domains: list[ExcludedDomain] = Field(default_factory=list)
    # CRAWL-719: sites that refused this client.
    no_crawl_domains: list[ExcludedDomain] = Field(default_factory=list)

    @field_validator("excluded_domains", "no_crawl_domains")
    @classmethod
    def _unique_excluded_domains(cls, entries: list[ExcludedDomain]) -> list[ExcludedDomain]:
        repeated = sorted(d for d, n in Counter(e.domain for e in entries).items() if n > 1)
        if repeated:
            raise ValueError(f"duplicate excluded domain: {', '.join(repeated)}")
        return entries

    @field_validator("formal_documents")
    @classmethod
    def _valid_formal_documents(cls, terms: list[str]) -> list[str]:
        return _check_terms(terms, "formal document term")

    @field_validator("presence_terms")
    @classmethod
    def _valid_presence_terms(
        cls, terms: dict[str, list[str]] | None
    ) -> dict[str, list[str]] | None:
        if terms is None:
            return None
        distinct: set[str] = set()
        for country, words in terms.items():
            if not re.fullmatch(r"[A-Z]{2}", country):
                raise ValueError(
                    f"presence_terms country must be an uppercase ISO-3166 alpha-2 code, "
                    f"got {country!r}"
                )
            if not words:
                raise ValueError(f"presence_terms {country} must list at least one term")
            for word in words:
                stripped = word.strip()
                if not stripped:
                    raise ValueError(f"presence_terms {country} has an empty term")
                if len(stripped) > MAX_PRESENCE_TERM_CHARS:
                    raise ValueError(
                        f"presence_terms {country} term exceeds {MAX_PRESENCE_TERM_CHARS} "
                        f"characters (got {len(stripped)})"
                    )
                distinct.add(stripped.casefold())
        if len(distinct) > MAX_PRESENCE_TERMS:
            raise ValueError(
                f"presence_terms has {len(distinct)} distinct terms, "
                f"exceeding maximum of {MAX_PRESENCE_TERMS}"
            )
        return terms


# --- rubric.yaml --------------------------------------------------------------


class Status(_Model):
    id: str
    label: str
    value: float | None
    color: str


# ARCHITECTURE.md glossary "Offering": relations an inventory item can hold (stage 7b).
Relation = Literal[
    "self_delivered",
    "subcontracted",
    "resold",
    "brokered",
    "mentioned_only",
    "planned_or_past",
    "unclear",
]

_DEFAULT_DELIVERY: list[Relation] = ["self_delivered"]


class Offering(_Model):
    """One pack-declared offering (D-009); ``not_alone``/``not_this`` are the pack's word traps."""

    id: str
    label: str
    definition: str
    not_alone: list[str] = Field(default_factory=list)
    not_this: str | None = None


def _is_single_line(text: str) -> bool:
    return bool(text.strip()) and text.splitlines() == [text]


class Criterion(_Model):
    id: str
    # GAPS-782: display only, the column label of ``landscape topic-map`` (the id when unset); a
    # non-blank single line. Never part of the canonical JSON: changing it makes no answer stale.
    label: str | None = None
    question: str
    applies_to: list[str] = Field(min_length=1)
    statuses: dict[str, str]
    retrieval_hints: list[str] = Field(default_factory=list)
    verify_with: str | None = None
    evidence_min: int = Field(default=1, ge=0)
    core: bool = False
    # D-009: offering ids that gate this criterion, and the relations accepted for them.
    requires: list[str] = Field(default_factory=list)
    delivery: list[Relation] = Field(default_factory=lambda: list(_DEFAULT_DELIVERY))
    # CV-10 r288 (--conjunct-cap): marks a conjunctive or breadth-type criterion (several required
    # parts or several types to cover). The status id it is capped at when the criterion verifier
    # reports only part of it evidenced. Unset: no cap and the canonical JSON is unchanged.
    partial_cap: str | None = None
    # CV-10-SG (cv10-subject-optout): False exempts this criterion from the --subject-match gate
    # (no SUBJECT_NOT_DIRECT silencing). Default True leaves the canonical JSON unchanged.
    subject_gate: bool = True
    # SO-09 (D-014, option 1B): a third-party formal notice (a public award naming the entity) may
    # establish ``medium`` (never ``high``) for the offerings this criterion ``requires`` when its
    # source date is at most ``formal_notice_max_age_years`` old. Defaults leave the canonical
    # JSON unchanged.
    accepts_formal_notices: StrictBool = False
    formal_notice_max_age_years: StrictInt = Field(default=5, ge=1)
    # LM r530 ruling (1): ``presence`` asks only whether the entity's own text states it offers
    # the thing (statuses ``stated``/``not_stated``); the inventory gate and gate ceiling are
    # skipped. Default ``graded`` leaves the canonical JSON unchanged.
    answer: Literal["graded", "presence"] = "graded"
    # CE-02 (LM r530 ruling (4)): named section grouping this criterion within its topic in
    # mosaic pages and the export. Unset leaves the canonical JSON and every output unchanged.
    section: str | None = Field(default=None, min_length=1)
    # TOPICQ-779: the conditions of this criterion's rule, each a non-blank single line. Read only
    # by the judge of ``landscape support-check`` (:mod:`core.support_check`), which answers each
    # one for every quote; not by the extractor. So they are never part of the canonical JSON:
    # adding or rewording one means judging the stored answers again, not extracting them again,
    # and does not make them stale. The judge's prompt version identifies the text instead.
    conditions: list[str] = Field(default_factory=list)

    @field_validator("label")
    @classmethod
    def _valid_label(cls, label: str | None) -> str | None:
        if label is not None and not _is_single_line(label):
            raise ValueError(f"a label must be a non-blank single line: {label!r}")
        return label

    @field_validator("conditions")
    @classmethod
    def _valid_conditions(cls, conditions: list[str]) -> list[str]:
        for text in conditions:
            if not _is_single_line(text):
                raise ValueError(f"a condition must be a non-blank single line: {text!r}")
        return conditions

    def canonical_sha256(self) -> str:
        """SA-08: hex sha256 of :meth:`canonical_json` (``assessment.criterion_sha256``)."""
        return hashlib.sha256(self.canonical_json().encode("utf-8")).hexdigest()

    def canonical_json(self) -> str:
        """Canonical JSON for unit hashes; ``requires``/``delivery`` are left out at defaults so
        a criterion without them hashes as it did before CV-03. Always left out: ``conditions``
        (read by the support judge only) and ``label`` (display only)."""
        data = self.model_dump(mode="json", exclude={"conditions", "label"})
        if not self.requires:
            data.pop("requires")
        if self.delivery == _DEFAULT_DELIVERY:
            data.pop("delivery")
        if self.partial_cap is None:
            data.pop("partial_cap")
        if self.subject_gate:
            data.pop("subject_gate")
        if not self.accepts_formal_notices:
            data.pop("accepts_formal_notices")
        if not self.accepts_formal_notices or self.formal_notice_max_age_years == 5:
            data.pop("formal_notice_max_age_years")
        if self.answer == "graded":
            data.pop("answer")
        if self.section is None:
            data.pop("section")
        return json.dumps(data, sort_keys=True, separators=(",", ":"))


def section_groups(criteria: list[Criterion]) -> list[tuple[str | None, list[Criterion]]]:
    """CE-02: ``criteria`` grouped for display: unsectioned first, then each section in order of
    first appearance; rubric order is kept within each group. Empty groups are left out."""
    groups: dict[str | None, list[Criterion]] = {None: []}
    for c in criteria:
        groups.setdefault(c.section, []).append(c)
    return [(name, items) for name, items in groups.items() if items]


class Topic(_Model):
    id: str
    label: str
    segments: list[str] = Field(default_factory=list)  # empty = all segments
    criteria: list[Criterion] = Field(min_length=1)


class Rubric(_Model):
    offerings: list[Offering] = Field(default_factory=list)
    status_scale: list[Status] = Field(min_length=1)
    topics: list[Topic] = Field(min_length=1)
    version: str | None = None  # PV-03: joins the assess unit hash only when set
    score_inferred: bool = False  # SO-04 Q2 C: inferred values count in topic scores only if true
    register_step: int = Field(default=1, ge=1)  # SO-07 G: steps a contradicted/not_found lowers
    # GAPS-782: status ids that need two judges to be published, beside the two of D-017
    # (``core.support_check.TWO_JUDGE``), which a pack cannot waive. Read only when publishing,
    # never part of a hash, key or prompt.
    further_two_judge_statuses: list[str] = Field(default_factory=list)


# --- optional files -----------------------------------------------------------


class VocabularyEntry(_Model):
    id: str
    segments: list[str] = Field(default_factory=list)
    terms: dict[str, list[str]]  # language -> terms


class Vocabulary(_Model):
    entries: list[VocabularyEntry] = Field(default_factory=list)


class TenderQuery(_Model):
    """TENDER-MATCH (r581): award notices to read for a ``ted_api`` source.

    ``cpv`` are 8-digit CPV codes (an optional ``-check`` digit is allowed), ``countries`` are
    uppercase ISO alpha-2 winner countries (empty: any), ``years`` is the track-record window.
    """

    cpv: list[str] = Field(min_length=1)
    countries: list[str] = Field(default_factory=list)
    years: StrictInt = Field(default=5, ge=1, le=20)

    @field_validator("cpv")
    @classmethod
    def _valid_cpv(cls, codes: list[str]) -> list[str]:
        for code in codes:
            if not isinstance(code, str) or not re.fullmatch(r"\d{8}(?:-\d)?", code):
                raise ValueError(f"CPV code must be 8 digits: {code!r}")
        return codes

    @field_validator("countries")
    @classmethod
    def _valid_countries(cls, codes: list[str]) -> list[str]:
        for code in codes:
            if not re.fullmatch(r"[A-Z]{2}", code):
                raise ValueError(f"country must be uppercase ISO alpha-2: {code!r}")
        return codes


class Source(_Model):
    id: str
    role: Literal["discovery", "register", "verification"]
    adapter: str
    countries: list[str] = Field(default_factory=list)
    access: str | None = None
    licence: str | None = None
    params: dict[str, Any] = Field(default_factory=dict)
    tender_query: TenderQuery | None = None  # TENDER-MATCH: only with adapter ted_api


class Sources(_Model):
    sources: list[Source] = Field(default_factory=list)


class Attribute(_Model):
    id: str
    label: str
    type: Literal["int", "float", "enum", "bool", "date", "str"]
    unit: str | None = None
    values: list[str] = Field(default_factory=list)  # for enum
    applies_to: list[str] = Field(default_factory=list)
    query_terms: list[str] = Field(default_factory=list)  # extra BM25 words (AT-12)
    # SO-09: a BusinessRecord field filled by ``landscape attributes-from-register``; None = not.
    register_field: str | None = None


class ImpliedPractice(_Model):
    """SO-02 / Op r546 (3): a ``confirmed`` register check of ``criterion`` implies these values.

    ``attributes`` maps attribute id -> the implied value, stored as ``inferred`` by
    ``landscape infer-practices`` with the rule ``id`` and the confirming check as origin.
    """

    id: str
    criterion: str
    attributes: dict[str, Any]


class Attributes(_Model):
    attributes: list[Attribute] = Field(default_factory=list)
    implied_practices: list[ImpliedPractice] = Field(default_factory=list)


class Profile(_Model):
    id: str
    label: str
    weights: dict[str, float]  # topic or criterion id -> weight


class Profiles(_Model):
    profiles: list[Profile] = Field(default_factory=list)


class View(_Model):
    id: str
    label: str
    kind: str
    options: dict[str, Any] = Field(default_factory=dict)


class Views(_Model):
    views: list[View] = Field(default_factory=list)


class ScopePack(_Model):
    path: Path
    scope: Scope
    rubric: Rubric
    vocabulary: Vocabulary = Vocabulary()
    sources: Sources = Sources()
    attributes: Attributes = Attributes()
    profiles: Profiles = Profiles()
    views: Views = Views()


# --- loading ------------------------------------------------------------------

_OPTIONAL: dict[str, type[_Model]] = {
    "vocabulary": Vocabulary,
    "sources": Sources,
    "attributes": Attributes,
    "profiles": Profiles,
    "views": Views,
}


_FILE_MODELS: dict[str, type[_Model]] = {
    "scope.yaml": Scope,
    "rubric.yaml": Rubric,
    **{f"{name}.yaml": model for name, model in _OPTIONAL.items()},
}

_JSON_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"


def scope_pack_json_schemas() -> dict[str, dict[str, Any]]:
    """Return a JSON Schema (draft 2020-12) for each scope-pack YAML file, keyed by file name."""
    return {
        file: {"$schema": _JSON_SCHEMA_DIALECT, **model.model_json_schema()}
        for file, model in _FILE_MODELS.items()
    }


def _read(path: Path, required: bool) -> dict[str, Any] | None:
    if not path.is_file():
        if required:
            raise ScopePackError(path.name, "required file is missing")
        return None
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ScopePackError(path.name, f"invalid YAML: {exc}") from exc
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ScopePackError(path.name, "top level must be a mapping")
    return data


def _parse[M: _Model](model: type[M], data: dict[str, Any], file: str) -> M:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(p) for p in err['loc']) or '<root>'}: {err['msg']}"
            for err in exc.errors()
        )
        raise ScopePackError(file, details) from exc


def _unique(ids: Iterable[str], file: str, what: str) -> None:
    dupes = sorted(i for i, n in Counter(ids).items() if n > 1)
    if dupes:
        raise ScopePackError(file, f"duplicate {what} id(s): {', '.join(dupes)}")


def _known(refs: Iterable[str], known: set[str], file: str, where: str) -> None:
    unknown = sorted(set(refs) - known)
    if unknown:
        raise ScopePackError(file, f"{where} references unknown id(s): {', '.join(unknown)}")


PRESENCE: Final = "presence"
PRESENCE_STATED: Final = "stated"
PRESENCE_NOT_STATED: Final = "not_stated"


def _check_presence(c: Criterion, where: str, valued: dict[str, float | None]) -> None:
    """A presence criterion: statuses exactly ``stated`` (valued > 0) and ``not_stated``
    (unvalued, silent), no ``partial_cap``."""
    expected = {PRESENCE_STATED, PRESENCE_NOT_STATED}
    if set(c.statuses) != expected:
        raise ScopePackError(
            "rubric.yaml",
            f"{where} (answer: presence) statuses must be exactly stated and not_stated, "
            f"got {', '.join(sorted(c.statuses)) or 'none'}",
        )
    stated = valued.get(PRESENCE_STATED)
    if stated is None or stated <= 0:
        raise ScopePackError(
            "rubric.yaml", f"{where} (answer: presence): status stated must have a value > 0"
        )
    if valued.get(PRESENCE_NOT_STATED) is not None:
        raise ScopePackError(
            "rubric.yaml", f"{where} (answer: presence): status not_stated must have no value"
        )
    if c.partial_cap is not None:
        raise ScopePackError("rubric.yaml", f"{where} (answer: presence) cannot set partial_cap")


def _check(pack: ScopePack) -> None:
    scope, rubric = pack.scope, pack.rubric
    _unique((s.id for s in scope.segments), "scope.yaml", "segment")
    _unique((la.id for la in scope.layers), "scope.yaml", "layer")
    _unique((s.id for s in rubric.status_scale), "rubric.yaml", "status")
    _unique((t.id for t in rubric.topics), "rubric.yaml", "topic")
    _unique((c.id for t in rubric.topics for c in t.criteria), "rubric.yaml", "criterion")
    _unique((o.id for o in rubric.offerings), "rubric.yaml", "offering")
    offerings = {o.id for o in rubric.offerings}
    segments = {s.id for s in scope.segments}
    statuses = {s.id for s in rubric.status_scale}
    valued = {s.id: s.value for s in rubric.status_scale}
    further = rubric.further_two_judge_statuses
    _known(further, statuses, "rubric.yaml", "further_two_judge_statuses")
    for status in further:
        if status in ("silent", "na", PRESENCE_NOT_STATED):
            raise ScopePackError(
                "rubric.yaml",
                f"further_two_judge_statuses lists {status}, which is never published",
            )
    for topic in rubric.topics:
        _known(topic.segments, segments, "rubric.yaml", f"topics.{topic.id}.segments")
        for c in topic.criteria:
            where = f"topics.{topic.id}.criteria.{c.id}"
            _known(c.applies_to, segments, "rubric.yaml", f"{where}.applies_to")
            _known(c.statuses, statuses, "rubric.yaml", f"{where}.statuses")
            _known(c.requires, offerings, "rubric.yaml", f"{where}.requires")
            if c.partial_cap is not None:
                _known([c.partial_cap], statuses, "rubric.yaml", f"{where}.partial_cap")
                if c.partial_cap == "silent" or valued.get(c.partial_cap) is None:
                    raise ScopePackError(
                        "rubric.yaml",
                        f"{where}.partial_cap must be a valued non-silent status: {c.partial_cap}",
                    )
            if c.answer == PRESENCE:
                _check_presence(c, where, valued)
    _unique((e.id for e in pack.vocabulary.entries), "vocabulary.yaml", "entry")
    for e in pack.vocabulary.entries:
        _known(e.segments, segments, "vocabulary.yaml", f"entries.{e.id}.segments")
    _unique((s.id for s in pack.sources.sources), "sources.yaml", "source")
    for s in pack.sources.sources:
        if (s.adapter == "ted_api") != (s.tender_query is not None):
            raise ScopePackError(
                "sources.yaml", f"source {s.id}: tender_query is required with adapter ted_api only"
            )
    _unique((a.id for a in pack.attributes.attributes), "attributes.yaml", "attribute")
    for a in pack.attributes.attributes:
        _known(a.applies_to, segments, "attributes.yaml", f"attributes.{a.id}.applies_to")
    _unique((r.id for r in pack.attributes.implied_practices), "attributes.yaml", "rule")
    attribute_ids = {a.id for a in pack.attributes.attributes}
    criteria = {c.id for t in rubric.topics for c in t.criteria}
    for r in pack.attributes.implied_practices:
        where = f"implied_practices.{r.id}"
        _known(r.attributes, attribute_ids, "attributes.yaml", f"{where}.attributes")
        _known([r.criterion], criteria, "attributes.yaml", f"{where}.criterion")
    _unique((p.id for p in pack.profiles.profiles), "profiles.yaml", "profile")
    _unique((v.id for v in pack.views.views), "views.yaml", "view")


def formal_notice_ages(pack: ScopePack) -> dict[str, int]:
    """``offering id -> max age in years`` of formal notices (SO-09), from flagged criteria.

    An offering that several flagged criteria ``require`` takes the smallest age limit. Input for
    ``core.understand.understand_entity(formal_notices=...)``, passed by ``landscape understand``.
    """
    out: dict[str, int] = {}
    for topic in pack.rubric.topics:
        for c in topic.criteria:
            if c.accepts_formal_notices:
                for oid in c.requires:
                    age = c.formal_notice_max_age_years
                    out[oid] = min(out.get(oid, age), age)
    return out


def load_scope_pack(path: str | Path) -> ScopePack:
    """Load and validate the scope pack in directory `path`."""
    root = Path(path)
    scope_data = _read(root / "scope.yaml", required=True)
    rubric_data = _read(root / "rubric.yaml", required=True)
    assert scope_data is not None and rubric_data is not None
    parts: dict[str, Any] = {
        "scope": _parse(Scope, scope_data, "scope.yaml"),
        "rubric": _parse(Rubric, rubric_data, "rubric.yaml"),
    }
    for name, model in _OPTIONAL.items():
        file = f"{name}.yaml"
        data = _read(root / file, required=False)
        if data is not None:
            parts[name] = _parse(model, data, file)
    pack = ScopePack(path=root, **parts)
    _check(pack)
    return pack
