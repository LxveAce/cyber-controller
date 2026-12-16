import asyncio
import socket
from datetime import datetime

from src.core.netscan import parse_scope
from src.core.netscan import scope as scope_module


def test_hostname_resolution_keeps_all_answers_and_time(monkeypatch):
    def resolve(name, _port, *, type):
        assert name == "inventory.example.test"
        assert type == socket.SOCK_STREAM
        return [
            (socket.AF_INET, type, 0, "", ("127.0.0.1", 0)),
            (socket.AF_INET6, type, 0, "", ("::1", 0, 0, 0)),
        ]

    monkeypatch.setattr(scope_module.socket, "getaddrinfo", resolve)

    async def check():
        full = await parse_scope("inventory.example.test")
        first = await parse_scope("inventory.example.test", resolve_all=False)
        assert full.addresses == ("127.0.0.1", "::1")
        assert first.addresses == ("127.0.0.1",)
        record = full.resolutions["inventory.example.test"]
        assert record["addresses"] == full.addresses
        assert datetime.fromisoformat(record["resolved_at"]).tzinfo is not None

    asyncio.run(check())


def test_ipv6_range_block_and_zone_are_bounded():
    async def check():
        ranged = await parse_scope("fe80::1%7-fe80::2%7")
        assert ranged.addresses == ("fe80::1%7", "fe80::2%7")
        assert set(ranged.classes.values()) == {"link-local"}
        block = await parse_scope("2001:db8::/126")
        assert len(block.addresses) == 4
        try:
            await parse_scope("fe80::1%7-fe80::2000%7")
        except ValueError:
            pass
        else:
            raise AssertionError("oversized IPv6 range was accepted")

    asyncio.run(check())


def test_an_exclusion_covers_every_spelling_of_its_address():
    async def check():
        assert (await parse_scope("::1,::2", "0:0:0:0:0:0:0:1")).addresses == ("::2",)
        assert (await parse_scope("::A,::b", "::a")).addresses == ("::b",)
        assert (await parse_scope("::ffff:127.0.0.1,::2", "127.0.0.1")).addresses == ("::2",)
        assert (await parse_scope("fe80::1%7-fe80::2%7", "fe80::1")).addresses == ("fe80::2%7",)
        assert (await parse_scope("0::1,::1,::2")).addresses == ("::1", "::2")

    asyncio.run(check())
