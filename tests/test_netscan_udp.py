from __future__ import annotations

import asyncio

from src.core.netscan import Options, classify_address, engine, parse_scope, scan


def test_udp_response_has_evidence(monkeypatch):
    async def check():
        class Responder(asyncio.DatagramProtocol):
            def connection_made(self, transport):
                self.transport = transport

            def datagram_received(self, data, address):
                self.transport.sendto(b"reply:" + data[:4], address)

        loop = asyncio.get_running_loop()
        transport, _ = await loop.create_datagram_endpoint(Responder, local_addr=("127.0.0.1", 0))
        port = transport.get_extra_info("sockname")[1]
        monkeypatch.setitem(engine._UDP_PORTS, port, "dns")
        try:
            scope = await parse_scope("127.0.0.1")
            result = await scan(
                scope,
                Options(
                    ports=(),
                    udp_ports=(port,),
                    discover=False,
                    services=False,
                    icmp=False,
                    profile="fast",
                ),
                started_by="tester",
            )
        finally:
            transport.close()
        finding = result.hosts[0].ports[0]
        assert finding.protocol == "udp"
        assert finding.state == "open"
        assert finding.service.name == "dns"
        evidence = [script for script in finding.scripts if script.id == "netscan-evidence"]
        assert evidence[0].data["bytes_hex"].startswith(b"reply:".hex())
        probe = [script for script in finding.scripts if script.id == "netscan-udp-probe"]
        assert probe[0].data["probe"] == "dns"

    asyncio.run(check())


def test_scope_classes_do_not_treat_documentation_addresses_as_private():
    assert classify_address("127.0.0.1") == "loopback"
    assert classify_address("192.168.1.1") == "private"
    assert classify_address("169.254.1.1") == "link-local"
    assert classify_address("203.0.113.1") == "public"
    assert classify_address("2001:db8::1") == "public"
