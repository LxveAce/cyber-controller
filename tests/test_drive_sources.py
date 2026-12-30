import ast
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import ANY, Mock

import pytest

from src.core.drive import service
from src.core.drive.store import SessionStore
from src.core.field import drive_sources as ds
from src.core.field import streams
from src.core.field.aircraft import Aircraft
from src.core.field.drive import DriveSession
from src.core.field.hub import FieldHub
from src.core.field.mesh import MeshPacket, MeshPeer
from src.core.field.observation import FrameEvent, Observation
from src.core.field.source import SourceRef
from tests.test_drive_api import drive as drive

NAMES = ("hostradio", "boards", "scanners", "aircraft", "lora")
FAMILIES = {"host_wifi", "host_ble", "deepscan", "board", "qm_node", "qm_file",
            "import", "sdr", "aircraft", "lora", "dragon"}
CHANNELS = {"observation": Observation, "frame": FrameEvent, "aircraft": Aircraft,
            "mesh_node": MeshPeer, "mesh_packet": MeshPacket}


def test_declarations():
    ds.check()
    assert ds.names() == NAMES
    assert ds.families() == FAMILIES
    assert ds.channels() == CHANNELS
    assert ds.count_keys() == {"wifi", "ble", "bt", "aircraft", "mesh", "alerts"}
    for spec in ds.DRIVE_SOURCES:
        assert ds.source(spec.name) is spec
        for family in spec.families:
            assert ds.source_of(family) is spec
    for family in ds.OTHER_FAMILIES:
        assert ds.source_of(family) is None
    with pytest.raises(KeyError):
        ds.source("missing")


def extra(*feeds):
    return ds.DriveSourceSpec("extra", "other_service", ("new_family",),
                              ("saved",), frozenset({"option"}), feeds)


def declare(monkeypatch, spec):
    monkeypatch.setattr(ds, "DRIVE_SOURCES", (*ds.DRIVE_SOURCES, spec))


@pytest.mark.parametrize("case", ["name", "family", "other", "channel", "reserved", "keeps", "count"])
def test_invalid_source(monkeypatch, case):
    bad = {
        "name": replace(extra(), name="boards"),
        "family": replace(extra(), families=("host_wifi",)),
        "other": replace(extra(), families=("import",)),
        "channel": extra(ds.Feed("frame", dict)),
        "reserved": extra(ds.Feed("status", Observation)),
        "keeps": extra(ds.Feed("other", Aircraft, replace(streams.AIRCRAFT))),
        "count": extra(ds.Feed("other", MeshPacket, streams.MESH_PACKETS, "aircraft")),
    }[case]
    declare(monkeypatch, bad)
    with pytest.raises(ValueError):
        ds.check()


def test_source_names_are_not_special_cases():
    tree = ast.parse(Path(service.__file__).read_text(encoding="utf-8"))
    names = {node.value for node in ast.walk(tree) if isinstance(node, ast.Constant)}
    assert not names.intersection({"boards", "hostradio"})


def test_resume_matches_saved_requests():
    store = SimpleNamespace()
    drive = service.build(SimpleNamespace(service=lambda name: store))
    drive._begin = lambda request, session, asked: request
    inputs = ("wifi", "ble", "deep_scan")
    for mask in range(1, 32):
        names = [name for i, name in enumerate(NAMES) if mask & (1 << i)]
        for flags in range(1, 8) if "hostradio" in names else (0,):
            for ports in ((), ("two", "one")) if "boards" in names else ((),):
                settings = {name: {} for name in names}
                refs = []
                expected = {"sources": [], "row_policy": "full"}
                if flags:
                    host = {k: bool(flags & (1 << i)) for i, k in enumerate(inputs)}
                    settings["hostradio"] = expected["hostradio"] = host
                    for key, family in zip(inputs, ("host_wifi", "host_ble", "deepscan")):
                        if host[key]:
                            refs.append(SourceRef(family, "hostradio"))
                            expected["sources"].append("hostradio")
                if ports:
                    settings["boards"] = expected["boards"] = {"ports": ports}
                    for port in ports:
                        refs.append(SourceRef("board", port, via="boards"))
                        expected["sources"].append("boards")
                elif "boards" in names:
                    settings.pop("boards")
                    refs.append(SourceRef("board", "boards"))
                    expected["sources"].append("boards")
                for name, family in (("scanners", "qm_node"), ("aircraft", "aircraft"), ("lora", "lora")):
                    if name in names:
                        refs.append(SourceRef(family, name))
                        expected["sources"].append(name)
                assert list(drive._sources(names, settings)) == refs
                saved = SimpleNamespace(sources=tuple(refs), row_policy="full", origin="live", state="stopped")
                store.load = lambda key: saved
                request = drive.resume("session")
                assert request == expected
                assert list(request) == ["sources", "row_policy", *(["boards"] if ports else []),
                                         *(["hostradio"] if flags else [])]


def test_resume_looks_up_family_instead_of_device_id():
    store = Mock()
    store.load.return_value = SimpleNamespace(sources=(SourceRef("host_ble", "adapter"),),
                                              row_policy="full", origin="live", state="stopped")
    drive = service.build(SimpleNamespace(service=lambda name: store))
    drive._begin = lambda request, session, asked: request
    assert drive.resume("session") == dict(sources=["hostradio"], row_policy="full",
                                            hostradio=dict(wifi=False, ble=True, deep_scan=False))


@pytest.fixture
def context(tmp_path):
    services = {"drive_store": SessionStore(tmp_path), "alert_watch": Mock(), "other_service": Mock()}
    services["alert_watch"].start.return_value = {}
    services["other_service"].start.return_value = {}
    services["other_service"].status.return_value = {}
    for name in ("alert_watch", "other_service"):
        services[name].stop.return_value = {}
    return SimpleNamespace(hub=FieldHub(), health={}, service=services.get,
                           load_settings=lambda: {"extra": {"saved": 7, "unknown": 8}})


def test_service_uses_new_choices_and_preferences(context, monkeypatch):
    drive = service.build(context)
    request = {"sources": ["extra"], "extra": {"option": True}}
    assert not drive.preflight(request)["ok"]
    assert "extra" not in drive.preferences()
    declare(monkeypatch, extra())
    assert drive.preferences()["extra"] == {"saved": 7}
    assert drive.preflight(request)["sources"]["extra"]["ok"]
    assert drive.review(request)["usable"] == ["extra"]
    assert list(drive._sources(["extra"], drive.preferences())) == [SourceRef("new_family", "extra")]


def test_bad_declaration_fails_at_service_build(context, monkeypatch):
    declare(monkeypatch, ds.BOARDS)
    with pytest.raises(ValueError):
        service.build(context)


def test_missing_handler_refuses_before_acquiring_inputs(context, monkeypatch):
    declare(monkeypatch, extra(ds.Feed("unhandled", Aircraft, streams.AIRCRAFT)))
    drive = service.build(context)
    with pytest.raises(ValueError, match="unhandled"):
        drive.start({"sources": ["extra"]})
    context.service("other_service").start.assert_not_called()
    assert not context.service("drive_store").list()


def test_routes_follow_sources(drive, monkeypatch):
    client, _, services = drive
    url = "/api/drive/sessions"
    request = {"sources": ["extra"], "extra": {"option": True}}
    start = Mock()
    start.return_value.to_json.return_value = {"ok": True}
    monkeypatch.setattr(services["drive"], "start", start)
    services["other_service"] = SimpleNamespace(status=lambda: {"ready": True})
    assert client.post(url, json=request).status_code == 400
    assert "extra" not in client.get("/api/drive/hardware").json
    declare(monkeypatch, extra())
    assert client.post(url, json=request).json == {"ok": True}
    assert client.post(url, json=dict(request, extra={"other": True})).status_code == 403
    start.assert_called_once_with(request, stopped=ANY)
    assert client.get("/api/drive/hardware").json["extra"] == {"ready": True}


@pytest.mark.parametrize("name,key,valid,invalid", [
    ("scanners", "country", "01", ""),
    ("lora", "country", "", "01"),
    ("hostradio", "log_hidden", False, 1),
])
def test_review_validation(drive, name, key, valid, invalid):
    client, _, _ = drive
    url = "/api/drive/preflight"
    data = {"sources": ["boards"], name: {key: valid}}
    response = client.post(url, json=data)
    assert response.json["requested"][name][key] == valid
    data[name][key] = invalid
    assert client.post(url, json=data).status_code == 400


@pytest.mark.parametrize("module", ["source", "drive", "alert", "hub", "drive_sources"])
def test_import_first(module):
    subprocess.run([sys.executable, "-c", f"import src.core.field.{module}"], check=True)


@pytest.mark.parametrize("tail", [(True,), ("via",), ("via", 2)])
def test_source_details_need_keywords(tail):
    with pytest.raises(TypeError):
        SourceRef("host_wifi", "wifi0", *tail)
    assert SourceRef("host_wifi", "wifi0", air=True).air


_EXTRA = extra(ds.Feed("sample", dict, counts="samples"))


def test_hub_uses_current_channels(context, monkeypatch):
    hub = context.hub
    rows = []
    with pytest.raises(ValueError):
        hub.subscribe("sample", rows.append)
    with pytest.raises(ValueError):
        hub.publish("sample", {})
    declare(monkeypatch, _EXTRA)
    remove = hub.subscribe("sample", rows.append)
    hub.publish("sample", {"n": 1})
    with pytest.raises(ValueError):
        hub.publish("sample", 1)
    remove()
    assert rows == [{"n": 1}]


def test_source_family_follows_declarations(monkeypatch):
    ref = SourceRef("new_family", "extra")
    with pytest.raises(ValueError):
        SourceRef.from_json(ref.to_json())
    declare(monkeypatch, _EXTRA)
    assert SourceRef.from_json(ref.to_json()) == ref


def test_session_counts_follow_declarations(context, monkeypatch):
    session = context.service("drive_store").create("live", "Example")
    row = replace(session, counts={"dropped": 2, "samples": 3}).to_json()
    assert DriveSession.from_json(row).counts == {"dropped": 2}
    declare(monkeypatch, _EXTRA)
    assert DriveSession.from_json(row).counts == row["counts"]


def test_sixth_source_starts_and_resumes_with_its_service(context, monkeypatch):
    declare(monkeypatch, _EXTRA)
    drive = service.build(context)
    source = context.service("other_service")
    try:
        session = drive.start({"extra": {"option": True}})
        source.start.assert_called_once_with(session.id, {"option": True})
        drive.cancel_all()
        assert drive.resume(session.id).sources == (SourceRef("new_family", "extra"),)
        source.start.assert_called_with(session.id, {})
    finally:
        drive.close()
