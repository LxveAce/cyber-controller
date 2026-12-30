"""Live Bluetooth reports through the signed-in shell. No device sends, journal or live scan."""

import json
import sys
from contextlib import contextmanager, nullcontext
from unittest.mock import Mock, patch

import pytest

from src.core.observe.feed import Heard, Link
from src.core.observe.store import Caps, Kind, ObservationStore, ReportId
from src.core.recon.model import Scan
from src.core.recon.radio import MODES
from src.protocols.events import BleReport, BleSeen, Mac, ReportForm
from src.ui.web import gate_api
from src.ui.web.workspace.handlers import wire_ble_reports
from src.ui.web.workspace.kit import commands, routes
from tests.workspace.test_dispatch import COMMANDS, INVOKE, bootstrap
from tests.workspace.test_wire_fleet import desktop

PAGE = "/work/scan/ble"
READ = "ble.liveReports"
REMOVE = "ble.removeReport"
CLEAR = "ble.clearLiveReports"
STOP = "ble.stopSurvey"
ADDRESS = "02:00:00:00:00:01"
FIRST = "20250101-102030-abcd"
SECOND = "20250101-102030-1234"
WIFI = "20250101-102030-5678"
NEWEST = {"offset": 0, "sort": "recent", "down": True}
#: The minute the browser test stops its page clock at, so both sides give the same ages.
NOW = 1735689660.0


def heard(seq=1, *, ago=0.0, port="USB-1", session=1, firmware="reader-1"):
    return Heard(session=session, seq=seq, port=port, firmware=firmware, link=Link.WIRED,
                 at=float(seq), wall=NOW - ago)


def device(number=1, **more):
    text = f"02{number:010X}"
    address = Mac(":".join(text[at:at + 2] for at in range(0, 12, 2)))
    return BleSeen(**{**dict(address=address, address_type="", name=None, name_hex=None, label="",
                             rssi=None, company=None, appearance=None, seen_as=""), **more})


def report(**more):
    return BleReport(**{**dict(label="Tracker", rssi=-60, form=ReportForm.LIVE, run=None,
                               number=None, label_truncated=False), **more})


def seed(store):
    """One device two readings old with markup for a name, one whose name looks like a secret, and
    two reports a board gave no address for."""
    store.take(device(1, name="<img src=x>", company=76, rssi=-70), heard(1, ago=12))
    store.take(device(1, rssi=0), heard(2, ago=2))
    store.take(device(2, name="password=privateword"), heard(3, ago=1))
    store.take(report(label="Device: " + ADDRESS, rssi=-53), heard(4, ago=1))
    store.take(report(label="password=privateword", rssi=-65), heard(5))


class Live:
    """The signed-in Bluetooth page over a live store of its own."""

    def __init__(self, desk, service):
        self.desk, self.service, self.client = desk, service, desk.client
        self.app = desk.client.application
        self.boot = bootstrap(self.client, PAGE)[1]

    def event(self, command, request):
        return dict(id=command, documentId=self.boot["documentId"], revision=self.boot["revision"],
                    registryRevision=self.client.get(COMMANDS).json["revision"], request=request)

    def send(self, command, request, decision=None, **changes):
        extra = {"X-Workspace-Decision": decision,
                 "X-Workspace-Confirm": "true"} if decision else {}
        return self.client.post(INVOKE, headers=self.desk.headers | extra,
                                json=self.event(command, request) | changes)

    def read(self, **request):
        reply = self.send(READ, NEWEST | request)
        assert reply.status_code == 200, reply.json
        return reply.json["result"]

    def review(self, command, request):
        reply = self.send(command, request)
        assert reply.status_code == 428, reply.json
        return reply.json


@contextmanager
def session(caps=Caps(), *, store=True, recon=True):
    with (desktop() as desk, patch.object(wire_ble_reports, "time", lambda: NOW)):
        app = desk.client.application
        if store:
            desk.store = app.extensions["cc_observed"] = ObservationStore(caps)
        older = Mock(side_effect=AssertionError("The page reads the live store alone."))
        app.view_functions.update(api_analyzers=older, api_ble_observations=older)
        app.extensions["cc_analyzers"].now = older
        running = [Scan(id=key, engine="radio", command=MODES[mode].command, scanner=board)
                   for key, mode, board in [(FIRST, "bluetooth", "USB-1"),
                                            (SECOND, "bluetooth", "USB-2"),
                                            (WIFI, "wifi", "USB-3")]]
        service = Mock(spec=["list", "exists", "get", "cancel", "boards", "admit"])
        service.boards.return_value = []
        service.list.return_value = running
        scans = {scan.id: scan for scan in running}
        service.exists.side_effect = scans.__contains__
        service.get.side_effect = lambda key: (scans[key], None)
        service.cancel.return_value = True
        app.extensions.pop("cc_recon", None)
        if recon:
            app.extensions["cc_recon"] = service
        yield Live(desk, service)
        older.assert_not_called()


def test_the_page_reads_the_live_store_and_neither_older_list():
    with session() as page:
        seed(page.desk.store)
        listed = {c["id"]: c["dangerClass"] for c in page.client.get(COMMANDS).json["commands"]
                  if c["page"] == "ble"}
        assert listed == {READ: ["READ"], REMOVE: ["ERASES"], CLEAR: ["ERASES"], STOP: ["STOP"],
                          "ble.startSurvey": ["TX", "WRITES"]}
        assert page.client.post(INVOKE, json=page.event(READ, NEWEST)).status_code == 403
        reply = page.send(READ, NEWEST)
        assert reply.status_code == 200 and b"privateword" not in reply.data
        assert reply.json["again"] == 3
        data = reply.json["result"]
        assert data.keys() == {"now", "devices", "reports", "deviceCounts", "reportCounts",
                               "available", "boards", "running", "latest", "startReason"}
        assert data["now"] == NOW and data["available"] is True
        assert data["devices"]["total"] == 2 and data["devices"]["next"] is None
        named, first = data["devices"]["rows"]
        assert named["rssi"] is None and named["samples"] == [] and "<secret>" in named["name"]
        assert first == {
            "addr": ADDRESS, "name": "<img src=x>", "label": "", "vendor": "Apple, Inc.",
            "nameIncomplete": False, "labelIncomplete": False,
            "first_seen": NOW - 12, "last_seen": NOW - 2, "rssi": 0, "boardsGone": 0,
            "seenBy": [{"port": "USB-1", "firmware": "reader-1", "session": 1, "last": NOW - 2,
                        "count": 2, "rssi": 0}],
            "samples": [{"at": NOW - 12, "rssi": -70}, {"at": NOW - 2, "rssi": 0}]}
        assert data["reports"]["total"] == 2 and data["reports"]["next"] is None
        latest, label = data["reports"]["rows"]
        assert "<secret>" in latest["label"] and latest["observation_id"] == "1:5"
        # A label that spells an address is still only a label.
        assert label["label"] != ADDRESS and label == {
            "observation_id": "1:4", "addressable": False, "label": label["label"],
            "label_truncated": False, "rssi": -53, "device_source": "USB-1",
            "observed_at": "2025-01-01T00:00:59+00:00", "format": "live", "connection_epoch": 1,
            "scan_epoch": None, "reported_index": None}
        assert [run["runId"] for run in data["running"]] == [FIRST, SECOND]
        page.service.cancel.assert_not_called()


def test_an_empty_table_is_not_a_missing_one_and_a_survey_can_still_be_stopped():
    with session() as page:
        data = page.read()
        assert data["available"] and data["devices"]["rows"] == data["reports"]["rows"] == []
        assert data["deviceCounts"] == {"held": 0, "cap": 4096, "dropped": 0, "removed": 0}
        assert data["reportCounts"] == {"held": 0, "cap": 200, "dropped": 0, "removed": 0}
    with session(store=False) as page:
        data = page.read()
        assert data["available"] is False
        assert data["devices"] == data["reports"] == {"rows": [], "total": 0, "next": None}
        assert data["deviceCounts"] is data["reportCounts"] is None
        assert [run["runId"] for run in data["running"]] == [FIRST, SECOND]
        assert page.send(STOP, {"runId": FIRST}).status_code == 200
        for command, request in ((REMOVE, {"record": "1:1"}), (CLEAR, {})):
            reply = page.send(command, request)
            assert (reply.status_code, reply.json["code"]) == (503, "unavailable")
    with session(recon=False) as page:
        seed(page.desk.store)
        data = page.read()
        assert data["running"] is None and data["boards"] == data["latest"] == []
        assert data["devices"]["total"] == 2


def test_a_failed_read_of_the_store_is_said_and_not_shown_as_an_empty_list():
    with session() as page:
        with patch.object(page.desk.store, "table", side_effect=RuntimeError("privateword")):
            reply = page.send(READ, NEWEST)
        assert reply.status_code == 503 and "result" not in reply.json
        assert b"privateword" not in reply.data


def test_each_board_that_heard_a_device_keeps_its_own_reading():
    with session() as page:
        store = page.desk.store
        store.take(device(1, rssi=-40), heard(1, ago=9))
        store.take(device(1), heard(1, ago=7, port="USB-2", session=2, firmware="reader-2"))
        row, = page.read()["devices"]["rows"]
        assert row["rssi"] == -40 and row["boardsGone"] == 0
        assert [(seen["port"], seen["session"], seen["count"], seen["rssi"])
                for seen in row["seenBy"]] == [("USB-2", 2, 1, None), ("USB-1", 1, 1, -40)]
        # The same port in a new session takes the place of its older one.
        store.take(device(1, rssi=-50), heard(1, ago=6, session=3))
        row, = page.read()["devices"]["rows"]
        assert [(seen["port"], seen["session"], seen["count"], seen["rssi"])
                for seen in row["seenBy"]] == [("USB-1", 3, 1, -50), ("USB-2", 2, 1, None)]
        for number in range(3, 12):
            store.take(device(1), heard(1, ago=5, port=f"USB-{number}", session=number + 1))
        row, = page.read()["devices"]["rows"]
        assert [seen["port"] for seen in row["seenBy"]] == [f"USB-{n}" for n in range(11, 3, -1)]
        assert row["boardsGone"] == 3


def test_a_part_of_a_name_is_never_given_as_a_name():
    with session() as page:
        store = page.desk.store
        store.take(device(0xAB, name="", label="Desk lamp"), heard(1))
        store.take(device(0xAB, name="Lamp of so", name_incomplete=True), heard(2))
        store.take(device(2, name="Whole"), heard(3))
        store.take(device(2, name="Wh", name_incomplete=True), heard(4))
        store.take(device(3, name="Sta", name_incomplete=True, label="Cut la",
                          label_incomplete=True), heard(5))
        store.take(device(4, name="Beg", name_incomplete=True), heard(6))
        store.take(device(4, name="Beginning", name_hex="426567696E6E696E67"), heard(7))
        reply = page.send(READ, NEWEST)
        rows = {row["addr"][-2:]: (row["name"], row["label"], row["nameIncomplete"],
                                   row["labelIncomplete"])
                for row in reply.json["result"]["devices"]["rows"]}
        assert rows == {"ab": ("", "Desk lamp", False, False), "02": ("Whole", "", False, False),
                        "03": ("", "", True, True), "04": ("Beginning", "", False, False)}
        for raw in (b"Sta", b"Lamp of so", b"Cut la", b"426567", b"name_hex", b"02:00:00:00:00:AB"):
            assert raw not in reply.data


def test_the_maker_is_the_last_company_a_board_gave():
    with session() as page:
        for company, maker in ((0x0C19, "Arlo Technologies, Inc."), (0x02F2, "GoPro, Inc."),
                               (None, "GoPro, Inc."), (0, "Ericsson AB")):
            page.desk.store.take(device(1, company=company), heard(1))
            row, = page.read()["devices"]["rows"]
            assert row["vendor"] == maker


def test_reports_keep_their_own_identity_and_say_what_the_board_left_out():
    with session() as page:
        store = page.desk.store
        store.take(report(run=7, number=0, form=ReportForm.LIST, rssi=0), heard(1))
        store.take(report(label="Trac", label_truncated=True), heard(1, session=2, port="USB-2"))
        second, first = page.read()["reports"]["rows"]
        assert (first["observation_id"], second["observation_id"]) == ("1:1", "2:1")
        assert (first["scan_epoch"], first["reported_index"], first["rssi"]) == (7, 0, 0)
        assert second["scan_epoch"] is second["reported_index"] is None
        assert second["label_truncated"] and not first["label_truncated"]
        assert [row["device_source"] for row in (first, second)] == ["USB-1", "USB-2"]


def test_each_table_counts_its_own_losses():
    with session(Caps(ble=2, ble_reports=2)) as page:
        store = page.desk.store
        for number in (1, 2, 3):
            store.take(device(number), heard(number))
        for seq in range(4, 9):
            store.take(report(), heard(seq))
        data = page.read()
        assert data["deviceCounts"] == {"held": 2, "cap": 2, "dropped": 1, "removed": 0}
        assert data["reportCounts"] == {"held": 2, "cap": 2, "dropped": 3, "removed": 0}
        assert [row["addr"][-2:] for row in data["devices"]["rows"]] == ["03", "02"]
        assert [row["observation_id"] for row in data["reports"]["rows"]] == ["1:8", "1:7"]
        assert store.forget(Kind.BLE_REPORT, ReportId(1, 8)) == 1
        counts = {"held": 1, "cap": 2, "dropped": 3, "removed": 1}
        assert page.read()["reportCounts"] == counts
        assert page.read(offset=128, sort="rssi", down=False)["reportCounts"] == counts


def walk(page, **request):
    """Every device address, following the offered next windows."""
    found, ask = [], NEWEST | request
    while ask:
        devices = page.read(**ask)["devices"]
        assert len(devices["rows"]) <= 128
        found += [row["addr"] for row in devices["rows"]]
        offer = devices["next"]
        assert offer is None or offer["$offer"] == READ
        ask = offer and offer["fixed"]
    return found


def test_a_long_device_table_is_read_in_windows_and_sorted_whole():
    with session() as page:
        store = page.desk.store
        for number in range(1, 258):
            # The strongest readings are spread over the whole table, and every tenth has none.
            rssi = None if number % 10 == 0 else -(number * 37 % 97)
            store.take(device(number, rssi=rssi, name=f"Dev {number}"),
                       heard(number, ago=257 - number))
        data = page.read(offset=128)
        assert data["devices"]["total"] == 257 and len(data["devices"]["rows"]) == 128
        assert data["devices"]["rows"][0]["name"] == "Dev 129"
        last = page.read(offset=256)["devices"]
        assert [row["name"] for row in last["rows"]] == ["Dev 1"] and last["next"] is None
        newest = walk(page)
        assert len(set(newest)) == 257 and walk(page, down=False) == newest[::-1]

        def signal(address):
            row = store.row(Kind.BLE, Mac(address.upper()))
            return row.rssi

        for down in (False, True):
            order = walk(page, sort="rssi", down=down)
            given = [address for address in order if signal(address) is not None]
            assert order[:len(given)] == given and len(given) == 232
            assert given == sorted(sorted(given), key=signal, reverse=down)
            assert order[len(given):] == sorted(order[len(given):])
        names = walk(page, sort="name", down=False)
        assert names == walk(page, sort="addr", down=False) == sorted(newest)
        assert walk(page, sort="last", down=True) == newest[::-1]
        assert walk(page, sort="first", down=False) == newest
        assert page.read(offset=384)["devices"] == {"rows": [], "total": 257, "next": None}


def test_a_sort_follows_what_a_person_reads():
    with session() as page:
        store = page.desk.store
        store.take(device(1, name="Dev 10", company=0x02F2), heard(1))
        store.take(device(2, label="dev 9"), heard(2))
        store.take(device(3, name="N", name_incomplete=True), heard(3))
        store.take(device(4, name="Dev 2", company=76), heard(4))
        for seq, port in enumerate(("USB-2", "USB-3"), 5):
            store.take(device(1), heard(seq, port=port, session=seq))

        def order(**request):
            return [row["addr"][-1] for row in page.read(**request)["devices"]["rows"]]

        assert order(sort="name", down=False) == ["4", "2", "1", "3"]
        assert order(sort="name", down=True) == ["1", "2", "4", "3"]
        assert order(sort="vendor", down=False) == ["4", "1", "2", "3"]
        assert order(sort="vendor", down=True) == ["1", "4", "2", "3"]
        assert order(sort="heardBy", down=True) == ["1", "2", "3", "4"]


@pytest.mark.parametrize(("change", "field"), [
    ({"offset": -1}, "offset"), ({"offset": 4097}, "offset"), ({"offset": "0"}, None),
    ({"down": 1}, None), ({"sort": "trace"}, "sort"), ({"sort": "privateword"}, "sort"),
    ({"extra": 1}, None),
])
def test_a_read_outside_its_bounds_is_refused_and_names_the_field(change, field):
    with session() as page:
        reply = page.send(READ, NEWEST | change)
        assert 400 <= reply.status_code < 500 and reply.json["refused"]
        if field:
            assert (reply.json["code"], reply.json["field"]) == ("invalid", field)


def test_a_trace_holds_only_real_readings_of_the_last_minute():
    with session() as page:
        store = page.desk.store
        store.take(device(1, rssi=-99), heard(1, ago=61))
        for seq in range(13):
            store.take(device(1, rssi=0 if seq == 12 else -80 + seq), heard(2 + seq, ago=13 - seq))
        store.take(device(1), heard(20))
        store.take(device(2, rssi=-30), heard(21, ago=61))
        for number in range(3, 12):
            store.take(device(number, rssi=-number), heard(20 + number))
        rows = {row["addr"][-2:]: row for row in page.read()["devices"]["rows"]}
        assert [sample["rssi"] for sample in rows["01"]["samples"]] == [*range(-79, -68), 0]
        assert [sample["at"] for sample in rows["01"]["samples"]] == [
            NOW - ago for ago in range(12, 0, -1)]
        assert rows["01"]["rssi"] == 0 and rows["01"]["seenBy"][0]["rssi"] == 0
        assert rows["02"]["rssi"] == -30 and rows["02"]["samples"] == []
        assert all(len(row["samples"]) == 1 for key, row in rows.items() if key not in ("01", "02"))


def test_every_kept_report_is_given_once_and_newest_first():
    with session() as page:
        for seq in range(1, 204):
            page.desk.store.take(report(), heard(seq))
        reports = page.read()["reports"]
        assert reports["total"] == 200 and reports["next"] is None
        assert [row["observation_id"] for row in reports["rows"]] == [
            f"1:{seq}" for seq in range(203, 3, -1)]


def test_the_manifests_say_what_the_handler_declares():
    def told(path):
        return json.loads((routes.ROOT / path).read_text("utf-8"))

    manifest = told("pages/scan/ble/wire-ble-reports.json")
    bindings = told("handlers/wire_ble_reports.json")["bindings"]
    items = {item["id"]: item for item in manifest["commands"]}
    bound = {row["id"]: row for row in bindings}
    declared = {command.id: command for command in commands.collect(wire_ble_reports)}
    assert set(declared) == {READ, REMOVE, CLEAR}
    for key, command in declared.items():
        assert commands.item_of(command, key) == items[key]
        assert bound[key]["classes"] == list(command.classes)
    assert {key: bound[key].get("freeText") for key in declared} == {
        READ: ["sort"], REMOVE: ["record"], CLEAR: None}
    assert {key: manifest["replaces"][key] for key in declared} == {
        READ: "ble.refresh", REMOVE: "ble.remove", CLEAR: "ble.clearReports"}


def audited(page):
    return patch.object(page.desk.field, "audit", wraps=page.desk.field.audit)


def lines(audit, action):
    return [call.kwargs for call in audit.call_args_list if call.args[0] == action]


def test_a_reviewed_removal_takes_only_the_chosen_report():
    with session() as page:
        store = page.desk.store
        store.take(device(1, rssi=-40), heard(1))
        for seq, port in ((2, "USB-1"), (3, "USB-2")):
            store.take(report(), heard(seq, port=port))
        with audited(page) as audit:
            asked = page.review(REMOVE, {"record": "1:2"})
            assert "1:2" in asked["consequences"] and "USB-1" in asked["consequences"]
            assert store.table(Kind.BLE_REPORT).held == 2
            reply = page.send(REMOVE, {"record": "1:2"}, asked["decision"])
        assert reply.status_code == 200 and reply.json["result"] == {"removed": 1}
        line, = lines(audit, "ble_report_removed")
        assert line["observation_id"] == "1:2" and line["subjects"] == ("ble-report:1:2",)
        data = page.read()
        assert [row["observation_id"] for row in data["reports"]["rows"]] == ["1:3"]
        assert data["reportCounts"] == {"held": 1, "cap": 200, "dropped": 0, "removed": 1}
        assert len(data["devices"]["rows"][0]["samples"]) == 1


def test_no_report_goes_without_a_review_of_that_report():
    with session() as page:
        store = page.desk.store
        for seq in (1, 2):
            store.take(report(), heard(seq))
        chosen = {"record": "1:1"}
        with audited(page) as audit:
            for bad in ("", "1", "0:1", "1:0", "01:1", "1:1 ", "1:1:1", "1:" + "9" * 20, "a:b"):
                reply = page.send(REMOVE, {"record": bad})
                assert (reply.status_code, reply.json["field"]) == (400, "record")
            assert page.send(REMOVE, {}).json["refused"]
            assert page.client.post(INVOKE, json=page.event(REMOVE, chosen)).status_code == 403
            assert page.send(REMOVE, chosen, documentId="expired").status_code == 409
            assert page.send(REMOVE, chosen, revision=None).status_code == 409
            assert page.send(REMOVE, chosen, "made-up").status_code == 403
            # A review that is cancelled is never sent back.
            page.review(REMOVE, chosen)
            changed = page.review(REMOVE, chosen)["decision"]
            assert page.send(REMOVE, {"record": "1:2"}, changed).status_code == 403
            assert page.send(REMOVE, chosen, changed).status_code == 403
            assert store.table(Kind.BLE_REPORT).held == 2

            gone = page.review(REMOVE, chosen)["decision"]
            store.forget(Kind.BLE_REPORT, ReportId(1, 1))
            reply = page.send(REMOVE, chosen, gone)
            assert (reply.status_code, reply.json["code"]) == (409, "conflict")
            assert "gone" in reply.json["error"]
            assert page.send(REMOVE, chosen).status_code == 409
            assert lines(audit, "ble_report_removed") == []

            used = page.review(REMOVE, {"record": "1:2"})["decision"]
            store.take(report(), heard(3))
            assert page.send(REMOVE, {"record": "1:2"}, used).status_code == 200
            assert page.send(REMOVE, {"record": "1:2"}, used).status_code in (403, 409)
        assert [row.id.seq for row in store.table(Kind.BLE_REPORT).rows] == [3]


def test_a_report_evicted_between_the_last_check_and_the_removal_is_not_called_removed():
    with session() as page:
        page.desk.store.take(report(), heard(1))
        decision = page.review(REMOVE, {"record": "1:1"})["decision"]
        with (audited(page) as audit,
              patch.object(page.desk.store, "forget", return_value=0) as forget):
            reply = page.send(REMOVE, {"record": "1:1"}, decision)
        assert (reply.status_code, reply.json["code"]) == (409, "conflict")
        forget.assert_called_once_with(Kind.BLE_REPORT, ReportId(1, 1))
        assert lines(audit, "ble_report_removed") == []


def test_a_clear_takes_every_report_there_at_the_confirmation_and_nothing_else():
    with session(Caps(ble_reports=2)) as page:
        store = page.desk.store
        store.take(device(1, rssi=-40), heard(1))
        for seq in (2, 3, 4):
            store.take(report(), heard(seq))
        store.forget(Kind.BLE_REPORT, ReportId(1, 3))
        with audited(page) as audit:
            asked = page.review(CLEAR, {})
            assert ("Clear all live scan reports present when you confirm, including new arrivals? "
                    "This resets the report counts. Saved history and surveys stay unchanged."
                    ) in asked["consequences"]
            store.take(report(), heard(5))
            reply = page.send(CLEAR, {}, asked["decision"])
        assert reply.status_code == 200 and reply.json["result"] == {"removed": 2}
        line, = lines(audit, "ble_reports_cleared")
        assert line["count"] == "2" and line["subjects"] == ("ble-reports:live",)
        data = page.read()
        assert data["reports"]["rows"] == []
        assert data["reportCounts"] == {"held": 0, "cap": 2, "dropped": 0, "removed": 0}
        assert data["deviceCounts"]["held"] == 1
        assert len(data["devices"]["rows"][0]["samples"]) == 1
        page.service.cancel.assert_not_called()


def test_a_viewer_reads_the_lists_and_erases_nothing():
    locked = {**gate_api.state(), "locked": True}
    with session() as page, patch("src.ui.web.gate_api.state", return_value=locked):
        seed(page.desk.store)
        listed = {c["id"] for c in page.client.get(COMMANDS).json["commands"] if c["page"] == "ble"}
        assert listed == {READ}
        assert page.read()["reports"]["total"] == 2
        assert page.send(REMOVE, {"record": "1:4"}).status_code == 403
        assert page.send(CLEAR, {}).status_code == 403
        assert page.desk.store.table(Kind.BLE_REPORT).held == 2


def test_only_running_bluetooth_surveys_can_be_stopped():
    with session() as page:
        def stop(key, **changes):
            return page.send(STOP, {"runId": key}, **changes)

        service = page.service
        assert stop(FIRST, documentId="expired").status_code == 409
        assert stop(FIRST, revision=None).status_code == 409
        assert stop(WIFI).status_code == 409
        assert stop("../").status_code == 409
        service.cancel.assert_not_called()
        assert stop(SECOND, revision=0).json["result"]["state"] == "stopping"
        service.cancel.assert_called_once_with(SECOND)
        service.cancel.return_value = False
        assert stop(FIRST).status_code == 409


def bench(store):
    store.take(device(1, rssi=-61, name="Bench"), heard(6))


def two_boards(store):
    """The seeded device heard by a second board that gave no reading, and by more than fit."""
    for number in range(2, 11):
        store.take(device(1), heard(6, port=f"USB-{number}", session=number, firmware="reader-2"))
    store.take(device(3, name="Sta", name_incomplete=True, label="Shelf"), heard(7))
    store.take(report(label="Cut sho", label_truncated=True), heard(8))


def many(store):
    for number in range(1, 258):
        store.take(device(number, name=f"Dev {number}", rssi=-(number % 90) - 1), heard(number))
    for seq in range(300, 500):
        store.take(report(label=f"Report {seq}"), heard(seq))


def shrink(store):
    """The table emptied and filled again with fewer devices than one page had offered."""
    store.forget(Kind.BLE)
    for number in range(1, 141):
        store.take(device(number, name=f"Dev {number}"), heard(number))


#: What a browser test can make happen just before one of its requests is answered.
STEPS = {
    "bench": bench, "boards": two_boards, "many": many, "shrink": shrink,
    "evict": lambda store: store.forget(Kind.BLE_REPORT, ReportId(1, 5)),
    "arrive": lambda store: store.take(report(label="New arrival"), heard(9)),
}


if __name__ == "__main__":
    locked = {**gate_api.state(), "locked": True}
    with (session() as page, patch("src.ui.web.gate_api.state", return_value=locked)
          if sys.argv[1:] == ["viewer"] else nullcontext()):
        store = page.desk.store
        seed(store)
        for message in sys.stdin:
            request = json.loads(message)
            path = request["path"]
            assert path in (PAGE, INVOKE, COMMANDS) or path.startswith("/work/assets/")
            if request.get("step") == "away":
                del page.app.extensions["cc_observed"]
            elif request.get("step"):
                STEPS[request["step"]](store)
            with page.client.open(path, method=request["method"], headers=request["headers"],
                                  data=request["body"]) as response:
                reply = dict(status=response.status_code, contentType=response.content_type,
                             body=response.get_data(as_text=True))
                print(json.dumps(reply), flush=True)
