"""Why GitHub was not asked for a release has a name, and words of its own.

A limit is told from a network that does not answer by the status and the headers GitHub's
docs give, and while it lasts nothing is sent to GitHub's API. A missing release, a refusal and
a profile that cannot find its builds each say what they are. A flash ends in those words, a
picker gives them as its problem, and so does every other tool. GitHub is stood in for
(``tests/github_stand_in.py``) and so is the clock: nothing is fetched, nothing waits, no tool
is started and no port is opened.
"""
from __future__ import annotations

import datetime
import email.message
import email.utils
import http.client
import json
import shutil
import socket
import types
import urllib.error
from pathlib import Path

import conftest
import pytest

from src.core import flash_core, flash_engine, releases
from src.core.flash_engine import FirmwareProfile, FlashEngine
from tests.github_stand_in import Answer, asset, refusal_sent_at, serve

API = "https://api.github.com/repos/markqvist/RNode_Firmware/releases/latest"
OTHER_API = "https://api.github.com/repos/someone/firmware/releases/latest"
MAYHEM_API = "https://api.github.com/repos/portapack-mayhem/mayhem-firmware/releases/latest"
NOW = 1_794_969_000.0


class Clock:
    def __init__(self, now: float = NOW):
        self.now = now

    def time(self) -> float:
        return self.now


@pytest.fixture(autouse=True)
def an_empty_store_and_no_limit(monkeypatch):
    folder = Path(releases._STORE.folder()).resolve()
    assert Path(conftest.TEST_HOME).resolve() in folder.parents, folder
    shutil.rmtree(folder)
    monkeypatch.setattr(releases, "_held_until", 0.0)


@pytest.fixture
def clock(monkeypatch) -> Clock:
    clock = Clock()
    monkeypatch.setattr(releases, "time", types.SimpleNamespace(time=clock.time))
    return clock


def headers(**named) -> email.message.Message:
    message = email.message.Message()
    for name, value in named.items():
        message[name.replace("_", "-")] = str(value)
    return message


def refusal(status: int, **named) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(API, status, "refused", headers(**named), None)


def clock_at(when: float) -> str:
    return datetime.datetime.fromtimestamp(when).strftime("%H:%M")


def utc(when: float) -> str:
    return datetime.datetime.fromtimestamp(when, datetime.timezone.utc).isoformat(
        timespec="seconds")


def not_asked(monkeypatch, failure, api: str = API) -> releases.NotAsked:
    serve(monkeypatch, {api: failure})
    with pytest.raises(releases.NotAsked) as raised:
        flash_core._github_latest(api)
    return raised.value


LIMITED = "Without a GitHub token it allows 60 an hour."


@pytest.mark.parametrize("status, named, waits", [
    (403, {"X_RateLimit_Remaining": 0, "X_RateLimit_Reset": int(NOW) + 900}, 900),
    (403, {"x_ratelimit_remaining": 0, "x_ratelimit_reset": int(NOW) + 900}, 900),
    (429, {"X_RateLimit_Remaining": 0, "X_RateLimit_Reset": int(NOW) + 900}, 900),
    (403, {"Retry_After": 120}, 120),
    (429, {}, 60),
    (403, {"X_RateLimit_Remaining": 0}, 60),
    (429, {"Retry_After": 120, "X_RateLimit_Remaining": 0, "X_RateLimit_Reset": int(NOW) + 900},
     900),
    (429, {"Retry_After": 900, "X_RateLimit_Remaining": 0, "X_RateLimit_Reset": int(NOW) + 120},
     900),
    (429, {"X_RateLimit_Remaining": 3, "X_RateLimit_Reset": int(NOW) + 900}, 60),
    (429, {"Retry_After": 7200}, 3600),
    (429, {"Retry_After": "Wed, 21 Oct 2026 07:28:00 GMT"}, 60),
    (429, {"Retry_After": "1" * 11}, 60),
    (429, {"Retry_After": "soon"}, 60),
    (429, {"Retry_After": 30}, 60),
    (429, {"Retry_After": 0}, 60),
    (403, {"X_RateLimit_Remaining": 0, "X_RateLimit_Reset": int(NOW) - 30}, 60),
    (403, {"X_RateLimit_Remaining": 0, "X_RateLimit_Reset": int(NOW) + 30}, 60),
    (429, {"Retry_After": "²"}, 60),
    (429, {"Retry_After": "٣٠٠"}, 60),
], ids=["used up", "names in small letters", "429 used up", "secondary", "429 names no time",
        "used up and no reset", "the reset is later", "the wait is later",
        "a reset with requests left", "longer than an hour", "a date", "a number too long",
        "a word", "a wait shorter than a minute", "no wait", "a reset gone by",
        "a reset within the minute", "a sign that is a digit and no number",
        "digits of another script"])
def test_a_limit_holds_until_the_time_github_names(monkeypatch, clock, status, named, waits):
    refused = not_asked(monkeypatch, refusal_sent_at(NOW, status, **named))
    assert refused.why == releases.LIMIT
    assert refused.until == NOW + waits
    assert refused.wait_until == utc(NOW + waits)
    assert refused.reason("RNode") == (
        f"GitHub takes no more requests from this computer until {clock_at(NOW + waits)}. "
        f"{LIMITED}")


@pytest.mark.parametrize("status, named, why, words", [
    (403, {"X_RateLimit_Remaining": 41}, releases.REFUSED,
     "GitHub refused to give the latest release of RNode (HTTP 403)."),
    (403, {}, releases.REFUSED, "GitHub refused to give the latest release of RNode (HTTP 403)."),
    (401, {}, releases.REFUSED, "GitHub refused to give the latest release of RNode (HTTP 401)."),
    (404, {}, releases.NO_RELEASE,
     "GitHub has no release of RNode at its address. The repository may be private, or the "
     "release gone."),
    (500, {}, releases.SERVER, "GitHub could not answer just now (HTTP 500). Try again later."),
    (502, {}, releases.SERVER, "GitHub could not answer just now (HTTP 502). Try again later."),
    (599, {}, releases.SERVER, "GitHub could not answer just now (HTTP 599). Try again later."),
    (499, {}, releases.REFUSED, "GitHub refused to give the latest release of RNode (HTTP 499)."),
    (600, {}, releases.REFUSED, "GitHub refused to give the latest release of RNode (HTTP 600)."),
], ids=["forbidden with requests left", "forbidden", "unauthorized", "not found", "500", "502",
        "599", "499", "600"])
def test_each_other_status_has_its_name_and_its_words(monkeypatch, clock, status, named, why,
                                                      words):
    refused = not_asked(monkeypatch, refusal(status, **named))
    assert (refused.why, refused.reason("RNode"), refused.wait_until) == (why, words, "")
    assert releases._held_until == 0.0


@pytest.mark.parametrize("failure, said", [
    (urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed")), "getaddrinfo failed"),
    (urllib.error.URLError(TimeoutError("timed out")), "timed out"),
    (urllib.error.URLError("the network is down"), "the network is down"),
    (TimeoutError("timed out"), "timed out"),
    (ConnectionResetError(10054, "An existing connection was forcibly closed by the remote host"),
     "An existing connection was forcibly closed by the remote host"),
    (http.client.RemoteDisconnected("Remote end closed connection without response"),
     "Remote end closed connection without response"),
    (http.client.IncompleteRead(b"half"), "IncompleteRead(4 bytes read)"),
], ids=["no name lookup", "a time-out", "words", "a time-out of the read", "reset",
        "closed", "cut"])
def test_a_network_that_does_not_answer_says_what_the_system_said(monkeypatch, clock, failure,
                                                                  said):
    refused = not_asked(monkeypatch, failure)
    assert refused.why == releases.NO_NETWORK
    assert refused.reason("RNode") == (
        f"GitHub could not be reached. The system said: {said}. Check the connection and "
        "flash again.")
    assert releases.CANNOT_BE_ASKED == {releases.LIMIT, releases.NO_NETWORK, releases.SERVER}


@pytest.mark.parametrize("answer, words", [
    (Answer(b"", declares=4 * 1024 * 1024 + 1),
     "GitHub's answer is 5 MB, and the app takes a download of 4 MB at most."),
    (Answer(b'{"tag_name": "1.86"}', declares=40),
     "The download of GitHub's answer ended early. Try again."),
], ids=["longer than the app reads", "ended early"])
def test_an_answer_the_download_refuses_is_refused_in_its_own_words(monkeypatch, clock, answer,
                                                                    words):
    refused = not_asked(monkeypatch, answer)
    assert (refused.why, refused.reason("RNode")) == (releases.REFUSED, words)


@pytest.mark.parametrize("failure, name", [
    (refusal(429), "limit"), (urllib.error.URLError("down"), "no network"),
    (refusal(502), "server"), (refusal(404), "no release"), (refusal(401), "refused"),
], ids=["limit", "no network", "server", "no release", "refused"])
def test_each_reason_has_the_name_a_page_reads(monkeypatch, clock, failure, name):
    assert not_asked(monkeypatch, failure).why == name


def test_the_fault_of_a_profile_has_the_name_a_page_reads():
    assert releases.why_no_release(KeyError("chip")).why == "profile"
    assert releases.CANNOT_BE_ASKED == {"limit", "no network", "server"}


def test_what_is_no_failure_of_github_is_no_refusal_of_it(monkeypatch, clock):
    serve(monkeypatch, {API: ValueError("not this")})
    with pytest.raises(ValueError, match="not this"):
        flash_core._github_latest(API)
    assert releases.not_asked_for(ValueError("not this")) is None


def test_nothing_is_sent_to_github_while_a_limit_holds(monkeypatch, clock):
    github = serve(monkeypatch, {API: refusal(429, Retry_After=120),
                                 OTHER_API: json.dumps({"tag_name": "v2"}).encode()})
    with pytest.raises(releases.NotAsked):
        flash_core._github_latest(API)
    clock.now += 119
    for _ in range(3):
        with pytest.raises(releases.NotAsked) as held:
            flash_core._github_latest(OTHER_API)
        assert (held.value.why, held.value.until) == (releases.LIMIT, NOW + 120)
    with releases.asking(releases.PICKER_SECONDS), pytest.raises(releases.NotAsked):
        flash_core._github_latest(OTHER_API)
    assert github.asked == [API]
    clock.now += 1
    assert flash_core._github_latest(OTHER_API)[0] == "v2"
    assert github.asked == [API, OTHER_API]


def test_a_limit_whose_reset_has_gone_by_holds_for_a_minute_from_now(monkeypatch, clock):
    github = serve(monkeypatch, {API: refusal_sent_at(NOW, 403, X_RateLimit_Remaining=0,
                                                      X_RateLimit_Reset=int(NOW) - 30)})
    with pytest.raises(releases.NotAsked):
        flash_core._github_latest(API)
    clock.now += 59
    with pytest.raises(releases.NotAsked) as held:
        flash_core._github_latest(API)
    assert held.value.until == NOW + 60 and github.asked == [API]


@pytest.mark.parametrize("off", [-7200, 0, 7200],
                         ids=["a clock two hours behind", "a right clock",
                              "a clock two hours ahead"])
def test_a_limit_ends_by_githubs_clock_whatever_this_computers_says(monkeypatch, clock, off):
    """GitHub names the end of a limit by its own clock. What it means is the wait from the
    time it sent its answer, and that wait is the same on any computer."""
    clock.now = NOW + off
    github = serve(monkeypatch, {API: refusal_sent_at(NOW, 403, X_RateLimit_Remaining=0,
                                                      X_RateLimit_Reset=int(NOW) + 600),
                                 OTHER_API: json.dumps({"tag_name": "v2"}).encode()})

    with pytest.raises(releases.NotAsked) as raised:
        flash_core._github_latest(API)

    refused = raised.value
    assert refused.until == clock.now + 600
    assert refused.wait_until == utc(clock.now + 600)
    assert refused.reason("RNode") == (
        f"GitHub takes no more requests from this computer until {clock_at(clock.now + 600)}. "
        f"{LIMITED}")
    clock.now += 599
    with pytest.raises(releases.NotAsked):
        flash_core._github_latest(OTHER_API)
    clock.now += 1
    assert flash_core._github_latest(OTHER_API)[0] == "v2"
    assert github.asked == [API, OTHER_API]


@pytest.mark.parametrize("sent", [
    "Wed, 18 Nov 2026 02:30:00 GMT", "wed, 18 nov 2026 02:30:00 gmt",
    "Wed, 18 Nov 2026 04:30:00 +0200", "Wed, 18 Nov 2026 02:30:00 -0000",
    "Wed, 18 Nov 2026 02:30:00"],
    ids=["GMT", "small letters", "another zone", "a zone not known", "no zone"])
def test_the_time_github_sent_its_answer_is_read_as_http_gives_it(monkeypatch, clock, sent):
    """HTTP gives the time an answer was sent in GMT. A zone another server names is read, and
    a time that names none is GMT."""
    assert email.utils.formatdate(NOW, usegmt=True) == "Wed, 18 Nov 2026 02:30:00 GMT"
    clock.now = NOW - 7200
    refused = not_asked(monkeypatch, refusal(
        403, X_RateLimit_Remaining=0, X_RateLimit_Reset=int(NOW) + 600, Date=sent))
    assert refused.until == clock.now + 600


NOT_KNOWN = ("GitHub takes no more requests from this computer for now. The app asks again in a "
             f"minute. {LIMITED}")


@pytest.mark.parametrize("named", [
    {}, {"Date": "soon"}, {"Date": ""}, {"Date": "Sat, 31 Feb 2026 02:30:00 GMT"},
    {"Date": "Wed, 18 Nov 99999 02:30:00 GMT"}],
    ids=["no time it was sent", "a word", "nothing", "a day that is none",
         "a year that is none"])
def test_a_reset_with_no_time_it_was_sent_holds_a_minute_and_names_no_time(monkeypatch, clock,
                                                                            named):
    github = serve(monkeypatch, {API: refusal(403, X_RateLimit_Remaining=0,
                                              X_RateLimit_Reset=int(NOW) + 900, **named)})
    with pytest.raises(releases.NotAsked) as refused:
        flash_core._github_latest(API)
    assert (refused.value.why, refused.value.until, refused.value.wait_until) == (
        releases.LIMIT, None, "")
    assert refused.value.reason("RNode") == NOT_KNOWN

    clock.now += 59
    with pytest.raises(releases.NotAsked) as held:
        flash_core._github_latest(API)
    assert (held.value.until, held.value.wait_until, held.value.reason("RNode")) == (
        None, "", NOT_KNOWN)
    assert github.asked == [API]
    clock.now += 1
    with pytest.raises(releases.NotAsked):
        flash_core._github_latest(API)
    assert github.asked == [API, API], "a minute on, GitHub is asked again"


def test_a_wait_in_seconds_is_used_as_it_is_where_no_time_it_was_sent_is_given(monkeypatch,
                                                                               clock):
    refused = not_asked(monkeypatch, refusal(429, Retry_After=300, X_RateLimit_Remaining=0,
                                             X_RateLimit_Reset=int(NOW) + 900))
    assert (refused.until, refused.wait_until) == (NOW + 300, utc(NOW + 300))


def test_a_limit_is_not_held_into_a_new_run(monkeypatch, clock):
    github = serve(monkeypatch, {API: refusal(429, Retry_After=120)})
    with pytest.raises(releases.NotAsked):
        flash_core._github_latest(API)
    monkeypatch.setattr(releases, "_held_until", 0.0)
    github.files[API] = json.dumps({"tag_name": "1.86"}).encode()
    assert flash_core._github_latest(API)[0] == "1.86"
    assert len(github.asked) == 2


def test_a_refusal_that_is_no_limit_holds_nothing_back(monkeypatch, clock):
    github = serve(monkeypatch, {API: refusal(502)})
    for _ in range(2):
        with pytest.raises(releases.NotAsked):
            flash_core._github_latest(API)
    assert github.asked == [API, API]


# -- the flash, the picker and the other tools ---------------------------------------------------

def an_s3_on_the_port(monkeypatch):
    monkeypatch.setattr(flash_core, "read_board",
                        lambda port, on_line: flash_core.Board("esp32s3", 8))

    def started(argv, on_line):
        pytest.fail("a tool was started")

    monkeypatch.setattr(flash_core, "_run_stream", started)


def flash_rnode(monkeypatch):
    an_s3_on_the_port(monkeypatch)
    said = []
    outcome = FlashEngine().flash_outcome(
        "PORT-OF-A-TEST", FirmwareProfile(name="RNode", core_id="rnode"),
        lambda percent, message: said.append(message))
    return outcome, said


RNODE = "RNode"


@pytest.mark.parametrize("failure, words", [
    (refusal(429, Retry_After=120),
     f"GitHub takes no more requests from this computer until {clock_at(NOW + 120)}. {LIMITED}"),
    (refusal(403, X_RateLimit_Remaining=0, X_RateLimit_Reset=int(NOW) + 900), NOT_KNOWN),
    (urllib.error.URLError("the network is down"),
     "GitHub could not be reached. The system said: the network is down. Check the connection "
     "and flash again."),
    (refusal(503), "GitHub could not answer just now (HTTP 503). Try again later."),
    (refusal(404), f"GitHub has no release of {RNODE} at its address. The repository may be "
                   "private, or the release gone."),
    (Answer(b"", declares=5 * 1024 * 1024),
     "GitHub's answer is 5 MB, and the app takes a download of 4 MB at most."),
], ids=["limit", "a limit whose end is not known", "no network", "server", "no release",
        "refused"])
def test_a_flash_ends_in_the_words_of_why_github_gave_no_release(monkeypatch, clock, failure,
                                                                 words):
    github = serve(monkeypatch, {API: failure})
    outcome, said = flash_rnode(monkeypatch)
    message = f"Nothing was written. {words}"
    assert (outcome.ok, outcome.wrote, outcome.message, outcome.chip) == (
        False, False, message, "esp32s3")
    assert said[-1] == message
    assert not any("vault" in line for line in said)
    assert github.asked == [API], "nothing was downloaded"


def test_a_profile_that_cannot_find_its_builds_says_it_is_the_apps_fault(monkeypatch, clock):
    serve(monkeypatch, {API: json.dumps({"tag_name": "1.86", "assets": [asset(
        "rnode_firmware_t3s3.zip", tag="1.86")]}).encode()})
    rnode = flash_core.get_profile("rnode")
    monkeypatch.setitem(rnode.cfg["resolver_params"]["per_board_zip"], "boards",
                        [{"board": "t3s3"}])
    outcome, _said = flash_rnode(monkeypatch)
    assert outcome.message == (
        f"Nothing was written. The profile of {RNODE} cannot find its builds: 'chip'. That is "
        "a fault of the app, not of the board.")
    assert outcome.wrote is False


def test_a_picker_gives_the_words_as_its_problem(monkeypatch, clock):
    serve(monkeypatch, {API: refusal(429)})
    listed = FlashEngine().builds_of(FirmwareProfile(name="RNode", core_id="rnode"))
    assert (listed.builds, listed.problem) == (
        [], f"GitHub takes no more requests from this computer until {clock_at(NOW + 60)}. "
            f"{LIMITED}")


def test_a_picker_names_the_firmware_as_its_profile_does(monkeypatch, clock):
    serve(monkeypatch, {API: refusal(404)})
    listed = FlashEngine().builds_of(FirmwareProfile(name="RNode", core_id="rnode"))
    assert listed.problem == ("GitHub has no release of RNode at its address. The repository may "
                              "be private, or the release gone.")


def test_another_tool_names_the_firmware_as_its_profile_does(monkeypatch, clock):
    serve(monkeypatch, {MAYHEM_API: refusal(404)})
    monkeypatch.setattr(flash_engine.shutil, "which", lambda program: "/usr/bin/" + program)
    outcome = FlashEngine().flash_outcome(
        "PORT-OF-A-TEST", FirmwareProfile(name="Mayhem", core_id="mayhem",
                                          backend="hackrf_spiflash"))
    assert outcome.message == ("Nothing was written. GitHub has no release of Mayhem at its "
                               "address. The repository may be private, or the release gone.")


def test_another_tool_ends_in_the_same_words(monkeypatch, clock):
    serve(monkeypatch, {MAYHEM_API: refusal(502)})
    monkeypatch.setattr(flash_engine.shutil, "which", lambda program: "/usr/bin/" + program)
    said = []
    outcome = FlashEngine().flash_outcome(
        "PORT-OF-A-TEST", FirmwareProfile(name="Mayhem", core_id="mayhem",
                                          backend="hackrf_spiflash"),
        lambda percent, message: said.append(message))
    words = "Nothing was written. GitHub could not answer just now (HTTP 502). Try again later."
    assert (outcome.ok, outcome.wrote, outcome.message) == (False, False, words)
    assert said[-1] == words
