"""Distributed builds have no GitHub token. A private repository can return the same 404 as a
missing release, so the message must leave both possibilities open.
"""
from __future__ import annotations

import email.message
import urllib.error

from src.core import releases


def refused(status: int) -> releases.NotAsked:
    message = email.message.Message()
    return releases.not_asked_for(
        urllib.error.HTTPError("https://api.github.com/x", status, "x", message, None), 0.0)


def test_404_says_the_repository_may_be_private_or_the_release_gone():
    assert refused(404).reason("LxveOS") == (
        "GitHub has no release of LxveOS at its address. The repository may be private, or "
        "the release gone.")


def test_another_refusal_does_not_say_the_repository_may_be_private():
    for status in (401, 403, 500):
        assert "private" not in refused(status).reason("Marauder")
