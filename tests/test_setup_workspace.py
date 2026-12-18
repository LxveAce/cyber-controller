"""Local protection reviews contain public layout evidence only."""

import hashlib
import json
from unittest.mock import patch

import pytest

from src.core import suicide_setup
from src.ui.web import setup_bundle_api as bundles


def test_review_is_read_only_and_digest_covers_file(tmp_path):
    layout = tmp_path / "layout.csv"
    layout.write_bytes(b"synthetic partition table")
    with (patch.object(suicide_setup, "partitions_csv", return_value=layout),
          patch.object(suicide_setup, "dms_runtime_status", return_value=(True, "ready")),
          patch.object(suicide_setup, "build", side_effect=AssertionError) as provision):
        review = bundles.review(suicide_setup.SetupTarget("esp32s3", "8MB", "guardian"))
        assert list(tmp_path.iterdir()) == [layout]
        receipt = bundles.prepare(review, tmp_path)
        path = tmp_path / "protection" / (receipt["bundleRef"] + ".json")
        assert hashlib.sha256(path.read_bytes()).hexdigest() == receipt["sha256"]
        data = json.loads(path.read_bytes())
        assert data["layoutSha256"] == hashlib.sha256(layout.read_bytes()).hexdigest()
        assert data["chip"] == "esp32s3" and data["flashable"] is False
        assert data["variant"] == "guardian" and data["flash_size"] == "8MB"
        assert "irreversible" in data["warning"]
        assert str(tmp_path) not in path.read_text()
        with patch.object(bundles, "uuid4", return_value=receipt["bundleRef"]):
            with pytest.raises(FileExistsError):
                bundles.prepare(review, tmp_path)
        assert hashlib.sha256(path.read_bytes()).hexdigest() == receipt["sha256"]
        provision.assert_not_called()


@pytest.mark.parametrize("inputs", [
    ("esp32", "4MB", "guardian"), ("esp32", "2MB", "fork"),
    ("private-input", "4MB", "fork"), ("esp32", "4MB", "../private-input"),
])
def test_bad_targets_never_reach_runtime_or_disk(inputs):
    with (patch.object(suicide_setup, "dms_runtime_status") as runtime,
          patch.object(suicide_setup, "partitions_csv") as layout):
        with pytest.raises(ValueError) as error:
            suicide_setup.SetupTarget(*inputs)
        assert "private-input" not in str(error.value)
        runtime.assert_not_called()
        layout.assert_not_called()
