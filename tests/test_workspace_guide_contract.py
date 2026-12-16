"""Every public workspace guide claim is tied to a rendered control or a live route result.

In tests/rows/workspace_guide_contract/settings.json use an Evidence method and the
preceding nonblank guide line. For example
    [{"table":"CLAIMS","line":"Open the settings panel.","after":"## Change settings",
      "check":"check_settings_controls"}]
For calls made by the RuView page, use [{"table":"ruview","path":"/api/ruview/example"}].
"""

from __future__ import annotations

import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from src.config import settings as app_settings
from src.core.cross_comm import AutoRouter, EventBus, TargetPool
from src.core.device_manager import DeviceManager
from src.core.flash_engine import FlashEngine
from src.core.macro_recorder import MacroRecorder
from src.models.target import Target, TargetType
from src.ui.web.app import create_app
from tests import test_flash_right_or_nothing as flash_core_standins
from tests import test_web_flash_list_api as flash_standins
from tests import test_web_send_gate as board_standins
from tests.rows_loader import Rows
from tests.support.sim_gate import Gate
from tests.test_macro_catalog import macro

GUIDE = Path(__file__).resolve().parents[1] / "docs/WORKSPACE_GUIDE.md"
ROWS = Rows(__file__, CLAIMS="line after check", ruview="path")


class _Elements(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.nodes = {}
        self.all = []
        self.stack = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        node = {"tag": tag, "attrs": attributes, "text": ""}
        self.all.append(node)
        if attributes.get("id"):
            self.nodes[attributes["id"]] = node
        if tag not in {"area", "base", "br", "col", "embed", "hr", "img", "input",
                       "link", "meta", "param", "source", "track", "wbr"}:
            self.stack.append(node)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index]["tag"] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        for node in self.stack:
            node["text"] += data

    def has(self, element_id, tag, words=""):
        node = self.nodes[element_id]
        assert node["tag"] == tag
        assert words in " ".join(node["text"].split())
        return node


@pytest.fixture
def workspace(monkeypatch, tmp_path):
    monkeypatch.setenv("CC_GATE_CONFIG", str(tmp_path / "gate.json"))
    monkeypatch.setenv("CC_WEB_USER", "admin")
    monkeypatch.setenv("CC_WEB_PASS", "test-pass-123")
    monkeypatch.setattr(app_settings, "SETTINGS_DIR", tmp_path)
    monkeypatch.setattr(app_settings, "SETTINGS_PATH", tmp_path / "settings.json")
    bus = EventBus()
    pool = TargetPool(bus)
    app, _ = create_app(DeviceManager(), FlashEngine(), bus, pool)
    client = app.test_client()
    with client.session_transaction() as session:
        session["authenticated"] = True
        session["cred_gen"] = app.extensions["cc_web_credentials"].generation
        session["csrf"] = "tok"
    page = client.get("/reform")
    assert page.status_code == 200
    elements = _Elements()
    elements.feed(page.get_data(as_text=True))
    yield app, client, elements, pool
    app.extensions["cc_begin_close"]()
    app.extensions["cc_finish_close"]()


def _route(app, path, method):
    assert any(rule.rule == path and method in rule.methods for rule in app.url_map.iter_rules())


def _lines(text):
    return [line.strip() for line in text.splitlines() if line.strip()]


def _coverage(text):
    lines = _lines(text)
    added = ROWS.additions("CLAIMS", CLAIMS, "line")
    claims = dict(CLAIMS)
    for line, row in added.items():
        check = row["check"]
        assert check.startswith("check_") and callable(vars(Evidence).get(check)), row
        claims[line] = check

    def suggest(line):
        index = lines.index(line)
        return ("Guide text changed without a matching claim check. Name the Evidence method "
                "that proves the claim.\n" + ROWS.hint(
                    "workspace_guide", "CLAIMS", line=line, after=lines[index - 1] if index else
                    "<start>", check="<check_method>"))

    ROWS.check(lines, claims, suggest)
    assert [line for line in lines if line in CLAIMS] == list(CLAIMS), "Guide text changed"
    assert len(lines) == len(set(lines)), "A repeated claim needs its own place and check"
    for index, line in enumerate(lines):
        if line in added:
            assert added[line]["after"] == (lines[index - 1] if index else "<start>"), line
        assert "—" not in line and "–" not in line and "Ctrl+Shift+P" not in line
        assert "RIG" not in line and ":" not in line
        if not line.startswith("#"):
            assert line.endswith("."), line
    return claims


CLAIMS = {
    "# Workspace guide": "check_guide_route",
    "## Find a place": "check_places",
    ("The left rail opens DEVICE, HUNT, OPERATE, CRACK, RECON, RUVIEW, MAP, "
     "OFFLINE DATA, TERMINAL and SETTINGS."): "check_places",
    "Some pages have tabs.": "check_tabs",
    "## Flash a board": "check_firmware_tab",
    "Open DEVICE, then Firmware, to flash a selected board.": "check_firmware_tab",
    "Choose a Target Port, firmware and build, then press Flash.": "check_flash_controls",
    "The Flash output shows progress and messages.": "check_flash_output",
    ("With no build chosen, the app uses a sole build only when its checks allow it."):
        "check_build_refusal",
    "## Record a macro": "check_macros_tab",
    "Open OPERATE, then Macros, to record and play command steps.": "check_macros_tab",
    "Choose a device and press Record.": "check_record_start",
    "Commands you send to that device become recorded steps.": "check_record_steps",
    "Press Stop and keep to finish the recording.": "check_record_stop",
    "Name the recording and press Save to keep the macro.": "check_macro_save",
    "Choose a saved macro and a connected device, then press Play.": "check_macro_play",
    "A macro with placeholders asks for their values before it plays.": "check_macro_placeholders",
    "## See targets and rules": "check_target_controls",
    "HUNT Targets shows the shared targets reported by connected boards.": "check_target_pool",
    "Cross-Comm has rules you can add and turn on or off.": "check_rule_controls",
    ("An enabled Cross-Comm rule may act when a new target arrives, subject to consent "
     "and board gates."): "check_rule_event",
    "## Signal and radio features": "check_guide_route",
    ("ALERTS has a separate Finder tab with a signal strength meter and a recent signal "
     "trace."): "check_finder",
    "Finder includes the Fox hunt display and optional audio.": "check_finder",
    "In DRIVE, the Sources tab includes Deep scan under Host radios.": "check_deep_scan",
    ("Deep scan collects new observations. A channel survey counts access points on each "
     "channel using existing results."): "check_deep_scan",
    "## Change settings": "check_settings_controls",
    "Open SETTINGS to change app preferences.": "check_settings_controls",
    "Press Save Settings to submit your changes.": "check_settings_submit",
    "Check the status beside the button.": "check_settings_status",
    "## Dead Man's Switch": "check_gate_panel",
    "A connected board may ask for its Dead Man's Switch password.": "check_gate_panel",
    "DEVICE shows the prompt and holds other commands to that board.": "check_gate_hold",
    "Unlock sends the password you enter to that board.": "check_gate_unlock",
    "A wrong answer may make the board's firmware erase it.": "check_gate_warning",
    ("The workspace has no control to set a boot password, arm a pin, send a duress "
     "code or ask for a Dead Man's Switch wipe."): "check_no_dms_setup",
    "It cannot tell what that firmware would erase.": "check_no_erase_claim",
    "## Firmware and provisioning": "check_guide_route",
    ("The proposed dedicated CC firmware and Dead Man's Switch redesign have no "
     "defined scope yet."): "check_guide_route",
    "The node firmware in `firmware/node/node.ino` is for remote ESP32 sensors.":
        "check_guide_route",
    ("Dead Man's Switch provisioning in `src/core/suicide_setup.py` prepares a per-board "
     "configuration on your computer without flashing the board."): "check_guide_route",
}


class Evidence:
    def __init__(self, workspace, monkeypatch, tmp_path):
        self.app, self.client, self.page, self.pool = workspace
        self.monkeypatch = monkeypatch
        self.tmp_path = tmp_path
        self.macro_rig = None
        self.gate_rig = None

    def close(self):
        for rig in (self.macro_rig, self.gate_rig):
            if rig is not None:
                rig.app.extensions["cc_begin_close"]()
                rig.app.extensions["cc_finish_close"]()

    def _macro(self):
        if self.macro_rig is None:
            rig = board_standins.Rig(self.monkeypatch, [])
            rig.open("FAKE-MACRO-PORT", firmware="marauder")
            rig.start(macro_recorder=MacroRecorder(macros_dir=self.tmp_path / "macros"))
            self.macro_rig = rig
        return self.macro_rig

    def _gate(self):
        if self.gate_rig is None:
            rig = board_standins.Rig(self.monkeypatch, [])
            rig.open("FAKE-GATE-PORT", firmware="marauder")
            rig.start()
            rig.conns["FAKE-GATE-PORT"].emit(board_standins.PROMPT_LINE)
            self.gate_rig = rig
        return self.gate_rig

    def check_guide_route(self):
        _route(self.app, "/api/help/<kind>", "GET")
        response = self.client.get("/api/help/guide")
        assert response.status_code == 200 and response.mimetype == "text/plain"
        assert response.get_data(as_text=True) == GUIDE.read_text(encoding="utf-8")

    def check_places(self):
        for label in ("device", "hunt", "operate", "crack", "recon", "ruview", "map",
                      "offline-data", "terminal", "settings"):
            self.page.has(f"railtab-{label}", "div", label.replace("-", " ").upper())
            self.page.has(f"view-{label}", "section")

    def check_tabs(self):
        self.page.has("subtab-device-fw", "button", "Firmware")
        self.page.has("subpanel-device-fw", "div")

    def check_firmware_tab(self):
        self.page.has("railtab-device", "div", "DEVICE")
        self.page.has("subtab-device-fw", "button", "Firmware")
        _route(self.app, "/api/flash", "POST")

    def check_flash_controls(self):
        self.page.has("fw-ports", "tbody")
        self.page.has("fw-profiles", "div")
        self.page.has("subpanel-device-fw", "div", "Target Port")
        self.page.has("subpanel-device-fw", "div", "No build chosen")
        self.page.has("subpanel-device-fw", "div", "Flash")

    def check_flash_output(self):
        self.page.has("fw-status", "span", "idle")
        self.page.has("fw-pct", "span")
        self.page.has("fw-log", "div", "Pick a port + firmware")
        rig = flash_standins._Rig(self.monkeypatch, flash_standins._all_tools)
        try:
            from src.core.flash_engine import FlashOutcome

            def complete(port, profile, progress_callback=None, **_kw):
                progress_callback(37, "Writing 37%")
                return FlashOutcome(True, wrote=True, verified=True)

            rig.engine.flash_outcome = complete
            answer = rig.client.post("/api/flash", json={"port": flash_standins.PORT,
                                  "profile_id": "Bruce"}, headers={"X-CSRF-Token": "tok"})
            assert answer.status_code == 200
            assert any(name == "flash_progress" and payload.get("percent") == 37
                       and payload.get("message") == "Writing 37%"
                       and payload.get("flash") == answer.get_json()["flash"]
                       for name, payload in rig.events)
            assert any(payload.get("done") and payload.get("message") == "Flash complete"
                       for _event, payload in rig.events)
        finally:
            rig.close()

    def check_build_refusal(self):
        self.page.has("subpanel-device-fw", "div", "sole build only when its checks allow it")
        no_build = flash_core_standins.Rig(
            self.monkeypatch, self.tmp_path, flash_core_standins.Core(),
            ("esp32c5", 4), flash_core_standins.merged(2))
        refused = no_build.flash()
        assert refused.ok is False and refused.wrote is False
        assert "no build" in refused.message and no_build.nothing_happened()
        sole = flash_core_standins.Rig(
            self.monkeypatch, self.tmp_path, flash_core_standins.Core(),
            ("esp32s3", 8), flash_core_standins.merged(2, "esp32s3"))
        outcome = sole.flash()
        assert outcome.ok and outcome.wrote
        assert sole.core.written == [(flash_core_standins.PORT, "esp32s3",
                                      "fw_multiboardS3.bin")]

    def check_macros_tab(self):
        self.page.has("railtab-operate", "div", "OPERATE")
        self.page.has("subtab-operate-macros", "button", "Macros")
        _route(self.app, "/api/macros/record/start", "POST")
        _route(self.app, "/api/macros/run", "POST")
        result = subprocess.run(
            ["node", "--test", str(GUIDE.parents[1] / "tests/macro_editor_dom.test.cjs")],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        assert result.returncode == 0, result.stdout + result.stderr

    def check_record_start(self):
        self.page.has("macro-device", "select")
        _route(self.app, "/api/macros/record/start", "POST")
        rig = self._macro()
        answer = rig.post("/api/macros/record/start", {"port": "FAKE-MACRO-PORT"})
        assert answer.status_code == 200
        assert answer.get_json()["recording"]["port"] == "FAKE-MACRO-PORT"

    def check_record_steps(self):
        rig = self._macro()
        answer = rig.post("/api/command", {"port": "FAKE-MACRO-PORT", "command": "scanall"})
        assert answer.status_code == 200
        assert rig.client.get("/api/macros").get_json()["recording"]["steps"] == 1

    def check_record_stop(self):
        rig = self._macro()
        answer = rig.post("/api/macros/record/stop", {})
        assert answer.status_code == 200
        assert [step["command"] for step in answer.get_json()["macro"]["steps"]] == ["scanall"]
        self.recorded = answer.get_json()["macro"]

    def check_macro_save(self):
        _route(self.app, "/api/macros", "POST")
        self.page.has("macro-editor-root", "div")
        rig = self._macro()
        answer = rig.post("/api/macros", {"macro": dict(self.recorded, name="Guide scan")})
        assert answer.status_code == 201
        self.saved = answer.get_json()["entry"]
        assert any(row["name"] == "Guide scan"
                   for row in rig.client.get("/api/macros").get_json()["macros"])

    def check_macro_play(self):
        _route(self.app, "/api/macros/run", "POST")
        self.page.has("macro-device", "select")
        rig = self._macro()
        answer = rig.post("/api/macros/run", {"id": self.saved["id"],
                                               "port": "FAKE-MACRO-PORT"})
        assert answer.status_code == 202 and answer.get_json()["status"] == "started"

    def check_macro_placeholders(self):
        _route(self.app, "/api/macros/run", "POST")
        self.page.has("subpanel-operate-macros", "div", "asks for their values first")
        rig = self._macro()
        entered = rig.post("/api/macros", {"macro": macro(
            name="Guide placeholder", commands=("scanall {{TARGET}}",))})
        assert entered.status_code == 201
        before = list(rig.conns["FAKE-MACRO-PORT"].wire)
        answer = rig.post("/api/macros/run", {"id": entered.get_json()["entry"]["id"],
                                               "port": "FAKE-MACRO-PORT"})
        assert answer.status_code == 400 and answer.get_json()["missing"] == ["TARGET"]
        assert rig.conns["FAKE-MACRO-PORT"].wire == before

    def check_target_controls(self):
        self.page.has("subtab-hunt-targets", "button", "Targets")
        self.page.has("subtab-xcomm-rules", "button", "Rules")

    def check_target_pool(self):
        _route(self.app, "/api/targets", "GET")
        self.page.has("hunt-targets-rows", "tbody")
        target = Target("AA:BB:CC:DD:EE:FF", TargetType.AP, ssid="guide-network",
                        device_source="fake-board")
        self.pool.add(target)
        listed = self.client.get("/api/targets")
        assert listed.status_code == 200
        assert len(listed.get_json()) == 1
        assert listed.get_json()[0]["ssid"] == "guide-network"

    def check_rule_controls(self):
        for element_id in ("rule-name", "rule-port", "rule-cmd", "rule-add", "xc-rules"):
            assert element_id in self.page.nodes
        self.page.has("rule-add", "button", "Add rule")
        _route(self.app, "/api/rules", "GET")
        _route(self.app, "/api/rules", "POST")
        _route(self.app, "/api/rules/toggle", "POST")
        bus = EventBus()
        pool = TargetPool(bus)
        router = AutoRouter(bus, lambda _port, _command: None)
        app, _socket = create_app(DeviceManager(), FlashEngine(), bus, pool, auto_router=router)
        client = app.test_client()
        with client.session_transaction() as session:
            session["authenticated"] = True
            session["cred_gen"] = app.extensions["cc_web_credentials"].generation
            session["csrf"] = "tok"
        headers = {"X-CSRF-Token": "tok"}
        try:
            added = client.post("/api/rules", json={"name": "guide-rule",
                                  "device_port": "FAKE-ROUTER-PORT", "command_template": "help"},
                                headers=headers)
            assert added.status_code == 201 and added.get_json()["enabled"] is True
            assert [rule["name"] for rule in client.get("/api/rules").get_json()] == ["guide-rule"]
            disabled = client.post("/api/rules/toggle",
                                   json={"name": "guide-rule", "enabled": False}, headers=headers)
            assert disabled.status_code == 200 and disabled.get_json()["enabled"] is False
            enabled = client.post("/api/rules/toggle",
                                  json={"name": "guide-rule", "enabled": True}, headers=headers)
            assert enabled.status_code == 200 and enabled.get_json()["enabled"] is True
        finally:
            app.extensions["cc_begin_close"]()
            app.extensions["cc_finish_close"]()
            router.close()
        result = subprocess.run(
            ["node", "--test", str(GUIDE.parents[1] / "tests/workspace_rules_dom.test.cjs")],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        assert result.returncode == 0, result.stdout + result.stderr

    def check_rule_event(self):
        sent = []
        refused = []
        bus = EventBus()
        pool = TargetPool(bus)
        bus.subscribe("route.refused", lambda _topic, payload: refused.append(payload))
        router = AutoRouter(bus, lambda port, command: sent.append((port, command)),
                            needs_confirm=lambda _port, command: command == "scanall")
        from src.core.cross_comm import RoutingRule

        router.add_rule(RoutingRule("guide", device_port="fake-board", command_template="scanall",
                                    enabled=False))
        pool.add(Target("AA:BB:CC:DD:EE:01", TargetType.AP))
        assert sent == []
        router.list_rules()[0].enabled = True
        pool.add(Target("AA:BB:CC:DD:EE:02", TargetType.AP))
        assert sent == [] and "not armed" in refused[-1]["reason"]
        router.list_rules()[0].confirmed = True
        pool.add(Target("AA:BB:CC:DD:EE:03", TargetType.AP))
        assert sent == [("fake-board", "scanall")]
        router.close()

    def check_finder(self):
        self.page.has("railtab-alerts", "div", "ALERTS")
        self.page.has("subtab-alerts-finder", "button", "Finder")
        self.page.has("finder-root", "div")
        _route(self.app, "/api/alerts/finder", "GET")
        panel = (GUIDE.parents[1] / "src/ui/web/static/finder_panel.js").read_text(encoding="utf-8")
        for marker in ("Signal heat", "Recent signal trace", "Sound:", "AudioContext",
                       'volume === "off"'):
            assert marker in panel

    def check_deep_scan(self):
        self.page.has("railtab-drive", "div", "DRIVE")
        self.page.has("subtab-drive-sources", "button", "Sources")
        self.page.has("hostradio-root", "div")
        _route(self.app, "/api/hostradio/deepscan", "POST")
        panel = (GUIDE.parents[1] / "src/ui/web/static/hostradio_panel.js").read_text(
            encoding="utf-8")
        for label in ("Host radios", "Deep scan", "network observations"):
            assert label in panel

        self.pool.add(Target("AA:BB:CC:DD:EE:03", TargetType.AP, channel=6))
        survey = self.client.get("/api/channels")
        assert survey.status_code == 200
        assert survey.get_json()["per_channel"]["6"] == 1

    def check_settings_controls(self):
        self.page.has("railtab-settings", "div", "SETTINGS")
        self.page.has("set-serial-baud", "select")
        self.page.has("set-flash-baud", "select")
        _route(self.app, "/api/settings", "GET")

    def check_settings_submit(self):
        self.page.has("set-save", "button", "Save Settings")
        _route(self.app, "/api/settings", "POST")
        answer = self.client.post("/api/settings", json={"serial": {"default_baud": 9600}},
                                  headers={"X-CSRF-Token": "tok"})
        assert answer.status_code == 200
        assert answer.get_json()["settings"]["serial"]["default_baud"] == 9600

    def check_settings_status(self):
        self.page.has("set-status", "span")
        self.page.has("set-save", "button", "Save Settings")
        result = subprocess.run(
            ["node", "--test", str(GUIDE.parents[1] / "tests/settings_feedback.test.cjs")],
            capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        assert result.returncode == 0, result.stdout + result.stderr

    def check_gate_panel(self):
        self.page.has("railtab-device", "div", "DEVICE")
        self.page.has("gate-panel", "form")
        self.page.has("gate-password", "input")

    def check_gate_hold(self):
        self.page.has("gate-title", "div", "waiting at its Dead Man's Switch prompt")
        self.page.has("gate-prompt", "div")
        _route(self.app, "/api/device/gate-unlock", "POST")
        rig = self._gate()
        response = rig.post("/api/command", {"port": "FAKE-GATE-PORT", "command": "help"})
        assert response.status_code == 409 and response.get_json()["gated"] is True
        assert rig.conns["FAKE-GATE-PORT"].wire == []

    def check_gate_unlock(self):
        self.page.has("gate-unlock", "button", "Unlock")
        self.page.has("gate-password", "input")
        _route(self.app, "/api/device/gate-unlock", "POST")
        rig = self._gate()
        answer = rig.post("/api/device/gate-unlock",
                          {"port": "FAKE-GATE-PORT", "password": "guide-secret"})
        assert answer.status_code == 200
        assert rig.conns["FAKE-GATE-PORT"].wire == ["unlock guide-secret\n"]
        assert "guide-secret" not in answer.get_data(as_text=True)
        assert all("guide-secret" not in str(record) for record in rig.audit.records)

    def check_gate_warning(self):
        self.page.has("gate-warning", "div", "Wrong attempts can make the firmware wipe")
        board = Gate("right", max_attempts=2)
        board.power_on(0)
        board.write(b"unlock wrong\n", 0)
        board.write(b"unlock wrong\n", 2)
        assert board.erased_by == "ATTEMPTS"

    def check_no_dms_setup(self):
        for node in self.page.all:
            if node["tag"] in {"button", "input", "select"}:
                assert not re.search(r"boot password|arm a pin|duress|DMS wipe", node["text"], re.I)
        paths = {rule.rule for rule in self.app.url_map.iter_rules()}
        assert not paths.intersection({"/api/device/gate-setup", "/api/device/gate-arm",
                                       "/api/device/gate-duress", "/api/device/gate-wipe"})

    def check_no_erase_claim(self):
        self.page.has("gate-warning", "div")
        assert "what" not in self.page.nodes["gate-warning"]["text"].lower()


def test_every_guide_claim_has_its_named_evidence(workspace, monkeypatch, tmp_path):
    claims = _coverage(GUIDE.read_text(encoding="utf-8"))
    evidence = Evidence(workspace, monkeypatch, tmp_path)
    try:
        for line, check in claims.items():
            try:
                getattr(evidence, check)()
            except AssertionError as exc:
                pytest.fail(f"{check} did not prove {line}: {exc}")
    finally:
        evidence.close()


def test_a_changed_or_extra_public_claim_is_rejected():
    original = GUIDE.read_text(encoding="utf-8")
    for changed in (original.replace("Some pages have tabs.", "Every page has tabs."),
                    original + "\nA new promise.\n"):
        with pytest.raises(AssertionError, match="Guide text changed"):
            _coverage(changed)


def test_a_changed_rendered_control_is_rejected(workspace, monkeypatch, tmp_path):
    app, client, _page, pool = workspace
    html = client.get("/reform").get_data(as_text=True)
    assert '>Firmware</button>' in html
    altered = _Elements()
    altered.feed(html.replace('>Firmware</button>', '>Board files</button>', 1))
    evidence = Evidence((app, client, altered, pool), monkeypatch, tmp_path)
    with pytest.raises(AssertionError):
        evidence.check_firmware_tab()


def test_a_changed_script_control_is_rejected(tmp_path):
    source = GUIDE.parents[1]
    script = tmp_path / "src/ui/web/static/macro_editor.js"
    script.parent.mkdir(parents=True)
    script.write_text((source / "src/ui/web/static/macro_editor.js").read_text(encoding="utf-8")
                      .replace('button("Stop and keep"', 'button("Finish"', 1), encoding="utf-8")
    tests = tmp_path / "tests"
    tests.mkdir()
    for name in ("macro_editor_dom.test.cjs", "fake_dom.cjs"):
        shutil.copyfile(source / "tests" / name, tests / name)
    result = subprocess.run(["node", "--test", str(tests / "macro_editor_dom.test.cjs")],
                            capture_output=True, text=True, encoding="utf-8", errors="replace",
                            check=False)
    assert result.returncode != 0


def test_a_changed_route_is_rejected(workspace, monkeypatch, tmp_path):
    app, client, page, pool = workspace
    route = next(rule for rule in app.url_map.iter_rules() if rule.rule == "/api/help/<kind>")
    monkeypatch.setattr(route, "rule", "/api/other/<kind>")
    evidence = Evidence((app, client, page, pool), monkeypatch, tmp_path)
    with pytest.raises(AssertionError):
        evidence.check_guide_route()


RUVIEW_GUIDE = GUIDE.parent / "ruview-workspace-operator.md"
RUVIEW_PAGE = GUIDE.parents[1] / "src/ui/web/static/ruview_panel.js"
#: What the RuView guide has to tell a person, each in its own words.
RUVIEW_GUIDE_SAYS = (
    "adds `_` and six characters that no recording on the server's list has",
    "up to 57 characters",
    "up to 64 characters",
    "can still be written over, and only the server could rule that out",
    "the start still goes and the answer says the name was not checked",
    "or holds a row the app cannot read",
    "So is the start when the list cannot be read whole",
    "cannot tell whether the server began recording",
    "cannot tell whether the recording stopped",
    "gets no answer it can read from the app itself",
    "stays so until a start or a stop is answered",
    "If a proxy or another program between the app and the server changes an answer, the app "
    "cannot know that",
    "stops whatever it is recording",
    "deleted and limited on the RuView server, with its own tools",
    "does not stop a recording",
)
NO_OVERWRITE_PROMISE = re.compile(
    r"cannot (be )?(written|write) over|cannot (be )?overwrit|never (be )?(written|write)s? over|"
    r"never overwrit", re.IGNORECASE)


def _ruview_page():
    source = RUVIEW_PAGE.read_text(encoding="utf-8")
    controls = (set(re.findall(r'el\("button", "[^"]*", "([^"]+)"\)', source))
                | set(re.findall(r'field\("([^"]+)"', source)))
    calls = ({(path, "GET") for path in re.findall(r'getJSON\("(/api/ruview/[a-z/]+)"', source)}
             | {(path, "POST") for path in re.findall(
                 r'(?:postJSON|recorderCall)\("(/api/ruview/[a-z/]+)"', source)})
    return controls, calls


def test_the_ruview_guide_names_only_controls_the_page_builds_and_each_has_its_route(workspace):
    app = workspace[0]
    controls, calls = _ruview_page()
    named = re.findall(r"\*\*([^*]+)\*\*", RUVIEW_GUIDE.read_text(encoding="utf-8"))

    for name in named:
        assert name in controls, f"The guide names {name}, which the page does not build."
    for name in ("Start", "Stop recording", "Refresh list", "Use this exact name",
                 "Name for a new recording", "RuView server address", "Save"):
        assert name in named, f"The guide does not say what {name} does."
    paths = {
        "/api/ruview/config", "/api/ruview/state", "/api/ruview/recordings",
        "/api/ruview/recording/start", "/api/ruview/recording/stop",
        "/api/ruview/profile/select", "/api/ruview/capabilities", "/api/ruview/catalog",
        "/api/ruview/calibration/status", "/api/ruview/calibration/start",
        "/api/ruview/calibration/stop"}
    added = ROWS.additions("ruview", paths, "path")
    ROWS.check({path for path, _method in calls}, paths | added.keys(),
               lambda path: ROWS.hint(RUVIEW_PAGE, "ruview", path=path))
    for path, method in calls:
        _route(app, path, method)


def test_the_ruview_guide_says_what_the_recorder_does_and_promises_no_more():
    text = " ".join(RUVIEW_GUIDE.read_text(encoding="utf-8").split())

    for words in RUVIEW_GUIDE_SAYS:
        assert words in text, words
    changelog = (GUIDE.parents[1] / "CHANGELOG.md").read_text(encoding="utf-8")
    for name, said in (("guide", RUVIEW_GUIDE.read_text(encoding="utf-8")),
                       ("page", RUVIEW_PAGE.read_text(encoding="utf-8")),
                       ("changelog", "\n".join(line for line in changelog.splitlines()
                                               if "RuView" in line))):
        promise = NO_OVERWRITE_PROMISE.search(said)
        assert promise is None, (name, promise and promise.group(0))
