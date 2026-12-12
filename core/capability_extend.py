"""TAX-696: assign new dossier items to the fixed labels of an existing taxonomy.

Pure helpers, no I/O. Services and sectors stay exactly those of the base taxonomy; only items the
base has neither labelled nor considered are asked, in batches of :data:`BATCH_ITEMS`. Each batch
answer is validated mechanically and accepted or refused as a whole.

Production caller: ``landscape capability-taxonomy --extend``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final

from core.capability_map import (
    COUNT_GROUPS,
    Item,
    TaxonomyError,
    _family_refs,
    _fold,
    _prompt_field,
    drop_ambiguous_services,
    drop_wrong_kind_services,
    item_refs,
    resolve_refs,
    validate_taxonomy,
)

EXTEND_PURPOSE: Final = "capability_extend"
EXTEND_PROMPT_VERSION: Final = "v1"  # PV-01: bump on any prompt-template change
BATCH_ITEMS: Final = 200  # items per model call

Groups = dict[str, dict[str, list[str]]]


@dataclass
class Extension:
    """Fixed labels with the assignments so far, and the items still to ask."""

    groups: Groups
    considered: set[str]
    ask: list[Item]
    left_out: int  # ids of the base that are not among the items

    def add(self, batch: Sequence[Item], assigned: Groups) -> None:
        """Take over the checked answer of one batch."""
        for group, labels in assigned.items():
            for label, ids in labels.items():
                self.groups[group][label].extend(ids)
        self.considered.update(i.id for i in batch)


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


def start_extension(base: object, items: Sequence[Item]) -> Extension:
    """Labels and kept assignments of ``base`` for ``items``; :class:`TaxonomyError` if malformed.

    A ``base`` without ``considered`` (older file) has only its assigned items considered.
    """
    if not isinstance(base, Mapping):
        raise TaxonomyError("not a taxonomy object")
    groups = _base_groups(base)
    _check_families(base)
    known = {i.id for i in items}
    seen = {i for labels in groups.values() for ids in labels.values() for i in ids}
    seen.update(_ids(base.get("considered", []), "considered"))
    kept: Groups = {
        group: {label: [i for i in ids if i in known] for label, ids in labels.items()}
        for group, labels in groups.items()
    }
    validate_taxonomy(  # the rules capability-map applies: item kinds, one service per item
        {g: [{"label": k, "item_ids": v} for k, v in kept[g].items()] for g in COUNT_GROUPS}, items
    )
    return Extension(
        groups=kept,
        considered=seen & known,
        ask=[i for i in items if i.id not in seen],
        left_out=len(seen - known),
    )


def batches(items: Sequence[Item]) -> list[Sequence[Item]]:
    """``items`` in order, at most :data:`BATCH_ITEMS` per batch."""
    return [items[k : k + BATCH_ITEMS] for k in range(0, len(items), BATCH_ITEMS)]


def extend_prompt(labels: Mapping[str, Mapping[str, object]], items: Sequence[Item]) -> str:
    """One prompt asking to assign ``items`` to the fixed ``labels``, both under short refs."""
    lines = [
        f"{ref} | {group[:-1]} | {_prompt_field(label)}"
        for ref, (group, label) in _family_refs(labels).items()
    ] + [
        f"{ref} | {_prompt_field(i.kind)} | {_prompt_field(i.text)}"
        for ref, i in zip(item_refs(items), items, strict=True)
    ]
    return (
        "You assign verified statements about providers to a fixed buyer-facing taxonomy.\n"
        "Below are first the fixed labels, one per line: label id (s.. for a service, c.. for a"
        " sector) | service or sector | label; then the statements, one per line: statement id"
        " (n..) | kind | text.\n"
        "1. services: assign each statement of kind 'service' to the one service label that fits"
        " it, or to none when no label fits. Never assign a statement of another kind to a"
        " service.\n"
        "2. sectors: assign a statement of any kind to every sector label that its text names"
        " explicitly; it may support several sectors. Do not infer a sector.\n"
        "Use only the label ids and statement ids below; do not propose, rename or merge labels."
        " Leave out labels without statements.\n"
        'Return JSON {"services":[{"label":"s1","item_ids":["n1"]}],'
        '"sectors":[{"label":"c1","item_ids":["n1"]}]}.\n\n' + "\n".join(lines)
    )


def check_batch(
    answer: object, labels: Mapping[str, Mapping[str, object]], batch: Sequence[Item]
) -> tuple[Groups, int, int]:
    """Assignments of one batch answer by base label, its dropped wrong-kind references and its
    ambiguous service items (left without a service label).

    Raises :class:`TaxonomyError` for an unknown item or label ref, too many service items under
    several services, or too many service references to items of another kind.
    """
    cleaned, dropped = drop_wrong_kind_services(resolve_refs(answer, batch), batch)
    cleaned, ambiguous = drop_ambiguous_services(cleaned, batch)
    by_ref = validate_taxonomy(cleaned, batch)
    refs = _family_refs(labels)
    assert isinstance(cleaned, Mapping)  # validate_taxonomy refused anything else
    for group in COUNT_GROUPS:  # the raw entries: validation folds case and drops empty ones
        for entry in cleaned.get(group) or []:
            ref = str(entry["label"]).strip()
            if refs.get(ref, ("", ""))[0] != group:
                raise TaxonomyError(f"{group}: unknown label id {ref[:40]!r}")
    groups = {g: {refs[r][1]: ids for r, ids in by_ref[g].items()} for g in COUNT_GROUPS}
    return groups, dropped, ambiguous
