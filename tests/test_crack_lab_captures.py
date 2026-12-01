"""Crack Lab Captures panel (punch-list #2, slice 3): the auto-populating, exportable capture list.

Offscreen Qt. Verifies the CrackLabTab, given a hub with a shared CaptureStore, (a) paints a row for
a capture present at construction, (b) paints a row for a capture that arrives live over the bus,
(c) loads a double-clicked capture's file into the cracker, (d) writes a solved crack back onto the
record (capture.cracked), (e) exports the log to CSV, and (f) degrades safely with no hub.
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
    # The SSID column shows the joined network name.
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
    # WS-7: the export save-dialog defaults into the canonical captures dir, so a just-captured file and
    # its exported log share one predictable place.
    import src.core.install as install
    monkeypatch.setattr(install, "_CONFIG_DIR", tmp_path / ".cyber-controller")
    monkeypatch.delenv("CC_CAPTURES_DIR", raising=False)
    hub = _hub_with_store()
    hub.captures.add(_rec())
    tab = CrackLabTab(hub)
    captured = {}

    def _fake_save(*a, **k):
        captured["default"] = a[2]          # (self, caption, default_path, filter)
        return ("", "")                     # user cancels -> no write

    monkeypatch.setattr(QFileDialog, "getSaveFileName", _fake_save)
    tab._on_export_captures()
    assert captured["default"].startswith(str(tmp_path / ".cyber-controller" / "captures"))


def test_export_writes_json(qapp, monkeypatch, tmp_path):
    # changelog/README promise CSV *or* JSON; a .json path must route to the JSON writer, not CSV.
    # Regression: the UI wired only "Export CSV…", so JSON export was entirely unreachable.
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
    # "All files" / no typed extension: the chosen filter decides the format AND the extension is
    # appended, so CSV and JSON exports never collide as one ambiguous extensionless file.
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
    tab = CrackLabTab()                         # no hub -> manual-only
    assert tab._captures is None
    assert tab._captures_table.rowCount() == 0
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: 0)
    tab._on_export_captures()                   # must not raise
    tab._on_capture_activated(0, 0)             # must not raise


def test_browse_clears_writeback_binding_so_wrong_record_is_not_marked(qapp, monkeypatch):
    # Red-team fix: double-click A binds the write-back to A; Browsing to an unrelated file B must
    # DROP that binding, so cracking B does not write B's password onto record A (a false confirm).
    hub = _hub_with_store()
    rec = _rec()
    hub.captures.add(rec)
    tab = CrackLabTab(hub)
    tab._on_capture_activated(0, 0)
    assert tab._active_capture_key == rec.key
    monkeypatch.setattr(QFileDialog, "getOpenFileName",
                        lambda *a, **k: ("/some/other.pcapng", "Captures"))
    tab._pick_capture()
    assert tab._active_capture_key == ""            # browsing dropped the binding
    tab._on_done(SimpleNamespace(cracked=True, password="wrong", ssid="", bssid="", detail=""))
    assert hub.captures.get(rec.key).crack_status == "uncracked"   # A untouched


def test_writeback_binding_cleared_after_a_successful_writeback(qapp):
    # One write-back per load: after a solved crack writes onto A, the binding clears so a later
    # unrelated run can't re-mark A.
    hub = _hub_with_store()
    rec = _rec()
    hub.captures.add(rec)
    tab = CrackLabTab(hub)
    tab._active_capture_key = rec.key
    tab._on_done(SimpleNamespace(cracked=True, password="hunter2", ssid="", bssid="", detail=""))
    assert hub.captures.get(rec.key).crack_status == "cracked"
    assert tab._active_capture_key == ""


def test_capture_confirm_label_is_not_hardcoded_deauth():
    # Red-team fix: the activity-log notice must name the actual arming action — only a Deauth AP
    # reads as "deauth"; a Capture Handshake / Evil Portal action must not claim a deauth fired.
    from src.ui.qt.main_window import CyberControllerWindow as W
    assert W._capture_trigger({"action": "Deauth AP"}) == "deauth"
    assert W._capture_trigger({"action": "Capture Handshake"}) == "Capture Handshake"
    assert W._capture_trigger({"action": "Evil Portal"}) == "Evil Portal"
    assert W._capture_trigger({}) == "action"


def test_double_click_inline_hashline_materializes_a_crackable_hc22000(qapp, monkeypatch, tmp_path):
    # A LxveOS-style capture carrying a COMPLETE inline 22000 line but NO file. Double-clicking it
    # stages a real .hc22000 into the captures dir and loads it into the cracker (a hashcat input).
    monkeypatch.setenv("CC_CAPTURES_DIR", str(tmp_path))
    # hashcat isn't installed in CI → the branch shows an info popup; stub it so it can't block.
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
        assert f.read().strip() == line   # the materialized file is the real, crackable hashline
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
    # Now that cracked captures persist, hitting Run on a solved one must surface the STORED key —
    # not re-run the dictionary (which, with a different wordlist, could falsely report "not in
    # wordlist" for a key we already hold — a verify-never-fake contradiction).
    hub = _hub_with_store()
    hub.captures.add(_rec())                          # a file of its own, uncracked
    hub.captures.mark_cracked("eapol:aa:bb:cc:dd:ee:ff", "hunter2", detail="native")
    tab = CrackLabTab(hub)
    tab._on_capture_activated(0, 0)                   # load it -> sets _active_capture_key
    assert tab._worker is None
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.No)  # "re-run? -> No"
    tab._on_run()
    assert "hunter2" in tab._result_label.text()      # the stored key surfaced
    assert tab._worker is None                         # and no re-crack thread was started


def test_run_on_uncracked_capture_does_not_short_circuit(qapp, monkeypatch):
    # The guard must fire ONLY for a solved capture — an uncracked one proceeds to the normal flow
    # (it hits validation of the absent fixture file, proving the guard didn't swallow the run).
    hub = _hub_with_store()
    hub.captures.add(_rec())                  # uncracked; /local/hs_01.hc22000 (absent)
    tab = CrackLabTab(hub)
    tab._on_capture_activated(0, 0)
    warned = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *a, **k: warned.append(a))
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.Yes)
    tab._on_run()
    assert "already recovered" not in tab._result_label.text().lower()
    assert warned                      # validation warned -> the run was NOT short-circuited
