import pytest

from eval.metrics import (
    contains,
    mean,
    ndcg_at_k,
    precision_at_k,
    recall_at_k,
    reciprocal_rank,
    token_f1,
)
from eval.run import _negate, _swap_number


def test_ranking_metrics():
    relevant = [False, True, True]
    assert precision_at_k(relevant, 5) == pytest.approx(0.4)
    assert reciprocal_rank(relevant) == 0.5
    assert reciprocal_rank([False]) == 0
    found = [set(), {0}, {0}, {1}]
    assert recall_at_k(found, 2, 3) == 0.5
    assert recall_at_k(found, 2, 4) == 1


def test_ndcg_is_one_only_for_the_ideal_order_and_ignores_repeats():
    assert ndcg_at_k([{0}, {1}], 2, 10) == pytest.approx(1)
    assert ndcg_at_k([{0}, {0}], 2, 10) < 1
    assert ndcg_at_k([set(), {0}], 1, 10) == pytest.approx(0.6309, abs=1e-3)


def test_text_matching_respects_word_boundaries():
    assert contains("within 30 (thirty)  days", "30 thirty days")
    assert not contains("within 130 days", "30 days")
    assert token_f1("a b c", "a b c")["f1"] == 1
    assert token_f1("a b", "c d")["f1"] == 0
    assert mean([]) is None


def test_corruptions_change_the_fact():
    assert _swap_number("The bank shall reply within 30 days.") == "The bank shall reply within 37 days."
    assert _negate("The bank shall not charge.") == "The bank shall charge."
    assert _negate("The bank shall refund.") == "The bank shall not refund."
    assert _swap_number("No figures here") is None
