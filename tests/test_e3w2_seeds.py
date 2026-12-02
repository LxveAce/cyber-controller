"""Key masking must hold across report seeds."""

import pytest

from tests import test_private_key_reports_and_link_recovery


@pytest.mark.parametrize("seed", (11320261202, 772026120299, 4242, 90210, 31337))
def test_random_keys_with_more_seeds(monkeypatch, seed):
    monkeypatch.setattr(test_private_key_reports_and_link_recovery, "SEED", seed)
    test_private_key_reports_and_link_recovery.test_random_keys_dresses_and_interference()
