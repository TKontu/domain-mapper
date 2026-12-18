"""Title-form entity names from structured page data (UK-01, UK01-NAME-657).

An entity name copied from a web page title (``topic | brand``) is not an organisation name and
never matches a register's exact-name search (UK01-DIAG-655). :func:`resolve_name` replaces such
a name only with a name the entity's own crawled pages state in structured form, and records
where it came from:

* ``schema.org`` - the ``name`` of a JSON-LD ``Organization`` (or ``Corporation``,
  ``LocalBusiness``, ``Company``) node, ``@graph`` included;
* ``og:site_name`` - the Open Graph ``og:site_name`` meta tag.

Rules (precise, no fuzzy matching): schema.org wins over og:site_name. A source counts only when
all pages that state it agree on exactly one value (after whitespace collapse, case kept) and that
value is not itself in title form. Otherwise, or with no structured name at all, the name is
kept and flagged: a title segment is never guessed.

``entity_name_origin`` keeps one row per checked title-form entity: the old name, the new name
(``None`` when flagged), the origin and the snapshot it came from, and the run. Production
caller: ``landscape entity-names`` (:func:`app.cli.run_entity_names`). Scale: one raw body is
parsed at a time; only the distinct candidate names per entity are held.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any

import sqlalchemy as sa
from sqlalchemy.orm import Mapped, Session, mapped_column

from core.runs import Base

ORIGIN_SCHEMA_ORG = "schema.org"
ORIGIN_OG_SITE_NAME = "og:site_name"
FLAG_NO_STRUCTURED_NAME = "flagged:no-structured-name"
FLAG_CONFLICT = "flagged:conflicting-structured-names"

_ORG_TYPES = frozenset({"Organization", "Corporation", "LocalBusiness", "Company"})
# A title separator between two non-empty segments: | – — · » or a spaced hyphen.
_TITLE_SEP = re.compile(r"\S\s+(?:[|–—·»]|-)\s+\S|\S\|\S")


def _validate_positive_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be an integer >= 1, got {value!r}")
    return value


def _validate_non_blank_str(name: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-blank string")
    if "\r" in value or "\n" in value:
        raise ValueError(f"{name} must not contain CR or LF characters")
    return value


def is_title_form(name: str) -> bool:
    """True when ``name`` reads as a page title: segments joined by a title separator."""
    if not isinstance(name, str):
        raise ValueError(f"name must be a str, got {type(name).__name__}")
    return bool(_TITLE_SEP.search(name))


def _clean(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text or None


class _Collector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.og: list[str] = []
        self.ld: list[str] = []
        self._in_ld = False
        self._buf: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag == "meta" and a.get("property", a.get("name", "")).lower() == "og:site_name":
            if (value := _clean(a.get("content"))) is not None:
                self.og.append(value)
        elif tag == "script" and a.get("type", "").strip().lower() == "application/ld+json":
            self._in_ld, self._buf = True, []

    def handle_data(self, data: str) -> None:
        if self._in_ld:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script" and self._in_ld:
            self._in_ld = False
            self.ld.append("".join(self._buf))


def _nodes(data: Any) -> Iterator[dict[str, Any]]:
    if isinstance(data, list):
        for item in data:
            yield from _nodes(item)
    elif isinstance(data, dict):
        yield data
        yield from _nodes(data.get("@graph", []))


def _is_org(node: dict[str, Any]) -> bool:
    kind = node.get("@type")
    kinds = kind if isinstance(kind, list) else [kind]
    return any(isinstance(k, str) and k.rsplit("/", 1)[-1] in _ORG_TYPES for k in kinds)


@dataclass(frozen=True, slots=True)
class PageNames:
    """Structured names one page states."""

    schema_org: frozenset[str]
    og_site_name: frozenset[str]


def page_names(body: bytes) -> PageNames:
    """The schema.org Organization names and og:site_name values of one HTML body."""
    if not isinstance(body, bytes):
        raise ValueError(f"body must be bytes, got {type(body).__name__}")
    collector = _Collector()
    collector.feed(body.decode("utf-8", errors="replace"))
    collector.close()
    orgs: set[str] = set()
    for raw in collector.ld:
        try:
            data = json.loads(raw)
        except ValueError:
            continue
        for node in _nodes(data):
            if _is_org(node) and (name := _clean(node.get("name"))) is not None:
                orgs.add(name)
    return PageNames(frozenset(orgs), frozenset(collector.og))


@dataclass(frozen=True, slots=True)
class NameResolution:
    """Outcome for one title-form name: ``name`` None means kept and flagged (``origin``)."""

    name: str | None
    origin: str
    snapshot_id: int | None


def resolve_name(pages: Iterable[tuple[int, bytes]]) -> NameResolution:
    """Derive an organisation name from ``(snapshot_id, body)`` pages; see the module rules."""
    if isinstance(pages, (str, bytes, bytearray)) or not isinstance(pages, Iterable):
        raise ValueError("pages must be an iterable of (snapshot_id, body) pairs")
    found: dict[str, dict[str, int]] = {ORIGIN_SCHEMA_ORG: {}, ORIGIN_OG_SITE_NAME: {}}
    # Pairs are validated one at a time as they stream in (a whole layer is never held), so a
    # bad pair raises before its body is parsed.
    for pair in pages:
        if not isinstance(pair, tuple) or len(pair) != 2:
            raise ValueError("pages must yield (snapshot_id, body) pairs")
        snapshot_id = _validate_positive_int("snapshot_id", pair[0])
        body = pair[1]
        if not isinstance(body, bytes):
            raise ValueError(f"body must be bytes, got {type(body).__name__}")
        names = page_names(body)
        for origin, values in (
            (ORIGIN_SCHEMA_ORG, names.schema_org),
            (ORIGIN_OG_SITE_NAME, names.og_site_name),
        ):
            for value in values:
                found[origin].setdefault(value, snapshot_id)
    conflict = False
    for origin in (ORIGIN_SCHEMA_ORG, ORIGIN_OG_SITE_NAME):
        seen = found[origin]
        if len(seen) == 1:
            ((value, snapshot_id),) = seen.items()
            if not is_title_form(value):
                return NameResolution(value, origin, snapshot_id)
        conflict = conflict or bool(seen)
    return NameResolution(None, FLAG_CONFLICT if conflict else FLAG_NO_STRUCTURED_NAME, None)


class EntityNameOrigin(Base):
    """One checked title-form entity name: what replaced it and from where, or its flag."""

    __tablename__ = "entity_name_origin"

    id: Mapped[int] = mapped_column(primary_key=True)
    entity_id: Mapped[int] = mapped_column(index=True)
    old_name: Mapped[str] = mapped_column(sa.Text)
    new_name: Mapped[str | None] = mapped_column(sa.Text)
    origin: Mapped[str] = mapped_column(sa.String(64))
    snapshot_id: Mapped[int | None] = mapped_column()
    run_id: Mapped[int | None] = mapped_column(sa.ForeignKey("run.id"), index=True)


def record_name_origin(
    session: Session,
    entity_id: int,
    old_name: str,
    resolution: NameResolution,
    run_id: int | None,
) -> None:
    """Add the origin row for one entity (the caller updates ``entity.name`` and commits)."""
    if not isinstance(session, Session):
        raise ValueError(f"session must be a Session, got {type(session).__name__}")
    _validate_positive_int("entity_id", entity_id)
    # Stored names come from candidates unchecked and may hold a line break: accept those.
    if not isinstance(old_name, str) or not old_name.strip():
        raise ValueError("old_name must be a non-blank string")
    if not isinstance(resolution, NameResolution):
        raise ValueError(f"resolution must be a NameResolution, got {type(resolution).__name__}")
    if resolution.name is not None:
        _validate_non_blank_str("resolution.name", resolution.name)
    _validate_non_blank_str("resolution.origin", resolution.origin)
    if resolution.snapshot_id is not None:
        _validate_positive_int("resolution.snapshot_id", resolution.snapshot_id)
    if run_id is not None:
        _validate_positive_int("run_id", run_id)
    session.add(
        EntityNameOrigin(
            entity_id=entity_id,
            old_name=old_name,
            new_name=resolution.name,
            origin=resolution.origin,
            snapshot_id=resolution.snapshot_id,
            run_id=run_id,
        )
    )
