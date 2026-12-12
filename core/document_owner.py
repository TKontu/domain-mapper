"""PDF-702: a stored PDF counts for a provider only when its text names the provider.

A provider's site can host brochures and manuals of other companies. A statement read from one is
grounded, and the label judge sees only statement and quote, so nothing else notices that it is
about another company. An item whose cited page version is a stored PDF is therefore held back
unless that version's text names the provider, or a private declaration accepts the document::

    {"7": {"accept": {"https://acme.example/own.pdf": "read: the provider's own brochure"}}}

Held-back items are listed by the caller, never dropped in silence. Web pages are never affected.
What cannot be checked (a PDF without stored text, a page version that is not in the store, a
provider without a usable name) is kept and counted as not checked.

Unlike :mod:`core.unit_rows`, a name in repeated text counts: the running header of a provider's
own document is evidence of who issued it.

Which names count (:func:`provider_names`): stored names are often page titles ("Failure analysis
| Acme Labs"), so a name needs something that shows it is one:

* the primary domain, always;
* a register's legal name, and a stored name that is no title, with its legal form;
* any part of a title, or a name without its legal form, only when the domain confirms it: some of
  its words, joined, are the domain's registrable label.

The bare label is not a name: labels can be common words, and no stored PDF of the measured scope
needed it (docs/runs/PDF-702.md). One word or abbreviation of fewer than four letters is refused.

Pure helpers; the caller reads the store. Production caller: ``landscape capability-map``.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Literal

from core.capability_map import Item, safe_url
from core.tender_match import LEGAL_FORMS
from core.unit_rows import declared_entries, names_in, url_key

PDF_TYPES: Final = frozenset({"application/pdf", "application/x-pdf"})
_MIN_LETTERS: Final = 4  # of a whole name; three-letter words and abbreviations mean many things
_TITLE_SEPARATOR: Final = re.compile(r"\s+[-–—:]\s+|\s*\|\s*")
_SECOND_LEVELS: Final = frozenset({"ac", "co", "com", "edu", "gov", "net", "org"})

Verdict = Literal["web", "named", "accepted", "held", "unchecked_pdf", "not_stored"]


class DocumentsError(ValueError):
    """The declaration of accepted documents is not usable."""


@dataclass(frozen=True)
class ProviderNames:
    """What shows that a text is the provider's: ``names`` as whole words, or ``domain``."""

    names: tuple[str, ...]
    domain: str

    def named_in(self, text: str) -> bool:
        """True when ``text`` has a name or the domain; another domain that contains it is none."""
        domain = rf"(?<![\w-]){re.escape(self.domain)}(?![\w-]|\.\w)"
        if self.domain and re.search(domain, text, re.IGNORECASE):
            return True
        return names_in(self.names, text)


def _letters(text: str) -> str:
    return re.sub(r"[\W_]+", "", text).casefold()


def _label(domain: str) -> str:
    """The registrable label of ``domain``: "acme" of ``acme.com`` and ``acme.co.uk``."""
    labels = domain.split(".")[:-1]
    if len(labels) > 1 and labels[-1] in _SECOND_LEVELS:
        labels.pop()
    return _letters(labels[-1]) if labels else ""


def _confirmed(name: str, label: str) -> bool:
    """True when consecutive words of ``name``, joined, are the domain's ``label``."""
    words = [_letters(w) for w in re.findall(r"\w+", name)]
    return bool(label) and any(
        "".join(words[i:j]) == label
        for i in range(len(words))
        for j in range(i + 1, len(words) + 1)
    )


def _without_legal_form(name: str) -> str:
    words = name.split()
    while len(words) > 1 and _letters(words[-1]) in LEGAL_FORMS:
        words.pop()
    while len(words) > 1 and _letters(words[0]) in LEGAL_FORMS:
        words.pop(0)
    return " ".join(words)


def provider_names(name: str, domain: str, legal_names: Iterable[str]) -> ProviderNames:
    """The names that count for a provider with this stored ``name`` and primary ``domain``.

    ``legal_names`` are register names whose match to the provider is trusted.
    """
    domain = domain.strip().casefold().removeprefix("www.")
    label = _label(domain)
    parts = [
        part
        for raw in _TITLE_SEPARATOR.split(re.sub(r"\([^)]*\)", " ", name))
        if (part := " ".join(raw.split()))
    ]
    found: list[str] = []

    def add(part: str, trusted: bool) -> None:
        short = _without_legal_form(part)
        if trusted and (short != part or len(part.split()) > 1) or _confirmed(part, label):
            found.append(part)
        if _confirmed(short, label):
            found.append(short)

    for raw in legal_names:
        add(" ".join(raw.split()), True)
    for part in parts:
        add(part, len(parts) == 1 and _without_legal_form(part) != part)
    names = dict.fromkeys(n for n in found if len(_letters(n)) >= _MIN_LETTERS)
    return ProviderNames(tuple(names), domain)


def load_accepted(raw: str, known: Collection[int]) -> dict[int, frozenset[str]]:
    """Entity id -> :func:`~core.unit_rows.url_key` of its accepted documents.

    Raise :class:`DocumentsError` on any unusable entry: each address needs a reason, and
    ``known`` holds the entity ids of the map.
    """
    entries = declared_entries(
        raw,
        known,
        {"accept"},
        DocumentsError,
        empty="no accepted document declared",
        shape='an object with "accept"',
    )
    out: dict[int, frozenset[str]] = {}
    for eid, entry in entries.items():
        accept = entry.get("accept")
        if not isinstance(accept, dict) or not accept:
            raise DocumentsError(f"entity {eid}: 'accept' must be an object of address: reason")
        for url, reason in accept.items():
            if not safe_url(url.strip()):
                raise DocumentsError(f"entity {eid}: {url!r} is not an http(s) address")
            if not isinstance(reason, str) or not reason.strip():
                raise DocumentsError(f"entity {eid}: {url!r} needs a reason")
        keys = frozenset(map(url_key, accept))
        if len(keys) != len(accept):
            raise DocumentsError(f"entity {eid}: an address is accepted twice")
        out[eid] = keys
    return out


def is_pdf(content_types: Iterable[str]) -> bool:
    """True when a stored content type, parameters aside, is that of a PDF."""
    return any(t.partition(";")[0].strip().lower() in PDF_TYPES for t in content_types)


def filter_items(
    items: Sequence[Item],
    names: Mapping[int, ProviderNames],
    accepted: Mapping[int, Collection[str]],
    content_types: Callable[[Item], Collection[str]],
    page_text: Callable[[Item], str | None],
) -> tuple[list[Item], dict[int, dict[str, int]], list[Item]]:
    """``items`` that count, the counts per provider, and the items that are held back.

    ``content_types`` returns the stored types of the page version an item cites, empty when that
    version is not stored; ``page_text`` its text or ``None``. Both are asked at most once per page
    version, the text only for a PDF that is not declared, and one text is held at a time. A
    provider has counts when an item of it cites a PDF or a version that is not stored.
    """

    def judge(item: Item) -> Verdict:
        types = content_types(item)
        if not types:
            return "not_stored"
        if not is_pdf(types):
            return "web"
        if url_key(item.url) in accepted.get(item.entity_id, ()):
            return "accepted"
        own = names.get(item.entity_id)
        if own is None or not (own.names or own.domain):
            return "unchecked_pdf"
        text = page_text(item)
        if not text or not text.strip():
            return "unchecked_pdf"
        return "named" if own.named_in(text) else "held"

    verdicts: dict[tuple[int, str, str], Verdict] = {}
    by_entity: dict[int, list[tuple[str, Verdict]]] = {}
    kept: list[Item] = []
    held: list[Item] = []
    for item in items:
        key = (item.entity_id, item.url, item.sha256)
        if key not in verdicts:
            verdicts[key] = judge(item)
        verdict = verdicts[key]
        if verdict != "web":
            by_entity.setdefault(item.entity_id, []).append((url_key(item.url), verdict))
        (held if verdict == "held" else kept).append(item)
    return kept, {eid: _counts(found) for eid, found in sorted(by_entity.items())}, held


def _counts(found: Sequence[tuple[str, Verdict]]) -> dict[str, int]:
    on_pdfs = [(url, v) for url, v in found if v != "not_stored"]
    pdfs = {url for url, _ in on_pdfs}
    return {
        "pdfs": len(pdfs),
        "pdfs_held": len(pdfs - {url for url, v in on_pdfs if v != "held"}),
        "items_on_pdfs": len(on_pdfs),
        "items_held": sum(1 for _, v in found if v == "held"),
        "items_accepted_by_declaration": sum(1 for _, v in found if v == "accepted"),
        "items_not_checked": sum(1 for _, v in found if v in ("unchecked_pdf", "not_stored")),
    }
