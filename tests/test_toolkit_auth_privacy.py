"""Synthetic privacy inventory checks."""

import json

import pytest

from src.core.toolkit.auth_privacy import summarize_auth_records


def test_private_values_are_omitted_and_only_aggregate_labels_remain():
    canaries = ("PRIVATE_FRAME_CANARY", "PRIVATE_KEY_CANARY", "PRIVATE_NAME_CANARY")
    records = [
        {"category": "eapol", "redaction": "withheld", "payload": canaries[0], "key": canaries[1]},
        {"category": "pmkid", "redaction": "redacted", "name": canaries[2]},
        {"category": "eapol", "redaction": "withheld"},
    ]

    result = summarize_auth_records(records).to_dict()

    assert result == {
        "status": "summarized",
        "records": 3,
        "categories": {"eapol": 2, "pmkid": 1, "sae": 0, "wps": 0, "unknown": 0},
        "redaction_outcomes": {"withheld": 2, "redacted": 1, "unknown": 0},
        "omitted_fields": 3,
    }
    assert all(canary not in json.dumps(result) for canary in canaries)


def test_unrecognized_labels_remain_unknown_without_echoing_them():
    result = summarize_auth_records([
        {"category": "PRIVATE_CATEGORY_CANARY", "redaction": "PRIVATE_STATUS_CANARY"},
        {"category": None, "redaction": None},
    ]).to_dict()

    assert result["status"] == "unknown"
    assert result["categories"]["unknown"] == 2
    assert result["redaction_outcomes"]["unknown"] == 2
    assert "PRIVATE" not in json.dumps(result)


def test_empty_inventory_and_invalid_record():
    assert summarize_auth_records([]).to_dict() == {
        "status": "summarized",
        "records": 0,
        "categories": {"eapol": 0, "pmkid": 0, "sae": 0, "wps": 0, "unknown": 0},
        "redaction_outcomes": {"withheld": 0, "redacted": 0, "unknown": 0},
        "omitted_fields": 0,
    }
    with pytest.raises(ValueError, match="dictionaries"):
        summarize_auth_records(["eapol"])
