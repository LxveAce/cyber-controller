import json
import os
import sys
import time
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

import pytest

from src.core.tail_detect import PersistenceTracker, tail_label
from src.ui.web import gate_api
from src.ui.web.app import create_app
from tests.workspace.script_lines import lines_of
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/analyze/followers"
COMMAND = "followers.refresh"


def test_followers_opens_in_the_workspace_with_one_live_read():
    with factory() as app:
        app.config["WORKSPACE_ENABLED"] = True
        client, _ = sign_in(app)
        boot = bootstrap(client, PAGE)[1]
        assert "followers" not in boot["legacyPages"], boot["legacyPages"].get("followers")
        assert "followers" not in boot["disconnected"]
        registry = client.get(COMMANDS).json
        item, = [c for c in registry["commands"] if c["id"].startswith("followers.")]
        assert item["id"] == COMMAND and COMMAND not in registry["disabled"]
        assert "fixture" not in str(item)
        assert item["hosts"] == ["browser", "webview", "qtwebengine"]
        assert item["roles"] == ["operator", "viewer"]
        assert item["context"] == ["document"]
        assert item["dangerClass"] == ["READ"] and item["confirmation"] == "none"
        assert not item["prerequisites"]


@contextmanager
def opened(tracker=None):
    def make(*args, **kwargs):
        return create_app(*args, tail_tracker=tracker, **kwargs)

    clock = Mock(wraps=time)
    clock.time.return_value = 905
    pool = MagicMock()
    with (patch.dict(os.environ, CC_WEB_USER="tester", CC_WEB_PASS="test-pass-123"),
          patch("socket.socket.connect", side_effect=AssertionError),
          patch("serial.Serial.open", side_effect=AssertionError),
          patch("tests.workspace.test_dispatch.create_app", make),
          factory(target_pool=pool) as app,
          patch("src.ui.web.app.time", clock),
          patch("src.ui.web.workspace.handlers.followers.time", clock)):
        app.config["WORKSPACE_ENABLED"] = True
        client, headers = sign_in(app)
        app.extensions["cc_field"].limited = lambda: False
        actual = app.extensions["cc_tail_tracker"]
        assert tracker is None or actual is tracker
        yield SimpleNamespace(app=app, client=client, headers=headers, tracker=actual,
                              pool=pool, clock=clock.time)


def event(desk):
    boot = bootstrap(desk.client, PAGE)[1]
    return dict(id=COMMAND, documentId=boot["documentId"], revision=boot["revision"],
                registryRevision=desk.client.get(COMMANDS).json["revision"],
                request=dict(minPersistence=0.5, offset=0))


def send(desk, request):
    return desk.client.post(INVOKE, headers=desk.headers, json=request)


def query(desk, minimum, offset=0):
    response = send(desk, desk.event | dict(request=dict(minPersistence=minimum, offset=offset)))
    assert response.status_code == 200, response.json
    result = response.json["result"]
    assert result["kind"] == "tailSightings"
    assert result["minPersistence"] == minimum and result["offset"] == offset
    return result


@pytest.mark.parametrize("operator", [False, True])
def test_access_and_read_revisions(operator):
    with opened() as desk, patch.object(gate_api, "allows_operator", return_value=operator):
        asked = event(desk)
        assert bootstrap(desk.client, PAGE)[1]["role"] == ("operator" if operator else "viewer")
        assert desk.app.test_client().post(INVOKE, json=asked).status_code == 401
        assert desk.client.post(INVOKE, json=asked).status_code == 403
        assert send(desk, asked | dict(documentId="other")).status_code == 409
        changes = [{}, dict(registryRevision="old"), dict(revision=asked["revision"] + 1)]
        for i, change in enumerate(changes, 1):
            for ts in (299, 301):
                desk.tracker.observe(str(i), ts)
            response = send(desk, asked | change)
            assert response.status_code == 200
            assert response.json["result"]["devices"]["total"] == i


def test_invalid_requests_and_unavailable_sources():
    with opened() as desk:
        asked = event(desk)
        valid = asked["request"]
        bad = [dict(offset=0), dict(minPersistence=0), valid | dict(ignored=[])]
        bad.extend(valid | dict(minPersistence=x)
                   for x in ("0", False, -0.1, 1.01, float("nan"), float("inf"), -float("inf")))
        bad.extend(valid | dict(offset=x) for x in ("0", True, -1, 0.5))
        with patch.object(desk.tracker, "tails", side_effect=RuntimeError("failed")) as calls:
            for request in bad:
                assert send(desk, asked | dict(request=request)).status_code in (400, 403, 409)
            calls.assert_not_called()
            failed = send(desk, asked)
            assert failed.status_code == 503 and failed.json["reference"]
        desk.app.extensions.pop("cc_tail_tracker")
        missing = send(desk, asked)
        assert missing.json["error"] == "The tail tracker is unavailable."
        assert missing.json["refused"] and "result" not in missing.json


@pytest.mark.parametrize("given", [False, True])
def test_same_windows_as_hunt(given):
    with opened(PersistenceTracker() if given else None) as desk:
        desk.event = event(desk)
        address = "02:aa:bb:cc:dd:ee"
        keys = ["ble:" + address, "client:" + address, "client:02:ff:bb:cc:dd:ee"]
        for ts in (299, 300, 301):
            for key in reversed(keys):
                desk.tracker.observe(key, ts, "Whole name" if key == keys[0] else "")
        desk.pool.reset_mock()
        with (patch("src.core.oui.lookup_vendor", side_effect=lambda mac:
                    "Vendor" if mac.lower() == address else ""),
              patch.object(desk.tracker, "tails", wraps=desk.tracker.tails) as calls,
              patch("src.core.observe.feed.EventFeed.on", side_effect=AssertionError)):
            for minimum in (0, 0.5, 1):
                calls.reset_mock()
                rows = query(desk, minimum)["devices"]["rows"]
                calls.assert_called_once_with(905, min_persistence=minimum)
                assert rows == desk.client.get(f"/api/tails?min_persistence={minimum}").json
                assert calls.call_count == 2
                assert rows == ([] if minimum == 1 else [
                    dict(device=k, label=v, persistence=0.5, windows=2)
                    for k, v in zip(keys, ["Whole name", "Vendor", keys[2][7:]])])
            desk.clock.return_value = 1205
            assert not query(desk, 0.251)["devices"]["rows"]
            assert query(desk, 0.25)["devices"]["rows"][0]["persistence"] == 0.25
            desk.clock.return_value = 1505
            assert query(desk, 0)["devices"]["total"] == 0
            assert not desk.pool.mock_calls


def test_threshold_before_rounding_and_page_boundaries():
    with opened(PersistenceTracker(window_seconds=60, num_windows=3)) as desk:
        desk.event = event(desk)
        keys = [f"device-{i:03}" for i in range(129)]
        for key in reversed(keys):
            desk.tracker.observe(key, 900)
        label = "src.ui.web.workspace.handlers.followers.tail_label"
        with patch(label, wraps=tail_label) as labels:
            first = query(desk, 0.331)
            assert (first["numWindows"], first["windowSeconds"]) == (3, 60)
            page = first["devices"]
            assert page["total"] == 129 and labels.call_count == 128
            assert [r["device"] for r in page["rows"]] == keys[:128]
            assert page["rows"][0]["persistence"] == 0.33
            assert page["next"]["$offer"] == COMMAND
            assert page["next"]["fixed"] == dict(minPersistence=0.331, offset=128)
            last = query(desk, 0.331, 128)["devices"]
            assert last["total"] == 129 and last["next"] is None
            assert [r["device"] for r in last["rows"]] == keys[128:]
            assert query(desk, 0, 256)["devices"] == dict(total=129, next=None, rows=[])
            assert query(desk, 0.334)["devices"]["total"] == 0
            assert labels.call_count == 129


def tell(desk, action):
    if action == "seed":
        for i in range(6):
            for ts in (299, 300, 600, 900)[:4 - i // 2]:
                desk.tracker.observe(f"Sample {chr(65 + i)}", ts,
                                     '<b>Tag "or"</b>' if i < 3 else "Watch")
    elif action == "many":
        desk.clock.return_value = 2105
        for i in range(129):
            for ts in (1200, 1500) if i == 128 else (1800, 2100):
                desk.tracker.observe(f"device-{i:03}", ts)
    elif action == "expire":
        desk.clock.return_value = 2405
    elif action == "later":
        desk.clock.return_value = 1205
    elif action == "legacy":
        return desk.client.get("/api/tails").json
    elif action == "sign in":
        desk.client = desk.app.test_client()
        assert desk.client.get(PAGE, auth=("tester", "test-pass-123")).status_code == 200
    elif action == "fail":
        desk.app.extensions["cc_tail_tracker"] = None
    elif action == "recover":
        desk.app.extensions["cc_tail_tracker"] = desk.tracker
    else:
        raise ValueError(action)
    return True


def serve():
    with opened() as desk:
        tell(desk, "seed")
        for line in lines_of(SimpleNamespace(stdout=sys.stdin, kill=lambda: None)):
            message = json.loads(line)
            if "tell" in message:
                answer = tell(desk, message["tell"])
            else:
                with desk.client.open(message["path"], method=message["method"],
                                      headers=message["headers"], data=message["body"]) as response:
                    answer = dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))
            print(json.dumps(answer), flush=True)


if __name__ == "__main__":
    serve()
