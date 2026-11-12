import subprocess
from pathlib import PureWindowsPath

import pytest


@pytest.mark.parametrize(
    ("platform", "output", "expected"),
    [
        (
            "win32",
            "Interface: 192.168.1.3 --- 0x8\n"
            "  Internet Address      Physical Address      Type\n"
            "  192.168.1.1           A0-B1-C2-D3-E4-F5     dynamic\n"
            "  192.168.1.9           00-00-00-00-00-00     invalid\n"
            "  224.0.0.251           01-00-5e-00-00-fb     static\n"
            "  192.168.1.255         ff-ff-ff-ff-ff-ff     static\n",
            {"192.168.1.1": "a0:b1:c2:d3:e4:f5"},
        ),
        (
            "linux",
            "192.168.1.1 dev eth0 lladdr a0:b1:c2:d3:e4:f5 REACHABLE\n"
            "fe80::1 dev eth0 lladdr 00:11:22:33:44:55 STALE\n"
            "192.168.1.9 dev eth0 INCOMPLETE\n"
            "192.168.1.10 dev eth0 lladdr 00:11:22:33:44:66 FAILED\n"
            "ff02::1 dev eth0 lladdr 33:33:00:00:00:01 PERMANENT\n",
            {"192.168.1.1": "a0:b1:c2:d3:e4:f5", "fe80::1": "00:11:22:33:44:55"},
        ),
        (
            "darwin",
            "? (192.168.1.1) at a0:b1:c2:d3:e4:f5 on en0 ifscope [ethernet]\n"
            "? (192.168.1.2) at 0:1:2:3:4:5 on en0 ifscope [ethernet]\n"
            "? (192.168.1.9) at (incomplete) on en0 ifscope [ethernet]\n"
            "? (255.255.255.255) at ff:ff:ff:ff:ff:ff on en0 [ethernet]\n",
            {"192.168.1.1": "a0:b1:c2:d3:e4:f5", "192.168.1.2": "00:01:02:03:04:05"},
        ),
    ],
)
def test_platform_neighbour_tables(platform, output, expected):
    from src.core.recon.neighbours import read_neighbours

    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, stdout=output)

    assert read_neighbours(run=run, platform=platform) == expected
    argv, kwargs = calls[0]
    assert kwargs["timeout"] > 0
    assert not kwargs.get("shell", False)
    if platform == "win32":
        assert kwargs.get("creationflags", 0) & 0x08000000
        assert PureWindowsPath(argv[0]).is_absolute()
        assert PureWindowsPath(argv[0]).parts[-2:] == ("System32", "arp.exe")
        assert argv[1:] == ["-a"]
    else:
        assert kwargs.get("creationflags", 0) == 0
        assert argv == (["ip", "neigh"] if platform == "linux" else ["arp", "-an"])


@pytest.mark.parametrize("failure", ["missing", "nonzero", "timeout"])
def test_neighbour_command_failures_are_empty(failure):
    from src.core.recon.neighbours import read_neighbours

    def run(argv, **kwargs):
        if failure == "missing":
            raise FileNotFoundError("missing")
        if failure == "timeout":
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return subprocess.CompletedProcess(argv, 1, stdout="")

    assert read_neighbours(run=run, platform="linux") == {}
