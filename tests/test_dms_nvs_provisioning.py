"""In frozen builds sys.executable points to CyberController.exe. The bundled NVS generator
must run in process.
"""
import os
import tempfile

import pytest

from src.core import suicide_setup

# The DMS host provisioner lives in the git submodule; skip cleanly if it isn't checked out.
pytestmark = pytest.mark.skipif(
    not (suicide_setup._HOST / "provision.py").exists(),
    reason="deadmans-switch submodule not checked out",
)


def test_nvs_partition_gen_is_available():
    prov = suicide_setup._load_provision()
    kind, _target = prov._find_nvs_gen(None)
    assert kind in ("module", "script")


def test_generate_nvs_bin_is_frozen_safe(monkeypatch):
    """Fail on any subprocess fallback, even if it could produce a valid image here."""
    prov = suicide_setup._load_provision()

    def _no_subprocess(*_a, **_k):
        raise AssertionError("subprocess used — would fail in a frozen build (sys.executable is the .exe)")

    monkeypatch.setattr(prov.subprocess, "run", _no_subprocess)

    d = tempfile.mkdtemp()
    csv = os.path.join(d, "guardcfg.csv")
    out = os.path.join(d, "guardcfg.bin")
    with open(csv, "w", newline="") as fh:
        fh.write("key,type,encoding,value\n")
        fh.write("guardcfg,namespace,,\n")
        fh.write("pwhash,data,string,deadbeef\n")

    prov.generate_nvs_bin(csv, out, 0x3000, None)
    assert os.path.getsize(out) == 0x3000  # exact partition size, read/write NVS minimum
