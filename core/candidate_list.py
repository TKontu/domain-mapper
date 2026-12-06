"""Candidate list files for ``landscape candidates-load`` (SC-10).

ARCHITECTURE.md §1 (Discover): a list is one more candidate channel; rows are appended as
``candidate`` observations and Resolve merges later.

Format: UTF-8 text; blank lines and ``#`` comments skipped; each line is ``URL`` or
``name<TAB>URL[<TAB>country_hint[<TAB>segment_hint]]``. A scheme-less URL is stored as
``https://<line>`` (bare domain → ``https://domain/``). A line whose URL does not normalise with
:func:`core.resolve.normalize_domain` (or with more than four fields, or a blank name) raises
:class:`CandidateListError` naming its 1-based line number. At most :data:`MAX_LINES` entries.

Production caller: ``landscape candidates-load``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from core.resolve import normalize_domain

MAX_LINES = 10_000


class CandidateListError(ValueError):
    """The candidate list has an unusable line or is too long."""


@dataclass(frozen=True, slots=True)
class ListEntry:
    """One parsed list line."""

    lineno: int
    name: str
    url: str
    domain: str
    country_hint: str | None
    segment_hint: str | None


def _opt(fields: list[str], i: int) -> str | None:
    if len(fields) <= i:
        return None
    return fields[i].strip() or None


def parse_line(line: str, lineno: int) -> ListEntry:
    """Parse one non-blank, non-comment line."""
    fields = line.split("\t")
    if len(fields) > 4:
        raise CandidateListError(f"line {lineno}: more than 4 tab-separated fields")
    if len(fields) == 1:
        name, raw_url = "", fields[0].strip()
    else:
        name, raw_url = fields[0].strip(), fields[1].strip()
        if not name:
            raise CandidateListError(f"line {lineno}: blank name")
    if "://" in raw_url:
        url = raw_url
    else:
        url = f"https://{raw_url}" if "/" in raw_url else f"https://{raw_url}/"
    domain = normalize_domain(url) if raw_url else None
    if domain is None:
        raise CandidateListError(f"line {lineno}: not a URL or domain: {raw_url!r}")
    return ListEntry(
        lineno=lineno,
        name=name or domain,
        url=url,
        domain=domain,
        country_hint=_opt(fields, 2),
        segment_hint=_opt(fields, 3),
    )


def load_candidate_list(path: Path) -> list[ListEntry]:
    """Return the parsed entries; raise on any bad line or more than MAX_LINES entries."""
    entries: list[ListEntry] = []
    with path.open(encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, start=1):
            line = raw.rstrip("\r\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            if len(entries) >= MAX_LINES:
                raise CandidateListError(f"line {lineno}: more than {MAX_LINES} entries")
            entries.append(parse_line(line, lineno))
    return entries
