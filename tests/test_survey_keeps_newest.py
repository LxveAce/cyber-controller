"""A survey filled by nearby devices keeps its latest sightings."""

from src.core.recon.radio_model import SurveyLog


def test_a_full_survey_keeps_the_newest_sighting_and_counts_evictions():
    survey = SurveyLog(limit=2)
    when = "2026-12-02T00:00:00Z"
    for number, name in enumerate(("old", "middle", "new"), start=1):
        survey.take("ap_found", {"bssid": f"02:00:00:00:00:{number:02x}", "ssid": name}, when)
    assert [row.name for row in survey.sightings] == ["middle", "new"]
    assert survey.dropped == 1


def test_a_sighting_seen_again_is_the_newest_when_room_is_needed():
    survey = SurveyLog(limit=2)
    when = "2026-12-02T00:00:00Z"
    for number in (1, 2, 1, 3):
        survey.take("ap_found", {"bssid": f"02:00:00:00:00:{number:02x}",
                                 "ssid": str(number)}, when)
    assert [row.name for row in survey.sightings] == ["1", "3"]
    assert survey.dropped == 1
