"""Capture-recapture recall estimate per segment x country (RC-01).

Treats each discovery channel as an independent capture occasion over stored ``candidate`` rows
(ARCHITECTURE.md §1 Discover, §5). Per stratum ``(segment_hint, country_hint)`` (NULL -> ``"*"``)
and per channel pair, the Chapman estimator gives the population size
``N = (n1+1)(n2+1)/(m+1) - 1`` with variance
``(n1+1)(n2+1)(n1-m)(n2-m) / ((m+1)^2 (m+2))``; recall is distinct observed domains in the
stratum (all channels) over ``N``, so with three or more channels it can exceed 1.
``pair_recall`` is the pair's own union ``|A u B| = n1 + n2 - m`` over ``N``; it is always <= 1
because ``(n1+1)(n2+1) >= (m+1)(n1+n2-m+1)``. ``m == 0`` gives no estimate (reason
``"no overlap"``; ``recall`` and ``pair_recall`` are None).

Pooled stratum (SA-04, planner rule R565 from docs/runs/SA-01.md F-02): alongside the per-hint
strata, one extra stratum :data:`POOLED` ignores hints and counts every candidate, so channels whose
candidates carry no hints (e.g. ``search``, all in ``("*", "*")``) still pair with hinted channels.
It is emitted last and flagged ``pooled=True``; its label uses angle brackets so it cannot be read
as ``"*"``, and the flag disambiguates even if a raw hint ever equalled the label. Per-hint strata
and their figures are unchanged.

Assumptions (not modelled): independent channels, closed population, no capture heterogeneity.

Scale: :func:`iter_candidate_observations` streams in id-keyed batches (<= 1000 rows);
:func:`recapture_estimates` holds only distinct domain sets per stratum x channel, plus one
pooled set per channel.
Key (RC-01 residual from docs/runs/RC-636.md): by default overlap is counted on the normalised
domain. With ``key="entity"`` the observation key is ``Candidate.resolved_entity_id`` (as a
string), so one entity reached through different hosts counts as a recapture; candidates with no
resolved entity are skipped and counted in ``stats["skipped"]``.
Production caller: ``landscape recall-estimate``.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from itertools import combinations

import sqlalchemy as sa
from sqlalchemy import Engine

from core.candidate_store import Candidate
from core.resolve import normalize_domain

MAX_BATCH = 1000
KEYS = ("domain", "entity")
ANY = "*"
POOLED = ("<all>", "<all>")

Stratum = tuple[str, str]
Observation = tuple[str, str, Stratum]


@dataclass(frozen=True, slots=True)
class PairEstimate:
    channel_a: str
    channel_b: str
    n1: int
    n2: int
    m: int
    estimate: float | None
    variance: float | None
    recall: float | None
    reason: str | None
    pair_recall: float | None = None


@dataclass(frozen=True, slots=True)
class StratumEstimate:
    stratum: Stratum
    observed: int
    by_channel: Mapping[str, int]
    pairs: tuple[PairEstimate, ...]
    pooled: bool = False


def chapman(n1: int, n2: int, m: int) -> tuple[float, float]:
    """Return the Chapman estimate and its variance for capture counts ``n1``, ``n2``, ``m``."""
    est = (n1 + 1) * (n2 + 1) / (m + 1) - 1
    var = (n1 + 1) * (n2 + 1) * (n1 - m) * (n2 - m) / ((m + 1) ** 2 * (m + 2))
    return est, var


def _stratum_estimate(stratum: Stratum, per: dict[str, set[str]], pooled: bool) -> StratumEstimate:
    observed = len(set().union(*per.values()))
    pairs = []
    for a, b in combinations(sorted(per), 2):
        n1, n2, m = len(per[a]), len(per[b]), len(per[a] & per[b])
        if m == 0:
            pairs.append(PairEstimate(a, b, n1, n2, m, None, None, None, "no overlap"))
            continue
        est, var = chapman(n1, n2, m)
        union = n1 + n2 - m
        pairs.append(PairEstimate(a, b, n1, n2, m, est, var, observed / est, None, union / est))
    return StratumEstimate(
        stratum=stratum,
        observed=observed,
        by_channel={ch: len(d) for ch, d in sorted(per.items())},
        pairs=tuple(pairs),
        pooled=pooled,
    )


def recapture_estimates(observations: Iterable[Observation]) -> list[StratumEstimate]:
    """Estimate per stratum from ``(domain, channel, stratum)``; strata and pairs sorted.

    The hint-ignoring :data:`POOLED` stratum follows the sorted per-hint strata when any
    observation exists.
    """
    sets: dict[Stratum, dict[str, set[str]]] = {}
    pooled: dict[str, set[str]] = {}
    for domain, channel, stratum in observations:
        sets.setdefault(stratum, {}).setdefault(channel, set()).add(domain)
        pooled.setdefault(channel, set()).add(domain)
    out = [_stratum_estimate(st, sets[st], False) for st in sorted(sets)]
    if pooled:
        out.append(_stratum_estimate(POOLED, pooled, True))
    return out


def iter_candidate_observations(
    engine: Engine,
    batch_size: int = MAX_BATCH,
    key: str = "domain",
    stats: dict[str, int] | None = None,
) -> Iterator[Observation]:
    """Yield ``(key, channel, (segment, country))`` per candidate.

    ``key="domain"``: normalised domain, bad URLs skipped silently. ``key="entity"``:
    ``resolved_entity_id`` as a string; unresolved candidates skipped and counted in
    ``stats["skipped"]`` when ``stats`` is given.
    """
    if not 1 <= batch_size <= MAX_BATCH:
        raise ValueError(f"batch_size must be in 1..{MAX_BATCH}")
    if key not in KEYS:
        raise ValueError(f"key must be one of {KEYS}")
    if stats is not None and key == "entity":
        stats.setdefault("skipped", 0)
    last_id = 0
    while True:
        stmt = (
            sa.select(
                Candidate.id,
                Candidate.url,
                Candidate.channel,
                Candidate.segment_hint,
                Candidate.country_hint,
                Candidate.resolved_entity_id,
            )
            .where(Candidate.id > last_id)
            .order_by(Candidate.id)
            .limit(batch_size)
        )
        with engine.connect() as conn:
            batch = conn.execute(stmt).all()
        if not batch:
            return
        for _, url, channel, segment, country, entity_id in batch:
            stratum = (segment or ANY, country or ANY)
            if key == "entity":
                if entity_id is None:
                    if stats is not None:
                        stats["skipped"] += 1
                    continue
                yield str(entity_id), channel, stratum
                continue
            domain = normalize_domain(url)
            if domain is not None:
                yield domain, channel, stratum
        last_id = batch[-1][0]
