"""Category policy projects saved sightings without mixing Drive and Recon choices."""

from src.core.alerts.recon import replay_policy
from src.ui.web.workspace.handlers.route_policy import SAMPLE


def test_independent_sets_and_grade_counts():
    result = replay_policy(SAMPLE, ["flock", "adult"], ["axon", "drone"], "low", "high")
    assert [row["category"] for row in result["drive"]] == ["flock", "adult"]
    assert [row["category"] for row in result["recon_display"]] == ["axon", "drone"]
    assert [row["category"] for row in result["recon_notice"]] == ["drone"]
    assert len(replay_policy(SAMPLE, ["drone"], ["flock"], "high", "low")["recon_notice"]) == 0
