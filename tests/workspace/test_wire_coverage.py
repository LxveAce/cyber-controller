"""Offline registry reports through the signed-in workspace."""

import json
import sys
from contextlib import ExitStack, contextmanager, redirect_stderr
from dataclasses import asdict
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from src.core.qmnode import hub, link, wire
from src.core.qmnode.registry import NodeRegistry
from src.core.toolkit import node_coverage as coverage
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/devices/scanner-nodes"
DESCRIBE = "/api/work/describe?page=scanner-nodes"
COMMAND = "scanners.coverage"
compare = coverage.compare_node_coverage
HUB = "aaaa00000001"
READER = "bbbb00000002"
REPORT = {
    "assignments": f"{HUB} survey 6 0 30\n{READER} survey 11 0 30",
    "observations": f"{HUB} 6 0 20\n{READER} 11 0 30",
    "downtime": f"{HUB} 5 10",
}


def registry(include_reader):
    saved = [{"id": HUB, "hub": True}]
    if include_reader:
        saved.append({"id": READER, "wireless": True})
    nodes = NodeRegistry(lambda: {"scanners": {"nodes": saved}}, None)
    hello = wire.Hello(1, HUB, "1.3.0", "1.0", 4, 0, "c3", ("wifi",), "US", 0, "idle")
    nodes.apply("offline", hello, 100)
    for seq in (1, 4):
        nodes.apply("offline", wire.Status(seq, 100, 2, 50, 1, 0, 4, 0, 9000, "idle"), 101)
    return nodes


def expected(end, include_reader):
    assignments = (coverage.ChannelAssignment(HUB, "survey", 6, 0, 30),
                   coverage.ChannelAssignment(READER, "survey", 11, 0, 30))
    observations = (coverage.ObservationWindow(HUB, 6, 0, end),)
    if include_reader:
        observations += (coverage.ObservationWindow(READER, 11, 0, 30),)
    rows = compare(assignments, observations, (coverage.ReceiverDowntime(HUB, 5, 10),))
    return json.loads(json.dumps([asdict(row) for row in rows]))


@contextmanager
def desktop():
    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "socket.getaddrinfo", "subprocess.Popen",
            "serial.Serial.open", "src.core.device_manager.DeviceManager.open_connection",
            "src.core.device_manager.DeviceManager.send_text",
            "src.core.device_manager.DeviceManager.send_bytes",
        )]
        with redirect_stderr(StringIO()):
            app = stack.enter_context(factory())
        app.config["WORKSPACE_ENABLED"] = True
        services = app.extensions["cc_field"]._services
        services["node_registry"] = registry(True)
        services["qm_links"] = link.build(app.extensions["cc_field"])
        services["qm_hub"] = hub.build(app.extensions["cc_field"])
        engine = stack.enter_context(patch.object(coverage, "compare_node_coverage", wraps=compare))
        client, headers = sign_in(app)
        yield SimpleNamespace(app=app, client=client, headers=headers, services=services,
                              engine=engine)
    for boundary in blocked:
        boundary.assert_not_called()


def event_for(desk):
    _, boot, _ = bootstrap(desk.client, PAGE)
    snapshot = desk.client.get(COMMANDS).json
    assert "fixture" not in boot["capabilities"]
    item, = (item for item in snapshot["commands"] if item["id"] == COMMAND)
    assert item["dangerClass"] == ["READ"] and item["confirmation"] == "none"
    assert COMMAND not in snapshot["disabled"]
    return dict(id=COMMAND, registryRevision=snapshot["revision"], documentId=boot["documentId"],
                revision=boot["revision"], request=REPORT)


def test_reported_windows_loss_and_missing_membership():
    with desktop() as desk:
        event = event_for(desk)

        def submit(**fields):
            body = event | {"request": REPORT | fields}
            response = desk.client.post(INVOKE, headers=desk.headers, json=body)
            assert response.status_code == 200, response.json
            return response.json["result"]

        first = submit()
        assert first["slices"] == expected(20, True)
        assert [row["reason"] for row in first["slices"]] == [
            "observed", "receiver_down", "observed", "unobserved", "observed"]
        hub, reader = first["receivers"]
        assert hub["role"] == "hub" and hub["board_dropped"] == 4 and hub["seq_lost"] == 2
        assert reader["link_state"] == "lost" and reader["seq_lost"] is None
        assert first["missing"] == [] and first["withheld"] == 0
        longer = submit(observations=REPORT["observations"].replace("0 20", "0 30"))
        assert longer["slices"] == expected(30, True) != first["slices"]
        desk.services["node_registry"] = registry(False)
        missing = submit()
        assert missing["slices"] == expected(20, False)
        assert missing["missing"] == [READER] and missing["withheld"] == 1
        assert missing["slices"][-1]["state"] == "unknown"
        assert missing["slices"][-1]["reason"] == "unobserved"
        reset = submit(observations=f"{HUB} 6 0 20 reset")
        assert reset["slices"][0]["reason"] == "clock_reset"
        assert desk.engine.call_count == 4


def test_expired_denied_and_invalid_inputs_do_not_reach_engine():
    with desktop() as desk:
        event = event_for(desk)
        assert desk.app.test_client().post(INVOKE, json=event).status_code == 401
        assert desk.client.post(INVOKE, json=event).status_code == 403
        remote = desk.headers | {"X-Forwarded-For": "192.0.2.1"}
        assert desk.client.post(INVOKE, json=event, headers=remote).status_code == 403

        def post(**changes):
            return desk.client.post(INVOKE, headers=desk.headers, json=event | changes)

        assert post(documentId="expired").status_code == 409
        assert post(revision=event["revision"] + 1).status_code == 409
        assert post(request=REPORT | {"op": "start"}).status_code == 409
        for change in ({"assignments": "bad"}, {"observations": f"{HUB} 6 0 5 extra"},
                       {"downtime": f"{HUB} 5 10\n" * 129}, {"assignments": "<invalid>"},
                       {"downtime": f"{HUB} 10 5"}, {"observations": f"{HUB} 6 0 inf"}):
            assert post(request=REPORT | change).status_code == 400
        desk.services["node_registry"] = None
        assert post().status_code == 503
        desk.engine.assert_not_called()


def test_empty_registry_and_no_windows_do_not_imply_measurements():
    with desktop() as desk:
        event = event_for(desk)
        desk.services["node_registry"] = NodeRegistry(dict, None)
        event["request"] = dict.fromkeys(REPORT, "")
        response = desk.client.post(INVOKE, json=event, headers=desk.headers)
        assert response.json["result"]["receivers"] == []
        assert response.json["result"]["slices"] == []


def browser_request(desk, data):
    if data.get("missing"):
        desk.services["node_registry"] = registry(False)
        return {}
    if "expected" in data:
        return dict(slices=expected(*data["expected"]), calls=desk.engine.call_count)
    path = data["path"]
    assert path in (PAGE, COMMANDS, INVOKE, DESCRIBE) or path.startswith("/work/assets/")
    response = desk.client.open(path, method="POST" if path == INVOKE else "GET",
                                headers=data["headers"], data=data["body"])
    with response:
        return dict(status=response.status_code, contentType=response.content_type,
                    body=response.get_data(as_text=True))


if __name__ == "__main__":
    with desktop() as desk:
        for line in sys.stdin:
            print(json.dumps(browser_request(desk, json.loads(line))), flush=True)
