"""The offscreen capture panel reads existing records and receives updates through the hub.
Without a hub, manual use must still work.
"""
from __future__ import annotations

import json
import os
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

pytest.importorskip("PyQt5.QtWidgets")
from PyQt5.QtWidgets import QApplication, QFileDialog, QMessageBox  # noqa: E402

from src.core.capture_store import CaptureStore  # noqa: E402
from src.core.cross_comm import EventBus  # noqa: E402
from src.models.capture import CaptureRecord  # noqa: E402
from src.ui.qt.crack_lab_tab import CrackLabTab  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    return QApplication.instance() or QApplication([])


def _hub_with_store():
    """A minimal stand-in for CrossCommHub: only the shared capture store the tab reads."""
    return SimpleNamespace(captures=CaptureStore(EventBus()))


def _rec(bssid="AA:BB:CC:DD:EE:FF", **kw):
    return CaptureRecord(bssid=bssid, capture_type="eapol", ssid="HomeNet", channel=6,
                         device_source="COM7", pcap_path="/sd/hs_01.pcapng",
                         hc22000_path="/local/hs_01.hc22000", **kw)


def test_capture_present_at_construction_paints_a_row(qapp):
    hub = _hub_with_store()
    hub.captures.add(_rec())
    tab = CrackLabTab(hub)
    assert tab._captures_table.rowCount() == 1
    from src.core.capture_export import CAPTURE_CSV_COLUMNS
    col = CAPTURE_CSV_COLUMNS.index("ssid")
    assert tab._captures_table.item(0, col).text() == "HomeNet"


def test_live_capture_over_bus_appears(qapp):
    hub = _hub_with_store()
    tab = CrackLabTab(hub)
    assert tab._captures_table.rowCount() == 0
    hub.captures.add(_rec(bssid="11:22:33:44:55:66"))
    qapp.processEvents()                       # flush the queued bridge signal to the GUI thread
    assert tab._captures_table.rowCount() == 1


def test_double_click_loads_file_and_sets_active_key(qapp):
    hub = _hub_with_store()
    rec = _rec()
    hub.captures.add(rec)
    tab = CrackLabTab(hub)
    tab._on_capture_activated(0, 0)
    assert tab._capture_edit.text() == "/local/hs_01.hc22000"
    assert tab._active_capture_key == rec.key
    assert tab._bssid_edit.text() == "AA:BB:CC:DD:EE:FF"


def test_a_board_s_path_is_not_put_into_the_field_for_a_file(qapp, monkeypatch):
    told = []
    monkeypatch.setattr(QMessageBox, "information", lambda _parent, *said: told.append(said))
    hub = _hub_with_store()
    hub.captures.add(CaptureRecord(bssid="AA:BB:CC:DD:EE:FF", capture_type="eapol",
                                   pcap_path="\\\\no-such-host.invalid\\share\\hs.pcap"))
    tab = CrackLabTab(hub)
    tab._on_capture_activated(0, 0)
    assert (tab._capture_edit.text(), tab._active_capture_key) == ("", "")
    assert told == [("No file", "This capture has no saved .pcap/.hc22000 file to crack yet.")]


def test_crack_result_writes_back_onto_capture(qapp):
    hub = _hub_with_store()
    rec = _rec()
    hub.captures.add(rec)
    tab = CrackLabTab(hub)
    tab._active_capture_key = rec.key
    result = SimpleNamespace(cracked=True, password="hunter2", ssid="HomeNet",
                             bssid="AA:BB:CC:DD:EE:FF", detail="found in rockyou")
    tab._on_done(result)
    stored = hub.captures.get(rec.key)
    assert stored.crack_status == "cracked" and stored.password == "hunter2"


def test_export_writes_csv(qapp, monkeypatch, tmp_path):
    hub = _hub_with_store()
    hub.captures.add(_rec())
    tab = CrackLabTab(hub)
    out = tmp_path / "caps.csv"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), "CSV"))
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: 0)
    tab._on_export_captures()
    assert out.exists()
    body = out.read_text(encoding="utf-8")
    assert "capture_type" in body.splitlines()[0] and "AA:BB:CC:DD:EE:FF" in body


def test_export_default_dir_is_the_captures_dir(qapp, monkeypatch, tmp_path):
    # Default to the captures folder so exports stay beside the files they describe.
    import src.core.install as install
    monkeypatch.setattr(install, "_CONFIG_DIR", tmp_path / ".cyber-controller")
    monkeypatch.delenv("CC_CAPTURES_DIR", raising=False)
    hub = _hub_with_store()
    hub.captures.add(_rec())
    tab = CrackLabTab(hub)
    captured = {}

    def _fake_save(*a, **k):
        captured["default"] = a[2]          # (self, caption, default_path, filter)
        return ("", "")

    monkeypatch.setattr(QFileDialog, "getSaveFileName", _fake_save)
    tab._on_export_captures()
    assert captured["default"].startswith(str(tmp_path / ".cyber-controller" / "captures"))


def test_export_writes_json(qapp, monkeypatch, tmp_path):
    hub = _hub_with_store()
    hub.captures.add(_rec())
    tab = CrackLabTab(hub)
    out = tmp_path / "caps.json"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(out), "JSON (*.json)"))
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: 0)
    tab._on_export_captures()
    assert out.exists()
    data = json.loads(out.read_text(encoding="utf-8"))
    assert isinstance(data, list) and len(data) == 1
    assert "AA:BB:CC:DD:EE:FF" in out.read_text(encoding="utf-8")


def test_export_appends_extension_from_chosen_filter(qapp, monkeypatch, tmp_path):
    # If the user omits the extension, use the selected format to keep CSV and JSON exports
    # distinct.
    hub = _hub_with_store()
    hub.captures.add(_rec())
    tab = CrackLabTab(hub)
    stem = tmp_path / "caps_noext"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *a, **k: (str(stem), "JSON"))
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: 0)
    tab._on_export_captures()
    written = tmp_path / "caps_noext.json"
    assert written.exists(), "no-extension + JSON filter must append .json"
    assert isinstance(json.loads(written.read_text(encoding="utf-8")), list)


def test_hub_none_degrades_without_crash(qapp, monkeypatch):
    tab = CrackLabTab()
    assert tab._captures is None
    assert tab._captures_table.rowCount() == 0
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: 0)
    tab._on_export_captures()
    tab._on_capture_activated(0, 0)


def test_browse_clears_writeback_binding_so_wrong_record_is_not_marked(qapp, monkeypatch):
    # Browsing to a different file must break the binding or a result could overwrite an
    # unrelated record.
    hub = _hub_with_store()
    rec = _rec()
    hub.captures.add(rec)
    tab = CrackLabTab(hub)
    tab._on_capture_activated(0, 0)
    assert tab._active_capture_key == rec.key
    monkeypatch.setattr(QFileDialog, "getOpenFileName",
                        lambda *a, **k: ("/some/other.pcapng", "Captures"))
    tab._pick_capture()
    assert tab._active_capture_key == ""
    tab._on_done(SimpleNamespace(cracked=True, password="wrong", ssid="", bssid="", detail=""))
    assert hub.captures.get(rec.key).crack_status == "uncracked"


def test_writeback_binding_cleared_after_a_successful_writeback(qapp):
    # A binding is good for one result. Reusing it risks updating the wrong record.
    hub = _hub_with_store()
    rec = _rec()
    hub.captures.add(rec)
    tab = CrackLabTab(hub)
    tab._active_capture_key = rec.key
    tab._on_done(SimpleNamespace(cracked=True, password="hunter2", ssid="", bssid="", detail=""))
    assert hub.captures.get(rec.key).crack_status == "cracked"
    assert tab._active_capture_key == ""


def test_capture_confirm_label_is_not_hardcoded_deauth():
    # The activity log must name the actual action. Only Deauth AP should be labeled deauth.
    from src.ui.qt.main_window import CyberControllerWindow as W
    assert W._capture_trigger({"action": "Deauth AP"}) == "deauth"
    assert W._capture_trigger({"action": "Capture Handshake"}) == "Capture Handshake"
    assert W._capture_trigger({"action": "Evil Portal"}) == "Evil Portal"
    assert W._capture_trigger({}) == "action"


def test_double_click_inline_hashline_materializes_a_crackable_hc22000(qapp, monkeypatch, tmp_path):
    # This capture has inline data and no backing file.
    monkeypatch.setenv("CC_CAPTURES_DIR", str(tmp_path))
    # Stub the missing-tool dialog so it cannot block the test.
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: None)
    monkeypatch.setattr("src.ui.qt.crack_lab_tab.inform", lambda *a, **k: None)
    line = "WPA*01*2582a8281bf9d4308d6f5731d0e61c61*aabbccddeeff*112233445566*546573744e6574***"
    hub = _hub_with_store()
    hub.captures.add(CaptureRecord(bssid="aa:bb:cc:dd:ee:ff", capture_type="pmkid",
                                   ssid="TestNet", hc22000_line=line))
    tab = CrackLabTab(hub)
    assert tab._captures_table.rowCount() == 1

    tab._on_capture_activated(0, 0)

    loaded = tab._capture_edit.text()
    assert loaded.endswith(".hc22000") and os.path.isfile(loaded)
    with open(loaded, encoding="utf-8") as f:
        assert f.read().strip() == line
    assert tab._active_capture_key == "pmkid:aa:bb:cc:dd:ee:ff"


LINE = "WPA*01*2582a8281bf9d4308d6f5731d0e61c61*aabbccddeeff*112233445566*546573744e6574***"


def _stage(monkeypatch, tmp_path, **record):
    """Point the captures folder at tmp/caps, double-click a capture with an inline line, and
    give back the field's text and what the person was told."""
    told = []
    monkeypatch.setenv("CC_CAPTURES_DIR", str(tmp_path / "caps"))
    monkeypatch.setattr(QMessageBox, "information", lambda _parent, *said: told.append(said))
    monkeypatch.setattr("src.ui.qt.crack_lab_tab.inform", lambda _parent, *said: told.append(said))
    hub = _hub_with_store()
    hub.captures.add(CaptureRecord(hc22000_line=LINE, **record))
    tab = CrackLabTab(hub)
    tab._on_capture_activated(0, 0)
    return tab._capture_edit.text(), told


@pytest.mark.parametrize("bssid", ["\\..\\..\\escape", "..\\..\\out", "../../out", "", "aabb"])
def test_a_line_is_staged_in_the_captures_folder_under_a_name_no_board_chose(
        qapp, monkeypatch, tmp_path, bssid):
    import re

    loaded, told = _stage(monkeypatch, tmp_path, bssid=bssid, capture_type="pmkid")

    staged = os.path.basename(loaded)
    assert (os.path.dirname(loaded), told) == (str(tmp_path / "caps"), [])
    assert re.fullmatch(r"cc_inline_pmkid_[0-9a-f]{12}\.hc22000", staged), staged
    assert [str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*.hc22000")] == [
        os.path.join("caps", staged)]


def test_a_line_is_staged_under_the_address_and_a_type_the_app_knows(qapp, monkeypatch, tmp_path):
    loaded, told = _stage(monkeypatch, tmp_path, bssid="AA-BB-CC-DD-EE-0F",
                          capture_type="..\\..\\pmkid")

    assert (loaded, told) == (str(tmp_path / "caps" / "cc_inline_capture_aabbccddee0f.hc22000"), [])


def test_a_capture_without_an_address_is_staged_under_a_name_made_from_its_own_key(
        qapp, monkeypatch, tmp_path):
    loaded, told = _stage(monkeypatch, tmp_path, bssid="\\..\\..\\x", capture_type="pmkid")

    assert (loaded, told) == (str(tmp_path / "caps" / "cc_inline_pmkid_def9b88e0ad6.hc22000"), [])


def test_the_same_capture_loaded_again_is_staged_in_the_same_file(qapp, monkeypatch, tmp_path):
    told = []
    monkeypatch.setenv("CC_CAPTURES_DIR", str(tmp_path / "caps"))
    monkeypatch.setattr(QMessageBox, "information", lambda _parent, *said: told.append(said))
    monkeypatch.setattr("src.ui.qt.crack_lab_tab.inform", lambda _parent, *said: told.append(said))
    hub = _hub_with_store()
    hub.captures.add(CaptureRecord(bssid="\\..\\..\\x", capture_type="pmkid",
                                   hc22000_line=LINE))
    hub.captures.add(CaptureRecord(bssid="not an address", capture_type="pmkid",
                                   hc22000_line=LINE))
    tab = CrackLabTab(hub)

    staged = []
    for row in (0, 1, 0, 1, 0):
        tab._on_capture_activated(row, 0)
        staged.append(os.path.basename(tab._capture_edit.text()))

    assert told == []
    assert staged[0] != staged[1]
    assert staged == [staged[0], staged[1]] * 2 + [staged[0]]
    assert sorted(p.name for p in (tmp_path / "caps").iterdir()) == sorted(staged[:2])


def test_a_link_named_as_the_staged_file_that_leads_out_of_the_captures_folder_is_not_followed(
        qapp, monkeypatch, tmp_path):
    _winapi = pytest.importorskip("_winapi")
    if not hasattr(_winapi, "CreateJunction"):
        pytest.skip("no junctions on this system")
    outside, caps = tmp_path / "outside", tmp_path / "caps"
    outside.mkdir()
    caps.mkdir()
    _winapi.CreateJunction(str(outside), str(caps / "cc_inline_pmkid_aabbccddeeff.hc22000"))

    loaded, told = _stage(monkeypatch, tmp_path, bssid="aa:bb:cc:dd:ee:ff", capture_type="pmkid")

    assert loaded == ""
    assert told == [("Inline hashline", "This capture's line was not staged: its file would not be "
                     f"in the captures folder ({caps}). Nothing was written.")]
    assert list(outside.iterdir()) == []


def test_a_captures_folder_named_through_a_dot_dot_still_takes_the_staged_line(
        qapp, monkeypatch, tmp_path):
    told = []
    monkeypatch.setenv("CC_CAPTURES_DIR", str(tmp_path / "elsewhere" / ".." / "caps"))
    monkeypatch.setattr(QMessageBox, "information", lambda _parent, *said: told.append(said))
    monkeypatch.setattr("src.ui.qt.crack_lab_tab.inform", lambda _parent, *said: told.append(said))
    hub = _hub_with_store()
    hub.captures.add(CaptureRecord(bssid="aa:bb:cc:dd:ee:ff", capture_type="pmkid",
                                   hc22000_line=LINE))
    tab = CrackLabTab(hub)
    tab._on_capture_activated(0, 0)

    assert told == []
    assert [str(p) for p in tmp_path.rglob("*.hc22000")] == [
        str(tmp_path / "caps" / "cc_inline_pmkid_aabbccddeeff.hc22000")]


def test_run_on_already_cracked_capture_surfaces_key_without_re_running(qapp, monkeypatch):
    # A different wordlist could miss a known key. Show the stored result before offering
    # another run.
    hub = _hub_with_store()
    hub.captures.add(_rec())
    hub.captures.mark_cracked("eapol:aa:bb:cc:dd:ee:ff", "hunter2", detail="native")
    tab = CrackLabTab(hub)
    tab._on_capture_activated(0, 0)
    assert tab._worker is None
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.No)
    tab._on_run()
    assert "hunter2" in tab._result_label.text()
    assert tab._worker is None


def test_run_on_uncracked_capture_does_not_short_circuit(qapp, monkeypatch):
    # The missing fixture file should still trigger validation for an unsolved capture.
    hub = _hub_with_store()
    hub.captures.add(_rec())                  # uncracked; /local/hs_01.hc22000 (absent)
    tab = CrackLabTab(hub)
    tab._on_capture_activated(0, 0)
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    tab._on_run()
    assert "already recovered" not in tab._result_label.text().lower()
    assert warned
