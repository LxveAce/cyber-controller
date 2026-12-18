"""Signed-in desktop commands with real ownership and a simulated Windows API."""

import json
import sys
from contextlib import ExitStack, contextmanager, redirect_stderr
from io import StringIO
from threading import Event, get_ident
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from src.core.sdr.owner import ReceiverOwner
from src.ui.web.workspace.handlers import power_lease
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/devices/receivers"
CHECK = "receivers.sleep.check"
ENABLE = "receivers.sleep.enable"
CANCEL = "receivers.sleep.cancel"
DRAFT = {"minutes": 10, "includeJobs": True}
HOLD = 0x80000001
RELEASE = 0x80000000


class Windows:
    def __init__(self):
        self.calls = []
        self.denied = False
        self.acquired = Event()
        self.released = Event()
        self.now = 0
        self.windll = SimpleNamespace(kernel32=SimpleNamespace(SetThreadExecutionState=self.request))

    def request(self, flags):
        self.calls.append((flags, get_ident()))
        if self.denied:
            return 0
        (self.acquired if flags == HOLD else self.released).set()
        return RELEASE

    @property
    def flags(self):
        return [flag for flag, _ in self.calls]


@contextmanager
def desktop():
    system = Windows()
    with ExitStack() as stack:
        forbidden = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "socket.getaddrinfo", "subprocess.Popen",
            "serial.Serial.open", "serial.tools.list_ports.comports",
        )]
        stack.enter_context(patch.object(power_lease, "ctypes", system))
        stack.enter_context(patch.object(power_lease, "monotonic", lambda: system.now))
        with redirect_stderr(StringIO()):
            app = stack.enter_context(factory())
        app.config["WORKSPACE_ENABLED"] = True
        runtime = app.extensions
        runtime["cc_workspace_host"] = "webview"
        field = runtime["cc_field"]
        receivers = field._services["receiver_owner"] = ReceiverOwner()
        work = runtime["cc_runtime_work"]
        client, headers = sign_in(app)

        def reserve():
            release = work.reserve("Offline export")
            stack.callback(release)
            return release

        yield SimpleNamespace(client=client, headers=headers, system=system, receivers=receivers,
                              field=field, reserve=reserve, runtime=runtime)
    for action in forbidden:
        action.assert_not_called()


@pytest.fixture
def desk():
    with desktop() as d:
        _, boot, _ = bootstrap(d.client, PAGE)
        book = d.client.get(COMMANDS).json
        assert boot["host"] == "webview"
        assert {item["id"]: item["dangerClass"] for item in book["commands"]
                if item["id"].startswith("receivers.sleep.")} == {
            CHECK: ["READ"], ENABLE: ["WRITES"], CANCEL: ["STOP"],
        }

        def send(command, data=None, token=None, **changes):
            event = dict(id=command, request=data or {}, documentId=boot["documentId"],
                         registryRevision=book["revision"], revision=boot["revision"])
            extra = {"X-Workspace-Decision": token, "X-Workspace-Confirm": "true"} if token else {}
            return d.client.post(INVOKE, headers=d.headers | extra, json=event | changes)

        d.send = send
        yield d


def result(reply):
    assert reply.status_code == 200, reply.json
    return reply.json["result"]


def review(d, draft=DRAFT):
    reply = d.send(ENABLE, draft)
    assert reply.status_code == 428, reply.json
    assert f"{draft['minutes']} minutes" in reply.json["consequences"]
    return reply.json["decision"]


def start(d, draft=DRAFT):
    return result(d.send(ENABLE, draft, review(d, draft)))


def test_overlapping_owners_release_only_after_final_claim(desk):
    d = desk
    finish = d.reserve()
    first = d.receivers.claim("radio-a", "listener")
    shared = d.receivers.claim("radio-a", "listener", share=True)
    other = d.receivers.claim("radio-b", "decoder")
    assert result(d.send(CHECK))["state"] == "off"
    assert not d.system.calls
    held = start(d)
    assert (held["claims"], held["jobs"], held["state"]) == (3, 1, "held")
    assert "radio-a" not in str(held)
    assert d.send(ENABLE, DRAFT).status_code == 409
    finish()
    d.receivers.release(first)
    d.receivers.release(other)
    d.receivers.cancel_all()
    assert not d.system.released.wait(0.8)
    assert result(d.send(CHECK))["claims"] == 1
    d.receivers.release(shared)
    assert d.system.released.wait(3)
    assert d.system.flags == [HOLD, RELEASE]
    assert len({thread for _, thread in d.system.calls}) == 1
    assert get_ident() != d.system.calls[0][1]
    d.field.stop_all()
    assert result(d.send(CHECK))["state"] == "cancelled"
    assert d.system.flags == [HOLD, RELEASE]


def test_idle_then_work_expiry_releases_without_a_page_read(desk):
    d = desk
    waiting = start(d)
    assert waiting["state"] == "waiting" and waiting["secondsLeft"] == 600
    assert not d.system.calls
    d.reserve()
    assert d.system.acquired.wait(3)
    d.system.now += 600
    assert d.system.released.wait(3)
    assert result(d.send(CHECK))["state"] == "expired"
    assert d.system.flags == [HOLD, RELEASE]


def test_cancel_is_idempotent_and_stale_cancel_cannot_touch_next_request(desk):
    d = desk
    d.reserve()
    waiting = start(d, dict(minutes=1, includeJobs=False))
    assert waiting["state"] == "waiting" and waiting["jobs"] is None
    assert not d.system.calls
    claim = d.receivers.claim("radio", "reader")
    assert d.system.acquired.wait(3)
    old = dict(generation=waiting["generation"])
    for _ in range(2):
        assert result(d.send(CANCEL, old))["state"] == "cancelled"
    assert not claim.cancel.is_set()
    assert d.system.flags == [HOLD, RELEASE]
    assert start(d)["state"] == "held"
    assert d.send(CANCEL, old).status_code == 409
    assert d.system.flags == [HOLD, RELEASE, HOLD]
    d.field.stop_all()
    assert d.system.flags == [HOLD, RELEASE, HOLD, RELEASE]


def test_denial_ends_preference_and_does_not_stop_the_job(desk):
    d = desk
    claim = d.receivers.claim("radio", "reader")
    d.system.denied = True
    assert start(d)["state"] == "denied"
    assert not result(d.send(CHECK))["active"]
    assert d.system.flags == [HOLD] and not claim.cancel.is_set()
    d.system.denied = False
    assert start(d)["state"] == "held"
    d.system.denied = True
    assert result(d.send(CANCEL, {"generation": 2}))["state"] == "unknown"
    assert d.system.flags == [HOLD, HOLD, RELEASE]


def test_invalid_drafts_stale_review_and_non_desktop_are_side_effect_free(desk):
    d = desk
    d.reserve()
    assert d.client.post(INVOKE, json={}).status_code == 403
    for minutes in (0, 121, True, 1.5):
        assert d.send(ENABLE, dict(DRAFT, minutes=minutes)).status_code in (400, 409)
    assert d.send(ENABLE, DRAFT, revision=-1).status_code == 409
    assert d.send(ENABLE, dict(DRAFT, owner="made-up")).status_code == 409
    token = review(d)
    assert d.send(ENABLE, dict(DRAFT, includeJobs=False), token).status_code == 403
    assert d.send(ENABLE, DRAFT, token).status_code == 403
    token = review(d)
    d.field.stop_all()
    assert d.send(ENABLE, DRAFT, token).status_code == 403
    assert result(d.send(CHECK))["state"] == "off"
    d.runtime["cc_workspace_host"] = "browser"
    assert d.send(ENABLE, DRAFT).status_code == 403
    assert d.send(CHECK).status_code == 403
    assert not d.system.calls


def test_unsupported_system_never_starts(desk):
    del desk.system.windll
    assert result(desk.send(CHECK))["state"] == "unsupported"
    assert desk.send(ENABLE, DRAFT).status_code == 503
    assert not desk.system.calls


def test_field_shutdown_releases_on_the_request_thread(desk):
    assert set(power_lease.bind(None)) == {CHECK, ENABLE, CANCEL}
    desk.reserve()
    assert start(desk)["state"] == "held"
    desk.field.close_all()
    assert desk.system.flags == [HOLD, RELEASE]
    assert desk.system.calls[0][1] == desk.system.calls[1][1]


if __name__ == "__main__":
    with desktop() as desk:
        desk.runtime["cc_workspace_host"] = "qtwebengine"
        desk.reserve()
        for line in sys.stdin:
            message = json.loads(line)
            desk.system.denied = message.pop("deny")
            path = message["path"]
            assert path in (PAGE, COMMANDS, INVOKE) or path.startswith("/work/assets/")
            response = desk.client.open(**message)
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True), flags=desk.system.flags)),
                  flush=True)
