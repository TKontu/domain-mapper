"""TAX-696: assign new dossier items to the fixed labels of an existing taxonomy.

Pure helpers, no I/O. Services and sectors stay exactly those of the base taxonomy; only items the
base has neither labelled nor considered are asked, in batches of :data:`BATCH_ITEMS`. A batch is
two calls (TAX-699): one with the service labels and the items of kind 'service', one with the
sector labels and all its items. Each answer is validated mechanically and accepted or refused
on its own.

The output file is a taxonomy plus two keys that say what was asked:

* ``considered``: ids for which every call that concerns them was accepted;
* ``partly_considered`` ``{"services": [ids], "sectors": [ids]}``: the other ids, under the kind
  of call that was accepted. A later ``--extend`` asks them only the other kind.

A file without ``partly_considered`` has no half-asked items; without ``considered`` (files older
than TAX-696) its assigned ids are the considered ones.

Production caller: ``landscape capability-taxonomy --extend``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Final

from core.capability_map import (
    COUNT_GROUPS,
    TAXONOMY_SCHEMA,
    Item,
    TaxonomyError,
    _family_refs,
    _fold,
    _prompt_field,
    drop_ambiguous_services,
    item_refs,
    resolve_refs,
    validate_taxonomy,
)

EXTEND_PURPOSE: Final = "capability_extend"
EXTEND_PROMPT_VERSION: Final = "v2"  # PV-01: bump on any prompt-template change
# Items per batch, for both calls. TAX-698 (one call for both kinds, reasoning on): 200 items took
# 21,135 and 24,311 output tokens when accepted, and 5 of 7 batches were cut off at 28,000. TAX-699
# (one batch of 100, reasoning on): 15,578 and 15,209 per call, against a limit of 24,000. Not
# smaller, because below 50 assigned service items a single ambiguous one refuses the call.
BATCH_ITEMS: Final = 100

Groups = dict[str, dict[str, list[str]]]


@dataclass(frozen=True)
class Call:
    """One model call: the ``items`` of batch number ``batch`` to assign to labels of ``group``."""

    batch: int
    group: str
    items: Sequence[Item]


@dataclass
class Extension:
    """Fixed labels with the assignments so far, and the items still to ask."""

    groups: Groups
    done: dict[str, set[str]]  # group -> ids with an accepted answer of that kind
    left_out: int  # ids of the base that are not among the items
    ask: list[Item] = field(default_factory=list)  # at the start: items missing an answer

    def missing(self, group: str, item: Item) -> bool:
        """Whether a ``group`` call concerns ``item`` and has no accepted answer for it yet.

        The service call concerns items of kind 'service' only; a group without labels concerns
        none, as nothing could be assigned.
        """
        if not self.groups[group] or (group == "services" and item.kind != "service"):
            return False
        return item.id not in self.done[group]

    def considered(self, item: Item) -> bool:
        """Whether every call that concerns ``item`` was accepted."""
        return not any(self.missing(g, item) for g in COUNT_GROUPS)

    def partly(self, items: Sequence[Item]) -> dict[str, list[str]]:
        """Ids with an accepted answer of one kind while the other is missing, by that kind."""
        half = [i for i in items if not self.considered(i)]
        return {g: [i.id for i in half if i.id in self.done[g]] for g in COUNT_GROUPS}

    def add(self, call: Call, assigned: Mapping[str, Sequence[str]]) -> None:
        """Take over the checked answer of one call."""
        for label, ids in assigned.items():
            self.groups[call.group][label].extend(ids)
        self.done[call.group].update(i.id for i in call.items)


def _ids(raw: object, name: str) -> list[str]:
    if not isinstance(raw, list) or not all(isinstance(i, str) for i in raw):
        raise TaxonomyError(f"{name}: not a list of strings")
    return raw


def _base_groups(base: Mapping[str, object]) -> Groups:
    out: Groups = {}
    for group in COUNT_GROUPS:
        raw = base.get(group)
        if not isinstance(raw, dict):
            raise TaxonomyError(f"{group}: not a mapping of labels")
        if not all(_fold(label) for label in raw) or len({_fold(x) for x in raw}) != len(raw):
            raise TaxonomyError(f"{group}: empty or duplicate label")
        out[group] = {label: _ids(ids, f"{group} {label!r}") for label, ids in raw.items()}
    if not any(out.values()):
        raise TaxonomyError("no labels")
    return out


def _check_families(base: Mapping[str, object]) -> None:
    families = base.get("families", {})
    if not isinstance(families, dict):
        raise TaxonomyError("families: not a mapping")
    for name, members in families.items():
        if not isinstance(members, dict):
            raise TaxonomyError(f"families {name!r}: not a mapping")
        for group, labels in members.items():
            _ids(labels, f"families {name!r} {group}")


def _partly(base: Mapping[str, object]) -> dict[str, set[str]]:
    raw = base.get("partly_considered", {})
    if not isinstance(raw, dict) or not set(raw) <= set(COUNT_GROUPS):
        raise TaxonomyError("partly_considered: not a mapping of services and sectors")
    return {g: set(_ids(raw.get(g, []), f"partly_considered {g}")) for g in COUNT_GROUPS}


def start_extension(base: object, items: Sequence[Item]) -> Extension:
    """Labels and kept assignments of ``base`` for ``items``; :class:`TaxonomyError` if malformed.

    An id in ``considered`` has every answer it needs, and so has an assigned id that
    ``partly_considered`` does not list; a listed one has only the answers of the kinds that list
    it. So a ``base`` without those keys (older file) has only its assigned items considered.
    """
    if not isinstance(base, Mapping):
        raise TaxonomyError("not a taxonomy object")
    groups = _base_groups(base)
    _check_families(base)
    known = {i.id for i in items}
    partly = _partly(base)
    assigned = {g: {i for ids in groups[g].values() for i in ids} for g in COUNT_GROUPS}
    full = set().union(*assigned.values()) - set().union(*partly.values())
    full.update(_ids(base.get("considered", []), "considered"))
    done = {g: full | partly[g] | assigned[g] for g in COUNT_GROUPS}
    kept: Groups = {
        group: {label: [i for i in ids if i in known] for label, ids in labels.items()}
        for group, labels in groups.items()
    }
    validate_taxonomy(  # the rules capability-map applies: item kinds, one service per item
        {g: [{"label": k, "item_ids": v} for k, v in kept[g].items()] for g in COUNT_GROUPS}, items
    )
    ext = Extension(
        groups=kept,
        done={g: ids & known for g, ids in done.items()},
        left_out=len(set().union(*done.values()) - known),
    )
    ext.ask = [i for i in items if not ext.considered(i)]
    return ext


def batches(items: Sequence[Item]) -> list[Sequence[Item]]:
    """``items`` in order, at most :data:`BATCH_ITEMS` per batch."""
    return [items[k : k + BATCH_ITEMS] for k in range(0, len(items), BATCH_ITEMS)]


def plan_calls(ext: Extension) -> list[Call]:
    """The calls still needed, batch by batch: first the service call, then the sector call.

    Each lists only the items of the batch that concern it and have no accepted answer of its
    kind, so a batch may need one call only.
    """
    out: list[Call] = []
    for n, batch in enumerate(batches(ext.ask), start=1):
        for group in COUNT_GROUPS:
            items = [i for i in batch if ext.missing(group, i)]
            if items:
                out.append(Call(n, group, items))
    return out


_TASK: Final = {
    "services": (
        "assign each statement to the one service label that fits it, or to none when no label"
        " fits. A statement id may appear under one label only."
    ),
    "sectors": (
        "assign a statement of any kind to every sector label that its text names explicitly; it"
        " may support several sectors. Do not infer a sector."
    ),
}


def extend_prompt(
    group: str, labels: Mapping[str, Mapping[str, object]], items: Sequence[Item]
) -> str:
    """One prompt asking to assign ``items`` to the fixed labels of ``group``, under short refs."""
    refs = _family_refs({group: labels[group]})
    kind, prefix = group[:-1], next(iter(refs))[0]
    lines = [f"{ref} | {kind} | {_prompt_field(label)}" for ref, (_, label) in refs.items()] + [
        f"{ref} | {_prompt_field(i.kind)} | {_prompt_field(i.text)}"
        for ref, i in zip(item_refs(items), items, strict=True)
    ]
    return (
        "You assign verified statements about providers to a fixed buyer-facing taxonomy.\n"
        f"Below are first the fixed {kind} labels, one per line: label id ({prefix}..) | {kind} |"
        " label; then the statements, one per line: statement id (n..) | kind | text.\n"
        f"Task: {_TASK[group]}\n"
        "Use only the label ids and statement ids below; do not propose, rename or merge labels."
        " Leave out labels without statements.\n"
        f'Return JSON {{"{group}":[{{"label":"{prefix}1","item_ids":["n1"]}}]}}.\n\n'
        + "\n".join(lines)
    )


def call_schema(group: str) -> dict[str, object]:
    """Answer schema of one call: the ``group`` part of the taxonomy schema."""
    props = TAXONOMY_SCHEMA["properties"]
    assert isinstance(props, Mapping)
    return {"type": "object", "properties": {group: props[group]}, "required": [group]}


def check_call(
    group: str, answer: object, labels: Mapping[str, Mapping[str, object]], items: Sequence[Item]
) -> tuple[dict[str, list[str]], int]:
    """Assignments of one answer by base label, and its ambiguous service items (left without a
    service label).

    Raises :class:`TaxonomyError` for a missing ``group``, an item or label ref that the call did
    not list, or too many service items under several services. Other groups are not read.
    """
    if not isinstance(answer, Mapping):
        raise TaxonomyError("response is not an object")
    if group not in answer:
        raise TaxonomyError(f"{group}: missing in the response")
    only = {**dict.fromkeys(COUNT_GROUPS, []), group: answer[group]}
    cleaned, ambiguous = drop_ambiguous_services(resolve_refs(only, items), items)
    by_ref = validate_taxonomy(cleaned, items)[group]
    refs = _family_refs({group: labels[group]})
    assert isinstance(cleaned, Mapping)  # validate_taxonomy refused anything else
    for entry in cleaned[group]:  # the raw entries: validation folds case and drops empty ones
        ref = str(entry["label"]).strip()
        if ref not in refs:
            raise TaxonomyError(f"{group}: unknown label id {ref[:40]!r}")
    return {refs[r][1]: ids for r, ids in by_ref.items()}, ambiguous


def rejected_record(
    call: Call, answer: object, ext: Extension, *, model: str, usd: float, reasoning: str | None
) -> dict[str, object]:
    """What is saved of a refused answer, enough for :func:`rejected_call` to check it again."""
    return {
        "extend_prompt_version": EXTEND_PROMPT_VERSION,
        "call": call.group,
        "model": model,
        "reasoning": reasoning,
        "usd": usd,  # already counted by the run that paid it
        "labels": list(ext.groups[call.group]),  # label refs number these
        "item_ids": [i.id for i in call.items],  # statement refs number these
        "answer": answer,
    }


def rejected_call(raw: object, ext: Extension, items: Sequence[Item]) -> Call:
    """The call that a saved refused answer belongs to; :class:`TaxonomyError` if it does not fit
    the labels of ``ext``, the ``items`` or what is still missing."""
    if not isinstance(raw, Mapping) or "answer" not in raw or raw.get("call") not in COUNT_GROUPS:
        raise TaxonomyError("not a saved --extend answer")
    if raw.get("extend_prompt_version") != EXTEND_PROMPT_VERSION:
        raise TaxonomyError(f"prompt version is not {EXTEND_PROMPT_VERSION}")
    group = str(raw["call"])
    if not isinstance(raw.get("model"), str):
        raise TaxonomyError("model is missing or malformed")
    if raw.get("labels") != list(ext.groups[group]):
        raise TaxonomyError(f"answer was given for other {group} labels than those of --extend")
    ids = _ids(raw.get("item_ids"), "item_ids")
    if not ids or len(set(ids)) != len(ids):
        raise TaxonomyError("item_ids: empty or duplicate")
    by_id = {i.id: i for i in items}
    if any(i not in by_id for i in ids):
        raise TaxonomyError("answer was given for items that are not in --items")
    asked = [by_id[i] for i in ids]
    if not all(ext.missing(group, i) for i in asked):
        raise TaxonomyError(f"--extend already has a {group} answer for some of these items")
    return Call(0, group, asked)
