from core.eval_metrics import OVERALL, compute_metrics
from tests.overclaim_cases import CASES, STATUS_VALUES


def test_four_cases_with_unique_ids() -> None:
    assert len(CASES) == 4
    assert len({c.case_id for c in CASES}) == 4


def test_each_case_counts_as_overclaim() -> None:
    for case in CASES:
        rows = compute_metrics(
            [(case.case_id, case.auto_status, case.human_status)], values=STATUS_VALUES
        )
        assert rows[0].over_claim_rate == 1.0, case.case_id


def test_overall_overclaim_count_is_four() -> None:
    rows = compute_metrics(
        [(c.case_id, c.auto_status, c.human_status) for c in CASES], values=STATUS_VALUES
    )
    overall = next(r for r in rows if r.criterion_id == OVERALL)
    assert overall.over_claim_rate is not None
    assert round(overall.over_claim_rate * overall.n) == 4
