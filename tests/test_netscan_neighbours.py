from types import SimpleNamespace

import pytest

from src.core.recon.neighbours import read_neighbours


@pytest.mark.parametrize(
    ("platform", "sample"),
    [
        (
            "win32",
            "Interface: 192.168.4.2 --- 0x9\n"
            "  Internet Address      Physical Address      Type\n"
            "  192.168.4.7           02-11-22-33-44-55     dynamic\n"
            "  192.168.4.8           ff-ff-ff-ff-ff-ff     static\n",
        ),
        (
            "linux",
            "192.168.4.7 dev eth0 lladdr 02:11:22:33:44:55 REACHABLE\n"
            "192.168.4.8 dev eth0 FAILED\n",
        ),
        (
            "darwin",
            "? (192.168.4.7) at 02:11:22:33:44:55 on en0 ifscope [ethernet]\n"
            "? (192.168.4.8) at (incomplete) on en0 ifscope [ethernet]\n",
        ),
    ],
)
def test_neighbour_table_parsers_keep_only_valid_unicast(platform, sample):
    calls = []

    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout=sample)

    assert read_neighbours(run=run, platform=platform) == {
        "192.168.4.7": "02:11:22:33:44:55"
    }
    assert len(calls) == 1


def test_unavailable_neighbour_table_is_unknown():
    def unavailable(_command, **_kwargs):
        raise OSError("no system command")

    assert read_neighbours(run=unavailable, platform="linux") == {}
