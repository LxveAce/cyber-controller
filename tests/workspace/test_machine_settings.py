"""This computer's settings through the signed-in workspace and the older settings routes."""

import json
import sys
from contextlib import contextmanager
from itertools import permutations
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import pytest

from src.config import settings
from src.core.storage import paths
from src.models.device import Device
from src.ui.web import gate_api
from src.ui.web.app import create_app
from src.ui.web.workspace.kit import providers
from tests.workspace.bench import INVOKE, Bench
from tests.workspace.test_dispatch import COMMANDS, bootstrap
from tests.workspace.test_wire_appearance import STATE, workspace

PAGE = "/work/settings/preferences"
COMMAND = "machine.ports"


def unexpected(*args, **kwargs):
    pytest.fail("A port listing tried to connect, transfer data, flash or write settings")


@contextmanager
def computer(root):
    def guarded(devices, engine, *args, **kwargs):
        engine.flash.side_effect = engine.flash_outcome.side_effect = unexpected
        return create_app(devices, engine, *args, **kwargs)

    file = paths.file
    with (patch.object(paths, "file", lambda name: root / "settings.json"
                       if name == "settings" else file(name)),
          patch("tests.workspace.test_dispatch.create_app", guarded),
          workspace(root) as (app, client, _)):
        field = app.extensions["cc_field"]
        scan = Mock(return_value=[])
        with (
            patch.object(field.device_manager, "scan_ports", scan),
            patch.object(field.device_manager, "open_connection", unexpected),
            patch("serial.Serial.open", unexpected),
            patch("src.core.flash_core.download_to", unexpected),
            patch("src.core.self_update.download_asset", unexpected),
            patch("src.core.update_checker.fetch_releases_bounded", unexpected),
            patch.object(settings, "save_settings", unexpected),
        ):
            yield client, field, scan


@pytest.fixture
def machine(tmp_path):
    with computer(tmp_path) as (client, field, scan):
        yield Bench(client, "preferences"), field, scan


def test_only_a_press_scans_and_only_public_port_details_are_shown(machine):
    bench, _, scan = machine
    item = next(row for row in bench.snapshot()["commands"] if row["id"] == COMMAND)
    assert item["roles"] == ["operator"] and item["prerequisites"] == []
    assert item["context"] == ["document"] and item["dangerClass"] == ["READ"]
    assert item["menuPath"] == ["Tools", "Settings", "This computer", "Refresh ports"]
    panel, = [p for p in bench.description()["panels"] if p["name"] == "machine"]
    assert panel["title"] == "This computer"
    assert {entry["id"]: entry["load"] for entry in panel["commands"]} == {
        "machine.read": "open", COMMAND: "press", "machine.port": "press",
        "machine.serial": "press", "machine.flash": "press",
    }
    scan.assert_not_called()
    scan.return_value = [
        Device("COM10", description="x" * 70),
        Device("COM9", description="USB\nboard\0", serial_number="private"),
        Device("COM9", description="Duplicate"),
        Device("/dev/ttyUSB0", description="Adapter"),
        *(Device(port) for port in ("", " COM2", "COM3 ", "C\nOM4", "a" * 65)),
    ]
    reply = bench.send(COMMAND, confirm=False)
    assert reply.state == "done" and not reply.review
    for row in reply.result["rows"]:
        offer = row.pop("prefer")
        assert offer["$offer"] == "machine.port" and offer["fixed"] == {"preference": row["port"]}
    assert reply.result == dict(state="listed", message="3 ports found.", rows=[
        dict(id="/dev/ttyUSB0", port="/dev/ttyUSB0", name="Adapter"),
        dict(id="COM9", port="COM9", name="USB board"),
        dict(id="COM10", port="COM10", name="x" * 64),
    ])
    scan.assert_called_once_with()


def test_failure_is_not_an_empty_scan_and_the_next_press_scans_again(machine):
    bench, _, scan = machine
    scan.side_effect = [OSError("private"), [], [Device("COM4", description="USB")]]
    assert bench.send(COMMAND).result == dict(
        state="failed", message="The ports could not be read.", rows=[])
    assert bench.send(COMMAND).result == dict(
        state="empty", message="No serial port is plugged in.", rows=[])
    assert bench.send(COMMAND).result["message"] == "1 port found."
    assert scan.call_count == 3


def test_older_save_and_live_list_keep_their_failure_answers(machine):
    bench, _, scan = machine
    scan.side_effect = [OSError(), OSError(), [], [Device("COM9"), Device("COM10")]]

    def save():
        return bench.client.post("/api/settings", headers={"X-CSRF-Token": bench.csrf},
                                 json={"serial": {"default_port": "COM9"}})

    failed = save()
    assert failed.status_code == 503 and failed.json == {
        "ok": False, "errors": ["serial.default_port"],
        "error": "Could not check serial ports. Refresh ports and try again."}
    live = "/api/devices?ports=live"
    assert bench.client.get(live).status_code == 503
    assert save().status_code == 400
    assert bench.client.get(live).json == [{"port": "COM10"}, {"port": "COM9"}]
    assert scan.call_count == 4


@pytest.mark.parametrize("case", ["viewer", "forwarded", "network", "missing csrf"])
def test_denied_requests_never_scan(machine, case, monkeypatch):
    bench, field, scan = machine
    snapshot = bench.snapshot()
    assert COMMAND in {item["id"] for item in snapshot["commands"]}
    headers = {"X-CSRF-Token": bench.csrf}
    if case == "viewer":
        monkeypatch.setattr(gate_api, "state", lambda: {"locked": True})
    elif case == "network":
        monkeypatch.setattr(field, "local_only", False)
    elif case == "forwarded":
        headers["X-Forwarded-For"] = "192.0.2.1"
    else:
        headers.clear()
    if case != "missing csrf":
        current = bench.client.get(COMMANDS, headers=headers).json
        assert COMMAND not in {item["id"] for item in current["commands"]}
    event = dict(id=COMMAND, documentId=bench.document, revision=bench.boot["revision"],
                 registryRevision=snapshot["revision"], request={})
    with patch.object(settings, "patch_settings", unexpected):
        for command, values in [(COMMAND, {}), ("machine.port", {"preference": "COM9"}),
                                ("machine.serial", {"speed": "9600"}), ("machine.flash", {"speed": "230400"}),
                                ("updateChecks.set", {"state": "off"})]:
            denied = bench.client.post(INVOKE, json=dict(event, id=command, request=values), headers=headers)
            assert denied.status_code == 403
    if case == "viewer":
        assert bench.send("machine.read").result["clear"] is None
        assert Bench(bench.client, "updates").send("updateChecks.read").result["change"] is None
    scan.assert_not_called()


@pytest.mark.parametrize("column", [False, True], ids=["installed", "authorized-column"])
def test_saved_equipment_pane_keeps_theme_and_layout(tmp_path, monkeypatch, column):
    authorize = providers.FieldDocuments.authorize

    def with_column(self, page, refs):
        return (page == "preferences" and refs == {"column": "port"}) or authorize(self, page, refs)

    layout = {"dockHeight": 180}
    if column:
        # The installed provider has no authorized column references on Preferences.
        monkeypatch.setattr(providers.FieldDocuments, "authorize", with_column)
        layout["columns"] = [dict(id="port", width=144, pinned=True, hidden=False)]
    with workspace(tmp_path) as (_, client, headers):
        state = client.get(STATE).json["state"]
        state.update(page="preferences", selection={"pane": "equipment"}, theme="light",
                     layouts={"preferences": layout})
        saved = client.put(STATE, headers=headers, json=dict(version=1, revision=0, state=state))
        assert saved.status_code == 200
        _, opened, _ = bootstrap(client, PAGE + "?pane=equipment")
        assert opened["scope"] == "equipment"
        assert opened["display"]["theme"] == "light"
        assert opened["display"]["layouts"] == state["layouts"]
        assert client.get(STATE).json["state"] == state


def test_open_read_and_cancel_leave_settings_alone(machine):
    bench, _, scan = machine
    file = paths.file("settings")
    before = file.read_bytes() if file.exists() else None
    result = bench.send("machine.read").result
    assert result and result["port"]["now"] == "None."
    assert result["serial"]["now"] == "115200, the default."
    assert result["flash"]["now"] == "Auto."
    assert result["file"] == "In order."
    pending = bench.send("machine.serial", speed="230400", confirm=False)
    assert pending.status == 428
    assert "Serial speed: 230400 instead of 115200, the default." in pending.review
    assert result["serial"]["means"] in pending.review
    assert (file.read_bytes() if file.exists() else None) == before
    scan.assert_not_called()


def raw():
    return json.loads(paths.file("settings").read_text("utf8"))


@pytest.mark.parametrize("kind,member,follow,rates", [
    ("serial", "default_baud", "default", (9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600)),
    ("flash", "flash_baud", "auto", (115200, 230400, 460800, 921600)),
])
def test_each_speed_and_follow(machine, kind, member, follow, rates):
    bench, _, scan = machine
    original = {"serial": {"default_port": "COM5"}, "interface": {"mode": "simple"}}
    settings.patch_settings(original)
    command = "machine." + kind
    assert bench.send(command, speed=follow).code == "conflict"
    assert bench.send(command, speed="55555").state == "refused"
    for rate in rates:
        assert bench.send(command, speed=str(rate)).result == "Saved."
        assert raw() == original | {kind: {**original.get(kind, {}), member: rate}}
        assert bench.send(command, speed=str(rate)).code == "conflict"
        result = bench.send("machine.read").result
        assert result[kind]["now"] == f"{rate}, your choice."
        assert result["port"]["now"] == "COM5"
    assert bench.send(command, speed=follow).result == "Saved."
    assert raw() == original
    scan.assert_not_called()


def test_explicit_default_and_custom_rates(machine, monkeypatch):
    bench, _, _ = machine
    settings.patch_settings({"flash": {"flash_baud": 333333}, "serial": {"default_baud": 88888}})
    result = bench.send("machine.read").result
    assert result["serial"]["now"] == "88888, your choice."
    assert result["flash"]["now"] == "333333, your choice."
    assert bench.send("machine.serial", speed="115200").result == "Saved."
    monkeypatch.setitem(settings.DEFAULTS["serial"], "default_baud", 57600)
    assert bench.send("machine.read").result["serial"]["now"] == "115200, your choice."
    assert bench.send("machine.serial", speed="default").result == "Saved."
    assert bench.send("machine.read").result["serial"]["now"] == "57600, the default."


def test_port_rechecked_only_at_commit(machine):
    bench, _, scan = machine
    scan.return_value = [Device("COM5")]
    row = bench.send(COMMAND).result["rows"][0]
    offer = row["prefer"]
    assert bench.send(offer, confirm=False).status == 428
    for name in ["COM5\n", " COM5", "a" * 65, "a\x00", "a\u200b"]:
        assert bench.send("machine.port", preference=name).state == "refused"
    assert scan.call_count == 1
    scan.side_effect = [OSError(), [], [Device("COM5")]]
    assert bench.send(offer).reason == "The ports could not be read. Nothing was changed."
    assert bench.send(offer).reason == "COM5 is not plugged in now. Refresh the ports."
    assert bench.send(offer).result == "Saved."
    assert raw() == {"serial": {"default_port": "COM5"}}
    assert bench.send(offer).code == "conflict"
    assert bench.send(bench.send("machine.read").result["clear"]).result == "Saved."
    assert raw() == {}
    assert scan.call_count == 4


def test_older_explanation_and_recovery_are_public(machine):
    bench, _, _ = machine
    file = paths.file("settings")
    file.write_text('{"serial":{"timeout":1,"default_baud":115200}}')
    before = file.read_bytes()
    result = bench.send("machine.read").result
    assert "earlier version" in result["older"][0] and "default" in result["serial"]["now"]
    assert file.read_bytes() == before
    assert bench.send("machine.serial", speed="115200").result == "Saved."
    assert not bench.send("machine.read").result["older"]
    file.write_text("{")
    result = bench.send("machine.read").result
    assert result["file"] == settings.recovery_outcome()["message"]
    assert "damaged" in result["file"] and ".json" not in str(result)


@pytest.mark.parametrize("section", [True, False])
def test_repair_as_shown_without_changing_other_choices(machine, section):
    bench, _, _ = machine
    broken = {"serial": {"default_port": 4, "default_baud": False}, "flash": {"flash_baud": -2},
              "updates": {"enabled": "invalid"}}
    if section:
        broken = dict.fromkeys(broken)
    paths.file("settings").write_text(json.dumps(broken))
    result = bench.send("machine.read").result
    for key in ("port", "serial", "flash"):
        assert "could not be used" in result[key]["now"]
    assert "115200 is used" in result["serial"]["now"]
    assert "Auto is used" in result["flash"]["now"]
    for command, speed in [("machine.serial", "default"), ("machine.flash", "auto")]:
        answer = bench.send(command, speed=speed)
        assert "could not be used" in answer.review
        assert answer.result == "Saved."
    if not section:
        assert raw()["serial"] == {"default_port": 4}
        assert bench.send(result["clear"]).result == "Saved."
    updates = Bench(bench.client, "updates")
    state = updates.send("updateChecks.read").result
    assert "could not be used" in state["now"]
    assert updates.send(state["repair"]).result.startswith("Saved.")
    assert raw()["updates"] == {"enabled": True}
    assert not settings.read_settings().rejected


def older_save(bench, body):
    response = bench.client.post("/api/settings", headers={"X-CSRF-Token": bench.csrf}, json=body)
    assert response.status_code == 200


@pytest.mark.parametrize("late", [False, True])
def test_older_tab_wins_before_confirm_or_at_start(machine, monkeypatch, late):
    bench, field, _ = machine
    data = dict(id="machine.serial", request={"speed": "57600"}, documentId=bench.document,
                revision=bench.boot["revision"], registryRevision=bench.snapshot()["revision"])
    headers = {"X-CSRF-Token": bench.csrf}
    review = bench.client.post(INVOKE, json=data, headers=headers)
    assert review.status_code == 428
    change = {"serial": {"default_baud": 9600}}
    if late:
        def intervene(action, **details):
            if action == "workspace_started":
                older_save(bench, change)
        monkeypatch.setattr(field, "audit", intervene)
    else:
        older_save(bench, change)
    reply = bench.client.post(INVOKE, json=data, headers=headers | {
        "X-Workspace-Decision": review.json["decision"], "X-Workspace-Confirm": "true"})
    assert reply.json["refused"] and raw() == change
    if late:
        assert reply.json["code"] == "stale"


@pytest.mark.parametrize("after", [False, True])
def test_write_failure_before_and_after_replacement(machine, after):
    bench, _, _ = machine
    replace = settings.os.replace

    def fail(*args):
        if after:
            replace(*args)
        raise OSError("private")

    with patch.object(settings.os, "replace", fail):
        answer = bench.send("machine.flash", speed="230400")
    assert answer.state == ("unknown" if after else "refused")
    if not after:
        assert answer.code == "unavailable" and "earlier choice holds" in answer.reason
    assert settings.load_settings()["flash"]["flash_baud"] == (230400 if after else None)


def test_refused_file_cannot_forget_a_choice(machine):
    bench, _, _ = machine
    settings.patch_settings({"serial": {"default_baud": 9600}})
    write = settings.patch_settings

    def held(*args, **kwargs):
        with patch("builtins.open", side_effect=PermissionError):
            return write(*args, **kwargs)

    with patch.object(settings, "patch_settings", held):
        refused = bench.send("machine.serial", speed="default")
        assert refused.code == "unavailable" and "cannot be opened" in refused.reason
        answer = bench.send("machine.serial", speed="57600")
    assert answer.result == "Only until the app closes. The settings file cannot be written."
    assert raw()["serial"]["default_baud"] == 9600
    assert settings.load_settings()["serial"]["default_baud"] == 57600


def test_checks_and_no_running_checker(machine):
    first, _, scan = machine
    bench = Bench(first.client, "updates")
    for now, words, enabled in [("On.", "network address", False), ("Off.", "Check releases", True)]:
        result = bench.send("updateChecks.read").result
        assert result["now"] == now and words in result["means"] and not result["repair"]
        answer = bench.send(result["change"])
        assert answer.result == "Saved. This start has no update checker."
        assert raw() == {"updates": {"enabled": enabled}}
        assert bench.send(result["change"]).code == "conflict"
    scan.assert_not_called()


def test_delayed_checker_follows_last_save_in_every_order(machine, monkeypatch):
    first, _, _ = machine
    bench = Bench(first.client, "updates")
    service = bench.client.application.extensions["cc_machine"]
    checker = Mock()
    monkeypatch.setattr(service, "availability", checker)
    follow = service.follow_checks
    for order in permutations(range(3)):
        waiting = []

        def delay():
            waiting.append(follow)
            return True

        with patch.object(service, "follow_checks", delay):
            assert bench.send("updateChecks.set", state="off").result == "Saved."
            older_save(bench, {"updates": {"enabled": True}})
            older_save(bench, {"reset": True})
        assert len(waiting) == 3
        for index in order:
            waiting[index]()
            checker.checker.set_enabled.assert_called_with(True)


def test_checker_reads_only_after_it_takes_its_lock(machine, monkeypatch):
    bench, _, _ = machine
    service = bench.client.application.extensions["cc_machine"]
    availability = Mock()
    monkeypatch.setattr(service, "availability", availability)

    @contextmanager
    def waiting():
        settings.patch_settings({"updates": {"enabled": False}})
        yield

    monkeypatch.setattr(service, "_checks", waiting())
    service.follow_checks()
    availability.checker.set_enabled.assert_called_once_with(False)


def test_replaced_damage_invalidates_the_review(machine, monkeypatch):
    bench, field, _ = machine
    settings.patch_settings({"serial": {"default_baud": "broken"}})

    def replace(action, **details):
        if action == "workspace_started":
            settings.patch_settings({"serial": {"default_baud": "different"}})

    monkeypatch.setattr(field, "audit", replace)
    result = bench.send("machine.serial", speed="default")
    assert result.code == "stale"
    assert raw()["serial"]["default_baud"] == "different"


def test_unusable_saved_port_can_be_cleared_without_echoing_it(machine):
    bench, _, scan = machine
    settings.patch_settings({"serial": {"default_port": "COM5\nprivate"}})
    result = bench.send("machine.read").result
    assert "private" not in str(result)
    assert "could not be used" in result["port"]["now"]
    answer = bench.send(result["clear"])
    assert "private" not in answer.review
    assert answer.result == "Saved." and raw() == {}
    scan.assert_not_called()


def test_uncertain_switch_write_still_updates_checker(machine, monkeypatch):
    first, _, _ = machine
    bench = Bench(first.client, "updates")
    service = bench.client.application.extensions["cc_machine"]
    availability = Mock()
    monkeypatch.setattr(service, "availability", availability)
    write = settings.patch_settings

    def replaced(*args, **kwargs):
        write(*args, **kwargs)
        raise OSError("after replacement")

    with patch.object(settings, "patch_settings", replaced):
        answer = bench.send("updateChecks.set", state="off")
    assert answer.state == "unknown"
    assert raw() == {"updates": {"enabled": False}}
    availability.checker.set_enabled.assert_called_once_with(False)


if __name__ == "__main__":
    from tests.workspace.panel_shell import respond

    with TemporaryDirectory() as folder, computer(Path(folder)) as (client, _, scan):
        for line in sys.stdin:
            request = json.loads(line)
            if "tell" in request:
                scan.return_value = [Device(port, description="USB adapter") for port in request["tell"]]
                answer = scan.call_count
            else:
                answer = respond(client, request)
            print(json.dumps(answer), flush=True)
