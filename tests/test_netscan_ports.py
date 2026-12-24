import pytest

from src.core.netscan import Options, parse_ports
from src.core.netscan.registry import TOP_TCP, TOP_UDP


def test_estimated_port_tables_and_named_lists():
    assert len(TOP_TCP) >= 1000
    assert len(TOP_UDP) >= 100
    for ports in (TOP_TCP, TOP_UDP):
        assert len(ports) == len(set(ports))
        assert all(1 <= port <= 65535 for port in ports)
    assert parse_ports("ssh,http") == (22, 80)
    assert len(parse_ports("top:100", protocol="udp")) == 100


def test_udp_ports_are_bounded_by_range_not_by_named_probe():
    assert Options(ports=(), udp_ports=parse_ports("top:100", "udp")).udp_ports == TOP_UDP[:100]
    with pytest.raises(ValueError, match="1 to 65535"):
        Options(ports=(), udp_ports=(0,))
