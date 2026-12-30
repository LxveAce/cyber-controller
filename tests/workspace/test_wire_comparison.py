"""Saved Drive reports through the signed-in application, with no live providers."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, redirect_stderr
from dataclasses import replace
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest.mock import patch

import pytest

from src.core.drive import report
from src.core.drive.front import Front
from src.core.drive.store import SessionStore
from src.core.field.drive import DrivePart
from src.core.field.source import FileKind
from src.core.toolkit import survey_files
from tests.test_drive_report import sighting
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap, factory, sign_in

PAGE = "/work/reports/drive-report"
LIST = "drive-report.savedList"
READ = "drive-report.savedRead"
COMPARE = "drive-report.savedCompare"
CANCEL = "drive-report.cancelRead"


def save(store, rows, *, state="stopped", counts=None, sizes=()):
    saved = store.create("live", "private title")
    parts = tuple(DrivePart(i, f"survey-{i}.csv", FileKind.WIGLE, size, 0, None,
                            "complete", 1200) for i, size in enumerate(sizes))
    store.append(saved.id, "observations", rows)
    store.save(replace(saved, state=state, parts=parts, row_policy="full",
                       counts=counts or {"rows": len(rows)}))
    return saved.id


def imported_drive(store):
    csv = ("WigleWifi-1.6\n" + ",".join(survey_files.WIGLE_16) + "\n"
           "02:00:00:00:00:07,private,WPA2,2025-01-01 00:00:00,1,2412,-70,1,1,0,2,,,WIFI\n"
           "short row\nmissing fields\n")
    parsed = survey_files.read_survey_csv(csv)
    saved = store.create("import", "private title")
    original = store.add_original(saved.id, "private.csv", csv.encode())
    reviewed = replace(original, kind=FileKind.WIGLE, schema=parsed.header_version,
                       rows_ok=len(parsed.rows), rows_bad=len(parsed.rejected))
    store.append(saved.id, "observations", [row.observation.to_json() for row in parsed.rows])
    store.save(replace(saved, state="stopped", files=(reviewed,), counts={"rows": len(parsed.rows)}))
    return saved.id


@contextmanager
def desktop(root):
    with ExitStack() as stack:
        blocked = [stack.enter_context(patch(name, side_effect=AssertionError(name))) for name in (
            "socket.socket.connect", "socket.getaddrinfo", "serial.Serial.open",
            "serial.tools.list_ports.comports", "subprocess.Popen",
            "src.core.device_manager.DeviceManager.open_connection",
            "src.core.device_manager.DeviceManager.send_text",
            "src.core.device_manager.DeviceManager.send_bytes",
        )]
        with redirect_stderr(StringIO()):
            app = stack.enter_context(factory())
        app.config["WORKSPACE_ENABLED"] = True
        store = SessionStore(root)
        app.extensions["cc_field"]._services.update(
            drive_store=store, survey=Front(store, None, ""))
        a = save(store, [
            sighting(1, rssi=-71), sighting(1, 5, lat=40.001, rssi=-44),
            sighting(2, 10, lat=40.002, rssi=-85, auth="unknown"),
            sighting(3, 80, lat=40.003, frequency_mhz=5180, auth="WPA3", rssi=-68),
            sighting(4, 410, lat=40.004, kind="ble"),
            sighting(5, 420, lat=40.005, kind="bt"),
        ], sizes=(3, 3))
        b = save(store, [sighting(1), sighting(6, 120, frequency_mhz=5955, auth="WPA3")],
                 state="incomplete", counts={"rows": 2, "dropped": 3})
        damaged = imported_drive(store)
        hidden = save(store, [dict(sighting(8), withheld=True)])
        client, headers = sign_in(app)
        yield client, headers, store, (a, b, damaged, hidden)
    for operation in blocked:
        operation.assert_not_called()


def request_for(key, part=-1, ticket=1):
    return dict(session=key, part=part, ticket=ticket)


@pytest.fixture
def opened(tmp_path):
    with desktop(tmp_path) as (client, headers, store, ids):
        boot = bootstrap(client, PAGE)[1]
        headers["X-Workspace-Document"] = boot["documentId"]
        snapshot = client.get(COMMANDS, headers=headers).json
        assert "drive-report.compare" not in {item["id"] for item in snapshot["commands"]}

        def send(command, payload, *, access=headers, **changes):
            event = dict(id=command, request=payload, revision=boot["revision"],
                         registryRevision=snapshot["revision"], documentId=boot["documentId"])
            return client.post(INVOKE, headers=access, json=event | changes)

        yield send, store, ids, headers


def expected(store, event):
    front = Front(store, None, "")
    data = event["request"]
    if event["id"] == COMPARE:
        return report.compare(front, data["a"], data["b"])
    result = report.build_report(front, data["session"],
                                 None if data["part"] == -1 else data["part"])
    result["name"] = "[withheld]"
    return json.loads(json.dumps(result))


def test_part_cache_and_change(opened):
    send, store, (a, b, _, _), _headers = opened
    listing = send(LIST, {}).json["result"]
    assert listing["drives"].keys() >= {a, b}
    assert "private title" not in str(listing)
    with patch.object(store, "read", wraps=store.read) as reads:
        first = send(READ, request_for(a, 0)).json["result"]
        assert first["result"]["rows"] == 3 and first["result"]["overview"]["wifi"] == 2
        count = reads.call_count
        again = send(READ, request_for(a, 0)).json["result"]
        assert again["sources"]["A"]["cached"] and again["result"] == first["result"]
        assert count > 0 and reads.call_count == count
        assert send(READ, request_for(a, 1)).json["result"]["result"]["overview"]["wifi"] == 1
        saved = store.load(a)
        store.save(replace(saved, parts=(replace(saved.parts[0], rows=2), saved.parts[1])))
        fresh = send(READ, request_for(a, 0)).json["result"]
        assert fresh["result"]["rows"] == 2 and not fresh["sources"]["A"]["cached"]
        assert send(READ, request_for(a, 7)).status_code == 400


def test_the_unknown_count_follows_the_one_label_rule(opened):
    send, store, _, _headers = opened
    labels = ("[WPS][ESS]", "OPEN", "ESS", "", "garbage", "WAPI", "MGT", "802.1X", "CHEAP")
    rows = [sighting(i, auth=label) for i, label in enumerate(labels, 1)]
    counts = []
    for size in range(1, len(rows) + 1):
        sid = save(store, rows[:size])
        result = send(READ, request_for(sid)).json["result"]
        counts.append(result["sources"]["A"]["unknown"])
    assert counts == [0, 0, 1, 2, 3, 3, 3, 3, 4]


def test_bluetooth_rows_do_not_change_the_unknown_wifi_count(opened):
    send, store, _, _headers = opened
    wifi = sighting(1, auth="")
    a = save(store, [wifi])
    b = save(store, [wifi, sighting(2, kind="ble", auth=""), sighting(3, kind="bt", auth="unknown")])
    sources = send(COMPARE, dict(a=a, b=b, ticket=1)).json["result"]["sources"]
    assert sources["B"]["kinds"] == {"wifi": 1, "ble": 1, "bt": 1}
    assert (sources["A"]["unknown"], sources["B"]["unknown"]) == (1, 1)


def test_counts_grade_findings_peaks_and_estimates(opened):
    send, store, (a, _, broken, hidden), _headers = opened
    result = send(READ, request_for(a)).json["result"]
    assert result["result"] == expected(store, dict(id=READ, request=request_for(a)))
    assert "private title" not in str(result) and "02:00:" not in str(result)
    engine, source = result["result"], result["sources"]["A"]
    assert source["first_rows"] == {"2.4": [1, 3], "5": [4], "ble": [5], "bt": [6]}
    assert source["break_rows"] == [5]
    assert (source["sources"], source["kinds"]) == ({"import": 6}, {"wifi": 4, "ble": 1, "bt": 1})
    assert engine["overview"]["devices"] == 5
    assert [(r["band"], r["count"]) for r in engine["signal"]["bands"]] == [("2.4", 2), ("5", 1)]
    assert (source["unknown"], engine["score"], engine["grade"]) == (1, 53, "D")
    assert any("WPS" in line for line in engine["findings"])
    assert (source["weakest"], source["strongest"], source["signals"]) == (-85, -44, 3)
    assert [r["count"] for r in engine["signal"]["bins"]] == [1, 0, 1, 0, 1, 0]
    trip = engine["journey"]
    assert source["breaks"] == 1 and trip["duration_s"] == 420
    assert trip["distance_km"] == pytest.approx(0.445, abs=0.001)
    assert trip["average_kmh"] > 0 and trip["busiest_minute"]["count"] == 2
    partial = send(READ, request_for(broken)).json["result"]
    assert partial["partial"] and partial["result"]["damaged_rows"] == 2
    assert partial["sources"]["A"]["files"] == [
        dict(format="wigle", origin="upload", accepted=1, rejected=2)]
    assert "private" not in str(partial)
    withheld = send(READ, request_for(hidden)).json["result"]
    assert withheld["state"] == "withheld" and withheld["withheld"] == 1 and "result" not in withheld


def test_partial_observations_preserve_valid_rows(opened):
    send, store, _, _headers = opened
    record = save(store, [sighting(7), {"broken": True}], counts={"rows": 3})
    partial = send(READ, request_for(record)).json["result"]
    assert partial["partial"] and partial["result"]["state"] == "damaged"
    assert partial["result"]["rows"] == 1 and partial["result"]["damaged_rows"] == 2


def test_lap_direction_denominators_and_loss(opened):
    send, store, (a, b, damaged, _), _headers = opened
    for x, y in [(a, b), (b, a), (a, damaged)]:
        reply = send(COMPARE, dict(a=x, b=y, ticket=1)).json["result"]
        assert reply["result"] == report.compare(Front(store, None, ""), x, y)
        assert reply["partial"]
        if y == damaged:
            assert reply["state"] == "damaged" and reply["sources"]["B"]["damaged"] == 2
            continue
        low, mid, high = reply["result"]["bands"]
        assert (low["shared"], low["union"], low["regression"]) == (1, 2, x == a)
        assert low["shared_fraction"] == (0.5 if x == a else 1)
        assert mid["a"] == int(x == a) and high["a"] == int(x == b)
        short = reply["sources"]["B" if x == a else "A"]
        assert short["rate_seconds"]["6"] == 120 and short["dropped"] == 3
        assert short["incomplete"] and (high["a_per_minute"] or high["b_per_minute"]) == 0.5


def test_no_read_on_stale_denied_or_unlisted_selection(opened):
    send, store, (a, b, _, _), headers = opened
    with (patch.object(store, "read", wraps=store.read) as rows,
          patch.object(report, "compare", wraps=report.compare) as compare,
          patch.object(report, "build_report", wraps=report.build_report) as build):
        for cmd, payload in ((READ, request_for(a)), (COMPARE, dict(a=a, b=b, ticket=1)), (LIST, {})):
            assert send(cmd, payload, revision=0).status_code == 409
            assert send(cmd, payload, registryRevision="expired").status_code == 409
            assert send(cmd, payload, access={}).status_code == 403
            remote = headers | {"Forwarded": "for=192.0.2.1"}
            assert send(cmd, payload, access=remote).status_code == 403
        assert send(READ, request_for("../unlisted")).status_code == 403
        assert send(COMPARE, dict(a=a, b=a, ticket=2)).status_code == 400
        assert send(CANCEL, {"ticket": 1}, access=remote).status_code == 403
        rows.assert_not_called()
        compare.assert_not_called()
        build.assert_not_called()


@contextmanager
def paused_read():
    entered = Event()
    scan = report._scan

    def pause(store, saved, target, part, cancelled):
        entered.set()
        assert cancelled.__self__.wait(10)
        return scan(store, saved, target, part, cancelled)

    with patch.object(report, "_scan", pause), ThreadPoolExecutor(1) as worker:
        yield entered, worker


def test_cancel_matches_only_the_active_ticket(opened):
    send, _, (a, b, *_), _headers = opened
    for ticket, key in enumerate((a, b), 1):
        with paused_read() as (entered, worker):
            pending = worker.submit(send, READ, request_for(key, ticket=ticket))
            assert entered.wait(5)
            assert send(CANCEL, {"ticket": ticket + 1}).json["result"]["state"] == "idle"
            assert send(CANCEL, {"ticket": ticket}).json["result"]["state"] == "cancelled"
            assert pending.result().json["result"]["state"] == "cancelled"


def serve(root):
    with desktop(root) as (client, _, store, ids), ExitStack() as stack:
        print(json.dumps({"ids": ids}), flush=True)
        pending = None
        for line in sys.stdin:
            message = json.loads(line)
            path = message["path"]
            assert path.startswith(("/work/assets/", "/api/drive/sessions?view=diagnostics&")) or path in {
                PAGE, COMMANDS, INVOKE}
            event = json.loads(message["data"]) if path == INVOKE else None
            if event:
                assert event["id"] in {READ, LIST, COMPARE, CANCEL}
            action = message.pop("action")
            if action == "append":
                saved = store.load(ids[1])
                store.append(saved.id, "observations", [sighting(9, 200)])
                store.save(replace(saved, counts={"rows": 3, "dropped": 3}))
            if action == "hold":
                pause = paused_read()
                entered, worker = stack.enter_context(pause)
                pending = worker.submit(client.open, **message)
                assert entered.wait(5)
                print(json.dumps({"paused": True}), flush=True)
                continue
            if action == "stale":
                event["revision"] += 1
                message["data"] = json.dumps(event)
            if action == "deny":
                message["headers"]["Forwarded"] = "for=192.0.2.1"
            with (patch.object(report, "compare", wraps=report.compare) as compare,
                  patch.object(report, "build_report", wraps=report.build_report) as build):
                response = client.open(**message)
                calls = compare.call_count + build.call_count
            if event and event["id"] in (READ, COMPARE):
                if response.status_code == 200:
                    result = response.json["result"]
                    if result["state"] == "withheld":
                        assert calls == 0
                    else:
                        assert calls == 1 and result["result"] == expected(store, event)
                else:
                    assert calls == 0
            if pending:
                assert event["id"] == CANCEL
                held = pending.result()
                assert held.json["result"]["state"] == "cancelled"
                print(json.dumps({"cancelled": held.json}), flush=True)
                pending = None
                stack.close()
            print(json.dumps(dict(status=response.status_code, contentType=response.content_type,
                                  body=response.get_data(as_text=True))), flush=True)


if __name__ == "__main__":
    with TemporaryDirectory() as folder:
        serve(Path(folder))
