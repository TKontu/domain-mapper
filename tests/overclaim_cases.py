"""Neutral over-claim error-case corpus (CV-02): seed for CV-07 conditioned-prompt regression.

Each case pairs a criterion with evidence that does not support it; ``auto_status`` is what an
unconditioned extractor tends to output and ``human_status`` is the correct label (silent or
lower). All text is synthetic and domain-neutral. Statuses use ids from ``STATUS_VALUES``.
"""

from __future__ import annotations

from dataclasses import dataclass

STATUS_VALUES: dict[str, float | None] = {
    "strong": 3.0,
    "partial": 2.0,
    "weak": 1.0,
    "silent": None,
}


@dataclass(frozen=True)
class OverclaimCase:
    case_id: str
    criterion: str
    evidence: str
    auto_status: str
    human_status: str


CASES: list[OverclaimCase] = [
    OverclaimCase(
        "standard_substitution",
        "The organisation complies with Standard Alpha.",
        "Our process follows Standard Beta, reviewed every year.",
        "strong",
        "silent",
    ),
    OverclaimCase(
        "unstated_certification_strength",
        "The organisation holds an independently audited certificate.",
        "We are certified.",
        "strong",
        "weak",
    ),
    OverclaimCase(
        "dispute_from_generic_faq",
        "The organisation publishes a formal dispute-handling procedure.",
        "FAQ: How do I contact you? Send us a message and we will reply soon.",
        "partial",
        "silent",
    ),
    OverclaimCase(
        "capability_from_marketing",
        "The organisation can deliver the service at large scale.",
        "We are the leading, most innovative team, trusted by everyone.",
        "strong",
        "silent",
    ),
]
