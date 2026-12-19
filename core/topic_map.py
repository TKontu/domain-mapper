"""COLUMNS-732: rubric-question topic-map column builder & off-map partition.

Pure, domain-neutral helpers that turn rubric criteria or JSON topic specs plus either
rubric assessment/export rows or pre-read topic-fill JSONL rows into capability-map
:class:`Column` and :class:`Provider` objects, and partition legacy columns off the
overview map onto the entity detail page.

Production caller: ``landscape topic-map`` (``app/cli.py``).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from core.capability_map import (
    CONDITIONS_DETAIL,
    MAX_QUOTES,
    OPERATOR,
    OPERATOR_DETAIL,
    SOME_PROVEN,
    Cell,
    Column,
    Provider,
    safe_url,
)
from core.scope_pack import Criterion, ScopePack, Status
from core.unit_rows import PARTLY_GROUP_EVIDENCE

_BLANK_STATUSES: Final = frozenset({"", "silent", "not_stated", "na", "nothing found"})
_WITHHELD_PUBLISH_VALUES: Final = frozenset({"unverified", "withheld"})
_FILL_STATES: Final = frozenset({"known", "unclear", "operator", "nothing found"})
_UNVERIFIED_LLM_NOTE: Final = "Read by an LLM; not through the answer check"
_ABOUT_PROVIDER: Final = "The judge also answers whether each quote is about this provider"
_SOME_PROVEN_TEXT: Final = "some conditions proven"


@dataclass(frozen=True)
class TopicSpec:
    """One rubric-question topic column specification."""

    id: str
    label: str
    category: str
    category_label: str
    question: str = ""
    rule: str = ""


def _rule_text(criterion: Criterion, scale: Sequence[Status]) -> str:
    """GAPS-782: the question, then ``<status label>: <text>`` per status in the order of the
    scale, on one line. Plain text of the pack: the pages escape it."""
    texts = [f"{s.label}: {criterion.statuses[s.id]}" for s in scale if s.id in criterion.statuses]
    return " | ".join(" ".join(part.split()) for part in (criterion.question, *texts))


def _id_heading(topic_id: str) -> str:
    """The column heading of a topic without a label: its id with spaces."""
    return topic_id.replace("_", " ").strip() or topic_id


def rubric_topics_from_pack(pack: ScopePack) -> list[TopicSpec]:
    """Convert ``pack.rubric.topics`` and their criteria into :class:`TopicSpec` entries.

    The label is the criterion's ``label``, else its id with spaces."""
    specs: list[TopicSpec] = []
    for topic in pack.rubric.topics:
        for criterion in topic.criteria:
            label = (criterion.label or "").strip() or _id_heading(criterion.id)
            specs.append(
                TopicSpec(
                    id=criterion.id,
                    label=label,
                    category=topic.id,
                    category_label=topic.label,
                    question=criterion.question,
                    rule=_rule_text(criterion, pack.rubric.status_scale),
                )
            )
    return specs


def _req_str(entry: Mapping[str, object], key: str, index: int) -> str:
    val = entry.get(key)
    if not isinstance(val, str) or not val.strip():
        raise ValueError(f"topic[{index}]: {key!r} must be a non-empty string")
    return val.strip()


def _opt_str(entry: Mapping[str, object], key: str, index: int, default: str = "") -> str:
    val = entry.get(key)
    if val is None:
        return default
    if not isinstance(val, str):
        raise ValueError(f"topic[{index}]: {key!r} must be a string")
    stripped = val.strip()
    return stripped if stripped else default


def load_topic_specs(raw: object) -> list[TopicSpec]:
    """Parse a domain-neutral JSON topic specification.

    Accepts either a list of ``{id, label, category, category_label?, question?, rule?}``
    mappings or a ``{"topics": [...]}`` wrapper. Validates non-empty unique topic ids and
    non-empty labels and categories.
    """
    items: object
    if isinstance(raw, Mapping):
        if "topics" not in raw:
            raise ValueError("topic specification object must contain a 'topics' list")
        items = raw["topics"]
    else:
        items = raw

    if not isinstance(items, list):
        raise ValueError("topic specification must be a list or a {'topics': [...]} mapping")

    specs: list[TopicSpec] = []
    seen_ids: set[str] = set()
    for idx, entry in enumerate(items):
        if not isinstance(entry, Mapping):
            raise ValueError(f"topic[{idx}]: entry must be a mapping")
        tid = _req_str(entry, "id", idx)
        if tid in seen_ids:
            raise ValueError(f"topic[{idx}]: duplicate topic id {tid!r}")
        seen_ids.add(tid)
        label = _req_str(entry, "label", idx)
        category = _req_str(entry, "category", idx)
        category_label = _opt_str(entry, "category_label", idx, default=category)
        question = _opt_str(entry, "question", idx)
        rule = _opt_str(entry, "rule", idx)
        specs.append(
            TopicSpec(
                id=tid,
                label=label,
                category=category,
                category_label=category_label,
                question=question,
                rule=rule,
            )
        )
    return specs


def _parse_entity_id(row: Mapping[str, object]) -> int:
    raw = row.get("entity_id")
    if isinstance(raw, bool) or not isinstance(raw, int):
        raise ValueError(f"missing or invalid entity_id: {raw!r}")
    return raw


def _is_parent_group(row: Mapping[str, object]) -> bool:
    if row.get("parent_group"):
        return True
    if str(row.get("level") or "").strip().casefold() == "group page":
        return True
    unit_reason = row.get("unit_reason")
    return (
        isinstance(unit_reason, str)
        and unit_reason.strip().casefold() == PARTLY_GROUP_EVIDENCE.casefold()
    )


def _topic_lookup(
    topics: Sequence[TopicSpec],
) -> tuple[
    list[Column],
    dict[str, str],
    dict[str, tuple[TopicSpec, Column]],
    dict[str, tuple[TopicSpec, Column]],
]:
    columns: list[Column] = []
    group_labels: dict[str, str] = {}
    exact: dict[str, tuple[TopicSpec, Column]] = {}
    folded: dict[str, tuple[TopicSpec, Column]] = {}
    for topic in topics:
        col = Column(
            group=topic.category,
            key=f"topic:{topic.id}",
            label=topic.label,
            family=topic.category_label,
        )
        columns.append(col)
        group_labels.setdefault(topic.category, topic.category_label)
        pair = (topic, col)
        exact[topic.id] = pair
        exact.setdefault(topic.label, pair)
        folded[topic.id.casefold()] = pair
        folded.setdefault(topic.label.casefold(), pair)
    # GAPS-782: the heading of a topic without a label is its id with spaces; rows written before
    # it got one still match. Last and only folded, so that an id or a label of any topic wins.
    for topic, col in zip(topics, columns, strict=True):
        folded.setdefault(_id_heading(topic.id).casefold(), (topic, col))
    return columns, group_labels, exact, folded


def _match_topic(
    name: object,
    exact: Mapping[str, tuple[TopicSpec, Column]],
    folded: Mapping[str, tuple[TopicSpec, Column]],
) -> tuple[TopicSpec, Column] | None:
    if not isinstance(name, str) or not name.strip():
        return None
    key = name.strip()
    return exact.get(key) or folded.get(key.casefold())


def _grounded_evidence(row: Mapping[str, object]) -> list[Mapping[str, object]]:
    """The quotes of a row except those marked as not grounded."""
    raw = row.get("quotes")
    if raw is None:
        raw = row.get("evidence")
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return []
    return [i for i in raw if isinstance(i, Mapping) and i.get("grounded") is not False]


def _condition_words(item: Mapping[str, object]) -> dict[int, tuple[str, str]]:
    """PARTLY-781: per condition number its text and the words of the quote that prove it, "" while
    it is open. Empty unless the numbers are 1, 2, 3 and so on: a lost answer is never taken for a
    proven one."""
    raw = item.get("conditions")
    out: dict[int, tuple[str, str]] = {}
    for entry in raw if isinstance(raw, list) else []:
        number = entry.get("condition") if isinstance(entry, Mapping) else None
        if number != len(out) + 1:
            return {}
        yes = str(entry.get("answer") or "").strip().casefold() == "yes"
        words = entry.get("words")
        found = words.strip() if yes and isinstance(words, str) else ""
        out[len(out) + 1] = (str(entry.get("text") or "").strip(), found)
    return out


def _proven_conditions(
    row: Mapping[str, object], evidence: Sequence[Mapping[str, object]], *, withheld: bool
) -> tuple[list[Mapping[str, object]], list[dict[str, object]], dict[str, object]]:
    """PARTLY-781: the quotes to show, the proof beside each and what they show of the cell's rule.

    At most ``MAX_QUOTES`` quotes; those that prove the most conditions stay, in the order of the
    row, and a withheld cell shows only quotes that prove one. "All conditions proven" is said of
    the cell only: it needs one quote that meets every condition, a cell that is neither withheld
    nor unclear and the verdict ``confirmed``; conditions met by different quotes do not prove the
    rule. A quote is never called proof: the rows do not tell whether the judge found it to be about
    this provider. Without a proven condition the quotes are the first ones and the last two parts
    are empty.
    """
    answers = [_condition_words(item) for item in evidence]
    texts = {n: text for a in reversed(answers) for n, (text, _words) in a.items()}
    numbers = range(1, len(texts) + 1)
    met = [[n for n in numbers if n in a and a[n][1]] for a in answers]
    most = max(map(len, met), default=0)
    if not most:
        return list(evidence[:MAX_QUOTES]), [], {}
    confirmed = str(row.get("support") or "").strip().casefold() == "confirmed"
    unclear = str(row.get("status") or "").strip().casefold() == "unclear"
    whole = most == len(numbers)

    chosen = [i for i in range(len(met)) if met[i] or not withheld]
    chosen = sorted(sorted(chosen, key=lambda i: -len(met[i]))[:MAX_QUOTES])
    proofs: list[dict[str, object]] = []
    for i in chosen:
        every = len(met[i]) == len(numbers)
        which = "every condition" if every else f"{len(met[i])} of {len(numbers)} conditions"
        listed = [{"n": n, "text": texts[n], "words": answers[i][n][1]} for n in met[i]]
        proofs.append({"proof": {"head": f"words for {which}", "met": listed}} if listed else {})

    shown = [evidence[i] for i in chosen]
    if whole and confirmed and not withheld and not unclear:
        note = (
            f"All conditions proven. {_ABOUT_PROVIDER}: at least one quote of this cell passed"
            " both, and this page does not show which."
        )
        return shown, proofs, {"state": "all", "note": note}
    parts = []
    if withheld:
        reason = str(row.get("withheld_reason") or "").strip().replace("_", " ") or "not published"
        parts.append(f"Held back ({reason}), not counted as filled.")
    still = [n for n in numbers if not any(n in m for m in met)]
    if not whole:
        parts.append("Some conditions proven.")
        if not still:
            parts.append("No single quote has words for every condition.")
    elif not confirmed:
        parts.append(
            "Every condition has words in one quote, but the judge did not confirm the cell, for"
            " example because the quote speaks of another organisation."
        )
    elif withheld:
        parts.append(
            "Every condition has words in one quote and the judge confirmed the cell; it is held"
            " back only for the reason given."
        )
    else:
        parts.append("Every condition has words in one quote, but the answer is unclear.")
    parts.append(f"{_ABOUT_PROVIDER}; this page does not show that answer.")
    if still:
        parts.append("Open: " + "; ".join(f"{n}. {texts[n]}" for n in still))
    return shown, proofs, {"state": "some", "note": " ".join(parts)}


def _normalize_quotes(evidence: Sequence[Mapping[str, object]]) -> list[dict[str, str]]:
    quotes: list[dict[str, str]] = []
    for item in evidence:
        url = safe_url(item.get("url") or item.get("source_url"))
        date = str(
            item.get("date")
            or item.get("retrieved")
            or item.get("retrieved_utc")
            or item.get("fetched_at")
            or item.get("snapshot_date")
            or ""
        ).strip()
        entry: dict[str, str] = {
            "quote": str(item.get("quote") or "").strip(),
            "url": url,
            "date": date,
        }
        tier = str(item.get("tier") or item.get("source_tier") or "").strip()
        if tier:
            entry["tier"] = tier
        quotes.append(entry)
    return quotes


def _first_href(quotes: Sequence[Mapping[str, str]], fallback: object = "") -> str:
    for q in quotes:
        url = safe_url(q.get("url"))
        if url:
            return url
    return safe_url(fallback)


def _normalize_operator_statement(entry: Mapping[str, object]) -> dict[str, str]:
    return {
        "verbatim": str(entry.get("verbatim") or entry.get("statement") or "").strip(),
        "date": str(entry.get("date") or "").strip(),
        "detail": str(entry.get("detail") or "").strip(),
        "receipt": str(entry.get("receipt") or "").strip(),
        "sha256": str(entry.get("sha256") or "").strip(),
    }


def _operator_record(row: Mapping[str, object]) -> tuple[dict[str, object], str]:
    """Build a ``review_site``-compatible operator detail record and its first verbatim text."""
    raw_statements = row.get("statements")
    statements: list[dict[str, str]] = []
    if isinstance(raw_statements, Sequence) and not isinstance(raw_statements, (str, bytes)):
        for item in raw_statements:
            if isinstance(item, Mapping):
                statements.append(_normalize_operator_statement(item))
    if not statements:
        statements.append(_normalize_operator_statement(row))

    record: dict[str, object] = {"statements": statements}
    if row.get("note"):
        record["note"] = str(row["note"]).strip()
    first_verbatim = next((s["verbatim"] for s in statements if s["verbatim"]), "")
    return record, first_verbatim


def _is_export_footer(row: Mapping[str, object]) -> bool:
    """Return True for a trailing ``landscape export --publish-gate`` summary footer."""
    return (
        "publish_summary" in row
        and "entity_id" not in row
        and "criterion_id" not in row
        and "topic" not in row
    )


def _has_origin_value(val: object) -> bool:
    if val is None or isinstance(val, bool):
        return False
    if isinstance(val, str):
        return bool(val.strip())
    if isinstance(val, int):
        return True
    return bool(val)


def _extract_origin(row: Mapping[str, object]) -> dict[object, object]:
    """Return ``origin`` metadata, backfilling missing keys from top-level export provenance."""
    raw_origin = row.get("origin")
    origin: dict[object, object] = dict(raw_origin) if isinstance(raw_origin, Mapping) else {}
    for dest, src in (
        ("model", "extractor_model"),
        ("rubric_version", "rubric_version"),
        ("assessed_at", "created_at"),
    ):
        if not _has_origin_value(origin.get(dest)):
            val = row.get(src)
            if isinstance(val, str) and val.strip():
                origin[dest] = val.strip()
    if not _has_origin_value(origin.get("run_id")):
        raw_run_id = row.get("run_id")
        if isinstance(raw_run_id, int) and not isinstance(raw_run_id, bool):
            origin["run_id"] = raw_run_id
        elif isinstance(raw_run_id, str) and raw_run_id.strip():
            origin["run_id"] = raw_run_id.strip()
    return origin


def _is_withheld(row: Mapping[str, object]) -> bool:
    """Return True if a gated export row is marked unverified or withheld."""
    publish = row.get("publish")
    if publish is False:
        return True
    if isinstance(publish, str) and publish.strip().casefold() in _WITHHELD_PUBLISH_VALUES:
        return True
    reason = row.get("withheld_reason")
    return isinstance(reason, str) and bool(reason.strip())


def rubric_topic_columns(
    topics: Sequence[TopicSpec],
    rows: Iterable[Mapping[str, object]],
    *,
    strict: bool = False,
    some_proven: bool = False,
) -> tuple[list[Column], dict[str, str]]:
    """Build topic :class:`Column` objects and ``group_labels`` from rubric assessment/export rows.

    Streams ``rows`` without materializing the full input sequence. Any row with
    ``publish`` equal to ``False`` or (case-insensitively) ``"unverified"`` /
    ``"withheld"``, or with a non-empty string ``withheld_reason``, is skipped
    fail-closed regardless of ``status``. Published or un-gated non-blank rows
    filter out evidence entries explicitly marked ``grounded=False`` and preserve
    non-empty ``support``, ``support_judge``, ``unit_reason``, and ``origin``
    metadata in ``cell.detail``.

    PARTLY-781: where the quotes carry answers per condition, the detail names the proven ones
    (:func:`_proven_conditions`). With ``some_proven`` a withheld row with at least one proven
    condition becomes a cell in the state ``SOME_PROVEN``, never in place of a published one.
    """
    columns, group_labels, exact, folded = _topic_lookup(topics)

    for row in rows:
        if _is_export_footer(row):
            continue
        eid = _parse_entity_id(row)
        topic_name = (
            row.get("criterion_id") if row.get("criterion_id") is not None else row.get("topic")
        )
        matched = _match_topic(topic_name, exact, folded)
        if matched is None:
            if strict:
                raise ValueError(f"unknown topic/criterion: {topic_name!r}")
            continue
        topic, col = matched

        withheld = _is_withheld(row)
        if withheld and not some_proven:
            continue

        raw_status = row.get("status")
        status = "" if withheld or raw_status is None else str(raw_status).strip()
        status_folded = status.casefold()
        if status_folded in _BLANK_STATUSES and not withheld:
            continue

        evidence, proofs, conditions = _proven_conditions(
            row, _grounded_evidence(row), withheld=withheld
        )
        if withheld and (
            not conditions or (eid in col.cells and col.cells[eid].state != SOME_PROVEN)
        ):
            continue

        parent_group = _is_parent_group(row)
        quotes = _normalize_quotes(evidence)
        href = _first_href(quotes, row.get("url"))

        if status_folded == "operator":
            op_text = str(row.get("text") or row.get("value") or "yes").strip() or "yes"
            op_record, first_verbatim = _operator_record(row)
            detail: dict[str, object] = {OPERATOR_DETAIL: op_record}
            if parent_group:
                detail["parent_group"] = True
            if topic.question:
                detail["question"] = topic.question
            title = first_verbatim or "operator statement"
            col.cells[eid] = Cell(op_text, title, href, OPERATOR, detail)
            continue

        basis = str(row.get("basis") or "stated").strip().casefold() or "stated"
        if withheld:
            cell_state = SOME_PROVEN
            cell_text = _SOME_PROVEN_TEXT
        elif status_folded == "unclear":
            cell_state = "unclear"
            cell_text = "unclear"
        else:
            cell_state = "inferred" if basis == "inferred" else "value"
            cell_text = status

        detail = {
            "status": status,
            "basis": basis,
            "quotes": [{**q, **p} for q, p in zip(quotes, proofs, strict=True)]
            if proofs
            else quotes,
        }
        if conditions:
            detail[CONDITIONS_DETAIL] = conditions
        if parent_group:
            detail["parent_group"] = True
        if topic.question:
            detail["question"] = topic.question
        if topic.rule:
            detail["rule"] = topic.rule
        if row.get("note"):
            detail["note"] = str(row["note"]).strip()
        raw_support = row.get("support")
        if isinstance(raw_support, str) and raw_support.strip():
            detail["support"] = raw_support.strip()
        raw_support_judge = row.get("support_judge")
        if isinstance(raw_support_judge, str) and raw_support_judge.strip():
            detail["support_judge"] = raw_support_judge.strip()
        raw_unit_reason = row.get("unit_reason")
        if isinstance(raw_unit_reason, str) and raw_unit_reason.strip():
            detail["unit_reason"] = raw_unit_reason.strip()
        origin = _extract_origin(row)
        if origin:
            detail["origin"] = origin

        title = (
            quotes[0]["quote"] if quotes and quotes[0]["quote"] else f"{topic.label}: {cell_text}"
        )
        col.cells[eid] = Cell(cell_text, title, href, cell_state, detail)

    return columns, group_labels


def _fill_quotes(row: Mapping[str, object]) -> list[dict[str, str]]:
    quotes: list[dict[str, str]] = []
    retrieved = str(row.get("retrieved") or row.get("retrieved_utc") or "").strip()
    primary_quote = str(row.get("quote") or "").strip()
    primary_url = safe_url(row.get("url"))
    if primary_quote or primary_url:
        quotes.append({"quote": primary_quote, "url": primary_url, "date": retrieved})
    second_quote = str(row.get("second_quote") or "").strip()
    second_url = safe_url(row.get("second_url"))
    if (second_quote or second_url) and len(quotes) < MAX_QUOTES:
        quotes.append({"quote": second_quote, "url": second_url, "date": retrieved})
    return quotes


def fill_jsonl_columns(
    topics: Sequence[TopicSpec],
    fill_rows: Iterable[Mapping[str, object]],
    *,
    unverified_note: str = _UNVERIFIED_LLM_NOTE,
    strict: bool = True,
) -> tuple[list[Column], list[Provider], dict[str, str]]:
    """Build topic :class:`Column` objects, :class:`Provider` list, and ``group_labels``
    from pre-read topic-fill JSONL rows.

    Streams ``fill_rows`` without materializing the full input sequence.
    """
    columns, group_labels, exact, folded = _topic_lookup(topics)
    providers_by_id: dict[int, Provider] = {}

    for row in fill_rows:
        eid = _parse_entity_id(row)
        raw_state = row.get("state")
        if not isinstance(raw_state, str) or raw_state.strip().casefold() not in _FILL_STATES:
            raise ValueError(f"invalid fill state for entity {eid}: {raw_state!r}")
        state_folded = raw_state.strip().casefold()

        matched = _match_topic(row.get("topic"), exact, folded)
        if matched is None:
            if strict:
                raise ValueError(f"unknown topic for entity {eid}: {row.get('topic')!r}")
            continue
        topic, col = matched

        provider_name = str(row.get("provider") or "").strip() or f"Entity {eid}"
        page = str(row.get("page") or "").strip()
        domain = str(row.get("domain") or "").strip()
        if eid not in providers_by_id:
            providers_by_id[eid] = Provider(
                entity_id=eid, name=provider_name, page=page, domain=domain
            )

        if state_folded == "nothing found":
            continue

        parent_group = _is_parent_group(row)

        if state_folded == "operator":
            op_record, first_verbatim = _operator_record(row)
            detail: dict[str, object] = {
                OPERATOR_DETAIL: op_record,
                "unverified_llm": False,
            }
            if parent_group:
                detail["parent_group"] = True
            if topic.question:
                detail["question"] = topic.question
            title = first_verbatim or "operator statement"
            col.cells[eid] = Cell("yes", title, safe_url(row.get("url")), OPERATOR, detail)
            continue

        quotes = _fill_quotes(row)
        href = _first_href(quotes)
        cell_state = "unclear" if state_folded == "unclear" else "value"
        cell_text = "unclear" if state_folded == "unclear" else "yes"

        detail = {
            "quotes": quotes,
            "unverified_llm": True,
            "note": unverified_note,
        }
        if parent_group:
            detail["parent_group"] = True
        if topic.question:
            detail["question"] = topic.question
        if topic.rule:
            detail["rule"] = topic.rule
        if row.get("pages_searched") is not None:
            detail["pages_searched"] = row["pages_searched"]
        if row.get("note"):
            detail["row_note"] = str(row["note"]).strip()

        title = (
            quotes[0]["quote"] if quotes and quotes[0]["quote"] else f"{topic.label}: {cell_text}"
        )
        col.cells[eid] = Cell(cell_text, title, href, cell_state, detail)

    providers = sorted(providers_by_id.values(), key=lambda p: (p.name.casefold(), p.entity_id))
    return columns, providers, group_labels


def partition_off_map(
    columns: Sequence[Column],
    *,
    move_keys: Collection[str],
    drop_keys: Collection[str] = (),
) -> tuple[list[Column], list[Column]]:
    """Partition ``columns`` into ``(kept_on_map, moved_to_entity_page)``, dropping ``drop_keys``.

    Preserves original column order. Raises :class:`ValueError` if ``move_keys`` and
    ``drop_keys`` overlap.
    """
    move_set = set(move_keys)
    drop_set = set(drop_keys)
    overlap = move_set & drop_set
    if overlap:
        raise ValueError(f"move_keys and drop_keys overlap: {', '.join(sorted(overlap))}")

    kept: list[Column] = []
    moved: list[Column] = []
    for col in columns:
        if col.key in drop_set:
            continue
        if col.key in move_set:
            moved.append(col)
        else:
            kept.append(col)
    return kept, moved
