"""Additional generated reports against the unchanged review assertion."""

import pytest

from tests import test_p0113_review


@pytest.mark.parametrize("seed", (11320261203, 11320261204, 11320261205,
                                  11320261206, 11320261207))
def test_random_keys_with_more_seeds(monkeypatch, seed):
    monkeypatch.setattr(test_p0113_review, "SEED", seed)
    test_p0113_review.test_random_keys_dresses_and_interference()
