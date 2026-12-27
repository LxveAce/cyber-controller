from dataclasses import replace

import pytest

from src.core.field import drive_sources as ds
from src.core.field import streams
from src.core.field.aircraft import Aircraft
from src.core.field.mesh import MeshPacket, MeshPeer
from src.core.field.observation import FrameEvent, Observation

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


@pytest.mark.parametrize("case", ["name", "family", "other", "channel", "keeps", "count"])
def test_invalid_source(monkeypatch, case):
    bad = {
        "name": replace(extra(), name="boards"),
        "family": replace(extra(), families=("host_wifi",)),
        "other": replace(extra(), families=("import",)),
        "channel": extra(ds.Feed("frame", dict)),
        "keeps": extra(ds.Feed("other", Aircraft, replace(streams.AIRCRAFT))),
        "count": extra(ds.Feed("other", MeshPacket, streams.MESH_PACKETS, "aircraft")),
    }[case]
    declare(monkeypatch, bad)
    with pytest.raises(ValueError):
        ds.check()
