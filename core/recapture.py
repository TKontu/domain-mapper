"""Capture-recapture recall estimate per segment x country (RC-01).

Treats each discovery channel as an independent capture occasion over stored ``candidate`` rows
(ARCHITECTURE.md §1 Discover, §5). Per stratum ``(segment_hint, country_hint)`` (NULL -> ``"*"``)
and per channel pair, the Chapman estimator gives the population size
``N = (n1+1)(n2+1)/(m+1) - 1`` with variance
``(n1+1)(n2+1)(n1-m)(n2-m) / ((m+1)^2 (m+2))``; recall is distinct observed domains in the
stratum (all channels) over ``N``. ``m == 0`` gives no estimate (reason ``"no overlap"``).

Assumptions (not modelled): independent channels, closed population, no capture heterogeneity.

Scale: :func:`iter_candidate_observations` streams in id-keyed batches (<= 1000 rows);
:func:`recapture_estimates` holds only distinct domain sets per stratum x channel.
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
ANY = "*"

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


@dataclass(frozen=True, slots=True)
class StratumEstimate:
    stratum: Stratum
    observed: int
    by_channel: Mapping[str, int]
    pairs: tuple[PairEstimate, ...]


def chapman(n1: int, n2: int, m: int) -> tuple[float, float]:
    """Return the Chapman estimate and its variance for capture counts ``n1``, ``n2``, ``m``."""
    est = (n1 + 1) * (n2 + 1) / (m + 1) - 1
    var = (n1 + 1) * (n2 + 1) * (n1 - m) * (n2 - m) / ((m + 1) ** 2 * (m + 2))
    return est, var


def recapture_estimates(observations: Iterable[Observation]) -> list[StratumEstimate]:
    """Estimate per stratum from ``(domain, channel, stratum)``; strata and pairs sorted."""
    sets: dict[Stratum, dict[str, set[str]]] = {}
    for domain, channel, stratum in observations:
        sets.setdefault(stratum, {}).setdefault(channel, set()).add(domain)
    out: list[StratumEstimate] = []
    for stratum in sorted(sets):
        per = sets[stratum]
        observed = len(set().union(*per.values()))
        pairs = []
        for a, b in combinations(sorted(per), 2):
            n1, n2, m = len(per[a]), len(per[b]), len(per[a] & per[b])
            if m == 0:
                pairs.append(PairEstimate(a, b, n1, n2, m, None, None, None, "no overlap"))
                continue
            est, var = chapman(n1, n2, m)
            pairs.append(PairEstimate(a, b, n1, n2, m, est, var, observed / est, None))
        out.append(
            StratumEstimate(
                stratum=stratum,
                observed=observed,
                by_channel={ch: len(d) for ch, d in sorted(per.items())},
                pairs=tuple(pairs),
            )
        )
    return out


def iter_candidate_observations(
    engine: Engine, batch_size: int = MAX_BATCH
) -> Iterator[Observation]:
    """Yield ``(domain, channel, (segment, country))`` per candidate; bad URLs skipped."""
    if not 1 <= batch_size <= MAX_BATCH:
        raise ValueError(f"batch_size must be in 1..{MAX_BATCH}")
    last_id = 0
    while True:
        stmt = (
            sa.select(
                Candidate.id,
                Candidate.url,
                Candidate.channel,
                Candidate.segment_hint,
                Candidate.country_hint,
            )
            .where(Candidate.id > last_id)
            .order_by(Candidate.id)
            .limit(batch_size)
        )
        with engine.connect() as conn:
            batch = conn.execute(stmt).all()
        if not batch:
            return
        for _, url, channel, segment, country in batch:
            domain = normalize_domain(url)
            if domain is not None:
                yield domain, channel, (segment or ANY, country or ANY)
        last_id = batch[-1][0]
