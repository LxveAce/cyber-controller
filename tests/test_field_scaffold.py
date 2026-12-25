import os
import stat
import sys
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from flask import Flask

from src.core import install, wardrive
from src.core.field import files
from src.core.field.codec import csv_field
from src.core.field.node import NodeHealth, NodePlan, ScannerNode
from src.ui.web.app import create_app
from src.ui.web.field_wiring import SERVICE_MODULES, FieldContext, register_field_routes


def test_field_state_requires_sign_in():
    app, _ = create_app(MagicMock(), MagicMock(), MagicMock(), MagicMock(),
                        desktop_token="single-use", host_shell_loopback=True)
    try:
        guest = app.test_client()
        signed_in = app.test_client()
        assert signed_in.get("/desktop-auth?token=single-use").status_code == 302
        families = ("drive", "geo", "hostradio", "scanners", "qm/import", "qm/link",
                    "sdr", "sdr/listen", "aircraft", "lora", "alerts", "uploads")
        for i, family in enumerate(families, 1):
            path = f"/api/{family}/state"
            peer = {"REMOTE_ADDR": f"127.0.0.{i}"}
            assert guest.get(path, environ_overrides=peer).status_code == 401, family
            assert signed_in.get(path).status_code == 200, family
    finally:
        app.extensions["cc_begin_close"]()
        app.extensions["cc_finish_close"]()


def test_services_build_once_and_close_after_their_users(monkeypatch, caplog):
    calls = []
    ctx = FieldContext(
        requires_auth=Mock(), requires_csrf=Mock(), requires_csrf_header=Mock(),
        audit=Mock(), limited=Mock(), starting=Mock(), local_only=True, behind_proxy=False,
        load_settings=Mock(), patch_settings=Mock(), device_manager=None, event_bus=None,
        ingestor=None, gps_tracker=None, health=Mock(), vault=Mock(), work_dispatch=Mock(),
        app_version="test",
    )

    def build_drive(ctx):
        ctx.service("drive_store")
        ctx.service("boards")
        return SimpleNamespace(close=lambda: calls.append("drive"))

    store = SimpleNamespace(cancel_all=lambda: calls.append("stop"),
                            close=lambda: calls.append("store"))
    now = [100.0]
    monkeypatch.setattr("time.monotonic", lambda: now[0])
    available = object()
    broken = Mock(side_effect=[ValueError("driver missing"), available])
    builders = {"drive": Mock(side_effect=build_drive), "drive_store": lambda ctx: store,
                "boards": lambda ctx: object(), "hostradio": broken}
    for name, build in builders.items():
        monkeypatch.setitem(sys.modules, SERVICE_MODULES[name], SimpleNamespace(build=build))

    assert ctx.service("unknown") is None
    assert ctx.service("drive") is ctx.service("drive")
    builders["drive"].assert_called_once_with(ctx)
    assert ctx.service("hostradio") is None
    assert ctx.service("hostradio") is None
    assert ctx.build_failures == 1
    broken.assert_called_once_with(ctx)
    assert any("hostradio" in r.message and r.exc_info for r in caplog.records)
    assert "driver missing" not in ctx.service_error("hostradio")
    assert "hostradio" in ctx.service_error("hostradio")
    now[0] += 60
    assert ctx.service("hostradio") is available
    assert ctx.service_error("hostradio") is None
    assert ctx.service("hostradio") is available and broken.call_count == 2
    ctx.stop_all()
    ctx.close_all()
    assert calls == ["stop", "drive", "store"]


def test_failed_services_explain_their_own_routes_without_exception_text(monkeypatch):
    app = Flask(__name__)

    def unchanged(view):
        return view

    ctx = FieldContext(
        requires_auth=unchanged, requires_csrf=unchanged, requires_csrf_header=unchanged,
        audit=Mock(), limited=Mock(), starting=Mock(), local_only=True, behind_proxy=False,
        load_settings=dict, patch_settings=Mock(), device_manager=None, event_bus=None,
        ingestor=None, gps_tracker=None, health=Mock(), vault=Mock(), work_dispatch=Mock(),
        app_version="test", hub=None,
    )
    failed = Mock(side_effect=ImportError("private driver path"))
    monkeypatch.setattr("src.ui.web.field_wiring.import_module",
                        lambda name: SimpleNamespace(build=failed))
    register_field_routes(app, ctx)
    client = app.test_client()
    for path, status, name, key in [
        ("lora/state", 200, "lora", "message"),
        ("aircraft/state", 503, "aircraft", "reason"),
        ("geo/layers", 503, "drive_store", "error"),
        ("alerts/state", 200, "alert_watch", "reason"),
        ("uploads/state", 503, "uploads", "message"),
        ("scanners/state", 200, "qm_links", "reason"),
    ]:
        response = client.get("/api/" + path)
        assert response.status_code == status
        assert "private driver path" not in response.get_data(as_text=True)
        reason = response.json[key]
        assert name in reason and "dependency" in reason and "30 seconds" in reason
        assert reason == ctx.service_error(name)
    assert client.get("/api/uploads/state").json["error"] == "not_available"
    for _ in range(2):
        state = client.get("/api/hostradio/state?brief=1").json
        assert state["wifi"]["reason"] == ctx.service_error("hostradio")
        assert state["ble"]["reason"] == ctx.service_error("host_ble")
        assert state["deepscan"]["reason"] == ctx.service_error("deepscan")
    assert "reason" not in client.get("/api/geo/state").json
    assert "dependency" in client.get("/api/drive/hardware").json["position"]
    assert client.get("/api/aircraft/state").status_code == 503
    failed.side_effect = None
    failed.return_value = SimpleNamespace(status=lambda: {"available": True})
    monkeypatch.setattr("src.ui.web.field_wiring.time",
                        SimpleNamespace(monotonic=lambda: float("inf")))
    assert client.get("/api/aircraft/state").json == {"available": True}
    assert ctx.service_error("aircraft") is None


def test_field_csv_cells_keep_the_capture_exports_quoting_and_formula_guards():
    for prefix in ("", "=", "+", "-", "@", "\t", "\r"):
        for suffix in ("plain", 'a,"b"', "two\nlines"):
            value = prefix + suffix
            assert csv_field(value) == wardrive._csv_field(value)
    assert csv_field(None) == ""
    assert csv_field(-52) == "'-52"


@pytest.fixture
def saved_node():
    health = NodeHealth(0, 0, None, 0, 0, 0, 0, 0, 0, None, "none", None, "idle", "", {})
    return ScannerNode(
        id="00112233abcd", name="Front", board="", firmware="", protocol="", chip="",
        flash_mb=None, psram_mb=None, capabilities=(), country="", saved=True,
        ble_enabled=False, led=None, wireless=False, is_hub=False, link_state="unplugged",
        port="", via="", hops=None, link_rssi=None, last_heard_at=None, role="usb", health=health,
    )


def test_worldwide_country_round_trips_for_scanner_and_plan(saved_node):
    node = replace(saved_node, board="c3", country="01", link_state="ready", last_heard_at=100)
    plan = NodePlan(1, "01", 2, 1, 10, 20, 50, False, (1,))
    assert ScannerNode.from_json(node.to_json()) == node
    assert NodePlan.from_json(plan.to_json()) == plan
    for country in ("us", "USA", "02"):
        with pytest.raises(ValueError):
            ScannerNode.from_json(node.to_json() | {"country": country})
        with pytest.raises(ValueError):
            NodePlan.from_json(plan.to_json() | {"country": country})
    with pytest.raises(ValueError):
        NodePlan.from_json(plan.to_json() | {"country": ""})


def test_only_saved_offline_scanners_awaiting_identity_can_omit_it(saved_node):
    wireless = replace(saved_node, board="unknown", wireless=True, role="air", link_state="lost")
    for node in (saved_node, wireless):
        assert ScannerNode.from_json(node.to_json()) == node
    for change in ({"saved": False}, {"last_heard_at": 100}, {"board": "other"},
                   {"link_state": "ready", "board": "c3"},
                   {"link_state": "ready", "country": "US", "board": "unknown"}):
        with pytest.raises(ValueError):
            ScannerNode.from_json(saved_node.to_json() | change)


def test_store_overrides_open_separate_folders(tmp_path, monkeypatch):
    for folder in (install.drive_dir, install.sdr_dir, install.aircraft_dir, install.alerts_dir,
                   install.uploads_dir, install.qm_import_dir):
        target = tmp_path / folder.__name__
        monkeypatch.setenv(f"CC_{folder.__name__.upper()}", str(target))
        assert folder() == target
        assert target.is_dir()


def test_finished_file_never_overwrites_another(tmp_path):
    part = tmp_path / "track.part"
    final = tmp_path / "track"
    files.atomic_write(part, b"00")
    assert files.append_bytes(part, b"\n") == 1
    files.write_at(part, 0, b"01")
    assert files.append_lines(part, ["two", "three\n"]) == 2
    files.promote(part, final)
    assert final.read_bytes() == b"01\ntwo\nthree\n"
    assert not part.exists()
    files.atomic_write(part, b"new")
    with pytest.raises(FileExistsError):
        files.promote(part, final)
    assert part.read_bytes() == b"new"
    assert final.read_bytes() == b"01\ntwo\nthree\n"


def test_private_atomic_write_replaces_an_existing_file_with_owner_only_access(tmp_path):
    path = tmp_path / "stats.json"
    files.atomic_write(path, b"previous")
    if os.name != "nt":
        path.chmod(0o644)
    files.atomic_write_private(path, b"{}")
    assert path.read_bytes() == b"{}"
    assert list(tmp_path.iterdir()) == [path]
    assert_owner_only(path)


def assert_owner_only(path):
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        return

    import ctypes

    security = ctypes.windll.advapi32
    descriptor = ctypes.c_void_p()
    rules = ctypes.c_wchar_p()
    file_object, dacl = 1, 4
    assert security.GetNamedSecurityInfoW(
        str(path), file_object, dacl, None, None, None, None, ctypes.byref(descriptor)) == 0
    try:
        assert security.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            descriptor, 1, dacl, ctypes.byref(rules), None)
        assert rules.value == "D:P(A;;FA;;;OW)"
    finally:
        ctypes.windll.kernel32.LocalFree(rules)
        ctypes.windll.kernel32.LocalFree(descriptor)


@pytest.mark.parametrize("failure", ["permissions", "sync", "replace"])
def test_private_atomic_write_preserves_the_original_on_failure(tmp_path, monkeypatch, failure):
    path = tmp_path / "stats.json"
    files.atomic_write_private(path, b"original")
    target, name = {"permissions": (files, "_restrict_to_owner"),
                    "sync": (os, "fsync"), "replace": (os, "replace")}[failure]
    monkeypatch.setattr(target, name, Mock(side_effect=OSError(failure)))
    with pytest.raises(OSError, match=failure):
        files.atomic_write_private(path, b"changed")
    assert path.read_bytes() == b"original"
    assert list(tmp_path.iterdir()) == [path]


def test_private_append_syncs_each_batch_after_flushing(tmp_path, monkeypatch):
    path = tmp_path / "recon" / "evidence.jsonl"
    synced = []
    fsync = os.fsync

    def sync(fd):
        synced.append(os.fstat(fd).st_size)
        fsync(fd)

    monkeypatch.setattr(os, "fsync", sync)
    first = '{"name":"café"}'
    assert files.append_private_lines(path, [first + "\r\n"]) == 1
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        path.chmod(0o644)
    assert files.append_private_lines(path, ["{}", "{}\n"]) == 2
    expected = (first + "\n").encode("utf-8")
    assert path.read_bytes() == expected + b"{}\n{}\n"
    assert synced == [len(expected), len(expected) + 6]
    if os.name != "nt":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_private_append_propagates_sync_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "fsync", Mock(side_effect=OSError("sync failed")))
    with pytest.raises(OSError, match="sync failed"):
        files.append_private_lines(tmp_path / "evidence.jsonl", ["{}"])


def test_live_views_count_missed_rows_and_retire_by_rank():
    ring = files.LiveRing(2)
    table = files.BoundedTable(2, lambda row: (row["rank"],))
    for n in (2, 1, 3):
        row = {"rank": n}
        ring.add(row)
        table.put(n, row)
    page = ring.since(0)
    assert page.rows == ring.items() == [{"rank": 1}, {"rank": 3}]
    assert page.next_cursor == 3 and page.dropped == ring.dropped == 1
    assert ring.since(1).dropped == 0
    assert not ring.since(page.next_cursor).rows
    assert table.retired == 1 and table.get(1) is None
    assert table.rows() == [{"rank": 2}, {"rank": 3}]


def test_long_line_is_dropped_once_through_its_newline():
    lines = files.LineBuffer(3)
    assert lines.feed(b"abc\r") == []
    assert lines.feed(b"\n1234") == ["abc"]
    assert lines.feed(b"567\nok\n") == ["ok"]
    assert lines.dropped == 1
