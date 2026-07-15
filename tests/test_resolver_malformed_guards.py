"""Report malformed profile data before the flash path tries to use it as a mapping."""
import json

import pytest

flash_core = pytest.importorskip("src.core.flash_core")


def test_resolve_github_rejects_non_dict_asset_match():
    # The Sniffle template is a string where the resolver expects an object.
    cfg = {"resolver_params": {"api_url": "https://x/releases/latest",
                               "asset_match": "sniffle_<chip>.hex"}}
    with pytest.raises(ValueError, match="asset_match"):
        flash_core._resolve_github(cfg)


def test_github_latest_rejects_list_response(monkeypatch):
    # The releases endpoint returns a list. The resolver needs a single release.
    monkeypatch.setattr(flash_core, "_http_get",
                        lambda url: json.dumps([{"tag_name": "x"}]).encode())
    with pytest.raises(ValueError, match="releases"):
        flash_core._github_latest("https://x/releases")


def test_github_latest_still_resolves_a_single_object(monkeypatch):
    payload = {"tag_name": "v1", "assets": [{"name": "a.bin"}]}
    monkeypatch.setattr(flash_core, "_http_get", lambda url: json.dumps(payload).encode())
    tag, assets = flash_core._github_latest("https://x/releases/latest")
    assert tag == "v1"
    assert assets == [{"name": "a.bin"}]
