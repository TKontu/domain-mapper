"""Per-criterion evaluation metrics for auto vs. human status labels (EV-01, CV-02).

Implements the metrics of ARCHITECTURE.md §7 over status ids from §3.2: n, accuracy,
unweighted Cohen's kappa, silent-rate (share of auto labels that are ``silent``) and
false-"strong" rate (share of pairs where auto is the top status but human is not).

CV-02 abstention fields (only when :func:`compute_metrics` gets ``values``):
over-claim rate, miss rate and correct-abstention share; ``None`` otherwise. Beside the rates
(RD-00 stage 2) the raw over-claim and miss counts and a one-sided 95% upper bound on each
error rate (:func:`error_upper_bound`: the rule of three, 3/n, at zero errors).

The input iterable is consumed once; memory is O(criteria x statuses) counts, never the
whole list.

Kappa convention: when expected agreement is 1 (every label is one class), kappa is
undefined in the textbook formula; we return 1.0 if observed agreement is also 1, else 0.0.
Empty groups yield ``n=0`` and ``None`` for every metric.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from math import comb

OVERALL = "__overall__"
NA_STATUS = "na"


@dataclass(frozen=True)
class CriterionMetrics:
    criterion_id: str
    n: int
    accuracy: float | None
    kappa: float | None
    silent_rate: float | None
    false_strong_rate: float | None
    over_claim_rate: float | None = None
    miss_rate: float | None = None
    correct_abstention_share: float | None = None
    over_claim_count: int | None = None
    miss_count: int | None = None
    over_claim_upper: float | None = None
    miss_upper: float | None = None


def error_upper_bound(errors: int, n: int, *, alpha: float = 0.05) -> float | None:
    """One-sided upper confidence bound on an error rate from ``errors`` in ``n`` (``None`` at n=0).

    Zero errors use the rule of three, ``min(1, 3/n)`` (about 95%). Otherwise the exact
    (Clopper-Pearson) bound: the rate p with P(X <= errors | n, p) = ``alpha``, by bisection.
    """
    if n < 0 or errors < 0 or errors > n:
        raise ValueError(f"need 0 <= errors <= n, got errors={errors} n={n}")
    if n == 0:
        return None
    if errors == 0:
        return min(1.0, 3.0 / n)
    if errors == n:
        return 1.0

    def cdf(p: float) -> float:
        return sum(comb(n, k) * p**k * (1 - p) ** (n - k) for k in range(errors + 1))

    lo, hi = errors / n, 1.0
    for _ in range(60):
        mid = (lo + hi) / 2
        if cdf(mid) > alpha:
            lo = mid
        else:
            hi = mid
    return hi


@dataclass
class _Counts:
    n: int = 0
    agree: int = 0
    silent: int = 0
    false_strong: int = 0
    over_claim: int = 0
    miss: int = 0
    both_silent: int = 0
    auto: Counter[str] = field(default_factory=Counter)
    human: Counter[str] = field(default_factory=Counter)

    def add(
        self,
        auto: str,
        human: str,
        top_status: str,
        silent_status: str,
        values: Mapping[str, float | None] | None = None,
    ) -> None:
        self.n += 1
        self.agree += auto == human
        self.silent += auto == silent_status
        self.false_strong += auto == top_status and human != top_status
        self.auto[auto] += 1
        self.human[human] += 1
        if values is None:
            return
        human_silent = human == silent_status
        if auto == silent_status:
            # Ruling 2026-11-30 (cv10-na): a reference ``na`` is no positive claim, so an
            # auto ``silent`` against it is a correct abstention, not a miss.
            abstains = human_silent or human == NA_STATUS
            self.miss += not abstains
            self.both_silent += abstains
        else:
            va, vh = values.get(auto), values.get(human)
            higher = va is not None and vh is not None and va > vh
            self.over_claim += human_silent or higher

    def finish(self, criterion_id: str, abstention: bool = False) -> CriterionMetrics:
        if self.n == 0:
            return CriterionMetrics(criterion_id, 0, None, None, None, None)
        n = self.n
        p_o = self.agree / n
        p_e = sum(self.auto[k] * self.human[k] for k in self.auto) / (n * n)
        if p_e >= 1.0:
            kappa = 1.0 if p_o >= 1.0 else 0.0
        else:
            kappa = (p_o - p_e) / (1.0 - p_e)
        row = CriterionMetrics(criterion_id, n, p_o, kappa, self.silent / n, self.false_strong / n)
        if not abstention:
            return row
        share = self.both_silent / self.silent if self.silent else None
        return CriterionMetrics(
            criterion_id,
            n,
            p_o,
            kappa,
            self.silent / n,
            self.false_strong / n,
            self.over_claim / n,
            self.miss / n,
            share,
            self.over_claim,
            self.miss,
            error_upper_bound(self.over_claim, n),
            error_upper_bound(self.miss, n),
        )


def compute_metrics(
    pairs: Iterable[tuple[str, str, str]],
    *,
    top_status: str = "strong",
    silent_status: str = "silent",
    values: Mapping[str, float | None] | None = None,
) -> list[CriterionMetrics]:
    """Compute metrics from ``(criterion_id, auto_status, human_status)`` triples.

    With ``values`` (status id -> status_scale value; silent/na map to ``None``) the CV-02
    fields are filled: ``over_claim_rate`` = auto non-silent and (human silent or
    value(auto) > value(human)) over n; ``miss_rate`` = auto silent and human a positive
    status (neither silent nor ``na``) over n; ``correct_abstention_share`` = auto silent with
    human silent or ``na`` / auto silent (``None`` if no auto silent).
    ``over_claim_count``/``miss_count`` are the raw numerators and ``over_claim_upper``/
    ``miss_upper`` their :func:`error_upper_bound` over n.
    A comparison involving a ``None`` value is not an over-claim. Without ``values`` the
    fields stay ``None``.

    Returns one row per criterion sorted by id, followed by an ``OVERALL`` row.
    """
    groups: dict[str, _Counts] = {}
    overall = _Counts()
    for criterion_id, auto, human in pairs:
        group = groups.setdefault(criterion_id, _Counts())
        group.add(auto, human, top_status, silent_status, values)
        overall.add(auto, human, top_status, silent_status, values)
    on = values is not None
    rows = [groups[c].finish(c, on) for c in sorted(groups)]
    rows.append(overall.finish(OVERALL, on))
    return rows
