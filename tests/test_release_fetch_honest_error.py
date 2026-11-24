"""A firmware whose release GitHub does not have says so, and does not read like a fault of the app.

A distributed build carries no GitHub token, and GitHub answers 404, not 403, to a caller with
no token for a private repository. "LxveOS" is such a channel until it is public. A bare
"404 Not Found" read like a bug. The words name what may be so and change nothing for the
other refusals.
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
